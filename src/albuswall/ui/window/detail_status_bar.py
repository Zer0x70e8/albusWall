#
"""详情页底部状态栏（vim 风格）：一行到底，按「状态」换组件。

设计
====

借鉴 vim 的 statusline：**一行、贴底、默认只占一条线的高度**，左边是当前
模式，中间是这一模式需要的组件，右边是该模式可用动作的提示。

::

    -- BROWSE --   ‹ 2 / 7 › photo.png     100%   hjkl move · v organize · i info · f fav
    -- EDIT --     [Crop][Rotate][Adjust][Filter][Save][Cancel]   c r a f s · Esc back
    -- ORGANIZE -- 标题: x · 宽度: 1920px  [☆][i]  f fav · x trash · t tag

右边那格提示里的键**必须真的能用**：浏览 / 整理态的 ``v / i / f / x / t``
是详情页自己的命令键（见 :mod:`albuswall.ui.window.detail` 的「键盘怎么来：
vim 键层」），编辑态的一排字母直接对应占位按钮。

三种状态各自需要的组件不同，所以中间那块是 :class:`QStackedWidget`：**每
个状态一页**，切状态只换页，不删不建控件。

导航
====

浏览页把「上一张 / 下一张」做成了状态栏里的两个小箭头（:attr:`‹` / ``›``）：
浏览态收起了缩略图导航条，这两个按钮就是**不遮挡画面**的翻页入口。它们只发
:attr:`DetailStatusBar.navigate_previous_requested` /
:attr:`DetailStatusBar.navigate_next_requested`，真正翻页的是 ``Detail``。

按钮的可用性由 :meth:`DetailStatusBar.set_navigation_state` 决定（到头 / 到尾
时置灰，开了环绕就一直可用）——状态栏不自己算「有没有下一张」。

状态是纯视图概念
================

* 本模块不查数据、不认识 DTO：显示的内容全由外部（视图 / presenter）推进来
  （:meth:`DetailStatusBar.set_index` / ``set_file_name`` / ``set_zoom`` /
  ``set_summary``）；
* 按钮只发意图信号（``favorite_toggle_requested`` / ``edit_action_requested``
  / ``information_toggle_requested`` / ``state_cycle_requested``）。

Qt 的属性机制
=============

状态通过**动态属性** ``state`` 暴露（:mod:`albuswall.ui.utils.style_state`），
样式表按属性选择器命中，例如::

    QFrame#DetailStatusBar[state="browse"]   { background: transparent; }
    QFrame#DetailStatusBar[state="edit"]     { background: #2d2d2d; }
    QFrame#DetailStatusBar[state="organize"] QPushButton#DetailStatusFavoriteButton { … }

没有用 ``QStateMachine``：界面这里要的只是「一个枚举 + 一次重绘」，没有
带条件的转移、没有并行状态、也没有恢复历史；用 QStateMachine 反而要把
信号接线搬进状态机，presenter 就没法一眼看出状态从哪来。

本模块只依赖 Qt 与 :mod:`albuswall.ui.i18n`。
"""

from __future__ import annotations

from enum import StrEnum
from functools import partial
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from ..i18n import Retranslatable
from ..utils import set_widget_state

__all__ = [
    "EDIT_ACTIONS",
    "STATUS_BAR_HEIGHT",
    "DetailState",
    "DetailStatusBar",
]

#: 状态栏的固定高度（一条线的高度；比 HUD 的一排按钮矮得多）。
STATUS_BAR_HEIGHT = 34

#: 编辑态的占位按钮：``(动作标识, 源文标签)``。编辑功能还没实现，先占位。
EDIT_ACTIONS: tuple[tuple[str, str], ...] = (
    ("crop", "Crop"),
    ("rotate", "Rotate"),
    ("adjust", "Adjust"),
    ("filter", "Filter"),
    ("save", "Save"),
    ("cancel", "Cancel"),
)


