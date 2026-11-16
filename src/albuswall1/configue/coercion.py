#
"""``ValueCodec`` 的默认实现：文本 ⇄ typed 值（类型转换原语）。

本模块是 ``configue`` 的类型语义层，**只**回答「这段文本是什么类型」：
不做 IO、不认文件、不认格式排版（那是 ``infrastructure.config`` 的 codec），
也不做默认值合并 / schema 推断（那是 ``serializer``）。

它取代了旧的 ``configue/utils/ini_parser.py``：那里的转换函数和两套
``configparser`` 子类（``RawINIParser`` / ``TypedConfigParser`` /
``DictInterpolation``）混在一起，且被 ``serializer`` 直接 import——序列化器
因此硬绑在一个具体模块上，无法按协议注入。现在：

* 转换原语只剩「函数 + 一个薄类」；
* ``Serializer`` 只依赖 :class:`~.ports.ValueCodec` 协议；
* 具体实现由装配层（``configue.bootstrap``）选择并注入。

约定与旧实现一致（读写严格对称，``_convert`` ⇄ ``_deconvert``）：

* ``None`` ⇄ ``""``；``bool`` ⇄ ``"true"`` / ``"false"``；
* ``Enum`` ⇄ ``value``（不是成员名）；``Path`` ⇄ ``str``；
* 序列 ⇄ ``", ".join``；装不下（元素是容器 / 含逗号 / 首尾空白 / 空串 /
  以 ``[`` 开头）时改用 JSON 数组；
* ``dict`` ⇄ JSON 对象（键排序）；
* ``Optional`` / ``Union`` / ``Literal`` / 泛型容器：逐层递归；
* 类型自带 ``from_ini`` / ``to_ini`` 时优先用它；
* 写出去却读不回来的值（默认 repr、含换行）**宁可报错**。
"""

from __future__ import annotations

import json
import logging
import re
import types
import warnings
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Literal,
    Optional,
    Union,
    get_args,
    get_origin,
)

from .strictness import DEFAULT_STRICTNESS, Strictness

__all__ = ["IniValueCodec"]

_logger = logging.getLogger(__name__)


class _TraceLogger:
    """``logger.trace`` 的薄垫片（TRACE = 5，只服务于排错）。

    本模块保持叶子依赖（不 import ``albuswall1.log``），TRACE 直接交给
    stdlib logger。
    """

    __slots__ = ("_logger",)

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def trace(self, msg: str, *args: Any) -> None:
        self._logger.log(5, msg, *args)


logger = _TraceLogger(_logger)

#: bool 的真值写法（大小写不敏感）。不在集合里的字符串一律转换为 False。
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})

_UNION_ORIGINS = (Union, getattr(types, "UnionType", Union))

_CONTAINER_ORIGINS = (list, tuple, dict, set, frozenset)

# 默认 repr 形如 "<pkg.Cls object at 0x7f...>"，局部类还带 "<locals>"
_OBJECT_REPR_RE = re.compile(r"^<.+\bat 0x[0-9a-fA-F]+>$")


class IniValueCodec:
    """``ports.ValueCodec`` 的默认实现（文本 ⇄ typed 值）。

    ``INI`` 的落盘形态是文本，所以 ``to_text`` 一律产出 ``str``；
    ``coerce_native`` 负责 JSON 那侧的原生值（``true`` / ``1`` / 列表）。
    实现是**无状态**的：``converters`` / ``serializers`` 这些「外部注册表」
    由调用方按次传入，本类不持有任何全局表。

    唯一持有的状态是**容错策略**（``strictness``，见 :mod:`.strictness`）：
    它是「读方向失败怎么办」的单一决策点。``to_typed`` / ``coerce_native``
    还允许**按次覆盖**（不给就用实例策略），便于单点排错与测试；写方向
    （``to_text``）不接受该参数——它不该有容错档位（C5）。
    """

    #: 注册表键（与后端同名，便于排查「哪个 codec 在处理这个值」）
    name = "ini"

    __slots__ = ("_strictness",)

    def __init__(self, *, strictness: Strictness = DEFAULT_STRICTNESS) -> None:
        if not isinstance(strictness, Strictness):
            raise ValueError(
                f"IniValueCodec: strictness must be a Strictness member, "
                f"got {strictness!r} ({type(strictness).__name__})"
            )
        self._strictness = strictness

    @property
    def strictness(self) -> Strictness:
        """读方向的容错级别（装配层按 ``ConfigSpec.strictness`` 选定）。"""
        return self._strictness

    def __repr__(self) -> str:
        return f"IniValueCodec(strictness={self._strictness.value})"

    def to_typed(
            self,
            raw: str,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            strictness: Strictness | None = None,
    ) -> Any:
        """文本 → 声明类型的值。"""
        return _convert(
            raw, declared, _as_dict(converters), _level(strictness, self),
        )

    def coerce_native(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            strictness: Strictness | None = None,
    ) -> Any:
        """原生值（JSON 已解析）→ 声明类型的值。"""
        return _convert_dict_item(
            value, declared, _as_dict(converters), _level(strictness, self),
        )

    def to_text(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            serializers: Mapping[Any, Callable[[Any], str]] | None = None,
    ) -> str:
        """typed 值 → 文本（与 :meth:`to_typed` 对称）。"""
        return _deconvert(
            value, declared, _as_dict(converters), _as_dict(serializers),
        )


