#
"""详情页容器：大图 + 底部 HUD（缩略图导航 / 标签栏 / 操作按钮）+ 状态栏 + 信息面板。

纯视图组件，不查询数据、不碰 uuid / DTO：

* 所有按钮只发「被点了」的意图信号，具体动作由外部接线；
* 缩略图导航条只接受 ``(标识, 图标)`` 这样的展示数据；
* 信息面板接受 ``{键: 值}`` 字典，纯展示。

三种状态（:class:`~albuswall.ui.window.detail_status_bar.DetailState`）
=====================================================================

底部状态栏（:class:`~albuswall.ui.window.detail_status_bar.DetailStatusBar`）
是 vim 风格的一行，同时**决定这一页露出多少东西**：

================  ==============================================  ==================
状态              HUD（导航条 / 标签栏 / 操作按钮）                 状态栏中间那页
================  ==============================================  ==================
``browse``        全部收起（尽可能少的遮挡）                      第几张 / 文件名 / 缩放
``edit``          全部收起（编辑还没实现，只摆占位按钮）            Crop / Rotate / …
``organize``      全部展开（快速看信息 + 标签 / 收藏等操作）        速览 + 收藏 / 信息
================  ==============================================  ==================

状态写进控件的**动态属性** ``state``（见
:mod:`albuswall.ui.utils.style_state`），样式表可以直接写
``QWidget#Detail[state="organize"] { … }``。没有引入 ``QStateMachine``：这里
只要「一个枚举 + 一次重绘」，转移条件属于 presenter / 快捷键的事。

状态的切换入口只有一个：:meth:`Detail.set_state`。鼠标走状态栏的模式标签
（:meth:`Detail.cycle_state`），键盘走 ``v`` / ``e`` / ``Esc``（见下面的 vim
键层）。本模块**不装** ``QShortcut``：需要 presenter 的动作走键位系统
（``[viewer]`` / ``shortcuts.ini``），纯视图的按键留在控件层。

导航（对外接口）
================

「第几张」的真相在导航条模型里（:meth:`Detail.set_navigation_items` 推进来
的 ``(标识, 图标)`` 序列）。本页把「翻页」做成一组**公开方法**，外部
（presenter / 快捷键槽 / 插件 / 测试）可以直接调：

===============================  =========================================
查询                             含义
===============================  =========================================
``navigation_count()``           一共几张
``current_navigation_index()``   当前是第几行（0 基，``-1`` = 未知）
``current_navigation_id()``      当前这张的标识（``""`` = 未知）
``navigation_id_at(row)``        某行的标识
``navigation_index_of(id)``      某标识的行号（找不到 ``-1``）
``is_navigation_empty()``        有没有可翻的

===============================  =========================================
动作（都返回 ``bool``：真的翻动了才算 ``True``）
===============================  =========================================
``navigate_next()`` / ``navigate_previous()``     翻一张（受环绕设置影响）
``navigate_by(offset)``                           翻 ``offset`` 张（可负）
``navigate_first()`` / ``navigate_last()``        翻到首 / 尾
``navigate_to_index(row)``                        翻到指定行
``set_navigation_current(id, emit=False)``        外部同步「当前是哪张」
===============================  =========================================

动作会**就地移动导航条选中项**（手感即时），然后发一次
``asset_navigate_requested(标识)`` —— 视图只发意图，取数与换图仍是 presenter
的事。``set_navigation_current(..., emit=True)`` 是「外部要求翻到这张」的入口。

键盘怎么来：vim 键层
====================

整页可以**不用鼠标**走完。按键分三层，都在本模块里，由
:meth:`Detail._handle_key` 一处路由：

==========  ========================================================
层          键
==========  ========================================================
翻页        ``←/↑/PgUp/h/k`` 上一张，``→/↓/PgDn/l/j`` 下一张，
            ``Home/g`` 第一张，``End/G`` 最后一张
缩放        ``+/=`` 放大，``-`` 缩小，``0`` 适应窗口
模式        ``v`` 整理态，``e`` 编辑态，``i`` 信息面板，``q`` 关页
动作        ``f`` 收藏，``x`` 删除 / 恢复，``t`` 聚焦标签输入，
            ``a`` 相册归属（整理态弹出相册列表）
编辑态      ``c/r/a/f/s`` → crop / rotate / adjust / filter / save
层级退出    ``Esc``：关面板 → 回浏览态 → 交给窗口（清焦点 / 收层）
==========  ========================================================

这张表是**可配置**的：动作名就是 ``[detail]`` 段的键名（见
:data:`DEFAULT_KEY_BINDINGS` / :data:`DEFAULT_EDIT_ACTION_BINDINGS`），每个动作
值的是**一组**键（:class:`~albuswall.ui.keymap.KeyBindings`，一对多），``[]``
= 解绑。视图不读配置：presenter 读出来走 :meth:`Detail.set_key_bindings` 推进来
（``reset`` 传 ``None``）。本层只认**单步、不带 Ctrl/Alt/Meta** 的键 —— 和弦与
组合键属于快捷键系统（``[viewer]`` / ``[shortcuts]``），配了会被跳过并告警。

三个细节：

* 导航键归**控件层**（见 :mod:`albuswall.ui.keymap.qt_binder` 第 4 条：方向键
  / Home / End / PgUp / PgDn / Esc 永不进全局键位表），所以由本页处理；
  ``v/e/i/f/x/t/q`` 这些字母键**会**先过应用级键位系统 —— 用户给它们绑了
  命令时以绑定为准（与 ``h/j/k/l`` 同一条规矩）。
* 焦点落在**会吞键的子控件**上时（缩略图条是 ``QListView``，方向键会被它自己
  吃掉且不改大图），:meth:`Detail.eventFilter` 抢在它之前接住这些键 —— 见
  :meth:`Detail._capture_mode`。
* 文本输入（标签输入框）里的字母照常是**打字**：``v`` / ``e`` / ``f`` 写进
  输入框，不触发命令；``Esc`` 退出输入（焦点回大图），方向键立刻恢复翻页 ——
  vim 的「先出插入模式」。回车提交标签后焦点同样回大图。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QModelIndex,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from albuswall.log import getLogger

from ..keymap.navigation import NavContext, action, context, table
from ..model import NavigationModel
from ..state import StateMachine
from ..model.roles import MetadataRole, NavigationRole
from ..utils import set_widget_state
from ..widgets import MediaViewer

from .album_picker import AlbumPickerPopup
from .detail_status_bar import DetailState, DetailStatusBar
from .overlay_page import OverlayPage
from .panel import InformationPanel
from .tagbar import TagBar

__all__ = ["Detail"]

#: 界面层的日志。默认**不出声**（``log_config.ini`` 里 ``albuswall.ui`` 跟着
#: root 的 WARNING 走）；排查「按键为什么没反应」时把 ``[log] level`` 设成
#: ``TRACE`` 就能看到这一页逐键的决策过程。
logger = getLogger(__name__)

#: 底部导航缩略图的边长（与网格间距一起决定导航条高度）。
THUMB_SIZE = QSize(80, 80)

#: 导航条承载 chip 标识的 role。
#: 单一来源在 ``albuswall.ui.model.roles.NavigationRole``，这里只是别名。
NAV_ID_ROLE = int(NavigationRole.Id)

#: 信息面板模型里「显示名 / 显示值」两个 role（整理态速览用）。
#: 单一来源在 ``albuswall.ui.model.roles.MetadataRole``，这里只是别名。
METADATA_KEY_ROLE = int(MetadataRole.Key)
METADATA_VALUE_ROLE = int(MetadataRole.Value)

#: 整理态速览最多取几行（一行放不下更多，多了反而看不出重点）。
SUMMARY_ROWS = 4

#: 详情页键层的**默认**键位：动作标识 → 键位文本（PortableText，可多个）。
#:
#: 动作名就是配置项名（``[detail]`` 段，见
#: :data:`albuswall.configue.bootstrap.DETAIL_KEY_DEFAULTS`），外部可以用
#: :meth:`Detail.set_key_bindings` 整表替换 —— 视图只认「动作 → 一组键」，
#: 具体键是什么由配置说了算。
#:
#: 三条约定：
#:
#: * 翻页键（``previous`` / ``next`` / ``first`` / ``last``）归控件层（见
#:   :mod:`albuswall.ui.keymap.qt_binder` 第 4 条：方向键 / Home / End / PgUp /
#:   PgDn / Esc 永不进全局键位表）；
#: * ``g`` 与 ``G`` 是同一颗键的两种按法（``G`` 键不带 Shift = 小写 g），所以
#:   默认值里分别写成 ``G`` 与 ``Shift+G``；
#: * 带 ``Ctrl`` / ``Alt`` / ``Meta`` 的键**不属于**这一层（它们归快捷键系统），
#:   配了也会被跳过并记一条 warning。
DEFAULT_KEY_BINDINGS: dict[str, tuple[str, ...]] = {
    "previous": ("Left", "Up", "PgUp", "H", "K"),
    "next": ("Right", "Down", "PgDown", "L", "J"),
    "first": ("Home", "G"),
    "last": ("End", "Shift+G"),
    "zoom_in": ("+", "="),
    "zoom_out": ("-",),
    "zoom_fit": ("0",),
    "organize": ("V",),
    "edit": ("E",),
    "information": ("I",),
    "favorite": ("F",),
    "trash": ("X",),
    "tag_input": ("T",),
    "album": ("A",),
    "close": ("Q",),
}

#: 编辑态的字母键 → :data:`~albuswall.ui.window.detail_status_bar.EDIT_ACTIONS`
#: 里的动作标识（``cancel`` 由 ``Esc`` 承担，这里不重复）。
DEFAULT_EDIT_ACTION_BINDINGS: dict[str, tuple[str, ...]] = {
    "crop": ("C",),
    "rotate": ("R",),
    "adjust": ("A",),
    "filter": ("F",),
    "save": ("S",),
}

#: 翻页动作：这几个走「翻一张」而不是「发一个命令」。
NAVIGATION_ACTIONS: frozenset[str] = frozenset(
    {"previous", "next", "first", "last"})

#: 内置键层认得的全部动作（``[detail]`` 段的合法键名）。
KEY_ACTION_NAMES: tuple[str, ...] = (
    *DEFAULT_KEY_BINDINGS, *DEFAULT_EDIT_ACTION_BINDINGS)

#: 匹配时只看 Shift：Ctrl / Alt / Meta 的组合在 :meth:`Detail._handle_key`
#: 开头就放行给快捷键系统了。
_SHIFT = Qt.KeyboardModifier.ShiftModifier

#: 键位文本 → ``(键码, 是否带 Shift)``；解析不了 / 多步和弦 / 带 Ctrl 等 → ``None``。
def _key_code(text: str) -> tuple[int, bool] | None:
    """一条键位文本 → 本层能匹配的 ``(键码, 是否 Shift)``。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    sequence = QKeySequence.fromString(
        raw, QKeySequence.SequenceFormat.PortableText)
    if sequence.isEmpty() or sequence.count() != 1:
        return None                      # 多步和弦这一层不接（没有攒状态）
    combination = sequence[0]
    modifiers = combination.keyboardModifiers()
    if modifiers & ~_SHIFT:
        return None                      # 带 Ctrl / Alt / Meta：归快捷键系统
    return int(combination.key()), bool(modifiers & _SHIFT)

