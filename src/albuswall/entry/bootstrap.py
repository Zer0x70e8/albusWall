#
"""入口装配（bootstrap）：``entry.main`` 里除了「排 phase」以外的全部代码。

入口包里 :mod:`albuswall.entry.argv` 解析、:mod:`albuswall.entry.entrypoint`
判定、:mod:`albuswall.entry.main` 只把各域的 bootstrap 按 phase 顺序串起来。
本模块住在它们之间：**入口自己那一份装配** —— argv 的事实、进程壳、生命周期
日志、gc、``[debug]`` 提示。

一、argv 的**容器薄封装**（:func:`setup_argv`）
=============================================

``argv.parse`` 给一行 token、返回一个 :class:`~albuswall.entry.argv.Startup`，
不碰容器。本模块把它翻译成容器里的**事实**（都是魔术字符串：键就是那个词本身，
读者各自用自己那份常量指同一个词，装配层不必为此多一层依赖）：

======================  ===================================================
``"argv"``              :class:`~albuswall.entry.argv.Startup` 本体 —— 这次
                        启动的覆盖决定（位置 + ``--main-loop`` + 剩下的
                        argv）。``configue.bootstrap.registry_config`` 从这里
                        读「读哪份配置」；
``"headless"``          ``--headless`` 的布尔事实
                        （== :data:`albuswall.entry.entrypoint.HEADLESS_KEY`）。
                        界面侧（``plugins.builtin_ui``）在 ``loop`` hook 里据此
                        跳过 ``show_ui``；
``"main_loop_choice"``  命令行点名的主循环选项名（只在给了
                        ``--main-loop`` 时出现
                        == :data:`albuswall.plugin.conf.MAIN_LOOP_CHOICE_KEY`）。
                        由 :func:`albuswall.plugin.conf.configured_main_loop`
                        优先于 ``[plugin] main_loop`` 读走。
======================  ===================================================

只放事实、不放决定：主循环选谁仍由配置 + 选项注册表决定，本模块只如实记下
用户说了什么。

二、进程壳与生命周期
====================

* :func:`run_entry` —— ``main()`` 的那个壳：顶层异常兜底（``Runtime``）+ 启动期
  日志缓冲（``setup_log`` 之前日志先攒进 ``MemoryCacheHandler``，由 ``Runtime``
  重放）+ ``"Program start."``；
* :func:`setup_lifecycle` —— 进程生命周期的两条 debug 日志钩子（``init`` 上的
  ``"Program bootstrap completed."``、``exit`` 上的 ``"Program stop."``），外加
  「装配序列到此结束」那一句；
* :func:`setup_gc` —— phase 5 的 ``collect`` + ``freeze``；
* :func:`setup_debug_note` —— 根级 ``debug`` 那一行开着时的说明。

命名：**急切的用 ``setup_``**（与 ``setup_plugins(container)`` /
``setup_log(container)`` / ``setup_config(container)`` 同一个口径）—— 这里的
每一件都是当场做掉的（解析 argv、挂钩子、收垃圾），所以全部 ``setup_``。
"""

from __future__ import annotations

import gc
import logging
from typing import TYPE_CHECKING, Final

import albuswall
from albuswall.__about__ import __config_file_name__
from albuswall.configue import DefaultNamespace, configclass
from albuswall.core import Application, Runtime
from albuswall.log import getLogger
from albuswall.log.handlers import MemoryCacheHandler

from .entrypoint import is_headless, startup

if TYPE_CHECKING:                       # static view only; never executed
    from collections.abc import Callable

    from albuswall.core import Container, ExitCode

    from .argv import Startup

__all__ = [
    "ARGV_KEY",
    "HEADLESS_KEY",
    "MAIN_LOOP_CHOICE_KEY",
    "Confs",
    "debug_enabled",
    "run_entry",
    "setup_argv",
    "setup_debug_note",
    "setup_gc",
    "setup_lifecycle",
]

_logger = getLogger(__name__)

#: 容器键：这一次启动的解析结果（:class:`~albuswall.entry.argv.Startup`）。
ARGV_KEY: str = "argv"

#: 容器键：``--headless``（与 ``entrypoint.HEADLESS_KEY`` 同一个词）。
HEADLESS_KEY: str = "headless"

#: 容器键：``--main-loop``（与 ``plugin.conf.MAIN_LOOP_CHOICE_KEY`` 同一个词）。
MAIN_LOOP_CHOICE_KEY: str = "main_loop_choice"

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, "", namespace=DefaultNamespace)
class Confs:
    """主配置文件的**根级**声明（没有段头的那几行）。

    声明就放在用它的人旁边（:func:`setup_debug_note` 读它）：配置器是声明式的，
    不必为此单开一个 ``conf`` 模块 —— 只要**在 ``setup_config`` 的那次 load 之前**
    被 import 到就行，而本模块由 ``entry.main`` 模块级 import，时机与它以前住在
    ``entry.main`` 里时完全一致。

    ``debug``：是否收调试信息。只表达「多收一些调试信息」，**不改**日志级别 ——
    那是 ``[log] level`` 的事（:mod:`albuswall.log.bootstrap`）。
    """

    debug: bool = False


def debug_enabled() -> bool:
    """``debug`` 那一行是不是真的开着。

    读 :class:`Confs` 的类视图（key 在声明期就注册、默认值由 ``configclass``
    注入），``getattr`` 只是 ``ConfigMissingError``（继承 ``AttributeError``）的
    兜底：最小装配 / 单测里可能没有那个值，此时按**关**处理。
    """
    return bool(getattr(Confs(), "debug", False))


