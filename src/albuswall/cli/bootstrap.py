#
"""cli 装配（bootstrap）：一次登记，两个生命周期钩子。

``registry_cli(container)`` 只做「装配」这一件事，启动/停止交给
``Application`` 的钩子（和 ``register_ipc`` 一样：装配写进容器，时机由钩子定）：

======================  =====================================================
``on_init``             bind 端点（单实例锁）。已有实例占着端点时唤醒它并
                        ``SystemExit`` —— 这一条由
                        ``infrastructure.ipc.register_ipc`` 注册。
``on_loop``             把 :class:`~.CliService` 挂成 handler：``ping`` 之外的
                        方法从这里开始有人应答。注册在这里而不是 ``on_init``，
                        是为了让端点先「活着」，业务面上线排在插件启动之后。
``on_exit``             摘 handler、释放端点。
======================  =====================================================

所以 ``on_init`` 与 ``on_loop`` 之间有一个很短的窗口：端点已 bind、handler 还没
挂。那期间的非 ping 请求由 IPC 层回 ``no_handler``（ping 照常可用）——这是
「端点先活、业务后接」的显式代价，不是半成品。

两个功能开关（都在主配置文件里声明，见 :class:`CliConf` 与
:class:`~albuswall.infrastructure.ipc.IpcConf`）：

===============  ==========================================================
``[cli] enabled`` ``false`` → **不挂命令面**：``CliService`` 不进容器、没有
                 handler；但 IPC 端点照旧 bind（``ping`` 还能答）。禁用命令面
                 **不会**连带禁用 IPC。
``[ipc] enabled`` ``false`` → 端点不 bind。命令面依赖端点，所以本模块**拒绝
                 启动 CLI**：写一条 warning 后什么都不登记（不进容器、不挂
                 钩子），主实例照常跑完其余阶段。
===============  ==========================================================

读值的命名空间从容器里取（:func:`_config_namespace`）：「装配好的 ``configue``
门面优先，没有门面就用默认库」。没有门面时配置项无值，两个开关都按**启用**
处理——测试 / 最小装配的行为不变。

容器 key：:data:`CLI_MANAGER_KEY`（= ``"ipc"``，与 ``register_ipc`` 写的是
同一个对象）与 :data:`CLI_SERVICE_KEY`。取用一律 ``container.require(...)``，
本模块没有全局单例。

端点身份不在这里拼：端点 / authkey 的缺省值来自
``infrastructure.ipc._endpoints``，应用名来自 ``infrastructure.platform.app``。
本模块只把可选的测试覆盖（``endpoint`` / ``authkey``）透传下去。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from albuswall.__about__ import __config_file_name__
from albuswall.configue import (
    DEFAULT_NAMESPACE_NAME,
    MISSING,
    DefaultNamespace,
    Namespace,
    configclass,
    get_value,
)
from albuswall.configue.bootstrap import CONFIGUE_KEY
from albuswall.core import Application
from albuswall.infrastructure.ipc import (
    IpcManager,
    ipc_enabled,
    register_ipc,
)
from albuswall.log import getLogger

from ._service import CliService, build_service

if TYPE_CHECKING:                       # static view only; never executed
    from albuswall.core import Container

__all__ = [
    "CLI_ENABLED_KEY",
    "CLI_MANAGER_KEY",
    "CLI_SECTION",
    "CLI_SERVICE_KEY",
    "CliConf",
    "cli_enabled",
    "registry_cli",
]

#: 端点管理器的容器 key：``register_ipc`` 写入的那个（``"ipc_service"`` 是它的别名）。
CLI_MANAGER_KEY: str = "ipc"

#: 请求处理服务（``_service.CliService``）的容器 key。
CLI_SERVICE_KEY: str = "cli_service"

#: 配置段名：``[cli]``。
CLI_SECTION: Final[str] = "cli"

#: 开关字段名：``enabled``。
CLI_ENABLED_KEY: Final[str] = "enabled"

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__

#: 声明绑定的命名空间：与 ``[log]`` 同为主配置文件的默认命名空间。
_NAMESPACE = DefaultNamespace

_logger = getLogger(__name__)


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, (CLI_SECTION,), namespace=_NAMESPACE)
class CliConf:
    """``[cli]`` 段的声明视图。

    ``enabled``：是否启用命令面（``help`` / ``version`` / ``config.*`` 这些
    经 IPC 提供的方法）。``false`` 只关命令面，**不**关 IPC 端点——端点是否
    bind 由 ``[ipc] enabled`` 单独决定。
    """

    enabled: bool = True


def cli_enabled(namespace: Namespace | None = None) -> bool:
    """``[cli] enabled``：命令面是否启用。

    未声明或没有值（配置文件没读 / 没有默认值）按**启用**处理：禁用必须由用户
    显式写出。
    """
    ns = _NAMESPACE if namespace is None else namespace
    value = get_value(ns, _CONFIG_FILE_NAME, (CLI_SECTION, CLI_ENABLED_KEY))
    return True if value is MISSING else bool(value)


def _config_namespace(container: Container) -> Namespace:
    """读两个开关用的命名空间：装配好的门面优先，否则默认库。

    ``main._boot`` 里 ``registry_cli`` 跑在 ``setup_config`` 之后，容器里有
    ``configue`` 门面；测试 / 最小装配里没有门面时用 ``DefaultNamespace``，
    此时配置项无值 → 两个开关都按启用处理。
    """
    facade = container.get(CONFIGUE_KEY)
    if facade is None:
        return DefaultNamespace
    return facade.get_namespace(DEFAULT_NAMESPACE_NAME)


def registry_cli(
        container: Container,
        *,
        endpoint: str | None = None,
        authkey: bytes | None = None,
        meta: dict | None = None,
        slow_call_seconds: float = 0.2,
        enabled: bool | None = None,
        ipc: bool | None = None,
) -> CliService | None:
    """把 IPC 端点管理器与请求处理服务装进容器，并挂好生命周期钩子。

    本函数**不 bind、不挂 handler**：``on_init`` 里 bind，``on_loop`` 里挂
    handler，``on_exit`` 里收尾（见模块 docstring 的时序表）。

    两个开关的顺序就是它们的依赖关系：

    1. ``[ipc] enabled`` 为假 → 写 warning 并**拒绝启动**，返回 ``None``；
       什么都不登记（端点自然不存在）。命令面离不开 IPC，这是硬依赖。
    2. ``[cli] enabled`` 为假 → 端点照旧登记（``on_init`` 会 bind、``ping``
       能答），但**跳过** ``CliService``：命令面不启动，返回 ``None``。
       禁用命令面绝不会把 IPC 一起关掉。

    Args:
        container: duck-typed mapping（``set`` / ``register`` / ``require``）。
        endpoint: 端点覆盖；``None`` → 平台运行时目录下的端点。
        authkey: 认证密钥覆盖；``None`` → 运行时目录里的 authkey（缺失即生成）。
        meta: 附加到 ``ping`` 元信息里的字段。
        slow_call_seconds: 慢请求告警阈值，透传给管理器。
        enabled: ``[cli] enabled`` 的显式覆盖（测试 / 最小装配用）；``None`` →
            读配置。
        ipc: ``[ipc] enabled`` 的显式覆盖（测试 / 最小装配用）；``None`` → 读配置。

    Returns:
        请求处理服务本体，同时也是容器 :data:`CLI_SERVICE_KEY` 下的单例；
        管理器在容器的 :data:`CLI_MANAGER_KEY` 下。命令面被禁用（或 IPC 被禁用
        导致 CLI 拒绝启动）时返回 ``None``。
    """
    namespace = _config_namespace(container)

    ipc_on = ipc_enabled(namespace) if ipc is None else ipc
    if not ipc_on:
        _logger.warning(
            "CLI refused to start: IPC is disabled ([ipc] enabled = false); "
            "the command surface needs the IPC endpoint."
        )
        return None

    manager: IpcManager = register_ipc(
        container,
        endpoint=endpoint,
        authkey=authkey,
        meta=meta,
        slow_call_seconds=slow_call_seconds,
        namespace=namespace,
        enabled=ipc_on,
    )

    cli_on = cli_enabled(namespace) if enabled is None else enabled
    if not cli_on:
        _logger.info(
            "CLI is disabled ([cli] enabled = false): the command surface is "
            "not mounted, the IPC endpoint stays available (ping only)."
        )
        return None

    container.register(CLI_SERVICE_KEY, build_service, returns=CliService)
    service: CliService = container.require(CLI_SERVICE_KEY)

    # 业务面在 on_loop 上线：此时插件已 start，端点早已 bind（on_init）。
    def _mount(_app: Application) -> None:
        service.start()

    Application.on_loop(_mount)
    Application.on_exit(service.shutdown)

    _logger.debug("cli registry done: endpoint=%s", manager.endpoint)
    return service
