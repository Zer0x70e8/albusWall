#
"""后台作业登记处（``job_service``）：提交长命令 → 立刻拿 ``job_id`` → 查状态。

与多段回传（:mod:`albuswall.cli.progress`）是同一个长命令的**两条入口**：
那边是"连着等、边跑边看"，这边是"提交完走人、回头再看"。分工见
:mod:`albuswall.infrastructure.job.service` 的模块 docstring。
"""

from __future__ import annotations

from .bootstrap import register_job_service
from .service import (
    DEFAULT_KEEP_FINISHED,
    TERMINAL_STATES,
    JobService,
    JobSnapshot,
    JobState,
)

__all__ = [
    "DEFAULT_KEEP_FINISHED",
    "TERMINAL_STATES",
    "JobService",
    "JobSnapshot",
    "JobState",
    "register_job_service",
]
