#
"""设置页的**最简实现**：完全照搬 ``dual_render_delegate`` 自带演示页的搭法。

为什么单独写一份
================

线上版本（:class:`albuswall.ui.setting.view.SettingView`）在这套原装搭法之外还做了
不少事：自定义 ``QStandardItemModel`` 子类、显式 ``setPalette``、自己的
``GRID_QSS``、段标题行、搜索框。排错时这些都可能成为变量，于是这里做一份**只剩
原装零件**的版本，用来回答一句话：

    同样的数据，用 delegate 演示页那套原样搭起来，选中 / 悬停时会不会一样被盖？

搭法和 ``build_demo_view`` 一一对应（可以逐行对照）：

=================================  ==========================================
演示页                             这里
=================================  ==========================================
``GridTable()``                    ``GridTable(self)``（不子类化）
``view.setStyleSheet(DEMO_QSS)``   同一份 ``DEMO_QSS``（**不掺**窗口主题）
``QStandardItemModel``             ``QStandardItemModel``
``item.setData({...}, DataRole)``  ``{"name": 点号名, "value": 值文本}``
``item.setData(layout_at(row), LayoutRole)``  固定的 ``SETTINGS_LAYOUT``
=================================  ==========================================

刻意**没有**的东西：搜索框、段标题、页头 / 页脚、脏标记、写回。只留
:meth:`set_entries`（presenter 灌数据）与两个信号（presenter 要接）。

要回到正式版：把 :mod:`albuswall.ui.window.settings_page` 里的 import 换回
``SettingView`` 即可（那边留着注释掉的旧行）。
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QVBoxLayout,
    QWidget,
)

from ..widgets.delegate import (
    DEMO_QSS,
    GRID_COLS,
    KIND_INPUT,
    KIND_LABEL,
    VARIANT_VALUE,
    DataRole,
    GridSpec,
    GridTable,
    LayoutRole,
)
from . import _paint_trace
from .entries import SettingEntry
from .render_mode import current_mode, install_grab_painter, make_row_widget

__all__ = ["DEMO_QSS", "SETTINGS_LAYOUT", "SETTINGS_QSS", "MinimalSettingView"]

#: 排错用的第二个外观：**原装搭法 + 透明底深色字**。
#:
#: ``DEMO_QSS`` 里 ``QTableView { background: #FFFFFF }`` 是**不透明的白** —— 贴在
#: 深色浮层上就是"一整块白"。这个变体只改三件事（底透明、字浅色、选中淡蓝），
#: 用来区分"看到的是演示页的白底"还是"内容真的被盖住了"。
#: 开关：``ALBUSWALL_SETTINGS_STYLE=dark``（默认 ``demo`` = 原装）。
DARK_QSS = DEMO_QSS + """
QTableView {
    background: transparent;
    color: rgba(238, 238, 238, 0.95);
    selection-background-color: rgba(0, 122, 255, 0.28);
    selection-color: #FFFFFF;
    alternate-background-color: rgba(255, 255, 255, 0.08);
}
QLineEdit, QPlainTextEdit { color: rgba(238, 238, 238, 0.95); }
QLabel[variant="caption"], QLabel[variant="value"] { color: rgba(238, 238, 238, 0.92); }
QLabel[variant="group"] { color: rgba(120, 200, 255, 0.95); }
"""


def settings_qss() -> str:
    """当前用哪份样式表（``ALBUSWALL_SETTINGS_STYLE=demo|dark``）。"""
    import os

    style = os.environ.get("ALBUSWALL_SETTINGS_STYLE", "demo").strip().lower()
    return DARK_QSS if style == "dark" else DEMO_QSS


#: 当前生效的样式表（模块级取一次，方便 ``--style`` 现场对比）。
SETTINGS_QSS = settings_qss()

#: 名字（左，4 列）+ 值（右，8 列）—— 每行同一套版位，不做类型分派。
SETTINGS_LAYOUT: tuple[GridSpec, ...] = (
    GridSpec("name", 0, 0, 4, 1, KIND_LABEL, variant=VARIANT_VALUE),
    GridSpec("value", 4, 0, GRID_COLS - 4, 1, KIND_INPUT),
)


class MinimalSettingView(QWidget):
    """设置页原装搭法版：``GridTable`` + ``QStandardItemModel`` + ``DEMO_QSS``。"""

    #: presenter 接的"重读一遍"（最简版没有页头按钮，留着接口）。
    reload_requested = Signal()
    #: presenter 接的"某项被改成了新值"（最简版不开编辑器，所以永不发）。
    value_edited = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SettingSetting")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # —— 原装零件，一个都不改 ——
        self.list_view = GridTable(self)
        self.list_view.setObjectName("SettingGrid")
        # 列宽必须**恒等于视口宽**：栅格是按 ``option.rect.width()/12`` 算的，列只要
        # 比视口宽一点，右边的子部件就落到可视区外面 —— 表现就是"选中后内容不见了
        # （超出渲染范围被裁切）"。这两条一起钉住它。
        self.list_view.horizontalHeader().setStretchLastSection(True)
        self.list_view.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.list_view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 只保留"明确要改"的触发方式：``GridTable`` 默认还带 ``AnyKeyPressed`` ——
        # 在表格里随便按一个键就会开出一个编辑器盖在那一行上（选中/悬停时尤其像
        # "内容被白色盖掉了"）。设置页读多写少，不需要它。
        self.list_view.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked)
        self.list_view.setStyleSheet(SETTINGS_QSS)  # 原装那份 / 透明底变体
        if current_mode() == "grab":
            # 让离屏组件改成"grab 成 pixmap 再贴"（render() 在部分平台上不落笔）
            install_grab_painter(self.list_view.render_delegate)
        # （见模块头的 DARK_QSS：ALBUSWALL_SETTINGS_STYLE=dark 换成透明底）
        outer.addWidget(self.list_view, 1)

        # 排错开关：滚动时强制整块重画（绕过 Qt 的滚动 blit 优化）。
        # 若"内容画到别处/偏移"只在滚动后出现，打开它能立刻验证是不是 blit 的问题。
        import os

        if os.environ.get("ALBUSWALL_SETTINGS_FULL_REPAINT", "").strip() not in ("", "0"):
            self.list_view.verticalScrollBar().valueChanged.connect(
                self.list_view.viewport().update)

        self.model: QStandardItemModel = QStandardItemModel(self)
        self.list_view.setModel(self.model)
        self._entries: list[SettingEntry] = []

        # 排错用：``ALBUSWALL_TRACE_SETTINGS_PAINT=1`` 时把绘制流程打进日志 +
        # 打开看门狗（墨量骤降时自动把现场存下来，见 ``_paint_trace``）。
        if _paint_trace.enabled():
            _paint_trace.install()
            self.watchdog = _paint_trace.PaintWatchdog(self, parent=self)

    # ------------------------------------------------------------------ #
    # 数据入口（presenter 调的）
    # ------------------------------------------------------------------ #
    def set_entries(self, entries: Sequence[SettingEntry]) -> None:
        """整表替换：重新造一个模型（和演示页 ``build_demo_model`` 同一套写法）。

        ``ALBUSWALL_SETTINGS_RENDER=native`` 时改走**真子控件**：
        每行 ``setIndexWidget`` 一个 :class:`~.render_mode.NativeRow`，布局与绘制
        全交给 Qt —— 这是"离屏 ``render()`` 画不出来"的环境的兜底（和编辑器能正常
        显示是同一套机制）。
        """
        model = QStandardItemModel(self)
        for entry in entries:
            item = QStandardItem()
            item.setData(
                {"name": entry.name, "value": entry.value_text}, DataRole)
            item.setData(SETTINGS_LAYOUT, LayoutRole)
            model.appendRow(item)
        self._entries = list(entries)
        self.model = model
        self.list_view.setModel(model)              # 原装行为：默认选中第 0 行
        self._native_rows: list = []
        if current_mode() == "native":
            self._install_native_rows()

    # ------------------------------------------------------------------ #
    # native 渲染：每行塞真控件
    # ------------------------------------------------------------------ #
    def _install_native_rows(self) -> None:
        dark = SETTINGS_QSS is DARK_QSS
        for row, entry in enumerate(self._entries):
            widget = make_row_widget(entry.name, entry.value_text, self.list_view,
                                     dark=dark)
            self.list_view.setIndexWidget(self.model.index(row, 0), widget)
            self._native_rows.append(widget)

    @property
    def native_rows(self) -> tuple:
        """native 模式下的行控件（其它模式为空）。"""
        return tuple(self._native_rows)

    @property
    def entries(self) -> tuple[SettingEntry, ...]:
        """当前装着的数据（顺序 = 行号）。"""
        return tuple(self._entries)

    def row_of(self, name: str) -> int:
        """点号名 → 行号；没有 → ``-1``。"""
        for row, entry in enumerate(self._entries):
            if entry.name == name:
                return row
        return -1

    # ------------------------------------------------------------------ #
    # 焦点 / 文案（页面容器要的两条）
    # ------------------------------------------------------------------ #
    def focus_first(self) -> bool:
        """焦点落在表格上（最简版没有搜索框）。"""
        if not self._entries:
            return False
        self.list_view.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def retranslate_ui(self) -> None:
        """没有文案要换（标题 / 提示都不在这版里）。"""

    # ------------------------------------------------------------------ #
    # 观测（测试 / 调试用）
    # ------------------------------------------------------------------ #
    @property
    def delegate(self):
        """表单的绘制委托（原装 ``DualRenderDelegate``）。"""
        return self.list_view.render_delegate
