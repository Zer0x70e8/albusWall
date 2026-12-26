#
"""相簿（专辑）视图仓储（只读）。

接口契约（P1 收敛）：
    · 所有面向资产的公开方法只接受 uuid、只返回 uuid；``assets.id``
      仅作为内部索引 seek / tie-break 使用。
    · uuid 入参统一收 ``UUID | str``：``UUID`` 是 DTO 侧口径，``str`` 是
      历史调用点口径，绑定前一律过 ``as_uuid_str``（见
      ``repositories/utils/sql_helpers.py``）。
    · uuid 出参统一为 ``UUID``（与 DTO 的 UUID 统一契约对齐），列表形式
      为 ``list[UUID]``。
    · 所有「资产列表」ORDER BY 从 ``repositories/utils/asset_order.py``
      单点派生，保证 scope / 相簿 / 标签三处的「上/下一张」顺序一致。
      **唯一例外**是封面兜底（``get_newest_member_asset`` / ``_cover_uuid_expr``）：
      它按「加入相簿的时间」倒序，与网格顺序是两件事（见那两处的 docstring）。
    · 写操作（收藏 / 软删 / 恢复 / 硬删 / 相簿成员）见 ``AssetRepository``。
    · 行 → DTO 一律走 ``DTO.from_row``（``_fetch_one_dto`` /
      ``_fetch_all_dtos``），仓储不再手拼 DTO。

可见性参数（``visibility``）
----------------------------
每个读资产的公开方法都收一个 ``visibility: AssetVisibility``：

* ``None``（默认）= 默认口径``VISIBLE``：软删 / 源删除 / 用户隐藏 / 拔盘全藏；
* ``AssetVisibility.TRASH``      回收站（调用方口径：已删除的也给我看）；
* ``AssetVisibility.TRASH_VIEW`` 回收站**集合**口径（只看已软删的）；
* ``AssetVisibility.ALLOW_ALL``  什么都不藏（诊断 / 后台维护）。

条件本身不在这里拼：``utils/visibility.visible_where`` 是唯一实现，第 4 段
（源离线）需要运行时快照，所以它返回 ``(clause, params)`` 而不是一个字符串。
仓储只负责把这份 params 和它自己的参数按 SQL 顺序拼起来 —— 参数的**顺序**
是本文件唯一需要小心的地方，因此每条语句都在紧邻处拼 ``params``。

为什么默认由调用方决定而不是仓储自己藏：写路径（恢复 / 移入相簿 / 撤销）
也用这些读方法，如果仓储把"拔盘"当默认事实，"盘刚好拔着"就会变成"资产
凭空不存在"。

集合读（``AssetSet``）
----------------------
"哪些资产属于这个集合 + 按哪一列排"由
:class:`~albuswall.dto.asset_set.AssetSet` 一个值说清：``visibility`` 带可见性
口径**和成员切片**（相册成员也是切片 —— ``AssetVisibility.member_album_uuids``），
``order_key`` 带排序键。

因此「按 scope 取」与「按相册取」不再是两族方法：虚拟相册、物理相册、将来
的用户查询型相册都走 :meth:`ViewRepository.list_assets` /
:meth:`list_asset_uuids` / :meth:`get_cover_asset` / :meth:`count_assets` /
:meth:`get_neighbours`，分派留给服务层。**例外**是物理相册的封面兜底
（:meth:`get_newest_member_asset`：按"加入相册的时间"倒序）与显式封面
（:meth:`get_album_cover`：``albums.cover_asset_id``）—— 它们排的不是网格顺序。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence
from uuid import UUID

from albuswall.common.constants.albums import (
    TRASH_ALBUM_UUIDS,
    VIRTUAL_ALBUM_UUIDS,
)
from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.album import Album, Asset
from albuswall.dto.asset_set import AssetSet, ORDER_KEY_TAKEN_AT
from albuswall.dto.item import ItemRow
from albuswall.dto.query_ast import Node as Condition
from albuswall.dto.utils import to_uuid
from albuswall.dto.visibility import ALLOW_ALL, AssetVisibility

from .base import BaseRepository
from .utils.asset_order import (
    ITEM_PREFIX,
    fetch_keys_clause,
    key_count,
    keys_for,
    order_by_clause,
    reverse_order_by_clause,
    seek_predicate,
)
from .utils.item_source import (
    BLOCK_POS_COLUMN,
    BLOCK_SIZE_COLUMN,
    GROUP_UUID_COLUMN,
    group_surplus_sql,
    has_visible_group_sql,
    item_source_sql,
    sort_columns_for,
    unit_exclusion_select,
    unit_filter_sql,
)
from .utils.query_expr import compile_condition
from .utils.sql_helpers import as_uuid_str, chunked, placeholders
from .utils.visibility import visible_where


def _safe_uuid(value: UUIDLike) -> Optional[UUID]:
    """把 uuid / 字符串安全解析成 ``UUID``；非法输入返回 ``None``（不抛）。

    系统相册判定 / 相册存在性判定都宁愿回答 ``False`` 也不抛——传入
    垃圾 uuid 是调用方的输入问题，不该让一个布尔判定炸掉整条写路径。
    """
    try:
        return to_uuid(value)
    except (ValueError, AttributeError, TypeError):
        return None


# noinspection SpellCheckingInspection
class ViewRepository(BaseRepository):
    """相簿（专辑）视图仓储（只读）。

    **只读**：写操作见 ``AssetRepository``。

    职责边界：
        · 虚拟相册（scope = active / deleted）的封面、列表、邻居；
        · 物理相簿的元信息、封面、成员列表、邻居；
        · 单个资产的 DTO / 磁盘路径 / 邻居定位。
    """

    # ---------------- 可见性条件（每次现算，别缓存） ----------------
    # 条件不能做成类常量：``visibility`` 带着运行时快照（当前离线源），
    # 而且放行集合会随调用方变化。
    @staticmethod
    def _and(where: str, clause: str) -> str:
        """``where`` 之后接一段条件（任一段为空都不留下悬空的 AND）。

        展开流里"外层 WHERE"经常是空串（可见性已经在 item 源的 CTE 里筛过了），
        那时 ``_and("", "uuid = ?")`` 必须给出 ``"uuid = ?"`` 而不是 ``" AND uuid = ?"``。
        """
        if not where:
            return clause
        return f"{where} AND {clause}" if clause else where

    @classmethod
    def _where_clause(cls, where: str) -> str:
        """整段 ``WHERE ...``；条件为空（``ALLOW_ALL``）时给恒真条件。

        为什么不是直接省掉 ``WHERE``：调用方是 f-string 拼 SQL，
        少一段就得在每处再写一次分支；``1 = 1`` 让"没有条件"和"有条件"
        走同一条拼接路径，代价只是优化器里一个恒真谓词。
        """
        return f"WHERE {where}" if where else "WHERE 1 = 1"

    @classmethod
    def _album_scope_where(
            cls, album_uuid: UUIDLike, visibility: Optional[AssetVisibility],
    ) -> tuple[str, tuple]:
        """物理相簿的 WHERE（相簿自身可见 + 成员资产的可见性）。

        只给**封面兜底**（:meth:`get_newest_member_asset`）用：它要 JOIN
        ``album_assets`` 才能按「加入相册的时间」排。网格 / 翻页 / 计数走
        :class:`AssetSet` 那一族（成员关系是 ``member_album_uuids`` 切片）。
        """
        clause, clause_params = visible_where("a", visibility)
        where = "al.uuid = ? AND al.is_deleted = 0"
        # 相簿 uuid 参数在前，可见性参数在后（第 4 段的 NOT IN 在末尾）。
        where = cls._and(where, clause)
        return where, (as_uuid_str(album_uuid), *clause_params)

    # ---------------- 集合读的来源（flat assets / 展开流 items） ----------------
    # 这一族（``list_*`` / ``get_cover_asset`` / 邻居定位）的 FROM 有两种来源：
    #
    # * **flat**：``assets`` 表直查（默认，组是看不见的一层）；
    # * **展开流**：``utils/item_source`` 的 ``items`` CTE（组摊平成连续块）。
    #
    # 选哪一条只看 :attr:`AssetSet.groups` + 库里有没有可见组（短路）。所有调用点
    # 都走 :meth:`_read_source` 这一个入口 —— 排序 / 键值 / seek 在两条来源上用的是
    # **同一份** ``asset_order``（只换列名与前缀），所以"列表按一列排、上一张按
    # 另一列找"这种错位在两种来源下都不可能出现。

    def _has_visible_group(self, asset_set: AssetSet) -> bool:
        """库里有没有**可见**组（短路探针，见 ``item_source`` 模块文档）。

        没有组时展开流的代价纯属白花，所以先问一句；探针复用与展开流同一份
        ``visible_where``，只看 ``groups.is_deleted`` 会把"组在、代表不可见"
        误判成有组。
        """
        sql, params = has_visible_group_sql(asset_set.visibility)
        row = self._fetchone(sql, params)
        return bool(row and row["has_group"])

    def _read_source(
            self,
            asset_set: AssetSet,
            where: str = "",
            params: tuple = (),
            *,
            expand: bool = True,
    ) -> tuple[str, str, str, tuple, str]:
        """选来源并返回 ``(cte, from_sql, where_sql, params, prefix)``。

        * ``cte``      —— 拼在 ``SELECT`` 之前的 ``WITH ...`` 片段（flat 为空串）；
        * ``from_sql`` —— ``FROM assets`` / ``FROM items``；
        * ``where_sql``—— 外层的 WHERE 条件（**不含** ``WHERE`` 关键字）；展开流是
          空串 —— 可见性已经在 CTE 里筛过了，外面再筛一遍就成了两套口径；
        * ``params``   —— 与 ``where_sql`` 配套的绑定值，顺序与 SQL 里 ``?`` 一致；
        * ``prefix``   —— 交给 ``asset_order`` 的前缀；它同时决定列名覆盖与尾格
          （见 ``asset_order._COLUMN_OVERRIDES`` / ``keys_for``）。

        Args:
            expand: 允不允许走展开流。**带查询条件（搜索）时必须传 False** ——
                条件只在外层 WHERE 上，展开流的 CTE 里没有它的位置。查询那一族
                （``list_query`` / ``count_query`` / ``get_neighbours``）传的就是
                ``condition is None``：没有条件才按集合自己的 ``groups`` 开关走。
        """
        if (expand
                and asset_set.expands_groups
                and self._has_visible_group(asset_set)):
            cte, cte_params = item_source_sql(
                asset_set.visibility, columns=self._item_columns(asset_set))
            return cte, "FROM items", "", cte_params, ITEM_PREFIX
        return "", "FROM assets", where, params, ""

    @staticmethod
    def _item_columns(asset_set: AssetSet) -> tuple[str, ...]:
        """这次查询要在 item 源里投影哪些 ``sort_*`` 列。

        = 排序链用到的 assets 列 + tie-break（``id``）；随机排序没有链，只投
        ``id``（``ORDER BY RANDOM()`` 一个 ``sort_*`` 都不读）。少投的列不参与
        计算，20k 资产实测比"全投"快近一倍。
        """
        if asset_set.is_random:
            return ("id",)
        return sort_columns_for(
            term.field for term in keys_for(asset_set, ITEM_PREFIX))

    # ==================================================================
    # 集合读（虚拟相册 / 物理相册 / 将来的用户查询型相册 —— 只有这一族）
    # ==================================================================

    def get_cover_asset(self, asset_set: AssetSet) -> Optional[Asset]:
        """集合的**首项**资产（虚拟相册的封面 / 网格第一张）。

        排序与网格同源（``order_key``）。物理相册的显式封面不在这里：它走
        :meth:`get_album_cover`（``albums.cover_asset_id``），没有显式封面时
        的兜底走 :meth:`get_newest_member_asset`。
        """
        where, params = visible_where("", asset_set.visibility)
        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where, params)
        return self._fetch_one_dto(
            Asset,
            f"{cte} SELECT * {from_sql} {self._where_clause(where_sql)} "
            f"ORDER BY {order_by_clause(asset_set, prefix)} LIMIT 1",
            src_params,
        )

    def list_assets(
            self,
            asset_set: AssetSet,
            offset: int = 0,
            limit: int = 100,
    ) -> list[Asset]:
        """按唯一确定顺序分页获取集合内资产 DTO。

        排序读 ``asset_set.order_key``（默认 ``taken_at``，回收站 ``deleted_at``），
        与 :meth:`list_asset_uuids` / :meth:`get_neighbours` 完全同源。

        TODO(P2): 大 OFFSET 后续可改为 cursor 分页。
        """
        where, params = visible_where("", asset_set.visibility)
        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where, params)
        return self._fetch_all_dtos(
            Asset,
            f"{cte} SELECT * {from_sql} {self._where_clause(where_sql)} "
            f"ORDER BY {order_by_clause(asset_set, prefix)} "
            f"LIMIT ? OFFSET ?",
            (*src_params, limit, offset),
        )

    def _query_where(
            self, asset_set: AssetSet, condition: Optional[Condition],
    ) -> tuple[str, tuple]:
        """集合可见性 + 查询条件（两段拼在同一个 ``WHERE`` 里）。

        参数顺序 = SQL 里 ``?`` 的顺序：可见性那几段在前（``visible_where``），
        查询条件在后（``compile_condition``）—— 与两段各自产出的顺序一致。
        """
        clause, params = visible_where("", asset_set.visibility)
        extra, extra_params = compile_condition("", condition)
        if extra:
            clause = self._and(clause, extra)
            params = (*params, *extra_params)
        return clause, params

    def list_query(
            self,
            asset_set: AssetSet,
            condition: Optional[Condition] = None,
            offset: int = 0,
            limit: int = 100,
            after: Optional[Sequence] = None,
            with_keys: bool = False,
    ) -> "list[Asset] | tuple[list[Asset], Optional[tuple]]":
        """按查询条件取一页资产（``AssetSet`` 定集合口径与顺序，``condition`` 叠条件）。

        与 :meth:`list_assets` 同一个排序契约 —— 搜索出来的顺序就是集合的顺序，
        不是另起一套。

        **带查询条件时永远 flat**：条件只落在最外层的 WHERE 上，展开流的 CTE 没有
        它的位置（见 :meth:`_read_source` 的 ``expand`` 参数）；``groups:expand``
        与条件同时出现由服务层直接拒绝（``service/query``）。**没有条件**时则与
        :meth:`list_assets` 完全同源 —— 集合是展开流就走 item 源，排序链、
        cursor 键、seek 条件都换成 item 源的那一份（``prefix=ITEM_PREFIX``）。

        分页两档（参数化，不新开方法）：

        * ``after`` 给了 = **cursor 分页**：用 :func:`seek_predicate` 取"严格排在
          这些键值之后"的行（``offset`` 被忽略）；
        * ``after`` 为 ``None`` = 老口径 ``LIMIT/OFFSET``。

        ``with_keys=True`` 时返回 ``(items, 最后一行的排序键值)`` —— 键值由
        ``fetch_keys_clause`` 从**同一份**排序链取，服务层拿它编 cursor，不会与
        排序对不上。随机排序没有键值（返回 ``None``）。

        Raises:
            ValueError: ``after`` 长度与排序链不符 / 随机排序 + cursor。
        """
        where, params = self._query_where(asset_set, condition)
        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where, params, expand=condition is None)
        order_sql = order_by_clause(asset_set, prefix)
        keys_sql = fetch_keys_clause(asset_set, prefix)

        if after is not None:
            if asset_set.is_random:
                raise ValueError("random order cannot be paged by cursor")
            predicate, predicate_params = seek_predicate(
                asset_set, after, before=False, prefix=prefix)
            where_sql = self._and(where_sql, predicate)
            src_params = (*src_params, *predicate_params)
            offset = 0

        select = "SELECT *" + (f", {keys_sql}" if keys_sql else "")
        rows = self._fetchall(
            f"{cte} {select} {from_sql} {self._where_clause(where_sql)} "
            f"ORDER BY {order_sql} "
            f"LIMIT ? OFFSET ?",
            (*src_params, int(limit), int(offset)),
        )
        items = [Asset.from_row(row) for row in rows]
        if not with_keys:
            return items
        keys = None
        if rows and keys_sql:
            last = rows[-1]
            keys = tuple(
                last[f"k{index}"]
                for index in range(key_count(asset_set, prefix)))
        return items, keys

    def count_query(
            self,
            asset_set: AssetSet,
            condition: Optional[Condition] = None,
    ) -> int:
        """查询命中的**展示行数**（与 :meth:`list_query` 同一口径，**不受 cursor 影响**）。

        就是 :meth:`count_items`：展开流时是"可见资产数 + 跨组冗余"（一张资产
        属于两个组就多一行），flat / 带条件时是可见资产数。两个数必须同一把尺子，
        否则网格的"共 N 张"与翻页的边界对不上。
        """
        return self.count_items(asset_set, condition)

    def list_asset_uuids(self, asset_set: AssetSet) -> list[UUID]:
        """集合内所有资产 uuid（同 WHERE / ORDER BY 契约）。

        展开流下**可能重复**（一张资产属于两个组时它在两个块里各出现一次，见
        设计 §2.8）—— 调用方按行定位时不要假设 uuid 唯一，用
        :meth:`list_item_rows` 的 ``row_key``。
        """
        where, params = visible_where("", asset_set.visibility)
        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where, params)
        rows = self._fetchall(
            f"{cte} SELECT uuid {from_sql} {self._where_clause(where_sql)} "
            f"ORDER BY {order_by_clause(asset_set, prefix)}",
            src_params,
        )
        return [to_uuid(row["uuid"]) for row in rows]

    def list_item_rows(self, asset_set: AssetSet) -> list[ItemRow]:
        """集合内**每一行**的身份 + 块元数据（与 :meth:`list_asset_uuids` 同源）。

        顺序 / 数量与 ``list_asset_uuids`` / ``list_assets`` **完全一致**（同一条
        item 源、同一个 ORDER BY），差别只是每行多带了块元数据（普通行的块元数据
        是 NULL，flat 集合于是全部退化成"普通行"）。

        这是 UI 的定位键来源：``row_key`` 才是行的唯一标识（见
        :class:`albuswall.dto.item.ItemRow`）。
        """
        where, params = visible_where("", asset_set.visibility)
        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where, params)
        if prefix == ITEM_PREFIX:
            meta = (
                f"item_kind, {GROUP_UUID_COLUMN}, {BLOCK_POS_COLUMN}, "
                f"{BLOCK_SIZE_COLUMN}"
            )
        else:
            # flat：没有块这回事，按普通行补齐列（DTO 的 from_row 是同一份实现）
            meta = (
                "0 AS item_kind, NULL AS group_uuid, "
                "NULL AS group_block_pos, NULL AS group_block_size"
            )
        rows = self._fetchall(
            f"{cte} SELECT uuid, {meta} {from_sql} "
            f"{self._where_clause(where_sql)} "
            f"ORDER BY {order_by_clause(asset_set, prefix)}",
            src_params,
        )
        return [ItemRow.from_row(row) for row in rows]

    # ==================================================================
    # 相册
    # ==================================================================

    def list_albums(self) -> list[Album]:
        """所有未被软删除的相簿 DTO（``album:`` 按名字匹配用）。

        一个库的相簿通常几十个：按名字 / glob / 正则在服务层内存里筛，
        比每个条件查一次库简单，也不会漏掉"逻辑相册名"这种变体。
        """
        return self._fetch_all_dtos(
            Album,
            "SELECT * FROM albums WHERE is_deleted = 0 "
            "ORDER BY sort_order ASC, id ASC",
        )

    def list_album_uuids(self) -> list[UUID]:
        """所有未被软删除的相簿 uuid（按 sort_order, id 排序）。"""
        rows = self._fetchall(
            """
            SELECT uuid
              FROM albums
             WHERE is_deleted = 0
             ORDER BY sort_order ASC, id ASC
            """
        )
        return [to_uuid(row["uuid"]) for row in rows]

    @staticmethod
    def _cover_uuid_expr(
            visibility: Optional[AssetVisibility],
    ) -> tuple[str, tuple]:
        """相簿 DTO 的「封面 uuid」表达式 + 配套参数（COALESCE：显式 → 最新加入）。

        优先级与 :meth:`get_album_cover` / :meth:`get_newest_member_asset` 一致：

        1. ``albums.cover_asset_id`` 指向的显式封面（外层 LEFT JOIN 的 ``cover``）；
        2. 相簿里**最新加入**的可见成员（``album_assets.added_at DESC,
           asset_id DESC``，别名 ``asset``）；
        3. 都没有 → NULL。

        排序刻意不用列表契约（``asset_order`` 的 ``taken_at DESC``）：相簿卡片 /
        页头要的是"最近放进来的那张"，与网格顺序是两件事。

        参数顺序：本子查询写在 SELECT 列表里，**先**于 FROM / JOIN 的 ``?``，
        所以调用方必须把返回的 params 拼在 ``visible_where("cover", …)`` 之前。
        """
        clause, params = visible_where("asset", visibility)
        where = clause or "1 = 1"
        return (
            "COALESCE(cover.uuid, ("
            "SELECT asset.uuid"
            "  FROM album_assets AS aa"
            "  JOIN assets AS asset ON asset.id = aa.asset_id"
            f" WHERE aa.album_id = a.id AND {where}"
            " ORDER BY aa.added_at DESC, aa.asset_id DESC"
            " LIMIT 1))",
            params,
        )

    def get_album(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Album]:
        """按 uuid 获取未被软删除的相簿 DTO。

        封面语义：显式封面（``cover_asset_id``）优先，没有就取相簿里**最新加入**
        的可见成员（见 :meth:`_cover_uuid_expr`）。可见性条件作为 LEFT JOIN 的
        ON 条件 —— 封面不可见只会让 ``cover_uuid`` 落到兜底 / NULL，**不会**过滤
        整行相簿（相簿是用户组织行为，不该因为封面所在盘拔了就从列表里消失）。
        """
        clause, clause_params = visible_where("cover", visibility)
        cover_where = clause or "1 = 1"
        # 参数顺序 = SQL 里 ``?`` 的出现顺序：SELECT 列表里的封面子查询在最前。
        cover_expr, cover_expr_params = self._cover_uuid_expr(visibility)
        return self._fetch_one_dto(
            Album,
            f"""
            SELECT a.uuid,
                   a.title,
                   a.description,
                   {cover_expr} AS cover_uuid,
                   a.album_type AS type,
                   a.created_at,
                   a.modified_at
              FROM albums AS a
              LEFT JOIN assets AS cover
                     ON cover.id = a.cover_asset_id
                    AND {cover_where}
             WHERE a.uuid = ?
               AND a.is_deleted = 0
            """,
            (*cover_expr_params, *clause_params, as_uuid_str(album_uuid)),
        )

    def find_album_by_title(
            self,
            title: str,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Album]:
        """按**标题**找一张未软删的相簿；同名取 ``sort_order, id`` 最小的一张。

        为什么标题不是唯一键：``albums`` 允许同名（"2024 精选"可以有两张），
        所以这里返回"第一张"。用途是导入规则里的 ``"albums": ["壁纸"]`` ——
        配置只写得出标题，写不出 uuid（见 ``service/importer/actions.py``
        的 ``AlbumDirectory`` 抽象）。

        语义与 :meth:`get_album` 完全一致（同一套封面的可见性口径与兜底）。
        """
        clause, clause_params = visible_where("cover", visibility)
        cover_where = clause or "1 = 1"
        cover_expr, cover_expr_params = self._cover_uuid_expr(visibility)
        return self._fetch_one_dto(
            Album,
            f"""
            SELECT a.uuid,
                   a.title,
                   a.description,
                   {cover_expr} AS cover_uuid,
                   a.album_type AS type,
                   a.created_at,
                   a.modified_at
              FROM albums AS a
              LEFT JOIN assets AS cover
                     ON cover.id = a.cover_asset_id
                    AND {cover_where}
             WHERE a.title = ?
               AND a.is_deleted = 0
             ORDER BY a.sort_order ASC, a.id ASC
             LIMIT 1
            """,
            (*cover_expr_params, *clause_params, str(title)),
        )

    def get_album_cover(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """按相簿 uuid 获取其**显式**封面资产（相簿与资产都必须可见）。

        只认 ``albums.cover_asset_id``：相簿没设封面（或封面此刻不可见）时返回
        ``None``，兜底由 :meth:`get_newest_member_asset` 回答 —— 两个"哪张算封面"
        的口径合起来就是 :meth:`_cover_uuid_expr` 的 COALESCE。
        """
        clause, clause_params = visible_where("asset", visibility)
        where = self._and("a.uuid = ? AND a.is_deleted = 0", clause)
        # 参数顺序 = SQL 里 ``?`` 的出现顺序：相簿 uuid 在前，可见性在后。
        return self._fetch_one_dto(
            Asset,
            f"""
            SELECT asset.*
              FROM albums AS a
              JOIN assets AS asset
                     ON asset.id = a.cover_asset_id
             WHERE {where}
            """,
            (as_uuid_str(album_uuid), *clause_params),
        )

    def get_newest_member_asset(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """相簿里**最新加入**的可见资产 —— 没有显式封面时的兜底封面。

        排序是 ``album_assets.added_at DESC, asset_id DESC``：先按"加入相簿的
        时间"倒序（最近放进来的那张），同一时刻加入的用 ``asset_id`` 倒序打平
        （后入库的优先）。这与网格 / 翻页的排序契约（``asset_order`` 的
        ``taken_at DESC``）**刻意不同**：封面要的是"最新进来的"，不是"拍得最晚
        的"；与 :meth:`_cover_uuid_expr` 的子查询同源，Web / Qt / CLI 三个入口
        因此给出同一张封面。
        """
        where, params = self._album_scope_where(album_uuid, visibility)
        return self._fetch_one_dto(
            Asset,
            f"""
            SELECT a.*
              FROM album_assets AS aa
              JOIN albums AS al ON al.id = aa.album_id
              JOIN assets AS a  ON a.id = aa.asset_id
             WHERE {where}
             ORDER BY aa.added_at DESC, aa.asset_id DESC
             LIMIT 1
            """,
            params,
        )

    # ---------------- 系统相册判定 / 相册可见性 ----------------
    # 语义唯一真源：``ui/builtin/library.py`` 的 is_system_album /
    # is_trash_album（经 ViewService.get_scope + 哨兵 uuid 判定）与
    # ``common/constants/albums.py``。本次下沉到仓储，供写服务直接守卫，
    # 服务层不必 import UI 层。

    def is_system_album(self, album_uuid: UUIDLike) -> bool:
        """该 uuid 是否为**系统相册**（虚拟相册 All / Trash）。

        做什么：纯常量判定，与 ``ui/builtin/library.py::is_system_album``
        （``view_service.get_scope(uuid) is not None``）等义——虚拟相册
        有固定哨兵 uuid，且不落 ``albums`` 表。
        返回：bool。未知 / 非法 / 不存在的 uuid 一律 ``False``。
        抛：不抛。非法 uuid 字符串按"不是系统相册"处理（与 UI 现有实现
        吞掉解析异常的行为一致）。
        前置条件：无。**不查库**（虚拟相册没有对应的库行）。
        原子性：不适用（纯内存判定）。
        """
        album = _safe_uuid(album_uuid)
        return album is not None and album in VIRTUAL_ALBUM_UUIDS

    def is_trash_album(self, album_uuid: UUIDLike) -> bool:
        """该 uuid 是否为**回收站相册**（scope = ``deleted`` 的虚拟相册）。

        做什么：同 :meth:`is_system_album`，只是比较回收站哨兵集合。
        返回：bool，未知 uuid → ``False``。
        抛：不抛。
        前置条件：无。不查库。
        原子性：不适用。

        说明：回收站**也是**系统相册，两个判定都返回 True。调用方要区分
        原因时必须**先判 trash 再判 system**，否则 ``reason`` 会被
        ``"system"`` 吞掉。
        """
        album = _safe_uuid(album_uuid)
        return album is not None and album in TRASH_ALBUM_UUIDS

    def album_exists(self, album_uuid: UUIDLike) -> bool:
        """相册行是否存在（**含已软删**）。

        做什么：``SELECT 1 FROM albums WHERE uuid = ?``，不加
        ``is_deleted`` 过滤——本方法回答"有没有这一行"，可见性由
        :meth:`album_is_visible` 回答。
        返回：bool。
        抛：不抛（非法 uuid → False）。
        前置条件：无。
        原子性：单条只读查询，非事务。
        关系：替代 ``get_album(...) is not None`` 的存在性用法——后者
        带 ``is_deleted = 0`` 过滤，无法区分"不存在"与"已软删"。
        """
        album = _safe_uuid(album_uuid)
        if album is None:
            return False
        row = self._fetchone(
            "SELECT 1 FROM albums WHERE uuid = ?",
            (as_uuid_str(album),),
        )
        return row is not None

    def album_is_visible(self, album_uuid: UUIDLike) -> bool:
        """相册是否存在**且未软删**（可作写入目标 / 可列出）。

        做什么：``SELECT 1 FROM albums WHERE uuid = ? AND is_deleted = 0``。
        返回：bool。
        抛：不抛（非法 uuid → False）。
        前置条件：无。
        原子性：单条只读查询，非事务。
        关系：等价于 ``get_album(...) is not None`` 的存在性部分（不含封面
        联表开销）；语义保持一致（``get_album`` 同样过滤 ``is_deleted``）。
        """
        album = _safe_uuid(album_uuid)
        if album is None:
            return False
        row = self._fetchone(
            "SELECT 1 FROM albums WHERE uuid = ? AND is_deleted = 0",
            (as_uuid_str(album),),
        )
        return row is not None

    # ==================================================================
    # 资产 ↔ 相册（反向）
    # ==================================================================

    def list_album_uuids_for_asset(self, asset_uuid: UUIDLike) -> list[UUID]:
        """某资产**所属**的物理相簿 uuid（反向查询，按 albums 排序）。

        做什么：``album_assets`` 的资产侧视角 —— 与 :meth:`list_asset_uuids`
        （相册侧）是同一条多对多表的两端。一行
        成员关系就一个结果，所以同一张图可以出现在多个相簿里。
        返回：``list[UUID]``，按 ``albums.sort_order, id`` 升序（与
        :meth:`list_album_uuids` 同序，界面回显顺序稳定）；未知 / 非法
        uuid 返回空列表，不抛。
        口径：只排除**已软删的相簿**；资产自身的可见性（软删 / 隐藏 /
        离线）不参与 —— "这张图在哪些相册里"是组织事实，详情页即使正在
        看回收站里的图也要显示得出来。
        抛：不抛（非法 uuid → ``[]``）。
        前置条件：无。
        原子性：单条只读查询，非事务。
        """
        asset = _safe_uuid(asset_uuid)
        if asset is None:
            return []
        rows = self._fetchall(
            """
            SELECT al.uuid AS album_uuid
              FROM album_assets AS aa
              JOIN albums AS al ON al.id = aa.album_id
              JOIN assets AS a  ON a.id = aa.asset_id
             WHERE a.uuid = ?
               AND al.is_deleted = 0
             ORDER BY al.sort_order ASC, al.id ASC
            """,
            (str(asset),),
        )
        return [to_uuid(row["album_uuid"]) for row in rows]

    # ==================================================================
    # 单个资产
    # ==================================================================

    def get_asset(
            self,
            asset_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """按 uuid 取 Asset。

        默认（``visibility=None`` = ``VISIBLE``）与
        ``list_asset_uuids(AssetSet())`` / 邻居定位**完全同源**，避免
        「列表里没有、按 uuid 却能打开」的错位。

        Args:
            asset_uuid: assets.uuid。
            visibility: 可见性口径。回收站 / 恢复流程用
                ``AssetVisibility.TRASH``；后台维护与诊断用
                ``AssetVisibility.ALLOW_ALL``（什么都不藏）。
        """
        clause, clause_params = visible_where("", visibility)
        params: tuple = (as_uuid_str(asset_uuid), *clause_params)
        where = self._and("uuid = ?", clause)
        return self._fetch_one_dto(
            Asset,
            f"SELECT * FROM assets WHERE {where}",
            params,
        )

    def classify_by_uuids(
            self, asset_uuids: Sequence[UUIDLike]
    ) -> dict[str, str]:
        """一次批量查出每个 uuid 的可见性状态（G11）。

        做什么：``SELECT uuid, CASE WHEN <active 条件> THEN 'active' ELSE
        'deleted' END``，一次 ``IN (...)`` 查询（超过
        ``IN_CLAUSE_CHUNK`` 自动分片，每片一条语句）。

        **组折叠不继承此路径**：这是写路径的生命周期判定（"这一行还能不能当写
        目标"），组只是显示层的一种摆放方式，与"这行还在不在"无关。展开流只在
        读路径（:meth:`_read_source`）上起作用，永远不要把它接进来。
        口径说明（**与列表可见性刻意不同**）：这里回答的是"这一行还能不能
        当写目标"，因此只看 ``assets.is_deleted`` 与 ``ingest_source.is_deleted``
        两条**生命周期**事实；"用户主动隐藏"和"源此刻离线"都不算 —— 隐藏的
        资产照样能取消收藏、移相簿；盘拔了也照样能写主库。把它们算进
        ``deleted`` 会让撤销栈把一次正常的写操作判成"资产已删除"。

        返回：``{canonical uuid str: "active" | "deleted"}``。
        键按项目批量查询约定是 ``str(UUID)``（见
        ``repositories/utils/types.UuidKeyed``），**不含**不存在的 uuid
        ——调用方用 "键缺失" 表达 missing，不要喂 ``None``。
        抛：不抛（非法 uuid 被跳过，等价于"不存在"）。
        前置条件：无。
        原子性：只读快照（多分片之间不保证同一快照）。单条语句内一致。

        关系：新语义接口，替代"逐条 ``get_asset(...)`` 查两次"的 N+1 分类法
        （服务层 ``AssetOpsService.classify_assets`` 依赖它）。
        """
        wanted: list[str] = []
        seen: set[str] = set()
        for value in asset_uuids:
            parsed = _safe_uuid(value)
            if parsed is None:
                continue
            key = str(parsed)
            if key in seen:
                continue
            seen.add(key)
            wanted.append(key)
        if not wanted:
            return {}

        result: dict[str, str] = {}
        for chunk in chunked(wanted):
            lifecycle_where = visible_where(
                "", AssetVisibility.of(HiddenReason.USER_HIDDEN,
                                       HiddenReason.SOURCE_OFFLINE),
            )[0]
            rows = self._fetchall(
                f"""
                SELECT uuid,
                       CASE WHEN {lifecycle_where} THEN 'active'
                            ELSE 'deleted' END AS state
                  FROM assets
                 WHERE uuid IN ({placeholders(len(chunk))})
                """,
                tuple(chunk),
            )
            for row in rows:
                result[row["uuid"]] = row["state"]
        return result

    # ==================================================================
    # 上/下一张定位（P2）——入参出参全是 uuid
    # ==================================================================
    # 契约：
    #   - 入参 current_asset_uuid：资产 uuid。
    #   - 返回 (prev_uuid, next_uuid, index, total)：
    #       · prev/next 是 ``UUID``；
    #       · index 为 1-based；目标行缺失返回 (None, None, 0, 0)。
    #   - 内部 tie-break 走 assets.id，保证与 list_asset_uuids **完全同源**
    #     （同一个 ``AssetSet``：同一段 WHERE、同一个排序键）。
    #     索引：idx_assets_active_taken_id / _deleted_deleted_at_id。

    def get_neighbours(
            self,
            asset_set: AssetSet,
            current_asset_uuid: UUIDLike,
            condition: Optional[Condition] = None,
            *,
            group_uuid: Optional[str] = None,
            block_pos: Optional[int] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """资产在集合内的上/下一张 + 位置（集合口径与 :meth:`list_query` 同源）。

        比较逻辑是 :func:`seek_predicate` 那**一份**（cursor 分页也用它）：
        方向、NULL 位置、多级排序链全由 ``asset_set`` 的参数决定，这里不再各写
        一套 prev / next / count SQL（旧实现是单列模板，加不了排序链）。

        ``condition`` 给了 → 在这个**查询集合**里定位（与 :meth:`list_query` 同
        口径），于是搜索结果里翻上一张 / 下一张不会翻到被条件筛掉的资产上。

        展开流下**同一个 uuid 可能是两行**（一张资产属于两个组，它就在两个块里：
        见 ``list_asset_uuids`` 的说明）。这时"当前项是哪一行"不能只靠 uuid 回答，
        所以调用方再给两个可选的身份位：

        Args:
            group_uuid: 当前行所属组的 uuid（普通行 / flat 集合传 ``None``）；
            block_pos: 块内行号（1 起，普通行 / flat 集合传 ``None``）。

        两个都给时按「uuid + 组 + 块内行号」定位那一行；都不给时与 flat 行为一致
        （按 uuid 定位，多行取第一条 —— 只在 flat 集合里唯一确定）。

        随机排序没有"位置"可言 → 返回 ``(None, None, 0, 0)``。
        """
        where, params = self._query_where(asset_set, condition)
        return self._neighbours(
            asset_set=asset_set,
            cur_uuid=as_uuid_str(current_asset_uuid),
            where_clause=where,
            where_params=params,
            # 带查询条件时**不走**展开流：条件只在外层 WHERE 上（见 _read_source）
            expand=condition is None,
            group_uuid=group_uuid,
            block_pos=block_pos,
        )

    # ------------------------------------------------------------------ #
    # 邻居 / 定位 —— 私有实现（seek 条件复用 asset_order.seek_predicate）
    # ------------------------------------------------------------------ #

    def _neighbours(
            self, *, asset_set: AssetSet, cur_uuid: str,
            where_clause: str, where_params: tuple,
            expand: bool = True,
            group_uuid: Optional[str] = None,
            block_pos: Optional[int] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """统一邻居聚合入口。当前项不在集合内 / 集合为空 / 随机排序 → 全零。

        ``index`` 与 ``total`` 是**同一把尺子**量出来的：flat 时都是"可见资产数"
        口径，展开流时都是"展开行数"口径（index 走 items 的行数、total 走
        flat + 冗余拆算）。两者混用会让"第 3 张 / 共 8 张"这种显示自相矛盾。
        """
        if asset_set.is_random:
            return None, None, 0, 0

        # 展开流走「单位序列」：不重跑 item 源（见 _neighbours_expanded 的说明）
        if expand and asset_set.expands_groups and self._has_visible_group(asset_set):
            return self._neighbours_expanded(
                asset_set=asset_set, cur_uuid=cur_uuid,
                where_clause=where_clause, where_params=where_params,
                group_uuid=group_uuid, block_pos=block_pos,
            )

        cte, from_sql, where_sql, src_params, prefix = self._read_source(
            asset_set, where_clause, where_params, expand=expand)
        keys_sql = fetch_keys_clause(asset_set, prefix)
        cur_where = self._and(where_sql, "uuid = ?")
        cur_params: list = [*src_params, cur_uuid]
        # 展开流里同 uuid 多行：块身份（组 + 块内行号）是消歧的唯一依据。
        identified = (
            prefix == ITEM_PREFIX
            and group_uuid is not None
            and block_pos is not None
        )
        if identified:
            cur_where = self._and(
                cur_where,
                f"{GROUP_UUID_COLUMN} = ? AND {BLOCK_POS_COLUMN} = ?",
            )
            cur_params += [str(group_uuid), int(block_pos)]

        # 展开流里没给块身份时，"哪一行"只能靠排序说了算 —— 显式取**排序最前**
        # 的那一行（不加 ORDER BY 就是"扫描顺序的第一行"，那是实现细节，不该当契约）。
        order_limit = (
            f" ORDER BY {order_by_clause(asset_set, prefix)} LIMIT 1"
            if prefix == ITEM_PREFIX and not identified else ""
        )
        row = self._fetchone(
            f"{cte} SELECT {keys_sql} {from_sql} "
            f"{self._where_clause(cur_where)}{order_limit}",
            tuple(cur_params),
        )
        if row is None:
            return None, None, 0, 0
        values = tuple(
            row[f"k{index}"]
            for index in range(key_count(asset_set, prefix))
        )

        source = (cte, from_sql, where_sql, src_params, prefix)
        prev_uuid = self._seek_neighbour(
            asset_set, values, source, before=True)
        next_uuid = self._seek_neighbour(
            asset_set, values, source, before=False)

        before_clause, before_params = seek_predicate(
            asset_set, values, before=True, prefix=prefix)
        index = self._count_source(
            cte, from_sql,
            self._and(where_sql, before_clause),
            (*src_params, *before_params),
        ) + 1
        # total 与 index 同一口径：展开流行数 = flat 资产数 + 跨组冗余。
        total = self._count_rows(where_clause, where_params)
        if prefix == ITEM_PREFIX:
            total += self._group_surplus(asset_set)
        return prev_uuid, next_uuid, index, total

    # ------------------------------------------------------------------ #
    # 展开流的邻居定位 —— 走「单位序列」，不重跑 item 源
    # ------------------------------------------------------------------ #
    # 一次 get_neighbours 要回答四个问题：当前行的键值、前一行、后一行、位置。
    # item 源是 union + 窗口函数（实测 20216 资产 / 8914 成员约 130ms 一条），
    # 四个问题就是同一条 union 跑四遍 = 0.5s —— 而详情页**每按一次方向键**都要
    # 付一次，风扇就是这么转起来的。
    #
    # 「单位」= 普通资产（不在任何可见组里）∪ 可见组（占位行 = 它的代表）。
    # 单位序列 = 展开流去掉"块内多出来的行"，顺序与展开流完全一致（块的排位本来
    # 就由代表的排序键决定），但它是一次 **flat** 的 assets 查询 + 一个 12ms 的
    # 排除条件 —— 于是跨单位的前后 = 单位序列上的 seek，块内的前后 = group_assets
    # 上按 (sort_order, asset_id) 走一步。

    def _neighbours_expanded(
            self, *, asset_set: AssetSet, cur_uuid: str,
            where_clause: str, where_params: tuple,
            group_uuid: Optional[str] = None,
            block_pos: Optional[int] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """展开流里的上/下一张 + 位置（**不重跑 item 源**）。

        ``index`` / ``total`` 与展开流同一把尺子：

        * ``total`` = flat 资产数 + 跨组冗余（:meth:`_count_rows` + :meth:`_group_surplus`）；
        * ``index`` = 本单位之前的**单位数** + 那些块多出来的行数 + 块内偏移 + 1。

        块身份（``group_uuid`` / ``block_pos``）用于消歧：同一张资产属于两个组时
        它在两个块里各有一行，不给身份就取"排序最前"的那个块（与
        :meth:`_neighbours` 的 flat 语义一致）。
        """
        current = self._fetchone(
            f"SELECT id FROM assets {self._where_clause(where_clause)}"
            " AND uuid = ?",
            (*where_params, cur_uuid),
        )
        if current is None:
            return None, None, 0, 0
        asset_id = int(current["id"])

        block = self._block_of(asset_set, asset_id, group_uuid)
        if block is None:
            # 普通行：单位就是它自己，块内偏移 0
            unit_asset_id = asset_id
            members: list[str] = []
            pos = 1
        else:
            unit_asset_id, members, pos = block

        keys_row = self._fetchone(
            f"SELECT {self._unit_keys(asset_set)} FROM assets WHERE id = ?",
            (unit_asset_id,),
        )
        if keys_row is None:                    # 单位占位行不见了（并发删）
            return None, None, 0, 0
        values = tuple(keys_row[f"k{i}"] for i in range(key_count(asset_set)))

        # 块内还有邻居就直接取成员（不查库）；到块边界才需要单位序列
        need_prev = not (members and pos > 1)
        need_next = not (members and pos < len(members))
        prev_id, next_id, before_units, before_extra = self._walk_around(
            asset_set, values, need_prev=need_prev, need_next=need_next)

        prev_uuid: Optional[UUID] = None
        next_uuid: Optional[UUID] = None
        if members and pos > 1:
            prev_uuid = self._uuid_of_asset_id(members[pos - 2])
        elif prev_id is not None:
            prev_uuid = self._unit_edge(asset_set, prev_id, last=True)
        if members and pos < len(members):
            next_uuid = self._uuid_of_asset_id(members[pos])
        elif next_id is not None:
            next_uuid = self._unit_edge(asset_set, next_id, last=False)

        index = before_units + before_extra + (pos - 1) + 1
        total = self._count_rows(where_clause, where_params) + (
            self._group_surplus(asset_set))
        return prev_uuid, next_uuid, index, total

    @staticmethod
    def _unit_keys(asset_set: AssetSet) -> str:
        """单位占位行的排序键列（flat 口径：``<列> AS k0, …``）。"""
        return fetch_keys_clause(asset_set)

    def _block_of(
            self, asset_set: AssetSet, asset_id: int,
            group_uuid: Optional[str] = None,
    ) -> Optional[tuple[int, list[str], int]]:
        """当前资产属于哪个**可见组**的块。

        Returns:
            ``(代表资产 id, 块的可见成员 uuid 列表, 块内位置 1 起)``；
            不是块成员 → ``None``（普通行）。

        ``group_uuid`` 给了就只认那个组（跨组重复时消歧）；没给就取代表的排序键
        最前的那个块 —— 与展开流里"同一 uuid 取排序最前那一行"同义。
        """
        rep_where, rep_params = visible_where("a", asset_set.visibility)
        params: list = [asset_id, *rep_params]
        group_filter = ""
        if group_uuid is not None:
            group_filter = " AND g.uuid = ?"
            params.append(str(group_uuid))
        row = self._fetchone(
            f"""
            SELECT g.id AS group_id, a.id AS rep_asset_id
              FROM group_assets AS m
              JOIN groups AS g ON g.id = m.group_id AND g.is_deleted = 0
              JOIN group_assets AS pr
                ON pr.group_id = g.id AND pr.is_primary = 1
              JOIN assets AS a ON a.id = pr.asset_id
             WHERE m.asset_id = ? AND {rep_where}{group_filter}
             ORDER BY {order_by_clause(asset_set, 'a.')}
             LIMIT 1
            """,
            tuple(params),
        )
        if row is None:
            return None
        members = self._block_members(asset_set, int(row["group_id"]))
        try:
            pos = members.index(asset_id) + 1
        except ValueError:                      # 成员表里没有它（并发移出）
            return None
        return int(row["rep_asset_id"]), members, pos

    def _block_members(
            self, asset_set: AssetSet, group_id: int,
    ) -> list[int]:
        """一个组的**可见**成员 id，按 ``(sort_order, asset_id)`` = 块内顺序。"""
        member_where, member_params = visible_where("a", asset_set.visibility)
        rows = self._fetchall(
            f"""
            SELECT m.asset_id AS asset_id
              FROM group_assets AS m
              JOIN assets AS a ON a.id = m.asset_id
             WHERE m.group_id = ? AND {member_where}
             ORDER BY m.sort_order, m.asset_id
            """,
            (group_id, *member_params),
        )
        return [int(row["asset_id"]) for row in rows]

    def _walk_around(
            self, asset_set: AssetSet, values: tuple, *,
            need_prev: bool, need_next: bool,
    ) -> tuple[Optional[int], Optional[int], int, int]:
        """一次查询回答三个问题：前一个单位 / 后一个单位 / 之前的单位数 / 之前的冗余行数。

        为什么要合成一条：可见性条件里有 hidden 标签闭包的递归 CTE，还有「排除
        可见组的非代表成员」那个 DISTINCT 子查询 —— 每条语句都要现算一遍。合成
        一条之后，排除集只算一次（``WITH … AS MATERIALIZED``）。

        Returns:
            ``(prev_unit_id, next_unit_id, units_before, extra_rows_before)``
            —— 那三个 ``0``/``None`` 表示"不需要 / 没有"。
        """
        where, params = visible_where("", asset_set.visibility)
        exclude, exclude_params = unit_filter_sql(asset_set.visibility)
        before_clause, before_params = seek_predicate(
            asset_set, values, before=True)
        after_clause, after_params = seek_predicate(
            asset_set, values, before=False)
        member_where, member_params = visible_where("a", asset_set.visibility)
        rep_where, rep_params = visible_where("a", asset_set.visibility)
        rep_predicate, rep_predicate_params = seek_predicate(
            asset_set, values, before=True, prefix="a.")

        unit_where = self._and(where, "id NOT IN (SELECT asset_id FROM excl)")
        selects: list[str] = []
        select_params: list = []
        if need_prev:
            selects.append(
                f"(SELECT id FROM assets WHERE {unit_where} AND {before_clause}"
                f" ORDER BY {reverse_order_by_clause(asset_set)} LIMIT 1)"
                " AS prev_unit")
            select_params.extend((*params, *before_params))
        else:
            selects.append("NULL AS prev_unit")
        if need_next:
            selects.append(
                f"(SELECT id FROM assets WHERE {unit_where} AND {after_clause}"
                f" ORDER BY {order_by_clause(asset_set)} LIMIT 1)"
                " AS next_unit")
            select_params.extend((*params, *after_params))
        else:
            selects.append("NULL AS next_unit")
        selects.append(
            f"(SELECT COUNT(*) FROM assets WHERE {unit_where} AND {before_clause})"
            " AS units_before")
        select_params.extend((*params, *before_params))
        selects.append(
            f"""(SELECT COALESCE(SUM(sz - 1), 0) FROM (
              SELECT (
                  SELECT COUNT(*) FROM group_assets AS m2
                    JOIN assets AS a ON a.id = m2.asset_id
                   WHERE m2.group_id = p.group_id AND {member_where}
              ) AS sz
                FROM group_assets AS p
                JOIN groups AS g ON g.id = p.group_id AND g.is_deleted = 0
                JOIN assets AS a ON a.id = p.asset_id
               WHERE p.is_primary = 1 AND {rep_where} AND {rep_predicate}
            )) AS extra_before""")
        select_params.extend((*member_params, *rep_params, *rep_predicate_params))

        row = self._fetchone(
            "WITH excl AS MATERIALIZED ("
            f"{unit_exclusion_select(asset_set.visibility)})"
            f" SELECT {', '.join(selects)}",
            (*exclude_params, *select_params),
        )
        if row is None:
            return None, None, 0, 0
        prev_unit = row["prev_unit"]
        next_unit = row["next_unit"]
        return (
            int(prev_unit) if prev_unit is not None else None,
            int(next_unit) if next_unit is not None else None,
            int(row["units_before"] or 0),
            int(row["extra_before"] or 0),
        )

    def _unit_edge(
            self, asset_set: AssetSet, unit_asset_id: int, *, last: bool,
    ) -> Optional[UUID]:
        """一个单位的第一行 / 最后一行 uuid。

        普通单位就是它自己；块单位是块内**最后一 / 第一**个可见成员 —— 块不是
        一行，落在它的中间会跳过块首 / 块尾。
        """
        rep_where, rep_params = visible_where("a", asset_set.visibility)
        row = self._fetchone(
            f"""
            SELECT g.id AS group_id
              FROM group_assets AS gp
              JOIN groups AS g ON g.id = gp.group_id AND g.is_deleted = 0
              JOIN assets AS a ON a.id = gp.asset_id
             WHERE gp.asset_id = ? AND gp.is_primary = 1 AND {rep_where}
            """,
            (unit_asset_id, *rep_params),
        )
        if row is None:
            return self._uuid_of_asset_id(unit_asset_id)
        members = self._block_members(asset_set, int(row["group_id"]))
        if not members:
            return self._uuid_of_asset_id(unit_asset_id)
        return self._uuid_of_asset_id(members[-1] if last else members[0])

    def _uuid_of_asset_id(self, asset_id: int) -> Optional[UUID]:
        """``assets.id`` → uuid（一行一次，走主键）。"""
        row = self._fetchone("SELECT uuid FROM assets WHERE id = ?", (asset_id,))
        return to_uuid(row["uuid"]) if row else None

    def _seek_neighbour(
            self, asset_set: AssetSet, values: tuple, source: tuple, *,
            before: bool,
    ) -> Optional[UUID]:
        """紧邻当前项的前（``before``）或后一个 uuid；没有返回 ``None``。

        ``source`` 是 :meth:`_read_source` 的返回值 —— 邻居必须与网格读**同一条
        来源**，否则"网格里有块、翻页却按 flat 找"会跳到别处。
        """
        cte, from_sql, where_sql, src_params, prefix = source
        predicate, predicate_params = seek_predicate(
            asset_set, values, before=before, prefix=prefix)
        order = (
            reverse_order_by_clause(asset_set, prefix) if before
            else order_by_clause(asset_set, prefix)
        )
        row = self._fetchone(
            f"{cte} SELECT uuid {from_sql} "
            f"{self._where_clause(self._and(where_sql, predicate))} "
            f"ORDER BY {order} LIMIT 1",
            (*src_params, *predicate_params),
        )
        return to_uuid(row["uuid"]) if row else None

    def _count_rows(self, where_clause: str, where_params: tuple) -> int:
        """满足条件的**可见资产数**（flat 口径，集合 / 位置计数用）。

        刻意**不**走展开流：它是 ``index`` / ``total`` 的 flat 基准，"一张资产算
        一行"。展开流的行数由 :meth:`count_items` 给（flat + 跨组冗余）。
        """
        row = self._fetchone(
            f"SELECT COUNT(*) AS cnt FROM assets WHERE {where_clause}",
            where_params,
        )
        return int(row["cnt"]) if row else 0

    def _count_source(
            self, cte: str, from_sql: str, where_clause: str, where_params: tuple,
    ) -> int:
        """**来源口径**的行数（flat 传 ``assets``，展开流传 ``items``）。"""
        row = self._fetchone(
            f"{cte} SELECT COUNT(*) AS cnt {from_sql} "
            f"{self._where_clause(where_clause)}",
            where_params,
        )
        return int(row["cnt"]) if row else 0

    def _group_surplus(self, asset_set: AssetSet) -> int:
        """展开流相对 flat 的**冗余行数**（跨组重复造成的额外行）。"""
        sql, params = group_surplus_sql(asset_set.visibility)
        row = self._fetchone(sql, params)
        return int(row["surplus"]) if row and row["surplus"] else 0

    def count_items(
            self,
            asset_set: AssetSet,
            condition: Optional[Condition] = None,
    ) -> int:
        """集合的**展示行数**（网格那一列有多少格）。

        * flat（默认）或带查询条件：= 可见资产数（:meth:`_count_rows`）；
        * 展开流：= 可见资产数 + 跨组冗余（一张资产属两个组就多一行）。

        为什么不直接 ``COUNT(*) FROM items``：那要把整条 union 再跑一遍（实测
        58ms/次），而冗余项只扫成员表。口径由 :meth:`_group_surplus` 保证正确 ——
        注意它**不是**"每组减一"：成员在 flat 里本来就已经被数过，不是只有代表
        被数过。
        """
        where, params = self._query_where(asset_set, condition)
        total = self._count_rows(where, params)
        if (condition is None
                and asset_set.expands_groups
                and self._has_visible_group(asset_set)):
            total += self._group_surplus(asset_set)
        return total

    # ==================================================================
    # 源维度（可用性诊断用）
    # ==================================================================
    # 这两个方法只服务"离线源下面还有什么"这类**诊断 / CLI**查询
    # （``service/availability``）：正常读路径永远从可见侧出发（
    # ``visibility`` 把不可见的剔掉），不会反过来"按源捞资产"。
    # 所以这两个方法的默认口径是 ``ALLOW_ALL``：问的就是"这些源里的东西"。

    def source_ids_by_uuids(
            self, asset_uuids: Sequence[UUIDLike],
    ) -> dict[str, int]:
        """``{canonical uuid str: assets.source_id}``（不存在的 uuid 不出现）。

        用途：把"我手上有哪些资产"翻译成"它们各自属于哪个源"，再由调用方
        查源的可用性。超过 ``IN_CLAUSE_CHUNK`` 自动分片。
        """
        wanted: list[str] = []
        seen: set[str] = set()
        for value in asset_uuids:
            parsed = _safe_uuid(value)
            if parsed is None:
                continue
            key = str(parsed)
            if key in seen:
                continue
            seen.add(key)
            wanted.append(key)
        if not wanted:
            return {}

        result: dict[str, int] = {}
        for chunk in chunked(wanted):
            rows = self._fetchall(
                f"SELECT uuid, source_id FROM assets "
                f"WHERE uuid IN ({placeholders(len(chunk))})",
                tuple(chunk),
            )
            for row in rows:
                result[row["uuid"]] = int(row["source_id"])
        return result

    def _source_scope_where(
            self,
            source_ids: Sequence[int],
            visibility: Optional[AssetVisibility],
    ) -> tuple[str, tuple]:
        """``source_id IN (…)`` + 可见性条件（参数顺序：源在前）。"""
        clause, clause_params = visible_where("", visibility)
        where = f"source_id IN ({placeholders(len(source_ids))})"
        return self._and(where, clause), (*tuple(source_ids), *clause_params)

    def list_asset_uuids_by_sources(
            self,
            source_ids: Sequence[int],
            *,
            visibility: Optional[AssetVisibility] = ALLOW_ALL,
            limit: int = 0,
    ) -> list[UUID]:
        """这些源下面的资产 uuid（``limit <= 0`` 表示不设上限）。

        这是**诊断查询**（"这个源里到底有什么"），默认 ``ALLOW_ALL``：
        连软删 / 隐藏 / 离线一起捞 —— 这些源本来就可能是离线的，用默认
        可见性查等于永远返回空。需要收窄时显式传 ``visibility``。
        """
        ids = sorted({int(s) for s in source_ids})
        if not ids:
            return []

        where, params = self._source_scope_where(ids, visibility)
        sql = (
            f"SELECT uuid FROM assets WHERE {where} "
            f"ORDER BY {order_by_clause(AssetSet(order_key=ORDER_KEY_TAKEN_AT))}"
        )
        values: list = list(params)
        if limit and limit > 0:
            sql += " LIMIT ?"
            values.append(int(limit))
        rows = self._fetchall(sql, tuple(values))
        return [to_uuid(row["uuid"]) for row in rows]

    def count_assets_by_sources(
            self,
            source_ids: Sequence[int],
            *,
            visibility: Optional[AssetVisibility] = ALLOW_ALL,
    ) -> int:
        """:meth:`list_asset_uuids_by_sources` 的计数版（不受 ``limit`` 影响）。"""
        ids = sorted({int(s) for s in source_ids})
        if not ids:
            return 0
        where, params = self._source_scope_where(ids, visibility)
        row = self._fetchone(
            f"SELECT COUNT(*) AS cnt FROM assets WHERE {where}",
            params,
        )
        return int(row["cnt"]) if row else 0

    # ==================================================================
    # 资产磁盘路径
    # ==================================================================

    def get_asset_path(
            self,
            asset_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[str]:
        """按 uuid 取磁盘完整路径。

        路径规则：
          · 有 source_path → ``Path(source_path) / file_path``；
          · 否则 file_path 视为绝对路径直接返回；
          · 资产按 ``visibility`` 不可见 → None。

        与 ``get_asset`` 同一套可见性条件（同一个生成器），保证「DTO 能取到」
        与「路径能取到」不会分叉。
        """
        clause, clause_params = visible_where("a", visibility)
        params: tuple = (as_uuid_str(asset_uuid), *clause_params)
        where = self._and("a.uuid = ?", clause)
        row = self._fetchone(
            f"""
            SELECT a.file_path   AS file_path,
                   s.source_path AS source_path
              FROM assets AS a
              LEFT JOIN ingest_source AS s
                     ON s.id = a.source_id
             WHERE {where}
            """,
            params,
        )
        return self._resolve_full_path(row)

    @staticmethod
    def _resolve_full_path(row) -> Optional[str]:
        if row is None or not row["file_path"]:
            return None
        file_path = Path(row["file_path"])
        source_path = row["source_path"]
        if file_path.is_absolute() or not source_path:
            return str(file_path)
        return str(Path(source_path) / file_path)
