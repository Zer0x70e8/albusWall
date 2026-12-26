#
"""``AssetSet`` —— 一个**集合定义**：哪些资产属于它 + 按什么排序。

为什么是「值对象」而不是「scope 名字」
--------------------------------------
读路径此前按 **scope 名字** 取数据，同一个名字被索引在三张表里：

====================  ==========================================================
名字 → 可见性          ``service/view/service.py`` 的 ``_VIRTUAL``
名字 → 排序键          ``repositories/view.py`` 的 ``_SCOPE_KEY_COL``
名字 → ORDER BY 模板   ``repositories/utils/asset_order.py`` 的模板表
====================  ==========================================================

于是加一个库视图要同时改三处，而「看得见什么」和「按哪一列排」本来就是同一个
集合的两个属性（规则是**数据**，不是名字）。本模块把它们收成一组值：

    visibility  —— 哪些资产属于这个集合（见 :mod:`albuswall.dto.visibility`）
    order_key   —— 按哪一列排序（``taken_at`` / ``deleted_at``）

仓储只认 ``AssetSet``，不再认 scope 名字；「虚拟相册 / 物理相册 / 将来的用户
查询型相册」的分派全留在服务层。完整模型见 ``docs/ALBUM_QUERY.md``。

``order_key`` 同时是**列名**
----------------------------
``order_by`` 用它取 ORDER BY 模板，邻居定位拿它当 seek 的排序键列 —— 一处定义、
两处消费，因此不会出现「列表按 ``taken_at`` 排、上一张却按别的列找」这种错位
（排序契约唯一性见 ``repositories/utils/asset_order.py``）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final, Optional

from albuswall.dto.visibility import TRASH_VIEW, VISIBLE, AssetVisibility

__all__ = [
    "ORDER_KEYS",
    "ORDER_KEY_DELETED_AT",
    "ORDER_KEY_ID_ASC",
    "ORDER_KEY_ID_DESC",
    "ORDER_KEY_TAKEN_AT",
    "GROUPS_EXPAND",
    "GROUPS_FLAT",
    "GROUPS_MODES",
    "ORDER_KEY_TAKEN_AT_ASC",
    "SORT_COLUMNS",
    "SORT_COLUMN_OVERRIDES",
    "SORT_FIELD_BLOCK_POS",
    "SORT_FIELD_GROUP_ID",
    "SORT_FIELDS",
    "TRASH_SET",
    "AssetSet",
    "SortSpec",
    "SortTerm",
]

#: 拍摄时间**降序**（最新在前）—— 集合的默认顺序，也是回收站以外每个集合的默认。
ORDER_KEY_TAKEN_AT: Final[str] = "taken_at_desc"

#: 拍摄时间**升序**（最旧在前）：「按时间顺着看」的那一档。
ORDER_KEY_TAKEN_AT_ASC: Final[str] = "taken_at_asc"

#: 删除时间降序：只有回收站用（它排的是"什么时候删的"）。
ORDER_KEY_DELETED_AT: Final[str] = "deleted_at_desc"

#: 入库顺序（``assets.id`` 升序 = 先进库的先出现）。
ORDER_KEY_ID_ASC: Final[str] = "id_asc"

#: 入库顺序的逆序（后进库的先出现）。
ORDER_KEY_ID_DESC: Final[str] = "id_desc"

#: 允许的排序键。**方向写在名字里**（``_asc`` / ``_desc``）—— 方向是排序契约的
#: 一半，"按 taken_at 排"这种说法在升序/降序之间是有歧义的。
ORDER_KEYS: Final[frozenset[str]] = frozenset({
    ORDER_KEY_TAKEN_AT,
    ORDER_KEY_TAKEN_AT_ASC,
    ORDER_KEY_DELETED_AT,
    ORDER_KEY_ID_ASC,
    ORDER_KEY_ID_DESC,
})

#: 排序键 → ``assets`` 表里那一列（邻居定位 seek 用）。
_ORDER_COLUMNS: Final[dict[str, str]] = {
    ORDER_KEY_TAKEN_AT: "taken_at",
    ORDER_KEY_TAKEN_AT_ASC: "taken_at",
    ORDER_KEY_DELETED_AT: "deleted_at",
    ORDER_KEY_ID_ASC: "id",
    ORDER_KEY_ID_DESC: "id",
}

#: 升序的那几档（其余是降序）。
_ASCENDING: Final[frozenset[str]] = frozenset({
    ORDER_KEY_TAKEN_AT_ASC,
    ORDER_KEY_ID_ASC,
})

# --------------------------------------------------------------------------- #
# 排序链（``sort:`` 修饰符的落点）
# --------------------------------------------------------------------------- #
# 设计见 ``docs/SEARCH_SYNTAX.md``。``ORDER_KEYS``（单键 + 方向写在名字里）是
# 网格/相册那一层的**旧口径**，保留不动；``sort:`` 语法解析成 :class:`SortSpec`
# （一个有序的字段链），两者在 ``repositories/utils/asset_order.py`` 汇聚成同
# 一份 ORDER BY / seek 实现 —— 排序契约只有一处。

#: ``sort:`` 的字段名（含别名）→ **规范字段名**。别名只是写法，规范名是键。
SORT_FIELDS: Final[dict[str, str]] = {
    "file": "file",
    "filename": "file",
    "name": "file",
    "stem": "stem",
    "ext": "ext",
    "created": "created",
    "created_at": "created",
    "updated": "updated",
    "updated_at": "updated",
    "modified": "updated",
    "modified_at": "updated",
    "size": "size",
    "duration": "duration",
    "favorite": "favorite",
    "rating": "favorite",
    "mime": "mime",
    "uuid": "uuid",
    "taken": "taken",
    "taken_at": "taken",
    "deleted": "deleted",
    "deleted_at": "deleted",
    "id": "id",
    "random": "random",
    "rand": "random",
}

# --------------------------------------------------------------------------- #
# 组展开开关（``AssetSet.groups``）
# --------------------------------------------------------------------------- #
# 两个取值，**默认 flat**：不看组。只有显式要"把组展开成流里的连续块"的集合
# 才填 expand（网格 / 去重查找）；搜索、回收站、CLI 计数一律走默认值。
# 默认 flat 因此不只是省一次 join，而是**隔离手段**：它保证「加了组之后，
# 搜索 / 回收站 / cursor 分页的行为一字不变」。

#: 不展开组（默认）：``assets`` 表直查，组是"看不见的一层"。
GROUPS_FLAT: Final[str] = "flat"

#: 展开组：走 ``repositories/utils/item_source.py`` 的 item 源（union + 折叠）。
GROUPS_EXPAND: Final[str] = "expand"

#: 合法取值（``AssetSet.__post_init__`` 的校验白名单）。
GROUPS_MODES: Final[frozenset[str]] = frozenset((GROUPS_FLAT, GROUPS_EXPAND))

#: 展开流专用的**内部**排序字段：组 id 兜底 + 块内行号。
#: 它们不进 :data:`SORT_FIELDS`（用户可见的 ``sort:`` 白名单），所以用户拼不出
#: ``sort:sort_block_pos``；只有 ``asset_order.keys_for`` 在展开流（item 源）里
#: 往链尾追它们。链尾顺序：``id``（tie-break）→ ``sort_group_id`` →
#: ``sort_block_pos``，保证「即使部分唯一索引被绕过，块也不交错」。
SORT_FIELD_GROUP_ID: Final[str] = "sort_group_id"
SORT_FIELD_BLOCK_POS: Final[str] = "sort_block_pos"

#: 规范字段名 → ``assets`` 表里的列（**白名单**：列名只从这里来）。
SORT_COLUMNS: Final[dict[str, str]] = {
    "file": "original_name",
    "stem": "stem",
    "ext": "ext",
    "created": "created_at",
    "updated": "modified_at",
    "size": "file_size",
    "duration": "duration",
    "favorite": "is_favorite",
    "mime": "mime_type",
    "uuid": "uuid",
    "taken": "taken_at",
    "deleted": "deleted_at",
    "id": "id",
    # --- 下面两个是**内部**排序字段（展开流专用，见 SORT_COLUMN_OVERRIDES）---
    # 它们**不在** SORT_FIELDS 里，所以用户拼不出 ``sort:sort_block_pos``；
    # 只有展开流的 ``keys_for`` 会构造它们（链尾兜底：组 id + 块内行号）。
    SORT_FIELD_GROUP_ID: SORT_FIELD_GROUP_ID,
    SORT_FIELD_BLOCK_POS: SORT_FIELD_BLOCK_POS,
}

#: 展开流（item 源）里的「列名覆盖」表：``assets`` 列 → 该列在 item 源里的投影名。
#:
#: 为什么每个可排序列都要一份投影：展开流里**块内行**的排序键取的是**代表资产**
#: 的值（块的位置由代表决定），不是成员自己的值 —— 所以 ``items`` 必须同时投影
#: "成员自己的列"（``a.*``，给 DTO）与"排序用的键"（``sort_<列>``）。
#: ``id`` 尤其必须改名：item 源里的 ``id`` 是**成员自己**的 id，拿它做 tie-break
#: 会让块内行互相争位（代表行的键值在 ``sort_id``）。
SORT_COLUMN_OVERRIDES: Final[dict[str, str]] = {
    column: f"sort_{column}"
    for column in sorted(
        set(SORT_COLUMNS.values()) - {SORT_FIELD_GROUP_ID, SORT_FIELD_BLOCK_POS}
    )
}

#: 规范字段名的集合（含 ``random`` —— 它没有列，但有排序语义；含两个内部字段
#: —— 它们能构造 :class:`SortTerm`，但用户解析层（``SORT_FIELDS``）拒绝它们）。
_SORT_CANONICAL: Final[frozenset[str]] = (
    frozenset(SORT_FIELDS.values()) | frozenset(SORT_COLUMNS)
)

#: 旧 ``order:`` 键 → 等价的排序链（一个键一个方向）。
_ORDER_KEY_TERMS: Final[dict[str, tuple[tuple[str, bool], ...]]] = {
    ORDER_KEY_TAKEN_AT: (("taken", True),),
    ORDER_KEY_TAKEN_AT_ASC: (("taken", False),),
    ORDER_KEY_DELETED_AT: (("deleted", True),),
    ORDER_KEY_ID_ASC: (("id", False),),
    ORDER_KEY_ID_DESC: (("id", True),),
}


@dataclass(frozen=True, slots=True)
class SortTerm:
    """排序链上的一格：``field``（规范字段名）+ 方向。

    ``field`` 构造期过 :data:`SORT_FIELDS` 白名单——不认识的字段名在进 SQL 之前
    就死在类型边界上（与 ``AssetSet.order_key`` 校验同一条纪律）。
    """

    field: str
    descending: bool = False

    def __post_init__(self) -> None:
        if self.field not in _SORT_CANONICAL:
            raise ValueError(f"unsupported sort field: {self.field!r}")

    @property
    def column(self) -> str:
        """这个字段对应的 SQL 列名（白名单派生）。"""
        return SORT_COLUMNS[self.field]

    @property
    def is_random(self) -> bool:
        """``random`` 不是列，是 ``ORDER BY RANDOM()``。"""
        return self.field == "random"

    def to_text(self) -> str:
        """回写成 ``sort:`` 里的一个词（``-created`` / ``file``）。"""
        return f"-{self.field}" if self.descending else self.field


@dataclass(frozen=True, slots=True)
class SortSpec:
    """一条排序链：``sort:-created sort:file`` → ``[created↓, file↑]``。

    空链 = 用集合自己的默认排序（``AssetSet.order_key``）。
    """

    terms: tuple[SortTerm, ...] = ()

    def __post_init__(self) -> None:
        if len(self.terms) > 8:
            raise ValueError("sort chain is too long (max 8 terms)")

    @property
    def is_random(self) -> bool:
        """链上出现 ``random`` —— 随机顺序（不分页为 cursor、邻居定位无意义）。"""
        return any(term.is_random for term in self.terms)

    def to_text(self) -> str:
        """回写成 ``sort:… sort:…`` 一串。"""
        return " ".join(f"sort:{term.to_text()}" for term in self.terms)


@dataclass(frozen=True, slots=True)
class AssetSet:
    """一个集合的定义：可见性口径 + 排序（默认键，或显式排序链）。

    Attributes:
        visibility: 哪些资产属于这个集合。
        order_key: 默认排序键，**就是列名**；只接受 :data:`ORDER_KEYS` 里的值。
        sort: 显式排序链（``sort:`` 语法给出，覆盖 ``order_key``）；``None`` 用
            ``order_key``。两档最终都由 :func:`AssetSet.terms` 归一成同一种链。
        groups: 组展开开关。``"flat"``（默认）= 不看组，组是"不可见的一层"；
            ``"expand"`` = 把组展开成流里的**连续块**（块的位置由代表资产的
            排序键决定，块内成员按 ``sort_order, asset_id``，成员从各自原位置
            移除）。默认 flat 是隔离手段：搜索 / 回收站 / CLI 计数都自动不受
            组影响，只有显式 expand 的集合才付展开流的代价。
    """

    visibility: AssetVisibility = VISIBLE
    order_key: str = ORDER_KEY_TAKEN_AT
    sort: Optional[SortSpec] = None
    groups: str = GROUPS_FLAT

    def __post_init__(self) -> None:
        # 校验放在构造期：排序键会被拼进 SQL 的 ORDER BY / seek 条件，
        # 非法值必须在进 SQL 之前就死在类型边界上（与 order_by 的 ValueError 同源）。
        if self.order_key not in ORDER_KEYS:
            raise ValueError(f"unsupported order_key: {self.order_key!r}")
        if self.groups not in GROUPS_MODES:
            raise ValueError(f"unsupported groups mode: {self.groups!r}")

    @property
    def order_column(self) -> str:
        """默认排序的那一列（``taken_at`` / ``deleted_at`` / ``id``）。"""
        return _ORDER_COLUMNS[self.order_key]

    @property
    def descending(self) -> bool:
        """默认排序是不是降序（"大在前"）。"""
        return self.order_key not in _ASCENDING

    @property
    def terms(self) -> tuple[SortTerm, ...]:
        """**有效排序链**：显式 ``sort:`` 优先，否则由 ``order_key`` 派生。

        排序 SQL / 邻居 seek / cursor 都只读这一份 —— 一处定义、三处消费。
        """
        if self.sort is not None and self.sort.terms:
            return self.sort.terms
        return tuple(
            SortTerm(field=field, descending=descending)
            for field, descending in _ORDER_KEY_TERMS[self.order_key]
        )

    @property
    def is_random(self) -> bool:
        """这一档是不是随机排序（不保证稳定，不能走 cursor / 邻居定位）。"""
        return any(term.is_random for term in self.terms)

    def with_visibility(self, visibility: AssetVisibility) -> "AssetSet":
        """换一个可见性口径，排序不变（返回新实例，原对象不可变）。"""
        return replace(self, visibility=visibility)

    def with_order(self, order_key: str) -> "AssetSet":
        """换一个默认排序键（并把显式排序链清掉）。"""
        return replace(self, order_key=order_key, sort=None)

    def with_sort(self, sort: Optional[SortSpec]) -> "AssetSet":
        """换一条显式排序链（``None`` = 回到 ``order_key``）。"""
        return replace(self, sort=sort)

    def with_groups(self, groups: Optional[str]) -> "AssetSet":
        """换组展开开关（``None`` = 不动，返回原样的新实例）。"""
        return self if groups is None else replace(self, groups=groups)

    @property
    def expands_groups(self) -> bool:
        """这个集合要不要走展开流（item 源）。"""
        return self.groups == GROUPS_EXPAND

    def describe(self) -> str:
        """一行诊断：``order=…; allow=…; only=…; …``。"""
        sort = (
            " ".join(term.to_text() for term in self.sort.terms)
            if self.sort is not None and self.sort.terms else "-"
        )
        return (
            f"order={self.order_key}; sort={sort}; groups={self.groups}; "
            f"{self.visibility.describe()}"
        )

    def __str__(self) -> str:
        return f"AssetSet({self.describe()})"


#: 回收站集合：只看已软删的（``TRASH_VIEW`` 切片）+ 按删除时间排。
#:
#: 这是「回收站」这个集合的**唯一定义** —— ``Trash`` 虚拟相册的 spec 与
#: 「给我回收站那批 uuid」的调用方（见 ``repositories/asset.py`` 的清理示例）
#: 都用它，所以"哪些算回收站"不会有两个口径。
TRASH_SET = AssetSet(
    visibility=TRASH_VIEW,
    order_key=ORDER_KEY_DELETED_AT,
)
# 回收站刻意**不**展开组（``groups`` 用默认的 flat）：组软删不删成员行，
# 展开会把已删的组带进回收站视图，而且回收站排的是"什么时候删的"，
# 与组的块位置无关。
