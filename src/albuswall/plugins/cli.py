#
"""cli —— 命令面插件：端点 + ``CliService`` + 业务命令注册表。

为什么是插件而不是 ``entry.main._boot``
================================

命令面是**可换 / 可关**的一块：它 owns IPC 端点、请求分派与 85 条业务命令。
放进 ``_boot`` 会变成"关不掉的主干"，而插件（``[plugin_disables] cli = false``）
天然可关。宿主 boot 因此不 import ``albuswall.cli`` 的任何装配函数。

两段时机，缺一不可
==================

=========================  ==================================================
``setup``（phase 2）        :func:`~albuswall.cli.bootstrap.registry_cli`：
                           端点管理器 + ``CliService`` 进容器，``on_init``
                            绑定钩子就位（**必须早于 init 阶段**，端点 = 单实例锁）
``start``（``exec`` 里、   :func:`~albuswall.cli.bootstrap.mount_cli` 登记成
init 之后、loop 之前）     ``on_loop`` 钩子：装配命令注册表 → 挂 handler。
                            此刻 ``_boot`` 已全部跑完（服务都在容器里），
                            ``main_loop_service.start()`` 也已执行（它登记得
                            更早），所以「先起主循环、再挂 handler」这个顺序
                            由**登记顺序**保证，而不是靠 sleep / 重试
=========================  ==================================================

``start`` 里才登记 loop 钩子的原因：插件 ``setup`` 全部发生在 ``_boot``
之内，那时登记会排在 ``register_service`` 的 ``on_loop`` **之前**，handler 就
比主循环先上线了。``start_all()`` 在 ``exec`` 里、所有 ``_boot`` 期钩子之后
运行，正是"最后一个"的位置。

关闭的三条路径
==============

1. ``[plugin_disables] cli = false``（或插件管理器不给本插件 start）→ 整块不装：
   **端点也不 bind**（端点由本插件登记），单实例锁随之消失；
2. ``[cli] enabled = false`` → 端点照旧 bind（``ping`` 能答），命令面不挂；
3. ``[ipc] enabled = false`` → 本插件拒绝启动（warning），什么都不登记。

前两条的区别是有意的：想"只留 IPC、不要命令"用第 2 条；想"连 IPC 也不要"
才用第 1 条。
"""

from __future__ import annotations

from albuswall.core.plugins import PluginContext, plugin
from albuswall.log import getLogger

_logger = getLogger(__name__)

#: 容器 key：命令面本体（``cli.bootstrap.CLI_SERVICE_KEY`` 的镜像，避免
#: 本模块 import 期就拉起 cli 包）。
CLI_SERVICE_KEY = "cli_service"


@plugin("cli", version="1.0.0")
def cli(ctx: PluginContext):
    """装配命令面：``setup`` 期登记端点与服务，``start`` 期让业务面上线。

    工厂收 :class:`~albuswall.core.plugins.PluginContext`（与 ``BasePlugin.setup``
    同一个对象）；装配本体在 :mod:`albuswall.cli.bootstrap`，它收的是容器本体，
    所以这里把 ``ctx.container`` 交出去。
    """
    from albuswall.cli.bootstrap import mount_cli, registry_cli

    container = ctx.container
    service = registry_cli(container)
    if service is None:
        # [ipc] / [cli] 的开关已经各自打过日志，这里不再重复。
        return None

    def _mount() -> None:
        mount_cli(container)

    def start() -> None:
        # ``ctx.on("loop")`` 交的是**零参**回调（包成 ``hook(app)`` 由 ctx 负责），
        # 所以这里不必自己接住 ``app``；登记的时机仍是 start（见模块 docstring）。
        ctx.on("loop")(_mount)

    def stop() -> None:
        # 幂等：``registry_cli`` 也登记了 ``on_exit(service.shutdown)``，两条
        # 路径都会在收尾时跑到，``shutdown`` 自己防重入。
        service.shutdown()
        _logger.debug("cli: command surface stopped")

    return start, stop