def _as_dict(table: Mapping[Any, Any] | None) -> dict[Any, Any] | None:
    """``None`` 原样返回（转换函数用它判断「有没有注册表」）。"""
    if table is None:
        return None
    return table if isinstance(table, dict) else dict(table)


def _level(
        strictness: Strictness | None,
        codec: "IniValueCodec",
) -> Strictness:
    """按次覆盖优先，否则用 codec 实例的策略。"""
    return codec.strictness if strictness is None else strictness


def _union_failure(
        raw: Any,
        converter: Any,
        strictness: Strictness,
        *,
        optional: bool,
        cause: BaseException | None = None,
) -> Any:
    """Union / Optional 全部分支失败时按级别分流（**唯一**的决策点）。

    ``STRICT``：一律抛。``TOLERANT``：``Optional[X]`` 回落 ``None``，普通
    ``Union`` 抛。``LEGACY``：一律回落 ``None``（历史行为）。

    ``optional`` 是「声明里含 ``None``（即 ``Optional[X]``）」——**不是**「这个值
    恰好是 None」。后者在进来之前就被拦下了（空串 / ``None`` 一律映射成
    ``None``，那是「没写」，不是转换失败）。

    ``LEGACY`` 只为迁移期保留：``TODO(remove in 0.x+1)``，与
    ``strictness.DEFAULT_STRICTNESS`` 的切换计划一起删。
    """
    if strictness is Strictness.LEGACY:
        logger.trace(
            "[_convert] Union conversion failed, returning None (LEGACY)"
        )
        return None
    if strictness is Strictness.TOLERANT and optional:
        logger.trace(
            "[_convert] Optional conversion failed, falling back to None "
            "(TOLERANT)"
        )
        return None
    raise ValueError(
        f"failed to convert {raw!r} to {converter!r}: "
        f"no matching type in the union (strictness={strictness.value})"
    ) from cause


# ===========================================================================
# 以下为转换原语（``IniValueCodec`` 的实现细节，不对外）
# ===========================================================================

# noinspection PyNoneFunctionAssignment
def _json_object(raw: str) -> dict:
    """dict 型配置值的 INI 表示：一个 JSON 对象（空串 = 空 dict）。

    与 ``_deconvert`` 里的 ``json.dumps`` 对称，保证「写出去的能读回来」。
    """
    text = raw.strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"expected a JSON object for a dict value, got {raw!r}"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(
            f"expected a JSON object for a dict value, got "
            f"{type(value).__name__}: {raw!r}"
        )
    return value


_CONTAINER_ORIGINS = (list, tuple, dict, set, frozenset)


def _json_nodes(raw: str):
    """``raw`` 是一个 JSON 数组时返回元素列表，否则返回 None。

    专门用来表达「元素本身是容器」的序列（``list[list[int]]``、
    ``list[dict[str, int]]``）——这种结构用逗号分隔根本表示不了。
    """
    text = raw.strip()
    if not text.startswith("["):
        return None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) else None


def _is_container_type(typ: Any) -> bool:
    """声明的类型本身是容器（``list[X]`` / ``dict[str, X]`` / ...）时 True。"""
    if typ is dict or typ is list or typ is tuple or typ is set:
        return True
    return get_origin(typ) in _CONTAINER_ORIGINS


def _needs_json_escape(text: str) -> bool:
    """逗号分隔装不下这个元素 → 序列必须改用 JSON 数组表达。

    ``",".join`` / ``split(",")`` 是有损的：元素里带逗号、首尾空白（会被
    ``strip()`` 吃掉）、空串、或以 ``[`` 开头（读取侧会当成 JSON 数组）都会
    破坏往返。``QKeySequence("Ctrl+,")`` 就是第一个真实受害者。
    """
    if text == "" or "," in text:
        return True
    if text != text.strip():
        return True
    return text.startswith("[")


