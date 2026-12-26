#
"""资产列表排序 / 定位契约（单一来源）。

``ViewRepository``（集合 / 相簿 / 查询）与 ``TagRepository``（标签内资产）的
「资产顺序」必须完全一致，否则同一张图在不同入口的前后邻居会对不上。
排序 SQL 只在本模块维护一份，两个仓储显式 import。

两种排序入口，一套实现
----------------------
=================  ==========================================================
``order_key``      旧口径：一个键 + 方向写在名字里（``taken_at_asc`` …），
                   网格 / 相册那一层用；:class:`AssetSet` 的默认档。
``sort:`` 链       新口径：``sort:-created sort:file`` → :class:`SortSpec`，
                   查询表达式解析出来，覆盖 ``order_key``。
=================  ==========================================================

两者都经 :attr:`AssetSet.terms` 归一成同一条 ``SortTerm`` 链 —— ORDER BY、
cursor 分页、邻居 seek、候选计数四件事都读**这一条链**，所以它们不会分叉。

NULL 与 tie-break
-----------------
* 每个排序项都按 **NULL 永远排最后** 展开：``(expr IS NULL) ASC, expr 方向``
  （与历史模板 ``taken_at IS NULL, taken_at DESC, id DESC`` 逐字等价）；
* 链尾自动补一格 ``assets.id`` 作为 tie-break，方向跟最后一格一致
  （历史顺序是 ``taken_at DESC, id DESC``，保持住）；
* ``random`` 不是列，是 ``ORDER BY RANDOM()``：没有 seek key，不能走 cursor，
  邻居定位也不具意义（调用方应降级为 offset 分页）。

seek 语义（cursor 与邻居共用）
------------------------------
把「行在排序空间里的位置」看成元组：每个排序项一个分量，NULL 视为 +∞（永远
最后）。`>` / `<` 于是被**参数化**成 :func:`seek_predicate`：给定当前行的键值，
生成「严格排在它之前 / 之后」的合取-析取条件。方向、NULL、多级链全由参数决定，
调用方不再各写一份比较 SQL（旧实现把 prev/next/count 各写了一遍）。

``{p}`` 是表别名前缀（``""`` / ``"a."`` / ``"items."``），只接受白名单里的值。

展开流（item 源）的列名覆盖
----------------------------
组展开后，**块内行**的排序键取的是**代表资产**的值（块在流里的位置由代表决定），
不是成员自己的值。所以 item 源里每个可排序列都有两份：``a.<列>``（成员自己，给
DTO）与 ``sort_<列>``（排序用的键，块行取代表的值）。:func:`_expr` 因此要在 item
源里把列名换成投影名 —— 入口只有一处（:data:`_COLUMN_OVERRIDES`），且只在前缀是
:data:`ITEM_PREFIX` 时生效（flat 查询查的是 ``assets`` 表，那里没有这些投影列）。

``id`` 是这里最关键的一条：item 源的 ``id`` 是**成员自己**的 id，拿它当
tie-break 会让同一个块里的行互相争位；代表的键值在 ``sort_id`` 里。
"让 items 的列名对齐 assets" 那条省事路走不通，原因就是这个。
"""

from __future__ import annotations

from typing import Final, Sequence

from albuswall.dto.asset_set import (
    ORDER_KEYS,
    SORT_COLUMN_OVERRIDES,
    SORT_FIELD_BLOCK_POS,
    SORT_FIELD_GROUP_ID,
    AssetSet,
    SortTerm,
)

__all__ = [
    "ALLOWED_PREFIXES",
    "ITEM_PREFIX",
    "fetch_keys_clause",
    "keys_for",
    "order_by",
    "order_by_clause",
    "reverse_order_by_clause",
    "seek_predicate",
]

#: 展开流（item 源）的别名前缀。它同时是"要不要用投影列名"的开关 ——
#: 两者本来就是同一件事：item 源是唯一有 ``sort_<列>`` 投影的地方。
ITEM_PREFIX: Final[str] = "items."

# 白名单防止拼接注入：「整表查询」/「assets 别名 a」/「item 源」三种前缀。
ALLOWED_PREFIXES: Final[frozenset[str]] = frozenset(("", "a.", ITEM_PREFIX))

#: 排序链尾部的 tie-break 字段（``assets.id``：唯一、非空、有索引）。
_TIEBREAK_FIELD: Final[str] = "id"

