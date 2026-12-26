#
"""入口包（``albuswall.entry``）：进程从 argv 走到主循环的那一层。

四个模块，各管一件事，顺序就是一次启动的时间线：

=======================================  ======================================
:mod:`albuswall.entry.entrypoint`        **判定**：这一进程是主实例还是客户端
                                         （``--cli`` / ``--main`` / ``--headless``
                                         / ``--main-loop`` + 自动判断），以及
                                         ``--headless`` 那条环境版开关；
:mod:`albuswall.entry.argv`              **解析**：主实例读哪份配置、8 个平台目录
                                         在哪、主循环用哪个选项（``--config`` /
                                         ``--config-name`` / ``--path`` /
                                         ``--main-loop``），一次定死；
:mod:`albuswall.entry.bootstrap`         **装配**：入口自己那一份 ——
                                         ``setup_argv(container)`` 把 argv 的事实
                                         交给容器（``argv`` / ``headless`` /
                                         ``main_loop_choice``），外加进程壳
                                         （``run_entry``）、生命周期日志、gc 与
                                         根级 ``debug`` 的声明；
:mod:`albuswall.entry.main`              **主实例**：``main()`` 装好顶层异常兜底
                                         后跑 ``_boot`` + 主循环，把各域的
                                         bootstrap 按 phase 顺序串起来。
=======================================  ======================================

前三个模块（``entrypoint`` / ``argv`` / ``bootstrap``）都**不碰容器以外的东西**
也不互相成环：``entrypoint`` import ``argv``（判定要用它摘掉启动开关），
``bootstrap`` import ``entrypoint``（解析要那层用法错误翻译），
``main`` import ``bootstrap``。方向是单向的。

**声明不单开 ``conf`` 模块**：配置器是声明式的，谁用谁声明就行（根级 ``debug``
的 ``@configclass`` 就在 ``entry/bootstrap.py`` 里，紧挨着读它的
``setup_debug_note``）——只要它在 ``setup_config`` 那次 load 之前被 import 到，
而 ``entry.main`` 的模块级 import 正好保证了这一点。

packages 层面**只有 ``__main__`` 在外面**：``albuswall/__main__.py`` 留在包根，
因为 ``python -m albuswall`` 只能由包根的 ``__main__`` 触发（它同时是
``[project.scripts]`` 指着的那个入口）。它只 import 本包，不重复判定逻辑。

本 ``__init__`` 只再导出 ``entrypoint`` + ``argv`` 的面 —— **不 import
``main`` / ``bootstrap``**：客户端分支（判定为「不是主实例」）只要判定那一层，
而 ``main`` 一被 import 就会拉起 ``configue`` / ``core`` / ``infrastructure``
的整棵装配图（见 ``albuswall.__main__`` 的说明）；``bootstrap`` 是给主实例装
配用的，同样不属于「只判定」的那条路。要它们就自己按模块 import。
"""

from .argv import (
    CONFIG_FLAG,
    CONFIG_NAME_FLAG,
    FLAGS,
    MAIN_FLAGS,
    MAIN_LOOP_FLAG,
    PATH_FLAG,
    PATH_NAMES,
    Startup,
    StartupError,
)
from .argv import parse as parse_startup
from .entrypoint import (
    HEADLESS_ENV,
    HEADLESS_KEY,
    MODE_CLI,
    MODE_FLAGS,
    MODE_HEADLESS,
    MODE_MAIN,
    PYTEST_ENV,
    dispatch_argv,
    force_mode,
    headless_from_env,
    is_headless,
    main_loop_choice,
    should_launch_main,
    startup,
)

__all__ = [
    "CONFIG_FLAG",
    "CONFIG_NAME_FLAG",
    "FLAGS",
    "HEADLESS_ENV",
    "HEADLESS_KEY",
    "MAIN_FLAGS",
    "MAIN_LOOP_FLAG",
    "MODE_CLI",
    "MODE_FLAGS",
    "MODE_HEADLESS",
    "MODE_MAIN",
    "PATH_FLAG",
    "PATH_NAMES",
    "PYTEST_ENV",
    "Startup",
    "StartupError",
    "dispatch_argv",
    "force_mode",
    "headless_from_env",
    "is_headless",
    "main_loop_choice",
    "parse_startup",
    "should_launch_main",
    "startup",
]
