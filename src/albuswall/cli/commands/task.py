#
"""任务域命令：只读观测（``task.*``）。

依赖走 ``container.require``，在 ``setup`` 顶部解析一次并由闭包捕获；
handler 体内不再碰容器。``groups`` / ``acl`` 留空 —— 这批命令全匿名，
权限接线（subject provider）尚未落地。

``task`` 本身是**命名空间入口**：裸 ``task`` 打子命令清单，``task stats``
转给 ``task.stats``。入口必须**在叶子之后**注册（``register_namespace``
要从注册表里读子命令）。
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from albuswall.core import Container

from ..command import CommandRegistry
from ._namespace import register_namespace


def setup(registry: CommandRegistry, container: Container) -> None:
    task_service = container.require("task_service")

    @registry.command(
        "task.stats",
        help_="任务服务统计：队列、并发水位与背压计数",
        params=(),
    )
    def task_stats() -> dict[str, Any]:
        return {
            "stats": asdict(task_service.get_stats()),
            "queue_size": task_service.queue_size,
            "global_concurrency_max": task_service.global_concurrency_max,
            "global_concurrency_available":
                task_service.global_concurrency_available,
            "global_concurrency_current": task_service.global_concurrency_current,
        }

    register_namespace(
        registry,
        "task",
        help_="后台任务服务（`task stats` 看队列与并发水位）",
    )
