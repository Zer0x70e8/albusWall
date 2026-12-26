#
"""albuswall 基础设施层。

* ``ipc``      —— 端点 / 单实例锁 / JSON 帧协议 / 客户端 / 探活；
* ``platform`` —— 平台判定 / 应用目录与端点 / 私有资源权限 / 桌面会话 /
  tty / 通知。**所有平台分支与平台路径只在这里**，其它层一律调用它；
* ``cache``    —— cache 目录的随包模板播种（只补缺失、不覆盖）；
* ``fs``       —— 文件系统小工具；
* ``database`` —— SQLite 连接器（每线程一条连接）与 ``db`` 容器键；
* ``task``     —— 统一任务服务（线程 / 进程池 + 自适应并发）；
* ``trigger``  —— 触发器外观（APScheduler 定时 + 设备事件）；
* ``reconcile``—— 对账器（外部资源 ↔ db 记录的清理收口）。

配置的读 / 写 / 解析不在这里：那是 ``albuswall.configue`` 自己的事。

IPC 的装配归 ``albuswall.cli.bootstrap``（``registry_cli`` 调
:func:`register_ipc`，handler 由它注册的 ``on_loop`` 钩子挂上）。:func:`registry_infrastructure`
只登记**业务基础设施**（数据库 / 任务 / 触发器 / 对账器），不碰端点——端点
生命周期由 CLI 那一条链路负责。
"""
from __future__ import annotations

from albuswall.core import Container
from albuswall.log import getLogger

from .database import register_database
from .ipc import register_ipc
from .reconcile import register_reconciler
from .job import JobService, JobSnapshot, JobState, register_job_service
from .task import register_task_service
from .trigger import register_trigger_service

__all__ = [
    "register_database",
    "register_ipc",
    "register_reconciler",
    "JobService",
    "JobSnapshot",
    "JobState",
    "register_job_service",
    "register_task_service",
    "register_trigger_service",
    "registry_infrastructure",
]

_logger = getLogger(__name__)

#: 登记顺序 = 依赖顺序：``db`` → ``task_service`` → ``job_service`` →
#: ``trigger_facade`` → ``reconciler``（对账器要 ``task_service``）。
#: ``register_*`` 自己只往容器里写工厂（懒构造）并挂生命周期钩子，所以顺序只在
#: 「谁读谁的 key」上有意义。``job_service`` 的作业体投给 ``task_service``，所以
#: 排在它后面（工厂是惰性的，真正取用时两者都已登记）。
#:
#: 注意：``infrastructure/bootstrap.py`` 里有**同一张表的第二份**（那条路是给
#: 直接调 ``registry_infrastructure`` 的旧装配 / 测试用的）——加新基础设施时两处
#: 都要加，否则真启动的实例上那个 key 就是"没登记"。
_REG_MAP = {
    "database": register_database,
    "task": register_task_service,
    "job": register_job_service,
    "trigger": register_trigger_service,
    "reconcile": register_reconciler,
}


def registry_infrastructure(container: Container) -> None:
    """把业务基础设施装进容器（不含 IPC 端点）。

    ``entry.main._boot`` 在服务层之前调用：服务层的仓库要 ``db``、导入/缩略图 worker
    要 ``task_service``、源触发器要 ``trigger_facade``、源回收站要
    ``reconciler``。全部是**懒构造**的工厂：登记本身不建连接、不起线程。
    """
    for name, factory in _REG_MAP.items():
        factory(container)
        _logger.debug("infrastructure registered: %s", name)
