#
"""JSON 形态的读写原语：``dict`` 值的 JSON 对象表示、JSON 数组探测。

与 ``containers`` 的分工：这里管「一段文本是不是 JSON / 一个 dict 怎么写成
JSON 对象」，那里管「泛型容器怎么逐层递归」。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Callable, Dict, Optional

from .scalars import _is_container_type, _jsonify_scalar

__all__ = ["_json_object", "_json_nodes", "_dump_dict"]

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

def _json_nodes(raw: str) -> list[Any] | None:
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

def _dump_dict(
        value: Any,
        key_type: Any = None,
        value_type: Any = None,
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        custom_serializers: Optional[Dict[Any, Callable[[Any], str]]] = None,
) -> str:
    from .primitives import _deconvert  # noqa: PLC0415  分发器在本层之上
    from .containers import _json_value  # noqa: PLC0415  容器递归在本层之后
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
