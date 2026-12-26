#
"""界面 boot 层：把被动的 Qt 主循环装成一把能用的界面。

对位关系
========

``entry/main.py::_boot`` 编排**宿主**启动的 phase 序列（config → plugins → logger →
main loop → gc → 基础设施 → 服务）；本模块编排**界面**那一半。两边都是
「先决条件就绪 → 装配 → 登记进容器」的同一形状，调用方是
``albuswall.plugins.builtin_ui``：

=========================  ===================================================
:func:`setup_ui`           **init** 阶段：phase 1 语言 + ``ui_app`` / ``i18n``
                           → phase 2 主窗口 → phase 3 快捷键注册表（容器登记）
                           → phase 4 presenter（``MainPresenter.bootstrap``）
                           → phase 5 界面动作登记成快捷键槽 + 载入键位表
                           + 装上按键过滤器（binder）
:func:`show_ui`            **loop** 阶段：把容器里的主窗口显示出来
=========================  ===================================================

调用时机不是自由选择：``init`` 时 ``entry.main._boot`` 的 phase 6/7 已经把基础设施
与服务装好（presenter 树要它们才起得来）；``loop`` 时插件已经把界面内容加完
（早显示只会闪）。

容器键（界面侧唯一的公共契约）
==============================

===============  ==========================================================
键               值
===============  ==========================================================
``ui_app``       被动 ``QApplication``（:class:`.application.Application`）
``i18n``         界面语言管理器（与模块级 :func:`albuswall.ui.set_language` 同一对象）
``main_window``  主窗口（默认 :class:`~albuswall.ui.window.Window`）
``presenter``    presenter 树的根（``main_presenter`` 是别名）
``shortcuts``    快捷键注册表（进程级单例；phase 5 登记完界面槽之后会
                 ``load_shortcuts()`` 一次）
``shortcuts_binder`` 按键过滤器（``QApplication`` 上唯一的那一个；phase 5
                 装上，作用域 = 主窗口。导航键 / Esc / 文本输入 / 控件
                 ``keymap_passthrough`` 都会被它主动让渡）
===============  ==========================================================

换主窗口 = 换容器里的 ``main_window``
====================================

:func:`setup_ui` **不**自己 new 窗口，而是先问容器
:func:`ensure_main_window`：容器里已经有主窗口就直接用，没有才建默认的
:class:`~albuswall.ui.window.Window`。所以派生窗口不需要改 ``ui/window/``
一行代码，两种写法：

.. code-block:: python

    # ① 工厂：setup 阶段就能写（QWidget 还没法构造，懒到 UI boot 再实例化）
    container.register("main_window", MyWindow)       # 类 → 零参构造
    container.register("main_window", lambda c: MyWindow(c))

    # ② 实例：必须等 QApplication 存在之后——即 ``boot`` hook 里
    #    （entry.main._boot 的 phase 4 已 resolve 主循环；``setup`` 阶段还没有 Qt 应用）
    @ctx.on("boot")
    def on_boot() -> None:
        container.set("main_window", MyWindow())

窗口的显示同样只认容器：:func:`show_ui` 在 ``loop`` 阶段现取
``main_window`` 再 ``show()``，因此「延后显示」不会显示到过期的那个对象上。

顺序上的两条硬约束
==================

1. **先定语言再建窗口**：控件一出生就是目标语言的文案，不用等一次
   ``LanguageChange`` 重绘；
2. **presenter 先于 show**：主题在窗口显示之前套上，避免窗口先以无主题的
   样子闪一下。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from albuswall import __title__
from albuswall.configue import configclass, field
from albuswall.configue.bootstrap import UI_FILE, namespace_of

from .i18n import TranslationManager
from .keymap import (
    install_navigation_dispatcher,
    install_shortcut_binder,
    register_key_value_types,
    registry_shortcut_registry,
)
from .languages import DEFAULT_LANGUAGE, language_choices
from .presenter import MainPresenter
from .presenter.shortcuts import install_ui_shortcuts
from .presenter.theme import mirror_ui_theme
from .utils import install_activation_key_filter
from .window import Window

if TYPE_CHECKING:
    from albuswall.configue import Namespace
    from albuswall.core.container import Container

    from .application import Application

__all__ = [
    "I18N_KEY",
    "MAIN_WINDOW_KEY",
    "NAVIGATION_DISPATCHER_KEY",
    "SHORTCUT_BINDER_KEY",
    "UI_APP_KEY",
    "UI_BUILTIN",
    "UIConf",
    "configured_language",
    "default_config_namespace",
    "ensure_main_window",
    "setup_ui",
    "show_ui",
    "ui_implementation_choices",
]

logger = logging.getLogger(__package__)

#: 默认窗口标题与尺寸。
DEFAULT_TITLE = __title__
DEFAULT_SIZE = (960, 720)

#: ``[ui] ui`` 的默认值：**随包**的界面实现。
UI_BUILTIN = "builtin"

#: 容器键：被动 Qt 应用（``QApplication`` + ``MainLoop``）。
UI_APP_KEY = "ui_app"
#: 容器键：界面语言管理器。
I18N_KEY = "i18n"
#: 容器键：主窗口（默认 :class:`~albuswall.ui.window.Window`；可被派生类替换）。
MAIN_WINDOW_KEY = "main_window"
#: 容器键：按键过滤器（``QApplication`` 上唯一的那一个）。
SHORTCUT_BINDER_KEY = "shortcuts_binder"
#: 容器键：导航调度器（按键 → 各 UI 自己的操作入口；``QApplication`` 上唯一）。
NAVIGATION_DISPATCHER_KEY = "navigation_dispatcher"


def ui_implementation_choices() -> tuple[str, ...]:
    """``[ui] ui`` 的候选：可用的界面实现名。

    这就是「候选**后生成**」的那条缝，目前只回答一个随包的
    :data:`UI_BUILTIN`。注意 ``[ui] ui`` 与主循环**不是**同一件事：
    :mod:`albuswall.plugins.builtin_ui` 读它来决定「Qt 要不要进这个进程」
    （插件自己那一侧的开关）；主循环那个容器键选哪个实现由
    ``[plugin] main_loop`` 决定，走的是选项注册表
    （:mod:`albuswall.utils.options`）。所以这里仍然是「有哪些界面实现值得
    列出来」这一问：候选是**读时求值**的（``field(choices=
    ui_implementation_choices)`` 存的是提供者，不是一份快照），设置页下一次
    刷新就能看见新登记的实现。
    """
    return (UI_BUILTIN,)


# noinspection bad-assignment
@configclass(UI_FILE, ("ui",))
class UIConf:
    """``[ui]`` 段：界面偏好（启动语言 + 界面实现），住在偏好文件 ``ui.ini``。

    偏好已经从主配置里拆出去（见 ``albuswall.configue.bootstrap.UI_FILE``）：
    ``[ui]`` 段只在这个文件里声明一次，主配置那边留的是 :data:`UI_MIRROR_ITEMS`
    里那一条「只为插值存在」的镜像行，不参与这里的读写。

    ``albuswall.ui`` 是在插件发现阶段（``setup_config`` + ``load()`` 之后）
    才被 import 的，装饰晚于 ``load()`` 的 Step 4；``configclass`` 对
    「``Configue`` 已构造」的类会在装饰当下立即注入类型与默认值
    （``inject_raw(overwrite=False)``，文件里写了的值照样赢），所以这里可以
    直接写默认值。

    声明本身的价值：``(section, key)`` 进了声明表，``load(strict_undeclared
    =True)`` 不会把它当幽灵 key，拼错的 ``[ui] languge`` 也读不到值。

    两个字段都声明了 **候选**（``field(choices=...)``），而两份候选的来源不同，
    正好是那条约定的两个极端：

    * ``language`` —— :func:`~albuswall.ui.languages.language_choices`，一个
      **函数**（提供者）：加了语言它自动跟上，设置页每次读都是新的；
    * ``ui`` —— :func:`ui_implementation_choices`：目前只有一个随包实现，
      等插件能登记界面实现时，改的是那个函数而不是这条声明。

    候选只是**提示**：配置器照样读得进 / 写得回不在候选里的值（例如用户手改
    配置写了个别处的 ``[ui] ui``），设置页据此决定"给不给下拉框"。
    """

    language: str = field(
        default=DEFAULT_LANGUAGE, choices=language_choices)
    ui: str = field(default=UI_BUILTIN, choices=ui_implementation_choices)


def configured_language() -> str:
    """读 ``[ui] language`` 作为启动语言；空白 / 缺值时用默认语言。

    用 :class:`UIConf` 类视图而不是 ``config.tree``：key 在声明期就注册，
    默认值由 ``configclass`` 注入 Resolver。``getattr`` 只是防御性兜底
    （``ConfigMissingError`` 继承 ``AttributeError``）：单测里 UI 可能被
    单独加载，此时没有 ``Configue`` 单例。
    """
    value = getattr(UIConf(), "language", DEFAULT_LANGUAGE)
    text = str(value or "").strip()
    return text or DEFAULT_LANGUAGE


def ensure_main_window(container: Container) -> Window:
    """取主窗口：容器里已有就用它，没有才建默认的 :class:`Window`。

    「已有」包含两种写法，都走容器自己的解析规则（``register`` 的工厂会被
    ``get`` 懒调用），所以派生窗口不必改 ``ui/window/``：

    .. code-block:: python

        container.set("main_window", MyWindow())          # 现成实例
        container.register("main_window", MyWindow)        # 类 → 零参构造

    来自容器的窗口**自己说了算**：本函数只补它没设过的默认值（空标题 →
    :data:`DEFAULT_TITLE`，零尺寸 → :data:`DEFAULT_SIZE`），不覆盖它已经调过
    的 ``setWindowTitle`` / ``resize``。
    """
    window = container.get(MAIN_WINDOW_KEY)
    if window is None:
        window = Window()
        container.set(MAIN_WINDOW_KEY, window)
        # 默认窗口：标题与尺寸是 boot 的职责（派生窗口自己管）
        window.setWindowTitle(DEFAULT_TITLE)
        window.resize(*DEFAULT_SIZE)
        logger.debug("ui.bootstrap: default main window created")
        return window

    if not window.windowTitle():
        window.setWindowTitle(DEFAULT_TITLE)
    if window.size().isEmpty():
        window.resize(*DEFAULT_SIZE)
    logger.debug(
        "ui.bootstrap: main window taken from container (%s)",
        type(window).__name__)
    return window


def setup_ui(container: Container, app: Application) -> Window:
    """界面 boot：语言 → 主窗口 → 快捷键注册表 → presenter → 快捷键槽。

    由 ``albuswall.plugins.builtin_ui`` 在 ``init`` hook 里调用（hook 插在
    ``init`` 列表头部）。这个时机是**必须**的：

    * 晚于 ``entry.main._boot`` 的 phase 6/7 —— 基础设施与服务都已进容器，
      presenter 树才拿得到自己依赖的服务；
    * 早于其它插件的 ``on_init`` —— 它们可以直接
      ``container.get("main_window")`` / ``container.get("presenter")``。

    窗口来自 :func:`ensure_main_window`：容器里已经塞了派生窗口就用那个，
    这里不 new、不认类型。

    Args:
        container: 依赖容器（与 ``app`` 同属一次启动）。
        app: 已创建好的被动 Qt 应用；本函数只经 ``MainPresenter`` 往它身上挂
            ``aboutToQuit`` 之类的连接，不改变它的被动性质。

    Returns:
        主窗口（同时登记为 ``container["main_window"]``）。
    """
    # phase 0: 界面层自己的配置声明（``[ui]`` / ``[window]`` …）
    #   ``ui`` 是在插件发现阶段才被 import 的，晚于 ``setup_config`` 的那次
    #   ``load()``：那时 ``[ui]`` / ``[window]`` 的行还没登记，文件里写了也会被
    #   当作「未声明」跳过。声明随 import 生效，这里把已登记的文件**再读一遍**
    #   （``reload``），把用户写在段里的值补进来；此刻是 init 阶段，还没有任何
    #   脏行会被覆盖。
    _reload_declared_rows(container)

    # phase 0b: 把 ``[ui] theme`` 抄进主配置的镜像行（只为插值）。
    #   主配置里的 ``[path] icons`` 是 ``${path:theme}/${ui:theme}/icons``，而
    #   ``${name}`` 跨不了文件；``[ui] theme`` 搬进偏好文件之后，这一行必须由
    #   界面层补值（见 ``configue.bootstrap.UI_MIRROR_ITEMS``）。必须在**套主题
    #   之前**做完：phase 4 的 MainPresenter 一上来就读 ``[path] icons``。
    mirror_ui_theme(default_config_namespace(container))

    # phase 1: 语言（先定语言再建窗口）
    container.set(UI_APP_KEY, app)
    # 激活键：空格 / 回车在按钮与列表上等价（应用级过滤器，幂等）。
    # 详见 albuswall.ui.utils.activation_keys。
    install_activation_key_filter(app)
    translations = TranslationManager(app)
    container.set(I18N_KEY, translations)
    translations.set_language(configured_language())

    # phase 2: 主窗口（容器优先：派生窗口替换的落点）
    window = ensure_main_window(container)

    # phase 3: 界面侧注册表（快捷键）。**延后**到界面 boot 才登记：它只对界面
    # 有意义，不该占宿主 ``entry.main._boot`` 的 phase 6/7（那是基础设施与服务）。
    #
    # 顺手把三种键位值类型（单按键 / 快捷键 / 组合键）登记进主 namespace：注解
    # 写 ``Shortcut`` 才有东西可转换。晚于 phase 0 的 ``reload`` 不影响正确性
    # ——加载只存原文，转换发生在**读值**时。
    register_key_value_types(default_config_namespace(container))
    registry_shortcut_registry(container)

    # phase 4: presenter 树（在 show 之前套主题，绑定主窗口）
    MainPresenter.bootstrap(container, app=app, window=window)

    # phase 5: 界面动作 → 快捷键槽 → 载入键位表 → 装按键过滤器。
    # 顺序有讲究：先有槽（handler）再载入（键位），最后才让 binder 接管按键；
    # binder 装在 activation_key_filter（phase 1）之后，Qt 后装先跑，所以
    # 真实按键先过 binder，被改写的合成空格（非自发事件）不会再触发一遍。
    try:
        # 键位表来自 ``shortcuts.ini`` 的两份文件（随包默认表 + 用户覆盖表），
        # 由 ``load_shortcuts()`` 整表读一次；注册表本身不订阅配置。
        shortcuts = install_ui_shortcuts(container)
        binder = install_shortcut_binder(app, shortcuts, owner=window)
        container.set(SHORTCUT_BINDER_KEY, binder)
        # 导航调度器后装（Qt 后装先跑）：它先按「焦点 → 上下文」分发页面键，
        # 没消费的键才轮到 binder 的全局快捷键表。
        dispatcher = install_navigation_dispatcher(app, owner=window)
        container.set(NAVIGATION_DISPATCHER_KEY, dispatcher)
    except Exception:  # noqa: BLE001 - 键位配置坏了不该拦住界面启动
        logger.exception("ui.bootstrap: installing UI shortcuts failed")

    logger.debug("ui.bootstrap: main window built")
    dump_all = getattr(window, "dump_all", None)
    if callable(dump_all):
        # 一条日志看全界面初始状态；``[log] level = TRACE`` 时每次切换还会
        # 各自再打一条（各页面在 set_* 里 dump 自己的状态机）。
        logger.debug("ui.bootstrap: initial state: %s", dump_all())
    return window


def default_config_namespace(container: Container) -> Namespace | None:
    """主配置所在的 namespace（``default``）：界面声明与快捷键都在这里。

    界面层的类型注册必须落在**同一个** namespace 上，否则转换器登记到了没人
    读的表里。``setup_config`` 用默认名建门面；拿不到门面就返回 ``None``，
    由 :func:`register_key_value_types` 退回进程级的 ``DefaultNamespace``。

    查门面那一步走共用实现
    （:func:`albuswall.configue.bootstrap.namespace_of`）—— 与 ``cli`` /
    ``plugin`` / ``log`` 读配置同一个口径；本函数就是它在本层的名字。
    """
    return namespace_of(container)


def _reload_declared_rows(container: Container) -> None:
    """把界面层晚声明的行补读一遍（``[ui]`` / ``[window]`` / 快捷键）。

    重构后的加载器只**填充已声明**的行；界面层的 ``@configclass`` 声明发生在
    ``setup_config`` 的 ``load()`` 之后（``ui`` 包在插件阶段才 import），所以
    必须再读一次文件，用户写下的界面偏好才会生效。

    失败只记日志：界面允许在任何配置状态下启动。
    """
    facade = container.get("configue")
    if facade is None:
        return
    try:
        facade.reload()
    except Exception:  # noqa: BLE001 - 配置重读失败不应拦住界面启动
        logger.warning("ui.bootstrap: config reload failed", exc_info=True)


def show_ui(container: Container) -> None:
    """显示主窗口；没有窗口时静默跳过（headless / 没跑过 :func:`setup_ui`）。

    窗口在调用**当下**从容器取：``loop`` 阶段之前换掉 ``main_window`` 也能显示
    到对的那个对象上（替换窗口的时机要求见模块 docstring）。
    """
    window = container.get(MAIN_WINDOW_KEY)
    if window is None:
        logger.debug("ui.bootstrap: no main window to show")
        return
    window.show()
    logger.debug("ui.bootstrap: main window shown (%s)", type(window).__name__)