class DetailState(StrEnum):
    """详情页的三种状态。

    成员的值就是写进动态属性 / QSS 选择器里的字符串，所以**不要改值**。
    """

    #: 浏览：尽可能少的遮挡，只留状态栏。
    BROWSE = "browse"
    #: 编辑：暂未实现，先摆占位按钮。
    EDIT = "edit"
    #: 整理：快速看信息 + 标签 / 收藏等操作。
    ORGANIZE = "organize"

    @classmethod
    def coerce(cls, state: Any) -> DetailState:
        """把任意写法（枚举成员 / ``"browse"`` / ``"Browse"``）转成成员。

        无法识别时回退 :attr:`BROWSE` —— 视图层不因为一个坏值抛异常。
        """
        if isinstance(state, cls):
            return state
        text = str(getattr(state, "value", state) or "").strip().casefold()
        for member in cls:
            if member.value == text:
                return member
        return cls.BROWSE

    @property
    def next(self) -> DetailState:
        """环形顺序里的下一个状态（浏览 → 编辑 → 整理 → 浏览）。"""
        members = list(type(self))
        return members[(members.index(self) + 1) % len(members)]


class DetailStatusBar(Retranslatable, QFrame):
    """详情页底部状态栏（一行，按状态换中间那页组件）。"""

    # ---- 对外信号：只声明「被操作了」，不含业务 ----
    #: 模式标签被点了：请求切到下一个状态（由 Detail 决定落到哪里）。
    state_cycle_requested = Signal()
    #: 直接请求某个状态（载荷：状态值字符串；目前没用，留给快捷键接线）。
    state_requested = Signal(str)
    #: 收藏按钮：载荷是**期望的新状态**。
    favorite_toggle_requested = Signal(bool)
    #: 信息按钮：载荷是期望的面板显隐。
    information_toggle_requested = Signal(bool)
    #: 编辑态占位按钮：载荷是动作标识（见 :data:`EDIT_ACTIONS`）。
    edit_action_requested = Signal(str)
    #: 浏览页的「‹」：请求上一张（真正翻页的是 ``Detail``）。
    navigate_previous_requested = Signal()
    #: 浏览页的「›」：请求下一张。
    navigate_next_requested = Signal()

    # ---- 子控件声明（类型注解） ----
    status_layout: QHBoxLayout
    mode_button: QPushButton
    state_stack: QStackedWidget
    hint_label: QLabel

    browse_page: QWidget
    previous_button: QPushButton
    index_label: QLabel
    next_button: QPushButton
    file_label: QLabel
    zoom_label: QLabel

    edit_page: QWidget
    edit_layout: QHBoxLayout
    edit_buttons: dict[str, QPushButton]

    organize_page: QWidget
    summary_label: QLabel
    favorite_button: QPushButton
    information_button: QPushButton

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        self._state: DetailState = DetailState.BROWSE
        self._index: int = -1
        self._total: int = 0
        self._wrap: bool = False
        self._zoom_scale: float = 1.0
        self._summary: str = ""
        self._file_name: str = ""
        self._hint_overrides: dict[DetailState, str] = {}

        self._setup_ui()
        self.retranslate_ui()
        self.set_state(DetailState.BROWSE)

    # ------------------------------------------------------------------ #
    # 布局
    # ------------------------------------------------------------------ #
    def _setup_ui(self) -> None:
        self.setObjectName("DetailStatusBar")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(STATUS_BAR_HEIGHT)

        self.status_layout = QHBoxLayout(self)
        self.status_layout.setContentsMargins(8, 2, 8, 2)
        self.status_layout.setSpacing(8)

        # ---- 左：模式指示（可点，点一下切下一个状态）----
        self.mode_button = QPushButton("", self)
        self.mode_button.setObjectName("DetailStatusModeButton")
        self.mode_button.setFlat(True)
        self.mode_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mode_button.clicked.connect(self.state_cycle_requested.emit)

        # ---- 中：每个状态一页 ----
        self.state_stack = QStackedWidget(self)
        self.state_stack.setObjectName("DetailStatusStack")
        self.state_stack.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.state_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self._build_browse_page()
        self._build_edit_page()
        self._build_organize_page()

        # ---- 右：当前状态的动作提示 ----
        self.hint_label = QLabel("", self)
        self.hint_label.setObjectName("DetailStatusHint")
        self.hint_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.hint_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.status_layout.addWidget(self.mode_button)
        self.status_layout.addWidget(self.state_stack, 1)
        self.status_layout.addWidget(self.hint_label)

    def _build_browse_page(self) -> None:
        """浏览页：只剩「‹ 第几张 › / 文件名 / 缩放」——尽量少的遮挡。"""
        self.browse_page = QWidget(self.state_stack)
        self.browse_page.setObjectName("DetailStatusBrowsePage")
        layout = QHBoxLayout(self.browse_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        # 翻页箭头：浏览态收起了缩略图导航条，这两个按钮是「不遮挡画面」的
        # 鼠标翻页入口；键盘走 Detail 的导航键（←/→、h/l、Home/End…）。
        self.previous_button = self._make_nav_button(
            "DetailStatusPreviousButton", "‹",
            self.navigate_previous_requested)
        self.next_button = self._make_nav_button(
            "DetailStatusNextButton", "›", self.navigate_next_requested)

        self.index_label = QLabel("", self.browse_page)
        self.index_label.setObjectName("DetailStatusIndex")
        self.index_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.file_label = QLabel("", self.browse_page)
        self.file_label.setObjectName("DetailStatusFile")
        self.file_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.file_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.zoom_label = QLabel("", self.browse_page)
        self.zoom_label.setObjectName("DetailStatusZoom")
        self.zoom_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout.addWidget(self.previous_button)
        layout.addWidget(self.index_label)
        layout.addWidget(self.next_button)
        layout.addSpacing(4)
        layout.addWidget(self.file_label, 1)
        layout.addWidget(self.zoom_label)
        self.state_stack.addWidget(self.browse_page)

    def _make_nav_button(
            self, object_name: str, text: str, signal) -> QPushButton:
        """翻页小箭头：扁平、不抢焦点、不参与翻译（文案是符号）。"""
        button = QPushButton(text, self.browse_page)
        button.setObjectName(object_name)
        button.setFlat(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedWidth(18)
        button.clicked.connect(signal.emit)
        return button

    def _build_edit_page(self) -> None:
        """编辑页：功能未实现，先摆一排占位按钮（点了只发意图）。"""
        self.edit_page = QWidget(self.state_stack)
        self.edit_page.setObjectName("DetailStatusEditPage")
        self.edit_layout = QHBoxLayout(self.edit_page)
        self.edit_layout.setContentsMargins(0, 0, 0, 0)
        self.edit_layout.setSpacing(4)

        self.edit_buttons = {}
        for action, label in EDIT_ACTIONS:
            button = QPushButton("", self.edit_page)
            button.setObjectName(f"DetailStatusEdit{action.capitalize()}Button")
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            # 占位标记：样式表可以据此画成虚线 / 灰色，一眼看出还没实现。
            button.setProperty("placeholder", True)
            button.clicked.connect(
                partial(self._on_edit_button_clicked, action))
            self.edit_layout.addWidget(button)
            self.edit_buttons[action] = button
        self.edit_layout.addStretch(1)
        self.state_stack.addWidget(self.edit_page)

    def _build_organize_page(self) -> None:
        """整理页：一眼看到关键信息 + 收藏 / 信息两个快捷动作。"""
        self.organize_page = QWidget(self.state_stack)
        self.organize_page.setObjectName("DetailStatusOrganizePage")
        layout = QHBoxLayout(self.organize_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.summary_label = QLabel("", self.organize_page)
        self.summary_label.setObjectName("DetailStatusSummary")
        self.summary_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.summary_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.favorite_button = QPushButton("", self.organize_page)
        self.favorite_button.setObjectName("DetailStatusFavoriteButton")
        self.favorite_button.setCheckable(True)
        self.favorite_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.favorite_button.clicked[bool].connect(
            self.favorite_toggle_requested.emit)

        self.information_button = QPushButton("", self.organize_page)
        self.information_button.setObjectName("DetailStatusInformationButton")
        self.information_button.setCheckable(True)
        self.information_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.information_button.toggled.connect(
            self.information_toggle_requested.emit)

        layout.addWidget(self.summary_label, 1)
        layout.addWidget(self.favorite_button)
        layout.addWidget(self.information_button)
        self.state_stack.addWidget(self.organize_page)

    def _on_edit_button_clicked(self, action: str, _checked: bool = False) -> None:
        """占位按钮的落点：只把动作名转成意图信号（``_checked`` 吃点击载荷）。"""
        self.edit_action_requested.emit(action)

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> DetailState:
        """当前状态。"""
        return self._state

    def set_state(self, state: Any) -> DetailState:
        """切到 ``state``：换中间那页组件，并把状态写进动态属性（QSS 用）。

        Returns:
            规范化之后的状态（无法识别时是 :attr:`DetailState.BROWSE`）。
        """
        state = DetailState.coerce(state)
        self._state = state
        self.state_stack.setCurrentWidget(self._page_of(state))
        # QSS：``#DetailStatusBar[state="edit"]`` / 页级 ``[state="..."]``
        for widget in (
                self, self.state_stack,
                self.browse_page, self.edit_page, self.organize_page):
            set_widget_state(widget, state, recursive=False)
        self.retranslate_ui()
        return state

    def cycle_state(self) -> DetailState:
        """切到下一个状态并返回它（模式标签的点击落点）。"""
        return self.set_state(self._state.next)

    def _page_of(self, state: DetailState) -> QWidget:
        return {
            DetailState.BROWSE: self.browse_page,
            DetailState.EDIT: self.edit_page,
            DetailState.ORGANIZE: self.organize_page,
        }[state]

    # ------------------------------------------------------------------ #
    # 展示内容（纯展示，全部由外部推进来）
    # ------------------------------------------------------------------ #
    def set_navigation_state(
            self, current: int, total: int, *, wrap: bool = False) -> None:
        """更新「第几张 / 共几张」并顺带收放翻页箭头。

        :param current: 0 基行号；``-1`` 表示「还不知道是哪一张」。
        :param total: 总数；``0`` 表示没有可翻的。
        :param wrap: 是否环绕翻页（决定了到头 / 到尾时箭头是否置灰）。
        """
        self._index = int(current)
        self._total = max(0, int(total))
        self._wrap = bool(wrap)
        self.index_label.setText(self._index_text())
        self._sync_navigation_buttons()

    def set_index(self, current: int, total: int) -> None:
        """:meth:`set_navigation_state` 的简写（不动环绕设置）。"""
        self.set_navigation_state(current, total, wrap=self._wrap)

    def navigation_state(self) -> tuple[int, int, bool]:
        """``(当前行, 总数, 是否环绕)``——给测试与外部读取用。"""
        return self._index, self._total, self._wrap

    def _sync_navigation_buttons(self) -> None:
        """到头 / 到尾时置灰；开了环绕就一直可用。"""
        has_many = self._total > 1
        if self._index < 0:                 # 还不知道在第几张：两边都别点亮
            can_previous = can_next = False
        else:
            can_previous = has_many and (self._wrap or self._index > 0)
            can_next = has_many and (
                self._wrap or self._index < self._total - 1)
        self.previous_button.setEnabled(can_previous)
        self.next_button.setEnabled(can_next)

    def set_file_name(self, name: str) -> None:
        """浏览页中间那格显示的名字（通常是文件名）。"""
        self._file_name = str(name or "")
        self.file_label.setText(self._file_name)
        self.file_label.setToolTip(self._file_name)

    def set_zoom(self, scale: float) -> None:
        """浏览页右侧的缩放比例（``1.0`` → ``100%``）。"""
        try:
            self._zoom_scale = float(scale)
        except (TypeError, ValueError):
            self._zoom_scale = 1.0
        self.zoom_label.setText(self._zoom_text())

    def set_summary(self, summary: str) -> None:
        """整理页左侧的一行速览（``"标签: 值 · 标签: 值"``）。"""
        self._summary = str(summary or "")
        self.summary_label.setText(self._summary)
        self.summary_label.setToolTip(self._summary)

    def set_favorite_state(self, is_favorite: bool) -> None:
        """同步整理页收藏按钮的选中态（不触发 ``favorite_toggle_requested``）。"""
        blocked = self.favorite_button.blockSignals(True)
        try:
            self.favorite_button.setChecked(bool(is_favorite))
        finally:
            self.favorite_button.blockSignals(blocked)

    def set_information_state(self, is_open: bool) -> None:
        """同步整理页信息按钮的选中态（不触发 ``information_toggle_requested``）。"""
        blocked = self.information_button.blockSignals(True)
        try:
            self.information_button.setChecked(bool(is_open))
        finally:
            self.information_button.blockSignals(blocked)

    def set_hint(self, text: str, *, state: DetailState | None = None) -> None:
        """覆盖某个状态的右侧提示（``None`` = 当前状态）；空串 = 恢复默认。"""
        target = self._state if state is None else DetailState.coerce(state)
        text = str(text or "")
        if text:
            self._hint_overrides[target] = text
        else:
            self._hint_overrides.pop(target, None)
        self.retranslate_ui()

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """重新应用模式标签 / 提示 / 占位按钮文案（语言切换会重跑）。"""
        self.mode_button.setText(self._mode_text())
        self.mode_button.setToolTip(
            self.tr("Click to switch (or use v / e / Esc): Browse → Edit → Organize"))
        self.previous_button.setToolTip(self.tr("Previous (Left)"))
        self.next_button.setToolTip(self.tr("Next (Right)"))
        self.index_label.setText(self._index_text())
        self.zoom_label.setText(self._zoom_text())
        self._sync_navigation_buttons()
        for action, label in EDIT_ACTIONS:
            self.edit_buttons[action].setText(self.tr(label))
        self.favorite_button.setText(self.tr("Favorite"))
        self.information_button.setText(self.tr("Info"))
        self.hint_label.setText(self._hint_text(self._state))

    def _mode_text(self) -> str:
        """vim 风格的 ``-- BROWSE --``（源文即固定英文，随语言切换）。"""
        label = {
            DetailState.BROWSE: self.tr("BROWSE"),
            DetailState.EDIT: self.tr("EDIT"),
            DetailState.ORGANIZE: self.tr("ORGANIZE"),
        }[self._state]
        return f"-- {label} --"

    def _index_text(self) -> str:
        if self._index < 0 or self._total <= 0:
            return "-"
        return f"{self._index + 1} / {self._total}"

    def _zoom_text(self) -> str:
        return f"{round(self._zoom_scale * 100)}%"

    def _hint_text(self, state: DetailState) -> str:
        override = self._hint_overrides.get(state)
        if override:
            return override
        # 提示里出现的键都必须**真的能用**（键位表见
        # :mod:`albuswall.ui.window.detail` 的「键盘怎么来：vim 键层」）：
        # 浏览 / 整理态的 v / i / f / x / t 是详情页自己的命令键，
        # 编辑态那排字母直接对应占位按钮，Esc 逐层后退。
        return {
            DetailState.BROWSE: self.tr(
                "hjkl move · v organize · i info · f fav · Ctrl+wheel zoom"),
            DetailState.EDIT: self.tr(
                "not implemented yet · c r a f s · Esc back"),
            DetailState.ORGANIZE: self.tr(
                "f fav · x trash · t tag · a album · i info · "
                "click a chip to edit tags"),
        }[state]
