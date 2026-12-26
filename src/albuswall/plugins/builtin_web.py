#
"""builtin_web —— 把 **FastAPI Web 界面**作为主循环的一个选项登记进选项注册表。

和 ``builtin_ui`` 是同一个位置上的另一个实现
===========================================

``entry/main.py::_boot`` 的 phase 4 从选项注册表里按 ``[plugin] main_loop`` 选一个主
循环。``builtin_ui`` 登记 ``builtin``（Qt），本插件登记 ``web``（FastAPI +
uvicorn）。两者形状一样：

=========================  ==================================================
``builtin_ui``             ``builtin_web``
=========================  ==================================================
读 ``[ui] ui``，不是       读 ``[ui] ui``，不是 ``web``
``builtin`` 就 stand down   就 stand down（连 fastapi 都不 import）
探测 PySide6，缺了静默失败  探测 fastapi / uvicorn，缺了静默失败
登记 ``main_loop`` 的      登记 ``main_loop`` 的 ``web`` 候选
``builtin`` 候选
``init`` hook：界面装配     ``init`` hook：界面装配
（``ui.bootstrap.setup_ui``）（``web.bootstrap.setup_web``）
``loop`` hook：显示窗口     —— 没有窗口要显示，服务在 ``run()`` 里自己起来
=========================  ==================================================

**主进程就是后台服务**：Web 界面不另起进程、也不走 IPC，请求处理器拿的是主进程
那个容器，服务直接调（线程边界见 :mod:`albuswall.web.server` 与
:mod:`albuswall.web.application`）。所以它和 Qt 界面是「二选一」，不是「同时
开」—— 一个主循环只能有一个实现。

两把开关，各管一件事（与 Qt 界面同一套口径）
===========================================

* ``[ui] ui = web``（偏好文件 ``ui.ini``）——**本插件自己**的开关：要不要把
  FastAPI 拉进进程。不是 ``web`` 时本插件整个 stand down（连 ``albuswall.web``
  都不 import）；同时 ``builtin_ui`` 也会 stand down，于是 Qt 也不进进程；
* ``[plugin] main_loop = web``（主配置）或者命令行 ``--main-loop web`` ——**宿主**
  的开关：主循环那个键选哪个选项（两者是同一个决定，**命令行压过配置行**，见
  :func:`~albuswall.plugin.conf.configured_main_loop`）。默认 ``builtin``，所以
  只改 ``[ui] ui`` 是不够的：那时注册表找不到 ``builtin`` 候选，记一条 WARNING
  并回落到 ``headless``。本插件在 setup 阶段会提前把这件事说清楚（见
  :func:`_warn_if_not_selected`）。

命令行那一条**同时满足两把开关**：选项名和界面实现是同一个词，所以
``albuswall --main-loop web`` 不需要改任何配置文件 —— ``web_requested`` 先看它
（见 :func:`web_requested`），``builtin_ui`` 那边也会因此 stand down，Qt 连
import 都不做。

``[web] host`` / ``[web] port`` 决定监听地址（见 :mod:`albuswall.web.conf`），
默认只回环。``--headless`` 对本插件没有意义：没有窗口可藏，服务就是主循环。

``fastapi`` / ``uvicorn`` 未安装时静默失败（不登记选项），主循环回落到
``headless``。

已知留白：``[ui] ui`` 的**候选列表**还没有跟着长
===============================================

``albuswall.ui.bootstrap.ui_implementation_choices()`` 目前仍然只回答
``builtin`` —— 那是「设置页给不给下拉框」用的提示（配置器照样读得进写得出
候选之外的值，所以手写 ``ui = web`` 完全有效）。要让设置页也把 ``web`` 列出来，
得让候选来源变成可登记的（一个「界面实现注册表」），那是下一步的事；
本插件不为了这件事去 import ``albuswall.ui``（那正是它要避免的）。
"""

from __future__ import annotations

from typing import Any

from albuswall.configue import MISSING, get_value
from albuswall.configue.bootstrap import UI_FILE
from albuswall.core.container import Container
from albuswall.core.options import MAIN_LOOP_KEY
from albuswall.core.plugins import PluginContext, plugin
from albuswall.entry.argv import MAIN_LOOP_FLAG
from albuswall.log import getLogger
from albuswall.plugin.conf import (
    BUILTIN_OPTION,
    PLUGIN_SECTION,
    command_line_main_loop,
    config_namespace,
    configured_main_loop,
)

_logger = getLogger(__name__)

#: 本插件登记的选项名，同时是 ``[ui] ui`` 里点它用的词（同一个词是同一个实现）。
WEB_OPTION = "web"

#: 本插件读的那一行偏好：``[ui] ui``（界面实现）。
_UI_IMPLEMENTATION_ROW = ("ui", "ui")


def web_requested(container: Container | None = None) -> bool:
    """``[ui] ui`` 要的是不是 Web 界面（本插件登记的那个）。

    与 :func:`albuswall.plugins.builtin_ui.ui_requested` 相反的一侧：那边在
    「值是 ``builtin`` 或空白」时接管，这边在**明确写了 ``web``** 时接管。
    留空 = 没有偏好 = 用随包的那一个（Qt），所以 Web 界面必须被显式点名。

    两个来源，顺序即优先级：

    1. **命令行** ``--main-loop web`` —— 选项名和界面实现是同一个词，所以一个
       参数就够（不必再改 ``ui.ini``）。命令行点名了别的（``builtin`` /
       ``headless`` / 第三方选项）时本插件 stand down，连 fastapi 都不 import；
    2. 偏好文件 ``ui.ini`` 的 ``[ui] ui``。

    走 :func:`~albuswall.plugin.conf.config_namespace` 读偏好文件 ``ui.ini`` 上
    那一行（启动期就由 ``declare_config`` 声明好了），因此**不需要** import
    ``albuswall.web`` —— 那正是它要决定的事。
    """
    choice = command_line_main_loop(container)
    if choice:
        return choice == WEB_OPTION
    value = get_value(config_namespace(container), UI_FILE, _UI_IMPLEMENTATION_ROW)
    if value is MISSING or value is None:
        return False
    return str(value).strip() == WEB_OPTION


