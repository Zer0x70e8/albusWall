import sys
import signal
from dataclasses import dataclass

from PySide6.QtCore import QPersistentModelIndex, QRect, QSize, Qt
from PySide6.QtGui import (
    QFontMetrics, QPalette, QPen, QRegion, QStandardItem, QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QHeaderView, QLabel, QLineEdit,
    QStyle, QStyledItemDelegate, QTableView, QWidget,
)

# ---- 自定义 Role ----
DataRole = Qt.UserRole
LayoutRole = Qt.UserRole + 1


@dataclass(frozen=True)
class GridSpec:
    """一个子部件的栅格布局描述。"""
    field: str              # 从 DataRole 的 dict 里取哪个 key
    col: int                # 起始列（0 起，横向共 GRID_COLS 列）
    row: int = 0            # 起始行（0 起）
    w: int = 1              # 横向占几列
    h: int = 1              # 纵向占几行
    kind: str = "input"     # "input" -> QLineEdit 渲染；"label" -> QLabel 渲染


class DualRenderDelegate(QStyledItemDelegate):
    GRID_COLS = 12          # 横向栅格数
    GRID_ROW_H = 36         # 每个纵向栅格单位的最小像素高
    PAD = 4                 # 子部件四周内边距

    # 离屏渲染器自己的样式。表格上的 QSS 不会作用于它（它不是表格的子控件），
    # 所以这里只保留"透明背景 + 无边框"，颜色一律由 paint() 里的调色板决定。
    # 注意不要把 :focus 写进来：渲染器永远不该有焦点。
    RENDERER_QSS = """
    QLineEdit { background: transparent; border: none; }
    """

    @staticmethod
    def _as_offscreen_renderer(w: QWidget) -> QWidget:
        """把一个控件改造成"只能用来 render() 的离屏渲染器"。

        三条都是必须的，缺一条就会出 bug：

        * 无父对象：控件不进视图的子控件树。挂在视图下面时，delegate 只 resize
          不 move，它的几何位置始终是父控件的 (0,0)，于是 Qt 正常绘制子控件的
          路径会把它（连同最后一次 setText 的内容）画在视图左上角，
          也就是第一个单元格上——这就是"左上角多出文本"的来源。
        * NoFocus：WA_DontShowOnScreen 只挡"上屏"，挡不住焦点链。控件一旦拿到
          焦点，QLineEdit::paintEvent 就会画 caret 并启动 blink timer；
          而所有格子共用这一个实例，于是每个格子的画面里都有光标，
          并且跟着它一起闪。
        * 从不 show()：render() 并不需要它，ensurePolished() + resize() 就够；
          反而 show() 会真的建一个不可见窗口，可能抢激活、干扰 lastWindowClosed。
        """
        w.setAttribute(Qt.WA_DontShowOnScreen, True)
        w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        w.setFocusPolicy(Qt.NoFocus)
        return w

    def __init__(self, parent=None):
        super().__init__(parent)

        self._lineedit = self._as_offscreen_renderer(QLineEdit())
        self._lineedit.setFrame(False)
        self._lineedit.setStyleSheet(self.RENDERER_QSS)

        self._label = self._as_offscreen_renderer(QLabel())
        self._label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)

        self._edit_spec: GridSpec | None = None   # 当前正在编辑的子部件
        # QAbstractItemView 不会在 option.state 里带 State_Editing，
        # 所以"正在编辑的格子要让位给真实 editor"这件事只能自己记。
        self._editing_index = QPersistentModelIndex()
        self.show_grid = False                     # 调试图层：显示栅格线

    # ---------------- 排版计算 ----------------
    def layout_of(self, index):
        return index.data(LayoutRole) or []

    @staticmethod
    def row_units(layout):
        return max((s.row + s.h for s in layout), default=1)

    def spec_rect(self, cell_rect: QRect, spec: GridSpec, row_units: int) -> QRect:
        """把 GridSpec 换算成单元格内的像素矩形（已加 PAD）。"""
        cw = cell_rect.width() / self.GRID_COLS
        ch = cell_rect.height() / row_units
        x0 = cell_rect.left() + round(spec.col * cw)
        x1 = cell_rect.left() + round((spec.col + spec.w) * cw)
        y0 = cell_rect.top() + round(spec.row * ch)
        y1 = cell_rect.top() + round((spec.row + spec.h) * ch)
        return QRect(x0, y0, x1 - x0, y1 - y0).adjusted(
            self.PAD, self.PAD, -self.PAD, -self.PAD)

    # ---------------- 绘制 ----------------
    def paint(self, painter, option, index):
        pal = option.palette
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        # 背景
        if selected:
            painter.fillRect(option.rect, pal.highlight())
        elif hovered:
            painter.fillRect(option.rect, pal.alternateBase())
        else:
            painter.fillRect(option.rect, pal.base())

        if self.show_grid:
            self._paint_grid(painter, option.rect, index)

        layout = self.layout_of(index)
        units = self.row_units(layout)
        data = index.data(DataRole) or {}
        # 正在编辑的那个单元格：它的那个子部件交给真实 editor 去画，
        # 否则两层文本会叠在一起（editor 是透明背景的）。
        editing = (self._edit_spec
                   if (self._editing_index.isValid()
                       and self._editing_index == index)
                   else None)

        text_color = (pal.color(QPalette.HighlightedText) if selected
                      else pal.color(QPalette.Text))
        base_bg = (pal.color(QPalette.Highlight) if selected
                   else pal.color(QPalette.Base))

        for spec in layout:
            if spec is editing:            # 正在编辑的那个子部件让位给真实 editor
                continue
            rect = self.spec_rect(option.rect, spec, units)
            if rect.width() <= 0 or rect.height() <= 0:
                continue

            text = str(data.get(spec.field, ""))

            # 1. 渲染：只处理尺寸/内容，位置留给后面的 render()
            if spec.kind == "label":
                p = QPalette(option.palette)
                p.setColor(QPalette.WindowText, text_color)
                self._label.setPalette(p)
                self._label.setFont(option.font)

                self._label.resize(rect.size())
                fm = QFontMetrics(option.font)
                self._label.setText(fm.elidedText(text, Qt.ElideRight, rect.width()))
                widget = self._label
            else:
                p = QPalette(option.palette)
                p.setColor(QPalette.Text, text_color)
                p.setColor(QPalette.Base, base_bg)
                self._lineedit.setPalette(p)
                self._lineedit.setFont(option.font)

                self._lineedit.resize(rect.size())
                self._lineedit.setText(text)
                # 清掉上一格留下的瞬态状态，避免选区/光标位置跨格泄漏
                self._lineedit.deselect()
                self._lineedit.setCursorPosition(0)
                widget = self._lineedit

            # 2. 显示：把控件直接画进单元格，而不是 grab() 出一张 pixmap。
            #    grab() 会再分配一块离屏缓冲（高 DPI 下还要过一道缩放），
            #    而 render() 直接沿用当前的 painter 状态（变换、裁剪、DPR）。
            widget.ensurePolished()
            painter.save()
            widget.render(painter, rect.topLeft(), QRegion(), QWidget.RenderFlag.DrawChildren)
            painter.restore()

    def _paint_grid(self, painter, rect, index):
        layout = self.layout_of(index)
        units = self.row_units(layout)
        cw = rect.width() / self.GRID_COLS
        ch = rect.height() / units

        painter.save()
        pen = QPen(Qt.lightGray, 1, Qt.DashLine)
        painter.setPen(pen)
        for c in range(1, self.GRID_COLS):
            x = rect.left() + round(c * cw)
            painter.drawLine(x, rect.top(), x, rect.bottom())
        for r in range(1, units):
            y = rect.top() + round(r * ch)
            painter.drawLine(rect.left(), y, rect.right(), y)
        painter.restore()

    # ---------------- 尺寸 ----------------
    def sizeHint(self, option, index):
        units = self.row_units(self.layout_of(index))
        return QSize(400, max(units * self.GRID_ROW_H, self.GRID_ROW_H))

    # ---------------- 命中测试 ----------------
    def hit_test(self, cell_rect, index, pos):
        layout = self.layout_of(index)
        units = self.row_units(layout)
        for spec in layout:
            if spec.kind == "label":
                continue
            if self.spec_rect(cell_rect, spec, units).contains(pos):
                return spec
        return None

    def set_edit_spec(self, spec):
        self._edit_spec = spec

    # ---------------- 编辑 ----------------
    def createEditor(self, parent, option, index):
        if self._edit_spec is None:      # 兜底：没命中任何子部件时用第一个输入栏
            layout = self.layout_of(index)
            self._edit_spec = next((s for s in layout if s.kind != "label"), None)
        self._editing_index = QPersistentModelIndex(index)
        editor = QLineEdit(parent)
        editor.setFrame(False)
        editor.setFont(option.font)
        return editor

    def destroyEditor(self, editor, index):
        self._editing_index = QPersistentModelIndex()
        self._edit_spec = None
        super().destroyEditor(editor, index)

    def setEditorData(self, editor, index):
        spec = self._edit_spec
        data = index.data(DataRole) or {}
        editor.setText(str(data.get(spec.field, "")) if spec else "")

    def setModelData(self, editor, model, index):
        spec = self._edit_spec
        if spec is None:
            return
        data = dict(index.data(DataRole) or {})
        data[spec.field] = editor.text()
        model.setData(index, data, DataRole)
        # _edit_spec / _editing_index 留到 destroyEditor 里清，
        # 这样提交之后到编辑器关闭之前，格子仍然让位给 editor。

    def updateEditorGeometry(self, editor, option, index):
        layout = self.layout_of(index)
        units = self.row_units(layout)
        spec = self._edit_spec
        if spec is None:
            spec = next((s for s in layout if s.kind != "label"), layout[0])
        editor.setGeometry(self.spec_rect(option.rect, spec, units))