# 默认 repr 形如 "<pkg.Cls object at 0x7f...>"，局部类还带 "<locals>"
_OBJECT_REPR_RE = re.compile(r"^<.+\bat 0x[0-9a-fA-F]+>$")


def _looks_like_object_repr(text: str) -> bool:
    """``str(value)`` 是不是「默认对象 repr」——那种文本写出去必然读不回来。"""
    return bool(_OBJECT_REPR_RE.match(text.strip()))


def _json_plain(value: Any) -> Any:
    """把 typed 值降成 JSON 原生形态（嵌套容器递归，其余非标量 str 化）。"""
    if isinstance(value, Mapping):
        return {str(k): _json_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_plain(v) for v in value]
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)


def _convert_dict_item(
        value: Any,
        typ: Any,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]],
        strictness: Strictness = DEFAULT_STRICTNESS,
) -> Any:
    """把 JSON 解析出的值按声明的 key / value 类型收敛（容器内部递归）。

    JSON 里 value 可能是 ``["dark", "light"]`` 或 ``{"a": 1}``，所以这里
    必须往下递归泛型，否则 ``dict[str, list[Theme]]`` 里的 ``Theme`` 永远
    不会被应用（原先直接 ``return value`` 原样透传）。
    """
    if typ is Any or typ is None:
        return value

    origin = get_origin(typ)
    args = get_args(typ)

    # ── 容器：递归到内层类型 ─────────────────────────
    if (origin is dict or typ is dict) and isinstance(value, Mapping):
        if len(args) != 2:
            return {str(k): v for k, v in value.items()}
        key_type, value_type = args
        return {
            _convert_dict_item(k, key_type, custom_converters, strictness):
                _convert_dict_item(v, value_type, custom_converters, strictness)
            for k, v in value.items()
        }
    if origin in (list, tuple, set, frozenset) \
            and isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        if origin is tuple and len(args) == 2 and args[1] is ...:
            item_types = [args[0]] * len(items)
        elif origin is tuple and args:
            item_types = list(args)
        elif args:
            item_types = [args[0]] * len(items)
        else:
            item_types = None
        converted = [
            _convert_dict_item(
                item,
                item_types[i] if item_types and i < len(item_types) else None,
                custom_converters,
                strictness,
            )
            for i, item in enumerate(items)
        ]
        if origin is tuple:
            return tuple(converted)
        if origin is set:
            return set(converted)
        if origin is frozenset:
            return frozenset(converted)
        return converted

    # ── Optional / Union：先按 isinstance 选中，再退化为逐个试 ──
    if origin is Union:
        non_none = [t for t in args if t is not type(None)]
        if value is None:
            return None
        optional = len(non_none) != len(args)
        for t in non_none:
            if _matches_type(value, t):
                return _convert_dict_item(value, t, custom_converters, strictness)
        last: BaseException | None = None
        for t in non_none:
            # noinspection PyBroadException
            try:
                return _convert_dict_item(value, t, custom_converters, strictness)
            except Exception as exc:
                last = exc
                continue
        if strictness is Strictness.LEGACY:
            # TODO(remove in 0.x+1): LEGACY 之外不再有「原样透传」
            return value
        return _union_failure(
            value, typ, strictness, optional=optional, cause=last,
        )

    # ── Literal：字符串按成员原样命中，其余按成员类型转换后判等 ──
    if origin is Literal:
        if isinstance(value, str):
            return _convert_literal(value, args, custom_converters, strictness)
        if value in args:
            return value
        raise ValueError(
            f"{value!r} is not a valid value for Literal; "
            f"expected one of: {_literal_members_text(args)}"
        )

    # ── 标量 ─────────────────────────────────────────
    if isinstance(value, str):
        return _convert(value, typ, custom_converters, strictness)
    if typ is bool:
        return bool(value)
    if typ in (int, float, str):
        return _convert(str(value), typ, custom_converters, strictness)
    if custom_converters and typ in custom_converters:
        try:
            return custom_converters[typ](str(value))
        except Exception as exc:
            raise ValueError(
                f"custom converter for {typ!r} failed on {str(value)!r}: {exc}"
            ) from exc
    if isinstance(typ, type):
        # 默认回退，与 _convert 末尾保持一致：Enum / Path 子类 / 自定义类
        try:
            return typ(value)
        except Exception as exc:
            raise ValueError(
                f"failed to convert {value!r} to {typ!r}: {exc}"
            ) from exc
    return value


