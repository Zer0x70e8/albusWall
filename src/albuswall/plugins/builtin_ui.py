#
"""builtin_ui —— 把 Qt 界面作为主循环的**一个选项**登记进选项注册表。

和 ``entry/main.py::_boot`` 的分工
===========================

``entry.main._boot`` 编排**宿主** boot（config → plugins → logger → main loop → gc →
基础设施 → 服务层）；本插件编排**界面** boot，两段 boot 一一对位：

=========================  ==================================================
``entry.main._boot``             本插件
=========================  ==================================================
phase 2 plugins            ``setup``：看 ``[ui] ui`` 是否要内置界面 → 探测
                           PySide6 → 往选项注册表登记 ``main_loop`` 的
                           ``builtin`` 候选 → 挂 ``init`` / ``loop`` 两个 hook
（``resolve_option``）     —— 宿主按 ``[plugin] main_loop`` 选一个选项；选到
                           ``builtin`` 时候选工厂只造**被动**的 Qt 主循环，并
                           登记 ``ui_app``
（宿主 ``run_hooks``）      ``init``：界面装配 —— 语言 → 主窗口 →
                           快捷键注册表 → presenter
                           （:func:`albuswall.ui.bootstrap.setup_ui`）
（宿主 ``run_hooks``）      ``loop``：显示主窗口
                           （:func:`~albuswall.ui.bootstrap.show_ui`；
                           ``--headless`` 时跳过，见下文）
=========================  ==================================================

为什么是「登记选项」而不是「往容器里注册」
=========================================

老做法是插件往 ``main_loop`` 槽位投一个候选（那时插件还够得着槽位），靠
priority 挤掉 headless。那条路有两个讲不清的地方：谁赢看注册顺序 / priority，
用户配置说了不算；「现在用的是哪个实现」也没有记录。

现在本插件只做一件事：往选项注册表放一个 ``builtin`` 候选（``ctx.
provide_option("main_loop", "builtin", factory)``，来源自动记成
``plugin:builtin_ui``）。选谁由 ``[plugin] main_loop`` 决定，写进容器由宿主
（``resolve_option``）负责。

全插件只经 :class:`~albuswall.core.plugins.PluginContext`：写常量值走
``ctx.set``、挂 hook 走 ``ctx.on(..., first=True)``、登记选项走
``ctx.provide_option`` —— 三条都记在回滚账本上，setup 失败时由
``PluginManager`` 按插件名一起撤掉，插件不必自己写来源字符串、也不必去碰
``hooks_map``。

两把开关，各管一件事
====================

* ``[ui] ui``（偏好文件 ``ui.ini``）——**本插件自己**的开关：要不要把 Qt 拉进程。
  不是 ``builtin`` 时本插件整个 stand down（连 ``albuswall.ui`` 都不 import），
  于是 ``main_loop`` 只剩 headless 一个选项。默认 ``builtin``；
* ``[plugin] main_loop``（主配置）——**宿主**的开关：主循环那个键选哪个选项。
  默认 ``builtin``，与 ``[ui] ui`` 的默认一致。

两把都默认「要界面」，所以默认行为是起界面；只改 ``[plugin] main_loop =
headless`` 是「界面插件照常装载、但主循环不要它」（新能力：以前不卸插件就做不
到）；只改 ``[ui] ui`` 则连 Qt 都不进进程（省掉 import 开销）。

三段各就各位的理由
==================

* **工厂只造主循环**：``entry.main._boot`` 的 phase 4 必须早于 phase 7（服务层据此
  建 ``main_loop_service``），所以主循环要先就位；但此刻基础设施 / 服务还没
  注册，presenter 树还不能 start。
* **装配放在 init hook**：``exec`` 的顺序是 ``boot → init → start → loop``，
  init 时 phase 6/7 已完成，presenter 拿得到自己依赖的服务；窗口又在
  ``init`` 的**头部**插队，其它插件的 ``on_init`` 直接
  ``container.get("main_window")`` / ``container.get("presenter")`` 即可，
  不必关心 hook 名单顺序。
* **显示放在 loop hook**：``init`` 里插件还在往界面上加东西，早显示只会闪；
  ``show_ui`` 在那一刻才从容器取 ``main_window``，所以「boot 期间换窗口」
  也显示得到对的对象。

UI 主类（:class:`albuswall.ui.application.Application`）是**被动**的：只有
事件循环、退出码、跨线程投递和进程信号。它既不建窗口，也不注册 hook——

* 要主循环 → 容器里拿 ``main_loop``（就是本插件登记的那个选项选出来的）；
* 要窗口 → ``container.get("main_window")``；
* 要 presenter → ``container.get("presenter")``。

``--headless``：装配照旧，只是不显示
====================================

「不显示窗口」是 ``loop`` hook 这一层的开关，不是「不装界面」：

* ``init`` 阶段照常 ``setup_ui`` —— 语言 / 主窗口 / presenter / 主题 /
  快捷键全部就位，服务与其它插件拿得到 ``main_window`` / ``presenter``；
* ``loop`` 阶段只跳过 ``show_ui``（见 :func:`window_hidden`）：窗口对象留在
  容器里、Qt 事件循环照常跑，进程仍是一个完整主实例（IPC 照常应答），
  只是屏幕上没有窗口。

开关事实由 ``entry.main._boot`` 在 phase 0 写进容器的
:data:`~albuswall.entry.entrypoint.HEADLESS_KEY`；没人写过时退回看进程 argv，所以
宿主自己 call hook 的场景也一致。**环境也能关掉它**：``ALBUSWALL_HEADLESS``
（``--headless`` 的环境版）或 pytest 在每个用例期间设置的
``PYTEST_CURRENT_TEST``（见
:func:`~albuswall.entry.entrypoint.headless_from_env`）——后者让「跑测试时不弹窗」
不需要任何命令侧配置，也就没有用例会在桌面上闪窗口。

注意它不改变 Qt 平台：``QApplication`` 仍然会创建，无显示服务器时请配
``QT_QPA_PLATFORM=offscreen``；**完全不想要 Qt** 的场景有两种写法：``[ui] ui``
写成别的实现（本插件不 import Qt）、或者 ``[plugin] main_loop = headless``
（Qt 照常装、主循环不用它）。

用户视角的替换路径（优先级从高到低）
====================================

1. ``Application.set_slot("main_loop", your_app)`` —— 显式指定（转发到选项的
   显式覆盖），本插件失效；此时也没有界面装配，需要的话自己调
   ``bootstrap.setup_ui`` / ``show_ui``；
2. ``[plugin] main_loop = headless`` —— 主循环用 headless，本插件登记的选项
   不被选中（界面模块也就不会被 import，因为没有 ``ui_app``）；
3. 另一个插件 ``ctx.provide_option("main_loop", "mine", factory)`` 并写配置
   ``[plugin] main_loop = mine`` —— 挤掉本插件；
4. 禁用本插件（``[plugin_disables]`` 里 ``builtin_ui = false``）—— 主循环回落
   headless（``[plugin] main_loop`` 点的是 ``builtin`` 时会记一条 WARNING）；
5. **不换主循环，只换内容**：其它插件在 ``on_init`` 里对
   ``container.get("main_window")`` / ``container.get("presenter")`` 增删界面；
6. **只换主窗口**：派生 :class:`albuswall.ui.window.Window` 后，在 UI boot
   之前把实例塞进容器（``container.set("main_window", MyWindow())``，或
   ``container.register("main_window", MyWindow)`` 走工厂）。``setup_ui`` 只用
   容器里那一个，不改 ``ui/window/`` 的任何代码。

PySide6 未安装时静默失败（不登记选项），主循环回落到 headless。
"""

