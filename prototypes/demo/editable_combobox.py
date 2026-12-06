# -*- coding: utf-8 -*-
"""
可编辑 ComboBox 超集：
- 选项池中「默认候选」只读，「额外候选」可增删改
- 下拉列表额外候选支持拖拽排序
- 新增额外候选由外部按钮调用 add_option()

依赖：PySide6
"""

from __future__ import annotations

import sys

from PySide6.QtCore import (
    Qt, QObject, QAbstractListModel, QModelIndex, Signal,
    QSize, QRect, QPoint, QPointF, QRectF, QEvent, QMimeData,
)
from PySide6.QtGui import QPainter, QColor, QPen, QPainterPath
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QListView,
    QLineEdit, QStyledItemDelegate, QStyle, QStyleOptionViewItem,
    QAbstractItemView, QInputDialog, QPushButton, QLabel,
)


# ============================================================================
# 样式
# ============================================================================
STYLE_POPUP = """
#OptionPopup {
    background: #1e1f22;
    border: 1px solid #33353a;
    border-radius: 8px;
}
#OptionPopup QListView {
    background: transparent;
    border: none;
    outline: none;
}
"""


# ============================================================================
# 数据模型
# ============================================================================
class OptionItem:
    __slots__ = ("name", "extra")

    def __init__(self, name, extra):
        self.name = name          # None 表示"不选择"
        self.extra = extra        # True 表示额外候选（可增删改、可拖拽）


class OptionListModel(QAbstractListModel):
    """选项列表模型

    行 0：          （不选择）
    行 1..k：       默认候选（只读，不可拖）
    行 k+1..n：     额外候选（可编辑 / 删除 / 拖拽排序）
    """

    NameRole = Qt.UserRole + 1
    ExtraRole = Qt.UserRole + 2
    CurrentRole = Qt.UserRole + 3

    optionAdded = Signal(str)
    optionRemoved = Signal(str)
    optionRenamed = Signal(str, str)
    currentChanged = Signal(object)

    NO_SELECTION_TEXT = "（不选择）"
    MIME_TYPE = "application/x-option-row"

    def __init__(self, defaults=None, extras=None, parent=None):
        super().__init__(parent)
        self._items: list[OptionItem] = [OptionItem(None, False)]
        for n in defaults or []:
            self._items.append(OptionItem(n, False))
        for n in extras or []:
            self._items.append(OptionItem(n, True))
        self._current = None

    # ---------------- Qt Model 接口 ----------------
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        it = self._items[index.row()]
        if role == Qt.DisplayRole:
            return it.name if it.name is not None else self.NO_SELECTION_TEXT
        if role == Qt.EditRole:
            return it.name or ""
        if role == self.NameRole:
            return it.name
        if role == self.ExtraRole:
            return it.extra
        if role == self.CurrentRole:
            return it.name == self._current
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role == Qt.EditRole and index.isValid():
            return self.rename_row(index.row(), value)
        return False

    def flags(self, index):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDropEnabled
        if not index.isValid():
            return base
        if self._items[index.row()].extra:
            base |= Qt.ItemIsDragEnabled | Qt.ItemIsEditable
        return base

    def supportedDropActions(self):
        return Qt.MoveAction

    def mimeTypes(self):
        return [self.MIME_TYPE]

    def mimeData(self, indexes):
        md = QMimeData()
        if indexes:
            md.setData(self.MIME_TYPE, str(indexes[0].row()).encode())
        return md

    def canDropMimeData(self, data, action, row, column, parent):
        return bool(action & Qt.MoveAction)

    # ---------------- 查询 ----------------
    def current_value(self):
        return self._current

    def all_names(self):
        return [it.name for it in self._items if it.name is not None]

    def first_extra_row(self):
        for i, it in enumerate(self._items):
            if it.extra:
                return i
        return len(self._items)

    def row_of_name(self, name):
        for i, it in enumerate(self._items):
            if it.name == name:
                return i
        return -1

    # ---------------- 选中 ----------------
    def set_current(self, name):
        if name == self._current:
            return
        self._current = name
        self.currentChanged.emit(name)
        self._emit_all_changed([self.CurrentRole])

    # ---------------- 生命周期 ----------------
    def add_option(self, name: str) -> bool:
        name = (name or "").strip()
        if not name or name in self.all_names():
            return False
        row = len(self._items)
        self.beginInsertRows(QModelIndex(), row, row)
        self._items.append(OptionItem(name, True))
        self.endInsertRows()
        self.optionAdded.emit(name)
        return True

    def remove_option(self, name: str) -> bool:
        row = self.row_of_name(name)
        if row < 0 or not self._items[row].extra:
            return False
        return self.remove_row(row)

    def remove_row(self, row: int) -> bool:
        if not (0 <= row < len(self._items)):
            return False
        it = self._items[row]
        if not it.extra:
            return False
        self.beginRemoveRows(QModelIndex(), row, row)
        self._items.pop(row)
        self.endRemoveRows()
        if self._current == it.name:
            self._current = None
            self.currentChanged.emit(None)
            self._emit_all_changed([self.CurrentRole])
        self.optionRemoved.emit(it.name)
        return True

    def rename_option(self, old: str, new: str) -> bool:
        row = self.row_of_name(old)
        if row < 0:
            return False
        return self.rename_row(row, new)

    def rename_row(self, row: int, new_name: str) -> bool:
        new_name = (new_name or "").strip()
        if not (0 <= row < len(self._items)):
            return False
        it = self._items[row]
        if not it.extra:
            return False
        if not new_name or new_name == it.name:
            return False
        if new_name in self.all_names():
            return False
        old = it.name
        it.name = new_name
        idx = self.index(row)
        self.dataChanged.emit(idx, idx,
                              [Qt.DisplayRole, Qt.EditRole, self.NameRole])
        if self._current == old:
            self._current = new_name
            self.currentChanged.emit(new_name)
        self.optionRenamed.emit(old, new_name)
        return True

    # ---------------- 拖拽排序 ----------------
    def move_item(self, src: int, dst: int):
        """把 src 行的项移动到最终行号 dst（dst 语义为移动后的位置）"""
        if not (0 <= src < len(self._items)):
            return
        if not self._items[src].extra:
            return
        min_dst = self.first_extra_row()
        dst = max(min_dst, min(dst, len(self._items) - 1))
        if src == dst:
            return
        dest_child = dst + 1 if dst > src else dst
        self.beginMoveRows(QModelIndex(), src, src,
                           QModelIndex(), dest_child)
        item = self._items.pop(src)
        self._items.insert(dst, item)
        self.endMoveRows()

    # ---------------- 内部 ----------------
    def _emit_all_changed(self, roles):
        if self._items:
            self.dataChanged.emit(self.index(0), self.index(len(self._items) - 1), roles)


