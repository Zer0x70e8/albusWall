# -*- coding: utf-8 -*-
"""导入规则列表的委托：设置页那套栅格委托的**派生**，只是行更矮、只有两格。

为什么派生而不是另写一个
------------------------
:class:`~albuswall.ui.widgets.delegate.dual_render_delegate.DualRenderDelegate`
已经把"一行按 12 栅格摆若干子部件、平时离屏画 / 点开换真编辑器"这件事做完了，
设置页用的就是它。导入规则的一行是两段只读文字（左条件 / 右处理），需要的
差异只有两处：

* **行高**：设置行是 40px 起的双行条目；规则行是单行摘要，``GRID_ROW_H``
  压到 :data:`RULE_ROW_H`，一屏能看六七条；
* **列分割**：条件 6 列 + 处理 6 列（:func:`rule_layout`，与模型共用同一份
  版位），不是设置页那种"说明槽 + 内容到底"。

除此之外一律照旧 —— 绘制、命中测试、样式下发都还是基类那份，所以主题切换、
``GridTable.setStyleSheet`` 转发、``install_grab_painter`` 兜底都不必重做。

编辑：本委托**不开编辑器**。一条规则是嵌套 JSON（``match`` / ``set`` /
``albums`` / ``tags``），栅格塞不下那种形状；编辑交给列表下面的单条编辑器
（见 ``ui/window/source/detail_widget.py``），提交后模型重算这一行。
"""

from __future__ import annotations

from PySide6.QtCore import QSize

from albuswall.ui.model.import_rules import CONDITION_COLS, rule_layout
from albuswall.ui.widgets.delegate import DualRenderDelegate, GridSpec

__all__ = ["ImportRuleDelegate", "RULE_ROW_H"]

#: 单个纵向栅格单位的高度（一行 = 一个单位）。
#:
#: 比设置页的 40 矮：规则行只有一行文字，且列表经常要在一屏里放好几条。
RULE_ROW_H = 30


class ImportRuleDelegate(DualRenderDelegate):
    """一条规则 = 一行的委托（左条件 / 右处理两段只读文字）。"""

    GRID_ROW_H = RULE_ROW_H

    #: 左侧条件占的列数（右半处理 = 12 - 本值）。
    CONDITION_COLS = CONDITION_COLS

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 命名
        """行高恒等于一个栅格单位（规则行没有多行内容）。"""
        return QSize(max(120, option.rect.width()), self.GRID_ROW_H)

    @staticmethod
    def layout() -> tuple[GridSpec, ...]:
        """本委托认可的行版位（模型侧同一份，见 :func:`rule_layout`）。"""
        return rule_layout()
