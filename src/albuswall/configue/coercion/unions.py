#
"""``Optional`` / ``Union`` / ``Literal`` 的读方向语义。

**容错策略的唯一决策点**在这里：``_union_failure`` 按 ``Strictness`` 分流
（见 ``configue.strictness``）。其余模块不做「失败怎么办」的判断。
"""

from __future__ import annotations

import types
from typing import Any, Callable, Dict, Optional, Union

from ._trace import logger
from ..strictness import DEFAULT_STRICTNESS, Strictness

__all__ = [
    "_UNION_ORIGINS",
    "_union_failure",
    "_literal_members_text",
    "_convert_literal",
]

_UNION_ORIGINS = (Union, getattr(types, "UnionType", Union))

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

def _literal_members_text(members: tuple[Any, ...]) -> str:
    """``Literal`` 合法成员的报错文本（``'a', 'b'``）。"""
    return ", ".join(repr(member) for member in members)

def _convert_literal(
        raw: str,
        members: tuple[Any, ...],
        custom_converters: Optional[Dict[Any, Callable[[str], Any]]] = None,
        strictness: Strictness = DEFAULT_STRICTNESS,
) -> Any:
    from .primitives import _convert  # noqa: PLC0415  分发器在本层之上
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
