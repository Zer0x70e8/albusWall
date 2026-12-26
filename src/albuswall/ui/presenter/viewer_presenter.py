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
from albuswall.common.media import MediaKind
from albuswall.configue import configclass
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    DETAIL_KEY_DEFAULTS,
    DETAIL_SECTION,
    VIEWER_KEY_DEFAULTS,
    VIEWER_SECTION,
)
from albuswall.dto.item import ItemRow
from albuswall.dto.visibility import VISIBLE, AssetVisibility
from albuswall.log import getLogger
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
from albuswall.utils.timing import Stopwatch
from albuswall.utils.video import has_ffmpeg

from ..widgets import MediaViewer, get_loader
from .media_placeholder import placeholder_style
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
        include_deleted: 是否放行回收站那批（回收站场景）。
            ``open()`` 内部会与 ``ViewService.get_scope`` 取或，最终翻译成
            一个 :class:`~albuswall.dto.visibility.AssetVisibility`
            （:meth:`visibility`），下游只认那个对象。
    """

    album_uuid: Any
    current_asset_uuid: str
    include_deleted: bool = False

    def visibility(self) -> AssetVisibility:
        """本上下文的基础可见性口径（``include_deleted`` 的唯一翻译点）。"""
        return AssetVisibility.TRASH if self.include_deleted else VISIBLE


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
        #: 资产类型服务：大图能不能预览、不能预览时画什么占位，都问它。
        #: 缺它时退化为改造前的行为（一律交给加载器去试）。
        self._media = self.service("media_type_service")
        self._loader = get_loader()

        self._nav_model = NavigationModel(
            icon_size=QSize(NAV_EDGE, NAV_EDGE), parent=self)

        self._ctx: ViewerContext | None = None
        self._is_favorite = False
        self._prev_uuid: str | None = None
        self._next_uuid: str | None = None
        self._nav_uuids: list[str] = []
        #: 导航条每一格的唯一标识（与 ``_nav_uuids`` 平行同序）：组展开后同一张
        #: 资产能占两格，标识因此要带组与块内行号（见 ``ItemRow.row_key``）。
        self._nav_keys: list[str] = []
        #: 导航条序列缓存对应的相册 + 缓存内容（见 :meth:`_nav_sequence`）。
        self._nav_album: Any = None
        self._nav_cached: tuple[list[str], list[str]] | None = None
        self._load_token: str | None = None
        #: 详情页自己的键位（``[viewer]`` → ``QShortcut``），见
        #: :meth:`reload_shortcuts`。
        self._shortcuts: list[QShortcut] = []

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        d = self._detail
        # 占位外观（图标 + 文案模板）先推一次：详情页不读配置，`[ui]` 的值由
        # 这里解析后交给它；换主题 / 改配置时在 `_load_full_image` 里再同步。
        self._apply_placeholder_style()
        d.set_navigation_model(self._nav_model)
        # 导航条的缩略图**按需**加载：模型只在视图真的要把那一格画出来时才问
        # （见 ``_nav_lazy_pixmap``）。打开详情页不再遍历整个相册 —— 一万格的
        # 相册也就请求屏幕上那十几格，而不是一万次查询 + 一万个生成任务。
        self._nav_model.set_lazy_provider(self._nav_lazy_pixmap)
        d.close_requested.connect(self._on_close_requested)
        playback_failed = getattr(d, "playback_failed", None)
        if playback_failed is not None:
            playback_failed.connect(self._on_playback_failed)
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
        d.album_membership_requested.connect(self.apply_album_membership)

        if self._loader is not None:
            self._loader.full_loaded.connect(self._on_full_loaded)
            self._loader.thumb_loaded.connect(self._on_thumb_loaded)
            self._loader.load_failed.connect(self._on_load_failed)
        self._bind_backend()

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

    # ------------------------------------------------------------------ #
    # 服务信号（UI 状态同步）
    # ------------------------------------------------------------------ #
    def _bind_backend(self) -> None:
        """订阅缩略图就绪与资产写操作（缺服务时静默降级）。

        * ``ThumbnailService.thumbnail_ready`` —— **工作线程**发射，直连等于
          在 worker 线程里动导航条模型；这里统一排队回主线程；
        * ``AssetOpsService.assets_changed`` —— 详情页打开期间别处（网格 /
          命令行 / 回收站）改了这张资产：重读一遍元信息与状态，不切图、
          不打断翻页；
        * ``SourceService.source_deleted`` / ``SourceTrashService.sources_changed``
          —— 源被删 / 恢复 / 硬清，旗下资产整批进出现（可见性是"资产自己没删
          且源没删"，见 ``repositories/utils/visibility``）。正在看的那张如果
          就此消失，跟着翻页或收起详情页，别停在一张已经不存在的图上。
        """
        self.subscribe(
            self._thumb_service, "thumbnail_ready",
            self._on_thumbnail_ready, queued=True)
        self.subscribe(
            self._asset_ops, "assets_changed",
            self._on_backend_assets_changed, queued=True)
        for name, service in (
                ("source_deleted", "source_service"),
                ("sources_changed", "source_trash_service"),
        ):
            self.subscribe(
                self.service(service), name,
                self._on_backend_sources_changed, queued=True)
        # 去重重算会改写派生组 → 展开流里的块（位置 / 成员 / 大小）跟着变
        self.subscribe(
            self.service("dedupe_service"), "duplicates_changed",
            self._on_backend_groups_changed, queued=True)

    def _on_backend_assets_changed(self, **kwargs: Any) -> None:
        """资产写操作落库：命中当前展示项就追平数据面。"""
        # 任何一次资产写都可能改"当前相册里有哪些资产 / 按什么顺序" → 导航条
        # 序列作废（下次翻页重查）；命中当前展示项才需要真的重读数据面。
        self.invalidate_navigation()
        asset_uuids = {str(u) for u in (kwargs.get("asset_uuids") or ())}
        current = self.current_asset_uuid
        if current is None or str(current) not in asset_uuids:
            return
        logger.debug(
            "viewer presenter: current asset %s changed (%s) -> refresh",
            current, kwargs.get("kind"))
        self.refresh()

    def _on_backend_groups_changed(self, **_kwargs: Any) -> None:
        """去重跑完一轮（块的成员 / 排位可能变了）：导航条序列作废，下次重查。"""
        self.invalidate_navigation()

    def _on_backend_sources_changed(self, **kwargs: Any) -> None:
        """源变了：当前展示项还在不在？

        * 还在 —— 追平数据面即可（源改名之类不影响这张图）；
        * 不在了 —— 当成「这张图被删掉」处理：翻到邻居，没有邻居就收起
          详情页（与 :meth:`_on_trash_requested` 的收尾一致，语义都是
          "你正在看的东西不在当前集合里了"）。
        """
        if self._ctx is None or self._view_service is None:
            # 没有读服务就判断不了"还在不在"：宁可不动，也不误收起详情页。
            return
        asset_uuid = str(self._ctx.current_asset_uuid)
        visibility = self._resolve_visibility(self._ctx)
        if self._load_asset(asset_uuid, visibility) is not None:
            self.refresh()
            return

        neighbour = self._next_uuid or self._prev_uuid
        logger.debug(
            "viewer presenter: asset %s vanished with its source (%s); "
            "next=%s", asset_uuid, kwargs.get("kind"), neighbour)
        if neighbour:
            self.navigate(neighbour)
        else:
            self._detail.close_requested.emit()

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

    #: 打开 / 翻页超过这个耗时（毫秒）就按 WARNING 记一条 —— 安静模式的日志
    #: 也能看见"慢在哪一段"，不必先把日志开到 TRACE。
    SLOW_OPEN_MS: float = 400.0

    def open(self, ctx: ViewerContext) -> bool:
        """进入详情页并展示 ``ctx`` 指定的资产，返回是否同步命中图片缓存。

        整条路径**分段计时**（:class:`~albuswall.utils.timing.Stopwatch`）：
        慢的那一次会在 ``WARNING`` 里带出最贵的阶段。这里是"打开详情页/翻页"
        唯一的路口，所以四个热点（邻居定位 / 导航条 / 大图 / 预取）都在一处看得见。
        """
        sw = Stopwatch("viewer.open")
        self._ctx = ctx
        visibility = self._resolve_visibility(ctx)
        asset_uuid = str(ctx.current_asset_uuid)
        logger.trace(
            "flow: viewer.open album=%s asset=%s (visibility=%s)",
            ctx.album_uuid, asset_uuid, visibility.describe())
        # 打开 / 翻页都走这里：先广播「当前资产」，让标签栏等跟随切换
        with sw.phase("broadcast"):
            self.asset_changed.emit(asset_uuid)

        with sw.phase("neighbours"):
            prev_uuid, next_uuid = self._resolve_neighbours(
                ctx.album_uuid, asset_uuid)
        self._prev_uuid, self._next_uuid = prev_uuid, next_uuid

        with sw.phase("asset"):
            asset = self._load_asset(asset_uuid, visibility)
            full_path = self._load_full_path(asset_uuid, visibility)

        with sw.phase("metadata"):
            self._push_metadata(asset)
            self._push_states(asset)
            self._detail.show_information(False)
        with sw.phase("nav"):
            self._push_navigation(ctx.album_uuid, asset_uuid)
        with sw.phase("album_names"):
            self._push_album_names()

        with sw.phase("image"):
            loaded_sync = self._load_full_image(
                full_path, plan=self._plan_for_asset(asset))
        with sw.phase("prefetch"):
            self._prefetch_neighbours(prev_uuid, next_uuid, visibility)
        sw.log(
            logger, slow_ms=self.SLOW_OPEN_MS,
            asset=asset_uuid[:8], image="cached" if loaded_sync else "async",
            nav_rows=len(self._nav_uuids))
        return loaded_sync

    def refresh(self, *, reload_image: bool = False) -> None:
        """不切换资产，把当前资产的数据面从服务层重新拉一遍。"""
        # 数据面可能变了（导入 / 软删 / 去重重算）：导航条序列必须重查
        self.invalidate_navigation()
        if self._ctx is None:
            return
        visibility = self._resolve_visibility(self._ctx)
        asset_uuid = str(self._ctx.current_asset_uuid)

        asset = self._load_asset(asset_uuid, visibility)
        self._push_metadata(asset)
        self._push_states(asset)
        if reload_image:
            self._load_full_image(
                self._load_full_path(asset_uuid, visibility),
                plan=self._plan_for_asset(asset))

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
        self.invalidate_navigation()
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
        """可以勾选的相册：``[(标识, 标题)]``。

        只列**可写**的物理相册：虚拟相册（全部 / 回收站 / 系统相册）由
        :meth:`ViewService.get_scope` 判定，写进去会被服务层的守卫拒绝，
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
                    continue          # 虚拟 / 系统相册：不是合法的写入目标
                album = self._view_service.get_album(album_uuid)
            except Exception:  # noqa: BLE001 - 单条坏了不毁整个列表
                logger.exception(
                    "viewer presenter: cannot inspect album %s", text)
                continue
            title = str(getattr(album, "title", "") or text)
            out.append((text, title))
        return out

    def album_membership(self) -> list[str]:
        """当前资产**已经属于**的相册标识（服务层反向查询）。

        ``album_assets`` 是多对多表，所以这里是一组而不是一个；
        ``ViewService.list_asset_album_uuids`` 只返回物理相册，正好就是
        :meth:`album_choices` 的那批，可以直接当勾选集用。
        """
        asset_uuid = self.current_asset_uuid
        service = self._view_service
        if asset_uuid is None or service is None:
            return []
        query = getattr(service, "list_asset_album_uuids", None)
        if query is None:          # 旧装配 / 精简替身：当作"不知道"
            return []
        try:
            return [str(u) for u in query(asset_uuid)]
        except Exception:  # noqa: BLE001 - 读不到就当没归属，不挡住详情页
            logger.exception("viewer presenter: list_asset_album_uuids failed")
            return []

    def refresh_album_choices(self) -> list[tuple[str, str]]:
        """把相册列表推给详情页的相册浮层（含当前已有的勾选）。"""
        choices = self.album_choices()
        current = None if self._ctx is None else str(self._ctx.album_uuid)
        self._detail.set_album_choices(
            choices, current=current, members=self.album_membership())
        return choices

    def apply_album_membership(self, album_uuids: list) -> bool:
        """把当前资产的相册归属改成 ``album_uuids``（勾中的那一组）。

        差量写：多出来的 ``add_to_album``，少掉的 ``remove_from_album``。
        **不再**用 ``move_between_albums`` —— 那是"换相册"，与"一张图可以
        同时属于多个相册"的多对多事实相冲突。

        收尾：只有当前浏览的**物理**相册被取消勾选时，这张图才真的离开这次
        浏览，才跟着翻页 / 收起详情页；在「全部」这类聚合视图里加减归属不影响
        这次浏览，原地不动。

        Returns:
            ``True`` = 至少有一处改动落库；``False`` = 无服务 / 无资产 / 没变化 / 全部失败。
        """
        if not self.is_detail_open or self._ctx is None:
            return False
        asset_uuid = self.current_asset_uuid
        if asset_uuid is None:
            return False
        if self._asset_ops is None:
            logger.warning("viewer: apply_album_membership without a service")
            self.error.emit(self.tr("The album service is unavailable"))
            return False

        want = list(dict.fromkeys(
            str(u).strip() for u in (album_uuids or [])
            if str(u or "").strip()))
        have = self.album_membership()
        to_add = [u for u in want if u not in have]
        to_remove = [u for u in have if u not in want]
        if not to_add and not to_remove:
            logger.trace("flow: viewer.membership no-op asset=%s", asset_uuid)
            return False

        failures: list[str] = []
        for target in to_add:
            try:
                self._asset_ops.add_to_album(target, [asset_uuid])
            except Exception as exc:  # noqa: BLE001 - 服务层错误 = 一句提示
                logger.exception(
                    "viewer presenter: add_to_album failed: %s", target)
                failures.append(str(exc))
        for target in to_remove:
            try:
                self._asset_ops.remove_from_album(target, [asset_uuid])
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "viewer presenter: remove_from_album failed: %s", target)
                failures.append(str(exc))

        if len(failures) == len(to_add) + len(to_remove):
            self.error.emit(failures[0] if failures
                            else self.tr("Nothing was changed"))
            return False

        logger.trace(
            "flow: viewer.membership asset=%s +%d -%d (failed=%d)",
            asset_uuid, len(to_add), len(to_remove), len(failures))
        self.assets_changed.emit([asset_uuid])
        self._push_album_names()
        self.refresh_album_choices()
        if failures:
            self.error.emit(failures[0])
        else:
            self.notice.emit(self.tr("Albums updated"))

        # 只有"离开当前浏览的物理相册"才需要跟着翻走
        current = str(self._ctx.album_uuid or "")
        if current and current not in want and self._current_album_is_physical():
            neighbour = self._next_uuid or self._prev_uuid
            if neighbour:
                self.navigate(neighbour)
            else:
                self._detail.close_requested.emit()
        return True

    def _current_album_is_physical(self) -> bool:
        """当前浏览的是不是物理相册（虚拟相册没有成员关系可脱离）。"""
        if self._ctx is None or self._view_service is None:
            return False
        try:
            return self._view_service.get_scope(self._ctx.album_uuid) is None
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: get_scope failed")
            return False

    def _push_album_names(self) -> None:
        """把「这张图在哪些相册里」推进详情页（按钮文案 / tooltip）。"""
        uuids = self.album_membership()
        if not uuids and self._current_album_is_physical() and self._ctx:
            # 反查拿不到（旧装配 / 数据不一致）时退回"当前相册"，别让按钮空着
            uuids = [str(self._ctx.album_uuid)]
        names: list[str] = []
        for album_uuid in uuids:
            title = self._album_title(album_uuid)
            if title:
                names.append(title)
        self._detail.set_album_names(names)

    def _album_title(self, album_uuid: Any) -> str:
        """相册标题（取不到就用 uuid 字符串兜底，取不到相册就返回空串）。"""
        if self._view_service is None or album_uuid is None:
            return ""
        try:
            album = self._view_service.get_album(album_uuid)
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: get_album failed")
            return ""
        if album is None:
            return ""
        text = str(album_uuid)
        return str(getattr(album, "title", "") or text)

    # ------------------------------------------------------------------ #
    # 数据面
    # ------------------------------------------------------------------ #
    def _resolve_visibility(self, ctx: ViewerContext) -> AssetVisibility:
        """上下文 + 相册 scope → 详情页的可见性口径。

        口径**问服务要**（``ViewService.scope_visibility``）：回收站放行"删除"、
        「未挂载」切片放行"拔盘"、「被隐藏」切片放行"隐藏"。详情页再自己判一遍
        就会出现"格子里有、点开空白"—— 尤其「未挂载」页：那些资产本来就在
        离线源下，按默认口径取详情必然是 None。
        """
        if ctx.include_deleted:
            return AssetVisibility.TRASH
        if self._view_service is None:
            return ctx.visibility()
        try:
            return self._view_service.scope_visibility(ctx.album_uuid)
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: scope_visibility failed")
        return ctx.visibility()

    def _load_asset(
            self, asset_uuid: str, visibility: AssetVisibility,
    ) -> Any | None:
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_asset(
                asset_uuid, visibility=visibility)
        except Exception:  # noqa: BLE001
            logger.exception(
                "viewer presenter: get_asset failed: %s", asset_uuid)
            return None

    def _load_full_path(
            self, asset_uuid: str, visibility: AssetVisibility,
    ) -> str | None:
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_asset_full_path(
                asset_uuid, visibility=visibility)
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

        组展开后**同一张资产可能占两格**（它在两个组块里各出现一次），所以导航
        条的标识不是 uuid 而是 :attr:`ItemRow.row_key`（带组与块内行号）——
        ``NavigationModel`` 的标识 → 行号字典要求标识唯一，用 uuid 会让第二格
        永远指到第一格上。``_nav_uuids`` 仍然存 uuid 序列（翻页按 uuid 走）。
        """
        if self._view_service is None:
            return
        try:
            keys, uuids = self._nav_sequence(album_uuid)
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: navigation list failed")
            return
        previous_uuids, previous_keys = self._nav_uuids, self._nav_keys
        self._nav_uuids, self._nav_keys = uuids, keys
        current = self._nav_current_key(current_uuid)
        if uuids != previous_uuids or keys != previous_keys:
            self._detail.set_navigation_items(
                [(key, None) for key in keys], current=current)
            # 缩略图不在这里铺：视图画出哪一格，哪一格才由
            # ``_nav_lazy_pixmap`` 去要（整表重推只换列表，不换加载量）。
            return
        # 顺序没变：只挪当前项，缩略图原样留着
        self._detail.set_navigation_current(current)

    def _nav_sequence(self, album_uuid: Any) -> tuple[list[str], list[str]]:
        """导航条的一对序列：``(行标识, 资产 uuid)``，**同一个相册只查一次**。

        优先用 ``list_items``（带块元数据的行身份）；服务没有它（旧装配 /
        测试替身）就退回 ``get_asset_uuids``，标识退化成 uuid —— flat 集合下
        两者本来就等价。

        为什么缓存：这是**整本相册**的全量拉取（20k 资产 + 组展开要 ~180ms），
        而翻页只想知道"当前是哪张" —— 过去每按一次方向键都重拉一遍，等于把
        翻页的代价钉死在整库扫描上。相册换了、或者数据面变了
        （:meth:`invalidate_navigation`）才重查。
        """
        if self._nav_album == album_uuid and self._nav_cached is not None:
            return self._nav_cached
        items_of = getattr(self._view_service, "list_items", None)
        if callable(items_of):
            rows = items_of(album_uuid)
            result = ([row.row_key for row in rows],
                      [str(row.uuid) for row in rows])
        else:
            uuids = [
                str(u) for u in self._view_service.get_asset_uuids(album_uuid)]
            result = (list(uuids), uuids)
        self._nav_album, self._nav_cached = album_uuid, result
        return result

    def invalidate_navigation(self) -> None:
        """数据面可能变了（导入 / 软删 / 去重重算 / 换相册）→ 下次重查导航条。"""
        self._nav_album = None
        self._nav_cached = None

    def _nav_current_key(self, current_uuid: str) -> str:
        """当前资产在导航条里的标识（重复时取第一格）。"""
        target = str(current_uuid)
        for key, uuid in zip(self._nav_keys, self._nav_uuids):
            if uuid == target:
                return key
        return target

    def _nav_lazy_pixmap(self, nav_id: str) -> QPixmap | None:
        """导航条某一格要上屏了 → 去要它的缩略图（非阻塞）。

        这是 ``NavigationModel.lazy_provider`` 的落点，也是**唯一的**导航缩略图
        入口：模型对每一行只问一次，所以「打开详情页」的代价跟**屏幕宽度**
        成正比，而不是跟**相册大小**成正比。

        三条分支：

        * 缩略图文件已经在解码缓存里 → 直接给方图（不排任务）；
        * 文件在、只是还没解码 → 排一次异步解码，这次先返回 ``None``；
        * 文件还没生成 → 按需请求生成（服务内部有在途去重与失败冷却），
          生成完成后 ``_on_thumbnail_ready`` 会让这一格重问一次。
        """
        if self._thumb_service is None or self._loader is None:
            return None
        # 导航条的标识是行键（``<uuid>#<组>#<行号>`` / ``<uuid>``），缩略图按资产
        # 取 —— 同一张资产的两个格共用同一份缩略图，这是对的。
        path = self._nav_path(ItemRow.uuid_of_key(nav_id))
        if path is None:
            return None
        cached = self._loader.cache.get_thumb(path, NAV_EDGE)
        if cached is not None and not cached.isNull():
            return square_pixmap(cached, edge=NAV_EDGE)
        self._loader.load_thumb(path, NAV_EDGE, f"nav:{nav_id}")
        return None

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
                visibility=(
                    self._resolve_visibility(self._ctx)
                    if self._ctx is not None else VISIBLE
                ),
            )
        except Exception:  # noqa: BLE001
            logger.exception("viewer presenter: nav thumb request failed")
        return None

    # ------------------------------------------------------------------ #
    # 大图
    # ------------------------------------------------------------------ #
    def _apply_placeholder_style(self) -> Any:
        """重读 ``[ui]`` 的占位外观并推给详情页；返回它（失败时用默认值）。

        **外观**可配置（图标 + 文案模板），**判定**不可配置：一条视频不会因为改
        了配置就能按图预览 —— 那是 :class:`~albuswall.service.media.MediaPlan`
        的结论。
        """
        try:
            style = placeholder_style(getattr(self.parent, "theme", None))
        except Exception:  # noqa: BLE001 - 占位只是外观，读不到就用默认
            logger.exception("viewer presenter: placeholder style failed")
            style = None
        self._detail.set_media_placeholder_style(style)
        return style

    def _plan_for_asset(self, asset: Any | None) -> Any | None:
        """资产 → 类型服务的处置计划；资产缺席 / 服务缺席时返回 ``None``。"""
        if asset is None or self._media is None:
            return None
        try:
            return self._media.plan_for_asset(asset)
        except Exception:  # noqa: BLE001 - 类型判断失败按"照旧去加载"处理
            logger.exception("viewer presenter: media plan failed")
            return None

    #: "大图"的四种来源。见 :meth:`_preview_source`。
    PREVIEW_IMAGE = "image"
    PREVIEW_PLAY = "play"
    PREVIEW_FRAME = "frame"
    PREVIEW_NONE = "none"

    def _preview_source(self, plan: Any | None) -> str:
        """这条资产的大图从哪来：原图 / 播视频 / 抽一帧 / 没有。

        * ``PREVIEW_IMAGE`` —— ``plan.can_preview``：``QImageReader`` 解得开，
          直接把源文件交给加载器（图片 / PSD / SVG …）；
        * ``PREVIEW_PLAY`` —— 视频，且界面装了 QtMultimedia：**真的播**
          （``MediaViewer`` 用 ``QMediaPlayer`` 解帧，音频走 ``QAudioOutput``）；
        * ``PREVIEW_FRAME`` —— 视频但只有 ffmpeg：抽一帧当静图（抽帧工具
          :mod:`albuswall.utils.video`）。判据里带 ``has_ffmpeg()``：没有外部
          工具时不许假装能预览 —— 那会退化成"加载失败、一片空白"；
        * ``PREVIEW_NONE`` —— 其余（音频 / 文档 / HEIC / 认不出的格式 /
          既没 QtMultimedia 又没 ffmpeg 的视频）：直接占位，不去试。

        ``plan`` 为 ``None``（类型服务缺席 / 还没查到）时按"照旧试图片"处理 ——
        与改造前一致，不能因为这一层拿不到结论就把图显示不出来。
        """
        if plan is None or plan.can_preview:
            return self.PREVIEW_IMAGE
        if plan.kind is MediaKind.VIDEO:
            if self._can_play_video():
                return self.PREVIEW_PLAY
            if has_ffmpeg():
                return self.PREVIEW_FRAME
        return self.PREVIEW_NONE

    @staticmethod
    def _can_play_video() -> bool:
        """界面能不能真的放视频（装了 QtMultimedia 吗）。

        问的是**视图**的能力（``MediaViewer.supports_playback``）—— 播放器的
        依赖在界面层，presenter 只是转述它的结论。
        """
        try:
            return bool(MediaViewer.supports_playback())
        except Exception:  # noqa: BLE001 - 视图层异常按"播不了"处理
            return False

    def _load_full_image(
            self,
            full_path: str | None,
            *,
            plan: Any | None = None,
    ) -> bool:
        """装载大图。

        ``plan`` 是类型服务给的处置计划：``can_preview`` 为假时**不发起加载**，
        直接把占位交给视图（视频 / 音频 / 文档 / 认不出的格式 / 解不开的
        图片格式）。改造前这里不看类型，先交给 ``QImageReader`` 试一次 ——
        失败之后视图一片空白，用户与日志都分不出"还没有图"和"这类东西没有图"。
        """
        self._cancel_current_load()
        # 已经没人要的预取（上一张的"上/下一张"）一起作废：它们各是一次全分辨率
        # 解码，快速连翻时会攒满线程池 —— 风扇就是这么转起来的。
        cancel_prefetch = getattr(self._loader, "cancel_prefetch", None)
        if callable(cancel_prefetch):
            cancel_prefetch()
        token = uuid4().hex
        self._load_token = token
        source = self._preview_source(plan)
        if source == self.PREVIEW_PLAY:
            # 真的播（QtMultimedia）：这一路不经过 ImageLoader 的图片解码
            if not full_path:
                self._detail.clear_image()
                return False
            self._detail.clear_media_placeholder()
            logger.trace("viewer: playing %s", full_path)
            if self._detail.play_video(full_path):
                return False
            # 播放器接了文件却没起来（环境缺件）：退回去抽一帧
            source = (self.PREVIEW_FRAME if has_ffmpeg()
                      else self.PREVIEW_NONE)
        if source == self.PREVIEW_NONE:
            if full_path:
                logger.trace(
                    "viewer: no preview for %s (kind=%s); showing placeholder",
                    full_path, plan.placeholder)
            self._apply_placeholder_style()
            self._detail.set_media_placeholder(plan.placeholder, plan.mime)
            return False
        if not full_path or self._loader is None:
            self._detail.clear_image()
            return False
        self._detail.clear_media_placeholder()
        if source == self.PREVIEW_FRAME and plan is not None:
            logger.trace(
                "viewer: showing a frame of %s instead of the container "
                "(kind=%s)", full_path, plan.placeholder)
        cached = None
        try:
            cached = self._loader.cache.get_full(full_path)
        except Exception:  # noqa: BLE001
            cached = None
        self._loader.load_full(
            full_path, token, video_frame=(source == self.PREVIEW_FRAME))
        return cached is not None

    def _cancel_current_load(self) -> None:
        if self._load_token is not None and self._loader is not None:
            self._loader.cancel(self._load_token)
            self._load_token = None

    def _prefetch_neighbours(
            self,
            prev_uuid: str | None,
            next_uuid: str | None,
            visibility: AssetVisibility,
    ) -> None:
        """进入详情后预取上/下一张原图（best-effort，失败无影响）。"""
        if self._loader is None:
            return
        for neighbour_uuid in (prev_uuid, next_uuid):
            if neighbour_uuid is None:
                continue
            path = self._load_full_path(neighbour_uuid, visibility)
            if not path:
                continue
            source = self._prefetchable(path)
            if source != self.PREVIEW_NONE:
                self._loader.prefetch_full(
                    path, video_frame=(source == self.PREVIEW_FRAME))

    def _prefetchable(self, path: str) -> str:
        """这个路径值得预取吗、按哪种方式 —— 只看后缀，不查库（预取是纯优化）。

        返回 :meth:`_preview_source` 的三种取值之一：文档 / 音频这类
        ``PREVIEW_NONE`` 的一次失败尝试换不来任何收益，只会白占一个线程池
        槽位；视频能抽帧就照预取（下一张往往就是它）。
        """
        if self._media is None:
            return self.PREVIEW_IMAGE
        try:
            plan = self._media.plan_for_path(path)
        except Exception:  # noqa: BLE001
            return self.PREVIEW_IMAGE
        source = self._preview_source(plan)
        # 要播的视频不预取静帧（播放器自己会读文件），其余按来源预取
        if source == self.PREVIEW_PLAY:
            return self.PREVIEW_NONE
        return source

    # ------------------------------------------------------------------ #
    # 槽：加载结果
    # ------------------------------------------------------------------ #
    def _on_full_loaded(self, token: str, pixmap: QPixmap) -> None:
        if token != self._load_token:
            return
        self._detail.set_image(pixmap)

    def _on_load_failed(self, token: str, path: str) -> None:
        if token != self._load_token:
            return
        # 界面侧看到的是「详情页空白」；理由（哪张图、哪个 token）必须留在日志里。
        logger.warning("viewer: image load failed path=%s token=%s", path, token)
        self._detail.clear_image()

    def _on_thumb_loaded(self, token: str, pixmap: QPixmap) -> None:
        if not token.startswith("nav:"):
            return
        asset_uuid = token[len("nav:"):]
        # 只在导航条里有这一格时才回填；查行号走模型的索引（O(1)），
        # 不要拿 ``asset_uuid in self._nav_uuids`` —— 那是整表线性扫描，而
        # 这个槽每解码完一格就被调一次（大相册上就是 O(n²)）。
        if self._nav_model.row_of(asset_uuid) >= 0:
            # 导航条一格是正方形：缩略图文件不是方的，先居中裁方再回填，
            # 否则 QListView 的 IconMode 会保持宽高比、留下空白边。
            self._nav_model.set_pixmap_for(
                asset_uuid, square_pixmap(pixmap, edge=NAV_EDGE))

    def _on_thumbnail_ready(self, *, asset_uuid: str) -> None:
        """缩略图生成完成：让**看得见的那一格**重下一次加载。

        不清 ``_asked`` 直接解码的话，一万张缩略图生成完就会白解一万次（线程
        池、像素内存、``dataChanged`` 全部白花）。这里只把"问过了"的账本清掉
        并通知那一行变了：视图重绘到它时才会再问一次 provider —— 不可见的格子
        没人问，也就什么都不做。
        """
        asset_uuid = str(asset_uuid)
        row = self._nav_model.row_of(asset_uuid)
        if row < 0:
            return
        self._nav_model.retry_lazy(row)
        self._nav_model.touch_row(row)

    # ------------------------------------------------------------------ #
    # 槽：视图意图
    # ------------------------------------------------------------------ #
    def _on_playback_failed(self, _message: str) -> None:
        """播放器解不开这个文件：退回去显示抽出来的那一帧（有 ffmpeg 的话）。

        走到这里的典型情况是"编码不被 Qt 的解码器支持"（例如某些 10bit
        HEVC / 过老的编码器）—— 抽帧那条路用的是 ffmpeg 自己的解码器，
        通常还能出图。两者都不行就是占位，那是诚实的结论。
        """
        ctx = self._ctx
        if ctx is None:
            return
        asset_uuid = str(ctx.current_asset_uuid)
        visibility = self._resolve_visibility(ctx)
        asset = self._load_asset(asset_uuid, visibility)
        plan = self._plan_for_asset(asset)
        if plan is None:
            return
        logger.warning(
            "viewer: cannot play %s; falling back to a still frame",
            self._load_full_path(asset_uuid, visibility))
        self._load_full_frame(
            self._load_full_path(asset_uuid, visibility), plan)

    def _load_full_frame(self, full_path: str | None, plan: Any) -> bool:
        """把视频当静图显示（抽一帧）—— 播放不可用时的退路。"""
        self._cancel_current_load()
        token = uuid4().hex
        self._load_token = token
        if not full_path or self._loader is None or not has_ffmpeg():
            self._apply_placeholder_style()
            self._detail.set_media_placeholder(plan.placeholder, plan.mime)
            return False
        self._detail.clear_media_placeholder()
        self._loader.load_full(full_path, token, video_frame=True)
        return False

    def _on_close_requested(self) -> None:
        self._cancel_current_load()
        self._detail.stop_video()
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
