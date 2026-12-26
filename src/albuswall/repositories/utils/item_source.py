#
"""展开流（item 源）—— 把「组」摊平成一条资产流。

为什么单开一个模块，而不是塞进 ``visibility.py``
------------------------------------------------
折叠**不是可见性**：可见性回答"哪些资产看得见"，折叠回答"看得见的资产按什么
顺序、以什么形态出现"。``visible_where`` 被统计 / 写路径 / 分类判定共用，把
``UNION ALL`` 塞进它的段序列，等于让写路径也跟着折叠（写路径永远不该知道组）。
所以本模块**复用** ``visible_where``（:func:`visible_where`，别名参数化的那一份），
自己只负责"把资产与组的成员摊平成一条流"。

一条流长什么样
--------------
::

    items = 普通行（不在任何可见组里的可见资产）
          ∪ 块行（可见组的可见成员，按 sort_order, asset_id）

块出现在**代表资产**在全局排序中的位置：块行的 ``sort_*`` 投影取的是代表的
列值（见 :data:`~albuswall.dto.asset_set.SORT_COLUMN_OVERRIDES`），所以
``ORDER BY`` 一跑，块自然落在代表那一格上，成员从各自原位置消失。

三个「语义边界」都靠 SQL 结构本身表达，不靠调用方记得：

* **代表不可见 → 散开**：``visible_groups`` 里代表要过同一份 ``visible_where``；
  代表看不见，整组就进不了 ``visible_groups``，成员于是落回普通行各自出现
  （不是整组消失）。
* **块内不可见成员直接跳过**：块行分支自己也过 ``visible_where``。
* **组软删不删成员行**：``visible_groups`` 过滤 ``g.is_deleted = 0``，所以被软删
  的组不会把它的成员拖进流里。

短路
----
库里没有可见组时，展开流的代价纯属白花（实测 20k 资产：flat 3.7ms、展开 60.7ms，
且**全软删的库照样 52.9ms**）。所以 :func:`has_visible_group_sql` 先问一句
"有没有可见组"：没有就走 flat 直查。探针与 :func:`item_source_sql` 用**同一份**
``visible_where`` —— 只看 ``g.is_deleted = 0`` 会把"组在、但代表不可见"的库
误判成"有组"，于是既付了代价又什么都不展开。

total 为什么不是 flat count
---------------------------
允许跨组之后，展开流的行数 ≠ 可见资产数（一张资产属于两个组时它出现两次）。
展开行数 = flat 资产数 **+ 冗余**，其中::

    冗余 = Σ_g |可见组 g 的可见成员| − |这些成员的并集|

（不用"每个组减 1"那种写法：成员在 flat 里本来就已经被数过一次，不是只有代表
被数过。）:func:`group_surplus_sql` 只算这一项冗余 —— 它扫的是成员表，与资产
总数无关，比再跑一遍 union 计数便宜得多。
"""

from __future__ import annotations

from typing import Optional, Sequence

from albuswall.dto.asset_set import (
    SORT_COLUMN_OVERRIDES,
    SORT_COLUMNS,
    SORT_FIELD_BLOCK_POS,
    SORT_FIELD_GROUP_ID,
)
from albuswall.dto.visibility import AssetVisibility

from .asset_order import ITEM_PREFIX
from .visibility import visible_where

__all__ = [
    "BLOCK_POS_COLUMN",
    "BLOCK_SIZE_COLUMN",
    "GROUP_UUID_COLUMN",
    "ITEM_KIND_ASSET",
    "ITEM_KIND_COLUMN",
    "ITEM_KIND_GROUP",
    "group_surplus_sql",
    "has_visible_group_sql",
    "item_source_sql",
    "sort_columns_for",
    "unit_exclusion_select",
    "unit_filter_sql",
]

#: 普通行 / 块行的 ``item_kind`` 取值（DTO 与渲染层都读这个）。
ITEM_KIND_ASSET: int = 0
ITEM_KIND_GROUP: int = 1

#: 行上的块元数据列名（id 行携带；普通行是 ``NULL``）。
GROUP_UUID_COLUMN: str = "group_uuid"
BLOCK_POS_COLUMN: str = "group_block_pos"
BLOCK_SIZE_COLUMN: str = "group_block_size"

