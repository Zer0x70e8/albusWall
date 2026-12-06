#
"""设置页**自己注册**的两种控件：可禁用的数值格、两候选的勾选框。

为什么在这里，而不是改 ``dual_render_delegate``
==============================================

那个包的设计本来就是"加一种控件 = 写一个 ``OffscreenComponent`` 子类 + 登记"：
``DualRenderDelegate.components`` 是一张公开的 ``kind -> 组件`` 表，
``GridTable.setStyleSheet`` 会把样式表转发给表里的每个组件，
``install_grab_painter`` 也只遍历这张表。所以**本页需要的控件由本页注册**：

::

    from albuswall.ui.setting.fields import install
    install(view.list_view.render_delegate.components)   # 建完 GridTable、设样式之前

于是"设置页多一种格子"不会让共享包多背一个只有设置页用得上的种类。

两种控件的理由
==============

``KIND_NULLABLE_NUMBER``（可禁用的数值格）
    数值格只有"数字"，没有"未设"这一态；``Optional[int]`` / ``int | None``
    这类设置确实可以是 ``None``（例如"不限并发数"）。所以格子是
    **[启用] [数字]**：取消"启用"就把值设置成 ``None``，勾上再填数字。
    取消时数值框真的 ``setEnabled(False)``（灰掉），格子里看得出来。

``KIND_CHOICE``（两候选的勾选框）
    候选只有两个时，下拉要多点一下才知道自己有哪些选择；勾选框一步到位
    （勾 = 第二个候选，不勾 = 第一个）。三个以上候选仍用下拉
    （见 :func:`albuswall.ui.setting.kinds._options_plan`）。
"""

from __future__ import annotations

from collections.abc import MutableMapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QHBoxLayout, QWidget

from ..widgets.delegate import FittedField, GridSpec, OffscreenComponent
from .kinds import KIND_CHOICE, KIND_NULLABLE_NUMBER

__all__ = [
    "ChoiceCheckComponent",
    "NullableNumberComponent",
    "NullableNumberField",
    "install",
]


class NullableNumberField(FittedField):
    """``[启用] [数值]``：勾上 = 有值，取消 = 值就是 ``None``。

    离屏渲染与真编辑器共用这一个类（和 ``SliderField`` / ``PathField`` 一样），
    所以"看起来的格子"与"点开后的编辑器"同款，切换不跳。
    """

    #: 数值填完了（组件把它当提交信号）。
    editingFinished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.enable = QCheckBox(self)
        self.enable.setToolTip("勾上 = 有值；取消勾选 = 这一项未设（None）")
        self.spin = QDoubleSpinBox(self)
        self.spin.setFrame(False)
        # 与共享的数值格同一套排法：左对齐（见 NumberComponent._bare 的说明）
        self.spin.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # 未设时数值框是禁用的；把最小值那格显示成空，免得看见一个假数字
        self.spin.setSpecialValueText("")

        layout.addWidget(self.enable, 0)
        layout.addWidget(self.spin, 1)
        self.enable.toggled.connect(self._on_enabled)
        self.spin.editingFinished.connect(self.editingFinished)
        self._sync_enabled()

    # ---- 状态 ---------------------------------------------------------
    def _on_enabled(self, enabled: bool) -> None:
        self.spin.setEnabled(bool(enabled))

    def _sync_enabled(self) -> None:
        self._on_enabled(self.enable.isChecked())

    def set_limits(self, limits: tuple[float, float], step: float,
                   decimals: int) -> None:
        """值的范围 / 步长 / 小数位（由组件从 ``GridSpec`` 转过来）。"""
        self.spin.setDecimals(int(decimals))
        self.spin.setRange(float(limits[0]), float(limits[1]))
        self.spin.setSingleStep(float(step))

    def setValue(self, value: object) -> None:  # noqa: N802 - 跟 Qt 的写法对齐
        """``None`` → 未设（取消勾选 + 灰掉数值框）；否则填数字。"""
        if value is None:
            self.enable.setChecked(False)
            self.spin.setValue(self.spin.minimum())
            self._sync_enabled()
            return
        self.enable.setChecked(True)
        self._sync_enabled()
        try:
            self.spin.setValue(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self.spin.setValue(self.spin.minimum())

    def value(self) -> object:
        """当前值：未勾选 → ``None``；否则整数（``decimals=0``）或浮点。"""
        if not self.enable.isChecked():
            return None
        number = float(self.spin.value())
        return int(round(number)) if self.spin.decimals() == 0 else number


class NullableNumberComponent(OffscreenComponent):
    """``KIND_NULLABLE_NUMBER``：可禁用的数值格（见 :class:`NullableNumberField`）。"""

    kind = KIND_NULLABLE_NUMBER
    #: 数值填完 / 焦点离开时提交（见委托的 ``_commit_if_focus_left``）。
    commit_signal = "editingFinished"

    def create_widget(self) -> QWidget:
        return NullableNumberField()

    @staticmethod
    def _configure(field: NullableNumberField, spec: GridSpec) -> None:
        field.set_limits(spec.limits, spec.step, spec.decimals)

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, NullableNumberField)
        self._configure(widget, spec)
        widget.setValue(value)

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, NullableNumberField)
        return widget.value()

    def make_editor_widget(self, parent: QWidget, spec: GridSpec) -> QWidget:
        field = NullableNumberField(parent)
        self._configure(field, spec)
        return field


class ChoiceCheckComponent(OffscreenComponent):
    """``KIND_CHOICE``：两个候选的选择画成**一个勾选框**。

    * 勾上 = ``options[1]``，不勾 = ``options[0]``；
    * 点一下直接改值（和勾选框一样不开编辑器）；
    * 勾选框右侧的文字是"勾上是什么"，所以不勾时也读得懂。

    值（写回去的）是两个候选**文本**之一 —— 与下拉一致，配置器按候选自己的
    类型转换。
    """

    kind = KIND_CHOICE
    has_editor = False

    def create_widget(self) -> QWidget:
        return QCheckBox()

    @staticmethod
    def _checked(value: object, spec: GridSpec) -> bool:
        options = spec.options
        return bool(options) and str(value) == options[-1]

    def write_widget(self, widget: QWidget, value: object, spec: GridSpec) -> None:
        assert isinstance(widget, QCheckBox)
        options = spec.options
        widget.setText(options[-1] if options else spec.text)
        widget.setToolTip(
            f"勾上 = {options[-1]}，不勾 = {options[0]}" if len(options) == 2 else "")
        widget.setChecked(self._checked(value, spec))

    def read_widget(self, widget: QWidget, spec: GridSpec) -> object:
        assert isinstance(widget, QCheckBox)
        options = spec.options
        if not options:
            return widget.isChecked()
        return options[-1] if widget.isChecked() else options[0]

    def next_value(self, value: object, spec: GridSpec) -> object:
        options = spec.options
        if not options:
            return not bool(value)
        return options[0] if self._checked(value, spec) else options[-1]


def install(components: MutableMapping[str, OffscreenComponent]) -> None:
    """把本页的两种控件登记进委托的 ``kind -> 组件`` 表。

    必须在 ``GridTable.setStyleSheet`` / ``install_grab_painter`` **之前**调用：
    那两步都是"遍历表里的组件"（样式表要转发给它们、抓图要装到它们身上），
    晚注册的组件会收不到样式表、也不会走 grab 那条渲染路。
    """
    components.setdefault(KIND_NULLABLE_NUMBER, NullableNumberComponent())
    components.setdefault(KIND_CHOICE, ChoiceCheckComponent())
