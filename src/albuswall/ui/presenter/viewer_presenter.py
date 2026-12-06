#
"""详情页 presenter：大图 + 底部导航 + 元信息 + 收藏 / 软删 / 恢复。

职责仅限于**会话编排**
======================

会话管理 → 定位邻居 → 取数 → 推视图 → 拉图。写操作只调
``AssetOpsService``（收藏 / 软删 / 恢复），成功后 :meth:`refresh` 从库里
追平 UI，再广播 ``assets_changed`` 让内容网格刷新 —— presenter 不自己改
本地状态，避免「UI 和库各说各话」。

线程
====

大图与导航条缩略图由 :class:`~albuswall.ui.widgets.widget.image_loader.ImageLoader`
在后台线程解码，回调用 ``token`` 对齐（``full:<uuid>`` / ``nav:<uuid>``），
过期的 token 直接丢弃。缩略图**生成**走 ``ThumbnailService``（按需）。

数据全部走 uuid
===============

``ViewService`` / ``AssetOpsService`` 的入参出参都是 uuid；本模块不接触
``assets.id`` / ``albums.id``。
"""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut

from albuswall.common.enums import ThumbSpec
from albuswall.configue import configclass
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    DETAIL_KEY_DEFAULTS,
    DETAIL_SECTION,
    VIEWER_KEY_DEFAULTS,
    VIEWER_SECTION,
)
from albuswall.log import getLogger
from albuswall.service.view.service import SCOPE_DELETED
from albuswall.ui.model import NavigationModel

from ..keymap import (
    KeyBinding,
    KeyBindings,
    KeyChord,
    Shortcut,
    SingleKey,
    key_binding_of,
    key_bindings_of,
)
from ..widgets import get_loader
from .base import Presenter, register_presenter
from .thumbnails import square_pixmap

if TYPE_CHECKING:
    from albuswall.core.container import Container
    from albuswall.ui.window.detail import Detail
    from albuswall.ui.window.window import Window

    from .main import MainPresenter

__all__ = [
    "DETAIL_KEY_ACTIONS",
    "KEY_ACTIONS",
    "DetailConf",
    "ViewerConf",
    "ViewerContext",
    "ViewerPresenter",
    "configured_detail_bindings",
    "configured_key_bindings",
    "install_key_shortcuts",
]

#: presenter 日志：``albuswall.ui.presenter``（跟着 ``albuswall.ui`` 一起
#: 静音 / 打开）。``getLogger`` 给同一个实例挂上 ``trace()``。
logger = getLogger(__package__)

#: 导航条缩略图的解码边长（与 ``Detail`` 的 THUMB_SIZE 一致）。
NAV_EDGE = 80

#: 导航条缩略图规格。
NAV_SPEC = ThumbSpec.SMALL


#: ``[viewer]`` 段的默认值，按 ``{字段: 键位文本}`` 取。
#:
#: 与 :data:`albuswall.configue.bootstrap.VIEWER_KEY_DEFAULTS` 是**同一份**：
#: 那边要在 ``load()`` 之前先把这些行声明出来（否则用户写进文件里的
#: ``[viewer]`` 行会被当成「未声明」跳过），这边是 owner 的再次声明。
_VIEWER_DEFAULTS: dict[str, str] = dict(VIEWER_KEY_DEFAULTS)

#: 字段名 → presenter 方法名：一份声明驱动一个动作。
#:
#: 键位是**配置值**（:data:`~albuswall.ui.keymap.KeyBinding`），不是
#: ``shortcuts.ini`` 里的槽：详情页的动作由这个 presenter 自己认领，读出来就是
#: ``SingleKey`` / ``Shortcut`` / ``KeyChord`` 之一，不用再解析一遍文本。
KEY_ACTIONS: tuple[tuple[str, str], ...] = (
    ("next_asset", "next_asset"),
    ("previous_asset", "previous_asset"),
    ("first_asset", "first_asset"),
    ("last_asset", "last_asset"),
    ("zoom_in", "zoom_in"),
    ("zoom_out", "zoom_out"),
    ("reset_zoom", "reset_zoom"),
)