# ============================================================================
# 委托：绘制选项行 + 编辑/删除按钮
# ============================================================================
class OptionDelegate(QStyledItemDelegate):
    editRequested = Signal(QModelIndex)
    deleteRequested = Signal(QModelIndex)

    ROW_H = 32
    BTN_W = 24
    CHECK_W = 24

    def sizeHint(self, option, index):
        return QSize(180, self.ROW_H)

    # ---------------- 布局 ----------------
    def _check_rect(self, rect: QRect) -> QRect:
        x = rect.right() - self.CHECK_W + 1
        return QRect(x, rect.top(), self.CHECK_W, rect.height())

    def _btn_rect(self, rect: QRect, slot: int) -> QRect:
        """slot=0：紧挨 check 左边的按钮（删除）；slot=1：再往左（编辑）"""
        x = rect.right() - self.CHECK_W + 1 - self.BTN_W * (slot + 1)
        return QRect(x, rect.top() + 4, self.BTN_W, rect.height() - 8)

    # ---------------- 绘制 ----------------
    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        rect = option.rect
        hovered = bool(option.state & QStyle.State_MouseOver)
        name = index.data(OptionListModel.NameRole)
        extra = index.data(OptionListModel.ExtraRole)
        current = index.data(OptionListModel.CurrentRole)

        if hovered:
            painter.fillRect(rect, QColor("#2b2d31"))

        # 文本
        right_w = self.CHECK_W + (self.BTN_W * 2 if extra else 0)
        text_rect = QRect(rect.left() + 12, rect.top(),
                          rect.width() - right_w - 16, rect.height())
        color = QColor("#8a8d93") if name is None else QColor("#e6e6e6")
        painter.setPen(color)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                         index.data(Qt.DisplayRole))

        # 额外候选：编辑 / 删除按钮
        if extra:
            self._draw_button(painter, self._btn_rect(rect, 1), "✎")
            self._draw_button(painter, self._btn_rect(rect, 0), "✕")

        # 当前项打勾
        if current:
            painter.setPen(QColor("#4a8cff"))
            painter.drawText(self._check_rect(rect), Qt.AlignCenter, "✓")

        painter.restore()

    def _draw_button(self, painter, rect, glyph):
        hovered = rect.contains(self._hover_pos) if hasattr(self, "_hover_pos") else False
        if hovered:
            path = QPainterPath()
            path.addRoundedRect(QRectF(rect), 4, 4)
            painter.fillPath(path, QColor("#3a3d44"))
        painter.setPen(QColor("#9aa0a8"))
        painter.drawText(rect, Qt.AlignCenter, glyph)

    # ---------------- 鼠标：按钮点击 ----------------
    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            if index.data(OptionListModel.ExtraRole):
                if self._btn_rect(option.rect, 0).contains(event.pos()):
                    self.deleteRequested.emit(index)
                    return True
                if self._btn_rect(option.rect, 1).contains(event.pos()):
                    self.editRequested.emit(index)
                    return True
        return super().editorEvent(event, model, option, index)

    # ---------------- 行内编辑 ----------------
    def createEditor(self, parent, option, index):
        if not index.data(OptionListModel.ExtraRole):
            return None
        editor = QLineEdit(parent)
        editor.setStyleSheet(
            "QLineEdit{background:#16171a;color:#e6e6e6;"
            "border:1px solid #4a8cff;border-radius:4px;padding:2px 6px;}")
        return editor

    def setEditorData(self, editor, index):
        editor.setText(index.data(OptionListModel.NameRole) or "")
        editor.selectAll()

    def setModelData(self, editor, model, index):
        model.rename_row(index.row(), editor.text())

    def updateEditorGeometry(self, editor, option, index):
        r = option.rect
        editor.setGeometry(r.left() + 8, r.top() + 3,
                           r.width() - self.BTN_W * 2 - self.CHECK_W - 16,
                           r.height() - 6)


