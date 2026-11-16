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

1. ``reg config & log`` + ``setup config``：``configue.bootstrap.registry_config()``
   只收「配置目录 + 文件名」两个事实——``reg()`` 登记配置文件、把实现选好
   （INI/JSON codec、``IniValueCodec``、``DefaultSerializer``、
   ``TextFileStore``）连同目录 / 登记参数放进容器；随后
   ``configue.bootstrap.setup_config()`` 从容器取原料、显式构造 ``Configue``
   （四个协作者全是必填构造参数）+ ``load()`` + ``bind()``。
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
from albuswall1.configue.bootstrap import registry_config, setup_config
from albuswall1.configue.strictness import Strictness
from albuswall1.core import Application, Container, ExitCode, Runtime
from albuswall1.infrastructure import registry_infrastructure
from albuswall1.infrastructure.platform.paths import CONFIG as _CONFIG_DIR
from albuswall1.log import getLogger
from albuswall1.log.bootstrap import registry_log, setup_log
from albuswall1.log.handlers import MemoryCacheHandler
from albuswall1.service import register_service

_logger = getLogger(__package__)

CONFIG_DIR = Path(_CONFIG_DIR)
CONFIG_FILE_NAME = "config.ini"


def _boot(app: Application) -> None:
    """装配全部依赖。只注册，不执行。"""
    container: Container = app.container()
    app.on_init(lambda: _logger.debug("Program bootstrap completed."))

    # phase 1: reg config & log + setup config
    #   registry_config / registry_log 只登记默认依赖（声明文件、默认后端、
    #   序列化器、级别 / 格式 / 缓冲等原料进容器），不构造任何最终对象；
    #   setup_config 才从容器取原料组装（构造 Configue + load() + 写 config /
    #   configue 两个键）。
    #
    #   strictness 在组合根**显式**写出来（不靠默认值）：albuswall1 自己的配置
    #   走严格读——读不出来的值当场炸，而不是悄悄变成 None。Configue.__init__
    #   的默认仍是 LEGACY，那是留给「不经装配、直接构造」的外部调用方的兼容面。
    registry_config(
        container, CONFIG_DIR, CONFIG_FILE_NAME,
        strictness=Strictness.STRICT,
    )
    setup_config(container)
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