@plugin("builtin_web", version="1.0.0")
def builtin_web(ctx: PluginContext) -> None:
    """探测 FastAPI → 登记 ``main_loop`` 的 ``web`` 候选 → 挂一个 init hook。

    只经 :class:`~albuswall.core.plugins.PluginContext`：选项来源由
    ``ctx.provide_option`` 自己记（``plugin:builtin_web``）、``web_loop`` 用
    ``ctx.set`` 放、init hook 用 ``ctx.on("init", first=True)`` 插队 —— 三条都
    记在回滚账本上。``container`` 只是交给宿主那三个收容器本体的函数
    （``web_requested`` / ``setup_web`` / ``_warn_if_not_selected``）。
    """
    container = ctx.container
    if not web_requested(container):
        _logger.debug(
            "builtin_web: the requested UI implementation is not %r "
            "(--main-loop / %s), standing down; fastapi is not imported",
            WEB_OPTION, UI_FILE)
        return None
    try:
        # 延迟 import：重依赖（fastapi / starlette / pydantic，以及整个 web 层）
        # 只在 setup 阶段付；缺 fastapi / uvicorn 时这里 ImportError，插件安静
        # 失效、主循环回落 headless（与 builtin_ui 缺 PySide6 的处理一致）。
        from albuswall.web.application import WebApplication
        from albuswall.web.bootstrap import WEB_LOOP_KEY, setup_web
    except ImportError:
        _logger.debug(
            "builtin_web: fastapi / uvicorn or albuswall.web unavailable; "
            "plugin inactive (headless main loop will be used)",
            exc_info=True)
        return None

    # 登记候选：宿主（app）是唯一碰容器的一方 —— 这里只往选项注册表放一个
    # ``web`` 候选，选不选它由 ``[plugin] main_loop`` 决定。来源不写：``ctx``
    # 自己记 ``plugin:builtin_web``。
    def _create_loop(_c: Container) -> Any:
        """选项工厂：只造被动主循环，并让它在容器里尽早可见。

        工厂只在宿主 ``resolve_option("main_loop")`` 选中 ``web`` 时被调用一次，
        返回值就是容器 ``main_loop`` 键上的对象 —— 它必须是 ``loop.run()`` 的
        那个本体。界面装配**不**在这里做：此刻服务层还没注册（见
        ``entry.main._boot`` 的 phase 顺序），路由要在 ``init`` 阶段才能拿到服务。

        ``ctx.set`` 而不是 ``c.set``：``web_loop`` 是本插件放进容器的资源，走 ctx
        才记在回滚账本上。
        """
        web_loop = WebApplication()
        ctx.set(WEB_LOOP_KEY, web_loop)
        return web_loop

    ctx.provide_option(MAIN_LOOP_KEY, WEB_OPTION, _create_loop)

    def on_init() -> None:
        # 只在「主循环确实是我们造的」时装配界面：主循环是 headless（配置选了
        # 别的、或者显式 set_slot 换掉了）时容器里没有 web_loop，界面无从谈起。
        web_loop = ctx.get(WEB_LOOP_KEY)
        if web_loop is None:
            _logger.debug("builtin_web: no web_loop in container, skip web boot")
            return
        setup_web(container, web_loop)

    # init 插队：其它插件的 on_init 跑之前 ``web_app`` 就在容器里了（它们可以
    # ``container.get("web_app")`` 直接挂路由）。
    ctx.on("init", first=True)(on_init)
    _warn_if_not_selected(container)
    return None


def _warn_if_not_selected(container: Container) -> None:
    """``[ui] ui = web`` 但宿主没选 ``web`` 时，提前把后果说出来。

    ``[plugin] main_loop`` 的默认值就是 ``builtin``，而 ``[ui] ui = web`` 会让
    ``builtin_ui`` stand down —— 于是注册表里既没有 ``builtin`` 也没有被选中的
    ``web``，主循环回落 ``headless``。这个回落本身会记 WARNING，但它出现在
    phase 4，那时用户很难联想到「少写了一行配置」。所以这里提前说，并把两种写法
    都给出来（配置行 / 命令行 ``--main-loop web``）。

    命令行已经点名了主循环（``--main-loop X``）就整条跳过：那是用户明确说了要
    哪个，不是「忘了改配置」。否则问 :func:`~albuswall.plugin.conf.
    configured_main_loop` —— 它命令行优先，所以 ``--main-loop web`` 起起来时这里
    也不会误报。
    """
    if command_line_main_loop(container) is not None:
        return
    chosen = configured_main_loop(container)
    if chosen is None or chosen == WEB_OPTION:
        return
    _logger.warning(
        "builtin_web: [ui] ui = %r but the main loop is %r; the web UI is "
        "registered but not selected. Write `%s = %s` under [%s] in the main "
        "config, or pass `%s %s` on the command line "
        "(or choose headless deliberately).",
        WEB_OPTION, chosen if chosen else BUILTIN_OPTION,
        MAIN_LOOP_KEY, WEB_OPTION, PLUGIN_SECTION,
        MAIN_LOOP_FLAG, WEB_OPTION)
