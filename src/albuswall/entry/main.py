#! /usr/bin/python3
"""albuswall 的主程序入口（composition root）：只按顺序调 bootstrap。

入口决策（``--cli`` / ``--main`` 强制开关 + 自动判断）在
:mod:`albuswall.entry.entrypoint`，本模块只负责主实例，**不碰命令面**：
``albuswall.cli`` 由第一方插件 ``albuswall.plugins.cli`` 装载（端点 +
``CliService`` + 业务命令注册表）。本模块只负责把业务 service 装进容器，命令层
通过容器 key 取用——那条边就是两层之间唯一的契约。

启动顺序（**每一块都住在它自己的 bootstrap 里**，本文件只剩顺序和日志；细节
去看那些函数自己的 docstring）：

======  ====================================================================
phase 0 :func:`albuswall.entry.bootstrap.setup_argv` —— argv 解析完，把
        「这次启动的事实」交给容器：``argv``（``--config`` / ``--path`` /
        ``--main-loop``）、``headless``、``main_loop_choice``
phase 1 ``configue.bootstrap``：``registry_config(container)`` 决定环境（应用
        身份取自 ``platform.app.APP``、主配置文件名取自 ``__about__``，**位置
        取自容器里的 ``argv``**）并登记声明、播种 cache 目录；
        ``setup_config(container)`` 把 **default + cache + state** 三个命名空间
        装进 ``Configue`` 门面、读出所有显式登记的文件、把门面写进容器的
        ``config`` / ``configue``，并挂上 ``on_exit`` 写回与 ``config`` 槽位；
        ``log.bootstrap.registry_log(container)`` 同阶段把 logger 名 / 格式 /
        输出流 / 启动期缓冲登记进容器
phase 2 :func:`albuswall.plugin.bootstrap.setup_plugins` —— 解析 PluginManager
        槽位、发现第一方插件包、按 ``[plugin_disables]`` 跑 ``setup``
phase 3 ``log.bootstrap.setup_log(container)`` —— 从配置读 ``[log] config`` /
        ``[log] level``，按 ``log_config.ini`` 装配结构、缺文件时退回 stderr，
        并重放启动期缓冲
phase 4 :func:`albuswall.plugin.bootstrap.setup_main_loop` —— 按
        ``[plugin] main_loop``（命令行 ``--main-loop NAME`` 压过它）从**选项
        注册表**里选一个主循环：默认 ``builtin``（内置 Qt 界面，随包插件提供），
        可选 ``web``（FastAPI 界面）或 ``headless``（无界面、阻塞、0 CPU、响应
        SIGINT/SIGTERM）；点名的选项没人登记时回落到 headless
phase 5 ``gc.collect()`` + ``gc.freeze()``
phase 6 ``infrastructure`` → ``repositories`` → ``services``：仓库与服务（懒
        构造的容器工厂）
======  ====================================================================

**命令面**：由插件装，不在这里——``plugins.cli`` 在 ``setup`` 期调
``cli.bootstrap.registry_cli``（端点 + 服务进容器、``on_init`` bind），在
``start`` 期登记 ``on_loop`` 钩子（装配命令注册表 + 挂 handler，排在
``main_loop_service.start()`` 之后）。关掉它：``[plugin_disables] cli``。

退出时写回被调用方改过的配置行（``Configue.flush``，钩子由
``configue.bootstrap.setup_config`` 挂在 ``on_exit``）：没人改过就一个字节都不
动，``load`` 写进去的行是干净的。

**本模块自己几乎什么都不做**：``_boot`` 只排 phase 顺序（每一行都是它那个域的
bootstrap，含入口自己的 :mod:`albuswall.entry.bootstrap`）；进程壳（顶层异常兜底
+ 启动期日志缓冲 + ``Runtime``）在 ``entry.bootstrap.run_entry``；生命周期日志、
gc、``[debug]`` 提示也在那里。本模块剩下的是「哪一段接哪一段」和一条 import 期
就生效的 AOP 织入（见 :func:`_logged_main_loop`）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

# 声明 ``[cli]`` / ``[plugin]`` / 根级 ``debug``：配置器只填充**已声明**的行，
# 所以声明必须早于 phase 1 的 ``setup_config``。命令面的装配（端点 / 注册表 /
# handler）不在这里 —— 那是 ``albuswall.plugins.cli`` 的事；``[plugin] main_loop``
# 的选项登记在插件里、读在 ``albuswall.core.options`` 的选择器里，本文件只负责
# 「让这几行被声明」：``[plugin]`` 的声明随 ``plugin.bootstrap``、根级 ``debug``
# 的声明随 ``entry.bootstrap`` 一起 import 进来（本文件因此**不直接** import
# ``albuswall.plugin.conf``）：各域的东西都经它们自己的 bootstrap。
from albuswall.cli.conf import CliConf  # noqa: F401
from albuswall.configue.bootstrap import registry_config, setup_config
from albuswall.infrastructure import registry_infrastructure
from albuswall.log import getLogger
from albuswall.log.bootstrap import registry_log, setup_log
from albuswall.plugin.bootstrap import setup_main_loop, setup_plugins
from albuswall.repositories import registry_repository
from albuswall.service import register_service
from albuswall.utils.aop import advice

from .bootstrap import (
    run_entry,
    setup_argv,
    setup_debug_note,
    setup_gc,
    setup_lifecycle,
)

if TYPE_CHECKING:                       # static view only; never executed
    from albuswall.core import Application, Container, ExitCode

_logger = getLogger(__package__)


@advice("HeadlessMainLoop.lifecycle")
def _logged_main_loop(func):
    """给 headless 主循环的 ``wait()`` 挂两条 debug 日志（:mod:`albuswall.utils.aop`）。

    **注册发生在本模块 import 的时候**，不是 ``_boot`` 里：这是进程级的织入，
    与「哪一次启动」无关，所以不占启动的 phase（它以前写在 ``_boot`` 中间，看
    上去像第 3.5 个阶段，其实只是在这里``@advice`` 一次）。切点本身在
    :class:`albuswall.core.main_loop.HeadlessMainLoop`。
    """
    def w(*args, **kwargs):
        _logger.debug("HeadlessMainLoop entering wait().")
        results = func(*args, **kwargs)
        _logger.debug("HeadlessMainLoop exited.")
        return results

    return w


def _boot(app: Application) -> None:
    """装配全部依赖：一个 phase 一行，每一行都是它那个域的 bootstrap。

    本函数**不再持有任何装配细节** —— 每块都住在自己的 bootstrap 里
    （``entry`` / ``configue`` / ``plugin`` / ``log`` / ``infrastructure`` /
    ``service``），这里只剩「按什么顺序调」：

    ========  ==============================================================
    phase 0   :func:`albuswall.entry.bootstrap.setup_argv` —— argv 解析出来，
              三个事实进容器：``argv``（位置 + ``--main-loop``）、``headless``、
              ``main_loop_choice``
    phase 1   ``configue.bootstrap``：``registry_config``（读容器里那份 ``argv``
              决定「这次读哪份配置」）→ ``setup_config``（门面 + load + 写容器，
              顺手挂上 ``on_exit`` 写回与 ``config`` 槽位解析）→
              ``log.bootstrap.registry_log``
    phase 2   :func:`albuswall.plugin.bootstrap.setup_plugins` —— 解析
              ``plugins`` 槽位、发现第一方插件包、按 ``[plugin_disables]`` 跑
              ``setup``（插件在 ``setup`` 阶段登记自己的主循环选项）
    phase 3   ``log.bootstrap.setup_log`` —— 读 ``[log]`` 装结构 + 重放启动期缓冲
    phase 4   :func:`albuswall.plugin.bootstrap.setup_main_loop` —— 按
              ``[plugin] main_loop`` 从选项注册表选一个主循环，写进容器
    phase 5   :func:`albuswall.entry.bootstrap.setup_gc` —— ``collect`` +
              ``freeze``
    phase 6   ``infrastructure`` → ``repositories`` → ``services``（顺序即依赖，
              全部懒构造：这里只写工厂，没人取用就不建连接、不起线程），收尾是
              ``entry.bootstrap`` 的两条：``setup_debug_note``（根级 ``debug``
              开着时说明一句）与 ``setup_lifecycle``（进程生命周期的 debug 日志
              钩子 + 「装配序列到此结束」）
    ========  ==============================================================

    这些顺序都不是随手排的，改一个要连着看它的两端：插件必须先 ``setup`` 才
    登记得了主循环候选（phase 2 < 4）；服务要 ``main_loop`` / ``db`` /
    ``task_service``（phase 6 在 4 之后）；``registry_config`` 要容器里的
    ``argv``（phase 0 < 1）。
    """
    container: Container = app.container()

    # phase 0: 入口开关（--headless / --main-loop / --config / --path）
    setup_argv(container)

    # phase 1: config assembly + log registry
    #   两阶段装配全部下沉到 configue.bootstrap：registry_config() 决定环境并
    #   登记声明（位置取自容器里的 ``argv``），setup_config() 造门面 / load /
    #   写容器并收尾（on_exit 写回 + config 槽位）。入口不碰 slot 结构、cache
    #   播种、目录与文件名。
    registry_config(container)
    setup_config(container)
    registry_log(container)

    # phase 2: plugins
    setup_plugins(container)

    # phase 3: setup log
    setup_log(container)

    # phase 4: main loop
    setup_main_loop(container)

    # phase 5: gc（collect + freeze 都在 entry.bootstrap 里）
    setup_gc()

    # phase 6: infrastructure + repositories + services
    registry_infrastructure(container)
    registry_repository(container)
    #   ``register_service`` 同时把信号拓扑接起来（扫描完成 → 导入 worker、
    #   访问到资产 → 按需缩略图、回收站变更 → 状态/触发器）并按依赖顺序登记
    #   ``on_boot`` / ``on_exit``。
    register_service(container)

    # 收尾：根级 ``debug`` 的说明 + 生命周期日志钩子（最后一句
    # ``"Program boot registry finished."`` 是它打的，所以排在序列末尾）
    setup_debug_note()
    setup_lifecycle()


def _main(app: Application) -> ExitCode:
    _boot(app)
    return app.exec()


def main() -> ExitCode:
    """进程入口：进程壳（异常兜底 / 启动缓冲 / ``Runtime``）交给 bootstrap。

    本函数只回答「这一次进程要跑的是哪一段」——``_main``：``_boot`` 排完
    phase，然后交给主循环 ``exec()``。
    """
    return run_entry(_main)


if __name__ == "__main__":
    raise SystemExit(main())

