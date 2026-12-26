#
"""作业登记处的容器注册（``job_service``）。"""

from __future__ import annotations

from albuswall.core import Container
from albuswall.log import getLogger

from .service import DEFAULT_KEEP_FINISHED, JobService

_logger = getLogger(__package__)


def register_job_service(container: Container) -> None:
    """注册 ``job_service``（容器单例）。

    执行体用容器里的 ``task_service``（``container.get``：**没有任务服务也是
    合法形态** —— 登记处会自己开一条 daemon 线程，单测 / 最小装配因此不用装
    TaskService）。生命周期不用挂钩子：登记处不持有线程、不持有连接，
    TaskService 关掉之后它的作业照样能被查（状态已经是 ``failed``）。
    """
    container.register(
        "job_service",
        lambda: JobService(container.get("task_service")),
        returns=JobService,
    )
    _logger.debug(
        "job service registered (keep_finished=%d)", DEFAULT_KEEP_FINISHED,
    )
