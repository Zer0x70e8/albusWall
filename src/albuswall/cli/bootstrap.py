#
"""cli 装配（bootstrap）：一次登记，两个生命周期钩子。

**装载点是插件，不是 boot**：``albuswall.plugins.cli`` 在 ``setup`` 阶段调
:func:`registry_cli`（端点 + 服务进容器、``on_init`` 钩子就位），在 ``start``
阶段登记 loop 钩子（见 :func:`mount_cli`）。``entry.main._boot`` 不碰命令面——
``[plugin_disables]`` 里关掉 ``cli` 就整块不装。

``registry_cli(container)`` 只做「装配」这一件事，启动/停止交给
``Application`` 的钩子（和 ``register_ipc`` 一样：装配写进容器，时机由钩子定）：

======================  =====================================================
``on_init``             bind 端点（单实例锁）。已有实例占着端点时唤醒它并
                        ``SystemExit`` —— 这一条由
                        ``infrastructure.ipc.register_ipc`` 注册。
``on_loop``             把 :class:`~.CliService` 挂成 handler：``ping`` 之外的
                        方法从这里开始有人应答。**由插件 ``start()`` 登记**，
                        于是它排在 ``main_loop_service.start()`` 之后：先起
                        主循环、再挂 handler，没有人会在主循环没就绪时敲进来。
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

读值的命名空间从容器里取（:func:`albuswall.configue.bootstrap.namespace_of`，
「容器 → 默认命名空间」那份唯一实现）：「装配好的 ``configue`` 门面优先，没有
门面就用默认库」。没有门面时配置项无值，两个开关都按**启用**处理——测试 /
最小装配的行为不变。

「读配置」与「装东西」分成两个函数，和 ``plugin.bootstrap`` 同一个口径：

=========================================  ====================================
:func:`registry_cli`（**包装**，只吃容器）  用容器读出命名空间，把两个开关解析成
                                          布尔，再连同其余参数一起交给实现
:func:`_registry_cli`（**实现**）           开关已经是定论（布尔），不再读配置；
                                          ``ipc`` 管理器与服务进容器
=========================================  ====================================

于是「``[cli] enabled = false`` 与 ``[ipc] enabled = false`` 各会发生什么」这件
事只写在实现里一处，单测也能直接喂两个布尔，不用造门面。

容器 key：:data:`CLI_MANAGER_KEY`（= ``"ipc"``，与 ``register_ipc`` 写的是
同一个对象）与 :data:`CLI_SERVICE_KEY`。取用一律 ``container.require(...)``，
本模块没有全局单例。

端点身份不在这里拼：端点 / authkey 的缺省值来自
``infrastructure.ipc._endpoints``，应用名来自 ``infrastructure.platform.app``。
本模块只把可选的测试覆盖（``endpoint`` / ``authkey``）透传下去。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from albuswall.configue import DefaultNamespace, Namespace
from albuswall.configue.bootstrap import namespace_of
from albuswall.core import Application
from albuswall.infrastructure.ipc import (
    IpcManager,
    ipc_enabled,
    register_ipc,
)
from albuswall.log import getLogger

from ._service import CliService, build_service
from .conf import CLI_ENABLED_KEY, CLI_SECTION, CliConf, cli_enabled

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

_logger = getLogger(__name__)

#: ``[cli]`` 的**声明**在 ``cli.conf``（独立成文件是为了让 ``entry.main._boot`` 能在
#: ``setup_config`` 之前 import 到它——晚于 load 的声明会被配置器跳过）。上面
#: 的 ``CliConf`` / ``cli_enabled`` 是再导出，测试与文档照旧从这里取。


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
    """**包装**：只吃容器 —— 读出命名空间、把两个开关解析成布尔，交给实现。

    读值走 :func:`albuswall.configue.bootstrap.namespace_of`：装配好的门面优先，
    没有门面（测试 / 最小装配）退回 :data:`~albuswall.configue.DefaultNamespace`
    —— 配置项于是无值，两个开关都按**启用**处理。``enabled`` / ``ipc`` 给了就是
    显式覆盖（测试用），不再问配置。

    容器在这里只被**读**（取 ``configue`` 门面）；写容器是 :func:`_registry_cli`
    的事 —— 于是「配置说了什么」与「照着它装什么」两件事分得开。

    Args:
        container: duck-typed mapping（``get`` / ``set`` / ``register``）。
        endpoint: 端点覆盖；``None`` → 平台运行时目录下的端点。
        authkey: 认证密钥覆盖；``None`` → 运行时目录里的 authkey（缺失即生成）。
        meta: 附加到 ``ping`` 元信息里的字段。
        slow_call_seconds: 慢请求告警阈值，透传给管理器。
        enabled: ``[cli] enabled`` 的显式覆盖（测试 / 最小装配用）；``None`` →
            读配置。
        ipc: ``[ipc] enabled`` 的显式覆盖（测试 / 最小装配用）；``None`` → 读配置。

    Returns:
        同 :func:`_registry_cli`：服务本体，或命令面 / IPC 被禁用时的 ``None``。
    """
    namespace: Namespace = namespace_of(container) or DefaultNamespace
    return _registry_cli(
        container,
        namespace=namespace,
        endpoint=endpoint,
        authkey=authkey,
        meta=meta,
        slow_call_seconds=slow_call_seconds,
        enabled=cli_enabled(namespace) if enabled is None else enabled,
        ipc=ipc_enabled(namespace) if ipc is None else ipc,
    )


def _registry_cli(
        container: Container,
        *,
        namespace: Namespace,
        endpoint: str | None = None,
        authkey: bytes | None = None,
        meta: dict | None = None,
        slow_call_seconds: float = 0.2,
        enabled: bool = True,
        ipc: bool = True,
) -> CliService | None:
    """**实现**：把 IPC 端点管理器与请求处理服务装进容器（**不 bind、不挂 handler**）。

    ``enabled`` / ``ipc`` 到这一步已经是**布尔定论**（谁读的配置不关它的事），
    所以两个开关的顺序就写在下面这一处，读一遍就知道后果：

    1. ``ipc`` 为假 → 写 warning 并**拒绝启动**，返回 ``None``；什么都不登记
       （端点自然不存在）。命令面离不开 IPC，这是硬依赖。
    2. ``enabled`` 为假 → 端点照旧登记（``on_init`` 会 bind、``ping`` 能答），但
       **跳过** ``CliService``：命令面不启动，返回 ``None``。禁用命令面绝不会把
       IPC 一起关掉。

    时机全交给钩子：``on_init`` bind（由 ``register_ipc`` 注册）、``on_loop`` 挂
    handler（:func:`mount_cli`，由 ``plugins.cli`` 在 ``start()`` 里登记）、
    ``on_exit`` 收尾（这里挂 ``service.shutdown``）。

    Args:
        container: duck-typed mapping（``set`` / ``register`` / ``require``）。
        namespace: 传给 :func:`~albuswall.infrastructure.ipc.register_ipc` 的命名
            空间（端点 / 开关那一份配置从它读）。
        endpoint / authkey / meta / slow_call_seconds: 见 :func:`registry_cli`。
        enabled: ``[cli] enabled`` 的定论。
        ipc: ``[ipc] enabled`` 的定论。

    Returns:
        请求处理服务本体，同时也是容器 :data:`CLI_SERVICE_KEY` 下的单例；管理器在
        容器的 :data:`CLI_MANAGER_KEY` 下。命令面被禁用（或 IPC 被禁用导致 CLI
        拒绝启动）时返回 ``None``。
    """
    if not ipc:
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
        enabled=ipc,
    )

    if not enabled:
        _logger.info(
            "CLI is disabled ([cli] enabled = false): the command surface is "
            "not mounted, the IPC endpoint stays available (ping only)."
        )
        return None

    container.register(CLI_SERVICE_KEY, build_service, returns=CliService)
    service: CliService = container.require(CLI_SERVICE_KEY)
    Application.on_exit(service.shutdown)

    _logger.debug("cli registry done: endpoint=%s", manager.endpoint)
    return service


def mount_cli(container: Container) -> bool:
    """命令面上线：装配业务命令注册表 → 把服务挂成端点 handler。

    由 ``plugins.cli`` 在 ``start()`` 里登记成 ``on_loop`` 钩子，所以调用时
    ``_boot`` 已全部跑完（服务都在容器里）、端点已 bind（``on_init``）、
    ``main_loop_service.start()`` 也已执行（它登记得比本钩子早）。

    Returns:
        是否真的上线了（命令面被禁用 / 从未登记时返回 ``False``）。
    """
    service: CliService | None = container.get(CLI_SERVICE_KEY)
    if service is None:
        _logger.debug("cli mount skipped: no cli service in the container")
        return False
    service.mount(container)
    service.start()
    return True