# ---------------------------------------------------------------- 进程壳 --


def run_entry(main: Callable[[Application], ExitCode]) -> ExitCode:
    """进程壳：装好顶层异常兜底与启动期日志缓冲，再跑一遍 ``main``。

    三步，都是「一次进程启动」的东西，与任何一块装配无关：

    1. **全量日志**：根 logger 的级别压到 ``1``（什么都收），够 ``Runtime`` 在出口
       处把调试信息一起吐出来；
    2. **启动期缓冲**：``MemoryCacheHandler`` 挂到**应用根 logger**
       （``albuswall``）上 —— 在 ``setup_log`` 之前还没有 handler，这些行不能丢，
       也不该现在就打出去；``Runtime`` 负责正常退出时摘掉它、异常退出时重放；
    3. **跑**：``Runtime(memory_handler).run_app(main)`` —— 顶层异常兜底 + 钩子
       收尾 + 退出码换算。

    Args:
        main: 收 ``Application`` 的那个函数（``entry.main._main``：``_boot`` +
            ``exec``）。

    Returns:
        进程退出码。
    """
    logging.getLogger().setLevel(1)
    memory_handler = MemoryCacheHandler()
    # **挂在应用根 logger 上，不是本模块的**：``log.bootstrap.registry_log`` 在
    # ``albuswall`` 这个 logger 上找它、``core.runtime`` 也在同一个 logger 上摘它。
    # 挂到 ``albuswall.entry.bootstrap`` 上就永远对不上 —— 正常路径 ``setup_log``
    # 找不到缓冲（启动期日志被丢掉、不重放），失败路径那个 handler 也摘不下来，
    # 之后这条 logger 的每条记录都被吞进一个永不打印的 buffer。
    # 名字与 ``log.bootstrap.LOGGER_NAME`` 是同一个事实（``albuswall.__name__``）。
    logging.getLogger(albuswall.__name__).addHandler(memory_handler)
    _logger.debug("Program start.")
    return Runtime(memory_handler).run_app(main)


# -------------------------------------------------------------- 生命周期 --


def setup_lifecycle() -> None:
    """进程生命周期的两条 debug 日志，外加「装配序列到此结束」。

    钩子是**进程级**的（``Application.on_init`` / ``on_exit`` 写的是全局钩子表，
    不是容器里那个宿主对象的方法），所以这里直接问 ``Application`` —— 容器只是
    被装配的东西，不参与这件事。

    ``on_init`` 排在 ``boot`` 钩子之后、界面的 ``init`` 之前：那是「装配全部登记
    完」的那一刻；``on_exit`` 挂在退出钩子表里。最后那条
    ``"Program boot registry finished."`` 是它被调用的那一刻打的 —— 所以
    ``entry.main._boot`` 把本函数放在序列最后。
    """
    Application.on_init(lambda: _logger.debug("Program bootstrap completed."))
    Application.on_exit(lambda: _logger.debug("Program stop."))
    _logger.debug("Program boot registry finished.")


def setup_gc() -> None:
    """phase 5：把启动期的一次性垃圾收掉，再把还在用的冻结起来。

    ``collect`` 收掉装配过程（import、声明、门面）留下的循环引用；``freeze`` 把
    剩下的对象移出分代回收 —— 它们活到进程结束，之后每次 gc 都不必再扫一遍。
    顺序反了就没意义（冻结之后新产生的垃圾不再被自动回收）。
    """
    gc.collect()
    gc.freeze()


def setup_debug_note() -> None:
    """根级 ``debug`` 开着时说明一句：收调试信息，但**不改**日志级别。"""
    if not debug_enabled():
        return
    _logger.info(
        "Debugging is on, and debug info will be collected. \n"
        "Note: This won't change the log level."
    )


# --------------------------------------------------------------- argv --


def setup_argv(container: Container) -> Startup:
    """解析 argv → 把结果写进容器（**只吃容器**的薄封装）。

    三步，顺序就是它们的依赖关系：

    1. **解析**：:func:`~albuswall.entry.entrypoint.startup` —— 它比 ``argv.parse``
       多一层「坏参数即用法错误」（:class:`SystemExit` + ``USAGE_ERROR``）。
       位置拼错、目录名不认识、``--config`` 指的配置文件不存在，都在这里当场
       失败，而不是装到一半才发现；
    2. **记日志**：位置被换过才报（``--main-loop`` 也让它 ``bool(where)`` 为真，
       但它不碰位置，不该打出一条 ``config=None, dirs=-``）；命令行点名主循环
       单独一条；
    3. **写容器**：见模块 docstring 的那三个键。

    Args:
        container: duck-typed mapping（至少要有 ``set``）。

    Returns:
        解析结果本体，同时也是容器 ``"argv"`` 下的值（调用方想直接用也行，
        但装配路径应当 ``container.require("argv")`` —— 事实只有一份）。
    """
    where = startup()

    if where.config_file is not None or where.paths:
        _logger.info(
            "startup paths overridden: config=%s, dirs=%s",
            where.config_file, dict(where.paths) or "-",
        )
    if where.main_loop:
        _logger.info(
            "main loop chosen on the command line: %s (overrides [plugin] "
            "main_loop)",
            where.main_loop,
        )

    container.set(ARGV_KEY, where)
    container.set(HEADLESS_KEY, is_headless())
    if container.get(HEADLESS_KEY):
        _logger.debug("--headless: main window will not be shown")
    if where.main_loop:
        container.set(MAIN_LOOP_CHOICE_KEY, where.main_loop)
    return where
