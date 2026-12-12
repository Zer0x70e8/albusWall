#
"""source 域枚举：导入源候选状态 + 导入源运行时可用性。"""

from __future__ import annotations

from enum import Enum

__all__ = [
    "CandidateStatus",
    "SourceAvailability",
]


class SourceAvailability(str, Enum):
    """导入源**此刻**的可用性（运行时事实，**不落库**）。

    为什么要有这个枚举
    ------------------
    ``ingest_source`` 里的 ``is_deleted`` / ``disabled`` 是**持久**状态，
    而"设备还插着吗 / 盘还挂着吗"是**瞬时**状态：移动硬盘拔掉的那一刻，
    源配置一个字都没变，它下面的资产却已经读不出来了。此前没有这层表达，
    读路径只能把"源曾经在线"当成"源现在在线"，于是出现
    「缩略图还在、点开却没图」这种不报错的错位。

    取值与语义
    ----------
    ``ONLINE``          现在可用（设备在场 / 挂载就绪 / 目录可读）。
    ``DEVICE_OFFLINE``  设备源，但设备不在场（拔掉了，等触发器重新插入）。
    ``MOUNT_FAILED``    设备在场，但自动挂载失败（权限 / 占用 / 文件系统）。
    ``PATH_MISSING``    设备在场（或非设备源），但 ``source_path`` 不是目录。
    ``DISABLED``        用户禁用 / 配置层面不成立中的「用户主动」那一类。
    ``INVALID``         配置层面不成立（缺路径 / 设备标识非法 / 挂载点非法）。
    ``UNKNOWN``         还没被判定过，或源行已不存在。

    两个派生判定的分工（**不要混用**）
    ----------------------------------
    * :attr:`is_online`  —— "能不能扫 / 能不能读"：只有 ``ONLINE`` 为真。
    * :attr:`hides_assets` —— "它的资产该不该从默认读路径里消失"：只有
      **环境性**离线（设备不在场 / 挂载失败 / 目录不见了）为真。

    ``DISABLED`` / ``INVALID`` **不隐藏**资产，这是刻意的：禁用源是"别扫了"，
    不是"别看了"，既有语义里禁用源的资产仍然在库里可见；而配置写错时把整源
    资产藏起来，只会让用户以为照片丢了（那正是难查的一类故障）。这两个状态
    仍然会出现在 ``source.availability`` 里，供诊断使用。
    """

    ONLINE = "online"
    DEVICE_OFFLINE = "device_offline"
    MOUNT_FAILED = "mount_failed"
    PATH_MISSING = "path_missing"
    DISABLED = "disabled"
    INVALID = "invalid"
    UNKNOWN = "unknown"

    @property
    def is_online(self) -> bool:
        return self is SourceAvailability.ONLINE

    @property
    def hides_assets(self) -> bool:
        """该状态是否把源下的资产从**默认**读路径里过滤掉。"""
        return self in _HIDES_ASSETS


#: 模块级 frozenset：放进 Enum 体内会被 EnumMeta 收成成员。
_HIDES_ASSETS: frozenset[SourceAvailability] = frozenset({
    SourceAvailability.DEVICE_OFFLINE,
    SourceAvailability.MOUNT_FAILED,
    SourceAvailability.PATH_MISSING,
})


class CandidateStatus(str, Enum):
    """asset_candidate_cache.status 的合法取值。

    必须与 resources/sql/cache_schema.sql（缓存库）里的
    CONSTRAINT chk_candidate_status 严格一致。
    """

    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL

    def can_transition_to(self, target: "CandidateStatus") -> bool:
        return target in _ALLOWED_TRANSITIONS[self]


# ---- 状态机：放模块级，避免被 EnumMeta 收成成员 ----

_TERMINAL: frozenset[CandidateStatus] = frozenset({
    CandidateStatus.DONE,
    CandidateStatus.SKIPPED,
    CandidateStatus.FAILED,
})

_ALLOWED_TRANSITIONS: dict[CandidateStatus, frozenset[CandidateStatus]] = {
    # pending 允许直接到 skipped / failed：当前 ImportService 取的是 pending
    # 候选，``_process_batch`` **不** claim（全程状态仍是 pending），所以
    # skip / fail 都是 pending → 终态的直连转移。
    #   * PENDING → SKIPPED：未领取就被判"跳过"（path_invalid / magic_unknown）；
    #   * PENDING → FAILED ：未领取就判"失败"（文件消失 / worker 异常）。
    #     **改前缺失**：fail 候选永远停在 pending，被下一轮反复捞出重试，
    #     ValueError 只在日志里可见（既存 bug，本任务修掉）。
    # 注：PENDING → DONE 不在此列——导入成功时由仓储直接 UPDATE 落 DONE
    # （``CandidateRepository.mark_candidate_done``），不走状态机；保持允许集
    # 最小，避免掩盖"未领取就完成"的异常路径。
    CandidateStatus.PENDING: frozenset({
        CandidateStatus.PROCESSING,
        CandidateStatus.SKIPPED,
        CandidateStatus.FAILED,
    }),
    # processing 允许回到 pending：recover_stale_candidates 会把超时任务重置
    # processing → skipped / failed：为将来补 claim 流程预留（当前链路用不上）。
    CandidateStatus.PROCESSING: frozenset({
        CandidateStatus.DONE,
        CandidateStatus.SKIPPED,
        CandidateStatus.FAILED,
        CandidateStatus.PENDING,
    }),
    CandidateStatus.DONE: frozenset(),
    CandidateStatus.SKIPPED: frozenset(),
    CandidateStatus.FAILED: frozenset(),
}
