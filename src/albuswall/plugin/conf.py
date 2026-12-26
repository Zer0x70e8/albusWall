#
"""``[plugin]`` 段的声明：主循环这个容器键要**选哪个选项**。

主循环的可替换性走的是选项注册表（:mod:`albuswall.utils.options`）：core 登记
``headless``，界面插件登记 ``builtin`` / ``web``，**用哪个由这条配置决定**，而
不是由「谁最后注册」决定。所以一个插件往注册表里放选项，不会因为 setup 顺序就把
别人挤掉；用户想留 headless、又不想卸掉界面插件，写一行配置就够了：

.. code-block:: ini

    [plugin]
    main_loop = builtin      # 用内置界面（默认）；没装 PySide6 时自动回落 headless
    main_loop = web          # 用 Web 界面（builtin_web 登记的那个候选）
    main_loop = headless     # 明确要无界面主循环

默认 **builtin**：装了界面就起界面 —— 与这条选项出现之前的行为一致（那时
``builtin_ui`` 的候选是靠 priority 挤掉 headless 的）。点名的选项没人登记时
（PySide6 没装 / 插件被 ``[plugin_disables]`` 关掉 / 名字写错），注册表记一条
WARNING 并回落到 ``headless``，不会让进程起不来。

同一个决定有两个来源（命令行压过配置行）
========================================

:func:`configured_main_loop` 是那个决定的**唯一**读口，它按优先级问两处：

======================  =====================================================
1. 命令行 ``--main-loop  ``entry.main._boot`` 写进容器的 :data:`MAIN_LOOP_CHOICE_KEY`
   NAME``                （事实，一次性，不写回文件）
2. 配置 ``[plugin]     本模块声明的那一行（``PluginConf.main_loop``）
   main_loop``
======================  =====================================================

于是「换个界面启动一下」不必改配置文件：``albuswall --main-loop web``。两处都没
表态时返回 ``None`` = 没有意见，由选项注册表用它自己的默认选项（``headless``）。
``--main-loop`` 本身在 :mod:`albuswall.entry.argv` 里解析、在
:mod:`albuswall.entry.entrypoint` 里参与入口判定（它蕴含「我是主实例」）。

``[ui] ui`` 不是这一条
=====================

``[ui] ui``（偏好文件 ``ui.ini``）是**界面插件自己**的开关：它决定
``albuswall.plugins.builtin_ui`` 要不要 import Qt。两件事因此分得开：

* ``[ui] ui`` = 界面实现（插件侧，决定 Qt 进不进进程）；
* ``[plugin] main_loop`` = 主循环选哪个选项（宿主侧，决定容器里放谁）。

声明必须在 ``setup_config`` 的那次 load **之前**发生（配置器只填充已声明的行），
所以本模块由 ``main`` 的模块级 import 登记，和 :mod:`albuswall.cli.conf` 同一个
形状：本模块只声明 + 读值，装配与选项登记分别在 ``core.options`` 与
``plugins.builtin_ui``。

顺带住着 :func:`config_namespace` —— 读配置行的那一个入口（容器里的
``Configue`` 门面 → 它的 ``default`` 命名空间）。``[ui] ui`` 那种「插件自己读的
开关」也走它，免得每处各写一遍 ``facade.get_namespace("default")``。
"""

from __future__ import annotations

import logging
from typing import Any, Final

from albuswall.__about__ import __config_file_name__
from albuswall.configue import (
    DEFAULT_NAMESPACE_NAME,
    MISSING,
    DefaultNamespace,
    configclass,
    get_value,
)
from albuswall.configue.bootstrap import namespace_of

__all__ = [
    "BUILTIN_OPTION",
    "MAIN_LOOP_CHOICE_KEY",
    "MAIN_LOOP_KEY",
    "PLUGIN_SECTION",
    "PluginConf",
    "command_line_main_loop",
    "config_namespace",
    "configured_main_loop",
]

_logger = logging.getLogger(__name__)

#: 配置段名：``[plugin]``。
PLUGIN_SECTION: Final[str] = "plugin"

#: 字段名（同时也是选项注册表里那个 key、容器里那一项）：``main_loop``。
MAIN_LOOP_KEY: Final[str] = "main_loop"