def _literal_members_text(members: tuple[Any, ...]) -> str:
    """``Literal`` 合法成员的报错文本（``'a', 'b'``）。"""
    return ", ".join(repr(member) for member in members)


def _convert_literal(
        raw: str,
        members: tuple[Any, ...],
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        strictness: Strictness = DEFAULT_STRICTNESS,
) -> Any:
    """把 ``raw`` 收敛成 ``Literal[...]`` 的某个成员（对称于 ``_deconvert``）。

    规则：

    - 成员是 ``str`` → 与 ``raw.strip()`` **精确**比较（不做大小写归一）；
    - 成员是 ``None`` → 空串命中（``Optional`` 风格的空值）；
    - 其余成员（``int`` / ``float`` / ``bool`` / ``Enum`` 成员 / 任何带构造
      的类型）→ 复用 ``_convert(text, type(member))`` 试转换，结果与成员相等
      即命中（``Enum`` 成员因此按 **value** 命中，与 ``EnumType(raw)`` 同源）；
    - 全不中 → ``ValueError``，消息里列出合法成员。
    """
    text = raw.strip()
    for member in members:
        if isinstance(member, str):
            if text == member:
                return member
            continue
        if member is None:
            if text == "":
                return None
            continue
        # noinspection PyBroadException
        try:
            converted = _convert(text, type(member), custom_converters, strictness)
        except Exception:  # noqa: BLE001  这个成员不匹配，继续试下一个
            continue
        # noinspection PyBroadException
        try:
            if converted == member:
                return member
        except Exception:  # noqa: BLE001  比较失败按不匹配处理
            continue
    raise ValueError(
        f"{raw!r} is not a valid value for Literal; "
        f"expected one of: {_literal_members_text(members)}"
    )


# noinspection PyNoneFunctionAssignment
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


def _matches_type(value: Any, typ: Any) -> bool:
    """``_deconvert`` 内部用：判断 value 是否属于 typ（Union 选型用）。"""
    if typ is bool:
        return isinstance(value, bool)
    if typ is int:
        return isinstance(value, int) and not isinstance(value, bool)
    try:
        return isinstance(value, typ)
    except TypeError:
        return False


def _dump_json_sequence(
        items,
        item_types=None,
        custom_converters=None,
        custom_serializers=None,
) -> str:
    """把序列写成 JSON 数组（与 ``_json_nodes`` 对称）。"""
    values = [
        _json_value(
            item,
            item_types[i] if item_types and i < len(item_types) else None,
            custom_converters,
            custom_serializers,
        )
        for i, item in enumerate(items)
    ]
    try:
        return json.dumps(values, ensure_ascii=False)
    except TypeError as exc:
        raise ValueError(
            f"list value is not JSON-serializable: {list(items)!r}"
        ) from exc


def _plain_text(value: Any, converter: Any = None) -> str:
    """``str(value)`` 兜底；只是默认 repr 时直接报错，绝不把配置写坏。

    典型受害者是 ``QKeySequence``：``str()`` 在部分版本返回 NativeText
    （macOS 上是 ``⌘S``），有的版本干脆返回 ``<... object at 0x...>``。
    这类类型必须注册 ``writer``，或实现 ``to_ini()``。
    """
    text = str(value)
    if not isinstance(value, str) and _looks_like_object_repr(text):
        name = getattr(converter, "__name__", converter) or "this type"
        raise ValueError(
            f"{name!r} has no INI text form: str(value) is {text!r}; "
            f"register a writer (register_converter({name!r}, reader, "
            f"writer=...)) or implement {name}.to_ini()"
        )
    return text


def _join_items(
        items,
        item_types,
        custom_converters,
        custom_serializers=None,
) -> str:
    """序列的 INI 形态：能逗号分隔就逗号分隔，装不下就 JSON 数组。

    与 ``_convert`` 的「先试 JSON，再逗号分隔」严格对称：
      - 元素本身是容器（``list[list[int]]``）→ JSON 数组；
      - 元素文本含逗号 / 首尾空白 / 是空串 / 以 ``[`` 开头 → JSON 数组。
        否则 ``QKeySequence("Ctrl+,")`` 这种值会被逗号吞掉，下次读回来少一项。

    item_types: 与 items 等长的类型列表，或 None（元素直接 str）。
    """
    texts = [
        _deconvert(
            item,
            item_types[i] if item_types and i < len(item_types) else None,
            custom_converters,
            custom_serializers,
        )
        for i, item in enumerate(items)
    ]
    if item_types and item_types[0] is not None \
            and _is_container_type(item_types[0]):
        return _dump_json_sequence(
            items, item_types, custom_converters, custom_serializers,
        )
    if any(_needs_json_escape(text) for text in texts):
        return _dump_json_sequence(
            items, item_types, custom_converters, custom_serializers,
        )
    return ", ".join(texts)