#: item 源的列名覆盖：``assets`` 列 → item 源里的投影列名。表本身在
#: ``dto/asset_set.py``（与 item 源的 SELECT 投影同源，不抄第二份）；
#: 两个内部排序字段在 item 源里本就是投影名，映射到自身。
_COLUMN_OVERRIDES: Final[dict[str, str]] = {
    **SORT_COLUMN_OVERRIDES,
    SORT_FIELD_GROUP_ID: SORT_FIELD_GROUP_ID,
    SORT_FIELD_BLOCK_POS: SORT_FIELD_BLOCK_POS,
}

#: item 源在 tie-break 之后补的两格（顺序即 SQL 里的顺序）：
#: ``sort_group_id`` 兜底防块交错，``sort_block_pos`` 是块内行号（代表排最前）。
_ITEM_TAIL_FIELDS: Final[tuple[str, ...]] = (
    SORT_FIELD_GROUP_ID,
    SORT_FIELD_BLOCK_POS,
)


def _check_prefix(prefix: str) -> str:
    if prefix not in ALLOWED_PREFIXES:
        raise ValueError(f"unsupported prefix: {prefix!r}")
    return prefix


def _expr(term: SortTerm, prefix: str) -> str:
    """一个排序项的 SQL 列表达式（列名由白名单映射得到）。

    item 源（``prefix == ITEM_PREFIX``）里列名要过 :data:`_COLUMN_OVERRIDES`
    换成投影名 —— 块内行的排序键取代表资产的值，就靠这一步。
    """
    column = term.column
    if prefix == ITEM_PREFIX:
        column = _COLUMN_OVERRIDES.get(column, column)
    return f"{prefix}{column}"


def keys_for(asset_set: AssetSet, prefix: str = "") -> tuple[SortTerm, ...]:
    """**有效排序键链** = 排序项 + 链尾 tie-break（+ item 源的两格兜底）。

    尾格的构成取决于前缀：

    * flat（``""`` / ``"a."``）：只补一格 ``id``（历史契约
      ``taken_at DESC, id DESC``，方向跟最后一格一致）；
    * item 源（:data:`ITEM_PREFIX`）：``id`` 之后再造两格 ——
      ``sort_group_id``（块兜底，即使部分唯一索引被绕过也不交错）与
      ``sort_block_pos``（块内行号，代表排最前）。

    Args:
        asset_set: 集合定义。
        prefix: 表别名前缀；它同时决定尾格形状（见上）。

    Raises:
        ValueError: 随机排序（没有可 seek 的键）或前缀不合法。
    """
    _check_prefix(prefix)
    if asset_set.is_random:
        raise ValueError("random order has no seek key")
    terms = list(asset_set.terms)
    # tie-break 的方向跟最后一格一致：历史契约 ``taken_at DESC, id DESC``。
    descending = terms[-1].descending if terms else True
    if not terms or terms[-1].field != _TIEBREAK_FIELD:
        terms.append(SortTerm(field=_TIEBREAK_FIELD, descending=descending))
    if prefix == ITEM_PREFIX:
        # 这两格是**位置**兜底（不是用户排序），方向恒为升序；已存在就不重复补
        # （内部字段用户拼不出来，只有本函数会造）。
        for field in _ITEM_TAIL_FIELDS:
            if not any(term.field == field for term in terms):
                terms.append(SortTerm(field=field, descending=False))
    return tuple(terms)


def order_by_clause(asset_set: AssetSet, prefix: str = "") -> str:
    """``ORDER BY`` 后面那段（NULL 最后 + 链尾 tie-break）。

    Raises:
        ValueError: 前缀不在白名单内。
    """
    _check_prefix(prefix)
    if asset_set.is_random:
        return "RANDOM()"
    parts: list[str] = []
    for term in keys_for(asset_set, prefix):
        expr = _expr(term, prefix)
        parts.append(f"({expr} IS NULL) ASC")
        parts.append(f"{expr} {'DESC' if term.descending else 'ASC'}")
    return ", ".join(parts)


def reverse_order_by_clause(asset_set: AssetSet, prefix: str = "") -> str:
    """``order_by_clause`` 的**逆序**（邻居定位找"前一项"时用）。

    逆序的 NULL 也翻转：正序里 NULL=+∞ 排最后，逆序里它排最前
    （``(expr IS NULL) DESC``）—— 与直接取反整个 ORDER BY 等价。
    """
    _check_prefix(prefix)
    if asset_set.is_random:
        raise ValueError("random order has no seek key")
    parts: list[str] = []
    for term in keys_for(asset_set, prefix):
        expr = _expr(term, prefix)
        parts.append(f"({expr} IS NULL) DESC")
        parts.append(f"{expr} {'ASC' if term.descending else 'DESC'}")
    return ", ".join(parts)


