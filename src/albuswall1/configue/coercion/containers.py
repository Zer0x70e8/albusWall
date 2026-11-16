#
"""泛型容器（``list`` / ``tuple`` / ``set`` / ``dict`` / ``frozenset``）的双向递归。

两处对读写分发器的调用在**函数体内**延迟 import：``_convert`` / ``_deconvert``
在 ``primitives`` 里，而 ``primitives`` 需要本模块的递归入口——模块级互相
import 会成环。函数体内 import 只在真正递归进容器时执行一次模块查找，
不改变任何转换行为。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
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

from .scalars import _is_container_type, _json_plain, _jsonify_scalar, _matches_type
from .text_safety import _needs_json_escape
from ..strictness import DEFAULT_STRICTNESS, Strictness
from .unions import (
    _convert_literal,
    _literal_members_text,
    _union_failure,
)

__all__ = [
    "_convert_dict_item",
    "_dump_json_sequence",
    "_join_items",
    "_json_value",
]

def _convert_dict_item(
        value: Any,
        typ: Any,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]],
        strictness: Strictness = DEFAULT_STRICTNESS,
) -> Any:
    from .primitives import _convert  # noqa: PLC0415  分发器在本层之上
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

def _dump_json_sequence(
        items: Any,
        item_types: Any = None,
        custom_converters: "Optional[Dict[Any, Callable[[str], Any]]]" = None,
        custom_serializers: "Optional[Dict[Any, Callable[[Any], str]]]" = None,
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

def _join_items(
        items: Any,
        item_types: Any,
        custom_converters: "Optional[Dict[Any, Callable[[str], Any]]]",
        custom_serializers: "Optional[Dict[Any, Callable[[Any], str]]]" = None,
) -> str:
    from .primitives import _deconvert  # noqa: PLC0415  分发器在本层之上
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
    from .primitives import _deconvert  # noqa: PLC0415  分发器在本层之上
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
