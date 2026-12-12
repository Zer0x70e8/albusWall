#
"""资产列表排序契约（单一来源）。

``ViewRepository``（scope / 相簿）与 ``TagRepository``（标签内资产）的
「资产顺序」必须完全一致，否则同一张图在不同入口的前后邻居会对不上。
排序 SQL 只在本模块维护一份，两个仓储显式 import。

契约（与 schema 的排序索引对齐）::

    active            : {p}taken_at IS NULL, {p}taken_at DESC, {p}id DESC
    offline / hidden  : 同 active（库视图按拍摄时间排，与「全部」一致）
    deleted           : {p}deleted_at IS NULL, {p}deleted_at DESC, {p}id DESC

``offline`` / ``hidden`` 是**库视图**（源离线 / 用户隐藏），它们排的是"活着的"
资产，所以复用 active 的键 —— 同一张图在「全部」和「未被挂载」里的相对位置
因此一致，翻页不会跳。

``{p}`` 是表别名前缀（``""`` 或 ``"a."``）。``id`` 作为 tie-break，
保证顺序唯一确定，索引见 ``idx_assets_active_taken_id`` /
``idx_assets_deleted_deleted_at_id``。
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "ALLOWED_PREFIXES",
    "ASSET_ORDER_SQL",
    "order_by",
]

_TAKEN_AT_ORDER: Final[str] = (
    "{p}taken_at IS NULL, {p}taken_at DESC, {p}id DESC"
)

ASSET_ORDER_SQL: Final[dict[str, str]] = {
    "active": _TAKEN_AT_ORDER,
    "offline": _TAKEN_AT_ORDER,
    "hidden": _TAKEN_AT_ORDER,
    "deleted": "{p}deleted_at IS NULL, {p}deleted_at DESC, {p}id DESC",
}

# 当前只有「整表查询」与「assets 别名 a」两种前缀；白名单防止拼接注入。
ALLOWED_PREFIXES: Final[frozenset[str]] = frozenset(("", "a."))


def order_by(scope: str, prefix: str = "") -> str:
    """返回资产列表的 ``ORDER BY`` 子句。

    Args:
        scope: ``"active"`` / ``"deleted"``。
        prefix: 表别名前缀，只能是 ``""`` 或 ``"a."``。

    Raises:
        ValueError: scope 或 prefix 不在白名单内。
    """
    if prefix not in ALLOWED_PREFIXES:
        raise ValueError(f"unsupported prefix: {prefix!r}")
    try:
        template = ASSET_ORDER_SQL[scope]
    except KeyError:
        raise ValueError(f"unsupported scope: {scope!r}") from None
    return template.format(p=prefix)
