#
"""改错了怎么办：设置页的**撤销 / 重做栈**（纯数据，不碰 Qt、不写配置）。

为什么是一层独立的数据
=====================

"撤销"看起来简单 —— 记住旧值，再写回去。真做起来有两件事必须说清楚，否则这个
功能会在最需要它的时候（就是刚写坏了一次）失灵：

1. **写回有三条路径**（见 :class:`~albuswall.ui.presenter.settings_presenter.
   SettingsPresenter`）：普通配置值（``write_back``）、全局键位
   （``_write_shortcut``，走注册表 + ``shortcuts.ini``）、以及两条"不写值而是写
   意图"的（``defaults`` = 文件里删掉那一行 / ``resets`` = 把默认值写成当前值）。
   只记"旧值"是不够的：撤销一次「设置为默认」要**写回**一个值，而重做它要再发
   一次同样的**意图** —— 两个方向走的不是同一条路。所以一条记录里存的是**两步**
   （:class:`EditStep`），每一步都带着"该用哪条路径"和"载荷是什么"；
2. **失败不进栈**：一次被配置器拒掉的写入（类型不对 / 写盘失败）什么都没改，
   它不该占掉一格撤销 —— 否则按一次撤销会把更早的一次真实改动撤掉，而用户看到
   的是"撤销了什么都没发生"。所以调用方**先写、后入栈**（见 presenter 的
   ``_remember``）。

于是本模块只负责栈本身：入栈（顺带清空重做）、取栈顶、提交一次撤销 / 重做的
移位、清栈、以及"上一次改的是哪一条"（行菜单据此决定「撤销这一行」亮不亮）。
**怎么重放**是 presenter 的事 —— 它才知道三条路径各要调什么。

栈的规矩
========

* 一次新改动 → 重做栈清空（历史分叉时旧的"未来"作废，这是所有编辑器的共识）；
* 撤销 = 把栈顶移到重做栈（**先重放成功再移**：失败的那次不能悄悄吞掉）；
* 重做 = 反过来；
* 长度上限 :data:`HISTORY_LIMIT`：超出就丢最旧的那一条（内存有界，而且"撤销
  五十步"比"撤销五百步"更接近用户真要找的那一步）；
* 清栈只有一处触发：用户主动重读（``R`` / ⟳）。写回之后的那次自动重读**不清**
  —— 否则改一格就把刚记下的那一步忘了。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "HISTORY_LIMIT",
    "KIND_DEFAULTS",
    "KIND_RESETS",
    "KIND_VALUE",
    "EditStep",
    "SettingEdit",
    "SettingHistory",
]

#: 一步"用哪条写路径"：写一个值（普通配置行 / 全局键位的同一个入口）。
KIND_VALUE = "value"
#: 「设置为默认」：文件里那一行删掉，回落成声明的默认值。
KIND_DEFAULTS = "defaults"
#: 「重设」：把声明默认值的原文当成当前值写一遍（行仍是普通配置）。
KIND_RESETS = "resets"

#: 栈的长度上限（超了就丢最旧的一条）。50 步够撤回到"这次动手之前"，
#: 又不至于让一页配置在内存里留一整天。
HISTORY_LIMIT = 50


@dataclass(frozen=True, slots=True)
class EditStep:
    """一步重放：``kind`` 决定走哪条写路径，``value`` 是那一步的载荷。

    :kind: ``"value"`` / ``"defaults"`` / ``"resets"``（见上面那三个常量）。
        前者的 ``value`` 是要写下去的值；后两者不用 ``value``（那是意图，不是值）。
    :name: 点号名（``ui.theme`` / ``shortcuts.app.quit``）—— 身份永远是它。
    :value: 载荷。``kind == "value"`` 时是"用户改一次会提交回来的那个形态"
        （见 :func:`albuswall.ui.setting.rows.current_value`），所以重放与用户
        手改走的是**同一条**代码路径。
    """

    kind: str
    name: str
    value: Any = None

    def __post_init__(self) -> None:
        if self.kind not in (KIND_VALUE, KIND_DEFAULTS, KIND_RESETS):
            raise ValueError(f"unknown edit kind: {self.kind!r}")
        if not str(self.name or "").strip():
            raise ValueError("an edit step needs a setting name")


@dataclass(frozen=True, slots=True)
class SettingEdit:
    """一次成功的写入：撤销它要重放 ``undo``，重做它要重放 ``redo``。

    :name: 改的是哪一条（行菜单按它匹配「撤销这一行」）。
    :undo: 回到**改动之前**的那一步。
    :redo: 再做一遍**改动本身**的那一步。
    """

    name: str
    undo: EditStep
    redo: EditStep

    @property
    def is_value_edit(self) -> bool:
        """这一步改的是"一个值"吗（两个方向都写值 = 普通编辑）。"""
        return (self.undo.kind == KIND_VALUE and self.redo.kind == KIND_VALUE)


@dataclass
class SettingHistory:
    """两个栈 + 几条规矩（见模块文档）。

    刻意做成**可变对象**而不是"纯函数返回新历史"：presenter 在一次交互里要问
    "能不能撤销 / 上一次改的是谁 / 现在取栈顶" 好几次，每次复制一份栈没有必要，
    也没有任何一处需要"历史快照"。
    """

    #: 栈顶在末尾（``[-1]`` 是最近的一次）。
    limit: int = HISTORY_LIMIT
    _undo: list[SettingEdit] = field(default_factory=list, repr=False)
    _redo: list[SettingEdit] = field(default_factory=list, repr=False)

    # ------------------------------------------------------------------ #
    # 入栈 / 清栈
    # ------------------------------------------------------------------ #
    def push(self, edit: SettingEdit) -> None:
        """记下一次**已经成功**的写入；重做栈同时作废。"""
        self._undo.append(edit)
        self._redo.clear()
        overflow = len(self._undo) - max(1, int(self.limit))
        if overflow > 0:
            del self._undo[:overflow]

    def clear(self) -> None:
        """清空两个栈（用户主动重读配置时）。"""
        self._undo.clear()
        self._redo.clear()

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    @property
    def can_undo(self) -> bool:
        """还有可撤销的一步吗。"""
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        """还有可重做的一步吗。"""
        return bool(self._redo)

    @property
    def undo_count(self) -> int:
        """撤销栈里有几步（诊断 / 用例用）。"""
        return len(self._undo)

    @property
    def redo_count(self) -> int:
        """重做栈里有几步（诊断 / 用例用）。"""
        return len(self._redo)

    def peek_undo(self) -> SettingEdit | None:
        """栈顶那一步（下一步撤销会做什么）；空 → ``None``。"""
        return self._undo[-1] if self._undo else None

    def peek_redo(self) -> SettingEdit | None:
        """重做栈顶那一步；空 → ``None``。"""
        return self._redo[-1] if self._redo else None

    @property
    def undo_name(self) -> str:
        """上一次改动是哪一条设置（行菜单据此判断「撤销这一行」亮不亮）。"""
        top = self.peek_undo()
        return "" if top is None else top.name

    def has_undo_for(self, name: str) -> bool:
        """这一条设置的一次改动是不是**栈顶**。

        只有栈顶才算"撤销这一行"：从中间抽一条出来重放，会让它之后那些改动的
        前提（旧值）不再是事实 —— 那不是撤销，是无声地改掉别的行。
        """
        return self.undo_name == str(name or "")

    # ------------------------------------------------------------------ #
    # 移位（重放成功之后才调）
    # ------------------------------------------------------------------ #
    def commit_undo(self) -> SettingEdit | None:
        """把栈顶移到重做栈；返回刚移走的那一步。"""
        if not self._undo:
            return None
        edit = self._undo.pop()
        self._redo.append(edit)
        return edit

    def commit_redo(self) -> SettingEdit | None:
        """把重做栈顶移回撤销栈；返回刚移回的那一步。"""
        if not self._redo:
            return None
        edit = self._redo.pop()
        self._undo.append(edit)
        return edit
