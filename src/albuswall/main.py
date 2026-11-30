#! /usr/bin/python3
"""albuswall 的主程序入口。

装配的模块::

    core（应用/容器/主循环）
      + log（日志）
      + infrastructure.ipc / platform / fs
      + configue（声明表 + 加载器 + 解析器 + 写回 + 容器装配两阶段）

入口决策（``--cli`` / ``--main`` 强制开关 + 自动判断）在``entrypoint``，本模块
只负责主实例。命令注册表（``command`` / ``service.command``）已移除。``cli`` 子包提供
``bootstrap`` + ``_service``：端点会被 bind、``ping`` / ``help`` / ``version``
有人应答；客户端入口 ``cli.cli`` 走「解析 → 日志 → 内部命令 → 探活 → 远端执行
→ 输出」六阶段，探活失败以 ``SystemExit`` 退出。``infrastructure`` 与 ``service``
里保留的接线点仍是**空转**。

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
5. ``cli``：``registry_cli`` 把端点管理器与请求处理服务放进容器，启动/停止
   全部交给 ``Application`` 钩子（``on_init`` bind、``on_loop`` 挂 handler、
   ``on_exit`` 收尾）。

退出时写回被调用方改过的配置行（``Configue.flush``）：没人改过就一个字节都不
动，``load`` 写进去的行是干净的。
"""

# 故意不写 ``from __future__ import annotations``：本文件里立刻声明的
# ``@configclass`` 字段要拿到**真实类型**（``str``），而不是字符串 ``"str"``——
# 配置表的重复声明检查按注解对象比较，字符串与类型不是同一个。
import gc
import logging

from albuswall.cli.bootstrap import registry_cli
from albuswall.configue import configclass
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    registry_config,
    setup_config,
)
from albuswall.core import Application, Container, ExitCode, Runtime
from albuswall.log import getLogger
from albuswall.log.bootstrap import registry_log, setup_log
from albuswall.log.handlers import MemoryCacheHandler
from albuswall.utils.aop import advice

_logger = getLogger(__package__)


def _boot(app: Application) -> None:
    """装配全部依赖。只注册，不执行。"""
    container: Container = app.container()
    app.on_init(lambda: _logger.debug("Program bootstrap completed."))

    # phase 1: config assembly + log registry
    #   两阶段装配全部下沉到 configue.bootstrap：registry_config() 决定环境并登记
    #   声明，setup_config() 造门面 / load / 写容器；入口不碰 slot 结构、cache
    #   播种、目录与文件名。
    registry_config(container)
    facade = setup_config(container)
    registry_log(container)
    app.resolve_slot("config")
    # 只写回被调用方改过的行；没人改就一个字节都不动（load 写的是干净的）。
    app.on_exit(facade.flush)

    # phase 2: plugins（本包不加载任何插件，仅解析槽位）
    app.resolve_slot("plugins")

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

    # phase 6: cli
    #   ``registry_cli`` 把 ``IpcManager`` 与 ``_service.CliService`` 放进容器，
    #   时机交给钩子：``on_init`` bind 端点（已有实例占着时唤醒并 ``SystemExit``）、
    #   ``on_loop`` 把服务挂成 handler（``ping`` 之外的 ``help`` / ``version``
    #   从这里开始有人应答）、``on_exit`` 摘 handler + 释放端点。
    #   两个配置开关在这里生效：``[ipc] enabled = false`` → CLI 拒绝启动（warning，
    #   不登记任何东西）；``[cli] enabled = false`` → 只关命令面，IPC 端点照旧。
    registry_cli(container)

    # # 声明并读取两个用户目录 —— 声明写在**使用方**，装配层不知道这些键
    # @configclass(CONFIG_FILE_NAME, ("path",))
    # class UserPaths:
    #     """``[path]`` 段里用户可见的两个目录（默认配置里已给出）。"""
    #
    #     theme: str
    #     icons: str
    #
    # # 读用类级 ``current`` / ``require``；不要 ``UserPaths()``——它是**写**入口。
    # for name in ("theme", "icons"):
    #     print(f"[path] {name} = {getattr(UserPaths(), name)}")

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
