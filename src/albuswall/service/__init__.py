#
"""albuswall 服务层（空转）。

命令面与 IPC 适配器已移除（``service.command`` 已删除）：本层不再向容器注册
``command_service`` / ``ipc_request_service``，也不再挂 ``on_loop`` /
``on_exit`` 钩子。:func:`register_service` 保留为空转接线，``main._boot`` 已经
不调用它；IPC 的 handler 现在由 ``albuswall.cli.bootstrap.registry_cli`` 挂的
``on_loop`` 钩子上线，端点由 ``on_init`` / ``on_exit`` 钩子管。

:class:`~albuswall.service.config_settings.ConfigSettingsService` 仍然可用
（它是 ``configue`` 的读写门面，不依赖任何被删的模块），只是当前没有调用方；
需要时 ``from albuswall.service.config_settings import ConfigSettingsService``
自行构造，或用 ``container.require("configue")`` 走配置器本体。
"""

from __future__ import annotations

from albuswall.core import Container
from albuswall.log import getLogger

from .config_settings import ConfigSettingsService

__all__ = ["ConfigSettingsService", "register_service"]

logger = getLogger(__name__)


def register_service(container: Container) -> None:
    """服务层接线点：当前**空转**。

    不注册任何服务、不挂任何生命周期钩子。接回命令面时，把这里恢复成
    「注册 config_settings / command_service / ipc_request_service + on_loop
    装配 handlers」即可。
    """
    logger.debug(
        "service registry is a no-op (command service removed); container=%r",
        container,
    )
