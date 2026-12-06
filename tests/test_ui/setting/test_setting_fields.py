# test_setting_fields: 设置页自己注册的两种控件（可禁用数值格 / 两态勾选框）。

"""``ui/setting/fields.py`` 的契约：**共享包里没有的两种格子**。

它们由设置页注册进委托的 ``components`` 表（``install``），所以这里既测控件本身
的行为，也测"注册进去之后委托真的换得动值"。不需要真窗口 —— 一个离屏
``QApplication`` 就够，只有 :func:`install` 那条要一个 ``GridTable``。
"""

from __future__ import annotations

import pytest

from albuswall.ui.setting.fields import (
    ChoiceCheckComponent,
    NullableNumberComponent,
    NullableNumberField,
    install,
)
from albuswall.ui.setting.kinds import KIND_CHOICE, KIND_NULLABLE_NUMBER
from PySide6.QtCore import QRect

from albuswall.ui.widgets.delegate import KIND_CHECK, GridSpec

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 数值格的范围 / 步长在用例里统一用这一份（32 位整数全幅，与 kinds 同口径）。
LIMITS = (-2147483648.0, 2147483647.0)


def spec(kind: str, **kwargs) -> GridSpec:
    return GridSpec("value", 4, 0, 5, 1, kind, limits=LIMITS, **kwargs)


# ===========================================================================
# 可禁用数值格
# ===========================================================================
def test_an_unset_value_leaves_the_box_unchecked_and_disabled(qapp):
    """未设 = 取消"启用" + 数值框灰掉：格子里不能出现一个假的 0。"""
    field = NullableNumberField()
    field.set_limits(LIMITS, 1.0, 0)
    try:
        field.setValue(None)

        assert field.enable.isChecked() is False
        assert field.spin.isEnabled() is False
        assert field.value() is None
    finally:
        field.deleteLater()


def test_a_set_value_fills_the_box_and_enables_it(qapp):
    field = NullableNumberField()
    field.set_limits(LIMITS, 1.0, 0)
    try:
        field.setValue(8)

        assert field.enable.isChecked() is True
        assert field.spin.isEnabled() is True
        assert field.value() == 8
    finally:
        field.deleteLater()


def test_toggling_the_switch_enables_and_disables_the_box(qapp):
    field = NullableNumberField()
    field.set_limits(LIMITS, 1.0, 0)
    try:
        field.setValue(4)
        field.enable.setChecked(False)
        assert (field.spin.isEnabled(), field.value()) == (False, None)

        field.enable.setChecked(True)
        assert (field.spin.isEnabled(), field.value()) == (True, 4)
    finally:
        field.deleteLater()


def test_the_number_box_lines_up_like_every_other_value(qapp):
    """和共享的数值格同一套排法：左对齐（这一列所有值都靠左）。"""
    from PySide6.QtCore import Qt

    field = NullableNumberField()
    try:
        assert field.spin.alignment() == (
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    finally:
        field.deleteLater()


def test_decimals_decide_whether_the_value_reads_back_as_int(qapp):
    field = NullableNumberField()
    try:
        field.set_limits(LIMITS, 0.01, 2)
        field.setValue(0.25)
        assert field.value() == 0.25

        field.set_limits(LIMITS, 1.0, 0)
        field.setValue(0.25)
        assert field.value() == 0            # 0 位小数 = 整数格（取整）
    finally:
        field.deleteLater()


def test_the_component_reads_and_writes_through_the_offscreen_widget(qapp):
    component = NullableNumberComponent()
    cell = spec(KIND_NULLABLE_NUMBER)
    try:
        component.prepare(QRect(0, 0, 200, 32), _ctx(), 5, cell)
        assert component.read_widget(component.widget, cell) == 5

        component.write_widget(component.widget, None, cell)
        assert component.read_widget(component.widget, cell) is None
        assert component.click == "editor"       # 要开真编辑器才能填数
    finally:
        component.widget.deleteLater()


# ===========================================================================
# 两候选的勾选框
# ===========================================================================
def test_the_check_box_toggles_between_the_two_candidates(qapp):
    component = ChoiceCheckComponent()
    cell = spec(KIND_CHOICE, options=("dark", "light"))
    try:
        component.write_widget(component.widget, "dark", cell)
        assert component.widget.isChecked() is False
        assert component.next_value("dark", cell) == "light"
        assert component.next_value("light", cell) == "dark"

        component.write_widget(component.widget, "light", cell)
        assert component.widget.isChecked() is True
        assert component.read_widget(component.widget, cell) == "light"
    finally:
        component.widget.deleteLater()


def test_the_check_box_is_labelled_with_the_checked_candidate(qapp):
    """勾上是什么写在旁边：不勾时也读得懂这一项在说什么。"""
    component = ChoiceCheckComponent()
    cell = spec(KIND_CHOICE, options=("dark", "light"))
    try:
        component.write_widget(component.widget, "dark", cell)

        assert component.widget.text() == "light"
        assert "dark" in component.widget.toolTip()
    finally:
        component.widget.deleteLater()


def test_the_check_box_toggles_without_an_editor(qapp):
    """和普通勾选框一样：点一下直接改值，不开编辑器。"""
    component = ChoiceCheckComponent()
    try:
        assert component.click == "toggle"
        assert component.has_editor is False
    finally:
        component.widget.deleteLater()


# ===========================================================================
# 注册进委托
# ===========================================================================
def test_install_registers_both_kinds_on_the_delegate(qapp):
    from albuswall.ui.widgets.delegate import GridTable

    table = GridTable()
    try:
        install(table.render_delegate.components)

        kinds = table.render_delegate.components
        assert isinstance(kinds[KIND_NULLABLE_NUMBER], NullableNumberComponent)
        assert isinstance(kinds[KIND_CHOICE], ChoiceCheckComponent)
        # 共享包自己的那些一个不少
        assert KIND_CHECK in kinds
    finally:
        for component in table.render_delegate.components.values():
            component.widget.deleteLater()
        table.render_delegate.components.clear()
        table.deleteLater()


def test_install_is_idempotent(qapp):
    """重复调用不该把已注册的组件换掉（那样会丢样式表与抓图缓存）。"""
    from albuswall.ui.widgets.delegate import GridTable

    table = GridTable()
    try:
        components = table.render_delegate.components
        install(components)
        first = components[KIND_NULLABLE_NUMBER]
        install(components)

        assert components[KIND_NULLABLE_NUMBER] is first
    finally:
        for component in table.render_delegate.components.values():
            component.widget.deleteLater()
        table.render_delegate.components.clear()
        table.deleteLater()


def _ctx():
    """离屏渲染用的最小绘制上下文（配色取自默认文字色）。"""
    from PySide6.QtGui import QColor, QFont

    from albuswall.ui.widgets.delegate import PaintContext

    return PaintContext(font=QFont(), text_color=QColor(238, 238, 238, 242),
                        base_bg=QColor(0, 0, 0, 0))