# noinspection bad-assignment
@configclass(CONFIG_FILE_NAME, (VIEWER_SECTION,))
class ViewerConf:
    """``[viewer]`` 段：详情页的键位声明。

    注解 ``KeyBindings`` 是「一组键位」（三种形态 ``SingleKey`` / ``Shortcut`` /
    ``KeyChord`` 的集合，见 :mod:`albuswall.ui.keymap.value_types`）：一个动作
    可以挂多个键 —— ``next_asset = ["Ctrl+Alt+N", "Ctrl+Right"]``，空列表
    ``[]`` = 解绑。读值即类型，不用把文本再解析一遍，也不用经过
    ``[shortcuts]`` 那张「命令 → 槽」的全局表。
    （注解放**字符串名**是有意的：本仓库的模块都在
    ``from __future__ import annotations`` 下，注解以字符串到达配置器，配置器按
    名字查转换器，类名 ``"KeyBindings"`` 才据此登记。）

    ``""`` / ``[]`` = **不绑**（``KeyBindings`` 的空值语义读出空集合）；写错格式 /
    Qt 不认的键位不会让详情页起不来 —— :func:`configured_key_bindings` 跳过它并
    记一条 warning。

    默认键位带 ``Ctrl+Alt``：方向键 / Home / End / PgUp / PgDn 永远归详情页自己
    （``Detail.keyPressEvent``），这里只占「额外的组合键」；``Ctrl++`` / ``Ctrl+-``
    / ``Ctrl+0`` 与旧表里的缩放键一致，换了机制但按键没换。
    """

    next_asset: KeyBindings = _VIEWER_DEFAULTS["next_asset"]
    previous_asset: KeyBindings = _VIEWER_DEFAULTS["previous_asset"]
    first_asset: KeyBindings = _VIEWER_DEFAULTS["first_asset"]
    last_asset: KeyBindings = _VIEWER_DEFAULTS["last_asset"]
    zoom_in: KeyBindings = _VIEWER_DEFAULTS["zoom_in"]
    zoom_out: KeyBindings = _VIEWER_DEFAULTS["zoom_out"]
    reset_zoom: KeyBindings = _VIEWER_DEFAULTS["reset_zoom"]


def _bindings_of(value: Any) -> KeyBindings:
    """配置值 → :class:`KeyBindings`（转换器没登记时也接得住原文）。"""
    if isinstance(value, KeyBindings):
        return value
    if isinstance(value, (SingleKey, Shortcut, KeyChord)):
        return KeyBindings((value,))
    return key_bindings_of(value)


def configured_key_bindings(conf: Any = None) -> tuple[tuple[Any, str], ...]:
    """``[viewer]`` 里**真正绑了键**的项：``(键位值, 方法名)``——一对多展开。

    三条规矩，都为了「配置写错不该让详情页起不来」：

    - 空集合跳过（``""`` / ``[]`` = 不绑，「解绑」不需要另一个开关）；
    - 读不出来的值（Qt 不认 / 形态不对）只记 warning 并跳过**那一个键**；
    - 同一个键配给两个动作**只留第一个**并记 warning：Qt 对重复键判 ambiguous，
      两个都不触发，静默失效比一条警告难查得多。

    一个动作可以给多个键，展开后每个键都是独立的一条 ``QShortcut``。

    Args:
        conf: 现成的声明实例（测试用）；``None`` 时读 :class:`ViewerConf`。
    """
    source = ViewerConf() if conf is None else conf
    out: list[tuple[Any, str]] = []
    claimed: dict[str, str] = {}
    for field_name, method in KEY_ACTIONS:
        try:
            bindings = _bindings_of(getattr(source, field_name))
        except Exception as exc:  # noqa: BLE001 - 坏配置只废掉这一个动作
            logger.warning(
                "viewer: [%s] %s is not a usable key list (%s); skipped",
                VIEWER_SECTION, field_name, exc)
            continue
        for binding in bindings:
            text = binding.to_text()
            owner = claimed.get(text)
            if owner is not None:
                logger.warning(
                    "viewer: %s is bound to both %s and %s; keeping the first",
                    text, owner, field_name)
                continue
            claimed[text] = field_name
            out.append((binding, method))
    return tuple(out)


# ---------------------------------------------------------------------------
# ``[detail]``：详情页自己的键层（可配置，一对多）
# ---------------------------------------------------------------------------
#: ``[detail]`` 段的默认值（与 :data:`DEFAULT_KEY_BINDINGS` 同一份内容）。
_DETAIL_DEFAULTS: dict[str, str] = dict(DETAIL_KEY_DEFAULTS)

#: ``[detail]`` 的动作名（= 视图层认得的那一组）。
DETAIL_KEY_ACTIONS: tuple[str, ...] = tuple(_DETAIL_DEFAULTS)


@configclass(CONFIG_FILE_NAME, (DETAIL_SECTION,))
class DetailConf:
    """``[detail]`` 段：详情页键层，一个动作一条、值是一**组**键位。

    ::

        [detail]
        next = ["Right", "Down", "PgDown", "L", "J"]
        previous = ["Left", "Up", "PgUp", "H", "K"]
        organize = ["V"]
        album = ["A"]
        crop = ["C"]

    注解同样是字符串名（``"KeyBindings"``），由界面层登记；``[]`` = 解绑这个
    动作。带 ``Ctrl`` / ``Alt`` / ``Meta`` 的键**不属于**这一层（它们归
    ``[shortcuts]`` / ``[viewer]`` 那套快捷键系统），配了会被跳过并告警。
    """

    previous: KeyBindings = _DETAIL_DEFAULTS["previous"]
    next: KeyBindings = _DETAIL_DEFAULTS["next"]
    first: KeyBindings = _DETAIL_DEFAULTS["first"]
    last: KeyBindings = _DETAIL_DEFAULTS["last"]
    zoom_in: KeyBindings = _DETAIL_DEFAULTS["zoom_in"]
    zoom_out: KeyBindings = _DETAIL_DEFAULTS["zoom_out"]
    zoom_fit: KeyBindings = _DETAIL_DEFAULTS["zoom_fit"]
    organize: KeyBindings = _DETAIL_DEFAULTS["organize"]
    edit: KeyBindings = _DETAIL_DEFAULTS["edit"]
    information: KeyBindings = _DETAIL_DEFAULTS["information"]
    favorite: KeyBindings = _DETAIL_DEFAULTS["favorite"]
    trash: KeyBindings = _DETAIL_DEFAULTS["trash"]
    tag_input: KeyBindings = _DETAIL_DEFAULTS["tag_input"]
    album: KeyBindings = _DETAIL_DEFAULTS["album"]
    close: KeyBindings = _DETAIL_DEFAULTS["close"]
    crop: KeyBindings = _DETAIL_DEFAULTS["crop"]
    rotate: KeyBindings = _DETAIL_DEFAULTS["rotate"]
    adjust: KeyBindings = _DETAIL_DEFAULTS["adjust"]
    filter: KeyBindings = _DETAIL_DEFAULTS["filter"]
    save: KeyBindings = _DETAIL_DEFAULTS["save"]