from __future__ import annotations

import logging
from typing import Any

from albuswall.configue import MISSING, get_value
from albuswall.configue.bootstrap import UI_FILE
from albuswall.core.container import Container
from albuswall.core.options import MAIN_LOOP_KEY
from albuswall.core.plugins import PluginContext, plugin
from albuswall.entry.entrypoint import (
    HEADLESS_ENV,
    HEADLESS_KEY,
    headless_from_env,
    is_headless,
)
from albuswall.plugin.conf import (
    BUILTIN_OPTION,
    command_line_main_loop,
    config_namespace,
)

_logger = logging.getLogger(__name__)

#: 本插件登记的选项名。与 ``[ui] ui`` 的候选值同词
#: （:data:`albuswall.plugin.conf.BUILTIN_OPTION`）：同一个词是同一个实现。
UI_OPTION = BUILTIN_OPTION

#: 本插件读的那一行偏好：``[ui] ui``（界面实现）。
_UI_IMPLEMENTATION_ROW = ("ui", "ui")


def window_hidden(container: Container) -> bool:
    """本次启动是否**不显示**主窗口。

    三个来源，按优先级：

    1. **环境**——:func:`~albuswall.entry.entrypoint.headless_from_env`：
       ``ALBUSWALL_HEADLESS`` 显式开关，或 pytest 在每个用例期间设置的
       ``PYTEST_CURRENT_TEST``。跑测试时没有桌面要看窗口，**最高优先级**：即使
       容器里写着 False（``entry.main._boot`` 只记录命令行事实）也不 show；
    2. **容器事实**——:data:`~albuswall.entry.entrypoint.HEADLESS_KEY`
       （``entry.main._boot`` 在 phase 0 写入，即 ``--headless``）；
    3. **进程 argv**——没人写过容器键时（宿主直接调本插件 / 单测只装配界面）
       退回看命令行，保证「参数说了 headless」在任何装配路径下都成立。

    语义只有一条：界面照常装配，只是不 ``show()``。presenter 树、服务接线、
    快捷键都在，所以它仍是完整的主实例（IPC 照常应答），只是看不到窗口。

    注意它不会**替**测试把窗口显示出来：需要可见窗口的用例自己
    ``show()``（见 ``tests/test_ui/conftest.py`` 的 ``ensure_visible``）。
    """
    if headless_from_env():
        return True
    flag = container.get(HEADLESS_KEY)
    if flag is None:
        return is_headless()
    return bool(flag)


