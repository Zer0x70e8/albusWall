# test_setting_overrides: 单条设置的例外（不走"类型 → 组件"判断）。

"""``ui/setting/overrides.py`` + :meth:`SettingForm.override_row` 的契约。

这一层只做三件纯事（不碰窗口，可以离线测）：

1. **例外表**：点号名 → ``RowOverride``，查不到就是 ``None``（一切照旧）；
2. **版位**：例外能给值槽定宽、能在最右边留一块空地（``KIND_SLOT``）、能把
   注解槽让出去 —— 版位仍然要过 :func:`check_layout` 的基准线；
3. **计划**：例外点名了 ``ValuePlan`` 就不再看类型判断（但候选 / 数值那道闸照过）。

值仍然是"一段文本 / 一个数"：例外改的是"用什么控件、摆在哪"，不改写回链路。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QWidget

from albuswall.ui.setting.entries import SettingEntry
from albuswall.ui.setting.kinds import KIND_CHOICE, ValuePlan
from albuswall.ui.setting.overrides import RowOverride, RowOverrides
from albuswall.ui.setting.rows import (
    FIELD_META,
    FIELD_NAME,
    FIELD_VALUE,
    META_COLS,
    NAME_COLS,
    VALUE_COLS,
    SettingForm,
)
from albuswall.ui.widgets.delegate import (
    GRID_COLS,
    KIND_COMBO,
    KIND_INPUT,
    KIND_LABEL,
    KIND_SLOT,
    VARIANT_FIELD,
    VARIANT_VALUE,
    check_layout,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

_THEMES = ("default", "dark", "light")


def entry(
        name: str = "ui.theme",
        value: object = "default",
        *,
        choices: tuple[str, ...] = _THEMES,
        section: str = "ui",
) -> SettingEntry:
    """造一条设置行（默认就是 ``ui.theme`` 那种：文本 + 候选）。"""
    return SettingEntry(
        name=name,
        section=section,
        key=name.split(".", 1)[-1],
        value=value,
        type_name="str",
        annotation=str,
        file="ui.ini",
        loaded=True,
        choices=choices,
    )


def kinds_of(row) -> list[tuple[str, int, int]]:
    """``[(kind, col, w), ...]`` —— 版位的形状。"""
    return [(spec.kind, spec.col, spec.w) for spec in row.layout]


# ===========================================================================
# RowOverride：数据校验
# ===========================================================================
def test_a_factory_without_a_slot_is_rejected() -> None:
    """给了工厂却没留空地 = 控件没有地方可摆，注册当场就该炸。"""
    with pytest.raises(ValueError, match="slot_factory"):
        RowOverride(slot_factory=lambda _entry: QWidget())


@pytest.mark.parametrize("kwargs", [{"slot_cols": -1}, {"value_cols": -1}])
def test_negative_columns_are_rejected(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        RowOverride(**kwargs)


def test_has_slot_follows_slot_cols() -> None:
    assert RowOverride().has_slot is False
    assert RowOverride(slot_cols=1).has_slot is True


def test_resolved_plan_accepts_a_value_or_a_factory() -> None:
    """``plan`` 可以是现成的计划，也可以是"按设置现算"的工厂。"""
    fixed = RowOverride(plan=ValuePlan(KIND_INPUT))
    factory = RowOverride(plan=lambda row: ValuePlan(KIND_COMBO, options=row.choices))
    assert fixed.resolved_plan(entry()) == ValuePlan(KIND_INPUT)
    resolved = factory.resolved_plan(entry())
    assert resolved is not None and resolved.options == _THEMES
    assert RowOverride().resolved_plan(entry()) is None     # 不干预


# ===========================================================================
# RowOverrides：查表
# ===========================================================================
def test_the_table_looks_up_by_name_and_by_entry() -> None:
    override = RowOverride(slot_cols=1)
    table = RowOverrides({"ui.theme": override})
    row = entry()

    assert table.for_name("ui.theme") is override
    assert table.for_entry(row) is override
    assert table.for_name("ui.language") is None
    assert table.for_entry(None) is None
    assert table.names == ("ui.theme",)
    assert "ui.theme" in table and "ui.language" not in table
    assert len(table) == 1 and bool(table) is True


def test_an_empty_table_is_false_and_empty() -> None:
    table = RowOverrides()
    assert not table
    assert table.names == ()
    assert table.for_entry(entry()) is None


# ===========================================================================
# 版位：说明 │ 值 │ 空地 │ 注解
# ===========================================================================
def test_the_classic_shape_without_overrides() -> None:
    """没有例外：说明 3 列 │ 值 6 列 │ 注解 3 列（回归，别被例外层改坏）。"""
    row = SettingForm().item(entry())
    assert kinds_of(row) == [
        (KIND_LABEL, 0, NAME_COLS),
        (KIND_COMBO, NAME_COLS, VALUE_COLS),
        (KIND_LABEL, NAME_COLS + VALUE_COLS, META_COLS),
    ]
    assert check_layout(row.layout) == ()


def test_an_override_carves_a_slot_at_the_right_end() -> None:
    """主题那一行的目标形状：说明 │ 下拉 │ 空地（按钮），注解槽让出来。"""
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(plan=lambda row: ValuePlan(
            KIND_COMBO, options=row.choices), slot_cols=1, show_meta=False),
    }))
    row = form.item(entry())

    assert kinds_of(row) == [
        (KIND_LABEL, 0, NAME_COLS),
        (KIND_COMBO, NAME_COLS, VALUE_COLS + META_COLS - 1),
        (KIND_SLOT, NAME_COLS + VALUE_COLS + META_COLS - 1, 1),
    ]
    assert row.layout[-1].col + row.layout[-1].w == GRID_COLS   # 顶到最右一列
    assert check_layout(row.layout) == ()


def test_the_slot_sits_before_the_meta_column_when_kept() -> None:
    """``show_meta=True``：空地夹在值槽和注解之间，注解还在。"""
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(plan=ValuePlan(KIND_COMBO, options=_THEMES),
                                slot_cols=2),
    }))
    row = form.item(entry())

    assert kinds_of(row) == [
        (KIND_LABEL, 0, NAME_COLS),
        (KIND_COMBO, NAME_COLS, VALUE_COLS - 2),
        (KIND_SLOT, NAME_COLS + VALUE_COLS - 2, 2),
        (KIND_LABEL, NAME_COLS + VALUE_COLS, META_COLS),
    ]
    assert check_layout(row.layout) == ()
    assert row.layout[-1].variant == VARIANT_VALUE


def test_the_whole_value_cell_can_become_the_slot() -> None:
    """"整格换成一个自己造的控件"：值槽宽 0，空地占满值槽 + 注解槽。"""
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(
            plan=ValuePlan(KIND_COMBO, options=_THEMES),
            value_cols=0, slot_cols=VALUE_COLS + META_COLS, show_meta=False),
    }))
    row = form.item(entry())

    assert kinds_of(row) == [
        (KIND_LABEL, 0, NAME_COLS),
        (KIND_SLOT, NAME_COLS, VALUE_COLS + META_COLS),
    ]
    assert check_layout(row.layout) == ()
    assert FIELD_VALUE in row.data          # 值仍备着（控件要读就有）


def test_an_override_without_a_plan_still_uses_the_type_judgement() -> None:
    """只加空地、不管计划：值的组件仍由类型判断决定。"""
    form = SettingForm(RowOverrides({"ui.theme": RowOverride(slot_cols=1)}))
    row = form.item(entry())

    assert [spec.kind for spec in row.layout] == [
        KIND_LABEL, KIND_COMBO, KIND_SLOT, KIND_LABEL,      # 注解槽默认保留
    ]


def test_a_layout_that_does_not_fit_is_rejected() -> None:
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(value_cols=VALUE_COLS, slot_cols=VALUE_COLS),
    }))
    with pytest.raises(ValueError, match="版位对不上"):
        form.item(entry())


# ===========================================================================
# 计划：例外点名了就**不**再问类型判断
# ===========================================================================
def test_naming_a_plan_overrides_the_type_judgement() -> None:
    """两个候选时类型判断给勾选框，例外点名下拉 → 就是下拉。"""
    row = entry(choices=("default", "dark"))
    assert SettingForm().plan_of(row).kind == KIND_CHOICE      # 类型判断

    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(
            plan=lambda item: ValuePlan(KIND_COMBO, options=item.choices)),
    }))
    value_spec = form.item(row).layout[1]
    assert value_spec.kind == KIND_COMBO
    assert value_spec.options == ("default", "dark")


def test_the_same_gate_applies_to_an_overridden_plan() -> None:
    """值不在候选里 → 只读（例外也不能把这条闸绕过去）。"""
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(plan=ValuePlan(KIND_COMBO, options=_THEMES)),
    }))
    row = form.item(entry(value="handmade"))

    value_spec = row.layout[1]
    assert value_spec.kind == KIND_LABEL
    assert value_spec.variant == VARIANT_VALUE


# ===========================================================================
# 数据：值 / 名字 / 注解都还在
# ===========================================================================
def test_the_row_still_carries_its_data() -> None:
    form = SettingForm(RowOverrides({
        "ui.theme": RowOverride(plan=ValuePlan(KIND_COMBO, options=_THEMES),
                                slot_cols=1, show_meta=False),
    }))
    row = form.item(entry(value="dark"))

    assert row.data[FIELD_NAME] == "Theme"     # 显示名（例外行也走同一条）
    assert row.data[FIELD_VALUE] == "dark"
    assert FIELD_META in row.data           # 注解槽让出去了，但文字还在（给 tooltip 用）
    assert row.assemble is None             # 一行一个值：不需要还原钩子
    assert row.layout[1].variant == ""      # 值槽不是说明文字，没有变体
    assert row.layout[0].variant == VARIANT_FIELD


def test_an_entry_without_an_override_is_untouched() -> None:
    """表里没有的名字：一个字段都不该变。"""
    plain = SettingForm().item(entry(name="ui.language", choices=()))
    with_table = SettingForm(
        RowOverrides({"ui.theme": RowOverride(slot_cols=1)})
    ).item(entry(name="ui.language", choices=()))
    assert plain.layout == with_table.layout
    assert plain.data == with_table.data