def order_by(order_key: str, prefix: str = "") -> str:
    """旧口径入口：``order_key``（``taken_at_asc`` …）→ ORDER BY 片段。

    ``TagRepository`` 等旧调用点继续用它；实现就是 :func:`order_by_clause`
    作用在一个只有默认键的 :class:`AssetSet` 上 —— 模板表已经退役，不再抄第二份。

    Raises:
        ValueError: order_key 或 prefix 不在白名单内。
    """
    if order_key not in ORDER_KEYS:
        raise ValueError(f"unsupported order_key: {order_key!r}")
    return order_by_clause(AssetSet(order_key=order_key), prefix)


def fetch_keys_clause(asset_set: AssetSet, prefix: str = "") -> str:
    """SELECT 里取出「排序键值」的列清单（``expr AS k0, …``）；随机排序返回空串。

    cursor 编码与邻居 seek 都读这份键值 —— 同一份键列，两边不可能对不上。
    """
    _check_prefix(prefix)
    if asset_set.is_random:
        return ""
    return ", ".join(
        f"{_expr(term, prefix)} AS k{index}"
        for index, term in enumerate(keys_for(asset_set, prefix))
    )


def key_count(asset_set: AssetSet, prefix: str = "") -> int:
    """``fetch_keys_clause`` 产出的列数（随机排序 = 0）。

    ``prefix`` 必须与同一次查询里的 :func:`fetch_keys_clause` 一致 ——
    item 源会多出两格尾键，两边不一致的话 ``k{N}`` 就会取到不存在的列。
    """
    _check_prefix(prefix)
    if asset_set.is_random:
        return 0
    return len(keys_for(asset_set, prefix))


# --------------------------------------------------------------------------- #
# seek：把「行在排序空间里的位置」参数化
# --------------------------------------------------------------------------- #

def _term_before(expr: str, descending: bool, value) -> tuple[str, tuple]:
    """A 严格排在 cur（``value``）**之前** 的单字段条件。

    值域里 NULL 是 +∞（排最后），所以：
    * cur 是 NULL（+∞）→ 任何非 NULL 的 A 都在它前面；
    * cur 非 NULL → A 必须非 NULL 且（降序时更大 / 升序时更小）。
    """
    if value is None:
        return f"{expr} IS NOT NULL", ()
    op = ">" if descending else "<"
    return f"({expr} IS NOT NULL AND {expr} {op} ?)", (value,)


def _term_after(expr: str, descending: bool, value) -> tuple[str, tuple]:
    """A 严格排在 cur 之后 的单字段条件（与 :func:`_term_before` 对偶）。"""
    if value is None:
        return "0 = 1", ()          # cur 已经是 +∞：后面什么也没有
    op = "<" if descending else ">"
    return f"({expr} IS NULL OR {expr} {op} ?)", (value,)


def seek_predicate(
        asset_set: AssetSet,
        values: Sequence,
        *,
        before: bool,
        prefix: str = "",
) -> tuple[str, tuple]:
    """「排序键值 = ``values`` 的那一行之前 / 之后」的 SQL 条件与参数。

    逐级展开（第 i 级）：前 i-1 级相等（``IS`` —— NULL 也能比）且第 i 级严格
    在前 / 在后；各级取析取。方向、NULL 位置、链长都从 :func:`keys_for` 来，
    所以 cursor 分页与上/下一张定位是**同一份比较逻辑**。

    Args:
        asset_set: 集合定义（排序链的来源）。
        values: 一整条键值（长度 = :func:`key_count`，含 tie-break）。
        before: ``True`` = 严格在前（逆序扫描用）；``False`` = 严格在后。
        prefix: 表别名前缀。

    Raises:
        ValueError: 随机排序 / 前缀非法 / ``values`` 长度与键链不符。
    """
    _check_prefix(prefix)
    keys = keys_for(asset_set, prefix)
    if len(values) != len(keys):
        raise ValueError(
            f"seek values mismatch: expected {len(keys)}, got {len(values)}")

    parts: list[str] = []
    params: list = []
    for index, term in enumerate(keys):
        expr = _expr(term, prefix)
        head: list[str] = []
        head_params: list = []
        for previous in range(index):
            previous_expr = _expr(keys[previous], prefix)
            head.append(f"{previous_expr} IS ?")
            head_params.append(values[previous])
        compare, compare_params = (
            _term_before if before else _term_after
        )(expr, term.descending, values[index])
        parts.append("(" + " AND ".join((*head, compare)) + ")")
        params.extend(head_params)
        params.extend(compare_params)
    return "(" + " OR ".join(parts) + ")", tuple(params)
