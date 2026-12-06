# -*- coding: utf-8 -*-
"""离屏渲染组件：把**真实控件**画进单元格，而不是自己用 painter 拼像素。

为什么要真控件：这套排版要的是 QSS 保真（控件自带的内边距、字体、
``QLineEdit:focus`` 边框）。自己 ``drawText`` / 走 ``QStyle`` 能画得更快，但
样式表就不作数了。

代价是「一个控件被所有格子共用」，于是状态必须每格重设。三条硬约束见
:func:`as_offscreen_renderer`，违反任意一条都会出可见的 bug（光标满屏闪、
左上角多出文本），它们不是可选的保险。

组件的五个钩子（加一种控件 = 子类化 + 在 :func:`default_components` 里登记）::

    create_widget()                  造离屏控件
    write_widget(w, value, spec)     值 -> 控件状态（离屏与编辑器共用）
    read_widget(w, spec)             控件状态 -> 值
    make_editor_widget(parent, spec) 造编辑器（默认 = 再调一次 create_widget）
    next_value(value, spec)          点一下直接改值（``has_editor=False`` 时用）

``click`` 属性把这三个能力合成一个词，视图照着它决定点击行为：
``"editor"``（开真编辑器）/ ``"toggle"``（直接改数据）/ ``"none"``。

**不归这里管的东西**：``slot`` 那一格是**空地** —— 真控件由视图自己摆（见
:meth:`~.view.GridTable.set_slot_widget`）。委托连它长什么样都不问，只把矩形
算给视图，所以这里既没有它的画笔，也没有它的值。

**样式**：离屏控件不是视图的子控件，所以视图的 QSS 到不了它 —— 由
:meth:`DualRenderDelegate.apply_stylesheet
<~.delegate.DualRenderDelegate.apply_stylesheet>` 把同一份样式表下发给所有
组件，编辑器也吃同一份。``GridSpec.variant`` 会写进
控件的 ``variant`` 动态属性，QSS 用属性选择器按变体分别设置
（``QLabel[variant="caption"]`` 等）。颜色的默认来源仍是行调色板，QSS 里写
``color`` 就是明确接管。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRect, QSignalBlocker, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPalette,
    QRegion,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QToolButton,
    QWidget,
)

from .fields import (
    BrowseCallback,
    CandidateField,
    ColorField,
    ColorPick,
    PathField,
    RadioField,
    RawPathField,
    SeparatorLine,
    SliderField,
    fit_to_band,
)
from .spec import (
    BROWSE_FILE,
    KIND_CANDIDATE,
    KIND_CHECK,
    KIND_COLOR,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_MULTILINE,
    KIND_NUMBER,
    KIND_PATH,
    KIND_PASSWORD,
    KIND_RADIO,
    KIND_RAW_PATH,
    KIND_SEPARATOR,
    KIND_SLIDER,
    KIND_SLOT,
    VARIANT_CAPTION,
    ELIDE_LEFT,
    ELIDE_MIDDLE,
    ELIDE_NONE,
    ELIDE_RIGHT,
    GridSpec,
)

#: 点击行为：开真编辑器。
CLICK_EDITOR = "editor"
#: 点击行为：直接改数据（勾选框这类）。
CLICK_TOGGLE = "toggle"
#: 点击行为：什么都不做（说明文字、分割线、空地）。
CLICK_NONE = "none"

#: :data:`~.spec.GridSpec.elide` 的取值 → Qt 的省略模式。
_ELIDE_MODES = {
    "": Qt.TextElideMode.ElideRight,
    ELIDE_RIGHT: Qt.TextElideMode.ElideRight,
    ELIDE_MIDDLE: Qt.TextElideMode.ElideMiddle,
    ELIDE_LEFT: Qt.TextElideMode.ElideLeft,
    ELIDE_NONE: Qt.TextElideMode.ElideNone,
}


def _elide_mode(spec: GridSpec) -> Qt.TextElideMode:
    """``spec.elide`` → ``Qt.TextElideMode``；认不出的值退回右侧省略。"""
    return _ELIDE_MODES.get(str(getattr(spec, "elide", "") or ""),
                            Qt.TextElideMode.ElideRight)


def as_offscreen_renderer(widget: QWidget) -> QWidget:
    """把一个控件改造成「只能用来 ``render()`` 的离屏渲染器」。

    三条硬约束：

    * **无父对象**：控件不进视图的子控件树。挂在视图下面时，delegate 只
      ``resize`` 不 ``move``，它的几何位置始终是父控件的 ``(0, 0)``，
      于是 Qt 绘制子控件的正常路径会把它（连同最后一次写入的内容）
      画在视图左上角 —— 也就是第一个单元格上。
    * **``NoFocus``**：``WA_DontShowOnScreen`` 只挡「上屏」，挡不住焦点链。
      控件一旦拿到焦点，``QLineEdit::paintEvent`` 就会画 caret 并启动 blink
      timer；而所有格子共用同一个实例，于是每格都有光标、并且一起闪。
    * **从不 ``show()``**：``render()`` 不需要它（``ensurePolished()`` +
      ``resize()`` 就够）；``show()`` 反而会真的建一个不可见窗口出来，
      可能抢激活、干扰 ``lastWindowClosed``。
    """
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    widget.setFocusPolicy(Qt.NoFocus)
    return widget


@dataclass(frozen=True)
class PaintContext:
    """一格之内所有子部件共用的绘制上下文（由行状态算出来，不是控件状态）。"""

    font: QFont
    """字体（来自 ``option.font``）。"""

    text_color: QColor
    """正常文字色（选中行用 HighlightedText）。"""

    base_bg: QColor
    """控件的底色（选中行用 Highlight）。"""


def _flatten(widget: QWidget) -> None:
    """把控件调成「裸态」：不画边框、不画底色，只留文字 / 箭头 / 指示器。

    格子里的控件是**一大列对齐的文字**，不是一堆各自带框的输入框；带框的
    那种只在真编辑器拿到焦点时才出现（见 ``DEMO_QSS`` 的 ``:focus`` 规则）。
    一种控件带框、另一种不带，一行里就会"轻重不一"——所以这里统一的不是
    某个 kind，而是**所有值控件**。
    """
    if isinstance(widget, (QComboBox, QDoubleSpinBox, QLineEdit)):
        widget.setFrame(False)
    elif isinstance(widget, QKeySequenceEdit):
        inner = widget.findChild(QLineEdit)
        if inner is not None:
            inner.setFrame(False)


#: 复合控件的容器：它们只负责摆子控件，自己不该铺底色。
_CONTAINERS = (
    SliderField,
    CandidateField,
    RadioField,
    ColorField,
    PathField,
    RawPathField,
)
#: 值控件：文字 / 箭头 / 小按钮，底色一律透出格子。
_VALUE_WIDGETS = (
    QComboBox,
    QDoubleSpinBox,
    QKeySequenceEdit,
    QLineEdit,
    QLabel,
    QToolButton,
)


def _bare_background(widget: QWidget) -> None:
    """让容器与值控件**都不画自己的底色**：格子的底色由委托铺。

    为什么必须做两处：

    * ``QComboBox`` / ``QDoubleSpinBox`` / ``QKeySequenceEdit`` 由 ``QStyle``
      整块绘制（含底色），``setFrame(False)`` 也挡不住 —— 于是同一行里"有的
      控件是实心块、有的只是一行字"；
    * 复合控件的容器一旦 ``setStyleSheet``（视图 QSS 会转发给它），Qt 就默认
      它自己铺一层 ``palette(Window)`` —— 选中行的底色会被它盖成一块方砖。

    底色调成透明之后，控件只画文字 / 箭头 / 指示器；格子的选中、悬停底色照常
    透出来，一行里所有控件的视觉重量一致。
    """
    targets = [widget, *widget.findChildren(QWidget)]
    for target in targets:
        if not isinstance(target, _CONTAINERS + _VALUE_WIDGETS):
            continue
        palette = target.palette()
        for role in (QPalette.Base, QPalette.Window, QPalette.Button):
            palette.setColor(role, QColor(0, 0, 0, 0))
        target.setPalette(palette)


def _apply_theme(widget: QWidget, ctx: PaintContext) -> None:
    """把这一行的文字色 / 底色套到控件上（离屏端才做，编辑器用原生配色）。"""
    palette = QPalette()
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        palette.setColor(role, ctx.text_color)
    for role in (QPalette.Base, QPalette.Window, QPalette.Button):
        palette.setColor(role, ctx.base_bg)
    widget.setPalette(palette)


def _apply_variant(widget: QWidget, variant: str) -> None:
    """把 ``GridSpec.variant`` 落到控件的 ``variant`` 动态属性上。

    属性变了才重新 polish —— QSS 的属性选择器是在 polish 时求值的，不
    repolish 的话新属性不会生效；而每格都无脑 repolish 又太贵。
    """
    if widget.property("variant") == variant:
        return
    widget.setProperty("variant", variant)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class OffscreenComponent:
    """一种渲染组件 = 一个离屏控件 + 「值 ↔ 控件状态」的适配。"""

    kind: str = ""
    #: 参与命中测试（点得动）。
    interactive: bool = True
    #: 点开之后用真编辑器改值；``False`` 表示点了直接改数据（勾选框）。
    has_editor: bool = True
    #: 编辑器上「该提交了」的信号名；``None`` 表示靠焦点离开 / 回车提交。
    commit_signal: str | None = None

    def __init__(self) -> None:
        #: 由委托下发的样式表（``apply_stylesheet`` 设置；渲染器与编辑器共用）。
        self.stylesheet = ""
        self.widget: QWidget = as_offscreen_renderer(self.create_widget())
        self.configure_offscreen(self.widget)

    # ------------------------------------------------------------ 钩子 --
    def create_widget(self) -> QWidget:
        """造出离屏控件（子类实现）。"""
        raise NotImplementedError

    def configure_offscreen(self, widget: QWidget) -> None:
        """离屏控件的一次性配置（边框 / 对齐这类与样式无关的东西）。

        不要在这里写样式表：样式统一由 :meth:`apply_stylesheet` 下发。
        """

    def apply_stylesheet(self, stylesheet: str) -> None:
        """设置本组件的样式表（离屏控件与之后创建的编辑器都用它）。"""
        self.stylesheet = stylesheet
        self.widget.setStyleSheet(stylesheet)

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        """把值写进控件状态（离屏与编辑器共用，必须全量覆盖）。"""
        raise NotImplementedError

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        """从控件状态读回值。"""
        raise NotImplementedError

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        """造一个编辑器；默认就是再要一个同样的裸控件。"""
        return self.create_widget()

    def next_value(self, value: object, spec: GridSpec) -> object | None:
        """点一下之后的新值（``click == "toggle"`` 才有意义）。"""
        return None

    # ------------------------------------------------------------ 通用 --
    @property
    def click(self) -> str:
        """点击行为：``"editor"`` / ``"toggle"`` / ``"none"``。"""
        if not self.interactive:
            return CLICK_NONE
        return CLICK_EDITOR if self.has_editor else CLICK_TOGGLE

    def prepare(
        self, rect: QRect, ctx: PaintContext, value: object, spec: GridSpec
    ) -> None:
        """把控件调整到「此刻这一格」的状态：尺寸、字体、配色、内容。"""
        widget = self.widget
        widget.setFont(ctx.font)
        # 变体先设：改属性要 repolish，而 repolish 会用样式表里的调色板盖掉
        # 我们刚设好的行配色 —— 所以调色板必须放在变体之后。
        _apply_variant(widget, spec.variant)
        _apply_theme(widget, ctx)
        _bare_background(widget)
        widget.resize(rect.size())
        layout = widget.layout()
        if layout is not None:
            layout.activate()
        # 写状态时屏蔽信号：渲染过程不该惊动任何外部监听者
        with QSignalBlocker(widget):
            self.write_widget(widget, value, spec)
        # 写完再收子控件：单选组这类会在这里才重建按钮，先收就漏掉新按钮了。
        fit_to_band(widget)
        if layout is not None:
            layout.activate()

    def paint(self, painter: QPainter, rect: QRect) -> None:
        """把控件画到 ``rect`` 上。

        直接 ``render()`` 进当前 painter，而不是 ``grab()`` 出一张 pixmap：
        后者每格都要再分配一块离屏缓冲（高 DPI 下还要过一道缩放），前者直接
        沿用 painter 已有的变换、裁剪与 DPR。
        """
        self.widget.ensurePolished()
        painter.save()
        self.widget.render(
            painter, rect.topLeft(), QRegion(), QWidget.RenderFlag.DrawChildren
        )
        painter.restore()

    def make_editor(
        self, parent: QWidget, ctx: PaintContext, spec: GridSpec
    ) -> QWidget:
        """造一个能参与焦点 / QSS / IME 的编辑器。"""
        widget = self.make_editor_widget(parent, spec)
        widget.setParent(parent)
        widget.setFont(ctx.font)
        # 编辑器吃和离屏控件**同一份**样式表 + 同一个变体：否则点开编辑会跳
        widget.setStyleSheet(self.stylesheet)
        _apply_variant(widget, spec.variant)
        return widget

    def write_editor(self, editor: QWidget, value: object, spec: GridSpec) -> None:
        with QSignalBlocker(editor):
            self.write_widget(editor, value, spec)

    def read_editor(self, editor: QWidget, spec: GridSpec) -> object:
        return self.read_widget(editor, spec)

    def owns_focus(self, editor: QWidget, focus: QWidget | None) -> bool:
        """``focus`` 算不算还「在编辑器里」。

        默认只看编辑器子树；带弹层 / 对话框的组件（下拉、路径浏览）要覆盖它，
        否则焦点一进弹层就会被判成「离开了编辑器」而提前提交。
        """
        if focus is None:
            return False
        return focus is editor or editor.isAncestorOf(focus)


# ---------------------------------------------------------------- label --
class LabelComponent(OffscreenComponent):
    """说明 / 只读文字：单行 QLabel，超宽按右侧省略号截断。"""

    kind = KIND_LABEL
    interactive = False
    has_editor = False

    def create_widget(self) -> QWidget:
        label = QLabel()
        label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        return label

    @staticmethod
    def _alignment(spec: GridSpec) -> Qt.AlignmentFlag:
        """说明槽右对齐（冒号连成一列），只读值 / 分组标题 / 表单字段名左对齐。

        右对齐是有意的：说明槽宽固定、文字长短不一（"名称" vs "主题色"），
        左对齐时冒号会满槽乱跳；右对齐时**冒号坐落在内容槽左缘旁边的一条竖线
        上**，这正是纸质表单和经典 macOS 表单的对法。

        ``VARIANT_FIELD`` 是例外：表单里字段名本身就占三四列、长短差一个数量级
        （``ui.theme`` vs ``source_trash.orphan_min_age_seconds``），右对齐会把
        每个名字推到值槽左缘，和左对齐的段标题形成两条对不上的竖线。见
        :data:`~.spec.VARIANT_FIELD`。
        """
        if spec.variant == VARIANT_CAPTION:
            return Qt.AlignVCenter | Qt.AlignRight
        return Qt.AlignVCenter | Qt.AlignLeft

    @property
    def label(self) -> QLabel:
        assert isinstance(self.widget, QLabel)
        return self.widget

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QLabel)
        widget.setAlignment(self._alignment(spec))
        text = "" if value is None else str(value)
        elided = QFontMetrics(widget.font()).elidedText(
            text, _elide_mode(spec), widget.width()
        )
        widget.setText(elided)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        return widget.text()


# ---------------------------------------------------------------- input --
class InputComponent(OffscreenComponent):
    """单行文本：无边框 QLineEdit，背景透明，靠 painter 的底色透出来。"""

    kind = KIND_INPUT
    #: 回显模式（:class:`PasswordComponent` 改成 ``Password``）。
    echo_mode: QLineEdit.EchoMode = QLineEdit.EchoMode.Normal

    def create_widget(self) -> QWidget:
        line_edit = QLineEdit()
        line_edit.setFrame(False)
        line_edit.setEchoMode(self.echo_mode)
        return line_edit

    @property
    def line_edit(self) -> QLineEdit:
        assert isinstance(self.widget, QLineEdit)
        return self.widget

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QLineEdit)
        widget.setEchoMode(self.echo_mode)
        widget.setText("" if value is None else str(value))
        # 清掉上一格留下的瞬态状态，避免选区 / 光标位置跨格泄漏
        widget.deselect()
        widget.setCursorPosition(0)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QLineEdit)
        return widget.text()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = QLineEdit(parent)
        editor.setFrame(False)
        editor.setEchoMode(self.echo_mode)
        return editor


class PasswordComponent(InputComponent):
    """口令：同一个 QLineEdit，只是回显成掩码。"""

    kind = KIND_PASSWORD
    echo_mode = QLineEdit.EchoMode.Password


# ------------------------------------------------------------ multiline --
class MultilineComponent(OffscreenComponent):
    """多行文本：QPlainTextEdit（布局给 ``h >= 2`` 才看得出是「多行」）。"""

    kind = KIND_MULTILINE

    def create_widget(self) -> QWidget:
        edit = QPlainTextEdit()
        edit.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        return edit

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QPlainTextEdit)
        widget.setPlainText("" if value is None else str(value))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QPlainTextEdit)
        return widget.toPlainText()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = QPlainTextEdit(parent)
        editor.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        return editor


# --------------------------------------------------------------- number --
class NumberComponent(OffscreenComponent):
    """数值：统一用 QDoubleSpinBox，``decimals=0`` 就显示成整数。

    这样「同一份布局换数据」不会因为整数 / 小数而换控件类型。
    """

    kind = KIND_NUMBER

    @staticmethod
    def _bare(spin: QDoubleSpinBox) -> QDoubleSpinBox:
        """裸态 + 这一列的排法（左对齐、垂直居中）。

        格子里是"一列对齐的文字"（见 ``_flatten``）：数值和文本、路径走**同一个
        排法**，页面才不会一半靠左一半靠右。对齐写在这里而不是各造各的，是为了
        让"被绘制的格子"和"点开后的编辑器"永远一致（编辑器也走这个方法）。
        """
        _flatten(spin)
        spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return spin

    def create_widget(self) -> QWidget:
        return self._bare(QDoubleSpinBox())

    @staticmethod
    def _configure(spin: QDoubleSpinBox, spec: GridSpec) -> None:
        spin.setDecimals(spec.decimals)
        spin.setRange(float(spec.limits[0]), float(spec.limits[1]))
        spin.setSingleStep(float(spec.step))

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QDoubleSpinBox)
        self._configure(widget, spec)
        try:
            widget.setValue(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            widget.setValue(float(spec.limits[0]))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QDoubleSpinBox)
        number = float(widget.value())
        return int(round(number)) if spec.decimals == 0 else number

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = self._bare(QDoubleSpinBox(parent))
        self._configure(editor, spec)
        return editor


# --------------------------------------------------------------- slider --
class SliderComponent(OffscreenComponent):
    """滑块 + 数值；拖动过程中不提交，**失焦**（或回车）时才提交。

    为什么不挂 ``sliderReleased``：点滑槽（而不是拖手柄）时 Qt 只发
    ``actionTriggered`` / ``valueChanged``，``sliderReleased`` 不一定发；
    挂失焦这条路，两种操作方式都统一。
    """

    kind = KIND_SLIDER

    def create_widget(self) -> QWidget:
        return SliderField()

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, SliderField)
        widget.set_limits(spec.limits, spec.step)
        widget.setValue(value)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, SliderField)
        return widget.value()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        return SliderField(parent)


# ---------------------------------------------------------------- combo --
class ComboComponent(OffscreenComponent):
    """下拉选择：值是选项文本；选项只在和 ``spec.options`` 不同时才重建。"""

    kind = KIND_COMBO
    #: 用户真的选了才提交（``currentIndexChanged`` 会跟渲染 / 写值一起触发）。
    commit_signal = "activated"

    def create_widget(self) -> QWidget:
        combo = QComboBox()
        combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        _flatten(combo)
        return combo

    @property
    def combo(self) -> QComboBox:
        assert isinstance(self.widget, QComboBox)
        return self.widget

    @staticmethod
    def _sync_items(combo: QComboBox, options: tuple[str, ...]) -> None:
        current = tuple(combo.itemText(i) for i in range(combo.count()))
        if current == tuple(options):
            return
        combo.clear()
        combo.addItems(list(options))

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QComboBox)
        self._sync_items(widget, spec.options)
        index = widget.findText("" if value is None else str(value))
        widget.setCurrentIndex(index if index >= 0 else 0)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QComboBox)
        return widget.currentText()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = QComboBox(parent)
        editor.addItems(list(spec.options))
        _flatten(editor)
        return editor

    def owns_focus(self, editor: QWidget, focus: QWidget | None) -> bool:
        """展开的弹层也是它的一部分（弹层 window 不是编辑器的子控件）。"""
        if super().owns_focus(editor, focus):
            return True
        if focus is None or not isinstance(editor, QComboBox):
            return False
        popup = editor.view().window()
        return popup is not None and (focus is popup or popup.isAncestorOf(focus))


# ------------------------------------------------------------ candidate --
class CandidateComponent(OffscreenComponent):
    """**默认候选 + 自定义**：值是一段文本，落在候选里 = 候选模式，否则自定义。

    两档模式、"值是哪一档读出来的"都由 :class:`~.fields.CandidateField` 管，
    这里只做「值 ↔ 控件」的搬运 —— 与其它复合组件同构（``slider`` / ``radio``）。
    """

    kind = KIND_CANDIDATE

    def create_widget(self) -> QWidget:
        return CandidateField()

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, CandidateField)
        widget.set_custom_text(spec.text)
        widget.set_options(spec.options)
        widget.set_value(value)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, CandidateField)
        return widget.value()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        return CandidateField(parent)


# ---------------------------------------------------------------- radio --
class RadioComponent(OffscreenComponent):
    """单选组：选中即提交（``chosen``）。"""

    kind = KIND_RADIO
    commit_signal = "chosen"

    def create_widget(self) -> QWidget:
        return RadioField()

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, RadioField)
        widget.set_options(spec.options)
        widget.setValue(value)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, RadioField)
        return widget.value()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        return RadioField(parent)


# ---------------------------------------------------------------- check --
class CheckComponent(OffscreenComponent):
    """勾选框：点一下直接翻值（不开编辑器）。"""

    kind = KIND_CHECK
    has_editor = False

    def create_widget(self) -> QWidget:
        return QCheckBox()

    @property
    def check_box(self) -> QCheckBox:
        assert isinstance(self.widget, QCheckBox)
        return self.widget

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QCheckBox)
        widget.setText(spec.text)
        widget.setChecked(bool(value))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QCheckBox)
        return widget.isChecked()

    def next_value(self, value: object, spec: GridSpec) -> object:
        return not bool(value)


# ---------------------------------------------------------------- color --
class ColorComponent(OffscreenComponent):
    """颜色：色值文本 + 可点色块（拾色对话框）；改完（``committed``）才提交。

    拾色动作和路径的浏览一样是可注入的回调，测试里换成假实现就不弹真对话框。
    """

    kind = KIND_COLOR
    commit_signal = "committed"

    def __init__(self, pick: ColorPick | None = None) -> None:
        self._pick = pick
        super().__init__()

    def create_widget(self) -> QWidget:
        return ColorField(pick=self._pick)

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, ColorField)
        widget.setText("" if value is None else str(value))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, ColorField)
        return widget.text()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        return ColorField(parent, pick=self._pick)

    def owns_focus(self, editor: QWidget, focus: QWidget | None) -> bool:
        """取色对话框开着的时候，焦点在对话框上，不能当成「已离开编辑器」。"""
        if super().owns_focus(editor, focus):
            return True
        return isinstance(editor, ColorField) and editor.picking


# ----------------------------------------------------------------- path --
class PathComponent(OffscreenComponent):
    """路径：路径文本 + 浏览按钮；浏览动作可注入（测试里换成假实现）。

    浏览按钮开目录还是文件由 ``GridSpec.browse`` 定（空 = 文件），所以一个组件服务
    两种路径。
    """

    kind = KIND_PATH
    commit_signal = "committed"

    def __init__(self, browse: BrowseCallback | None = None) -> None:
        self._browse = browse
        super().__init__()

    def create_widget(self) -> QWidget:
        return PathField(browse=self._browse)

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, PathField)
        widget.set_mode(spec.browse or BROWSE_FILE)
        widget.setText("" if value is None else str(value))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, PathField)
        return widget.text()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = PathField(parent, browse=self._browse)
        editor.set_mode(spec.browse or BROWSE_FILE)
        return editor

    def owns_focus(self, editor: QWidget, focus: QWidget | None) -> bool:
        """浏览对话框开着的时候，焦点在对话框上，不能当成「已离开编辑器」。"""
        if super().owns_focus(editor, focus):
            return True
        return isinstance(editor, PathField) and editor.browsing


class RawPathComponent(PathComponent):
    """**原文**路径：同一个 :class:`~.fields.PathField` 形状 + 「⇄」解析预览。

    值就是文件里要写的那段原文（模板 / 相对名原样），``GridSpec.resolved`` 是它的
    解析结果 —— 「⇄」把后者显示在同一个输入框里（只读），读的是哪一态都不影响提交的
    值：提交的永远是原文。
    """

    kind = KIND_RAW_PATH

    def create_widget(self) -> QWidget:
        return RawPathField(browse=self._browse)

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, RawPathField)
        widget.set_mode(spec.browse or BROWSE_FILE)
        widget.set_texts("" if value is None else str(value), spec.resolved)

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = RawPathField(parent, browse=self._browse)
        editor.set_mode(spec.browse or BROWSE_FILE)
        return editor


# --------------------------------------------------------------- keyseq --
class KeySeqComponent(OffscreenComponent):
    """快捷键：直接借 QKeySequenceEdit 的录制与显示。"""

    kind = KIND_KEYSEQ
    commit_signal = "editingFinished"

    def create_widget(self) -> QWidget:
        edit = QKeySequenceEdit()
        _flatten(edit)
        return edit

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QKeySequenceEdit)
        widget.setKeySequence(QKeySequence("" if value is None else str(value)))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QKeySequenceEdit)
        return widget.keySequence().toString()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        editor = QKeySequenceEdit(parent)
        _flatten(editor)
        return editor


# ------------------------------------------------------------ separator --
class SeparatorComponent(OffscreenComponent):
    """装饰用的分割线：没有值，也不可点。"""

    kind = KIND_SEPARATOR
    interactive = False
    has_editor = False

    def create_widget(self) -> QWidget:
        return SeparatorLine()

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        return None

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        return None


# ---------------------------------------------------------------- slot --
class SlotComponent(OffscreenComponent):
    """**空地**：这一格委托不画东西，留给视图摆真控件。

    存在的理由只有位子：布局（``GridSpec`` 的 col/w/h）仍然由这一格声明，
    于是基准线体检、行高、命中测试的几何全都照旧；而"里面是什么"委托一无所知 ——
    :meth:`~.view.GridTable.set_slot_widget` 按同一个矩形摆一个真子控件上去
    （那个控件有自己的事件与样式，和本包的离屏渲染机制完全无关）。

    所以这里画出来的是一片**空**：不是"忘了画"，是这块地本来就不属于它。
    """

    kind = KIND_SLOT
    interactive = False
    has_editor = False

    def create_widget(self) -> QWidget:
        return QWidget()

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        return None

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        return None


def default_components(
    browse: BrowseCallback | None = None,
    pick: ColorPick | None = None,
) -> dict[str, OffscreenComponent]:
    """``kind -> 渲染组件``。

    只有 ``path`` / ``color`` 需要注入回调（浏览文件、拾色），其余不用参数；
    不注入就走默认的模态对话框。

    加一种控件 = 写一个 :class:`OffscreenComponent` 子类 + 在这里登记 +
    在 :mod:`~.spec` 里加一个 ``KIND_*``。``paint()`` / ``hit_test()`` /
    视图的点击分发都不用改。
    """
    return {
        KIND_LABEL: LabelComponent(),
        KIND_INPUT: InputComponent(),
        KIND_PASSWORD: PasswordComponent(),
        KIND_MULTILINE: MultilineComponent(),
        KIND_NUMBER: NumberComponent(),
        KIND_SLIDER: SliderComponent(),
        KIND_COMBO: ComboComponent(),
        KIND_CANDIDATE: CandidateComponent(),
        KIND_RADIO: RadioComponent(),
        KIND_CHECK: CheckComponent(),
        KIND_COLOR: ColorComponent(pick),
        KIND_PATH: PathComponent(browse),
        KIND_RAW_PATH: RawPathComponent(browse),
        KIND_KEYSEQ: KeySeqComponent(),
        KIND_SLOT: SlotComponent(),
        KIND_SEPARATOR: SeparatorComponent(),
    }
