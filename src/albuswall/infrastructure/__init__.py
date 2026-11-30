#
"""albuswall 基础设施层。

* ``ipc``      —— 端点 / 单实例锁 / JSON 帧协议 / 客户端 / 探活；
* ``platform`` —— 平台判定 / 应用目录与端点 / 私有资源权限 / 桌面会话 /
  tty / 通知。**所有平台分支与平台路径只在这里**，其它层一律调用它；
* ``cache``    —— cache 目录的随包模板播种（只补缺失、不覆盖）；
* ``fs``       —— 文件系统小工具。

配置的读 / 写 / 解析不在这里：那是 ``albuswall.configue`` 自己的事。

IPC 的装配现在归 ``albuswall.cli.bootstrap``（``registry_cli`` 调
:func:`register_ipc`，handler 由它注册的 ``on_loop`` 钩子挂上）。:func:`registry_infrastructure`
保留但**空转**——不创建 ``IpcManager``、不 bind 端点、不挂 ``on_init`` /
``on_exit`` 钩子，``main._boot`` 也不再调用它。
"""
from __future__ import annotations

from albuswall.core import Container
from albuswall.log import getLogger

from .ipc import register_ipc

__all__ = ["register_ipc", "registry_infrastructure"]

_logger = getLogger(__name__)


def registry_infrastructure(container: Container) -> None:
    """注册基础设施：IPC（容器单例 + 钩子）。

    当前**空转**：不注册任何东西、不改动 container。``register_ipc`` 的导入
    保留（``__all__`` 里仍是公开符号），便于将来一行恢复。
    """
    _logger.debug(
        "infrastructure registry is a no-op (ipc retained but unused): "
        "container=%r", container,
    )