def ui_requested(container: Container | None = None) -> bool:
    """``[ui] ui`` 要的是不是**内置**界面实现（本插件登记的那个）。

    这是**本插件自己**的开关，与 ``[plugin] main_loop``（宿主选主循环选项）不是
    一回事：它回答「Qt 要不要进这个进程」。

    两个来源，顺序即优先级：

    1. **命令行** ``--main-loop NAME``（:func:`~albuswall.plugin.conf.
       command_line_main_loop`）—— 选项名和界面实现是**同一个词**
       （``builtin`` / ``web``），所以命令行点名了哪个就等于选了哪个实现。
       ``--main-loop web`` 因此不用再改 ``ui.ini``；``--main-loop headless`` 时
       Qt 也不进进程，比配置里写着 ``ui = builtin`` 更省。第三方的选项名（既不是
       ``builtin`` 也不是 ``web``）会让本插件 stand down —— 那正是「主循环交给
       别人」的意思；
    2. 偏好文件 ``ui.ini`` 的 ``[ui] ui``：读不到这一行（配置器没装 / 这一行没
       声明过）时回答 ``True``：没有偏好就不该把界面挡在门外，装不装得上由后面的
       PySide6 探测决定。

    走 :func:`~albuswall.plugin.conf.config_namespace` 读偏好文件 ``ui.ini`` 上
    那一行（启动期就由 ``declare_config`` 声明好了），因此**不需要** import
    ``albuswall.ui`` —— 那正是它要决定的事。
    """
    choice = command_line_main_loop(container)
    if choice:
        return choice == UI_OPTION
    namespace = config_namespace(container)
    value = get_value(namespace, UI_FILE, _UI_IMPLEMENTATION_ROW)
    if value is MISSING:
        return True
    text = "" if value is None else str(value).strip()
    return text in ("", UI_OPTION)


def _implementation_source(container: Container | None) -> str:
    """「界面实现是谁点名的」：命令行还是偏好文件（只给日志用）。"""
    choice = command_line_main_loop(container)
    if choice:
        return f"--main-loop {choice}"
    return f"{UI_FILE} [ui] ui"


