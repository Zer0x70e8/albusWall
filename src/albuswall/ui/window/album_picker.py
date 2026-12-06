#
"""相册选择浮层：**纯视图**，只认 ``(标识, 标题)`` 这样的展示数据。

详情页整理态用它回答一个问题：「这张图挪到哪个相册」。视图不查数据、不认识
DTO / service —— 列表由外部（presenter）推给 :meth:`AlbumPickerPopup.set_albums`，
选中后只发一次 :attr:`AlbumPickerPopup.album_chosen`（载荷：相册标识）。

键盘（弹出层是独立窗口，键先到它的焦点控件，所以对话框自己接管）：

* ``↑/↓ Home/End PgUp/PgDn`` —— ``QListView`` 自带；
* ``j`` / ``k`` —— vim 风格的下一项 / 上一项；
* ``Enter`` / ``Return`` —— 选中当前项；
* ``Esc`` —— 关闭（只关浮层，不动详情页）。
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QEvent, QModelIndex, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QListView, QVBoxLayout, QWidget

from albuswall.log import getLogger

from ..i18n import Retranslatable
from ..keymap.navigation import NavContext, action, context, table
from ..model.roles import NavigationRole
from ..state import StateMachine
from ..widgets import AnchoredPopup

__all__ = ["AlbumPickerPopup", "ALBUM_ID_ROLE"]

logger = getLogger(__name__)

#: 列表项承载「相册标识」的 role（与导航缩略图条同一个来源）。
ALBUM_ID_ROLE = int(NavigationRole.Id)


class AlbumPickerPopup(Retranslatable, AnchoredPopup):
    """「挪到哪个相册」的浮层列表。"""

    #: 选中了一个相册（载荷：相册标识）。
    album_chosen = Signal(str)

    # ---- 子控件声明（类型注解） ----
    main_layout: QVBoxLayout
    view: QListView

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._model = QStandardItemModel(self)
        # 开 / 关状态机：浮层是 Qt.Popup 独立窗口，调度器不跨窗口接管它的
        # 按键（它自己带 eventFilter），这里的状态只用于记录 / dump。
        self._popup_machine = StateMachine(
            "picker.popup",
            ("closed", "open"),
            transitions={"closed": ("open",), "open": ("closed",)},
            initial="closed",
        )
        self._setup_ui()
        self.retranslate_ui()

    # ------------------------------------------------------------------ #
    # 布局
    # ------------------------------------------------------------------ #
    def _setup_ui(self) -> None:
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(6, 6, 6, 6)

        self.view = QListView(self)
        self.view.setObjectName("AlbumPickerView")
        self.view.setModel(self._model)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setUniformItemSizes(True)
        self.main_layout.addWidget(self.view)

        # Enter / Return 已经在 QListView 里变成 activated；j / k 与 Esc 自己接
        self.view.activated.connect(self._on_view_activated)
        self.view.installEventFilter(self)

    def _on_view_activated(self, _index: QModelIndex) -> None:
        """``QListView.activated`` 的带参出口：忽略索引，按当前行选中。"""
        self.activate_current()

    # ------------------------------------------------------------------ #
    # 数据（纯展示）
    # ------------------------------------------------------------------ #
    def set_albums(
            self,
            albums: Iterable[tuple[str, str]],
            current: str | None = None,
    ) -> None:
        """整体替换相册列表，并把 ``current`` 设成当前行。"""
        self._model.clear()
        for album_id, title in albums:
            item = QStandardItem(str(title or album_id))
            item.setData(str(album_id), ALBUM_ID_ROLE)
            self._model.appendRow(item)

        target = None if current is None else str(current)
        for row in range(self._model.rowCount()):
            index = self._model.index(row, 0)
            if index.data(ALBUM_ID_ROLE) == target:
                self.view.setCurrentIndex(index)
                break

    def albums(self) -> list[tuple[str, str]]:
        """当前列表：``[(标识, 标题)]``。"""
        out: list[tuple[str, str]] = []
        for row in range(self._model.rowCount()):
            index = self._model.index(row, 0)
            out.append((
                str(index.data(ALBUM_ID_ROLE) or ""),
                str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
            ))
        return out

    def current_album_id(self) -> str:
        """当前行对应的相册标识；没有当前行时是空串。"""
        index = self.view.currentIndex()
        if not index.isValid():
            return ""
        return str(index.data(ALBUM_ID_ROLE) or "")

    def is_empty(self) -> bool:
        return self._model.rowCount() == 0

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """浮层没有静态文案（标题来自数据）；给列表补一个无障碍名。"""
        self.view.setAccessibleName(self.tr("Move to album"))

    # ------------------------------------------------------------------ #
    # 键盘
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """浮层的操作入口：上移 / 下移 / 选中 / 关闭。

        浮层是 ``AnchoredPopup``（普通子控件，不是 ``Qt.Popup`` 独立窗口），
        焦点落进来后按键先到它的焦点控件；``↑/↓`` 与 ``Esc`` 是导航键，所以
        声明 ``claim_navigation=True``。
        """
        return context(
            "picker",
            baseline=table(
                action(
                    "picker.next", ("J", "Down"),
                    handler=lambda: self.move_selection(1),
                    description="Next album",
                    claim_navigation=True,
                ),
                action(
                    "picker.previous", ("K", "Up"),
                    handler=lambda: self.move_selection(-1),
                    description="Previous album",
                    claim_navigation=True,
                ),
                action(
                    "picker.activate", ("Enter",),
                    handler=self.activate_current,
                    description="Choose the current album",
                ),
                action(
                    "picker.close", ("Esc",),
                    handler=self.close_picker,
                    description="Close the album picker",
                    claim_navigation=True,
                ),
            ),
            # 浮层盖住画面：没绑的键不往底层详情页交代（模态吸收）
            absorb=True,
        )

    def close_picker(self) -> bool:
        """``picker.close``：只收起浮层（不动详情页）。"""
        self.hide()
        return True

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        """``j`` / ``k`` 移动当前行，``Esc`` 关闭浮层，``Enter`` 选中。"""
        if obj is self.view and event.type() == QEvent.Type.KeyPress:
            key = int(event.key())
            if key == int(Qt.Key.Key_J):
                self.move_selection(1)
                return True
            if key == int(Qt.Key.Key_K):
                self.move_selection(-1)
                return True
            if key == int(Qt.Key.Key_Escape):
                self.close_picker()
                return True
            if key in (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)):
                self.activate_current()
                return True
        return super().eventFilter(obj, event)

    def move_selection(self, delta: int) -> bool:
        """``picker.next`` / ``picker.previous``：当前行 ±1（到头就停住）。

        Returns:
            ``True`` = 真的移动了（列表非空）；``False`` = 空列表，没动。
        """
        if self._model.rowCount() == 0:
            return False
        row = self.view.currentIndex().row()
        row = 0 if row < 0 else max(
            0, min(self._model.rowCount() - 1, row + int(delta)))
        self.view.setCurrentIndex(self._model.index(row, 0))
        return True

    def activate_current(self) -> bool:
        """``picker.activate``：选中当前行（没有有效行时不动）。"""
        album_id = self.current_album_id()
        if not album_id:
            return False
        logger.trace("album picker: chosen %r", album_id)
        self.hide()
        self.album_chosen.emit(album_id)
        return True

    # ------------------------------------------------------------------ #
    # 展示
    # ------------------------------------------------------------------ #
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._popup_machine.go("open")
        logger.trace("picker: %s", self.dump_state())

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().hideEvent(event)
        self._popup_machine.go("closed")
        logger.trace("picker: %s", self.dump_state())

    def dump_state(self) -> str:
        """一行状态摘要（开 / 关 + 当前项），供日志与排错。"""
        return (
            f"{self._popup_machine.dump()}; "
            f"current={self.current_album_id()!r}")

    def show_for(self, anchor: QWidget) -> None:
        """贴在 ``anchor`` 下面弹出；列表为空时什么都不做（不弹空框）。"""
        if self.is_empty():
            return
        self.show_under(anchor)
        self.view.setFocus(Qt.FocusReason.PopupFocusReason)

    def select_first(self) -> None:
        """没有当前行时落到第一项（方便「弹出来就能回车」）。"""
        if self.view.currentIndex().isValid() or self.is_empty():
            return
        self.view.setCurrentIndex(self._model.index(0, 0))

    def __repr__(self) -> str:  # pragma: no cover - 调试可读性
        return f"<AlbumPickerPopup albums={len(self.albums())}>"
