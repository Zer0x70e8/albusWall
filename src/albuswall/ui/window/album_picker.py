#
"""相册选择浮层：**纯视图**，只认 ``(标识, 标题)`` 这样的展示数据。

详情页整理态用它回答一个问题：「这张图应该出现在哪些相册里」。视图不查
数据、不认识 DTO / service —— 列表与**已勾选**的相册都由外部（presenter）
推给 :meth:`AlbumPickerPopup.set_albums`，确认时只发一次
:attr:`AlbumPickerPopup.albums_confirmed`（载荷：勾选集合）。

为什么是**多选**而不是「选一个」：成员关系在库里是多对多
（``album_assets`` 的联合主键是 ``(album_id, asset_id)``），一张图可以同时
在多个相册里。早先这里是单选 —— 选中即 ``move_between_albums``，等于强制
"一张图只属于一个相册"；现在改成勾选，勾 = 加入、取消勾 = 移出，由
presenter 算差量。

交互：

* 整行可点 —— 点一下切换该行的勾选（单击即生效，浮层不关）；
* ``Space`` —— 切换当前行的勾选；
* ``Enter`` / ``Return`` —— 确认并关闭（只在真的变了时才发信号）；
* ``Esc`` —— 关闭（不应用改动，等于取消）；
* ``↑/↓ Home/End PgUp/PgDn`` —— ``QListView`` 自带；``j`` / ``k`` 也行。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from PySide6.QtCore import QEvent, QModelIndex, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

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

_CHECKED = Qt.CheckState.Checked
_UNCHECKED = Qt.CheckState.Unchecked
#: ``CheckStateRole`` 的"勾上"数值（枚举成员本身不能 int()）。
_CHECKED_VALUE: int = Qt.CheckState.Checked.value


def _is_checked(value: object) -> bool:
    """``CheckStateRole`` 读回来可能是 **int**（默认委托写的）也可能是枚举。

    ``QAbstractItemModel.data`` 把委托 / ``QStandardItem`` 写进去的
    ``Qt.CheckState`` 降级成裸 int，但自己 ``setData`` 写枚举时又原样存着，
    两种形态都会出现 —— 所以统一取数值再比。
    """
    if value is None:
        return False
    number = getattr(value, "value", value)
    try:
        return int(number) == _CHECKED_VALUE
    except (TypeError, ValueError):
        return False


class _RowToggleDelegate(QStyledItemDelegate):
    """整行点击 = 切换勾选。

    为什么不用 ``QStyledItemDelegate`` 默认行为：默认只在**指示框**那一小
    块上响应鼠标，点标题文字只移动当前行。相册名是这里唯一有意义的点选
    目标，所以整行都当勾选框用。

    返回 ``True`` 告诉视图"这个事件我已经处理了"，因此指示框上的点击不会
    被默认实现再切一次（那会变成"点了没反应"）。
    """

    def editorEvent(  # noqa: N802 - Qt 命名
            self, event, model, option, index) -> bool:
        if (event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
                and option.rect.contains(event.position().toPoint())):
            checked = _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
            model.setData(
                index,
                _UNCHECKED if checked else _CHECKED,
                Qt.ItemDataRole.CheckStateRole,
            )
            return True
        return super().editorEvent(event, model, option, index)


class AlbumPickerPopup(Retranslatable, AnchoredPopup):
    """「这张图放进哪些相册」的浮层勾选列表。"""

    #: 确认了一组勾选（载荷：``list[str]``，按列表顺序给出全部勾中的标识）。
    albums_confirmed = Signal(list)

    # ---- 子控件声明（类型注解） ----
    main_layout: QVBoxLayout
    view: QListView

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._model = QStandardItemModel(self)
        # 打开浮层时的勾选快照：用来判"确认时到底变了没有"（没变就只关闭，
        # 不发信号，避免一次纯粹的空操作跑一趟服务层）。
        self._baseline: tuple[str, ...] = ()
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
        # 勾选由委托处理，选择模式只管"当前行"（键盘焦点），单选即可。
        self.view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setUniformItemSizes(True)
        self.view.setItemDelegate(_RowToggleDelegate(self.view))
        # 勾选框要占位：不然指示框会画在文字左边压住首字。
        self.view.setStyleSheet(
            "QListView::indicator { width: 16px; height: 16px; }")
        self.main_layout.addWidget(self.view)

        # Enter / Return 已经在 QListView 里变成 activated；j / k 与 Esc 自己接
        self.view.activated.connect(self._on_view_activated)
        self.view.installEventFilter(self)

    def _on_view_activated(self, _index: QModelIndex) -> None:
        """``QListView.activated`` 的带参出口：忽略索引，确认当前勾选。"""
        self.confirm()

    # ------------------------------------------------------------------ #
    # 数据（纯展示）
    # ------------------------------------------------------------------ #
    def set_albums(
            self,
            albums: Iterable[tuple[str, str]],
            current: str | None = None,
            members: Sequence[str] | None = None,
    ) -> None:
        """整体替换相册列表。

        Args:
            albums: ``[(标识, 标题)]``，顺序即展示顺序。
            current: 当前**所在**相册（只用来放当前行；``None`` = 落到第一项）。
            members: 这张图**已经属于**的相册标识（勾选集）；``None`` = 都不勾。
        """
        checked = {str(m) for m in (members or ())}
        self._model.clear()
        for album_id, title in albums:
            item = QStandardItem(str(title or album_id))
            item.setData(str(album_id), ALBUM_ID_ROLE)
            item.setEditable(False)
            item.setCheckable(True)
            item.setCheckState(
                _CHECKED if str(album_id) in checked else _UNCHECKED)
            self._model.appendRow(item)

        # 勾选先记进模型，再按模型回读一次作为基线（顺序 = 列表顺序）
        self._baseline = tuple(self.checked_album_ids())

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

    def checked_album_ids(self) -> list[str]:
        """当前勾选的相册标识（按列表顺序）。"""
        out: list[str] = []
        for row in range(self._model.rowCount()):
            index = self._model.index(row, 0)
            if _is_checked(index.data(Qt.ItemDataRole.CheckStateRole)):
                out.append(str(index.data(ALBUM_ID_ROLE) or ""))
        return [album_id for album_id in out if album_id]

    def baseline_album_ids(self) -> list[str]:
        """上一次 :meth:`set_albums` 之后（也就是"进入浮层时"）的勾选。"""
        return list(self._baseline)

    def set_checked(self, album_ids: Iterable[str]) -> None:
        """把勾选整体设成 ``album_ids``（不存在的标识忽略）。"""
        wanted = {str(a) for a in album_ids}
        for row in range(self._model.rowCount()):
            index = self._model.index(row, 0)
            album_id = str(index.data(ALBUM_ID_ROLE) or "")
            index.model().setData(
                index,
                _CHECKED if album_id in wanted else _UNCHECKED,
                Qt.ItemDataRole.CheckStateRole,
            )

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
        self.view.setAccessibleName(
            self.tr("Albums this photo belongs to (Space toggles)"))

    # ------------------------------------------------------------------ #
    # 键盘
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """浮层的操作入口：上移 / 下移 / 切换勾选 / 确认 / 关闭。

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
                    "picker.toggle", ("Space",),
                    handler=self.toggle_current,
                    description="Add to / remove from this album",
                ),
                action(
                    "picker.activate", ("Enter",),
                    handler=self.confirm,
                    description="Apply the album selection",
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
        """``picker.close``：只收起浮层（勾选改动不应用）。"""
        self.hide()
        return True

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        """``j`` / ``k`` 移动、``Space`` 切换、``Esc`` 关闭、``Enter`` 确认。"""
        if obj is self.view and event.type() == QEvent.Type.KeyPress:
            key = int(event.key())
            if key == int(Qt.Key.Key_J):
                self.move_selection(1)
                return True
            if key == int(Qt.Key.Key_K):
                self.move_selection(-1)
                return True
            if key == int(Qt.Key.Key_Space):
                self.toggle_current()
                return True
            if key == int(Qt.Key.Key_Escape):
                self.close_picker()
                return True
            if key in (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)):
                # 自己处理（返回 True），否则 QListView 还会再发一次 activated
                self.confirm()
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

    def toggle_current(self) -> bool:
        """``picker.toggle``：切换当前行的勾选（没有有效行时不动）。"""
        index = self.view.currentIndex()
        if not index.isValid():
            return False
        checked = _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
        index.model().setData(
            index,
            _UNCHECKED if checked else _CHECKED,
            Qt.ItemDataRole.CheckStateRole,
        )
        logger.trace("album picker: toggled %r -> %s", self.current_album_id(),
                     "checked" if self.checked_album_ids() else "unchecked")
        return True

    def confirm(self) -> bool:
        """``picker.activate``：关闭浮层；勾选真的变了才发 ``albums_confirmed``。"""
        if self.is_empty():
            return False
        chosen = self.checked_album_ids()
        self.hide()
        if tuple(chosen) == self._baseline:
            logger.trace("album picker: confirmed without changes")
            return False
        logger.trace("album picker: confirmed %r", chosen)
        self.albums_confirmed.emit(chosen)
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
        """一行状态摘要（开 / 关 + 当前项 + 勾选数），供日志与排错。"""
        return (
            f"{self._popup_machine.dump()}; "
            f"current={self.current_album_id()!r}; "
            f"checked={len(self.checked_album_ids())}")

    def show_for(self, anchor: QWidget) -> None:
        """贴在 ``anchor`` 下面弹出；列表为空时什么都不做（不弹空框）。"""
        if self.is_empty():
            return
        self.show_under(anchor)
        self.view.setFocus(Qt.FocusReason.PopupFocusReason)

    def select_first(self) -> None:
        """没有当前行时落到第一项（方便「弹出来就能用方向键」）。"""
        if self.view.currentIndex().isValid() or self.is_empty():
            return
        self.view.setCurrentIndex(self._model.index(0, 0))

    def __repr__(self) -> str:  # pragma: no cover - 调试可读性
        return f"<AlbumPickerPopup albums={len(self.albums())}>"
