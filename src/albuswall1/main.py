#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""albuswall1 —— 最小 IPC 实现的主程序入口。

这个包是 ``albuswall`` 的「按需裁剪副本」，只保留能**正常使用 IPC** 的
最小闭环::

    core（应用/容器/主循环）
      + log（日志）
      + infrastructure.ipc / config / platform / fs
      + configue（注册表 + 注册接口 + 协议 + 类型转换 + 序列化器 + 运行期
        + 装配层；运行期依赖全部由装配层注入）
      + command + service.command（命令注册表、分派、IPC 适配器）
      + handlers/builtin.py（ping / version / parse / help 四条诊断命令）
      + handlers/config.py（config.registry / info / keys / get 四条配置自省命令）

启动顺序与主程序一致，只是去掉了插件系统、数据库、任务与全部业务服务：

1. ``prepare cache`` + ``config assembly``：先 ``infrastructure.cache
   .ensure_cache_files()`` 把 cache 目录缺的随包模板补齐（只补缺失、不覆盖），
   再由 ``configue.multi.register_all()`` / ``setup_all()`` 装配 **main +
   cache 两个配置实例**（各自一组容器键，只有 main 抢当前作用域）；
   ``log.bootstrap.registry_log()`` 同阶段把 logger 名 / 格式 / 输出流 /
   启动期缓冲登记进容器。主类本体不出现在本文件；
2. ``plugins``：只解析默认的 PluginManager 槽位（本包不加载任何插件）；
3. ``setup log``：``log.bootstrap.setup_log()`` 从配置读 ``[log] config`` /
   ``[log] level``（与 ``albuswall`` 同一套语义），按 ``log_config.ini`` 装配
   结构、缺文件时退回 stderr，并重放启动期缓冲；
4. ``main_loop``：headless 主循环（阻塞、0 CPU、响应 SIGINT/SIGTERM）；
5. ``command_registry`` / ``ipc`` / ``service``：注册命令注册表、IPC 端点与
   命令服务；
6. ``on_loop``：装配 ``handlers``（``builtin`` + ``config``）→ ``freeze()`` →
   挂上 IPC handler。

IPC 端点与主程序**不同**（``albuswall1`` 而不是 ``albuswall``），所以两者可以
同时运行，互不干扰。
"""

from __future__ import annotations

import gc
import logging
from pathlib import Path

from albuswall1.command import registry_command_registry
from albuswall1.configue.multi import ConfigSlot, register_all, setup_all
from albuswall1.configue.registry import default_registry
from albuswall1.configue.strictness import Strictness
from albuswall1.core import Application, Container, ExitCode, Runtime
from albuswall1.infrastructure import registry_infrastructure
from albuswall1.infrastructure.cache import CACHE_FILE_NAME, ensure_cache_files
from albuswall1.infrastructure.platform.paths import CACHE as _CACHE_DIR
from albuswall1.infrastructure.platform.paths import CONFIG as _CONFIG_DIR
from albuswall1.log import getLogger
from albuswall1.log.bootstrap import registry_log, setup_log
from albuswall1.log.handlers import MemoryCacheHandler
from albuswall1.service import register_service

_logger = getLogger(__package__)

CONFIG_DIR = Path(_CONFIG_DIR)
CONFIG_FILE_NAME = "config.ini"
CACHE_DIR = Path(_CACHE_DIR)


def _assemble_config(container: Container) -> None:
    """准备 cache 目录 + 登记 / 装配 main 与 cache 两个配置实例。

    单独成函数是为了可测：``_boot`` 里剩下的部分（log / 主循环 / IPC / 服务）
    依赖进程级单例，而配置这一段只依赖容器。

    * cache 目录先播种（``ensure_cache_files``），播种后 cache slot 用
      ``optional=False``——文件一定存在，缺了就是真错误；
    * cache 实例用 ``default_registry().fork()``（多实例不能共享默认表），
      主配置继续走 ``default_registry()``（``config.registry`` 自省命令依赖它）；
    * 只有 main 抢当前作用域（``bind="main"``），cache 只进容器。
    """
    ensure_cache_files(CACHE_DIR)

    slots = (
        ConfigSlot(
            "main", CONFIG_DIR, CONFIG_FILE_NAME,
            strictness=Strictness.STRICT,
        ),
        ConfigSlot(
            "cache", CACHE_DIR, CACHE_FILE_NAME,
            registry=default_registry().fork(),
            strictness=Strictness.STRICT,
            optional=False,
        ),
    )
    register_all(container, slots)
    setup_all(container, slots, bind="main")


def _boot(app: Application) -> None:
    """装配全部依赖。只注册，不执行。"""
    container: Container = app.container()
    app.on_init(lambda: _logger.debug("Program bootstrap completed."))

    # phase 1: prepare cache + config assembly + log registry
    #   ``_assemble_config``：cache 目录播种（缺文件才从随包模板补，不覆盖）→
    #   ``register_all`` 登记 main / cache 两份声明 → ``setup_all`` 组装两个
    #   ``Configue``（main 写 ``config`` / ``configue``，cache 写 ``cache`` /
    #   ``cache_configue``；只有 main 抢当前作用域）。
    #   ``registry_log`` 只登记日志原料（logger 名 / 格式 / 输出流 / 缓冲），
    #   不构造 handler。
    #
    #   strictness 在组合根**显式**写出来（不靠默认值）：albuswall1 自己的配置
    #   走严格读——读不出来的值当场炸，而不是悄悄变成 None。Configue.__init__
    #   的默认仍是 LEGACY，那是留给「不经装配、直接构造」的外部调用方的兼容面。
    _assemble_config(container)
    registry_log(container)
    app.resolve_slot("config")

    # phase 2: plugins（本包不加载任何插件，仅解析槽位）
    app.resolve_slot("plugins")

    # phase 3: setup log
    setup_log(container)

    # phase 4: main loop（headless：阻塞等待，无 UI）
    loop = app.resolve_slot("main_loop")
    container.set("main_loop", loop)

    # phase 5: gc
    gc.collect()
    gc.freeze()

    # phase 6: infrastructure
    registry_command_registry(container)
    registry_infrastructure(container)

    # phase 7: service
    register_service(container)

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