#: 容器键：本次启动**命令行**点名的主循环选项（``--main-loop NAME``）。
#:
#: ``entry.main._boot`` 在装配早期把 ``entrypoint.main_loop_choice()`` 读到的东西写进来
#: （一个字符串，或者不写），:func:`configured_main_loop` 读它并且**优先于**配置
#: 行。它只放事实、不进配置文件：命令行是一次性的，写回文件反而变成惊喜。
#:
#: 注意别和 :data:`MAIN_LOOP_KEY` 混了：那个键上放的是**选出来并构造好的主循环
#: 对象**（宿主 ``resolve_option`` 写的），这个键上放的是一个还没被解析的名字。
MAIN_LOOP_CHOICE_KEY: Final[str] = "main_loop_choice"

#: 界面插件登记的那个选项名 —— 与 ``albuswall.ui.bootstrap.UI_BUILTIN`` 同词：
#: 「内置实现」在 ``[ui] ui`` 与 ``[plugin] main_loop`` 里是同一个词，所以这里
#: 定一次，界面插件 import 它（本模块不 import Qt，界面插件才 import）。
BUILTIN_OPTION: Final[str] = "builtin"

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__

#: 声明绑定的命名空间：与 ``[log]`` / ``[cli]`` 同为主配置文件的默认命名空间。
_NAMESPACE = DefaultNamespace


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, (PLUGIN_SECTION,), namespace=_NAMESPACE)
class PluginConf:
    """``[plugin]`` 段的声明视图。

    ``main_loop``：主循环选项名（选项注册表里 ``main_loop`` 这个 key 的候选）。
    默认 ``builtin``：装了界面就起界面；没有提供者时由注册表回落到 ``headless``。
    """

    main_loop: str = BUILTIN_OPTION


def configured_main_loop(container: Any = None) -> str | None:
    """要选的主循环选项名：**命令行 > 配置行**；两边都没表态返回 ``None``。

    两个来源，顺序即优先级：

    1. **命令行** ``--main-loop NAME`` —— ``entry.main._boot`` 在 phase 0 把它写进容器的
       :data:`MAIN_LOOP_CHOICE_KEY`。命令行压过配置：换界面 / 一次性跑无界面不必
       改 ``config.ini``，也不会因为忘了改回来而留在一个状态里；
    2. **主配置** ``[plugin] main_loop``（本模块声明的那一行）。

    返回值归一成「非空字符串或 ``None``」：空值 = 没有意见，选择器据此用默认
    选项（而不是把空串当成一个叫 ``""`` 的选项名）。
    """
    forced = command_line_main_loop(container)
    if forced:
        return forced
    value = get_value(config_namespace(container), _CONFIG_FILE_NAME,
                      (PLUGIN_SECTION, MAIN_LOOP_KEY))
    text = "" if value is MISSING or value is None else str(value).strip()
    return text or None


def command_line_main_loop(container: Any) -> str | None:
    """**命令行**点名的主循环选项（容器里的 :data:`MAIN_LOOP_CHOICE_KEY`）。

    没有 → ``None``（命令行没表态）。它与「最终选了谁」（
    :func:`configured_main_loop`）的差别就是**优先级**：这个只认命令行，那个还要
    看配置行。需要回答「用户是不是明确点了主循环」的场景（例如
    ``builtin_web`` 那条「你其实没选 web 界面」的提示）问这个。

    ``container`` 允许是任何东西（单测 / 裸宿主会传 ``None`` 或一个只有 ``get``
    的替身），所以这里按「有没有 ``get``」来问，而不是假设类型。
    """
    getter = getattr(container, "get", None)
    if getter is None:
        return None
    value = getter(MAIN_LOOP_CHOICE_KEY)
    text = "" if value is None else str(value).strip()
    return text or None


def config_namespace(container: Any = None) -> Any:
    """读配置行该用哪个命名空间：容器里那个门面的 ``default``，否则全局默认。

    插件读配置走这里，与 ``plugin.bootstrap.plugin_disables`` 同一个口径（装配
    路径用门面里的命名空间）；单测和不带配置器的宿主拿不到门面，退回
    :data:`~albuswall.configue.registry.DefaultNamespace`。

    查门面那一步是共用的（:func:`albuswall.configue.bootstrap.namespace_of`）——
    「门面没建好 / 没有门面 / 命名空间不在里面」三种边界的判法全仓只有那一份，
    本函数只多一件事：拿不到时退回**默认库**而不是 ``None``。
    """
    namespace = namespace_of(container, name=DEFAULT_NAMESPACE_NAME)
    return _NAMESPACE if namespace is None else namespace