#: 导航键生效时忽略的修饰键：带了它们就是「别人的键」（快捷键 / 系统手势）。
#: 注意 ``_key_code`` 里已经拒掉了这类绑定，这条是给**运行时按键**兜底的。
_NAVIGATION_IGNORED_MODIFIERS = (
        Qt.KeyboardModifier.ControlModifier
        | Qt.KeyboardModifier.AltModifier
        | Qt.KeyboardModifier.MetaModifier
)


class Detail(OverlayPage):
    """照片详情页容器（磨砂底 + 全宽关闭条，见 :class:`OverlayPage`）。

    内容区是一张铺满的图 + 贴底的叠加层（标签栏 / 缩略图条 / 按钮排 / 状态行）。
    """

    CLOSE_OBJECT_NAME = "DetailCloseButton"

    # ---- 对外信号：只声明“被操作了”，不含业务 ----
    asset_navigate_requested = Signal(str)    # 参数：导航项标识
    favorite_toggle_requested = Signal(bool)  # payload: 期望的新收藏状态
    trash_requested = Signal()
    recover_requested = Signal()
    multiple_choice_requested = Signal()
    edit_requested = Signal()
    #: 相册选择浮层要弹出了（外部在这时推进相册列表，见 set_album_choices）。
    album_picker_open_requested = Signal()
    #: 要把当前资产的相册归属改成这一组（载荷：``list[str]``，勾中的全部标识）。
    #: 空列表 = 从所有相册里移出；差量由 presenter 算，视图只报"想要的结果"。
    album_membership_requested = Signal(list)
    #: 状态变了（载荷：``"browse"`` / ``"edit"`` / ``"organize"``）。
    state_changed = Signal(str)
    #: 编辑态占位按钮被点（载荷：动作标识，见 ``EDIT_ACTIONS``）。
    edit_action_requested = Signal(str)
    #: 导航位置变了（载荷：``(当前行, 总数)``，行号为 0 基、``-1`` = 未知）。
    navigation_position_changed = Signal(int, int)
    #: 视频播放失败（解码器不认这个文件 / 文件坏了）。presenter 据此退回去
    #: 显示抽出来的那一帧 —— 本页不决定"播不了怎么办"，只报事实。
    playback_failed = Signal(str)

    # ---- 子控件声明（类型注解） ----
    main_layout: QVBoxLayout
    close_button: QPushButton
    media_viewer: MediaViewer

    overlay: QWidget
    content_layout: QGridLayout
    item_line_viewer: QListView
    operation_container_widget: QWidget
    operation_container_layout: QHBoxLayout

    multiple_choice_button: QPushButton
    album_button: QPushButton
    favourite_button: QPushButton
    information_button: QPushButton
    edit_button: QPushButton
    trash_button: QPushButton

    album_picker: AlbumPickerPopup
    panel: InformationPanel
    tag_bar: TagBar
    status_bar: DetailStatusBar

    preview_hint: QLabel

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent=parent)

        # 当前资产是否已软删；决定 trash 按钮语义为 删除 / 恢复
        self._is_deleted: bool = False

        # 当前状态（浏览 / 编辑 / 整理）；第一次 set_state 时才算真正应用过，
        # 避免构造期因为「值没变」而跳过可见性设置。
        # 状态机负责「允许去哪 + dump 日志」，本页仍是状态的唯一持有者。
        self._mode_machine = StateMachine(
            "detail.mode",
            tuple(state.value for state in DetailState),
            initial=DetailState.BROWSE.value,
        )
        self._state: DetailState = DetailState.BROWSE
        self._state_applied: bool = False

        # 状态栏浏览页显示的文件名：``None`` = 从元信息里推导（见
        # _sync_status_metadata），``""`` = 明确清空。
        self._status_file_name: str | None = None

        # 导航：当前是哪一张（标识）+ 到头 / 到尾是否环绕。
        self._nav_current_id: str | None = None
        self._nav_wrap: bool = False

        # 快速预览模式：隐藏 HUD，只在底部留一条提示
        self._preview_mode: bool = False
        self._hud_visible_before_preview: tuple[bool, bool] = (True, True)
        # 进入预览前的焦点落点（只在焦点落本页子树内时记忆）
        self._focus_before_preview: QWidget | None = None
        # 进入预览前信息面板是否显示（退出预览时还原）
        self._panel_visible_before_preview: bool = False

        # 当前资产所属的相册名（整理态那个「相册」按钮的文案来源）
        self._album_names: list[str] = []

        # 只显示图标的动作按钮：文案改放 tooltip（图标不参与翻译）
        self._icon_only: set[QPushButton] = set()

        # 本页自己也能拿焦点（默认 NoFocus）：浮层切到这一页时
        # ``PassthroughStack`` 会 ``setFocus`` 当前页，焦点落在这里最保险 ——
        # 否则一旦「焦点为空」，按键就落到窗口上，方向键 / 命令键整片失效。
        # 具体看图仍然由 presenter 把焦点交给 ``media_viewer``。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        #: vim 键层：``(键码, 是否 Shift) → 动作``。先装内置默认，外部
        #: （presenter 读 ``[detail]``）可以在 :meth:`set_key_bindings` 里整表替换。
        self._keys: dict[tuple[int, bool], str] = {}
        self._edit_keys: dict[tuple[int, bool], str] = {}
        self._binding_texts: dict[str, tuple[str, ...]] = {}
        self._edit_binding_texts: dict[str, tuple[str, ...]] = {}
        self.set_key_bindings(None)

        self._setup_ui()
        # 缩放比例直接喂状态栏（浏览态右侧那个百分比）
        self.media_viewer.zoom_changed.connect(self.status_bar.set_zoom)
        self.status_bar.set_zoom(self.media_viewer.effective_scale)
        self.retranslate_ui()
        # 默认浏览态：HUD 收起，只留底部一条状态线。
        self.set_state(self._state)

    # ------------------------------------------------------------------ #
    # 布局
    # ------------------------------------------------------------------ #
    def _setup_ui(self) -> None:
        # ---------- 框：磨砂底 + 全宽关闭条（基类给的，见 OverlayPage）----------
        # ---------- 内容区：图片铺满 + 底部叠加层 ----------
        content = QWidget(self.body)
        self.body_layout.addWidget(content, 1)

        self.content_layout = QGridLayout(content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)

        self.media_viewer = MediaViewer(content)
        # 主题样式表按名字命中它（``#DetailMediaViewer``：**透明底**，见 qss
        # §1.12）。名字由宿主给：控件本身是通用的，不该在 widget 里写死页面的名字。
        self.media_viewer.setObjectName("DetailMediaViewer")
        # 视频解不开 → 转给 presenter（它有一条"退回去显示静帧"的路）
        self.media_viewer.playback_failed.connect(self.playback_failed)
        # 预览模式的空格 / 回车出口（见 eventFilter）
        self.media_viewer.installEventFilter(self)
        self.content_layout.addWidget(self.media_viewer, 0, 0)

        self.overlay = QWidget(content)
        self.overlay.setObjectName("DetailOverlay")

        overlay_layout = QVBoxLayout(self.overlay)
        # 底部留 0：状态栏要贴着窗口下沿（vim statusline 的位置），
        # 上面那几块（导航条 / 标签栏 / 按钮排）自己不带外边距。
        overlay_layout.setContentsMargins(12, 12, 12, 0)
        overlay_layout.setSpacing(8)

        # 导航栏（横向缩略图）
        self.item_line_viewer = QListView(self.overlay)
        self.item_line_viewer.setFlow(QListView.Flow.LeftToRight)
        self.item_line_viewer.setWrapping(False)
        self.item_line_viewer.setUniformItemSizes(True)
        self.item_line_viewer.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.item_line_viewer.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.item_line_viewer.setIconSize(THUMB_SIZE)
        self.item_line_viewer.setGridSize(THUMB_SIZE)
        self.item_line_viewer.setSpacing(4)
        self.item_line_viewer.setFixedHeight(THUMB_SIZE.height() + 24)
        self.item_line_viewer.setResizeMode(QListView.ResizeMode.Adjust)
        self.item_line_viewer.setSelectionMode(
            QListView.SelectionMode.SingleSelection)

        # 导航数据：标识 + 缩略图，不认识任何业务模型
        self._nav_model = NavigationModel(
            icon_size=THUMB_SIZE, parent=self)
        self.item_line_viewer.setModel(self._nav_model)
        self.item_line_viewer.clicked.connect(self._on_nav_item_clicked)
        # 键盘：方向键移动 + Enter/Return 激活（与点击同一条出口）
        self.item_line_viewer.activated.connect(self._on_nav_item_clicked)

        # 标签栏
        self.tag_bar = TagBar(self)

        # vim 键层：这两个视图会自己吞方向键 / 字母，抢在它们之前接
        # （见 _capture_mode 与 eventFilter）。
        for widget in (self.item_line_viewer, self.tag_bar.tags_view):
            widget.installEventFilter(self)
        # 打完标签回车 = 提交 + 把焦点还给大图。否则焦点留在输入框里，方向键
        # 变成移动光标，看起来就是「翻页失灵」（TagBar 自己的 returnPressed
        # 先跑，所以输入框内容照常提交）。
        self.tag_bar.tag_line_edit.returnPressed.connect(
            self._focus_media_viewer)

        # 操作按钮（文案由 retranslate_ui() 统一填）
        self.multiple_choice_button = QPushButton("", self.overlay)
        self.album_button = QPushButton("", self.overlay)
        self.favourite_button = QPushButton("", self.overlay)
        self.information_button = QPushButton("", self.overlay)
        self.edit_button = QPushButton("", self.overlay)
        self.trash_button = QPushButton("", self.overlay)

        self.operation_container_widget = QWidget(self.overlay)
        self.operation_container_layout = QHBoxLayout(
            self.operation_container_widget)
        self.operation_container_layout.setContentsMargins(0, 0, 0, 0)
        self.operation_container_layout.setSpacing(8)
        self.operation_container_layout.addWidget(self.album_button)
        self.operation_container_layout.addWidget(self.favourite_button)
        self.operation_container_layout.addWidget(self.information_button)
        self.operation_container_layout.addWidget(self.edit_button)

        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 0, 0, 0)
        bottom_bar.setSpacing(8)
        bottom_bar.addWidget(self.multiple_choice_button)
        bottom_bar.addStretch(1)
        bottom_bar.addWidget(self.operation_container_widget)
        bottom_bar.addStretch(1)
        bottom_bar.addWidget(self.trash_button)

        # 底部状态栏（vim 风格一行）：按状态换中间那页组件
        self.status_bar = DetailStatusBar(self.overlay)
        self.status_bar.state_cycle_requested.connect(self.cycle_state)
        self.status_bar.favorite_toggle_requested.connect(
            self._on_status_favorite)
        self.status_bar.information_toggle_requested.connect(
            self._on_status_information)
        self.status_bar.edit_action_requested.connect(
            self.edit_action_requested.emit)
        # 浏览态的「‹ / ›」：状态栏只发意图，翻页归本页（同一个导航接口）
        self.status_bar.navigate_previous_requested.connect(
            self.navigate_previous)
        self.status_bar.navigate_next_requested.connect(self.navigate_next)

        overlay_layout.addWidget(self.tag_bar)
        overlay_layout.addWidget(self.item_line_viewer)
        overlay_layout.addLayout(bottom_bar)
        overlay_layout.addWidget(self.status_bar)

        self.content_layout.addWidget(
            self.overlay, 0, 0, Qt.AlignmentFlag.AlignBottom)

        # 收藏按钮做成 checkable，外部只负责 setChecked
        self.favourite_button.setCheckable(True)
        self.information_button.setCheckable(True)

        # ---- 内部连线：视图只声明「被点了」，不含业务 ----
        self.favourite_button.clicked[bool].connect(
            self.favorite_toggle_requested.emit)
        self.trash_button.clicked.connect(self._on_trash_clicked)
        self.multiple_choice_button.clicked.connect(
            self.multiple_choice_requested.emit)
        self.edit_button.clicked.connect(self.edit_requested.emit)
        self.information_button.toggled.connect(self._on_information_toggled)

        # 相册选择浮层：只在整理态用（「这张图放进哪些相册」）
        self.album_picker = AlbumPickerPopup(self.overlay)
        self.album_picker.albums_confirmed.connect(
            self.album_membership_requested.emit)
        self.album_button.clicked.connect(self.open_album_picker)

        # 信息面板：覆盖整个详情页，不参与主布局
        self.panel = InformationPanel(self)
        self.panel.setVisible(False)
        self.panel.setGeometry(self.rect())
        self.panel.close_requested.connect(
            lambda: self.information_button.setChecked(False))
        # 面板可见期间把 Tab 关在面板内（见 eventFilter）：Qt 的 Tab 只认焦点链，
        # 面板兄弟层（标题栏 / 内容层）仍然可聚焦，必须自己拦。
        for widget in (self.panel.close_button, self.panel.view):
            widget.installEventFilter(self)

        # 快速预览模式的底部提示（不进 layout、不抢焦点）
        self.preview_hint = QLabel("", self)
        self.preview_hint.setObjectName("DetailPreviewHint")
        self.preview_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_hint.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.preview_hint.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.preview_hint.hide()
        self._preview_hint_timer = QTimer(self)
        self._preview_hint_timer.setSingleShot(True)
        self._preview_hint_timer.setInterval(4000)
        self._preview_hint_timer.timeout.connect(self.preview_hint.hide)

    # ------------------------------------------------------------------ #
    # 图片
    # ------------------------------------------------------------------ #
    def clear_image(self) -> None:
        """清空大图（同时撤掉无图占位）。"""
        self.media_viewer.clear()

    def set_image(self, pixmap: QPixmap | None) -> None:
        """显示一张图片；``None`` 表示清空（并撤掉占位）。"""
        self.media_viewer.set_pixmap(pixmap)

    def set_media_placeholder(self, kind: str, detail: str = "") -> None:
        """显示"这类资产没有预览"的占位。

        口径来自 ``MediaTypeService``（大类型字符串 + MIME），本视图自己
        不判断格式：presenter 决定"这条资产不能预览"，这里只负责画出来。
        视频 / 音频 / 文档 / 认不出的格式，以及解不开的图片格式都走它。
        """
        self.media_viewer.clear()
        self.media_viewer.set_placeholder(kind, detail)

    def set_media_placeholder_style(self, style: Any | None) -> None:
        """装无图占位的外观（图标 + 文案模板）。

        由 presenter 从 ``[ui] unsupported_media_icon`` /
        ``[ui] unsupported_media_text`` 解析后推过来（
        :mod:`albuswall.ui.presenter.media_placeholder`）；详情页自己不读配置。
        这是**外观**，与"这条资产能不能预览"无关。
        """
        self.media_viewer.set_placeholder_style(style)

    def clear_media_placeholder(self) -> None:
        """撤掉无图占位（回到"正在加载 / 什么都没有"）。"""
        self.media_viewer.clear_placeholder()

    # ---- 视频播放（代理给 MediaViewer；本页不认识播放器） ----
    def play_video(self, path: str) -> bool:
        """开始播这个视频；环境没有 QtMultimedia 时返回 ``False``。

        返回 ``False`` 时调用方（presenter）会退回去显示抽出来的那一帧 ——
        页这一层不决定"播不了怎么办"，只报"有没有播上"。
        """
        return self.media_viewer.play_video(path)

    def stop_video(self) -> None:
        """停掉播放并松开文件（换资产 / 关页）。"""
        self.media_viewer.stop_video()

    def toggle_playback(self) -> bool:
        """播放 / 暂停切换；当前资产不是视频时返回 ``False``。"""
        return self.media_viewer.toggle_playback()

    def is_playing_video(self) -> bool:
        """当前是否在播视频（状态栏 / 测试用）。"""
        return self.media_viewer.is_playing()

    def media_placeholder(self) -> tuple[str, str] | None:
        """当前占位；``None`` 表示没有（供测试 / 诊断读取）。"""
        return self.media_viewer.placeholder()

    # ---- 缩放（快捷键 view.zoom_in / view.zoom_out / view.reset 的落点） ----
    def zoom_in(self) -> bool:
        """放大一档；返回视图是否真的变了。"""
        return self.media_viewer.zoom_in()

    def zoom_out(self) -> bool:
        """缩小一档；返回视图是否真的变了。"""
        return self.media_viewer.zoom_out()

    def reset_zoom(self) -> bool:
        """恢复「适应窗口」；返回视图是否真的变了。"""
        return self.media_viewer.zoom_fit()

    # ------------------------------------------------------------------ #
    # 导航：装载
    # ------------------------------------------------------------------ #
    def set_navigation_items(
            self,
            items: Iterable[tuple[str, QIcon | QPixmap | None]],
            *,
            current: str | None = None,
    ) -> None:
        """重建底部导航缩略图栏。

        :param items: ``(标识, 图标)`` 序列；图标可为 ``QIcon`` / ``QPixmap`` /
            ``None``（占位）。标识只用于回传信号，本组件不解释它。
        :param current: 需要选中的标识；找不到时保持不动。

        重建会清掉缩略图（模型条目是新的），所以「只是换一张、序列没变」的
        场景请用 :meth:`set_navigation_current`，不要整表重推。
        """
        model = self._nav_model
        if hasattr(model, "set_items"):
            model.set_items(items)
        if current is None or not self.set_navigation_current(current):
            # 没指定 / 指定的那张已经不在新序列里：回到「不知道是哪张」，
            # 免得留着一个指向旧列表的标识。
            self.set_navigation_current(None, scroll=False)

    def set_navigation_model(self, model) -> None:
        """直接注入导航条模型（通常是 :class:`NavigationModel`）。

        注入后 :meth:`set_navigation_items` 会转调模型的 ``set_items``，
        懒加载（``set_lazy_provider``）这类能力也随之可用。
        """
        self._nav_model = model
        self.item_line_viewer.setModel(model)
        self._sync_status_navigation()

    def navigation_model(self):
        """当前导航条模型。"""
        return self._nav_model

    def clear_navigation(self) -> None:
        """清空底部导航栏（模型没有 ``set_items`` 时退回 ``clear``）。"""
        model = self._nav_model
        if hasattr(model, "set_items"):
            model.set_items([])
        elif hasattr(model, "clear"):
            model.clear()
        self.set_navigation_current(None)

    # ------------------------------------------------------------------ #
    # 导航：查询（对外接口）
    # ------------------------------------------------------------------ #
    def navigation_count(self) -> int:
        """导航条里一共几张（没有导航条时 ``0``）。"""
        model = self._nav_model
        try:
            return max(0, int(model.rowCount()))
        except (AttributeError, RuntimeError):  # 模型已销毁 / 不是 item model
            return 0

    def is_navigation_empty(self) -> bool:
        """有没有可翻的（``navigation_count() == 0`` 的语义别名）。"""
        return self.navigation_count() == 0

    def current_navigation_index(self) -> int:
        """当前是第几行（0 基）；不知道是哪张时返回 ``-1``。"""
        nav_id = self._nav_current_id
        if nav_id is None:
            return -1
        return self.navigation_index_of(nav_id)

    def current_navigation_id(self) -> str:
        """当前这张的标识；不知道时返回空串。"""
        nav_id = self._nav_current_id
        return "" if nav_id is None else str(nav_id)

    def navigation_id_at(self, row: int) -> str:
        """某行的标识；越界 / 没有标识时返回空串。"""
        row = int(row)
        if row < 0 or row >= self.navigation_count():
            return ""
        try:
            return str(self._nav_id_of_row(row) or "")
        except (AttributeError, RuntimeError):
            return ""

    def navigation_index_of(self, nav_id) -> int:
        """标识对应的行号；找不到（或没有导航条）返回 ``-1``。"""
        if nav_id is None:
            return -1
        return self._nav_row_of(str(nav_id))

    @property
    def navigation_wraps(self) -> bool:
        """翻到头 / 尾时是否环绕（见 :meth:`set_navigation_wrap`）。"""
        return self._nav_wrap

    def set_navigation_wrap(self, wrap: bool = True) -> bool:
        """设置是否环绕翻页；返回值就是设置后的状态。"""
        self._nav_wrap = bool(wrap)
        self._sync_status_navigation()
        return self._nav_wrap

    # ------------------------------------------------------------------ #
    # 导航：动作（对外接口，真的翻动了才返回 True）
    # ------------------------------------------------------------------ #
    def navigate_next(self) -> bool:
        """翻到下一张（到头时按环绕设置决定是否回到第一张）。"""
        return self.navigate_by(1)

    def navigate_previous(self) -> bool:
        """翻到上一张（到尾时按环绕设置决定是否跳到最后一张）。"""
        return self.navigate_by(-1)

    def navigate_by(self, offset: int) -> bool:
        """往后（正）/ 往前（负）翻 ``offset`` 张；返回是否真的翻动了。"""
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            return False
        total = self.navigation_count()
        if total <= 0 or offset == 0:
            return False

        current = self.current_navigation_index()
        if current < 0:
            # 还不知道在哪张：往后翻从第一张开始，往前翻从最后一张开始。
            target = 0 if offset > 0 else total - 1
            return self.navigate_to_index(target)

        target = current + offset
        if self._nav_wrap:
            target %= total
        elif target < 0 or target >= total:
            return False
        return self.navigate_to_index(target)

    def navigate_first(self) -> bool:
        """翻到第一张。"""
        return self.navigate_to_index(0)

    def navigate_last(self) -> bool:
        """翻到最后一张。"""
        return self.navigate_to_index(max(0, self.navigation_count() - 1))

    def navigate_to_index(self, row: int) -> bool:
        """翻到第 ``row`` 行（0 基）；返回是否真的翻动了。"""
        try:
            row = int(row)
        except (TypeError, ValueError):
            return False
        if row < 0 or row >= self.navigation_count():
            return False
        nav_id = self.navigation_id_at(row)
        if not nav_id or nav_id == self._nav_current_id:
            return False
        self.set_navigation_current(nav_id, emit=True)
        return True

    def set_navigation_current(
            self,
            nav_id: str | None,
            *,
            scroll: bool = True,
            emit: bool = False,
    ) -> bool:
        """把「当前是哪张」同步到导航条与状态栏。

        :param nav_id: 标识；``None`` = 没有当前项（清空高亮）。
        :param scroll: 是否把导航条滚到中间（外部批量同步时可以关掉）。
        :param emit: 是否顺带发 ``asset_navigate_requested``（外部**要求**翻到
            这一张时用；presenter 只是同步自己的状态时留 ``False``）。
        :returns: 该标识确实存在于导航条里（或 `nav_id` 为 ``None``）。
        """
        target = None if nav_id is None else str(nav_id)
        if target is not None and self.navigation_index_of(target) < 0:
            return False
        self._nav_current_id = target
        if scroll:
            if target is None:
                self.item_line_viewer.clearSelection()
            else:
                self._select_navigation(target)
        self._sync_status_navigation()
        if emit and target is not None:
            self.asset_navigate_requested.emit(target)
        return True

    # ------------------------------------------------------------------ #
    # 导航：内部
    # ------------------------------------------------------------------ #
    def _select_navigation(self, current: str | None) -> None:
        """把 ``current`` 对应的行设为当前项并滚到中间。"""
        row = self._nav_row_of(current) if current is not None else -1
        if row < 0:
            return

        index = self._nav_model.index(row, 0)
        self.item_line_viewer.setCurrentIndex(index)
        # setCurrentIndex 不改选择：键盘方向键要从当前图继续，且要有可见高亮
        selection = self.item_line_viewer.selectionModel()
        if selection is not None:
            selection.select(
                index,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        self.item_line_viewer.scrollTo(
            index, QListView.ScrollHint.PositionAtCenter)

    def _nav_id_of_row(self, row: int) -> str:
        """模型某行的标识（优先 ``id_at``，否则读 role）。"""
        model = self._nav_model
        getter = getattr(model, "id_at", None)
        if callable(getter):
            return str(getter(row) or "")
        data = model.index(int(row), 0).data(NAV_ID_ROLE)
        return "" if data is None else str(data)

    def _nav_row_of(self, nav_id: str) -> int:
        """标识对应的行号；找不到返回 ``-1``。"""
        model = self._nav_model
        try:
            row_of = getattr(model, "row_of", None)
            if callable(row_of):
                return int(row_of(nav_id))
            target = str(nav_id)
            for row in range(self.navigation_count()):
                if self._nav_id_of_row(row) == target:
                    return row
        except (AttributeError, RuntimeError):
            return -1
        return -1

    def _sync_status_navigation(self) -> None:
        """把「第几张 / 共几张 / 是否环绕」推进状态栏并广播。"""
        index = self.current_navigation_index()
        total = self.navigation_count()
        self.status_bar.set_navigation_state(
            index, total, wrap=self._nav_wrap)
        self.navigation_position_changed.emit(index, total)

    def _on_nav_item_clicked(self, index: QModelIndex) -> None:
        nav_id = index.data(NAV_ID_ROLE) if index.isValid() else None
        if nav_id is not None:
            self.set_navigation_current(str(nav_id), emit=True)

    # ------------------------------------------------------------------ #
    # 数据接口（直接接收模型）
    # ------------------------------------------------------------------ #
    def set_metadata(self, metadata) -> None:
        """装载信息面板的键值数据（``Mapping`` / dataclass / DTO 均可）。

        状态栏的两处展示也从这份**显示数据**里取（不解释字段语义）：
        浏览态的文件名取第一行有值的字段，整理态的速览取前
        :data:`SUMMARY_ROWS` 行「显示名: 显示值」。
        """
        self.panel.set_metadata(metadata)
        self._sync_status_metadata()

    def set_metadata_model(self, model, delegate=None) -> None:
        """直接注入信息面板的键值行模型。"""
        self.panel.set_model(model, delegate)

    def set_tag_models(self, chip_model=None, tree_model=None) -> None:
        """直接注入标签栏的 chip 模型与标签树模型。"""
        self.tag_bar.bind_models(chip_model, tree_model)

    # ------------------------------------------------------------------ #
    # 键盘：vim 键层（控件层拥有，不进全局键位表）
    # ------------------------------------------------------------------ #
    def keyPressEvent(self, event):  # noqa: N802 - Qt 命名
        """把按键交给 :meth:`Detail._handle_key`；没认领的照旧冒泡给父控件。"""
        handled = self._handle_key(event)
        logger.trace(
            "detail: key %r (0x%x, mods=%#x) handled=%s state=%s",
            event.text(), int(event.key()), event.modifiers().value,
            handled, self._state.value)
        if handled:
            event.accept()
            return
        super().keyPressEvent(event)

    def _handle_key(self, event, *, navigation: bool = True) -> bool:
        """处理一次 ``KeyPress``；返回是否消费掉（消费 = 不再往上冒泡）。

        :param navigation: 是否连翻页键一起接。保留这个开关只是为了少数「方向键
            属于控件自己」的场合；目前详情页里的视图都走翻页（翻页优先）。

        带 Ctrl / Alt / Meta 的组合一律放行（属于快捷键系统）。翻到尽头时
        （未开环绕）照样吃掉按键：这一层认领了这组键，不该让它再冒泡给下面
        的控件（浮层打开时后面是内容网格）。信息面板铺满整页期间例外 ——
        画面被面板盖住，除 ``Esc`` / ``i``（都只关面板）以外的键都交还给面板。
        """
        if event.modifiers() & _NAVIGATION_IGNORED_MODIFIERS:
            logger.trace(
                "detail: key %r released to the shortcut system (modifiers)",
                event.text())
            return False
        key = int(event.key())
        shifted = bool(event.modifiers() & _SHIFT)

        # ① Esc 的层级：标签输入（退出输入）→ 面板 → 模式 → 关页。
        # 浏览态里直接关页，而不是把 Esc 让给 Window 的两级 Esc：让出去的话
        # 第一步只是 clearFocus，焦点一空按键就落到窗口上，本页的方向键与
        # 命令键会整片失效 —— 对「全键盘操作」是致命的。关页仍走同一条出口
        # （close_requested），与关闭按钮 / Ctrl+W 的结果一致。
        if key == int(Qt.Key.Key_Escape):
            return self.handle_escape()

        # 面板铺满期间不翻页、不切态：画面被盖住，键归面板。只有两个例外 ——
        # ``Esc``（上面已处理）和再按一次的「信息面板」键（面板自己的开关）。
        if not self.panel.isHidden():
            if self._lookup(self._keys, key, shifted) != "information":
                logger.trace(
                    "detail: key %r yielded to the information panel",
                    event.text())
                return False
            return self._run_command("information")

        # ② 编辑态的字母键优先于通用命令：那里 ``f`` 是 filter，不是收藏。
        if self._state is DetailState.EDIT:
            edit_action = self._lookup(self._edit_keys, key, shifted)
            if edit_action is not None:
                logger.trace("detail: edit action %s", edit_action)
                self.edit_action_requested.emit(edit_action)
                return True

        # ③ 命令键 / 翻页键（同一张表，按动作名分流）
        action = self._lookup(self._keys, key, shifted)
        if action is None:
            return False
        if action in NAVIGATION_ACTIONS:
            if not navigation:
                return False
            return self._run_navigation(action)
        return self._run_command(action)

    def _run_command(self, command: str) -> bool:
        """执行一个命令键；返回是否真的做了事（没做事就把键放回去）。"""
        handler = {
            "organize": self.switch_to_organize,
            "edit": self.switch_to_edit,
            "information": self.toggle_information,
            "favorite": self.toggle_favorite,
            "trash": self.trash_or_recover,
            "tag_input": self.focus_tag_input,
            "album": self.open_album_picker,
            "close": self.close_page,
            "zoom_in": self.zoom_in,
            "zoom_out": self.zoom_out,
            "zoom_fit": self.reset_zoom,
        }.get(command)
        return False if handler is None else bool(handler())

    def switch_to_organize(self) -> bool:
        """``v``：切整理态（切态本身永远成功，值没变也不报错）。"""
        self.set_state(DetailState.ORGANIZE)
        return True

    def switch_to_edit(self) -> bool:
        """``e``：切编辑态。"""
        self.set_state(DetailState.EDIT)
        return True

    # ------------------------------------------------------------------ #
    # 操作入口（导航上下文）
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """详情页的操作入口：基线表 + 三套模式覆盖表。

        模式（:class:`DetailState`）是**这一页自己的状态**，窗口不读它；调度
        器只调本方法取「当前可用的动作表」。

        分层规则：

        * 基线表：关页 / Esc 层级 / 模式开关 / 翻页 / 缩放 / 收藏 / 删除 /
          相册浮层 / 标签输入 —— 三种模式都认得；
        * ``edit`` 覆盖表：``c r a f s`` 编辑动作，按**键位身份**覆盖基线
          （编辑态里 ``a`` 是 adjust、``f`` 是 filter，不再是 album / favorite）。
        """
        return context(
            "detail",
            baseline=table(
                action(
                    "detail.esc", ("Esc",),
                    handler=self.handle_escape,
                    description="Exit insert / close panel / leave mode / close page",
                    claim_navigation=True,
                ),
                action(
                    "detail.close", ("Q",),
                    handler=self.close_page,
                    description="Close the detail page",
                ),
                action(
                    "detail.organize", ("V",),
                    handler=self.switch_to_organize,
                    description="Switch to organize mode",
                ),
                action(
                    "detail.edit", ("E",),
                    handler=self.switch_to_edit,
                    description="Switch to edit mode",
                ),
                action(
                    "detail.information", ("I",),
                    handler=self.toggle_information,
                    description="Toggle the information panel",
                ),
                action(
                    "detail.favorite", ("F",),
                    handler=self.toggle_favorite,
                    description="Toggle favorite",
                ),
                action(
                    "detail.trash", ("X",),
                    handler=self.trash_or_recover,
                    description="Move to / restore from the trash",
                ),
                action(
                    "detail.album", ("A",),
                    handler=self.open_album_picker,
                    description="Move to an album",
                ),
                action(
                    "detail.tag_input", ("T",),
                    handler=self.focus_tag_input,
                    description="Focus the tag input",
                ),
                action(
                    "detail.previous",
                    ("Left", "Up", "PgUp", "H", "K"),
                    handler=self.navigate_previous,
                    description="Previous asset",
                    claim_navigation=True,
                ),
                action(
                    "detail.next",
                    ("Right", "Down", "PgDown", "L", "J"),
                    handler=self.navigate_next,
                    description="Next asset",
                    claim_navigation=True,
                ),
                action(
                    "detail.first", ("Home", "G"),
                    handler=self.navigate_first,
                    description="First asset",
                    claim_navigation=True,
                ),
                action(
                    "detail.last", ("End", "Shift+G"),
                    handler=self.navigate_last,
                    description="Last asset",
                    claim_navigation=True,
                ),
                action(
                    "detail.zoom_in", ("+", "="),
                    handler=self.zoom_in,
                    description="Zoom in",
                ),
                action(
                    "detail.zoom_out", ("-",),
                    handler=self.zoom_out,
                    description="Zoom out",
                ),
                action(
                    "detail.zoom_fit", ("0",),
                    handler=self.reset_zoom,
                    description="Fit the image",
                ),
                action(
                    "detail.play", ("P",),
                    handler=self.toggle_playback,
                    description="Play / pause the video",
                ),
            ),
            modes={
                "browse": table(),
                "organize": table(),
                "edit": table(
                    action(
                        "detail.edit.crop", ("C",),
                        handler=lambda: self.request_edit_action("crop"),
                        description="Crop",
                    ),
                    action(
                        "detail.edit.rotate", ("R",),
                        handler=lambda: self.request_edit_action("rotate"),
                        description="Rotate",
                    ),
                    action(
                        "detail.edit.adjust", ("A",),
                        handler=lambda: self.request_edit_action("adjust"),
                        description="Adjust",
                    ),
                    action(
                        "detail.edit.filter", ("F",),
                        handler=lambda: self.request_edit_action("filter"),
                        description="Filter",
                    ),
                    action(
                        "detail.edit.save", ("S",),
                        handler=lambda: self.request_edit_action("save"),
                        description="Save",
                    ),
                ),
            },
        )

    @property
    def navigation_mode(self) -> str:
        """当前模式名（与 :class:`DetailState` 的值一致，供调度器取模式表）。"""
        return self._mode_machine.current

    def dump_state(self) -> str:
        """一行状态摘要（模式机 + 面板 / 预览这类页内标志），供日志与排错。"""
        return (
            f"{self._mode_machine.dump()}; "
            f"panel={'visible' if not self.panel.isHidden() else 'hidden'}; "
            f"preview={self._preview_mode}")

    def handle_escape(self) -> bool:
        """Esc 的页面层级：标签输入 → 信息面板 → 模式 → 关页。

        浏览态里直接关页，而不是把 Esc 让给 Window 的两级 Esc：让出去的话
        第一步只是 clearFocus，焦点一空按键就落到窗口上，本页的方向键与
        命令键会整片失效 —— 对「全键盘操作」是致命的。关页仍走同一条出口
        （close_requested），与关闭按钮 / Ctrl+W 的结果一致。
        """
        if self.leave_tag_input():
            return True
        if not self.panel.isHidden():
            self.information_button.setChecked(False)   # 走统一路径收面板
            return True
        if self._state is not DetailState.BROWSE:
            self.set_state(DetailState.BROWSE)
            return True
        self.close_page()
        return True

    def request_edit_action(self, action_name: str) -> bool:
        """编辑态动作的出口：只发 ``edit_action_requested``（本页不认识功能）。"""
        self.edit_action_requested.emit(str(action_name))
        return True

    def toggle_information(self) -> bool:
        """``i``：开 / 关信息面板（复用按钮的 checked 状态，只有一条路径）。"""
        self.information_button.setChecked(
            not self.information_button.isChecked())
        return True

    def toggle_favorite(self) -> bool:
        """``f``：收藏开关 —— 与点 HUD 那个按钮同一条信号出口。"""
        self._on_status_favorite(not self.favourite_button.isChecked())
        return True

    def trash_or_recover(self) -> bool:
        """``x``：删除 / 恢复，语义随 :meth:`Detail.set_deleted_state`。"""
        self._on_trash_clicked()
        return True

    def focus_tag_input(self) -> bool:
        """``t``：把焦点交给标签输入框（整理态才有意义）。"""
        edit = getattr(self.tag_bar, "tag_line_edit", None)
        if edit is None or not edit.isVisibleTo(self):
            return False
        edit.setFocus(Qt.FocusReason.OtherFocusReason)
        edit.selectAll()
        return True

    def _focus_media_viewer(self) -> bool:
        """把焦点还给大图（翻页键的老窝）；返回是否真的交出去了。"""
        viewer = getattr(self, "media_viewer", None)
        if viewer is None or not viewer.isEnabled():
            return False
        viewer.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def leave_tag_input(self) -> bool:
        """焦点在标签输入框里时，``Esc`` 只退出「输入」，不切态也不关页。

        这就是 vim 的「先出插入模式」：打完标签按 ``Esc`` 回到看图，方向键立刻
        恢复翻页；再按一次 ``Esc`` 才继续往上退一层。
        """
        edit = getattr(self.tag_bar, "tag_line_edit", None)
        if edit is None:
            return False
        app = QApplication.instance()
        focused = app.focusWidget() if isinstance(app, QApplication) else None
        if focused is None or not (
                focused is edit or edit.isAncestorOf(focused)):
            return False
        edit.clearFocus()
        self._focus_media_viewer()
        return True

    def close_page(self) -> bool:
        """``q``：关掉详情页（与关闭按钮同一条出口）。"""
        logger.trace("detail: closing the page (q / Esc / close button)")
        self.close_requested.emit()
        return True

    def _run_navigation(self, action: str) -> bool:
        """翻一个方向（``previous`` / ``next`` / ``first`` / ``last``）。"""
        call = {
            "previous": self.navigate_previous,
            "next": self.navigate_next,
            "first": self.navigate_first,
            "last": self.navigate_last,
        }.get(action)
        if call is None:
            return False
        logger.trace(
            "detail: navigate %s position=%s/%s",
            action, self.current_navigation_index(),
            self.navigation_count())
        call()
        return True

    # ------------------------------------------------------------------ #
    # 键层：可配置（[detail] 段 / 外部注入）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _lookup(
            table: dict[tuple[int, bool], str],
            key: int,
            shifted: bool,
    ) -> str | None:
        """``(键码, Shift)`` → 动作；没有精确匹配时退回「不带 Shift」的那条。

        退回那一步是给 ``+`` / ``=`` 这类「Shift 与否看布局」的键兜底：
        ``Shift+=`` 报的是 ``+``，配 ``+`` 的动作照样该触发。
        """
        action = table.get((key, shifted))
        if action is None and shifted:
            action = table.get((key, False))
        return action

    @staticmethod
    def _compile_bindings(
            mapping: dict[str, tuple[str, ...]],
    ) -> dict[tuple[int, bool], str]:
        """``动作 → 键位文本`` → ``(键码, Shift) → 动作``（认不出的键丢掉并告警）。"""
        table: dict[tuple[int, bool], str] = {}
        for action, texts in mapping.items():
            for text in texts:
                code = _key_code(text)
                if code is None:
                    logger.warning(
                        "detail: %r is not usable in the page key layer "
                        "(single-step key without Ctrl/Alt/Meta required); "
                        "action %r keeps its other keys",
                        text, action)
                    continue
                table[code] = action
        return table

    def set_key_bindings(
            self,
            bindings: "Mapping[str, Iterable[str]] | None" = None,
    ) -> list[str]:
        """用外部给的键表替换内置键层；返回**没认出**的动作名。

        :param bindings: ``{动作名: 键位文本序列}``。动作名见
            :data:`KEY_ACTION_NAMES`（``previous`` / ``next`` / ``organize`` /
            ``crop`` …）。给了空序列 = **解绑这个动作**；没提到的动作保持
            内置默认。``None`` = 全部恢复默认。

        视图不读配置：``[detail]`` 由 presenter 读出来再推进来（见
        :mod:`albuswall.ui.presenter.viewer_presenter`）。认不出的动作名原样
        返回，调用方决定是告警还是忽略。
        """
        if bindings is None:
            navigation = dict(DEFAULT_KEY_BINDINGS)
            edit_actions = dict(DEFAULT_EDIT_ACTION_BINDINGS)
            unknown: list[str] = []
        else:
            navigation = dict(DEFAULT_KEY_BINDINGS)
            edit_actions = dict(DEFAULT_EDIT_ACTION_BINDINGS)
            unknown = []
            for action, texts in bindings.items():
                name = str(action)
                sequence = tuple(str(text) for text in (texts or ()))
                if name in DEFAULT_KEY_BINDINGS:
                    navigation[name] = sequence
                elif name in DEFAULT_EDIT_ACTION_BINDINGS:
                    edit_actions[name] = sequence
                else:
                    unknown.append(name)

        self._keys = self._compile_bindings(navigation)
        self._edit_keys = self._compile_bindings(edit_actions)
        #: 原样的键位文本（``key_bindings()`` 读它，不做反推，保证写回一致）
        self._binding_texts: dict[str, tuple[str, ...]] = {
            action: tuple(texts) for action, texts in navigation.items()}
        self._edit_binding_texts: dict[str, tuple[str, ...]] = {
            action: tuple(texts) for action, texts in edit_actions.items()}
        logger.trace(
            "detail: key layer rebuilt (%d key(s), %d edit key(s))",
            len(self._keys), len(self._edit_keys))
        return unknown

    def key_bindings(self) -> dict[str, tuple[str, ...]]:
        """当前生效的键表：``{动作名: 键位文本}``（含编辑态动作）。"""
        return {**self._binding_texts, **self._edit_binding_texts}

    def key_actions(self) -> list[str]:
        """键层认得的全部动作名（``[detail]`` 段的合法键名）。"""
        return list(KEY_ACTION_NAMES)

    # ------------------------------------------------------------------ #
    # 状态：浏览 / 编辑 / 整理
    # ------------------------------------------------------------------ #
    #
    # 状态只影响「这一页露出多少东西」，不碰数据、不调度任何服务：
    #
    # * **browse** —— 尽可能少的遮挡：导航条 / 标签栏 / 操作按钮全收起，
    #   底部只留一条状态线（第几张 / 文件名 / 缩放）；
    # * **edit** —— 编辑功能还没实现：HUD 同样收起，状态栏中间换成占位按钮，
    #   点了只发 ``edit_action_requested``；
    # * **organize** —— 快速看信息 + 标签 / 收藏等操作：HUD 全部展开
    #   （缩略图导航 + 标签栏 + 操作按钮），状态栏中间给速览与收藏 / 信息。
    #
    # 状态同时写进动态属性 ``state``（:func:`set_widget_state`），样式表可以
    # 按 ``QWidget#Detail[state="browse"]`` 这类选择器分别化妆。
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> DetailState:
        """当前状态（:class:`~albuswall.ui.window.detail_status_bar.DetailState`）。"""
        return self._state

    def set_state(self, state) -> DetailState:
        """切到 ``state``：同步状态栏、按状态收放 HUD、写 QSS 属性。

        :param state: :class:`DetailState` 成员，或它的值（``"browse"`` …，
            大小写不敏感）；无法识别时回退浏览态。
        :returns: 规范化后的状态。
        """
        state = DetailState.coerce(state)
        if self._state_applied and state is self._state:
            return state
        self._mode_machine.go(state.value)
        logger.trace("detail: %s", self.dump_state())
        self._state = state
        self._state_applied = True

        self.close_album_picker()
        self.status_bar.set_state(state)
        self._apply_state_visibility(state)
        set_widget_state(self, state)
        self.state_changed.emit(state.value)
        return state

    def cycle_state(self) -> DetailState:
        """切到下一个状态：浏览 → 编辑 → 整理 → 浏览。"""
        return self.set_state(self._state.next)

    def _apply_state_visibility(self, state: DetailState) -> None:
        """按状态收起 / 展开 HUD（固定组件集合，见上面的说明）。"""
        # 只有整理态需要这些重家伙：缩略图导航、标签栏、操作按钮排。
        hud_visible = state is DetailState.ORGANIZE
        for widget in (
                self.tag_bar,
                self.item_line_viewer,
                self.operation_container_widget,
                self.multiple_choice_button,
                self.trash_button,
        ):
            widget.setVisible(hud_visible)

    def set_status_file_name(self, name: str | None) -> None:
        """显式指定状态栏显示的文件名（``None`` = 回到从元信息推导）。

        视图自己只会从信息面板的显示数据里推一个「第一行有值的字段」；外部
        （presenter）知道 DTO 里哪个字段更像文件名时，可以用这个接口覆盖。
        """
        self._status_file_name = None if name is None else str(name)
        self._sync_status_metadata()

    def _sync_status_metadata(self) -> None:
        """从信息面板的显示数据里取两处状态栏展示（文件名 + 整理态速览）。"""
        model = self.panel.metadata_model()
        if model is None:
            self.status_bar.set_file_name(self._status_file_name or "")
            self.status_bar.set_summary("")
            return

        pairs: list[tuple[str, str]] = []
        for row in range(int(model.rowCount())):
            index = model.index(row, 0)
            key = index.data(METADATA_KEY_ROLE)
            value = index.data(METADATA_VALUE_ROLE)
            if key and value:
                pairs.append((str(key), str(value)))

        # 浏览态：外部给了就用外部的，否则取第一行有值的字段（默认字段规格里
        # 「标题」排在首位）。
        if self._status_file_name is not None:
            file_name = self._status_file_name
        else:
            file_name = pairs[0][1] if pairs else ""
        self.status_bar.set_file_name(file_name)
        # 整理态：`显示名: 显示值` 速览
        self.status_bar.set_summary(
            " · ".join(f"{key}: {value}" for key, value in pairs[:SUMMARY_ROWS]))

    def _on_status_favorite(self, checked: bool) -> None:
        """状态栏整理页的收藏按钮：先同步 HUD 按钮，再发同一个意图。"""
        blocked = self.favourite_button.blockSignals(True)
        try:
            self.favourite_button.setChecked(bool(checked))
        finally:
            self.favourite_button.blockSignals(blocked)
        self.favorite_toggle_requested.emit(bool(checked))

    def _on_status_information(self, checked: bool) -> None:
        """状态栏整理页的信息按钮：翻转 HUD 的信息按钮（面板由它统一驱动）。"""
        self.information_button.setChecked(bool(checked))

    # ------------------------------------------------------------------ #
    # 展示状态
    # ------------------------------------------------------------------ #
    def set_favorite_state(self, is_favorite: bool) -> None:
        """同步收藏按钮选中态（不触发 ``favorite_toggle_requested``）。

        状态栏整理页那个收藏按钮是同一份状态的第二个入口，一起同步。
        """
        blocked = self.favourite_button.blockSignals(True)
        try:
            self.favourite_button.setChecked(bool(is_favorite))
        finally:
            self.favourite_button.blockSignals(blocked)
        self.status_bar.set_favorite_state(is_favorite)

    # ------------------------------------------------------------------ #
    # 相册归属（整理态）
    # ------------------------------------------------------------------ #
    @property
    def album_names(self) -> list[str]:
        """当前资产所属相册的显示名（外部推进来；空列表 = 不知道 / 不在任何相册）。"""
        return list(self._album_names)

    @property
    def album_name(self) -> str:
        """**第一个**所属相册名（兼容旧的单相册口径；没有时是 ``""``）。"""
        return self._album_names[0] if self._album_names else ""

    def set_album_names(self, names: Iterable[str] | None) -> None:
        """设置「这张图在哪些相册里」（按钮文案 / tooltip / 对齐用）。

        成员关系是多对多的，所以按钮上放不下全部名字：显示第一个 +
        ``+N``（其余用 tooltip 展开）。``None`` / 空 = 不属于任何相册。
        """
        cleaned = [str(n) for n in (names or ()) if str(n or "").strip()]
        self._album_names = cleaned
        self._apply_button_text(self.album_button, self._album_button_text())
        self.album_button.setToolTip(
            self.tr("Albums: {name} — press a to change").format(
                name=" / ".join(cleaned) or "-"))

    def set_album_name(self, name: str | None) -> None:
        """单个相册名的兼容入口（等价于 ``set_album_names([name])``）。"""
        self.set_album_names([name] if name else [])

    def set_album_choices(
            self,
            albums: Iterable[tuple[str, str]],
            current: str | None = None,
            members: Iterable[str] | None = None,
    ) -> None:
        """给相册浮层灌数据：``albums`` 是 ``[(标识, 标题)]``。

        视图只做展示：``members`` 是这张图**已经属于**的相册（勾选集），
        ``current`` 只用来放当前行（当前所在相册），找不到就落到第一项。
        """
        items = list(albums)
        checked = list(members or ())
        logger.trace(
            "detail: album choices %d item(s), current=%r, members=%d",
            len(items), current, len(checked))
        self.album_picker.set_albums(items, current=current, members=checked)
        self.album_picker.select_first()

    def album_choices(self) -> list[tuple[str, str]]:
        """当前相册浮层里的 ``[(标识, 标题)]``。"""
        return self.album_picker.albums()

    def open_album_picker(self) -> bool:
        """``a`` / 点「相册」按钮：先要数据，再弹浮层；返回是否弹出。

        只有整理态才弹：浏览 / 编辑态 HUD 是收起的，浮层的锚点（「相册」按钮）
        不可见，弹出来只会飘在屏幕角落。
        """
        if self._state is not DetailState.ORGANIZE:
            return False
        logger.trace("detail: opening the album picker")
        self.album_picker_open_requested.emit()
        self.album_picker.select_first()
        if self.album_picker.is_empty():
            return False
        self.album_picker.show_for(self.album_button)
        return True

    def close_album_picker(self) -> None:
        """收起相册浮层（外面切状态 / 翻页时用）。"""
        self.album_picker.hide()

    def _album_button_text(self) -> str:
        label = self.tr("Album")
        names = self._album_names
        if not names:
            return label
        if len(names) == 1:
            return f"{label}: {names[0]}"
        return f"{label}: {names[0]} +{len(names) - 1}"

    def set_deleted_state(self, is_deleted: bool) -> None:
        """切换 trash 按钮语义：未删 → "trash"；已删 → "recover"。"""
        self._is_deleted = bool(is_deleted)
        self._apply_button_text(self.trash_button, self._trash_button_text())

    def _trash_button_text(self) -> str:
        return self.tr("Restore") if self._is_deleted else self.tr("Move to Trash")

    def _on_trash_clicked(self) -> None:
        """统一入口：按当前展示状态路由到 trash / recover 意图。"""
        if self._is_deleted:
            self.recover_requested.emit()
        else:
            self.trash_requested.emit()

    def show_information(self, visible: bool = True) -> None:
        """外部主动控制信息面板显隐。"""
        self.information_button.setChecked(bool(visible))

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """重新应用详情页所有按钮文案（含 trash 的双态文案）。"""
        super().retranslate_ui()
        self._apply_button_text(self.multiple_choice_button, self.tr("Select"))
        self._apply_button_text(self.album_button, self._album_button_text())
        self._apply_button_text(self.favourite_button, self.tr("Favorite"))
        self._apply_button_text(self.information_button, self.tr("Info"))
        self._apply_button_text(self.edit_button, self.tr("Edit"))
        self._apply_button_text(self.trash_button, self._trash_button_text())
        self.preview_hint.setText(self._preview_hint_text())

    def set_action_icon(self, button: QPushButton, icon: QIcon | str | None) -> None:
        """给动作按钮装图标（``None`` = 回到纯文字模式）。

        装了图标的按钮进入「只有图标」模式：文字清空、文案转 tooltip ——
        48px 的圆形按钮放不下「多选 / 收藏 / 信息」这类中文标签。
        """
        if icon is None or str(icon) == "":
            self._icon_only.discard(button)
            button.setIcon(QIcon())
            button.setToolTip("")
            self.retranslate_ui()
            return
        label = button.toolTip() or button.text()
        self._icon_only.add(button)
        button.setIcon(QIcon(str(icon)))
        self._apply_button_text(button, label)

    def is_action_icon_mode(self, button: QPushButton) -> bool:
        """该动作按钮当前是否是「只有图标」模式。"""
        return button in self._icon_only

    def _apply_button_text(self, button: QPushButton, text: str) -> None:
        """按按钮模式写文案：纯文字模式写 setText，图标模式写 tooltip。"""
        if button in self._icon_only:
            button.setText("")
            button.setToolTip(text)
            return
        button.setText(text)

    # ------------------------------------------------------------------ #
    # 快速预览模式（显式模式，不是宏）
    # ------------------------------------------------------------------ #
    @property
    def is_preview_mode(self) -> bool:
        """当前是否处于快速预览模式（HUD 已隐藏）。"""
        return self._preview_mode

    def set_preview_mode(self, active: bool) -> None:
        """进入 / 退出快速预览模式：隐藏或恢复 HUD，并显示底部提示。"""
        active = bool(active)
        if active == self._preview_mode:
            if active:
                self._place_preview_hint()
            return
        if active:
            # 用 ``isHidden`` 而不是 ``isVisible``：后者连带父链一起看，页面
            # 还没显示（例如窗口未 show、单测直接构造）时会把「本来可见」
            # 误记成 False，退出预览就再也恢复不出来。
            self._hud_visible_before_preview = (
                not self.overlay.isHidden(), not self.close_button.isHidden())
            # 只在焦点确实落在本页子树里时记忆，避免退出预览时把别处的焦点抢过来
            app = QApplication.instance()
            focused = app.focusWidget() if isinstance(app, QApplication) else None
            self._focus_before_preview = (
                focused if focused is not None
                and (focused is self or self.isAncestorOf(focused)) else None)
            # 预览是「只看图」：信息面板也要收起，退出时按进入前状态还原。
            # 走 information_button 而不是直接 setVisible，让「按钮 checked」
            # 与「面板可见」始终一致，也复用 _on_information_toggled 里的
            # enabled 围栏，避免出现「面板藏了但整页还是禁用」的中间态。
            self._panel_visible_before_preview = not self.panel.isHidden()
            if self._panel_visible_before_preview:
                self.information_button.setChecked(False)
            self.overlay.setVisible(False)
            self.close_button.setVisible(False)
            self._preview_mode = True
            self.preview_hint.setText(self._preview_hint_text())
            self.preview_hint.show()
            self.preview_hint.raise_()
            self._place_preview_hint()
            self._preview_hint_timer.start()
            self.media_viewer.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        logger.trace("detail: leaving the quick-preview mode")
        self._preview_mode = False
        self.close_album_picker()
        self._preview_hint_timer.stop()
        self.preview_hint.hide()
        hud_visible, close_visible = self._hud_visible_before_preview
        self.overlay.setVisible(hud_visible)
        self.close_button.setVisible(close_visible)
        panel_was_visible = self._panel_visible_before_preview
        self._panel_visible_before_preview = False
        if panel_was_visible:
            self.information_button.setChecked(True)  # 走统一路径：几何 + raise + 围栏
        target = self._focus_before_preview
        self._focus_before_preview = None
        if target is None or not target.isVisible() or not target.isEnabled():
            target = (self.panel.close_button if self.panel.isVisible()
                      else self.media_viewer)
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_preview_hint(self, text: str) -> None:
        """覆盖快速预览底部提示。"""
        self.preview_hint.setText(str(text))
        if self._preview_mode:
            self.preview_hint.adjustSize()
            self._place_preview_hint()
            self.preview_hint.show()
            self.preview_hint.raise_()
            self._preview_hint_timer.start()

    def _preview_hint_text(self) -> str:
        # 提示条里的键必须**真的存在**：空格 = 退出预览（回到网格），
        # 回车 = 升级成完整详情页。两条都在 eventFilter 里实现。
        return self.tr("Space to exit · Enter for details")

    def _place_preview_hint(self) -> None:
        """提示条贴在底部居中；不参与 layout，随 resize 重算。"""
        hint = self.preview_hint
        hint.adjustSize()
        size = hint.sizeHint()
        hint.resize(size)
        x = max(0, (self.width() - size.width()) // 2)
        y = max(0, self.height() - size.height() - 16)
        hint.move(x, y)

    # ------------------------------------------------------------------ #
    # 信息面板：覆盖整页
    # ------------------------------------------------------------------ #
    def _on_information_toggled(self, checked: bool) -> None:
        if checked:
            self.close_album_picker()
        self.status_bar.set_information_state(checked)
        if checked:
            self.panel.setGeometry(self.rect())
            self.panel.raise_()  # 抬到 Detail 里其它子控件之上
        self.panel.setVisible(checked)
        # 面板是整页覆盖层：可见期间被它遮住的控件必须退出键盘交互。
        # 光挪焦点不够 —— 「Tab 到被遮住的按钮 + 空格」照样能激活它，
        # 只有 setEnabled(False) 才把整棵子树同时移出焦点链与输入路径。
        for widget in (self.overlay, self.close_button, self.media_viewer):
            widget.setEnabled(not checked)
        if checked:
            self.panel.close_button.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            # 浏览态里信息按钮是藏起来的（HUD 收起），setFocus 会被 Qt 静默
            # 丢掉，焦点就落到「没有控件」上 —— 那之后方向键全哑。退回大图。
            target = (self.information_button
                      if self.information_button.isVisibleTo(self)
                      else self.media_viewer)
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        """预览模式的空格 / 回车、面板内的 Tab、以及「会吞键的视图」上的 vim 键。

        快速预览（空格进入）里：

        * **空格** = 退出预览（收起详情页，回到网格）——与提示条一致；
        * **回车** = 升级成完整详情页（显示 HUD，留在详情页）。

        两条出口都与内容网格的约定对齐：空格是预览、回车是详情。

        ``setEnabled(False)`` 只能摘掉 Detail 自己的子树；标题栏与内容层是
        面板的兄弟层级，仍然留在焦点链上，Tab 会从面板里跑出去。这里只在
        面板可见时接管面板内控件的 Tab，其余事件照旧交给基类（模糊层要靠
        基类的事件过滤跟尺寸）。

        最后一层是 **vim 键抢跑**：``item_line_viewer`` / ``tags_view`` 是
        ``QListView``，方向键会被它们拿去移动「自己的当前行」（大图不跟着
        动，看着像按键没反应），字母还可能被键盘搜索吃掉。所以在这两个控件
        上先过一遍 :meth:`Detail._handle_key`。标签 chip 上只接命令键
        （``navigation=False``）—— 那里 ``←/→`` 该继续在标签之间移动。
        """
        if event.type() == QEvent.Type.KeyPress:
            if (self._preview_mode
                    and obj is self.media_viewer
                    and not event.modifiers() & (
                            Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.AltModifier
                            | Qt.KeyboardModifier.MetaModifier)):
                key = event.key()
                if key == Qt.Key.Key_Space:
                    self.set_preview_mode(False)
                    self.close_requested.emit()
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self.set_preview_mode(False)
                    return True

            panel = getattr(self, "panel", None)
            if (panel is not None
                    and panel.isVisible()
                    and panel.isAncestorOf(obj)
                    and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
                other = (panel.view if obj is panel.close_button
                         else panel.close_button)
                reason = (Qt.FocusReason.BacktabFocusReason
                          if event.key() == Qt.Key.Key_Backtab
                          else Qt.FocusReason.TabFocusReason)
                other.setFocus(reason)
                return True

            capture = self._capture_mode(obj)
            if capture is not None and self._handle_key(
                    event, navigation=capture):
                event.accept()
                return True
        elif (event.type() == QEvent.Type.FocusIn
              and obj is getattr(self.tag_bar, "tags_view", None)):
            # 翻页键被抢走以后，chip 列表只能靠鼠标 / Tab 定位；Tab 进来时给一个
            # 当前行，``Delete`` 才有作用对象。
            chips = obj
            if not chips.currentIndex().isValid() and chips.model() is not None:
                first = chips.model().index(0, 0)
                if first.isValid():
                    chips.setCurrentIndex(first)
        return super().eventFilter(obj, event)

    def _capture_mode(self, obj) -> bool | None:
        """``obj`` 上的按键要不要先过 vim 键层；``None`` = 不过。

        两个视图都**连翻页键一起接**：``←/→``、PgUp/PgDn、``h/j/k/l`` 在详情页
        永远表示「上一张 / 下一张」，不该因为焦点恰好落在缩略图条或标签 chip 上
        就变成「在列表里挪一格」（那正是翻页看起来失灵的原因）。列表内的选择交给
        鼠标 / ``Tab``，激活仍然是 ``Enter``。
        """
        if obj is self.item_line_viewer:
            return True
        if obj is getattr(self.tag_bar, "tags_view", None):
            return True
        return None


    # ------------------------------------------------------------------ #
    # 显示
    # ------------------------------------------------------------------ #
    def showEvent(self, event):  # noqa: N802 - Qt 命名
        """详情页重新显示时，若信息面板正开着，焦点给面板内的关闭按钮。

        P1 的 ``setEnabled(False)`` 会禁用 overlay / media_viewer，导致
        presenter 的 ``media_viewer.setFocus()`` 静默失败。showEvent 在
        ``presenter._on_overlay_changed`` 之前触发，先把焦点放到
        ``panel.close_button``，presenter 后续的 ``setFocus(media_viewer)``
        会因 disabled 静默失败，于是焦点保持在这里 —— 符合"面板开着就让
        面板接住焦点"的意图。
        """
        logger.trace("detail: shown (state=%s)", self._state.value)
        super().showEvent(event)
        if self.panel.isVisible():
            self.panel.close_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def hideEvent(self, event):  # noqa: N802 - Qt 命名
        """详情页被收起时退出快速预览。

        预览是「页内临时状态」：离开这一页（换浮层页 / 收起浮层）必须把
        HUD 与提示条还原，否则下次用回车打开详情时会看到缺了 HUD 的残局。
        """
        logger.trace("detail: hidden (state=%s)", self._state.value)
        super().hideEvent(event)
        self.close_album_picker()
        if self._preview_mode:
            self.set_preview_mode(False)

    # ------------------------------------------------------------------ #
    # 几何
    # ------------------------------------------------------------------ #
    def resizeEvent(self, event):  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        # Detail 尺寸变化时，面板要跟着铺满（前提是已经创建）
        if hasattr(self, "panel"):
            self.panel.setGeometry(self.rect())
        if getattr(self, "preview_hint", None) is not None:
            self._place_preview_hint()