def configured_detail_bindings(conf: Any = None) -> dict[str, tuple[str, ...]]:
    """``[detail]`` → ``{动作: 键位文本}``（每一条都出现；空元组 = 解绑）。

    「每一条都出现」是有意的：视图用「没提到 = 保持默认」的语义，所以解绑必须
    显式传空元组过去，否则清空一行配置反而等于没配。
    """
    source = DetailConf() if conf is None else conf
    out: dict[str, tuple[str, ...]] = {}
    for action in DETAIL_KEY_ACTIONS:
        try:
            out[action] = _bindings_of(getattr(source, action)).texts
        except Exception as exc:  # noqa: BLE001 - 坏配置只废掉这一个动作
            logger.warning(
                "detail: [%s] %s is not a usable key list (%s); "
                "falling back to the built-in keys",
                DETAIL_SECTION, action, exc)
    return out


def install_key_shortcuts(
        parent: Any,
        bindings: Any,
) -> list[QShortcut]:
    """把 ``(键位值, 处理函数)`` 装成窗口级 ``QShortcut``；返回建出来的列表。

    窗口级（``Qt.WindowShortcut``）而不是 ``WidgetWithChildrenShortcut``：详情页
    在浮层里，焦点可能落在导航条 / 信息面板的某个子控件上，挂在窗口上才不必逐
    层判断；动作本身都有 ``is_detail_open`` 守卫，详情页没开时按下就是 no-op。

    与 ``shortcuts.ini`` + ``ShortcutBinder`` 那套的区别：那条路是「按键 → 全局
    绑定表 → 按命令路径找 presenter」，这里是 Qt 自己把键位派发给处理函数，少
    一层间接，也因此**不**受绑定表「导航键永不入表」那条限制（``Ctrl+Alt+Home``
    这类组合现在能用了）。
    """
    shortcuts: list[QShortcut] = []
    for binding, handler in bindings:
        shortcut = QShortcut(QKeySequence(binding.to_text()), parent)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.activated.connect(handler)
        shortcuts.append(shortcut)
    return shortcuts


@dataclass(slots=True)
class ViewerContext:
    """进入详情页的统一上下文。

    Attributes:
        album_uuid: 当前所在相册的 uuid（物理 / 虚拟均可）。
        current_asset_uuid: 要展示资产的 uuid。
        include_deleted: 是否连同软删资产一起查询（回收站场景）。
            ``open()`` 内部会与 ``ViewService.get_scope`` 取或。
    """

    album_uuid: Any
    current_asset_uuid: str
    include_deleted: bool = False


