#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""albuswall 的主程序入口。

入口决策（``--cli`` / ``--main`` 强制开关 + 自动判断）在``entrypoint``，本模块
只负责主实例，**不碰命令面**：``albuswall.cli`` 由第一方插件
``albuswall.plugins.cli`` 装载（端点 + ``CliService`` + 业务命令注册表）。
本模块只负责把业务 service 装进容器，命令层通过容器 key 取用——那条边就是
两层之间唯一的契约。

启动顺序：

1. ``config assembly`` + ``log registry``：两阶段配置装配全在
   ``configue.bootstrap`` 里——``registry_config(container)`` 决定环境（应用身份
   取自 ``platform.app.APP``、主配置文件名取自 ``__about__``）并登记声明，
   ``setup_config(container)`` 播种 cache 目录、把 **default + cache + state**
   三个命名空间装进 ``Configue`` 门面、读出所有显式登记的文件，并把门面写进
   容器的 ``config`` / ``configue``。``log.bootstrap.registry_log()`` 同阶段把
   logger 名 / 格式 / 输出流 / 启动期缓冲登记进容器。主类本体不出现在本文件；
2. ``plugins``：解析 PluginManager 槽位；
3. ``setup log``：``log.bootstrap.setup_log()`` 从配置读 ``[log] config`` /
   ``[log] level``（与 ``albuswall`` 同一套语义），按 ``log_config.ini`` 装配
   结构、缺文件时退回 stderr，并重放启动期缓冲；
4. ``main_loop``：headless 主循环（阻塞、0 CPU、响应 SIGINT/SIGTERM）；
5. ``infrastructure`` + ``services``：仓库与服务（懒构造的容器工厂）；
6. ``命令面``：**由插件装**，不在本文件——``plugins.cli`` 在 ``setup`` 期调
   ``cli.bootstrap.registry_cli``（端点 + 服务进容器，``on_init`` bind），在
   ``start`` 期登记 ``on_loop`` 钩子（装配命令注册表 + 挂 handler，排在
   ``main_loop_service.start()`` 之后）。关掉它：``[plugin_disables] cli``。