# ============================================================================
# 下拉列表：自实现 dropEvent，限制拖拽只在额外候选区域内
# ============================================================================
class OptionListView(QListView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_src = -1
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.DoubleClicked)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    # ---------------- 拖拽 ----------------
    def startDrag(self, supportedActions):
        idx = self.currentIndex()
        if not idx.isValid() or not idx.data(OptionListModel.ExtraRole):
            self._drag_src = -1
            return
        self._drag_src = idx.row()
        super().startDrag(supportedActions)

    def dragEnterEvent(self, event):
        event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        model = self.model()
        if model is None or self._drag_src < 0:
            event.ignore()
            return

        pos = event.position().toPoint()
        index = self.indexAt(pos)
        if index.isValid():
            r = self.visualRect(index)
            insert_at = index.row() + (1 if pos.y() > r.center().y() else 0)
        else:
            insert_at = model.rowCount()

        src = self._drag_src
        self._drag_src = -1

        dst = insert_at - 1 if src < insert_at else insert_at
        dst = max(model.first_extra_row(), dst)
        model.move_item(src, dst)
        event.accept()


# ============================================================================
# 弹出层（下拉列表容器）
# ============================================================================
class OptionPopup(QWidget):
    def __init__(self, model: OptionListModel, parent=None):
        super().__init__(parent, Qt.Popup)
        self.setObjectName("OptionPopup")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(STYLE_POPUP)

        self._model = model

        self._view = OptionListView(self)
        self._view.setModel(model)
        self._delegate = OptionDelegate(self._view)
        self._view.setItemDelegate(self._delegate)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self._view)

        # 交互
        self._view.clicked.connect(self._on_clicked)
        self._delegate.editRequested.connect(self._view.edit)
        self._delegate.deleteRequested.connect(self._on_delete)
        model.rowsInserted.connect(self._adjust_size)
        model.rowsRemoved.connect(self._adjust_size)

    # ---------------- 交互 ----------------
    def _on_clicked(self, index):
        if not index.isValid():
            return
        name = index.data(OptionListModel.NameRole)
        self._model.set_current(name)
        self.hide()

    def _on_delete(self, index):
        self._model.remove_row(index.row())
        self._adjust_size()

    # ---------------- 布局 ----------------
    def _adjust_size(self, *args):
        rows = self._model.rowCount()
        h = min(rows * OptionDelegate.ROW_H + 8, 340)
        self._view.setFixedHeight(max(OptionDelegate.ROW_H + 8, h))

    def show_for(self, combo: QWidget):
        # 高亮当前值对应的行
        cur = self._model.current_value()
        target_row = self._model.row_of_name(cur) if cur is not None else 0
        if target_row < 0:
            target_row = 0
        self._view.setCurrentIndex(self._model.index(target_row))

        self._adjust_size()
        self.setFixedWidth(max(combo.width(), 200))
        self.adjustSize()

        pos = combo.mapToGlobal(QPoint(0, combo.height() + 2))
        screen = combo.screen().availableGeometry()
        if pos.y() + self.height() > screen.bottom():
            pos = combo.mapToGlobal(QPoint(0, -self.height() - 2))
        self.move(pos)
        self.show()


