#
"""两个**分发器**：``_convert``（文本 → typed）与 ``_deconvert``（typed → 文本）。

``_convert`` ⇄ ``_deconvert`` 严格配对（写出去的下次一定读得回来），因此它们
必须住在同一个模块：任何一侧新增分支，另一侧的分支就该在同一屏里被看见。
具体分支的实现按层分到 ``scalars`` / ``containers`` / ``unions`` / ``json_io``
/ ``text_safety``。
"""

from __future__ import annotations

import warnings
from enum import Enum
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Literal,
    Optional,
    get_args,
    get_origin,
)

from ._trace import logger
from .containers import _convert_dict_item, _join_items
from .json_io import _dump_dict, _json_nodes, _json_object
from .scalars import _matches_type
from ..strictness import DEFAULT_STRICTNESS, Strictness
from .text_safety import _TRUE_STRINGS, _plain_text
from .unions import _UNION_ORIGINS, _convert_literal, _union_failure

__all__ = ["_convert", "_deconvert"]

def _convert(
        raw: str,
        converter: Any,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        strictness: Strictness = DEFAULT_STRICTNESS,
) -> Any:
    # noinspection string-conversion-without-dunder-method
    [logger.trace(l) for l in
     f"[_convert] Input: raw={raw!r}, \n\t"
     f"converter={converter}, \n\t"
     f"custom_converters={list(custom_converters.keys()) if custom_converters else None}".split("\n")]
    # Any：声明为 Any 的项就是「原样保留」。必须在默认回退之前拦下——
    # 3.11+ 的 ``typing.Any`` 本身是类，``Any(raw)`` 只会报错。
    if converter is Any:
        return raw
    # Custom converter（显式注册的优先；失败必须抛，不能静默变 None）
    if custom_converters and converter in custom_converters:
        fn = custom_converters[converter]
        try:
            result = fn(raw)
        except Exception as exc:
            logger.trace(f"[_convert] Custom converter failed: {exc}")
            raise ValueError(
                f"custom converter for {converter!r} failed on {raw!r}: {exc}"
            ) from exc
        logger.trace(f"[_convert] Custom converter succeeded: {result!r}")
        return result

    origin = get_origin(converter)
    args = get_args(converter)
    if origin in _UNION_ORIGINS:
        non_none = [t for t in args if t is not type(None)]
        if not non_none:
            return None
        # 「声明里含 None」= Optional；容错策略只认这一种（见 _union_failure）
        optional = len(non_none) != len(args)
        if len(non_none) == 1:
            inner_type = non_none[0]
            stripped = raw.strip()
            if stripped == "":
                # 空串是「没写」，不是转换失败——所有级别都映射成 None
                logger.trace("[_convert] Empty string for Optional type, returning None")
                return None
            # noinspection PyBroadException
            try:
                result = _convert(stripped, inner_type, custom_converters, strictness)
                logger.trace(f"[_convert] Optional conversion succeeded: {result!r}")
                return result
            except Exception as exc:
                logger.trace(f"[_convert] Optional conversion failed: {exc}")
                return _union_failure(
                    raw, converter, strictness, optional=True, cause=exc,
                )
        last: BaseException | None = None
        for t in non_none:
            # noinspection PyBroadException
            try:
                result = _convert(raw.strip(), t, custom_converters, strictness)
                logger.trace(f"[_convert] Union member {t} succeeded: {result!r}")
                return result
            except Exception as exc:
                last = exc
                logger.trace(f"[_convert] Union member {t} failed, trying next")
                continue
        return _union_failure(
            raw, converter, strictness, optional=optional, cause=last,
        )
    if origin is Literal:
        result = _convert_literal(raw, args, custom_converters, strictness)
        logger.trace(f"[_convert] Literal result: {result!r}")
        return result
    # 注意：container 分支必须放在 union 分支**外面**——它只处理
    # ``dict[...] / list[...] / tuple[...] / set[...]``，与 Union 无关。
    # （历史 bug：这些分支曾被缩进进 ``if origin in _UNION_ORIGINS``，
    # 导致非 Union 的泛型永远走不到，``list[str]`` 会退化成逐字符。）
    if origin is not None:
        if origin is dict:
            parsed = _json_object(raw)
            if len(args) != 2:
                result = {str(k): v for k, v in parsed.items()}
            else:
                key_type, value_type = args
                result = {
                    _convert_dict_item(k, key_type, custom_converters, strictness):
                        _convert_dict_item(v, value_type, custom_converters, strictness)
                    for k, v in parsed.items()
                }
            logger.trace(f"[_convert] Dict result: {result!r}")
            return result
        if origin is list:
            if not args:
                return raw
            item_type = args[0]
            stripped = raw.strip()
            if stripped == "":
                return []
            # 先试 JSON 数组：容器元素、含逗号的字符串（"Ctrl+,"）、空串、
            # 首尾空白都以 JSON 形态写出，不先试就读不回来
            nodes = _json_nodes(stripped)
            if nodes is not None:
                result = [
                    _convert_dict_item(n, item_type, custom_converters, strictness)
                    for n in nodes
                ]
                logger.trace(f"[_convert] List (json) result: {result!r}")
                return result
            parts = [p.strip() for p in stripped.split(",") if p.strip()]
            logger.trace(f"[_convert] List conversion: parts={parts}, item_type={item_type}")
            result = [
                _convert(p, item_type, custom_converters, strictness)
                for p in parts
            ]
            logger.trace(f"[_convert] List result: {result!r}")
            return result
        if origin is tuple:
            if not args:
                return raw
            stripped = raw.strip()
            if stripped == "":
                return ()
            nodes = _json_nodes(stripped)
            if nodes is not None:
                if len(args) == 2 and args[1] is ...:
                    result = tuple(
                        _convert_dict_item(n, args[0], custom_converters, strictness)
                        for n in nodes
                    )
                else:
                    result = tuple(
                        _convert_dict_item(
                            n,
                            args[i] if i < len(args) else None,
                            custom_converters,
                            strictness,
                        )
                        for i, n in enumerate(nodes)
                    )
                logger.trace(f"[_convert] Tuple (json) result: {result!r}")
                return result
            parts = [p.strip() for p in stripped.split(",") if p.strip()]
            logger.trace(f"[_convert] Tuple conversion: parts={parts}, type_args={args}")
            if len(args) == 2 and args[1] is ...:
                item_type = args[0]
                result = tuple(
                    _convert(p, item_type, custom_converters, strictness)
                    for p in parts
                )
                logger.trace(f"[_convert] Tuple (variadic) result: {result!r}")
                return result
            if len(parts) != len(args):
                warning_msg = (
                    f"[INILoader] Tuple conversion: expected {len(args)} elements, got {len(parts)}. "
                    f"[INILoader] Will truncate or pad with None."
                )
                warnings.warn(warning_msg)
            result_list = []
            for i, p in enumerate(parts):
                if i < len(args):
                    result_list.append(
                        _convert(p, args[i], custom_converters, strictness)
                    )
                else:
                    break
            while len(result_list) < len(args):
                result_list.append(None)
            logger.trace(f"[_convert] Tuple (fixed) result: {tuple(result_list)!r}")
            return tuple(result_list)
        if origin in (set, frozenset):
            # set[X] / frozenset[X]：与 list[X] 同一套 raw 形态（先试 JSON
            # 数组，失败再逗号分隔），保持与 ``_deconvert`` 对称
            if not args:
                return raw
            stripped = raw.strip()
            factory = set if origin is set else frozenset
            if stripped == "":
                return factory()
            item_type = args[0]
            nodes = _json_nodes(stripped)
            if nodes is not None:
                result = factory(
                    _convert_dict_item(n, item_type, custom_converters, strictness)
                    for n in nodes
                )
                logger.trace(f"[_convert] Set (json) result: {result!r}")
                return result
            parts = [p.strip() for p in stripped.split(",") if p.strip()]
            result = factory(
                _convert(p, item_type, custom_converters, strictness)
                for p in parts
            )
            logger.trace(f"[_convert] Set result: {result!r}")
            return result
        raise TypeError(f"Unsupported generic type: {converter}")

    # Basic types
    if converter is bool:
        # 真值集合：true / 1 / yes / on（大小写不敏感，容忍首尾空白）；
        # 其余（false / 0 / no / off / 任意串）一律为 False。
        result = raw.strip().lower() in _TRUE_STRINGS
        logger.trace(f"[_convert] bool result: {result}")
        return result
    if converter is int:
        result = int(raw)
        logger.trace(f"[_convert] int result: {result}")
        return result
    if converter is float:
        result = float(raw)
        logger.trace(f"[_convert] float result: {result}")
        return result
    if converter is str:
        logger.trace("[_convert] str result (unchanged)")
        return raw
    if converter is Path:
        result = Path(raw)
        logger.trace(f"[_convert] Path result: {result}")
        return result
    if converter is dict:
        result = {str(k): v for k, v in _json_object(raw).items()}
        logger.trace(f"[_convert] bare dict result: {result!r}")
        return result
    # 默认回退：任何「吃一个 raw 参数就能构造」的类型都直接调构造函数。
    # 覆盖 Enum / Path 子类 / str、int 子类 / 带 X(str) 构造的自定义类，
    # 都不需要注册。类型自己带 ``from_ini`` 类方法时优先用它（与
    # ``_deconvert`` 的 ``to_ini`` 约定配对，读写都不必注册）。
    if callable(converter):
        text = raw.strip()
        reader = getattr(converter, "from_ini", None)
        try:
            result = reader(text) if callable(reader) else converter(text)
        except Exception as exc:
            raise ValueError(
                f"failed to convert {raw!r} to {converter!r}: {exc}"
            ) from exc
        # noinspection PyStringConversionWithoutDunderMethod
        logger.trace(f"[_convert] callable result: {result!r}")
        return result
    # noinspection PyStringConversionWithoutDunderMethod
    raise TypeError(f"Unhandled converter type: {type(converter)} (value: {converter})")

