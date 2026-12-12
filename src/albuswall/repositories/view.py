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
    · 写操作（收藏 / 软删 / 恢复 / 硬删 / 相簿成员）见 ``AssetRepository``。
    · 行 → DTO 一律走 ``DTO.from_row``（``_fetch_one_dto`` /
      ``_fetch_all_dtos``），仓储不再手拼 DTO。

可见性参数（``visibility``）
----------------------------
每个读资产的公开方法都收一个 ``visibility: AssetVisibility``：

* ``None``（默认）= 默认口径``VISIBLE``：软删 / 源删除 / 用户隐藏 / 拔盘全藏；
* ``AssetVisibility.TRASH``      回收站口径；
* ``AssetVisibility.ALLOW_ALL``  什么都不藏（诊断 / 后台维护）。

条件本身不在这里拼：``utils/visibility.visible_where`` 是唯一实现，第 4 段
（源离线）需要运行时快照，所以它返回 ``(clause, params)`` 而不是一个字符串。
仓储只负责把这份 params 和它自己的参数按 SQL 顺序拼起来 —— 参数的**顺序**
是本文件唯一需要小心的地方，因此每条语句都在紧邻处拼 ``params``。

为什么默认由调用方决定而不是仓储自己藏：写路径（恢复 / 移入相簿 / 撤销）
也用这些读方法，如果仓储把"拔盘"当默认事实，"盘刚好拔着"就会变成"资产
凭空不存在"。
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
from albuswall.dto.utils import to_uuid
from albuswall.dto.visibility import ALLOW_ALL, AssetVisibility

