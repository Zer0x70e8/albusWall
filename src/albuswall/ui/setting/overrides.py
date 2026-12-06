#
"""某一**条**设置的特殊处理：不走「类型 → 组件」那条判断。

为什么单独一层
==============

:mod:`albuswall.ui.setting.kinds` 按**声明**（注解 / 候选）决定"这类值用什么
组件画"，所以它天生不认识"是哪一条设置"。而例外总是按**名字**来的：

* 某一条要一个组合控件（下拉 + 按钮），类型判断想不到这个组合；
* 某一条要在最右边加一个真按钮（"打开主题样式表"这种），那是控件不是值；
* 某一条的版位跟别人不一样（把注解槽让给按钮）。

把这些写进 ``kinds`` 会把"类型判断"偷偷变成"按名字判断"，两层就此纠缠。于是
例外住在这里，按点号名登记，和类型判断并列：

::

    kinds      声明（类型 / 候选）  → ValuePlan        不认识具体哪一条
    overrides  点号名               → RowOverride      唯一认识"具体哪一条"的
    rows       计划 + 版位          → FormRow          不碰 Qt 控件

一行里那块**真控件**怎么摆
==========================

``RowOverride.slot_cols`` 声明"最右边留几列给真控件"，版位里就多出一个
``KIND_SLOT`` 格子 —— 那一格委托**什么都不画**（见
:data:`~albuswall.ui.widgets.delegate.KIND_SLOT`）。控件本身由视图摆：
:meth:`~albuswall.ui.setting.view.SettingView.set_row_overrides` 之后，视图按
``slot_factory`` 造它、按同一份几何把它放成视口的真子控件。于是"那个按钮是什么、
点了做什么"完全不归本包管。

它是**可选的、注入的**
======================

这里只有机制（数据 + 查表），没有任何一条具体的例外 —— 本层（视图）不认识
主题、也不认识 presenter。谁认识，谁就把一张 :class:`RowOverrides` 交给视图
（本项目的例子见 ``ui/presenter/settings_rows.py``）。默认一张空表 = 一切照旧
按类型判断。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .kinds import ValuePlan

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查器
    from PySide6.QtWidgets import QWidget

    from .entries import SettingEntry

__all__ = [
    "OverrideMap",
    "PlanFactory",
    "RowOverride",
    "RowOverrides",
    "SlotFactory",
]

#: 真控件的工厂：``SettingEntry -> QWidget``（视图拿它造那一行最右边的控件）。
SlotFactory = Callable[["SettingEntry"], "QWidget"]

#: 计划的工厂：按设置本身算出计划（候选这类"每次都要重算"的东西用它）。
PlanFactory = Callable[["SettingEntry"], ValuePlan]

#: 名 → 例外。
OverrideMap = Mapping[str, "RowOverride"]


@dataclass(frozen=True)
class RowOverride:
    """一条设置的例外：值组件、版位、最右边那块真控件。

    五个字段各自独立，全都可以不写（全不写 = 与默认行同形，没有意义）：

    :plan: 值槽用哪个组件。``None`` = 仍按类型判断（只改版位 / 加控件时用它）；
        给 :class:`~albuswall.ui.setting.kinds.ValuePlan` 就是**明着推翻**类型判断
        （"这一条永远是下拉，不管候选有几个"）；给工厂则每次按设置现算。
    :value_cols: 值槽占几列（``None`` = 默认值槽；``0`` = 不留值槽，整块给真控件）。
    :slot_cols: 值槽之后、最右边留几列给真控件（``0`` = 不留）。
    :show_meta: 保留右侧灰注解（``类型 · 文件 · 状态``）吗？关掉就把那几列让给
        值槽 / 真控件 —— 想让按钮真的顶到最右一列时关掉它。
    :slot_factory: 真控件的工厂。只声明 ``slot_cols`` 不给工厂是允许的（那一格
        空着，等于留白）；给了工厂却没留列则直接报错 —— 控件没有地方可摆。
    """

    plan: ValuePlan | PlanFactory | None = None
    value_cols: int | None = None
    slot_cols: int = 0
    show_meta: bool = True
    slot_factory: SlotFactory | None = None

    def __post_init__(self) -> None:
        if self.slot_cols < 0:
            raise ValueError(f"slot_cols 不能为负（{self.slot_cols}）")
        if self.value_cols is not None and self.value_cols < 0:
            raise ValueError(f"value_cols 不能为负（{self.value_cols}）")
        if self.slot_factory is not None and self.slot_cols <= 0:
            raise ValueError("给了 slot_factory 却没留 slot_cols：控件没有地方可摆")

    @property
    def has_slot(self) -> bool:
        """这一行有没有留一块地给真控件。"""
        return self.slot_cols > 0

    def resolved_plan(self, entry: "SettingEntry") -> ValuePlan | None:
        """这一行的计划：``None`` = 不干预（仍按类型判断）。"""
        plan = self.plan
        if plan is None or isinstance(plan, ValuePlan):
            return plan
        return plan(entry)


class RowOverrides:
    """``点号名 → RowOverride`` 的表（不可变视图；空表 = 一切照旧）。

    做成一个对象而不是裸 ``dict``：传进 :class:`~albuswall.ui.setting.rows.SettingForm`
    之后不该被谁顺手改掉，查的时候也只需要 ``for_entry(entry)`` 这一个动词。
    """

    def __init__(self, rows: OverrideMap | None = None) -> None:
        self._rows: dict[str, RowOverride] = dict(rows or {})

    def for_name(self, name: str) -> RowOverride | None:
        """点号名 → 例外；没有 → ``None``。"""
        return self._rows.get(str(name or ""))

    def for_entry(self, entry: "SettingEntry | None") -> RowOverride | None:
        """一条设置 → 例外；没有（或不是设置行）→ ``None``。"""
        return None if entry is None else self.for_name(entry.name)

    @property
    def names(self) -> tuple[str, ...]:
        """登记了例外的点号名（诊断 / 用例用）。"""
        return tuple(sorted(self._rows))

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return bool(self._rows)

    def __contains__(self, name: object) -> bool:
        return name in self._rows

    def __repr__(self) -> str:  # pragma: no cover - 只为人看
        return f"RowOverrides({', '.join(self.names) or '—'})"
