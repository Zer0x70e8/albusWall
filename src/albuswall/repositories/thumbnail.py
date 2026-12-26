#
"""缩略图路径的读写仓储。

数据模型
--------
assets 表里与缩略图相关的列：
    thumb_path        —— 缩略图主目录，**绝对路径**
    thumb_small_path  —— small  缩略图，**相对 thumb_path**
    thumb_medium_path —— medium 缩略图，**相对 thumb_path**
    thumb_large_path  —— large  缩略图，**相对 thumb_path**

完整路径 = thumb_path.rstrip('/') + '/' + thumb_<spec>_path
（拼接统一走 ThumbnailPaths.resolve / utils.path.join_path）

契约要点：
  - base_dir 是绝对路径；spec 路径永远是相对 base 的短路径。
  - 仓储层不做文件系统 IO；clear_and_snapshot() 只清库并返回被清的路径，
    文件删除由调用方负责。
  - get_task_input 默认带 is_deleted=0，仅供生成侧使用；
    读接口（含回收站场景）请用 get_paths / get_paths_bulk，
    它们不过滤 is_deleted。

常量来源
--------
ALL_SPECS / SPEC_TO_COLUMN / BASE_COLUMN / ALL_THUMB_COLUMNS
均来自 albuswall.common.constants.thumbnail（schema 契约，不属 DTO），
本模块不再就地定义，避免多处漂移。
"""

from typing import Any, Mapping, Optional, Sequence

from albuswall.common.constants.thumbnail import (
    ALL_SPECS,
    ALL_THUMB_COLUMNS,
    BASE_COLUMN,
    SPEC_TO_COLUMN,
)
from albuswall.common.enums import ThumbSpec
from albuswall.dto.sentinel import UNSET, UnsetType
from albuswall.dto.thumbnail.command import ThumbnailTaskInput
from albuswall.dto.thumbnail.paths import ThumbnailPaths
from albuswall.dto.thumbnail.query import MissingThumbnailRow, ThumbnailStats
from albuswall.dto.utils import UUIDLike
from albuswall.dto.visibility import AssetVisibility
from albuswall.log import getLogger

from .base import BaseRepository
from .utils.sql_helpers import as_uuid_str, chunked, placeholders
from .utils.visibility import visible_where
from .utils.types import UuidKeyed

logger = getLogger(__name__)  # albuswall.repositories.thumbnail


