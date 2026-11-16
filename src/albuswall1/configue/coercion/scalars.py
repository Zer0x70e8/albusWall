#
"""标量层的原语：类型判定 + 标量 ↔ JSON 原生值的还原。

没有容器递归、没有 Union 分流——那些在 ``containers`` / ``unions``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, get_origin

from .text_safety import _TRUE_STRINGS

__all__ = [
    "_CONTAINER_ORIGINS",
    "_as_dict",
    "_matches_type",
    "_is_container_type",
    "_json_plain",
    "_jsonify_scalar",
]

_CONTAINER_ORIGINS = (list, tuple, dict, set, frozenset)

def _as_dict(table: Mapping[Any, Any] | None) -> dict[Any, Any] | None:
    """``None`` 原样返回（转换函数用它判断「有没有注册表」）。"""
    if table is None:
        return None
    return table if isinstance(table, dict) else dict(table)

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

def _is_container_type(typ: Any) -> bool:
    """声明的类型本身是容器（``list[X]`` / ``dict[str, X]`` / ...）时 True。"""
    if typ is dict or typ is list or typ is tuple or typ is set:
        return True
    return get_origin(typ) in _CONTAINER_ORIGINS

def _json_plain(value: Any) -> Any:
    """把 typed 值降成 JSON 原生形态（嵌套容器递归，其余非标量 str 化）。"""
    if isinstance(value, Mapping):
        return {str(k): _json_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_plain(v) for v in value]
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)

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