from .base import BaseRepository
from .utils.asset_order import order_by
from .utils.sql_helpers import as_uuid_str, chunked, placeholders
from .utils.visibility import deleted_where, visible_where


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

    # ---------------- 结构性常量（与可见性无关，可提前算好） ----------------
    #: scope → 邻居定位的排序键列。``offline`` / ``hidden`` 是库视图，
    #: 排的是"活着的"资产，所以与 active 同键（见 ``utils/asset_order.py``）。
    _SCOPE_KEY_COL = {
        "active": "taken_at",
        "offline": "taken_at",
        "hidden": "taken_at",
        "deleted": "deleted_at",
    }

    _PHYSICAL_ALBUM_FROM = (
        "assets a "
        "JOIN album_assets aa ON aa.asset_id = a.id "
        "JOIN albums AS al ON al.id = aa.album_id"
    )

    # ---------------- 可见性条件（每次现算，别缓存） ----------------
    # 条件不能做成类常量：``visibility`` 带着运行时快照（当前离线源），
    # 而且放行集合会随调用方变化。
    @staticmethod
    def _and(where: str, clause: str) -> str:
        """``where`` 之后接一段条件（``clause`` 为空时不留下悬空的 AND）。"""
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
    def _scope_where(
            cls, scope: str, visibility: Optional[AssetVisibility],
    ) -> tuple[str, tuple]:
        """scope → 可见性条件；非法 scope 抛 ``ValueError``（与 order_by 一致）。

        ``deleted`` 是唯一"极性翻转"的口径（回收站要的是已软删的那批）。
        其余 scope —— ``active`` 以及库视图 ``offline`` / ``hidden`` —— 都走
        :func:`visible_where`：**切片已经写在 ``visibility`` 里**（
        ``AssetVisibility.only``），仓储不需要知道"这是哪个库视图"，只需要
        照单执行。这就是"查询按需暴露、对外用参数统一"的落点。
        """
        if scope == "deleted":
            return deleted_where("", visibility)
        if scope in cls._SCOPE_KEY_COL:
            return visible_where("", visibility)
        raise ValueError(f"unsupported scope: {scope!r}")

    @classmethod
    def _album_scope_where(
            cls, album_uuid: UUIDLike, visibility: Optional[AssetVisibility],
    ) -> tuple[str, tuple]:
        """物理相簿的 WHERE（相簿自身可见 + 成员资产的可见性）。"""
        clause, clause_params = visible_where("a", visibility)
        where = "al.uuid = ? AND al.is_deleted = 0"
        # 相簿 uuid 参数在前，可见性参数在后（第 4 段的 NOT IN 在末尾）。
        where = cls._and(where, clause)
        return where, (as_uuid_str(album_uuid), *clause_params)

    # ==================================================================
    # 虚拟相册（scope）封面 / 列表
    # ==================================================================

    def get_cover_asset_by_scope(
            self,
            scope: str,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        where, params = self._scope_where(scope, visibility)
        return self._fetch_one_dto(
            Asset,
            f"SELECT * FROM assets {self._where_clause(where)} "
            f"ORDER BY {order_by(scope)} LIMIT 1",
            params,
        )

    def list_assets_by_scope(
            self,
            scope: str,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[Asset]:
        where, params = self._scope_where(scope, visibility)
        return self._fetch_all_dtos(
            Asset,
            f"SELECT * FROM assets {self._where_clause(where)} "
            f"ORDER BY {order_by(scope)}",
            params,
        )

    def list_asset_uuids_by_scope(
            self,
            scope: str,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[UUID]:
        where, params = self._scope_where(scope, visibility)
        rows = self._fetchall(
            f"SELECT uuid FROM assets {self._where_clause(where)} "
            f"ORDER BY {order_by(scope)}",
            params,
        )
        return [to_uuid(row["uuid"]) for row in rows]

    # ==================================================================
    # 相册
    # ==================================================================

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

    def get_album(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Album]:
        """按 uuid 获取未被软删除的相簿 DTO。

        封面语义：可见性条件作为 LEFT JOIN 的 ON 条件 —— 封面不可见只会让
        ``cover_uuid`` 变 NULL，**不会**过滤整行相簿（相簿是用户组织行为，
        不该因为封面所在盘拔了就从列表里消失）。
        """
        clause, clause_params = visible_where("cover", visibility)
        cover_where = clause or "1 = 1"
        return self._fetch_one_dto(
            Album,
            f"""
            SELECT a.uuid,
                   a.title,
                   a.description,
                   cover.uuid AS cover_uuid,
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
            (*clause_params, as_uuid_str(album_uuid)),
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

        语义与 :meth:`get_album` 完全一致（同一套封面的可见性口径）。
        """
        clause, clause_params = visible_where("cover", visibility)
        cover_where = clause or "1 = 1"
        return self._fetch_one_dto(
            Album,
            f"""
            SELECT a.uuid,
                   a.title,
                   a.description,
                   cover.uuid AS cover_uuid,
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
            (*clause_params, str(title)),
        )

    def get_album_cover(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """按相簿 uuid 获取其封面资产（相簿与资产都必须可见）。"""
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

    def count_assets(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> int:
        where, params = self._album_scope_where(album_uuid, visibility)
        row = self._fetchone(
            f"""
            SELECT COUNT(*) AS cnt
              FROM album_assets AS aa
              JOIN albums AS al ON al.id = aa.album_id
              JOIN assets AS a  ON a.id = aa.asset_id
             WHERE {where}
            """,
            params,
        )
        return int(row["cnt"]) if row else 0

    # ==================================================================
    # 相册内资产
    # ==================================================================

    def list_assets(
            self,
            album_uuid: UUIDLike,
            offset: int = 0,
            limit: int = 100,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[Asset]:
        """按唯一确定顺序分页获取相簿内资产 DTO。

        排序读 ``assets.taken_at``（与 scope 排序同源）。

        TODO(P2): 大 OFFSET 后续可改为 cursor 分页。
        """
        where, params = self._album_scope_where(album_uuid, visibility)
        return self._fetch_all_dtos(
            Asset,
            f"""
            SELECT a.*
              FROM album_assets AS aa
              JOIN albums AS al ON al.id = aa.album_id
              JOIN assets AS a  ON a.id = aa.asset_id
             WHERE {where}
             ORDER BY {order_by("active", prefix="a.")}
             LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        )

    def list_asset_uuids_by_album(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[UUID]:
        """物理相册内所有可见 asset 的 uuid（同 JOIN / ORDER BY 契约）。"""
        where, params = self._album_scope_where(album_uuid, visibility)
        rows = self._fetchall(
            f"""
            SELECT a.uuid
              FROM album_assets AS aa
              JOIN albums AS al ON al.id = aa.album_id
              JOIN assets AS a  ON a.id = aa.asset_id
             WHERE {where}
             ORDER BY {order_by("active", prefix="a.")}
            """,
            params,
        )
        return [to_uuid(row["uuid"]) for row in rows]

    def list_album_uuids_for_asset(self, asset_uuid: UUIDLike) -> list[UUID]:
        """某资产**所属**的物理相簿 uuid（反向查询，按 albums 排序）。

        做什么：``album_assets`` 的资产侧视角 —— 与
        :meth:`list_asset_uuids_by_album` 是同一条多对多表的两端。一行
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
        ``list_asset_uuids_by_scope("active")`` / 邻居定位**完全同源**，避免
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
    #   - 内部 tie-break 走 assets.id，保证与 list_asset_uuids_by_*
    #     完全同源。索引：idx_assets_active_taken_id / _deleted_deleted_at_id。

    def get_neighbours_by_scope(
            self,
            scope: str,
            current_asset_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        where, params = self._scope_where(scope, visibility)
        return self._neighbours(
            cur_uuid=as_uuid_str(current_asset_uuid),
            from_clause="assets",
            where_clause=where,
            where_params=params,
            id_col="id",
            uuid_col="uuid",
            key_col=self._SCOPE_KEY_COL[scope],
        )

    def get_neighbours_by_album(
            self,
            album_uuid: UUIDLike,
            current_asset_uuid: UUIDLike,
            visibility: Optional[AssetVisibility] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        where, params = self._album_scope_where(album_uuid, visibility)
        return self._neighbours(
            cur_uuid=as_uuid_str(current_asset_uuid),
            from_clause=self._PHYSICAL_ALBUM_FROM,
            where_clause=where,
            where_params=params,
            id_col="a.id",
            uuid_col="a.uuid",
            key_col="a.taken_at",
        )

    # ------------------------------------------------------------------ #
    # 邻居 / 定位 —— 私有分派器
    # ------------------------------------------------------------------ #

    def _neighbours(
            self, *, cur_uuid, from_clause, where_clause, where_params,
            id_col, uuid_col, key_col,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """统一邻居聚合入口。当前项不在集合内 / 集合为空 → (None, None, 0, 0)。"""
        found, cur_id, cur_key = self._fetch_key(
            from_clause=from_clause, where_clause=where_clause,
            where_params=where_params, id_col=id_col, uuid_col=uuid_col,
            key_col=key_col, cur_uuid=cur_uuid,
        )
        if not found:
            return None, None, 0, 0

        prev_uuid = self._find_prev(
            from_clause=from_clause, where_clause=where_clause,
            where_params=where_params, id_col=id_col, uuid_col=uuid_col,
            key_col=key_col, cur_id=cur_id, cur_key=cur_key,
        )
        next_uuid = self._find_next(
            from_clause=from_clause, where_clause=where_clause,
            where_params=where_params, id_col=id_col, uuid_col=uuid_col,
            key_col=key_col, cur_id=cur_id, cur_key=cur_key,
        )
        index = self._count_before(
            from_clause=from_clause, where_clause=where_clause,
            where_params=where_params, id_col=id_col, key_col=key_col,
            cur_id=cur_id, cur_key=cur_key,
        ) + 1
        total = self._count_total(
            from_clause=from_clause, where_clause=where_clause,
            where_params=where_params,
        )
        return prev_uuid, next_uuid, index, total

    # ------------------------------------------------------------------ #
    # 邻居 / 定位 —— 私有工具（索引 seek，不物化全表）
    # ------------------------------------------------------------------ #
    def _fetch_key(self, *, from_clause, where_clause, where_params,
                   id_col, uuid_col, key_col, cur_uuid):
        """按 uuid 取当前项的 (id, 排序键)。

        返回的 cur_id 仅供内部 seek 使用，不向上层暴露。
        当前项不在集合内时返回 (False, None, None)。
        """
        row = self._fetchone(
            f"SELECT {id_col} AS rid, {key_col} AS k FROM {from_clause} "
            f"WHERE {where_clause} AND {uuid_col} = ?",
            (*where_params, cur_uuid),
        )
        if row is None:
            return False, None, None
        return True, row["rid"], row["k"]

    def _find_prev(self, *, from_clause, where_clause, where_params,
                   id_col, uuid_col, key_col, cur_id, cur_key):
        """严格排在 cur 前一项的 uuid；没有返回 None。

        集合排序：`(key IS NULL) ASC, key DESC, id DESC`。
        """
        if cur_key is not None:
            row = self._fetchone(
                f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                     WHERE {where_clause}
                       AND {key_col} IS NOT NULL
                       AND ({key_col} > ? OR ({key_col} = ? AND {id_col} > ?))
                     ORDER BY {key_col} ASC, {id_col} ASC
                     LIMIT 1""",
                (*where_params, cur_key, cur_key, cur_id),
            )
            return to_uuid(row["nuuid"]) if row else None

        row = self._fetchone(
            f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                 WHERE {where_clause}
                   AND {key_col} IS NULL
                   AND {id_col} > ?
                 ORDER BY {id_col} ASC LIMIT 1""",
            (*where_params, cur_id),
        )
        if row:
            return to_uuid(row["nuuid"])
        row = self._fetchone(
            f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                 WHERE {where_clause}
                   AND {key_col} IS NOT NULL
                 ORDER BY {key_col} ASC, {id_col} ASC LIMIT 1""",
            where_params,
        )
        return to_uuid(row["nuuid"]) if row else None

    def _find_next(self, *, from_clause, where_clause, where_params,
                   id_col, uuid_col, key_col, cur_id, cur_key):
        """严格排在 cur 后一项的 uuid；没有返回 None。"""
        if cur_key is not None:
            row = self._fetchone(
                f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                     WHERE {where_clause}
                       AND {key_col} IS NOT NULL
                       AND ({key_col} < ? OR ({key_col} = ? AND {id_col} < ?))
                     ORDER BY {key_col} DESC, {id_col} DESC
                     LIMIT 1""",
                (*where_params, cur_key, cur_key, cur_id),
            )
            if row:
                return to_uuid(row["nuuid"])
            row = self._fetchone(
                f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                     WHERE {where_clause}
                       AND {key_col} IS NULL
                     ORDER BY {id_col} DESC LIMIT 1""",
                where_params,
            )
            return to_uuid(row["nuuid"]) if row else None

        row = self._fetchone(
            f"""SELECT {uuid_col} AS nuuid FROM {from_clause}
                 WHERE {where_clause}
                   AND {key_col} IS NULL
                   AND {id_col} < ?
                 ORDER BY {id_col} DESC LIMIT 1""",
            (*where_params, cur_id),
        )
        return to_uuid(row["nuuid"]) if row else None

    def _count_before(self, *, from_clause, where_clause, where_params,
                      id_col, key_col, cur_id, cur_key) -> int:
        """严格排在 cur 之前的项数。"""
        if cur_key is not None:
            row = self._fetchone(
                f"""SELECT COUNT(*) AS cnt FROM {from_clause}
                     WHERE {where_clause}
                       AND {key_col} IS NOT NULL
                       AND ({key_col} > ? OR ({key_col} = ? AND {id_col} > ?))""",
                (*where_params, cur_key, cur_key, cur_id),
            )
            return int(row["cnt"]) if row else 0

        row = self._fetchone(
            f"""SELECT COUNT(*) AS cnt FROM {from_clause}
                 WHERE {where_clause} AND {key_col} IS NOT NULL""",
            where_params,
        )
        non_null = int(row["cnt"]) if row else 0
        row = self._fetchone(
            f"""SELECT COUNT(*) AS cnt FROM {from_clause}
                 WHERE {where_clause}
                   AND {key_col} IS NULL AND {id_col} > ?""",
            (*where_params, cur_id),
        )
        null_before = int(row["cnt"]) if row else 0
        return non_null + null_before

    def _count_total(self, *, from_clause, where_clause, where_params) -> int:
        row = self._fetchone(
            f"SELECT COUNT(*) AS cnt FROM {from_clause} WHERE {where_clause}",
            where_params,
        )
        return int(row["cnt"]) if row else 0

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
            f"ORDER BY {order_by('active')}"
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