class ThumbnailRepository(BaseRepository):
    """缩略图路径落库 / 查询。

    - 所有写入均为幂等 UPDATE。
    - spec 键必须在 SPEC_TO_COLUMN 中；未知 spec 记录 warning 并忽略。
    - base_dir 单独维护，不走 spec 映射。

    标识约定：
        全部接口以 ``assets.uuid`` 定位（对外标识）。``assets.id`` 只在
        SQL 内部做 JOIN / 排序，**不**出现在任何签名里——以前每个方法都
        有 id / uuid 两份（''_by_uuid''），调用方要先想"我手上是哪个"，
        而实际所有调用点拿的都是 uuid。

    命名约定：
        - get_paths / get_paths_bulk —— 读取，**不过滤 is_deleted**（回收站场景用）
        - get_task_input           —— 生成侧上下文，默认过滤 is_deleted
        - update_paths             —— 写路径列（部分 spec / base_dir 三态）
        - clear_and_snapshot*      —— 清空全部缩略图列并返回清空前的快照（永删用）
    """

    # ------------------------------------------------------------------ #
    # 写入
    # ------------------------------------------------------------------ #
    def update_paths(
            self,
            asset_uuid: UUIDLike,
            paths: Mapping[ThumbSpec, Optional[str]],
            *,
            base_dir: str | None | UnsetType = UNSET,
    ) -> int:
        """更新单个资产的缩略图路径（收 ``UUID | str``）。

        Args:
            asset_uuid: ``assets.uuid``（对外标识；``assets.id`` 不外露）。
            paths: ``{spec: relative_path_or_None}``。只更新传入的 spec；
                值为 ``None`` 表示清空该列。
            base_dir: 传入时同步更新 ``thumb_path`` 主目录；``None``
                表示清空，不传则保持不变。

        Returns:
            受影响行数（0 = uuid 不存在，或没有任何字段可更新）。
        """
        value = as_uuid_str(asset_uuid)
        sets, params = self._build_update_sets(
            paths, base_dir=base_dir, context=f"uuid={value!r}",
        )
        if not sets:
            return 0
        params.append(value)
        return self._execute(
            f"UPDATE assets SET {', '.join(sets)} WHERE uuid = ?",
            tuple(params),
        ).rowcount

    def clear_and_snapshot(
            self, asset_uuid: UUIDLike
    ) -> Optional[ThumbnailPaths]:
        """永久删除时调用：清空全部缩略图列，返回清空前的快照。

        仓储不碰文件系统：调用方拿到快照后按 ``base + spec`` 组合自己
        unlink 文件。返回 ``None`` 表示 uuid 不存在。

        **调用时机**：仅限永久删除（清空回收站 / 清空源）。软删
        （``is_deleted = 1``）不要调这里 —— 软删必须保留缩略图供回收站
        预览，否则回收站里看不到图。
        """
        value = as_uuid_str(asset_uuid)
        snapshot = self.get_paths(value)
        if snapshot is None:
            return None

        set_clause = ", ".join(f"{c} = NULL" for c in ALL_THUMB_COLUMNS)
        self._execute(
            f"UPDATE assets SET {set_clause} WHERE uuid = ?", (value,)
        )
        logger.info(
            "cleared thumbnail paths uuid=%s base=%r", value, snapshot.base,
        )
        return snapshot

    def clear_and_snapshot_bulk(
            self, uuids: Sequence[UUIDLike]
    ) -> UuidKeyed[ThumbnailPaths]:
        """批量清空并返回快照：``{uuid: 清空前的路径快照}``。

        用于回收站批量清空 / 源 purge。仓储只清库；文件删除由调用方遍历
        返回值执行。不存在的 uuid 不出现在结果里。
        """
        snapshots = self.get_paths_bulk(uuids)
        if not snapshots:
            return {}

        set_clause = ", ".join(f"{c} = NULL" for c in ALL_THUMB_COLUMNS)
        sql = f"UPDATE assets SET {set_clause} WHERE uuid = ?"
        with self._transaction() as conn:
            for u in snapshots:
                conn.execute(sql, (u,))
        logger.info("cleared thumbnail paths: %d assets (uuid)", len(snapshots))
        return snapshots

    def get_paths(
            self, asset_uuid: UUIDLike
    ) -> Optional[ThumbnailPaths]:
        """按资产 uuid 取缩略图路径快照；不存在返回 ``None``。

        **不过滤** ``is_deleted``：回收站预览也要读得到。
        """
        return self._fetch_one_dto(
            ThumbnailPaths,
            f"""
            SELECT id, {self._path_columns()}
              FROM assets
             WHERE uuid = ?
            """,
            (as_uuid_str(asset_uuid),),
        )

    def get_paths_bulk(
            self, uuids: Sequence[UUIDLike]
    ) -> UuidKeyed[ThumbnailPaths]:
        """批量读缩略图路径（uuid 版）。

        返回 {asset_uuid: ThumbnailPaths}，缺失的 uuid 不在结果里；键为
        canonical ``str``（与 SQL/UI 侧口径一致）。不区分 ``is_deleted``：
        读取侧（含回收站）都走这里。
        """
        values = list(dict.fromkeys(as_uuid_str(u) for u in uuids))
        if not values:
            return {}

        result: dict[str, ThumbnailPaths] = {}
        cols = self._path_columns()
        for chunk in chunked(values):
            rows = self._fetchall(
                f"""
                SELECT uuid, {cols}
                  FROM assets
                 WHERE uuid IN ({placeholders(len(chunk))})
                """,
                tuple(chunk),
            )
            for row in rows:
                result[row["uuid"]] = ThumbnailPaths.from_row(row)
        return result

    def get_paths_by_source(
            self, source_id: int
    ) -> UuidKeyed[ThumbnailPaths]:
        """读某 source 下所有资产的缩略图路径快照，键是 asset uuid。

        供 SourceTrashService 在 purge 前调用——purge 之后 assets 行
        会被删除，届时无法再查到 thumb_path。
        **不过滤 is_deleted**（源清理场景下，软删资产也要一起处理）。
        """
        rows = self._fetchall(
            f"""
            SELECT uuid, {self._path_columns()}
              FROM assets
             WHERE source_id = ?
            """,
            (source_id,),
        ) or []
        return {r["uuid"]: ThumbnailPaths.from_row(r) for r in rows}

    # ------------------------------------------------------------------ #
    # 预热 / 巡检
    # ------------------------------------------------------------------ #
    def list_missing(
            self,
            specs: Sequence[ThumbSpec] = ALL_SPECS,
            limit: int = 500,
            source_id: Optional[int] = None,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[MissingThumbnailRow]:
        """列出缺少任意一个 spec 缩略图的资产（预热 / 补偿用）。

        Args:
            specs: 判定「缺失」的 spec 集合。
            limit: 最多返回行数。
            source_id: 只统计该 source 的资产；None 表示不限。
            visibility: 可见性口径。默认 ``VISIBLE``（软删 / 隐藏的不补）；
                要给回收站补图就传 ``AssetVisibility.TRASH``。
        """
        cols = [SPEC_TO_COLUMN[s] for s in specs if s in SPEC_TO_COLUMN]
        if not cols:
            return []

        where_null = " OR ".join(f"{c} IS NULL" for c in cols)

        clauses: list[str] = []
        params: list = []

        clause, clause_params = visible_where("", visibility)
        if clause:
            clauses.append(f"({clause})")
            params.extend(clause_params)

        clauses.append(f"(thumb_path IS NULL OR ({where_null}))")

        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)

        params.append(limit)
        where_sql = " AND ".join(clauses)

        sql = f"""
            SELECT id, uuid, source_id, file_path, file_hash,
                   {self._path_columns()}
              FROM assets
             WHERE {where_sql}
             ORDER BY modified_at ASC
             LIMIT ?
        """
        rows = self._fetchall(sql, tuple(params)) or []
        return [MissingThumbnailRow.from_row(r) for r in rows]

    def count_by_status(self) -> ThumbnailStats:
        """统计有/无缩略图的数量，用于监控面板。只统计活跃资产。"""
        row = self._fetchone(
            """
            SELECT
              COUNT(*)                                                       AS total,
              SUM(CASE WHEN thumb_path        IS NOT NULL THEN 1 ELSE 0 END) AS has_base,
              SUM(CASE WHEN thumb_large_path  IS NOT NULL THEN 1 ELSE 0 END) AS has_large,
              SUM(CASE WHEN thumb_medium_path IS NOT NULL THEN 1 ELSE 0 END) AS has_medium,
              SUM(CASE WHEN thumb_small_path  IS NOT NULL THEN 1 ELSE 0 END) AS has_small
              FROM assets
             WHERE is_deleted = 0
            """
        )
        if row is None:
            return ThumbnailStats()
        return ThumbnailStats(
            total=row["total"] or 0,
            has_base=row["has_base"] or 0,
            has_large=row["has_large"] or 0,
            has_medium=row["has_medium"] or 0,
            has_small=row["has_small"] or 0,
        )

    # ------------------------------------------------------------------ #
    # 任务输入（默认过滤 is_deleted，仅供生成侧）
    # ------------------------------------------------------------------ #
    def get_task_input(
            self,
            asset_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[ThumbnailTaskInput]:
        """取渲染缩略图所需的上下文（join ``ingest_source`` 拿 ``source_path``）。

        仅供**生成侧**调用：默认按 ``VISIBLE`` 口径（软删 / 源删除 / 用户隐藏
        的资产返回 ``None``）。回收站预览要生成缩略图时传
        ``AssetVisibility.TRASH``。

        读取场景请改用 :meth:`get_paths` / :meth:`get_paths_bulk` —— 它们不过滤
        任何可见性，因为「路径存不存在」与「该不该展示」是两件事。
        """
        return self._task_input_where(
            "a.uuid", as_uuid_str(asset_uuid), visibility=visibility,
        )

    # ------------------------------------------------------------------ #
    # 内部工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def _path_columns() -> str:
        """构造 SELECT 里的缩略图列清单（逗号分隔，无前缀）。"""
        return ", ".join(ALL_THUMB_COLUMNS)

    def _task_input_where(
            self,
            where_col: str,
            where_val: Any,
            *,
            visibility: Optional[AssetVisibility],
    ) -> Optional[ThumbnailTaskInput]:
        """``get_task_input`` 的 SQL：``where_col`` 只接受 ``a.uuid``。

        保留参数化是历史形态；现在只有 uuid 一个调用点，白名单仍然保留，
        因为它同时也是"别把外部字符串拼进 SQL 标识符位"的守卫。
        """
        if where_col != "a.uuid":
            raise ValueError(f"unsupported where column: {where_col!r}")

        clause, clause_params = visible_where("a", visibility)
        where = f"{where_col} = ?"
        if clause:
            where += f" AND {clause}"

        return self._fetch_one_dto(
            ThumbnailTaskInput,
            f"""
                SELECT a.id            AS id,
                       a.uuid          AS uuid,
                       a.source_id     AS source_id,
                       s.source_path   AS source_path,
                       a.file_path     AS file_path
                  FROM assets a
                  LEFT JOIN ingest_source s
                         ON s.id = a.source_id
                        AND s.is_deleted = 0
                 WHERE {where}
                """,
            (where_val, *clause_params),
        )

    @staticmethod
    def _build_update_sets(
            paths: Mapping[ThumbSpec, Optional[str]],
            *,
            base_dir: str | None | UnsetType = UNSET,
            context: str = "",
    ) -> tuple[list[str], list]:
        """构造 SET 子句；未知 spec 记录 warning 并跳过。

        base_dir 用 UNSET 哨兵区分「不更新」与「置 NULL」。
        """
        sets: list[str] = []
        params: list = []

        if base_dir is not UNSET:
            sets.append(f"{BASE_COLUMN} = ?")
            params.append(base_dir)

        for spec, rel_path in paths.items():
            col = SPEC_TO_COLUMN.get(spec)
            if col is None:
                logger.warning(
                    "unknown thumbnail spec: %r%s, skipped",
                    spec,
                    f" ({context})" if context else "",
                )
                continue
            sets.append(f"{col} = ?")
            params.append(rel_path)

        return sets, params
