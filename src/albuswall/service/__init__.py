#
"""albuswall 服务层（最小实现）。

装配三样东西：

* ``config_settings``    —— ``ConfigSettingsService``：软件设置的读写门面，把
  ``configue`` 收窄成「列出 / 读取 / 修改 / 恢复默认 / 落盘」；
* ``command_service``     —— ``CommandService``：协议 dict → Dispatcher 执行；
* ``ipc_request_service`` —— ``IpcRequestService``：把 IPC handler 接到命令服务上。

除设置服务外，其余业务服务（相簿 / 资产 / 标签 / 缩略图 / 导入源 / 任务 /
触发器 …）在本最小实现中**全部不存在**，因此容器里也就没有它们对应的 key。

``command_service`` 构造时挂上 ``dispatch_errors.translate``：服务层抛的
``AppError`` 家族自带 ``code`` / ``exit_code``，因此在调度器的兜底分支里会被翻译成
带码的 ``DispatchError``，而不是一律退化成 ``command_error`` —— IPC 客户端也就能
按服务层声明的退出码退出。
"""

from __future__ import annotations

from albuswall.core import Application, Container
from albuswall.log import getLogger

from .command import CommandService, IpcRequestService, setup_handlers
from .command.dispatch_errors import translate
from .config_settings import ConfigSettingsService

__all__ = [
    "CommandService", "ConfigSettingsService", "IpcRequestService",
    "register_service",
]

logger = getLogger(__name__)


def _assemble_commands(container: Container) -> None:
    """装配内置命令 → 冻结注册表 → 挂上 IPC handler。

    三步必须在**同一个**回调里按序执行：

    * ``freeze()`` 是「装配已结束」的运行时断言；
    * handler 只能在注册表就绪后挂上，否则客户端会撞上「handler 已挂、
      注册表还空」的窗口（那时应该回 ``no_handler`` 而不是 ``unknown_command``）。
    """
    registry = container.require("command_registry")
    setup_handlers(registry, container)
    registry.freeze()
    container.require("ipc_request_service").start()
    logger.debug("commands assembled: %r", registry.names(include_hidden=True))


def register_service(container: Container) -> None:
    """注册（懒构造）设置服务、命令服务与 IPC 适配器。

    三者都是单例：``config_settings`` 只是门面的薄包装（依赖已在 phase 1 装进
    容器的 ``configue``）；``ipc_request_service`` 的生命周期（挂摘 IPC handler）
    由 ``main._assemble_commands`` 的 ``on_loop`` 钩子驱动 —— 顺序必须是
    「命令装配 + freeze」在前、「挂 handler」在后，否则客户端会撞上
    「handler 已挂、注册表还空」的窗口。
    """
    container.register(
        "config_settings",
        lambda c: ConfigSettingsService(c.require("configue")),
        returns=ConfigSettingsService,
    )
    container.register(
        "command_service",
        lambda c: CommandService(
            c.require("command_registry"), exception_translator=translate,
        ),
        returns=CommandService,
    )
    container.register(
        "ipc_request_service",
        lambda c: IpcRequestService(c.require("ipc"), c.require("command_service")),
        returns=IpcRequestService,
    )

    Application.on_loop(lambda _app: _assemble_commands(container))
    Application.on_exit(lambda: container.get("ipc_request_service").shutdown())