#: 行的来源形态列（``0`` = 普通行，``1`` = 块行）。
ITEM_KIND_COLUMN: str = "item_kind"

#: 可见组的定义 —— item 源 / 短路探针 / total 增量三处**共用这一份**。
#: 代表要过与成员同一份 ``visible_where``（代表不可见 → 散开）。
_VISIBLE_GROUPS_SQL: str = """
visible_groups AS (
    SELECT g.id       AS group_id,
           g.uuid     AS group_uuid,
           p.asset_id AS rep_asset_id
      FROM groups g
      JOIN group_assets p ON p.group_id = g.id AND p.is_primary = 1
      JOIN assets a ON a.id = p.asset_id
     WHERE {where}
)"""

#: 可见组 -> 成员（不筛成员可见性；需要筛的地方自己接）。
_BLOCK_MEMBERS_SQL: str = """
block_members AS (
    SELECT m.group_id   AS group_id,
           m.asset_id   AS asset_id,
           m.sort_order AS sort_order
      FROM group_assets m
      JOIN visible_groups vg ON vg.group_id = m.group_id
)"""


def _and(*clauses: str) -> str:
    """把若干段条件拼成一个非空的布尔表达式（丢掉空段）。"""
    return " AND ".join(clause for clause in clauses if clause)


def _projections(qualifier: str, columns: tuple[str, ...]) -> str:
    """排序键投影：``<qualifier>.<assets 列> AS sort_<列>``。

    块行传 ``qualifier="rep"``（键值取代表），普通行传 ``"a"``（取自己）。

    ``columns`` 只带**这次查询真用得上**的列（排序链 + tie-break）：把 13 个可排
    序列全投出来会让两个分支各多算一堆没人读的列（20k 资产实测约 2 倍耗时）。
    """
    return ",\n           ".join(
        f"{qualifier}.{column} AS {SORT_COLUMN_OVERRIDES[column]}"
        for column in columns
    )


def _visible_group_where(visibility: Optional[AssetVisibility]) -> tuple[str, tuple]:
    """``visible_groups`` 的 WHERE（组未软删 + 代表资产可见）+ 参数。"""
    clause, params = visible_where("a", visibility)
    return _and("g.is_deleted = 0", clause), params


def has_visible_group_sql(
        visibility: Optional[AssetVisibility] = None,
) -> tuple[str, tuple]:
    """短路探针：库里**有没有**可见组（一个布尔值）。

    参数与 :func:`item_source_sql` 的 ``visible_groups`` 段同源同序 —— 两处
    对"什么算一个可见组"不会有两个口径。
    """
    where, params = _visible_group_where(visibility)
    sql = (
        "SELECT EXISTS ("
        "SELECT 1 FROM groups g "
        "JOIN group_assets p ON p.group_id = g.id AND p.is_primary = 1 "
        "JOIN assets a ON a.id = p.asset_id "
        f"WHERE {where}"
        ") AS has_group"
    )
    return sql, params


def sort_columns_for(fields: "Sequence[str]") -> tuple[str, ...]:
    """排序链用到的 ``assets`` 列（**保序去重**），给 :func:`item_source_sql` 用。

    Args:
        fields: ``SortTerm.field`` 序列（规范字段名，含 tie-break 的 ``"id"``）。

    Returns:
        需要投影的 assets 列名元组。内部字段（``sort_group_id`` /
        ``sort_block_pos``）不是 assets 列，直接跳过 —— 它们由 item 源自己算。
    """
    columns: list[str] = []
    for field in fields:
        column = SORT_COLUMNS.get(field)
        if column is None or column not in SORT_COLUMN_OVERRIDES:
            continue
        if column not in columns:
            columns.append(column)
    return tuple(columns)


