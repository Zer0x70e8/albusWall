#
"""``CandidateRepository``：**缓存库**（``cache_db``）里的候选缓存仓储。

为什么它单独一个仓储
--------------------
``asset_candidate_cache`` 是派生数据：导入流程的待处理队列，处理完即可清理。
它住在缓存库里（自己的 SQLite 文件），而 ``ingest_source`` / ``assets`` 住在
主库里 —— **两个库、两条连接**。所以本仓储只拿 ``cache_db`` 的连接器，不碰
主库；跨库的操作（"这批路径有没有见过"、"资产插入后候选置终态"）由装配层
组合两个仓储完成，任何一边都不需要认识另一个库。

代价与约定
----------
* 缓存库**没有外键**，``source_id`` 只是主库 ``ingest_source.id`` 的弱引用：
  源被删掉后这里可能留下孤儿候选，导入时按"源已不存在"失败收场；
* 因此 "源还在不在" 的校验在扫描侧（``SourceExecutor`` 开扫前先问
  ``IngestSourceRepository.exists``），本仓储不做、也无从做；
* 缓存表没有跨表事务：``assets`` 插入（主库）与候选置终态（缓存库）是**两次**
  提交。中间崩掉时候选仍是 pending，下一轮重新处理会撞唯一约束并落成
  ``skipped`` —— 与"重复导入"是同一个终态，因此这个窗口是无害的。

其它约定与主库仓储一致：状态字面量走 ``CandidateStatus``，列清单从
``AssetCandidateCache.COLUMNS`` 派生，读路径的枚举容错走 ``dto.utils.coerce_enum``。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Optional, Sequence

from albuswall.common.enums import CandidateStatus
from albuswall.dto.import_ import AssetCandidateCache
from albuswall.dto.utils import coerce_enum
from albuswall.utils.time import cutoff_str

from .base import BaseRepository
from .utils.sql_helpers import (
    MAX_PATHS_PER_QUERY,
    as_uuid_str,
    placeholders,
    unique_batch,
)

# ---- 从 DTO 派生的 SQL 片段（单一事实源：DTO.COLUMNS） ----

# 候选表 SELECT 列清单
_CANDIDATE_COLUMNS = ", ".join(AssetCandidateCache.COLUMNS)

# 候选表 INSERT 只写「用户提供」的列；其余列（id / created_at / status /
# claimed_*）交给 schema DEFAULT。显式绑定 NULL 会绕过 DEFAULT，反而把
# NOT NULL 列写坏，因此这里不能用 to_insert_params()。
_CANDIDATE_INSERT_COLUMNS = ("uuid", "path", "source_id", "mime_type")
_CANDIDATE_INSERT_SQL = (
    "INSERT OR IGNORE INTO asset_candidate_cache "
    f"({', '.join(_CANDIDATE_INSERT_COLUMNS)}) "
    f"VALUES ({placeholders(len(_CANDIDATE_INSERT_COLUMNS))})"
)

_UPDATE_CANDIDATE_STATUS_SQL = (
    "UPDATE asset_candidate_cache SET status = ? WHERE id = ?"
)

# 单次拉取 pending 的默认上限，避免无 limit 调用时全表扫描。
_DEFAULT_PENDING_LIMIT = 500


class CandidateRepository(BaseRepository):
    """导入候选缓存仓储（缓存库，``cache_db``）。"""

    # ---------- 读 ----------

    def existing_paths(self, source_id: int, *paths: str) -> set[str]:
        """返回这批路径里**已经入队**（候选表里有行）的那些。

        路径语义：必须与表内存储形式**完全一致**（相对 ``source_path`` 的
        POSIX 路径）。SQL 是纯字符串等值比较，不做绝对 / 相对归一。

        Raises:
            ValueError: 去重后的路径数超过单次查询的 SQLite 变量上限
                （``MAX_PATHS_PER_QUERY``）。调用方需要先分块。
        """
        unique_paths = unique_batch(paths, what="path batch")
        if not unique_paths:
            return set()

        rows = self._fetchall(
            f"SELECT path FROM asset_candidate_cache "
            f"WHERE source_id = ? AND path IN "
            f"({placeholders(len(unique_paths))})",
            (source_id, *unique_paths),
        )
        return {row["path"] for row in rows}

    def get_pending_candidates(
            self, limit: Optional[int] = None
    ) -> Sequence[AssetCandidateCache]:
        """获取状态为 pending 的候选记录，按 id 升序。

        limit=None 时使用 _DEFAULT_PENDING_LIMIT，避免无界全量拉取。
        """
        effective_limit = _DEFAULT_PENDING_LIMIT if limit is None else limit
        return self._fetch_all_dtos(
            AssetCandidateCache,
            f"SELECT {_CANDIDATE_COLUMNS} FROM asset_candidate_cache "
            f"WHERE status = ? ORDER BY id LIMIT ?",
            (CandidateStatus.PENDING.value, effective_limit),
        )

    def get_candidate_status(
            self, candidate_id: int
    ) -> Optional[CandidateStatus]:
        """返回候选记录的当前状态；不存在时返回 None。

        读路径按 DTO 契约用 ``coerce_enum`` 降级：脏状态不会抛错，
        会落到 ``pending``（与 schema DEFAULT 一致）。

        供 ImportService 在插资产失败返回 None 时，
        判断终态是 SKIPPED（重复导入）还是 FAILED（真失败）。
        """
        row = self._fetchone(
            "SELECT status FROM asset_candidate_cache WHERE id = ?",
            (candidate_id,),
        )
        if row is None:
            return None
        return coerce_enum(
            row["status"], CandidateStatus, CandidateStatus.PENDING
        )

    # ---------- 写 ----------

    def create_candidate_cache_batch(
            self, candidates: Sequence[AssetCandidateCache]
    ) -> int:
        """批量插入资产候选缓存记录，返回**提交尝试**的行数。

        仅写入 ``_CANDIDATE_INSERT_COLUMNS``（uuid / path / source_id /
        mime_type）；其余列（id / created_at / status / claimed_*）交给
        schema DEFAULT。``uuid`` 在写路径由 ``UUID→str`` 收口。

        返回值口径
        ----------
        返回的是「交给 INSERT 的行数」，**不是** ``SELECT COUNT(*)`` 的增量。
        原因是语句是 ``INSERT OR IGNORE``：

        * 撞 ``(source_id, path)`` 唯一索引的重复行被**静默丢弃**；
        * 违反列约束的行同样被静默丢弃——最典型的是 ``mime_type=None``
          撞 ``mime_type TEXT NOT NULL``（``AssetCandidateCache.mime_type``
          声明为 ``str``，传 ``None`` 属调用方违约）。

        因此"调用了但表里没多出行"不一定是事务没提交：先看是不是被
        ``OR IGNORE`` 吞掉了。事务边界由 :meth:`BaseRepository._transaction`
        负责（正常路径 commit、异常 rollback），本方法不做额外处理。

        源存活校验
        ----------
        缓存库没有外键（跨库约束表达不出来），所以这里**不做**"源是否还在"的
        校验：老实现的 ``FOREIGN KEY constraint failed`` 兜底随外键一起消失了。
        守卫上移到了扫描侧（``SourceExecutor`` 开扫前问源还在不在），孤儿候选
        最多让导入按"源已不存在"失败一次，不会破坏任何数据。
        """
        if not candidates:
            return 0

        params = [
            (as_uuid_str(c.uuid), c.path, c.source_id, c.mime_type)
            for c in candidates
        ]

        with self._transaction() as conn:
            # 单出口：with 块内不 return。``_transaction`` 对"块内 return"
            # 本来就会正常 commit（@contextmanager 走的是恢复 yield 的正常
            # 路径，不是 throw），这里只是防御未来事务实现变化（try/finally
            # 外部 commit、加 retry / 嵌套事务等），并让日志与返回值共用
            # 同一处出口。
            conn.executemany(_CANDIDATE_INSERT_SQL, params)

        self.logger.debug(
            "Inserted %d candidate cache records (ignored duplicates if any).",
            len(params),
        )
        return len(params)

    def update_candidate_status(
            self, candidate_id: int, status: CandidateStatus
    ) -> None:
        """更新候选缓存的状态。入参使用 CandidateStatus，禁止裸字符串。"""
        current = self.get_candidate_status(candidate_id)
        if current is not None and not current.can_transition_to(status):
            raise ValueError(
                f"illegal transition: {current.value} -> {status.value} "
                f"(candidate_id={candidate_id})"
            )

        self._execute(
            _UPDATE_CANDIDATE_STATUS_SQL,
            (status.value, candidate_id)
        )

    def mark_candidate_done(self, candidate_id: int) -> None:
        """把候选落成终态 ``done``。

        **不走** :meth:`update_candidate_status` 的状态机：``PENDING → DONE``
        不在 ``CandidateStatus`` 的允许集里（那条转移代表"未领取就完成"，
        属于异常路径，允许集刻意不含它）。导入成功时资产已经进主库，候选必须
        收口，所以这里直接 ``UPDATE`` —— 与老实现 ``finalize_candidate`` 在
        同一事务里落 DONE 是同一个语义。
        """
        self._execute(
            _UPDATE_CANDIDATE_STATUS_SQL,
            (CandidateStatus.DONE.value, candidate_id),
        )

    def mark_candidate_failed(self, candidate_id: int) -> None:
        self.update_candidate_status(candidate_id, CandidateStatus.FAILED)

    def mark_candidate_skipped(self, candidate_id: int) -> None:
        self.update_candidate_status(candidate_id, CandidateStatus.SKIPPED)

    def recover_stale_candidates(self, timeout_seconds: int = 3600) -> int:
        """回收长时间停留在 processing 状态的候选记录，重置为 pending。"""
        cutoff = cutoff_str(timedelta(seconds=timeout_seconds))

        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE asset_candidate_cache "
                "SET status = ?, claimed_by = NULL, claimed_at = NULL "
                "WHERE status = ? "
                "  AND (claimed_at IS NULL OR claimed_at < ?)",
                (
                    CandidateStatus.PENDING.value,
                    CandidateStatus.PROCESSING.value,
                    cutoff,
                ),
            )
            recovered = cursor.rowcount

        if recovered:
            self.logger.info(
                "Recovered %d stale candidate(s) (timeout=%ds).",
                recovered, timeout_seconds,
            )
        else:
            self.logger.debug(
                "No stale candidates to recover (timeout=%ds).",
                timeout_seconds,
            )
        return recovered
