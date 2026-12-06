# -*- coding: utf-8 -*-
"""复合字段控件：一个「组件」由几个基础控件拼成时用的容器。

它们被**离屏渲染器和真编辑器共用同一份实现**（区别只有父对象和焦点），所以
只要 ``resize()`` 之后布局是对的，两边的视觉就一致，点开编辑不会跳。

五个字段分别对应「一个基础控件表达不了」的几类输入：

``SliderField``     滑块 + 右侧数值 —— 拖动过程中不提交，松手才发 ``released``
``CandidateField``  勾选框切模式 + 候选下拉 + 自定义输入 —— 值是一段文本
``RadioField``      一组单选按钮 —— 选中即发 ``chosen``
``ColorField``      色值文本 + 可点色块（拾色对话框）—— 改完发 ``committed``
``PathField``       路径文本 + 浏览按钮 —— 选完 / 改完都发 ``committed``
``RawPathField``    原文路径 + 「⇄」解析预览 + 浏览按钮 —— 同上，编辑的是原文

外加 ``SeparatorLine``：纯装饰的 1px 分割线（没有值，不可点）。

这里刻意**没有**做拾色对话框、文件对话框的模态流程以外的花活：浏览动作是一个
可注入的回调（默认 ``QFileDialog``），测试里换成假实现就能离线跑。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pathlib import Path

from .spec import BROWSE_DIR, BROWSE_FILE, BROWSE_NAME

#: 带内"小按钮"（色块、浏览按钮）的统一边长：它们属于内容，不属于格子。
AFFORDANCE = 20
#: 复合控件内部件之间、选项之间的**唯一**间距（视觉上"松紧"一致）。
SPACING = 6

#: 浏览按钮的回调签名：``(parent, mode) -> 选中的路径或空串``。
#:
#: ``mode`` 就是 :attr:`~.spec.GridSpec.browse`：``"dir"`` 选目录、``"file"`` 选文件。
#: 一个回调服务两种路径，所以"目录 / 文件"不是两个控件，只是同一格点开的对话框不同。
BrowseCallback = Callable[[QWidget, str], str]

#: 拾色按钮的回调签名：``(parent, 当前色值) -> 选中的色值或空串``。
ColorPick = Callable[[QWidget | None, str], str]


def choose_path(
        parent: QWidget | None = None,
        mode: str = BROWSE_FILE,
) -> str:
    """默认的浏览实现：``mode=BROWSE_DIR`` 选目录，否则选文件（都是模态对话框）。

    ``mode=BROWSE_NAME`` 是同一支文件对话框，但只留文件名（值是"一个名字"时，
    绝对路径拼进 ``${path:...}/${files:...}`` 那样的模板就错了）。

    取消 / 没选都是空串 —— 调用方据此判断"没变"，不把空串当值写回去。
    """
    if mode == BROWSE_DIR:
        return QFileDialog.getExistingDirectory(parent, "选择目录")
    path, _filter = QFileDialog.getOpenFileName(parent, "选择文件")
    if mode == BROWSE_NAME:
        return Path(path).name if path else ""
    return path


def choose_color(parent: QWidget | None, current: str) -> str:
    """默认的拾色实现（模态取色对话框）；取消返回空串。"""
    color = QColorDialog.getColor(QColor(current), parent, "选择颜色")
    return color.name() if color.isValid() else ""


def fit_to_band(widget: QWidget) -> None:
    """把**直接子控件**的高度收进容器高度。

    容器被 ``resize()`` 成格子给的那条带之后，布局并不会自动跟着缩：子控件
    仍按自己的 ``minimumSizeHint`` 排（``QToolButton`` 要 38px），于是会**溢出
    这条带** —— 画出来就是"按钮被切掉半截"。压到带高之后，一行里所有控件都在
    同一条水平线上，谁也不比谁高。

    离屏渲染器与真编辑器共用这一份实现（编辑器被 ``setGeometry`` 时同样会走
    ``resizeEvent``），所以点开编辑不会跳。
    """
    layout = widget.layout()
    if layout is None:
        return
    limit = widget.height()
    for index in range(layout.count()):
        child = layout.itemAt(index).widget()
        if child is None:
            continue
        if child.minimumHeight() == child.maximumHeight():
            continue  # 定尺寸的子控件（色块、小按钮）保持自己的边长
        # 高度**顶满这条带**：子控件自己不撑满时，它内部文字的垂直居中基准会
        # 和"顶满"的控件差 1~2px，一行里就会看出高低。
        child.setMinimumHeight(limit)
        child.setMaximumHeight(limit)


class FittedField(QWidget):
    """子控件高度永远跟着容器走的复合控件基类（见 :func:`fit_to_band`）。"""

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        fit_to_band(self)


class SeparatorLine(QWidget):
    """一条垂直居中的横线（1px，随格子拉伸）。

    颜色默认用调色板里的 Window 刷出来（``autoFillBackground``），**不写自带
    样式表** —— 这样 QSS 里 ``QFrame#dualSeparatorLine { background-color: ... }``
    能覆盖它；自带样式表的控件是覆盖不掉的。
    """

    #: 分割线内部 QFrame 的 objectName（QSS 用它定位：``QFrame#dualSeparatorLine``）。
    LINE_NAME = "dualSeparatorLine"

    def __init__(self, parent: QWidget | None = None, color: str = "#d0d0d0") -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        line = QFrame(self)
        line.setObjectName(self.LINE_NAME)
        line.setFixedHeight(1)
        line.setAutoFillBackground(True)
        palette = line.palette()
        palette.setColor(QPalette.Window, QColor(color))
        line.setPalette(palette)
        layout.addStretch(1)
        layout.addWidget(line)
        layout.addStretch(1)
        self.line = line


class SliderField(FittedField):
    """滑块 + 右侧数值；:attr:`released` 只是「松手了」的通知。

    提交由组件的编辑器失焦来触发：点滑槽时 Qt 不一定发 ``sliderReleased``，
    只认它会让「点一下」这种操作改不了值。
    """

    released = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING)

        self.slider = QSlider(Qt.Horizontal, self)
        self.value_label = QLabel(self)
        self.value_label.setMinimumWidth(AFFORDANCE + 8)
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label, 0)

        self.slider.valueChanged.connect(self._sync_label)
        self.slider.sliderReleased.connect(self.released)

    def _sync_label(self, value: int) -> None:
        self.value_label.setText(str(value))

    def set_limits(self, limits: tuple[float, float], step: float) -> None:
        self.slider.setRange(int(limits[0]), int(limits[1]))
        self.slider.setSingleStep(max(1, int(step)))

    def value(self) -> int:
        return int(self.slider.value())

    def setValue(self, value: object) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        try:
            self.slider.setValue(int(round(float(value))))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self.slider.setValue(0)


class CandidateField(FittedField):
    """**默认候选 + 自定义**：``[✓ 自定义] [候选 ▾] [自定义值 ____]``。

    两档模式（见 :data:`~.spec.KIND_CANDIDATE`）：

    * **候选模式**（勾选框不勾）：下拉可用、就是值；输入框禁用并清空 ——
      它是"另一档"的入口，此刻不该有内容；
    * **自定义模式**（勾选框勾上）：输入框可用、就是值；下拉禁用（停在最后一次
      的候选上，作为"从这里改起"的起点）。

    勾上的瞬间会把候选文本**搬进**输入框（空的时候才搬）：从「深色」改成一个
    近似的自定义值，比从一片空白开始改省事。勾回去则清空输入框 —— 值回到候选。

    模式**不存**：:meth:`set_value` 每次按"文本在不在候选里"重新判定，所以格子
    重画、换布局、换数据之后模式不会漂（同一份值永远长成同一个样子）。
    """

    #: 用户切换了模式（勾上 / 取消「自定义」）。
    mode_switched = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING)

        self.custom = QCheckBox("自定义", self)
        self.custom.setToolTip("勾上 = 自己填；不勾 = 用左边的候选")
        self.combo = QComboBox(self)
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.edit = QLineEdit(self)
        self.edit.setFrame(False)

        layout.addWidget(self.custom, 0)
        layout.addWidget(self.combo, 1)
        layout.addWidget(self.edit, 1)

        self.custom.toggled.connect(self._on_mode)
        self._options: tuple[str, ...] = ()
        self._sync_enabled()

    # ------------------------------------------------------------- 选项 --
    @property
    def options(self) -> tuple[str, ...]:
        return self._options

    @staticmethod
    def _sync_items(combo: QComboBox, options: tuple[str, ...]) -> None:
        """选项只在变了的时候重建（和 ``ComboComponent`` 同一套做法）。"""
        current = tuple(combo.itemText(i) for i in range(combo.count()))
        if current == tuple(options):
            return
        combo.clear()
        combo.addItems(list(options))

    def set_options(self, options: tuple[str, ...]) -> None:
        """候选清单。空 = 只有自定义这一档（下拉与勾选框都收起来）。"""
        self._options = tuple(options)
        self._sync_items(self.combo, self._options)
        has_options = bool(self._options)
        self.custom.setVisible(has_options)
        self.combo.setVisible(has_options)
        if not has_options:
            with QSignalBlocker(self.custom):
                self.custom.setChecked(True)
        self._sync_enabled()

    def set_custom_text(self, text: str) -> None:
        """勾选框右侧的文字（``GridSpec.text``；空 = 「自定义」）。"""
        self.custom.setText(text or "自定义")

    # --------------------------------------------------------------- 值 --
    def set_value(self, value: object) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        """按值定模式（值在候选里 = 候选模式，否则自定义模式）。"""
        text = "" if value is None else str(value)
        in_options = bool(self._options) and text in self._options
        if self._options:
            index = self.combo.findText(text)
            self.combo.setCurrentIndex(index if index >= 0 else 0)
        # 先静默设模式，再写文本：``_on_mode`` 会搬 / 清输入框，顺序反了就白写
        with QSignalBlocker(self.custom):
            self.custom.setChecked(not in_options)
        self.edit.setText("" if in_options else text)
        self._sync_enabled()

    def value(self) -> str:
        """当前值：自定义模式读输入框，候选模式读下拉。"""
        if self.custom.isChecked() or not self._options:
            return self.edit.text()
        return self.combo.currentText()

    # ------------------------------------------------------------- 模式 --
    def _on_mode(self, checked: bool) -> None:
        """勾上 = 从当前的候选改起；取消 = 丢掉自定义文本（值回到候选）。"""
        if checked:
            if not self.edit.text():
                self.edit.setText(self.combo.currentText())
        else:
            self.edit.clear()
        self._sync_enabled()
        self.mode_switched.emit(checked)

    def _sync_enabled(self) -> None:
        """两档互斥：用着的那个可编辑，另一个禁用（并给出为什么按不动）。"""
        custom = self.custom.isChecked() or not self._options
        self.combo.setEnabled(not custom)
        self.edit.setEnabled(custom)
        self.edit.setPlaceholderText("" if custom else "勾上「自定义」后可填")


class RadioField(FittedField):
    """一组单选按钮；选中即发 ``chosen``。"""

    chosen = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(SPACING)
        self._group = QButtonGroup(self)
        self._buttons: list[tuple[QRadioButton, str]] = []
        self._options: tuple[str, ...] = ()

    @property
    def options(self) -> tuple[str, ...]:
        return self._options

    def set_options(self, options: tuple[str, ...]) -> None:
        """重建按钮组（选项没变就什么都不做）。"""
        if tuple(options) == self._options:
            return
        for button, _value in self._buttons:
            self._group.removeButton(button)
            self._layout.removeWidget(button)
            button.deleteLater()
        self._buttons = []
        self._options = tuple(options)
        for text in self._options:
            button = QRadioButton(text, self)
            self._group.addButton(button)
            self._layout.addWidget(button)
            button.toggled.connect(self._on_toggled)
            self._buttons.append((button, text))

    def _on_toggled(self, checked: bool) -> None:
        if checked:
            self.chosen.emit()

    def value(self) -> str | None:
        for button, text in self._buttons:
            if button.isChecked():
                return text
        return None

    def setValue(self, value: object) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        for button, text in self._buttons:
            button.setChecked(text == value)


class ColorField(FittedField):
    """色值文本 + **可点的色块**（点它开拾色对话框）；文本改完也发 ``committed``。

    色块既是预览也是按钮：屏幕上那一小块颜色就是"颜色选择器"的入口，
    和路径字段的 ``…``（浏览文件）一眼能分开。
    """

    committed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        pick: ColorPick | None = None,
    ) -> None:
        super().__init__(parent)
        self._pick: ColorPick = pick or choose_color
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING)

        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.swatch = QToolButton(self)
        self.swatch.setFixedSize(AFFORDANCE, AFFORDANCE)
        self.swatch.setToolTip("选择颜色")
        # 色块是编辑器里的功能按钮，同样不许抢焦点（见 PathField.button 的说明）
        self.swatch.setFocusPolicy(Qt.NoFocus)

        layout.addWidget(self.edit, 1)
        layout.addWidget(self.swatch, 0)

        self.edit.textChanged.connect(self._sync_swatch)
        self.edit.editingFinished.connect(self.committed)
        self.swatch.clicked.connect(self.pick_color)
        #: 取色对话框开着时为 True（模态期间焦点在对话框上，别急着提交）
        self.picking = False
        self._sync_swatch("")

    def _sync_swatch(self, text: str) -> None:
        color = QColor.fromString(text.strip()) if text.strip() else QColor()
        if color.isValid():
            self.swatch.setStyleSheet(
                f"QToolButton {{ background-color: {color.name()};"
                " border: 1px solid #888; border-radius: 2px; }"
            )
        else:
            self.swatch.setStyleSheet(
                "QToolButton { background-color: transparent;"
                " border: 1px dashed #c00; border-radius: 2px; }"
            )

    def pick_color(self) -> None:
        """打开拾色对话框；选中了才改文本并发 ``committed``。"""
        self.picking = True
        try:
            chosen = self._pick(self, self.edit.text())
        finally:
            self.picking = False
        if not chosen:
            return
        self.edit.setText(chosen)
        self.committed.emit()

    def text(self) -> str:
        return self.edit.text()

    def setText(self, text: str) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        self.edit.setText(text)


class PathField(FittedField):
    """路径文本 + 浏览按钮；选完 / 改完都发 ``committed``。

    浏览按钮开哪种对话框由 :meth:`set_mode` 定（目录 / 文件）：两种路径共用这一个
    字段，不为它们再拆一个类。
    """

    committed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        browse: BrowseCallback | None = None,
    ) -> None:
        super().__init__(parent)
        self._browse: BrowseCallback = browse or choose_path
        #: 浏览方式（:data:`~.spec.BROWSE_DIR` / :data:`~.spec.BROWSE_FILE`）
        self.mode: str = BROWSE_FILE
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING)

        self.edit = QLineEdit(self)
        self.edit.setFrame(False)
        self.button = QToolButton(self)
        self.button.setText("…")
        # 裸态按钮：平时只是内容列右端的一个 "…"，和色块同一套"小按钮"语言
        self.button.setAutoRaise(True)
        self.button.setFixedHeight(AFFORDANCE)
        # 编辑器里的功能按钮不抢焦点：抢走的后果是输入框失焦 → 提交 → 编辑器被关掉，
        # 于是"按了按钮却什么都没发生"（见 RawPathField 的 ⇄）。
        self.button.setFocusPolicy(Qt.NoFocus)

        layout.addWidget(self.edit, 1)
        layout.addWidget(self.button, 0)

        self.set_mode(BROWSE_FILE)
        self.edit.editingFinished.connect(self.committed)
        self.button.clicked.connect(self.browse)
        #: 浏览对话框开着时为 True（模态期间焦点在对话框上，别急着提交）
        self.browsing = False

    def set_mode(self, mode: str) -> None:
        """这一格点开的是目录还是文件（按钮提示跟着变）。"""
        self.mode = mode or BROWSE_FILE
        self.button.setToolTip({
            BROWSE_DIR: "浏览目录",
            BROWSE_NAME: "浏览文件（只写入文件名）",
        }.get(self.mode, "浏览文件"))

    def browse(self) -> None:
        """打开浏览动作；选中了才改文本并发 ``committed``。"""
        self.browsing = True
        try:
            chosen = self._browse(self, self.mode)
        finally:
            self.browsing = False
        if not chosen:
            return
        self.edit.setText(chosen)
        self.committed.emit()

    def text(self) -> str:
        return self.edit.text()

    def setText(self, text: str) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        self.edit.setText(text)


class RawPathField(PathField):
    """**原文**路径 + 「⇄」解析预览 + 浏览按钮。

    和 :class:`PathField` 是同一个形状，多一个「⇄」：它不换控件，只把**同一个**
    输入框切到解析后的文本（只读）—— 原文 ``${path:config}/theme`` 到底落到哪个绝对
    路径，不用离开这一格就能看一眼，再按回来继续改原文。所以：

    * 输入框里平时是**原文**，编辑 / 浏览写的也是原文（模板、相对名都原样保留）；
    * 「⇄」切到解析后文本时输入框与浏览按钮都禁用（那一态没有可编辑的东西）；
    * :meth:`text` 永远给原文 —— 无论当前显示的是哪一态，提交的都是原文。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        browse: BrowseCallback | None = None,
    ) -> None:
        self._raw = ""
        self._resolved = ""
        super().__init__(parent, browse=browse)

        self.swap = QToolButton(self)
        self.swap.setText("⇄")
        self.swap.setAutoRaise(True)
        self.swap.setFixedHeight(AFFORDANCE)
        # 同上：⇄ 一抢焦点，输入框就 editingFinished → 提交 → 编辑器关掉，
        # 用户看到的是"切换没生效"（值也没变，因为提交的是原文）。
        self.swap.setFocusPolicy(Qt.NoFocus)
        self.swap.setToolTip("看解析后的完整路径（再按一下回到原文）")
        # 摆在输入框与浏览按钮之间：读的时候」原文 → 解析后」是一条线
        layout = self.layout()
        assert isinstance(layout, QHBoxLayout)
        layout.insertWidget(1, self.swap, 0)
        self.swap.clicked.connect(self.toggle)

        #: 当前显示的是不是解析后文本（``False`` = 原文）
        self.swapped = False
        # 输入框是**唯一**的编辑面：在原文那一态敲的字要立刻成为原文（提交时读的就是
        # 它），否则"改完没生效"——预览态只读，不会写回 `_raw`。
        self.edit.textChanged.connect(self._on_edited)

    def _on_edited(self, text: str) -> None:
        if not self.swapped:
            self._raw = text

    def set_texts(self, raw: str, resolved: str = "") -> None:
        """原文与它的解析结果（``resolved`` 为空 = 没有可预览的解析结果）。"""
        self._raw = raw
        self._resolved = resolved
        self.swapped = False
        self._show()

    def _show(self) -> None:
        """按当前状态把文本放进那个**唯一**的输入框。"""
        preview = self.swapped and bool(self._resolved)
        self.edit.setText(self._resolved if preview else self._raw)
        self.edit.setReadOnly(preview)
        self.button.setEnabled(not preview)
        self.swap.setEnabled(bool(self._resolved) and self._raw != self._resolved)

    def toggle(self) -> None:
        """在「原文」与「解析后」之间切；切的是显示，不是值。"""
        if not self._resolved:
            return
        self.swapped = not self.swapped
        self._show()

    def text(self) -> str:
        """原文 —— 无论当前显示哪一态（解析预览不可编辑，也不参与提交）。"""
        return self._raw

    def setText(self, text: str) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        self.set_texts(text)

    def browse(self) -> None:
        """浏览只改原文；写进输入框的也是原文（不替用户换算成模板）。"""
        if self.swapped:            # 解析预览那一态没有可编辑的东西
            return
        self.browsing = True
        try:
            chosen = self._browse(self, self.mode)
        finally:
            self.browsing = False
        if not chosen:
            return
        self._raw = chosen
        self._show()
        self.committed.emit()