退出时写回被调用方改过的配置行（``Configue.flush``）：没人改过就一个字节都不
动，``load`` 写进去的行是干净的。
"""

from __future__ import annotations

import gc
import logging
from pathlib import Path

# 声明 ``[cli]`` 段：配置器只填充**已声明**的行，所以声明必须早于 phase 1 的
# ``setup_config``。命令面的装配（端点 / 注册表 / handler）不在这里——
# 那是 ``albuswall.plugins.cli`` 的事。
from albuswall.cli.conf import CliConf  # noqa: F401
from albuswall.configue import Raw, configclass, read_ini_events
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    CONFIGUE_KEY,
    DEFAULT_NAMESPACE_NAME,
    registry_config,
    setup_config,
)
from albuswall.configue.loader import resolve_path
from albuswall.core import Application, Container, ExitCode, Runtime
from albuswall.entrypoint import HEADLESS_KEY, is_headless, startup
from albuswall.infrastructure import registry_infrastructure
from albuswall.log import getLogger
from albuswall.log.bootstrap import registry_log, setup_log
from albuswall.log.handlers import MemoryCacheHandler
from albuswall.repositories import registry_repository
from albuswall.service import register_service
from albuswall.utils.aop import advice

_logger = getLogger(__package__)

#: 第一方插件包（``builtin_ui`` 等）：按 ``@plugin`` 声明发现。
BUILTIN_PLUGINS_PACKAGE = "albuswall.plugins"

#: 禁用插件的配置段：``[plugin_disables]``，key 即插件名。
PLUGIN_DISABLE_SECTION = "plugin_disables"


@configclass(CONFIG_FILE_NAME, "")
class Confs:
    debug: bool = False


def plugin_disables(container: Container) -> set[str]:
    """从 ``[plugin_disables]`` 段读出被禁用的插件名。

    「运行期才知道 key」的合法场景：插件名可能来自第三方分发，声明期写不出
    ``@configclass`` 字段。重构后的配置器只枚举**已声明**的行，所以这里直接读
    主配置文件里那一段（存在即算禁用；值只是开关记法，与旧实现同语义）。
    """
    facade = container.get(CONFIGUE_KEY)
    if facade is None:
        return set()
    try:
        namespace = facade.get_namespace(DEFAULT_NAMESPACE_NAME)
        path = resolve_path(CONFIG_FILE_NAME, namespace)
    except Exception:  # noqa: BLE001 - 配置不可读 = 没有禁用项
        _logger.debug("plugin_disables: config file unavailable", exc_info=True)
        return set()
    if not path.exists():
        return set()
    return _read_disables(path)


def _read_disables(path: Path) -> set[str]:
    """读主配置文件里的 ``[plugin_disables]`` 段（key 即插件名）。

    走本项目的 INI 读层，而不是 stdlib 的 ``configparser``：主配置文件允许把
    「无段声明」的 key（``@configclass(file, "")``，例如 ``debug``）写在文件最
    前面，写回层也正是那样写的（见 ``configue._writer.ini`` 的根段规则）。
    ``configparser`` 要求每个 key 都落在某个段里，碰到这种**合法**的根级 key 会
    整份文件解析失败（``MissingSectionHeaderError``），禁用列表就被静默读空了。

    ``@include`` 事件不展开：与旧实现同语义——主文件里写下的行才算数。
    ``[plugin_disables.extra]`` 是**另一个段**（路径 ``("plugin_disables",
    "extra")``），它名下的 key 不算禁用项；所以这里要求路径正好是「段 + 名字」
    两层，和 ``configparser[section]`` 的旧语义一致。
    """
    try:
        events = read_ini_events(path, collect_comments=False)
        return {
            event.path[-1]
            for event in events
            if isinstance(event, Raw)
            and len(event.path) == 2
            and event.path[0] == PLUGIN_DISABLE_SECTION
        }
    except Exception:  # noqa: BLE001 - 读不动 = 没有禁用项
        _logger.warning("plugin_disables: cannot read %s", path, exc_info=True)
        return set()


def _boot(app: Application) -> None:
    """装配全部依赖"""
    container: Container = app.container()
    app.on_init(lambda: _logger.debug("Program bootstrap completed."))

    # phase 0: 入口开关
    #   ``--headless`` 只登记成容器里的事实，装配不受影响：界面（presenter /
    #   服务接线 / 快捷键）照旧起齐，界面侧在 ``loop`` hook 里据此跳过
    #   ``show_ui`` —— 见 ``albuswall.plugins.builtin_ui``。
    container.set(HEADLESS_KEY, is_headless())
    if container.get(HEADLESS_KEY):
        _logger.debug("--headless: main window will not be shown")

    # phase 1: config assembly + log registry
    #   两阶段装配全部下沉到 configue.bootstrap：registry_config() 决定环境并登记
    #   声明，setup_config() 造门面 / load / 写容器；入口不碰 slot 结构、cache
    #   播种、目录与文件名。
    #
    #   唯一的输入是启动位置：``--config <file>`` 指定主配置文件（它的目录成为
    #   配置目录，旁边的 ui.ini / log_config.ini / 主题根都跟着走），
    #   ``--path <name>=<dir>`` 逐个换掉 8 个平台目录。没给就全是平台默认——
    #   这一步是「这次启动读哪份配置」的唯一决定，之后不再改。
    where = startup()
    if where:
        _logger.info(
            "startup paths overridden: config=%s, dirs=%s",
            where.config_file, dict(where.paths) or "-",
        )
    registry_config(
        container,
        config_file=where.config_file,
        path_overrides=where.paths or None,
    )
    facade = setup_config(container)
    registry_log(container)
    app.resolve_slot("config")
    # 只写回被调用方改过的行；没人改就一个字节都不动（load 写的是干净的）。
    def _flush_config() -> None:
        """exit 钩子不接收返回值：``flush`` 的行数只有调用方自己关心。"""
        facade.flush()

    app.on_exit(_flush_config)

    # phase 2: plugins
    #   先 resolve 槽位（宿主可在 select_plugins 里替换管理器），再发现第一方
    #   插件包并 setup：``builtin_ui`` 在 setup 阶段挂 ``select_loop`` 候选，
    #   phase 4 的槽位解析因此可能拿到 Qt 主循环而不是 headless。
    app.resolve_slot("plugins")
    manager = app.plugins()
    manager.load_builtin(BUILTIN_PLUGINS_PACKAGE)
    manager.setup_all(disabled=plugin_disables(container))

    # phase 3: setup log
    setup_log(container)

    @advice("HeadlessMainLoop.lifecycle")
    def logged_main_loop(func):
        def w(*args, **kwargs):
            _logger.debug("HeadlessMainLoop entering wait().")
            results = func(*args, **kwargs)
            _logger.debug("HeadlessMainLoop exited.")
            return results

        return w

    # phase 4: main loop（headless：阻塞等待，无 UI）
    loop = app.resolve_slot("main_loop")
    container.set("main_loop", loop)

    # phase 5: gc
    gc.collect()
    gc.freeze()

    # phase 6: infrastructure + repositories + services
    #   顺序即依赖：仓库要 ``db``（database），服务要 ``task_service`` /
    #   ``trigger_facade`` / ``reconciler`` / ``main_loop``（上一相已放进容器）。
    #   全部懒构造：这里只写工厂，没人取用就不建连接、不起线程。
    registry_infrastructure(container)
    registry_repository(container)
    #   ``register_service`` 同时把信号拓扑接起来（扫描完成 → 导入 worker、
    #   访问到资产 → 按需缩略图、回收站变更 → 状态/触发器）并按依赖顺序登记
    #   ``on_boot`` / ``on_exit``。
    register_service(container)

    #
    if Confs().debug:
        _logger.info(
            "Debugging is on, and debug info will be collected. \n"
            "Note: This won't change the log level."
        )

    _logger.debug("Program boot registry finished.")
    app.on_exit(lambda: _logger.debug("Program stop."))


def _main(app: Application) -> ExitCode:
    _boot(app)
    return app.exec()


def main() -> ExitCode:
    """进程入口：装好顶层异常兜底后跑一遍 ``_boot`` + 主循环。"""
    logging.getLogger().setLevel(1)
    memory_handler = MemoryCacheHandler()
    _logger.addHandler(memory_handler)
    _logger.debug("Program start.")
    return Runtime(memory_handler).run_app(_main)


if __name__ == "__main__":
    raise SystemExit(main())

