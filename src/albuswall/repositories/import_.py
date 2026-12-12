#
"""``ImportRepository``：导入流程在**主库**（``db``）上的 SQLite 仓储。

导入流程横跨两个库：

* 主库（``db``）：``assets`` / ``ingest_source`` —— 用户数据，本仓储；
* 缓存库（``cache_db``）：``asset_candidate_cache`` —— 派生数据，见
  :mod:`albuswall.repositories.candidate`。

两个库是两条连接，跨库操作在装配层组合两个仓储完成（扫描取"没见过的路径"、
导入把资产写入主库后再把候选置终态）。本仓储因此**只**认主库，不 hold 缓存
连接器，也不做任何跨库查询。

约定：
    - 列清单 / INSERT 占位符全部从 DTO 派生（DTO.COLUMNS / to_insert_params），
      仓储层不再手写第二份，字段增删只动 DTO。
    - 枚举容错走 ``dto.utils.coerce_enum``（读降级、写抛错）。
    - **本仓储不做字段加工**：入库前"能不能改资产字段"是服务层的事 ——
      改写链在 :mod:`albuswall.service.importer.mutators`，由
      ``ImportService._finalize`` 在调用 :meth:`ImportRepository.insert_asset`
      **之前**跑完。仓储只管把拿到的 DTO 原样写进主库，这样"写了什么就存了
      什么"在 SQL 边界上始终成立。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum
from typing import Optional
from uuid import UUID

from albuswall.dto.import_ import AssetCreate

from .base import BaseRepository
from .utils.sql_helpers import (
    MAX_PATHS_PER_QUERY,
    placeholders,
    unique_batch,
)

__all__ = [
    "MAX_PATHS_PER_QUERY",
    "AssetInsertResult",
    "AssetInsertStatus",
    "ImportRepository",
]

# 资产 INSERT：列名与占位符均从 AssetCreate.COLUMNS 生成，
# 与 AssetCreate.to_insert_params() 严格同序。
_INSERT_ASSET_SQL = (
    f"INSERT INTO assets ({', '.join(AssetCreate.COLUMNS)}) "
    f"VALUES ({placeholders(len(AssetCreate.COLUMNS))})"
)


class AssetInsertStatus(Enum):
    """一条 ``assets`` 插入的三种结局（候选的终态由调用方据此决定）。"""

    #: 插入成功，``AssetInsertResult.uuid`` 是新资产的对外标识。
    INSERTED = "inserted"
    #: 撞唯一约束（重复导入）：不是失败，对应候选的 ``skipped``。
    DUPLICATE = "duplicate"
    #: 其它失败（NOT NULL / CHECK / 临时 DB 错误）：对应候选的 ``failed``。
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class AssetInsertResult:
    """``ImportRepository.insert_asset`` 的返回值。

    :status: 三种结局之一；
    :uuid: 仅 ``INSERTED`` 时有值——assets 的对外标识（``assets.id`` 不外露）。
    """

    status: AssetInsertStatus
    uuid: Optional[UUID] = None


class ImportRepository(BaseRepository):
    """导入流程仓储（主库）。"""

    # ---------- 读 ----------

    def existing_asset_paths(self, source_id: int, *paths: str) -> set[str]:
        """返回这批路径里**已经是资产**（``assets`` 有行）的那些。

        路径语义：必须与表内存储形式**完全一致**（相对
        ``ingest_source.source_path`` 的 POSIX 路径）。SQL 是纯字符串等值
        比较，不在这里做绝对 / 相对归一——扫描侧写入的本来就是相对路径。
        库里的脏路径没有兼容 / 清洗路径：删库重新扫描即可（本项目不做数据
        迁移，见 ``Connector`` 的 schema 版本闸门 ``SchemaVersionError``）。

        调用方通常还要问一次缓存库（``CandidateRepository.existing_paths``），
        两边合起来才是"见过的路径"。

        Raises:
            ValueError: 去重后的路径数超过单次查询的 SQLite 变量上限
                (``MAX_PATHS_PER_QUERY``)。调用方需要自行分块后再调用，
                而不是期望本方法静默返回全量路径。
        """
        unique_paths = unique_batch(paths, what="existing_asset_paths() batch")
        if not unique_paths:
            return set()

        rows = self._fetchall(
            f"SELECT file_path FROM assets "
            f"WHERE source_id = ? AND file_path IN "
            f"({placeholders(len(unique_paths))})",
            (source_id, *unique_paths),
        )
        return {row["file_path"] for row in rows}

    def get_source_paths(self) -> dict[int, str]:
        """返回 {source_id: source_path}。

        供 ImportService 在调度前把 source_id 解析为绝对 source_path，
        再由子进程 process_candidate 拼出真实绝对路径。
        """
        rows = self._fetchall("SELECT id, source_path FROM ingest_source")
        return {row[0]: row[1] for row in rows}

    # ---------- 写 ----------

    def insert_asset(self, dto: AssetCreate) -> AssetInsertResult:
        """插入一条资产记录，并把结局分类给调用方。

        契约：仓储**不暴露** ``assets.id``（内部自增键），对外标识统一用
        ``uuid``（见 ``asset.py`` 的接口契约与 ``dto/CONVENTIONS.md`` ·
        UUID 统一）。

        为什么把"重复"和"失败"分开：候选的终态不一样（``skipped`` 而不是
        ``failed``），而这个区分只有 SQL 层说得准（唯一约束冲突）。分类留在
        这里，调用方只负责把结局翻译成候选状态——它不需要知道
        ``sqlite3.IntegrityError`` 这回事。

        注意：本方法只写**主库**。候选状态是缓存库的另一条连接，必须在事务
        之外由调用方写（见 :class:`CandidateRepository` 的模块文档：中间崩掉
        时候选仍是 pending，下一轮会撞唯一约束落成 ``skipped``）。
        """
        try:
            with self._transaction() as conn:
                conn.execute(_INSERT_ASSET_SQL, dto.to_insert_params())
            return AssetInsertResult(AssetInsertStatus.INSERTED, dto.uuid)

        except sqlite3.IntegrityError as e:
            msg = str(e).lower()
            if "unique" in msg:
                # 命中 assets.uuid / idx_assets_source_file_path_active
                # → 重复导入
                self.logger.info(
                    "Duplicate asset; nothing inserted "
                    "(uuid=%s, file_path=%s, source_id=%s): %s",
                    dto.uuid, dto.file_path, dto.source_id, e,
                )
                return AssetInsertResult(AssetInsertStatus.DUPLICATE)

            # 其它 IntegrityError（NOT NULL / CHECK 等）→ 真失败
            self.logger.exception(
                "IntegrityError not caused by uniqueness (uuid=%s): %s",
                dto.uuid, e,
            )
            return AssetInsertResult(AssetInsertStatus.FAILED)

        except Exception as e:
            self.logger.exception(
                "insert_asset failed (uuid=%s): %s", dto.uuid, e,
            )
            return AssetInsertResult(AssetInsertStatus.FAILED)