def _deconvert(
        value: Any,
        converter: Any,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        custom_serializers: Optional[Dict[Any, Callable[[Any], str]]] = None,
) -> str:
    """与 ``_convert`` 对称：typed value -> INI 原始字符串。

    约定（fail-safe，不抛异常）：
      - None -> ""
      - bool -> "true" / "false"
      - Enum -> str(value.value)（与 ``_convert`` 的 ``EnumType(raw)`` 对称）
      - Path -> str(value)
      - 序列 -> ", ".join(...)（与 ``_convert`` 里 split(",") 对称）；
        元素是容器、或元素文本含逗号 / 首尾空白 / 空串 / 以 ``[`` 开头时，
        改写成 JSON 数组（``QKeySequence("Ctrl+,")`` 不会被逗号吞掉）
      - dict -> JSON 对象（与 ``_json_object`` 对称；键会排序），
        value 类型是容器时写原生 JSON 数组 / 对象
      - int / float / str -> str(value)
      - Optional / Union：None -> ""，其余按匹配的内部类型处理
      - 注册过 serializer 的类型 -> ``custom_serializers[type](value)``
      - 带 ``to_ini()`` 方法的对象 -> ``value.to_ini()``
      - 未知类型 -> str(value)

    注意：
      - 只注册了 reader 没注册 serializer 的类型只能 ``str(value)``——
        ``QKeySequence`` 就属于这种：``str()`` 在部分版本返回 NativeText
        （macOS 上是 ``⌘S``）。要么给它注册 ``writer``，要么实现 ``to_ini()``，
        要么别直接把它声明成 ``value_type``；
      - ``str(value)`` 只是默认 repr（``<... object at 0x...>``）时抛
        ``ValueError``：写出去下次启动必然读不回来，宁可现在炸；
      - dict / JSON 序列分支会抛 ``ValueError``（写不出可读回的值时宁可失败，
        也不写一个下次启动会炸的配置）。
    """
    logger.trace(f"[_deconvert] Input: value={value!r}, converter={converter}")

    # None 对任何类型都写成空串（Optional / Union 的对称面）
    if value is None:
        return ""

    # 显式注册的写回函数优先（与 reader 配对）
    if custom_serializers and converter in custom_serializers:
        writer = custom_serializers[converter]
        try:
            text = writer(value)
        except Exception as exc:
            raise ValueError(
                f"custom serializer for {converter!r} failed on "
                f"{value!r}: {exc}"
            ) from exc
        if not isinstance(text, str):
            raise ValueError(
                f"custom serializer for {converter!r} must return str, "
                f"got {type(text).__name__}: {text!r}"
            )
        return text

    if custom_converters and converter in custom_converters:
        # 只有 reader 没有 writer：只能沿用 str()，这是明确的退路而不是机制；
        # 若 str() 只是默认 repr 则报错（见 _plain_text）
        return _plain_text(value, converter)

    # Enum：``_convert`` 用 ``EnumType(raw)`` 按 *value* 查表，写回也必须写
    # value（``str(Theme.DARK)`` 会得到 "Theme.DARK"，读不回来）。
    if isinstance(converter, type) and issubclass(converter, Enum):
        return str(value.value)

    # 约定：类型自带 to_ini() 时用它（与 ``_convert`` 的 from_ini 配对）
    to_ini = getattr(value, "to_ini", None)
    if callable(to_ini):
        return str(to_ini())

    origin = get_origin(converter)
    if origin is not None:
        args = get_args(converter)
        # Literal：值本身已经是成员之一，直接写成文本即可（Enum 成员写 value，
        # 与 ``_convert`` 的 ``EnumType(raw)`` 对称，否则读回来会变成成员名）。
        if origin is Literal:
            if isinstance(value, Enum):
                return str(value.value)
            return str(value)
        if origin in _UNION_ORIGINS:
            non_none = [t for t in args if t is not type(None)]
            if not non_none:
                return str(value)
            if len(non_none) == 1:
                return _deconvert(
                    value, non_none[0], custom_converters, custom_serializers,
                )
            for t in non_none:
                if _matches_type(value, t):
                    return _deconvert(
                        value, t, custom_converters, custom_serializers,
                    )
            return str(value)
        if origin is dict:
            if len(args) != 2:
                return _dump_dict(
                    value, None, None, custom_converters, custom_serializers,
                )
            return _dump_dict(
                value, args[0], args[1], custom_converters, custom_serializers,
            )
        if origin is list:
            if not isinstance(value, (list, tuple)):
                return str(value)
            item_types = [args[0]] * len(value) if args else None
            return _join_items(
                value, item_types, custom_converters, custom_serializers,
            )
        if origin is tuple:
            if not isinstance(value, (list, tuple)):
                return str(value)
            if not args:
                item_types = None
            elif len(args) == 2 and args[1] is ...:
                item_types = [args[0]] * len(value)
            else:
                item_types = list(args)
            return _join_items(
                value, item_types, custom_converters, custom_serializers,
            )
        if origin in (set, frozenset):
            # 与 ``_convert`` 的 set / frozenset 分支对称（顺序不保证）
            if not isinstance(value, (set, frozenset, list, tuple)):
                return str(value)
            items = list(value)
            item_types = [args[0]] * len(items) if args else None
            return _join_items(
                items, item_types, custom_converters, custom_serializers,
            )
        return str(value)

    if converter is bool:
        return "true" if value else "false"
    if converter is dict:
        return _dump_dict(
            value, None, None, custom_converters, custom_serializers,
        )

    # 默认 repr 写出去下一次启动必然读不回来（QKeySequence 就是这种）：
    # 宁可在这里炸，也不要把用户的配置文件写坏
    return _plain_text(value, converter)
