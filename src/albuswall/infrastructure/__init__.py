#
"""albuswall 基础设施层。

* ``ipc``      —— 端点 / 单实例锁 / JSON 帧协议 / 客户端 / 探活；
* ``platform`` —— 平台判定 / 应用目录与端点 / 私有资源权限 / 桌面会话 /
  tty / 通知。**所有平台分支与平台路径只在这里**，其它层一律调用它；
* ``cache``    —— cache 目录的随包模板播种（只补缺失、不覆盖）；
* ``fs``       —— 文件系统小工具。

配置的读 / 写 / 解析不在这里：那是 ``albuswall.configue`` 自己的事。
"""
from __future__ import annotations

from albuswall.core import Container

from .ipc import register_ipc

__all__ = ["register_ipc", "registry_infrastructure"]


def registry_infrastructure(container: Container) -> None:
    """注册基础设施：IPC（容器单例 + 钩子）。"""
    register_ipc(container)
