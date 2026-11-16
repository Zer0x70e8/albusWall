#
"""albuswall1 基础设施层（最小实现）。

只保留 IPC 运行所必需的四块：

* ``ipc``      —— 端点 / 单实例锁 / JSON 帧协议 / 客户端 / 探活；
* ``config``   —— INI / JSON 后端与文本读写的 codec 管道；
* ``platform`` —— 平台判定 / 应用目录与端点 / 私有资源权限 / 桌面会话 /
  tty / 通知。**所有平台分支与平台路径只在这里**，其它层一律调用它；
* ``fs``       —— 文件系统小工具。

**不**包含 database / task / trigger / reconcile —— 那是业务层的装配。
"""
from __future__ import annotations

from albuswall1.core import Container

from .config import register_config_backends
from .ipc import register_ipc

__all__ = ["register_config_backends", "register_ipc", "registry_infrastructure"]


def registry_infrastructure(container: Container) -> None:
    """注册基础设施：先 codec（无生命周期、幂等），后 IPC（容器单例 + 钩子）。"""
    register_config_backends()
    register_ipc(container)
