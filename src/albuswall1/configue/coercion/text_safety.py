#
"""文本形态的**可回读性**：写出去的文本，下次一定读得回来。

这里是「什么时候不该用逗号分隔」「什么样的 ``str(value)`` 等于没写」这类
判断——它们既不属于标量转换，也不属于容器递归，独立成层才能被两侧共用。
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "_TRUE_STRINGS",
    "_OBJECT_REPR_RE",
    "_looks_like_object_repr",
    "_needs_json_escape",
    "_plain_text",
]

_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})

_OBJECT_REPR_RE = re.compile(r"^<.+\bat 0x[0-9a-fA-F]+>$")

def _looks_like_object_repr(text: str) -> bool:
    """``str(value)`` 是不是「默认对象 repr」——那种文本写出去必然读不回来。"""
    return bool(_OBJECT_REPR_RE.match(text.strip()))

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