def item_source_sql(
        visibility: Optional[AssetVisibility] = None,
        *,
        columns: Optional["Sequence[str]"] = None,
) -> tuple[str, tuple]:
    """返回 ``WITH ... items AS (...`` 的 CTE 片段与参数。

    调用方把片段拼在 ``SELECT`` 之前即可，之后可以像查表一样查 ``items``
    （别名前缀用 :data:`~albuswall.repositories.utils.asset_order.ITEM_PREFIX`，
    列名覆盖与尾格都在那一侧）。

    参数顺序 = SQL 里 ``?`` 出现的顺序：``visible_groups``（代表）→ 普通行
    （可见性）→ 块行（成员可见性）。

    Args:
        visibility: 可见性口径（item 源与 ``visible_groups`` 用同一份）。
        columns: 要投影的 ``assets`` 列（见 :func:`sort_columns_for`）；
            ``None`` = 全部可排序列（安全但更慢）。

    Raises:
        ValueError: ``visibility`` 里的别名不合法（由 ``visible_where`` 抛出）。
    """
    group_where, group_params = _visible_group_where(visibility)
    flat_where, flat_params = visible_where("a", visibility)
    block_where, block_params = visible_where("a", visibility)
    projected: tuple[str, ...] = (
        tuple(SORT_COLUMN_OVERRIDES) if columns is None else tuple(columns)
    )

    flat_meta = ",\n           ".join((
        f"{ITEM_KIND_ASSET} AS {ITEM_KIND_COLUMN}",
        f"NULL AS {GROUP_UUID_COLUMN}",
        f"NULL AS {BLOCK_POS_COLUMN}",
        f"NULL AS {BLOCK_SIZE_COLUMN}",
        f"NULL AS {SORT_FIELD_GROUP_ID}",
        f"0 AS {SORT_FIELD_BLOCK_POS}",
    ))
    block_meta = ",\n           ".join((
        f"{ITEM_KIND_GROUP} AS {ITEM_KIND_COLUMN}",
        f"vg.group_uuid AS {GROUP_UUID_COLUMN}",
        # ROW_NUMBER 与 COUNT OVER 各写一次：SQLite 的窗口函数不能互相引用别名，
        # 两处必须用**同一个** OVER 子句（块内序 = 代表排最前 + sort_order, asset_id）。
        "ROW_NUMBER() OVER (PARTITION BY m.group_id "
        "ORDER BY m.sort_order, m.asset_id) "
        f"AS {BLOCK_POS_COLUMN}",
        "COUNT(*) OVER (PARTITION BY m.group_id) "
        f"AS {BLOCK_SIZE_COLUMN}",
        f"vg.group_id AS {SORT_FIELD_GROUP_ID}",
        "ROW_NUMBER() OVER (PARTITION BY m.group_id "
        "ORDER BY m.sort_order, m.asset_id) "
        f"AS {SORT_FIELD_BLOCK_POS}",
    ))

    flat_where_sql = _and(
        flat_where,
        "a.id NOT IN (SELECT asset_id FROM block_members)",
    )

    sql = "".join((
        "WITH ",
        _VISIBLE_GROUPS_SQL.format(where=group_where),
        ",",
        _BLOCK_MEMBERS_SQL,
        """,
items AS (
    SELECT a.*,
           """, flat_meta, """,
           """, _projections("a", projected), """
      FROM assets a
     WHERE """, flat_where_sql, """
    UNION ALL
    SELECT a.*,
           """, block_meta, """,
           """, _projections("rep", projected), """
      FROM block_members m
      JOIN visible_groups vg ON vg.group_id = m.group_id
      JOIN assets rep ON rep.id = vg.rep_asset_id
      JOIN assets a ON a.id = m.asset_id
     WHERE """, block_where, """
)""",
    ))
    return sql, (*group_params, *flat_params, *block_params)


def group_surplus_sql(
        visibility: Optional[AssetVisibility] = None,
) -> tuple[str, tuple]:
    """展开流相对 flat 的**冗余行数**（``total`` 拆算的增量项）。

    返回``(sql, params)``，SQL 产出一行一列 ``surplus``::

        surplus = Σ_g |可见组 g 的可见成员| − |这些成员的并集|

    没有可见组 / 没有成员重叠时它恒为 0 —— 也就是说"展开流的行数等于 flat 的
    资产数"是常见情况，**不等于**才是跨组重复造成的。

    参数顺序：``visible_groups``（代表）→ 成员可见性。
    """
    group_where, group_params = _visible_group_where(visibility)
    member_where, member_params = visible_where("a", visibility)
    sql = "".join((
        "WITH ",
        _VISIBLE_GROUPS_SQL.format(where=group_where),
        """,
members AS (
    SELECT m.group_id AS group_id, m.asset_id AS asset_id
      FROM group_assets m
      JOIN visible_groups vg ON vg.group_id = m.group_id
      JOIN assets a ON a.id = m.asset_id
     WHERE """, member_where, """
)
SELECT (SELECT COUNT(*) FROM members)
     - (SELECT COUNT(*) FROM (SELECT DISTINCT asset_id FROM members)) AS surplus""",
    ))
    return sql, (*group_params, *member_params)