class ViewerPresenter(Presenter):
    """详情页 presenter。"""

    name = "viewer"

    #: 资产被写操作改过（载荷：uuid 字符串序列），内容网格据此刷新。
    assets_changed = Signal(list)
    #: 详情页当前展示的资产变了（载荷：asset_uuid）。打开 / 翻页都会发，
    #: 「跟随当前资产」的消费者（标签栏）据此刷新。
    asset_changed = Signal(str)
    #: 面向用户的错误 / 提示（窗口 toast）。
    error = Signal(str)
    #: 成功类提示（窗口 toast；主 presenter 统一把 ``error`` / ``notice``
    #: 两类信号接到同一个吐司上）。
    notice = Signal(str)
    #: 详情页被关闭。
    closed = Signal()

    def __init__(
            self,
            container: Container,
            *,
            window: Window,
            parent: MainPresenter | None = None,
    ) -> None:
        super().__init__(container, parent=parent)
        self._window = window
        self._detail: Detail = window.detail
        self._view_service = self.service("view_service")
        self._asset_ops = self.service("asset_ops_service")
        self._thumb_service = self.service("thumbnail_service")
        self._loader = get_loader()

        self._nav_model = NavigationModel(
            icon_size=QSize(NAV_EDGE, NAV_EDGE), parent=self)

        self._ctx: ViewerContext | None = None
        self._is_favorite = False
        self._prev_uuid: str | None = None
        self._next_uuid: str | None = None
        self._nav_uuids: list[str] = []
        self._load_token: str | None = None
        #: 详情页自己的键位（``[viewer]`` → ``QShortcut``），见
        #: :meth:`reload_shortcuts`。
        self._shortcuts: list[QShortcut] = []

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        d = self._detail
        d.set_navigation_model(self._nav_model)
        d.close_requested.connect(self._on_close_requested)
        d.asset_navigate_requested.connect(self.navigate)
        d.favorite_toggle_requested.connect(self._on_favorite_toggle)
        d.trash_requested.connect(self._on_trash_requested)
        d.recover_requested.connect(self._on_recover_requested)
        d.edit_requested.connect(self._on_edit_requested)
        # 状态栏「编辑态」里的占位按钮（图案 / 旋转 / …）还没实现，
        # 统一回一句提示；做实现时在这里按动作名分发即可。
        d.edit_action_requested.connect(self._on_edit_action_requested)
        d.multiple_choice_requested.connect(self._on_edit_requested)
        # 相册归属：弹层要数据时现推（相册随时可能新建 / 改名），选中即搬
        d.album_picker_open_requested.connect(self.refresh_album_choices)
        d.album_move_requested.connect(self.move_current_to_album)

        if self._loader is not None:
            self._loader.full_loaded.connect(self._on_full_loaded)
            self._loader.thumb_loaded.connect(self._on_thumb_loaded)
            self._loader.load_failed.connect(self._on_load_failed)
        if self._thumb_service is not None:
            self._thumb_service.thumbnail_ready.connect(
                self._on_thumbnail_ready)

        self.reload_shortcuts()

    def on_stop(self) -> None:
        self._release_shortcuts()
        self._cancel_current_load()
        if self._loader is not None:
            for signal, slot in (
                    (self._loader.full_loaded, self._on_full_loaded),
                    (self._loader.thumb_loaded, self._on_thumb_loaded),
                    (self._loader.load_failed, self._on_load_failed),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        if self._thumb_service is not None:
            try:
                self._thumb_service.thumbnail_ready.disconnect(
                    self._on_thumbnail_ready)
            except (RuntimeError, TypeError):
                pass

    # ------------------------------------------------------------------ #
    # 键位（``[viewer]`` → QShortcut）
    # ------------------------------------------------------------------ #
    def apply_detail_keys(self) -> list[str]:
        """把 ``[detail]`` 的键层推进详情页；返回视图没认出的动作名。

        这是详情页**自己那一层**的键（翻页 / 模式 / 收藏 / 相册 / 编辑动作…），
        与 :meth:`reload_shortcuts` 装的窗口级 ``QShortcut`` 是两套东西：
        那一套是「额外组合键」，这一套是页面内单键。
        """
        unknown = self._detail.set_key_bindings(configured_detail_bindings())
        if unknown:
            logger.warning(
                "viewer: [%s] has unknown action name(s) %s; ignored",
                DETAIL_SECTION, ", ".join(sorted(unknown)))
        return unknown

    def reload_shortcuts(self) -> None:
        """按当前配置重建详情页的 ``QShortcut``。

        ``on_start`` 已经调过一次；配置器没有变更广播（重构后没有 subscribe），
        所以「改完配置立即生效」要由调用方显式调这一次（设置页 / 命令 / 插件）。

        读的是 :class:`ViewerConf` 的**当前值**，所以改 ``[viewer]`` 里的键位并
        不需要重启：这一次重读就是新键位。
        """
        self._release_shortcuts()
        bindings = [
            (binding, getattr(self, method))
            for binding, method in configured_key_bindings()
        ]
        self._shortcuts = install_key_shortcuts(self._window, bindings)
        # 页面内键层跟着一起重读：一次 reload 把两套键都换成新配置。
        self.apply_detail_keys()
        logger.debug("viewer: %d shortcut(s) installed", len(self._shortcuts))

    def _release_shortcuts(self) -> None:
        """拆掉已装的 ``QShortcut``：先禁用再 ``deleteLater``，避免重复触发。"""
        for shortcut in self._shortcuts:
            with suppress(RuntimeError):          # 视图已销毁
                shortcut.setEnabled(False)
                shortcut.deleteLater()
        self._shortcuts.clear()

    def retranslate(self) -> None:
        """语言切换：信息面板的字段标签由模型自己重建。"""
        model = self._detail.panel.metadata_model()
        if model is not None and hasattr(model, "retranslate"):
            model.retranslate()

    # ------------------------------------------------------------------ #
    # 对外接口
    # ------------------------------------------------------------------ #
    @property
    def context(self) -> ViewerContext | None:
        return self._ctx

    @property
    def is_detail_open(self) -> bool:
        """详情页是否**真的**在浮层上（``_ctx`` 有值且是当前页）。

        只看 ``_ctx`` 不够：浮层被收起（``Ctrl+W`` / 菜单 / Esc）时 presenter
        并不会收到通知，``_ctx`` 还是上一次打开的那个资产。``asset.*`` 这类
        「对当前资产」的快捷键据此判断该落到详情页还是内容网格。
        """
        if self._ctx is None:
            return False
        try:
            return self._window.overlay.currentWidget() is self._detail
        except (AttributeError, RuntimeError):  # 视图已销毁 / 没装浮层
            return True

    @property
    def current_asset_uuid(self) -> str | None:
        return None if self._ctx is None else self._ctx.current_asset_uuid

    def open(self, ctx: ViewerContext) -> bool:
        """进入详情页并展示 ``ctx`` 指定的资产，返回是否同步命中图片缓存。"""
        self._ctx = ctx
        include_deleted = self._resolve_include_deleted(ctx)
        asset_uuid = str(ctx.current_asset_uuid)
        logger.trace(
            "flow: viewer.open album=%s asset=%s (include_deleted=%s)",
            ctx.album_uuid, asset_uuid, include_deleted)
        # 打开 / 翻页都走这里：先广播「当前资产」，让标签栏等跟随切换
        self.asset_changed.emit(asset_uuid)

        prev_uuid, next_uuid = self._resolve_neighbours(
            ctx.album_uuid, asset_uuid)
        self._prev_uuid, self._next_uuid = prev_uuid, next_uuid

        asset = self._load_asset(asset_uuid, include_deleted)
        full_path = self._load_full_path(asset_uuid, include_deleted)

        self._push_metadata(asset)
        self._push_states(asset)
        self._detail.show_information(False)
        self._push_navigation(ctx.album_uuid, asset_uuid)
        self._push_album_name(ctx.album_uuid)

        loaded_sync = self._load_full_image(full_path)
        self._prefetch_neighbours(prev_uuid, next_uuid, include_deleted)
        return loaded_sync

    def refresh(self, *, reload_image: bool = False) -> None:
        """不切换资产，把当前资产的数据面从服务层重新拉一遍。"""
        if self._ctx is None:
            return
        include_deleted = self._resolve_include_deleted(self._ctx)
        asset_uuid = str(self._ctx.current_asset_uuid)

        asset = self._load_asset(asset_uuid, include_deleted)
        self._push_metadata(asset)
        self._push_states(asset)
        if reload_image:
            self._load_full_image(
                self._load_full_path(asset_uuid, include_deleted))

    def navigate(self, asset_uuid: str) -> bool:
        """在当前相册内切换到指定资产。

        Returns:
            ``True`` = 真的换了资产；``False`` = 详情页没开 / 目标就是当前这张。

        返回值说的是**有没有翻动**，不是 :meth:`open` 的「图片是否同步命中
        缓存」—— 后者是加载细节，对「翻页成不成功」没有意义。
        """
        if self._ctx is None:
            return False
        target = str(asset_uuid)
        if target == self._ctx.current_asset_uuid:
            logger.trace("flow: viewer.navigate ignored (already current)")
            return False
        logger.trace("flow: viewer.navigate asset=%s", target)
        self.open(ViewerContext(
            album_uuid=self._ctx.album_uuid,
            current_asset_uuid=target,
            include_deleted=self._ctx.include_deleted,
        ))
        return True

    def navigate_relative(self, offset: int) -> bool:
        """按相册顺序翻页（负数往前 / 正数往后）；返回是否真的翻动了。"""
        if not self.is_detail_open:
            return False
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            return False
        if offset == 0:
            return False
        index, total = self.position
        if total > 0:
            target = (index + offset) if index >= 0 else (
                0 if offset > 0 else total - 1)
            return self.navigate_to_index(target)
        # 相册顺序没拿到（视图服务缺席）：退回「上/下一张」这两个邻居。
        neighbour = self._next_uuid if offset > 0 else self._prev_uuid
        if not neighbour:
            return False
        return self.navigate(neighbour)

    def navigate_to_index(self, index: int) -> bool:
        """翻到相册顺序里的第 ``index`` 张（0 基）；返回是否真的翻动了。"""
        if not self.is_detail_open:
            return False
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        uuids = self._nav_uuids
        if index < 0 or index >= len(uuids):
            return False
        return self.navigate(uuids[index])

    def first_asset(self) -> bool:
        """``viewer.first``：翻到相册里的第一张。"""
        return self.navigate_to_index(0)

    def last_asset(self) -> bool:
        """``viewer.last``：翻到相册里的最后一张。"""
        return self.navigate_to_index(len(self._nav_uuids) - 1)

    @property
    def position(self) -> tuple[int, int]:
        """``(当前是第几张, 共几张)``，0 基；不知道时 ``(-1, 总数)``。

        顺序与详情页导航条一致（``ViewService.get_asset_uuids`` 的相册顺序），
        所以「第几张」在视图和 presenter 两侧说的是同一件事。
        """
        total = len(self._nav_uuids)
        if self._ctx is None:
            return -1, total
        try:
            return self._nav_uuids.index(
                str(self._ctx.current_asset_uuid)), total
        except ValueError:
            return -1, total

    def close(self) -> None:
        """退出详情页：撤掉在途加载并清空视图。"""
        self._cancel_current_load()
        self._ctx = None
        self._prev_uuid = None
        self._next_uuid = None
        self._detail.clear_image()
        self._detail.clear_navigation()
        self._detail.set_metadata(None)

    # ------------------------------------------------------------------ #
    # 快捷键入口（asset.* / view.zoom_*）：详情页打开时优先由这里处理
    # ------------------------------------------------------------------ #
    def toggle_favorite(self) -> bool:
        """``asset.favorite``：收藏 / 取消收藏当前资产。

        Returns:
            详情页没开（或没有当前资产）时返回 ``False``。
        """
        if not self.is_detail_open:
            return False
        self._on_favorite_toggle(not self._is_favorite)
        return True

    def trash_current(self) -> bool:
        """``asset.delete``：把当前资产移入回收站（详情页要打开）。"""
        if not self.is_detail_open:
            return False
        self._on_trash_requested()
        return True

    def zoom_in(self) -> bool:
        """``view.zoom_in``：放大详情页大图一档。"""
        if not self.is_detail_open:
            return False
        return self._detail.zoom_in()

    def zoom_out(self) -> bool:
        """``view.zoom_out``：缩小详情页大图一档。"""
        if not self.is_detail_open:
            return False
        return self._detail.zoom_out()

    def reset_zoom(self) -> bool:
        """``view.reset``：详情页大图恢复「适应窗口」。"""
        if not self.is_detail_open:
            return False
        return self._detail.reset_zoom()

    def next_asset(self) -> bool:
        """``viewer.next``：详情页翻到下一张（相册顺序）。"""
        if not self.is_detail_open:
            return False
        return self.navigate_relative(1)

    def previous_asset(self) -> bool:
        """``viewer.prev``：详情页翻到上一张（相册顺序）。"""
        if not self.is_detail_open:
            return False
        return self.navigate_relative(-1)

    def restore_current(self) -> bool:
        """``asset.restore``：把当前资产从回收站恢复（详情页要打开）。"""
        if not self.is_detail_open:
            return False
        self._on_recover_requested()
        return True

    # ------------------------------------------------------------------ #
    # 相册归属（整理态「相册」按钮 / ``a`` 键）
    # ------------------------------------------------------------------ #
    def album_choices(self) -> list[tuple[str, str]]:
        """可以搬进去的相册：``[(标识, 标题)]``。

        只列**可写**的物理相册：虚拟相册（全部 / 回收站 / 系统相册）由
        :meth:`ViewService.get_scope` 判定，搬进去会被服务层的守卫拒绝，
        所以干脆不展示。
        """
        if self._view_service is None:
            return []
        try:
            uuids = self._view_service.list_album_uuids()
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: list albums failed")
            return []

        out: list[tuple[str, str]] = []
        for album_uuid in uuids:
            text = str(album_uuid)
            try:
                if self._view_service.get_scope(album_uuid) is not None:
                    continue          # 虚拟 / 系统相册：不是合法的搬入目标
                album = self._view_service.get_album(album_uuid)
            except Exception:  # noqa: BLE001 - 单条坏了不毁整个列表
                logger.exception(
                    "viewer presenter: cannot inspect album %s", text)
                continue
            title = str(getattr(album, "title", "") or text)
            out.append((text, title))
        return out

    def refresh_album_choices(self) -> list[tuple[str, str]]:
        """把相册列表推给详情页的相册浮层（当前相册设为选中行）。"""
        choices = self.album_choices()
        current = None if self._ctx is None else str(self._ctx.album_uuid)
        self._detail.set_album_choices(choices, current=current)
        return choices

    def move_current_to_album(self, album_uuid: str) -> bool:
        """把当前资产搬到 ``album_uuid``；返回真的搬了没有。

        搬走之后这张图就不在当前相册里了：跟着翻到下一张（没有就收起详情页），
        与「移入回收站」同一套收尾，避免停在一张已经不在列表里的图上。
        """
        if not self.is_detail_open or self._ctx is None:
            return False
        target = str(album_uuid or "").strip()
        source = str(self._ctx.album_uuid or "").strip()
        asset_uuid = self.current_asset_uuid
        if not target or target == source or asset_uuid is None:
            return False
        if self._asset_ops is None:
            logger.warning("viewer: move_to_album without a service")
            self.error.emit(self.tr("The album service is unavailable"))
            return False

        neighbour = self._next_uuid or self._prev_uuid
        try:
            result = self._asset_ops.move_between_albums(
                source, target, [asset_uuid])
        except Exception as exc:  # noqa: BLE001 - 服务层错误 = 一句提示
            logger.exception("viewer presenter: move_between_albums failed")
            self.error.emit(str(exc))
            return False

        moved = [str(u) for u in (getattr(result, "moved", ()) or ())]
        logger.trace(
            "flow: viewer.move asset=%s %s -> %s moved=%d",
            asset_uuid, source, target, len(moved))
        if not moved:
            self.error.emit(self.tr("Nothing was moved"))
            return False

        self.assets_changed.emit(moved)
        self.notice.emit(self.tr("Moved to another album"))
        if neighbour:
            self.navigate(neighbour)
        else:
            self._detail.close_requested.emit()
        return True

    def _push_album_name(self, album_uuid: Any) -> None:
        """把「当前在哪个相册」推进详情页（按钮文案 / tooltip）。"""
        name = ""
        if self._view_service is not None and album_uuid is not None:
            try:
                album = self._view_service.get_album(album_uuid)
            except Exception:  # noqa: BLE001
                logger.exception("viewer presenter: get_album failed")
                album = None
            name = str(getattr(album, "title", "") or "")
        self._detail.set_album_name(name)

    # ------------------------------------------------------------------ #
    # 数据面
    # ------------------------------------------------------------------ #
    def _resolve_include_deleted(self, ctx: ViewerContext) -> bool:
        if ctx.include_deleted:
            return True
        if self._view_service is None:
            return False
        try:
            return self._view_service.get_scope(ctx.album_uuid) == SCOPE_DELETED
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: get_scope failed")
            return False

    def _load_asset(self, asset_uuid: str, include_deleted: bool) -> Any | None:
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_asset(
                asset_uuid, include_deleted=include_deleted)
        except Exception:  # noqa: BLE001
            logger.exception(
                "viewer presenter: get_asset failed: %s", asset_uuid)
            return None

    def _load_full_path(
            self, asset_uuid: str, include_deleted: bool,
    ) -> str | None:
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_asset_full_path(
                asset_uuid, include_deleted=include_deleted)
        except Exception:  # noqa: BLE001
            logger.exception(
                "viewer presenter: get_asset_full_path failed: %s", asset_uuid)
            return None

    def _push_metadata(self, asset: Any | None) -> None:
        self._detail.set_metadata(asset)

    def _push_states(self, asset: Any | None) -> None:
        self._is_favorite = bool(
            getattr(asset, "is_favorite", False)) if asset is not None else False
        self._detail.set_favorite_state(self._is_favorite)
        self._detail.set_deleted_state(
            bool(getattr(asset, "is_deleted", False))
            if asset is not None else False)

    def _resolve_neighbours(
            self, album_uuid: Any, asset_uuid: str,
    ) -> tuple[str | None, str | None]:
        if self._view_service is None:
            return None, None
        try:
            prev_uuid, next_uuid, _index, _total = (
                self._view_service.get_asset_neighbours(
                    album_uuid, asset_uuid)
            )
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: get_asset_neighbours failed")
            return None, None
        return (
            str(prev_uuid) if prev_uuid else None,
            str(next_uuid) if next_uuid else None,
        )

    # ------------------------------------------------------------------ #
    # 导航条
    # ------------------------------------------------------------------ #
    def _push_navigation(self, album_uuid: Any, current_uuid: str) -> None:
        """把相册顺序推进导航条，并标出当前这张。

        翻页（同一相册换一张）**不重推整表**：``set_navigation_items`` 会重建
        模型条目、把已解码的缩略图全丢掉。只有顺序真的变了（换相册 / 增删
        资产）才整表重推并重新灌缩略图，其余情况只同步「当前是哪张」——
        连续翻页时导航条不会闪一下再慢慢补齐。
        """
        if self._view_service is None:
            return
        try:
            uuids = [
                str(u)
                for u in self._view_service.get_asset_uuids(album_uuid)
            ]
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: navigation list failed")
            return
        previous, self._nav_uuids = self._nav_uuids, uuids
        if uuids != previous:
            self._detail.set_navigation_items(
                [(u, None) for u in uuids], current=current_uuid)
            self._load_nav_thumbs()
            return
        # 顺序没变：只挪当前项，缩略图原样留着
        self._detail.set_navigation_current(current_uuid)

    def _load_nav_thumbs(self) -> None:
        """把导航条缩略图灌进模型（有路径就解码，没有就请求生成）。"""
        if self._thumb_service is None:
            return
        for asset_uuid in self._nav_uuids:
            if self._nav_model.pixmap_at(
                    self._nav_model.row_of(asset_uuid)) is not None:
                continue
            path = self._nav_path(asset_uuid)
            if path is None:
                continue
            self._loader.load_thumb(
                path, NAV_EDGE, f"nav:{asset_uuid}")

    def _nav_path(self, asset_uuid: str) -> str | None:
        if self._thumb_service is None:
            return None
        try:
            path = self._thumb_service.get_thumbnail_path(
                asset_uuid, NAV_SPEC)
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: nav thumb path failed")
            return None
        if path:
            return path
        try:
            self._thumb_service.request(
                asset_uuid,
                include_deleted=self._resolve_include_deleted(
                    self._ctx) if self._ctx is not None else False,
            )
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: nav thumb request failed")
        return None

    # ------------------------------------------------------------------ #
    # 大图
    # ------------------------------------------------------------------ #
    def _load_full_image(self, full_path: str | None) -> bool:
        self._cancel_current_load()
        token = uuid4().hex
        self._load_token = token
        if not full_path or self._loader is None:
            self._detail.clear_image()
            return False
        cached = None
        try:
            cached = self._loader.cache.get_full(full_path)
        except Exception:  # noqa: BLE001
            cached = None
        self._loader.load_full(full_path, token)
        return cached is not None

    def _cancel_current_load(self) -> None:
        if self._load_token is not None and self._loader is not None:
            self._loader.cancel(self._load_token)
            self._load_token = None

    def _prefetch_neighbours(
            self,
            prev_uuid: str | None,
            next_uuid: str | None,
            include_deleted: bool,
    ) -> None:
        """进入详情后预取上/下一张原图（best-effort，失败无影响）。"""
        if self._loader is None:
            return
        for neighbour_uuid in (prev_uuid, next_uuid):
            if neighbour_uuid is None:
                continue
            path = self._load_full_path(neighbour_uuid, include_deleted)
            if path:
                self._loader.prefetch_full(path)

    # ------------------------------------------------------------------ #
    # 槽：加载结果
    # ------------------------------------------------------------------ #
    def _on_full_loaded(self, token: str, pixmap: QPixmap) -> None:
        if token != self._load_token:
            return
        self._detail.set_image(pixmap)

    def _on_load_failed(self, token: str, _path: str) -> None:
        if token != self._load_token:
            return
        self._detail.clear_image()

    def _on_thumb_loaded(self, token: str, pixmap: QPixmap) -> None:
        if not token.startswith("nav:"):
            return
        asset_uuid = token[len("nav:"):]
        if asset_uuid in self._nav_uuids:
            # 导航条一格是正方形：缩略图文件不是方的，先居中裁方再回填，
            # 否则 QListView 的 IconMode 会保持宽高比、留下空白边。
            self._nav_model.set_pixmap_for(
                asset_uuid, square_pixmap(pixmap, edge=NAV_EDGE))

    def _on_thumbnail_ready(self, _sender: object, *, asset_uuid: str) -> None:
        """缩略图生成完成：导航条上那一格补一次解码。"""
        asset_uuid = str(asset_uuid)
        if asset_uuid not in self._nav_uuids or self._loader is None:
            return
        path = self._nav_path(asset_uuid)
        if path:
            self._loader.load_thumb(path, NAV_EDGE, f"nav:{asset_uuid}")

    # ------------------------------------------------------------------ #
    # 槽：视图意图
    # ------------------------------------------------------------------ #
    def _on_close_requested(self) -> None:
        self._cancel_current_load()
        self.closed.emit()

    def _on_favorite_toggle(self, target: bool) -> None:
        """收藏按钮点击：写库 → 从库里追平 → 通知内容网格刷新。"""
        asset_uuid = self.current_asset_uuid
        if asset_uuid is None or self._asset_ops is None:
            return
        try:
            result = self._asset_ops.set_favorite(asset_uuid, bool(target))
        except Exception as exc:  # noqa: BLE001
            logger.exception("viewer presenter: set_favorite failed")
            self.error.emit(str(exc))
            return
        if getattr(result, "outcome", "") == "not_found":
            return
        self.refresh()
        self.assets_changed.emit([asset_uuid])

    def _on_trash_requested(self) -> None:
        """移入回收站：写库 → 通知网格 → 跳到下一张 / 关闭详情。"""
        asset_uuid = self.current_asset_uuid
        if asset_uuid is None or self._asset_ops is None:
            return
        next_uuid = self._next_uuid
        try:
            result = self._asset_ops.trash([asset_uuid])
        except Exception as exc:  # noqa: BLE001
            logger.exception("viewer presenter: trash failed")
            self.error.emit(str(exc))
            return
        changed = [str(u) for u in (getattr(result, "changed", ()) or ())]
        if not changed:
            return
        self.assets_changed.emit(changed)
        if next_uuid:
            self.navigate(next_uuid)
        else:
            self._detail.close_requested.emit()

    def _on_recover_requested(self) -> None:
        """从回收站恢复：写库 → 追平当前展示（资产仍在同一视图里）。"""
        asset_uuid = self.current_asset_uuid
        if asset_uuid is None or self._asset_ops is None:
            return
        try:
            result = self._asset_ops.restore([asset_uuid])
        except Exception as exc:  # noqa: BLE001
            logger.exception("viewer presenter: restore failed")
            self.error.emit(str(exc))
            return
        restored = [str(u) for u in (getattr(result, "restored", ()) or ())]
        if restored:
            self.assets_changed.emit(restored)
        self.refresh()

    def _on_edit_requested(self) -> None:
        self.error.emit(self.tr("This feature is not implemented yet"))

    def _on_edit_action_requested(self, action: str) -> None:
        """状态栏编辑态的占位按钮：编辑功能还没实现，只回一句提示。"""
        self.error.emit(f"{self.tr('Edit tool not implemented yet')}: {action}")


# --------------------------------------------------------------------------- #
# 登记
# --------------------------------------------------------------------------- #

@register_presenter
def _build_viewer_presenter(
        container: Container,
        main: MainPresenter,
) -> Presenter | None:
    window = main.window
    if window is None:
        logger.warning("viewer presenter skipped: no window bound")
        return None
    return ViewerPresenter(container, window=window, parent=main)
