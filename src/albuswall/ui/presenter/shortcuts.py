#
"""把当前界面的动作登记成快捷键槽（UI → ``albuswall.ui.keymap``）。

本模块是「界面」与「快捷键配置器」之间**唯一**的接线点，只做两件事：

1. **登记接口**：把 :data:`UI_SLOTS` 里的命令逐个登记成 ``ShortcutSlot``，
   处理函数是 presenter 树上的**公开方法**（``album.create_album`` /
   ``viewer.zoom_in`` / ……），不是视图信号，也不是服务调用；
2. **载入键位**：登记完调一次 ``load_shortcuts()``，让
   ``resources/config/shortcuts.ini`` + 用户覆盖表接管键位。

之后 :meth:`ShortcutRegistry.trigger` / :meth:`ShortcutRegistry.invoke` 就能
驱动这套界面：

.. code-block:: python

    from albuswall.ui.keymap import get_default_registry

    get_default_registry().trigger("Ctrl+N")    # == album.create_album()
    get_default_registry().invoke("album.new")  # 同上，按命令触发

**不接管真实按键**：``QKeyEvent`` → PortableText → ``trigger()`` 的转换归
:class:`albuswall.ui.keymap.qt_binder.ShortcutBinder`（界面 boot 的 phase 5
一起装），本模块只登记「命令 → presenter 方法」这一层。详情页那六个动作走
``QShortcut``，见文末「详情页自己的六个动作不在表里」。

``asset.favorite`` 的默认键是 ``Ctrl+D`` 而不是 ``Space``：空格在内容网格里
是「快速预览」、在按钮上是「点击」，属于控件自己的键（binder 会主动让渡）。

默认**不绑键位**的 4 条命令（``window.album`` / ``window.source`` /
``content.preview`` / ``asset.restore``）槽照常登记：功能是真的，只是没给键。
想用就在 ``<user config dir>/shortcuts.ini`` 里给它们写一个键位组合
（``= []`` 是显式解绑的写法）。

懒解析，不持有 presenter
========================

槽的处理函数在**触发时**才从容器取 ``presenter``（``container["presenter"]``
是 :class:`~albuswall.ui.presenter.main.MainPresenter`，子节点按
:attr:`~albuswall.ui.presenter.base.Presenter.name` 定位），因此：

* 登记可以在 presenter 构建之前／之后做，顺序无关；
* 界面换一套 presenter 树（测试、插件热替换）不用重新登记槽；
* 没有界面（headless / 单测里只有容器）时，触发是**静默 no-op**，处理函数
  返回 ``False``，不抛 ``KeyError``——键位层不该因为「界面还没起」而炸。

命令与落点
==========

:data:`UI_SLOTS` 里的 ``default_keys`` 只是**兜底键位**：配置文件
（``resources/config/shortcuts.ini`` 或用户的 ``shortcuts.ini``）里出现同名
命令时以配置为准。随包那份默认表目前整份注释掉了，所以开箱键位全部来自这里。

``viewer.*`` 这四条**故意不给默认键位**：方向键 / Home / End / PgUp / PgDn
永远归控件层（binder 的第 4 条，带不带修饰键都一样），详情页自己就在
:meth:`~albuswall.ui.window.detail.Detail.keyPressEvent` 里处理它们；这四条槽
留给菜单、插件、以及想额外绑一个**非导航键**组合（例如 ``Ctrl+Alt+N``）的
用户——绑成 ``Alt+Right`` 是无效的，那个键到不了这张表。

命令               落点（presenter.方法）
-----------------  ----------------------------------------------
``app.quit``       ``window.quit``
``app.settings``   ``window.open_settings``
``window.fullscreen`` ``window.toggle_fullscreen``
``window.close``   ``window.close_layer``
``window.album``   ``window.toggle_album``
``window.source``  ``window.toggle_source``
``content.search`` ``search.focus_search``
``content.preview`` ``content.preview_current``
``album.new``      ``album.create_album``
``album.rename``   ``album.rename_current``
``asset.favorite`` ``viewer.toggle_favorite``（详情页打开时）/ ``content.toggle_favorite``
``asset.restore``  ``viewer.restore_current``（详情页打开时）/ ``content.restore_current``
``asset.delete``   ``viewer.trash_current``（详情页打开时）/ ``content.trash_current``

``asset.*`` 是「对当前资产」的动作：详情页开着就作用于详情页里的那张图，
否则作用于内容网格光标所在的那一格。

详情页自己的六个动作**不在这张表里**
====================================

``view.zoom_in`` / ``view.zoom_out`` / ``view.reset`` 与
``viewer.next`` / ``viewer.prev`` / ``viewer.first`` / ``viewer.last`` 归
:class:`~albuswall.ui.presenter.viewer_presenter.ViewerPresenter` 自己：
键位是 ``[viewer]`` 段的**配置值**（``KeyBinding``），由 presenter 装成
``QShortcut``（:func:`~albuswall.ui.presenter.viewer_presenter.install_key_shortcuts`），
不再经过这张「命令 → 槽」的表。

两者不是同一条路，混用会**双触发**（同一个键既进全局表又被 ``QShortcut``
接走），所以这些命令从这里搬走了；要改它们的键位，改 ``config.ini`` 的
``[viewer]`` 段，改 ``shortcuts.ini`` 是没有用的。

返回值约定
==========

每个处理函数返回 ``bool``：``True`` = 这次触发真的改变了一点东西
（开了全屏、写了库、抢到焦点……），``False`` = 没有界面 / 没有当前资产 /
环境不满足（例如详情页没开时的缩放）。``trigger()`` 把各命令的返回值组成
元组返回，调用方可以据此判断「这一下按了有没有用」。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from albuswall.ui.keymap import (
    ShortcutRegistry,
    ShortcutSlot,
    get_default_registry,
    load_shortcuts,
    parse_sequences,
)

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = [
    "UI_SLOTS",
    "install_ui_shortcuts",
    "shortcut_registry_of",
]

logger = logging.getLogger(__package__)

#: 容器键：presenter 树的根（``MainPresenter.bootstrap`` 写入，别名
#: ``main_presenter``）。
PRESENTER_KEY = "presenter"
#: 容器键：快捷键注册表（``registry_shortcut_registry`` 写入）。
SHORTCUTS_KEY = "shortcuts"

#: :data:`UI_SLOTS` 里 ``target`` 的哨兵值：按「当前资产」决定落点。
CURRENT_ASSET = "*"


# ======================================================================
# 懒解析：容器 → presenter
# ======================================================================

def _main_presenter(container: Container) -> Any | None:
    """容器的 ``presenter``；没有界面时返回 ``None``。"""
    try:
        return container.get(PRESENTER_KEY)
    except Exception:  # noqa: BLE001 - 取不到依赖 = 没有界面
        logger.exception("shortcuts: cannot resolve the presenter tree")
        return None


def _child(container: Container, name: str) -> Any | None:
    """按名字取子 presenter（``Presenter.child``）；取不到返回 ``None``。"""
    main = _main_presenter(container)
    if main is None:
        return None
    getter = getattr(main, "child", None)
    if not callable(getter):
        return None
    try:
        return getter(name)
    except Exception:  # noqa: BLE001 - 单个 presenter 坏了不扩散
        logger.exception("shortcuts: cannot resolve presenter %r", name)
        return None


def _asset_presenter(container: Container) -> Any | None:
    """``asset.*`` 的落点：详情页开着用 viewer，否则用内容网格。

    「开着」以 :attr:`~albuswall.ui.presenter.viewer_presenter.ViewerPresenter
    .is_detail_open` 为准（浮层当前页确实是详情页），而不是只看它有没有
    上一次的 ``context``——浮层被收起后 ``context`` 还在。
    """
    viewer = _child(container, "viewer")
    if viewer is not None and bool(
            getattr(viewer, "is_detail_open", False)):
        return viewer
    return _child(container, "content")


def _call_on(presenter: Any | None, method: str) -> bool:
    """调 presenter 的公开方法；没有 presenter / 没有方法时静默返回 ``False``。"""
    if presenter is None:
        logger.debug("shortcuts: no presenter for %s(); skipped", method)
        return False
    handler = getattr(presenter, method, None)
    if not callable(handler):
        logger.debug(
            "shortcuts: %s has no %s(); skipped",
            type(presenter).__name__, method)
        return False
    try:
        return bool(handler())
    except Exception:  # noqa: BLE001 - 快捷键不该把异常抛回事件循环
        logger.exception(
            "shortcuts: %s.%s() failed", type(presenter).__name__, method)
        return False


# ======================================================================
# 槽登记表
# ======================================================================

@dataclass(frozen=True, slots=True)
class _SlotSpec:
    """一条「命令 → presenter 方法」的登记项。"""

    #: 命令路径（= 槽 id = ``shortcuts.ini`` 的键）。
    command: str
    #: 一句话说明（``keymap.slots`` / 未来的设置页展示用）。
    help: str
    #: 兜底键位：配置文件里没有这个命令时才生效。
    default_keys: tuple[str, ...]
    #: 目标子 presenter 的 :attr:`~albuswall.ui.presenter.base.Presenter.name`；
    #: :data:`CURRENT_ASSET` 表示「详情页优先、否则网格」。
    target: str
    #: 目标 presenter 上的公开方法名（零参、返回 ``bool``）。
    method: str

    def handler(self, container: Container) -> Callable[[], bool]:
        """构造处理函数（捕获容器，**不**捕获 presenter 实例）。"""
        if self.target == CURRENT_ASSET:
            return lambda: _call_on(_asset_presenter(container), self.method)
        return lambda: _call_on(_child(container, self.target), self.method)


#: 当前界面登记的全部快捷键槽：9 条带兜底键位，4 条默认不绑键位。
UI_SLOTS: tuple[_SlotSpec, ...] = (
    _SlotSpec(
        "app.quit", "Quit albusWall", ("Ctrl+Q",),
        "window", "quit",
    ),
    _SlotSpec(
        "app.settings", "Open the settings page", ("Ctrl+,",),
        "window", "open_settings",
    ),
    _SlotSpec(
        "window.fullscreen", "Toggle fullscreen", ("F11", "Ctrl+Shift+F"),
        "window", "toggle_fullscreen",
    ),
    _SlotSpec(
        "window.close", "Close the current layer or the window", ("Ctrl+W",),
        "window", "close_layer",
    ),
    _SlotSpec(
        "window.album", "Show / hide the album page", (),
        "window", "toggle_album",
    ),
    _SlotSpec(
        "window.source", "Show / hide the import-source page", (),
        "window", "toggle_source",
    ),
    _SlotSpec(
        "content.search", "Focus the search bar", ("Ctrl+F",),
        "search", "focus_search",
    ),
    _SlotSpec(
        "content.preview", "Quick-preview the current grid asset", (),
        "content", "preview_current",
    ),
    _SlotSpec(
        "album.new", "Create a new album", ("Ctrl+N",),
        "album", "create_album",
    ),
    _SlotSpec(
        "album.rename", "Rename the current album", ("F2",),
        "album", "rename_current",
    ),
    _SlotSpec(
        "asset.favorite", "Toggle favorite for the current asset", ("Ctrl+D",),
        CURRENT_ASSET, "toggle_favorite",
    ),
    _SlotSpec(
        "asset.restore", "Restore the current asset from the trash", (),
        CURRENT_ASSET, "restore_current",
    ),
    _SlotSpec(
        "asset.delete", "Move the current asset to the trash", ("Delete",),
        CURRENT_ASSET, "trash_current",
    ),
)


# ======================================================================
# 登记 / 装载
# ======================================================================

def shortcut_registry_of(container: Container) -> Any:
    """容器里的快捷键注册表；容器没有时退回进程级单例。"""
    try:
        registry = container.get(SHORTCUTS_KEY)
    except Exception:  # noqa: BLE001 - 取不到就用默认注册表
        logger.exception("shortcuts: cannot resolve the shortcut registry")
        registry = None
    return registry if registry is not None else get_default_registry()


def install_ui_shortcuts(
        container: Container,
        *,
        registry: ShortcutRegistry | None = None,
        load: bool = True,
        strict: bool = False,
) -> Any:
    """把当前界面的动作登记成快捷键槽，并按需载入键位表。

    幂等：重复调用用 ``replace=True`` 覆盖同名槽（处理函数换成捕获
    ``container`` 的新闭包），不会抛 ``DuplicateShortcutSlot``。

    Args:
        container: 依赖容器；处理函数在触发时才从它取 presenter。
        registry: 目标注册表；默认取容器里的 ``shortcuts``，没有则用进程级
            单例（:func:`get_default_registry`）。
        load: 登记完是否立刻 ``load_shortcuts()``（整表重读配置文件）。
            单测可以直接给 ``False``，自己挑配置来源。
        strict: 传给 ``load_shortcuts``：``False`` 时配置里的坏条目只记
            warning 不抛（界面启动路径用这个）。

    键位只有**一个**来源：``shortcuts.ini`` 的两份文件（随包默认表 + 用户
    覆盖表）。配置器重写之后没有「订阅 ``[shortcuts]`` 段」这条线了，热改
    键位靠 :meth:`~albuswall.ui.keymap.ShortcutRegistry.rebuild` 重读文件。

    Returns:
        实际登记用的注册表。
    """
    target = registry if registry is not None else shortcut_registry_of(container)

    for spec in UI_SLOTS:
        target.register_slot(
            ShortcutSlot(
                id=spec.command,
                handler=spec.handler(container),
                help=spec.help,
                # 表里写的是 PortableText 文本，槽收的是 KeySequence：
                # 边界上规范化一次（幂等，槽的 __post_init__ 也做同一件事）。
                default_keys=parse_sequences(spec.default_keys),
            ),
            replace=True,
        )

    if load:
        try:
            load_shortcuts(registry=target, strict=strict)
        except Exception:  # noqa: BLE001 - 配置坏了不能拦住界面启动
            logger.exception(
                "shortcuts: loading the shortcut table failed; "
                "falling back to the slots' default keys")

    logger.debug(
        "shortcuts: %d UI slots registered (%s loaded)",
        len(UI_SLOTS), "table" if load else "defaults only")
    return target