class GridTable(QTableView):
    def __init__(self):
        super().__init__()
        self._delegate = DualRenderDelegate(self)
        self.setItemDelegate(self._delegate)

        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setMouseTracking(True)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.horizontalHeader().setVisible(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.DoubleClicked
                             | QAbstractItemView.SelectedClicked
                             | QAbstractItemView.AnyKeyPressed)

    def setModel(self, model):
        super().setModel(model)
        # 默认选中第一行纯粹是使用体验上的选择：
        # 它改的是 current index / selection，和键盘焦点、光标闪烁没有关系，
        # 所以这里不需要（也无法）靠 viewport().update() 去"压住"光标闪烁。
        if model and model.rowCount() > 0:
            self.setCurrentIndex(model.index(0, 0))
            self.selectRow(0)

    def _update_edit_target(self, pos):
        idx = self.indexAt(pos)
        if not idx.isValid():
            self._delegate.set_edit_spec(None)
            return
        rect = self.visualRect(idx)
        self._delegate.set_edit_spec(self._delegate.hit_test(rect, idx, pos))

    def mousePressEvent(self, e):
        self._update_edit_target(e.position().toPoint())
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self._update_edit_target(e.position().toPoint())
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        idx = self.currentIndex()
        if idx.isValid():
            layout = self._delegate.layout_of(idx)
            spec = next((s for s in layout if s.kind != "label"), None)
            self._delegate.set_edit_spec(spec)
        super().keyPressEvent(e)

    def edit(self, index, trigger, event):
        if self._delegate._edit_spec is None:
            return False
        return super().edit(index, trigger, event)