# --------------------------------------------------------------------------- #
# 单位序列：展开流去掉"块内多出来的行"之后剩下的那一条
# --------------------------------------------------------------------------- #
# 详情页翻页（上/下一张 + 位置）**不需要**把展开流真的算出来。展开流里每个
# 「单位」占若干连续行：普通资产占 1 行，可见组占 |可见成员| 行。而单位的顺序
# 就是「普通资产 ∪ 可见组（占位行 = 它的代表）」在一次 flat 查询里的顺序 ——
# 因为块的排位本来就由代表的排序键决定。
#
# 于是：跨单位的前后 = 单位序列上的 seek（flat 的 assets 查询），块内的前后 =
# group_assets 上按 (sort_order, asset_id) 走一步。实测（20216 资产 / 3478 组）：
# 跑一遍 item 源要 ~130ms，而 get_neighbours 一次要问四个问题 → 0.5s；走单位
# 序列四个问题加起来 ~60ms。详情页每按一次方向键都要付这个钱，所以差别就是
# "能用"和"风扇狂转"。

def unit_filter_sql(
        visibility: Optional[AssetVisibility] = None,
        *,
        column: str = "assets.id",
) -> tuple[str, tuple]:
    """「单位序列」的排除条件：**可见组的非代表成员**不算一个单位。

    返回 ``(clause, params)``，直接 ``AND`` 进 flat 的 ``assets`` 查询即可。

    两处容易写错的地方：

    * 排除的是**非代表**成员 —— 代表自己的那一行就是块的占位行（块的排位靠它
      的排序键），所以它不能被排除；
    * 但"这个成员同时又是某个组的代表"时也不能排除（跨组重复，设计 §2.8）：
      它既是 A 块里的一行，也是 B 块的占位行。少了后者，B 块会在单位序列里
      整个消失，翻页就跳过它。所以这里再补一条 ``NOT EXISTS(它是某个活着的组的
      代表)``。

    排除集用 ``NOT IN (SELECT … DISTINCT …)`` 的一次性形状（实测 12ms）；
    写成 ``NOT IN (...) OR IN (...)`` 的析取会让计划退化到 425ms（差 35 倍）。

    参数顺序 = SQL 里 ``?`` 的顺序：只有一份「代表可见性」（两个别名都是 ``a``，
    分别是"组的代表"，两次复用同一份条件）。
    """
    select = unit_exclusion_select(visibility)
    return f"{column} NOT IN ({select})", visible_where("a", visibility)[1]


def unit_exclusion_select(
        visibility: Optional[AssetVisibility] = None,
) -> str:
    """被排除的那批资产 id 的 **SELECT**（``unit_filter_sql`` 的内层）。

    单独露出来是因为调用方可能想把它铺成一条 ``WITH … AS MATERIALIZED`` ——
    一条语句里问几个问题时，排除集只算一次（实测 20k 资产从 3×12ms 变 1×12ms）。
    条件本身只有一处实现（这里），``unit_filter_sql`` 也是拼它。
    """
    rep_where, _params = visible_where("a", visibility)
    return (
        "SELECT asset_id FROM ("
        "SELECT DISTINCT m.asset_id AS asset_id"
        "  FROM group_assets AS m"
        "  JOIN groups AS g ON g.id = m.group_id AND g.is_deleted = 0"
        "  JOIN group_assets AS pr ON pr.group_id = g.id AND pr.is_primary = 1"
        "  JOIN assets AS a ON a.id = pr.asset_id"
        f" WHERE m.is_primary = 0 AND {rep_where}"
        "   AND NOT EXISTS ("
        "       SELECT 1 FROM group_assets AS gp"
        "         JOIN groups AS g2 ON g2.id = gp.group_id"
        "        WHERE gp.asset_id = m.asset_id"
        "          AND gp.is_primary = 1 AND g2.is_deleted = 0))"
    )