def _json_value(
        value: Any,
        typ: Any,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        custom_serializers: Optional[Dict[Any, Callable[[Any], str]]] = None,
) -> Any:
    """typed 值 -> JSON 原生值（容器递归，标量走 ``_deconvert`` + 标量还原）。

    与 ``_convert_dict_item`` 对称：``dict[str, list[Theme]]`` 的 value 是
    数组时就写数组，而不是字符串化的 ``"dark, light"`` 或二次编码的 JSON。
    """
    if typ is None or typ is Any:
        return _json_plain(value)
    if value is None:
        return None

    origin = get_origin(typ)
    args = get_args(typ)

    if (origin is dict or typ is dict) and isinstance(value, Mapping):
        key_type, value_type = (args[0], args[1]) if len(args) == 2 else (None, None)
        return {
            _json_value(k, key_type, custom_converters, custom_serializers):
                _json_value(v, value_type, custom_converters, custom_serializers)
            for k, v in value.items()
        }
    if origin in (list, tuple, set, frozenset) \
            and isinstance(value, (list, tuple, set, frozenset)):
        if origin is tuple and len(args) == 2 and args[1] is not ...:
            item_types = list(args)
        else:
            item_types = [args[0]] * len(value) if args else None
        return [
            _json_value(
                item,
                item_types[i] if item_types and i < len(item_types) else None,
                custom_converters,
                custom_serializers,
            )
            for i, item in enumerate(value)
        ]
    if origin is Union:
        non_none = [t for t in args if t is not type(None)]
        for t in non_none:
            if _matches_type(value, t):
                return _json_value(value, t, custom_converters, custom_serializers)
        return _json_plain(value)

    return _jsonify_scalar(
        _deconvert(value, typ, custom_converters, custom_serializers), typ,
    )


def _dump_dict(
        value: Any,
        key_type: Any = None,
        value_type: Any = None,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        custom_serializers: Optional[Dict[Any, Callable[[Any], str]]] = None,
) -> str:
    """dict 值的 INI 表示：按 key 排序的 JSON 对象，与 ``_json_object`` 对称。

    与其它分支不同，这里**会**抛 ``ValueError``：写出去却读不回来的值
    比写失败更糟（下次启动会在类型检查时炸）。调用方（``flush``）会把
    异常包成 ``ConfigError`` 并保留 dirty。
    """
    if not isinstance(value, Mapping):
        raise ValueError(
            f"expected a mapping for a dict value, got "
            f"{type(value).__name__}: {value!r}"
        )

    dumped: dict[str, Any] = {}
    for raw_key, raw_value in value.items():
        key = (
            _deconvert(raw_key, key_type, custom_converters, custom_serializers)
            if key_type is not None else str(raw_key)
        )
        if value_type is None:
            item = raw_value
        elif _is_container_type(value_type):
            # 值是容器：写原生 JSON（数组 / 对象），与读取侧的递归对称
            item = _json_value(
                raw_value, value_type, custom_converters, custom_serializers,
            )
        else:
            item = _deconvert(
                raw_value, value_type, custom_converters, custom_serializers,
            )
            # dict[str, int] 这类：_deconvert 得到的是字符串，JSON 里要还原成数字
            item = _jsonify_scalar(item, value_type)
        dumped[key] = item

    try:
        return json.dumps(dumped, ensure_ascii=False, sort_keys=True)
    except TypeError as exc:
        raise ValueError(
            f"dict value is not JSON-serializable: {value!r}"
        ) from exc


def _jsonify_scalar(value: Any, value_type: Any) -> Any:
    """``_deconvert`` 的字符串结果在不该是字符串时还原成 JSON 标量。"""
    if value_type is None or not isinstance(value, str):
        return value
    if value_type is int:
        try:
            return int(value)
        except ValueError:
            return value
    if value_type is float:
        try:
            return float(value)
        except ValueError:
            return value
    if value_type is bool:
        return value.strip().lower() in _TRUE_STRINGS
    return value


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