# ---------------- 演示 ----------------
def build_model():
    # 统一了栅格宽度，让 desc 始终从第 4 个栅格开始，确保视觉上绝对对齐
    layouts = [
        # 第一种：两栏
        [GridSpec("name", 0, 0, 4, 1, "input"),
         GridSpec("desc", 4, 0, 8, 1, "label")],
        # 第二种：三栏
        [GridSpec("name", 0, 0, 4, 1, "input"),
         GridSpec("desc", 4, 0, 4, 1, "label"),
         GridSpec("extra", 8, 0, 4, 1, "label")],
    ]

    model = QStandardItemModel()
    for i in range(1, 51):
        item = QStandardItem()
        item.setData({
            "name": f"配置项 {i}",
            "desc": f"这是第 {i} 项的详细描述说明信息。",
            "extra": f"备注 {i}",
        }, DataRole)
        item.setData(layouts[(i - 1) % len(layouts)], LayoutRole)
        model.appendRow(item)
    return model


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(sys.argv)

    w = GridTable()
    w.setModel(build_model())
    w.setWindowTitle("栅格自由排版 - 离屏渲染版")
    w.resize(800, 500)

    # 调试用：打开栅格线，看每个部件占用的格子
    w._delegate.show_grid = True

    w.setStyleSheet("""
    QTableView {
        color: #888888;
        selection-color: #000000;
        selection-background-color: #E0F0FF;
        outline: none;
        background: #FFFFFF;
    }
    QLineEdit {
        color: #888888;
        selection-color: #000000;
        selection-background-color: #E0F0FF;
        background: transparent;
        border: none;
    }
    /* 这一段只作用于"真正的编辑器"（createEditor 出来的那个）。
       被绘制的单元格永远没有焦点，所以不该有焦点边框。 */
    QLineEdit:focus {
        border: 1px solid #0078D7;
        border-radius: 2px;
    }
    """)

    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