# ============================================================================
# 控件本体：可管理生命周期的 ComboBox
# ============================================================================
class EditableComboBox(QWidget):
    """
    一个 ComboBox 超集：
    - 默认候选只读，只能被选择
    - 额外候选可新增、重命名、删除、拖拽排序
    """

    currentChanged = Signal(object)   # str 或 None

    def __init__(self, defaults=None, extras=None, parent=None):
        super().__init__(parent)
        self.setObjectName("EditableComboBox")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(30)
        self.setMinimumWidth(180)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

        self._model = OptionListModel(defaults, extras, self)
        self._popup = OptionPopup(self._model, self)

        self._model.currentChanged.connect(self.currentChanged)
        self._model.currentChanged.connect(lambda _: self.update())

    # ---------------- 对外 API ----------------
    def current_value(self):
        return self._model.current_value()

    def set_current_value(self, name):
        self._model.set_current(name)

    def add_option(self, name: str) -> bool:
        """新增一个额外候选；外部按钮调用"""
        return self._model.add_option(name)

    def remove_option(self, name: str) -> bool:
        return self._model.remove_option(name)

    def rename_option(self, old: str, new: str) -> bool:
        return self._model.rename_option(old, new)

    def default_options(self):
        return [it.name for it in self._model._items
                if it.name is not None and not it.extra]

    def extra_options(self):
        return [it.name for it in self._model._items if it.extra]

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        r = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 5, 5)

        p.fillPath(path, QColor("#2b2d31"))

        border = QColor("#4a8cff") if (self.hasFocus() or self._popup.isVisible()) \
            else QColor("#3f4147")
        p.setPen(QPen(border, 1))
        p.drawPath(path)

        # 文本
        value = self.current_value()
        text = value if value else "（未选择）"
        color = QColor("#e6e6e6") if value else QColor("#6b6e76")
        p.setPen(color)
        text_rect = self.rect().adjusted(10, 0, -26, 0)
        fm = p.fontMetrics()
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(text, Qt.ElideRight, text_rect.width()))

        # 箭头
        ax, ay = self.width() - 14, self.height() // 2
        pen = QPen(QColor("#9aa0a8"), 1.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(ax - 4, ay - 2, ax, ay + 2)
        p.drawLine(ax, ay + 2, ax + 4, ay - 2)

    # ---------------- 交互 ----------------
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus()
            self._popup.show_for(self)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Down, Qt.Key_Space, Qt.Key_Return):
            self._popup.show_for(self)
            return
        super().keyPressEvent(event)


# ============================================================================
# Demo
# ============================================================================
class Demo(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("可管理生命周期的 ComboBox")
        self.resize(440, 180)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)

        row = QHBoxLayout()
        self.combo = EditableComboBox(
            defaults=["红色", "绿色", "蓝色"],
            extras=["浅灰", "深灰"],
        )
        self.combo.currentChanged.connect(self._on_current_changed)

        self.btn_add = QPushButton("新增候选")
        self.btn_add.clicked.connect(self._on_add)

        row.addWidget(self.combo, 1)
        row.addWidget(self.btn_add)
        lay.addLayout(row)

        self.label = QLabel("当前值：None")
        lay.addWidget(self.label)
        lay.addStretch(1)

    def _on_current_changed(self, value):
        self.label.setText(f"当前值：{value!r}")

    def _on_add(self):
        text, ok = QInputDialog.getText(self, "新增额外候选", "名称：")
        if not ok:
            return
        if not self.combo.add_option(text):
            self.label.setText("新增失败：名称为空或已存在")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    w = Demo()
    w.show()
    sys.exit(app.exec())
