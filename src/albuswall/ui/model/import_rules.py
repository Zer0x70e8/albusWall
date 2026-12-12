# -*- coding: utf-8 -*-
"""导入规则列表模型：**一行 = 一条规则**，左边条件、右边处理。

为什么单独一个模型
------------------
源详情页的「导入规则」不再是"一大段 JSON 文本"，而是一张列表：用户一眼看得
出"哪条规则在什么条件下干什么"。列表的每一行仍然是**同一份 JSON 数组**里的
一个元素 —— 底部那个单条编辑器改的就是选中行，改完立刻在行上体现。

两条 role（与设置页同一套约定，见
:mod:`~albuswall.ui.widgets.delegate.dual_render_delegate.spec`）：

* :data:`DataRole`   —— ``{"conditions": ..., "actions": ...}``（委托取值）；
* :data:`LayoutRole` —— 两个 :class:`GridSpec`：左 6 列条件、右 6 列处理。

"这两段文字怎么写"由外面喂进来
------------------------------
本模型**不认识规则语义**（什么算命中条件、什么算处理），那是
``service/importer/rules.py`` 的事。按 ``ui/model/`` 的分层约定（见包文档：
模型层不 import dto、更不 import service），这里只定义：

* :class:`ImportRuleRow` —— "一行长什么样"的数据形状；
* :data:`RuleFormatter`  —— ``dict -> ImportRuleRow`` 的可调用签名；
* :meth:`ImportRuleListModel.set_format_rule` —— presenter 注入真正的格式化器
  （``ui/presenter/source_form.py`` 的 ``import_rule_row``，它才认识 service）。

没有注入时退回一个**不做解释**的兜底：整条规则压成一行 JSON。列表因此永远
有东西可显示，而"规则到底什么意思"仍然只有一份实现。

占位文案（"没配处理" / "这条规则读不懂"）用 ``self.tr`` 取：模型是
``QObject``，``lupdate`` 也扫得到 —— 界面层的翻译链路不用为它开例外。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from albuswall.ui.widgets.delegate import (
    ELIDE_MIDDLE,
    KIND_LABEL,
    VARIANT_FIELD,
    VARIANT_VALUE,
    DataRole,
    GridSpec,
    LayoutRole,
)

__all__ = [
    "CONDITION_COLS",
    "ImportRuleListModel",
    "ImportRuleRow",
    "RuleFormatter",
    "RuleRole",
    "rule_layout",
]

#: 这一行对应的**原始规则 dict**（可写回、可复制）。
#:
#: 从 ``UserRole + 20`` 起：``UserRole`` / ``+1`` 已被委托占用（见 spec.py），
#: 设置页另外用到 ``+10``～``+12`` —— 换一个区段避免"两条 role 撞号"这种
#: 只在某一行才炸的事故。
RuleRole = Qt.ItemDataRole.UserRole + 20

#: 左侧条件占几列（12 栅格的前半）。
CONDITION_COLS = 6


def rule_layout() -> tuple[GridSpec, ...]:
    """一行的版位：左半条件、右半处理（都是只读文字）。

    ``elide=middle``：条件 / 处理都是"一串键值"，两头都比中间重要 —— 右边省略
    会把最后几个模式剪掉，左边省略又看不出是哪一个键。
    """
    return (
        GridSpec(
            field="conditions", col=0, w=CONDITION_COLS,
            kind=KIND_LABEL, variant=VARIANT_VALUE, elide=ELIDE_MIDDLE,
        ),
        GridSpec(
            field="actions", col=CONDITION_COLS, w=12 - CONDITION_COLS,
            kind=KIND_LABEL, variant=VARIANT_FIELD, elide=ELIDE_MIDDLE,
        ),
    )


@dataclass(frozen=True, slots=True)
class ImportRuleRow:
    """一行的**渲染快照**（由外面注入的格式化器算出来）。"""

    #: 规则名（``name``；没写时为空串）。
    name: str = ""
    #: 命中条件的一段话（``dirs: walls · suffix: .png``；不限制时 ``*``）。
    conditions: str = ""
    #: 命中后做什么的一段话（``set city=Shanghai · album W · tags a/b``）。
    actions: str = ""
    #: 原始规则 dict（写回 / 复制用）。
    rule: Mapping[str, Any] = None  # type: ignore[assignment]
    #: 导入链路能不能理解这条规则（``False`` 时那一行按"读不懂"显示）。
    valid: bool = True


#: ``dict -> 一行文字``；presenter 通过 :meth:`ImportRuleListModel.set_format_rule`
#: 注入（默认见 :func:`plain_rule_row`）。
RuleFormatter = Callable[[Mapping[str, Any]], ImportRuleRow]


def plain_rule_row(raw: Mapping[str, Any]) -> ImportRuleRow:
    """兜底格式化器：**不解释语义**，把整条规则压成一行 JSON。

    没有 presenter 注入时用它（例如只造模型做实验）。界面上正常不会走到：
    源详情页在 ``install_import_rules_editor`` 里换了真正的格式化器。
    """
    rule = dict(raw) if isinstance(raw, Mapping) else {}
    if not rule:
        return ImportRuleRow(rule=rule, conditions="*")
    return ImportRuleRow(
        name=str(rule.get("name") or ""),
        conditions=json.dumps(rule, ensure_ascii=False, sort_keys=True),
        rule=rule,
    )


class ImportRuleListModel(QAbstractTableModel):
    """一个源的导入规则（一行一条，单列，行内左右分区由委托画）。"""

    def __init__(
            self,
            *,
            format_rule: RuleFormatter | None = None,
            parent=None,
    ) -> None:
        super().__init__(parent)
        #: ``dict -> ImportRuleRow``（默认 :func:`plain_rule_row`）。
        self._format_rule: RuleFormatter = format_rule or plain_rule_row
        self._rules: list[Mapping[str, Any]] = []
        #: 与 ``_rules`` 一一对应的渲染快照；一次性算好，``paint`` 不再重复解析。
        self._rows: list[ImportRuleRow] = []

    # ------------------------------------------------------------------ #
    # Qt 接口
    # ------------------------------------------------------------------ #
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802 - Qt 命名
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802 - Qt 命名
        return 0 if parent.isValid() else 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == DataRole:
            return {
                "conditions": (
                    row.conditions if row.valid else self.tr("invalid rule")
                ),
                "actions": (
                    "" if not row.valid
                    else row.actions or self.tr("no action")
                ),
            }
        if role == LayoutRole:
            return rule_layout()
        if role == RuleRole:
            return row.rule
        if role == Qt.ItemDataRole.DisplayRole:
            text = f"{row.conditions} → {row.actions}"
            return f"[{row.name}] {text}" if row.name else text
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.data(index, Qt.ItemDataRole.DisplayRole)
        return None

    def setData(  # noqa: N802 - Qt 命名
            self, index: QModelIndex, value: Any,
            role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        """只有 :data:`RuleRole` 可写（委托不编辑列表行，那是编辑器的活）。"""
        if role != RuleRole or not index.isValid():
            return False
        if not (0 <= index.row() < len(self._rules)):
            return False
        self.set_rule(index.row(), value)
        return True

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    # ------------------------------------------------------------------ #
    # 格式化器
    # ------------------------------------------------------------------ #
    def set_format_rule(self, formatter: RuleFormatter | None) -> None:
        """换格式化器并重算全部行（presenter 在装配时注入一次）。"""
        self._format_rule = formatter or plain_rule_row
        info = self._make_row
        self._rows = [info(rule) for rule in self._rules]
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, 0),
                [DataRole, LayoutRole],
            )

    # ------------------------------------------------------------------ #
    # 数据入口
    # ------------------------------------------------------------------ #
    def rules(self) -> list[dict[str, Any]]:
        """当前的规则数组（**副本**：调用方拿到的是一份可以随便改的 list）。"""
        return [dict(rule) for rule in self._rules]

    def rule_at(self, row: int) -> Mapping[str, Any] | None:
        """第 ``row`` 条的原始规则；越界返回 ``None``。"""
        if 0 <= row < len(self._rules):
            return self._rules[row]
        return None

    def row_info(self, row: int) -> ImportRuleRow | None:
        """第 ``row`` 条的渲染快照（用例 / 排错看"这一行长什么样"）。"""
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def set_rules(self, rules) -> None:
        """整表替换（打开详情、回填表单时用）。"""
        self.beginResetModel()
        self._rules = [_as_rule(rule) for rule in (rules or [])]
        self._rows = [self._make_row(rule) for rule in self._rules]
        self.endResetModel()

    def set_rule(self, row: int, rule: Mapping[str, Any]) -> None:
        """替换第 ``row`` 条（单条编辑器提交走这里）。"""
        if not (0 <= row < len(self._rules)):
            return
        self._rules[row] = _as_rule(rule)
        self._rows[row] = self._make_row(self._rules[row])
        index = self.index(row, 0)
        self.dataChanged.emit(index, index, [DataRole, LayoutRole, RuleRole])

    def insert_rule(self, row: int | None, rule=None) -> int:
        """在第 ``row`` 处插入一条（``None`` = 追加），返回它的行号。"""
        position = len(self._rules) if row is None else max(
            0, min(int(row), len(self._rules)))
        new_rule = _as_rule(rule) if rule is not None else {}
        self.beginInsertRows(QModelIndex(), position, position)
        self._rules.insert(position, new_rule)
        self._rows.insert(position, self._make_row(new_rule))
        self.endInsertRows()
        return position

    def remove_rule(self, row: int) -> bool:
        """删掉第 ``row`` 条；越界返回 ``False``。"""
        if not (0 <= row < len(self._rules)):
            return False
        self.beginRemoveRows(QModelIndex(), row, row)
        del self._rules[row]
        del self._rows[row]
        self.endRemoveRows()
        return True

    def move_rule(self, row: int, delta: int) -> int:
        """把第 ``row`` 条上移 / 下移 ``delta`` 行，返回**移动后**的行号。

        越界时不动（返回原行号）—— 按钮在边界上禁用之外还有这一层兜底，
        免得键盘 / 脚本路径把规则挪出数组。
        """
        target = row + int(delta)
        if not (0 <= row < len(self._rules)) or not (
                0 <= target < len(self._rules)) or target == row:
            return row
        self.beginMoveRows(QModelIndex(), row, row, QModelIndex(), target)
        rule = self._rules.pop(row)
        info = self._rows.pop(row)
        self._rules.insert(target, rule)
        self._rows.insert(target, info)
        self.endMoveRows()
        return target

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _make_row(self, rule: Mapping[str, Any]) -> ImportRuleRow:
        """跑一次格式化器；格式化器自己抛异常也不该让列表炸掉。"""
        try:
            return self._format_rule(rule)
        except Exception:  # noqa: BLE001 —— 显示层的失败降级到"读不懂"
            return ImportRuleRow(rule=rule, valid=False)


def _as_rule(rule: Any) -> dict[str, Any]:
    """写进模型的每条规则都存成独立 dict（模型内部的元素不再共享引用）。"""
    if isinstance(rule, Mapping):
        return dict(rule)
    return {}