@plugin("builtin_ui", version="1.0.0")
def builtin_ui(ctx: PluginContext) -> None:
    """探测 PySide6 → 登记 ``main_loop`` 的 ``builtin`` 选项 → 挂两个 hook。"""
    # 只为了把手上的容器交给宿主那三个函数（``setup_ui`` / ``show_ui`` /
    # ``ui_requested``，它们收的是容器本体）。本插件自己的读与写一律走 ctx：
    # ``ctx.get`` 读、``ctx.set`` 写、``ctx.on`` 挂 hook、``ctx.provide_option``
    # 登记选项 —— 每条都记在回滚账本上。
    container = ctx.container
    if not ui_requested(container):
        # 点名了哪个界面实现、从哪儿点的（命令行 --main-loop 还是 ui.ini）——
        # 两处都可能，日志只说「不是 builtin」会让人在 ui.ini 里找半天。
        _logger.info(
            "builtin_ui: the requested UI implementation is not %r (%s), "
            "standing down; qt is not imported",
            UI_OPTION, _implementation_source(container))
        return None
    try:
        # 延迟 import：重依赖（PySide6 / 整个 ui 层）只在 setup 阶段付；
        # 缺 PySide6 时这里 ImportError，插件安静失效、主循环回落 headless。
        from albuswall.ui.application import Application
        from albuswall.ui.bootstrap import (
            UI_APP_KEY,
            setup_ui,
            show_ui,
        )
    except ImportError:
        _logger.debug(
            "builtin_ui: PySide6 or albuswall.ui unavailable; "
            "plugin inactive (headless main loop will be used)",
            exc_info=True)
        return None

    # 登记候选：来源由 ctx 自己记（``plugin:builtin_ui``），所以这里不写
    # source —— 写了反而多一处会和插件名漂移的东西。宿主（app）仍是唯一碰容器
    # 的一方：这里只往选项注册表放一个 ``builtin`` 候选，选不选它由
    # ``[plugin] main_loop`` 决定。
    def _create_loop(_c: Container) -> Any:
        """选项工厂：只造被动主循环，并让它在容器里尽早可见。

        工厂只在宿主 ``resolve_option("main_loop")`` 选中 ``builtin`` 时被调用
        一次，返回值就是容器 ``main_loop`` 键上的对象——它必须是 ``loop.run()``
        的那个本体。界面装配**不**在这里做：此时服务层还没注册（见模块
        docstring）。

        ``ctx.set`` 而不是 ``c.set``：``ui_app`` 是本插件放进容器的资源，走 ctx
        才记在回滚账本上（setup 失败时它跟着撤掉）。
        """
        ui_app = Application()
        ctx.set(UI_APP_KEY, ui_app)
        return ui_app

    ctx.provide_option(MAIN_LOOP_KEY, UI_OPTION, _create_loop)

    # init 插到表头：其它插件的 on_init 跑之前窗口 / presenter 就已就绪。
    def on_init() -> None:
        # 只在「主循环确实是我们造的」时装配界面：主循环是 headless（配置选了
        # headless、或者显式 set_slot 换掉了）时容器里没有 ui_app，界面无从谈起。
        ui_app = ctx.get(UI_APP_KEY)
        if ui_app is None:
            _logger.debug("builtin_ui: no ui_app in container, skip UI boot")
            return
        setup_ui(container, ui_app)

    ctx.on("init", first=True)(on_init)

    # loop 插到表头：其它插件的 loop hook 跑之前窗口就已显示。
    # ``ctx.on("loop")`` 交的是零参回调（包装成 ``hook(app)`` 由 ctx 负责），所以
    # 这里不必写 ``_app``。
    def on_show() -> None:
        # headless（命令行 ``--headless``，或环境：``ALBUSWALL_HEADLESS`` /
        # 跑测试）：界面已经装好（init 阶段），这里只是不显示 —— 窗口对象留在
        # 容器里，插件仍可 ``container.get("main_window")`` 操作它。
        if window_hidden(container):
            _logger.info(
                "builtin_ui: main window assembled but not shown "
                "(--headless, %s, or a test run)", HEADLESS_ENV)
            return
        show_ui(container)

    ctx.on("loop", first=True)(on_show)
    return None
