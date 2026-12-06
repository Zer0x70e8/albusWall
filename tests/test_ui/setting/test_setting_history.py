# test_setting_history: 撤销 / 重做栈的规矩（纯数据，不碰 Qt、不写配置）。

"""``ui/setting/history.py`` 的契约：**记什么**（两步一条记录）、**怎么移位**
（撤销 ⇄ 重做）、以及几条容易写错的规矩：

* 一次新改动清空重做栈（历史分叉，旧的"未来"作废）；
* 长度有上限（丢最旧的，不留无限内存）；
* 「撤销这一行」只认**栈顶**（从中间抽一条重放会改掉别的行的前提）；
* 栈顶是"看一眼"和"移走"两件事（重放失败时栈不能已经被吞掉 —— 那条规矩由
  presenter 的 ``undo`` 用例钉住）。
"""

from __future__ import annotations

import pytest

from albuswall.ui.setting.history import (
    HISTORY_LIMIT,
    KIND_DEFAULTS,
    KIND_RESETS,
    KIND_VALUE,
    EditStep,
    SettingEdit,
    SettingHistory,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def value_edit(name: str, before: object, after: object) -> SettingEdit:
    """一次普通的值改动（两个方向都写值）。"""
    return SettingEdit(
        name=name,
        undo=EditStep(KIND_VALUE, name, before),
        redo=EditStep(KIND_VALUE, name, after),
    )


def mark_edit(name: str, before: object, kind: str) -> SettingEdit:
    """一次"意图"改动（设置为默认 / 重设）：撤销写值，重做再发意图。"""
    return SettingEdit(
        name=name,
        undo=EditStep(KIND_VALUE, name, before),
        redo=EditStep(kind, name),
    )


# ===========================================================================
# 记录的形状
# ===========================================================================
def test_a_value_edit_has_two_value_steps():
    edit = value_edit("ui.theme", "dark", "light")

    assert edit.is_value_edit is True
    assert edit.undo.kind == KIND_VALUE and edit.undo.value == "dark"
    assert edit.redo.kind == KIND_VALUE and edit.redo.value == "light"


def test_a_mark_edit_undone_by_a_value_and_redone_by_the_same_intent():
    """「设置为默认」撤销时要**写回一个值**，重做时要再发一次**意图**。"""
    for kind in (KIND_DEFAULTS, KIND_RESETS):
        edit = mark_edit("ui.theme", "dark", kind)
        assert edit.undo.kind == KIND_VALUE and edit.undo.value == "dark"
        assert edit.redo.kind == kind and edit.redo.value is None
        assert edit.is_value_edit is False


def test_an_edit_step_rejects_an_unknown_kind_and_an_empty_name():
    with pytest.raises(ValueError):
        EditStep("explode", "ui.theme")
    with pytest.raises(ValueError):
        EditStep(KIND_VALUE, "   ")


# ===========================================================================
# 入栈 / 移位
# ===========================================================================
def test_a_fresh_history_can_do_neither():
    history = SettingHistory()

    assert history.can_undo is False
    assert history.can_redo is False
    assert history.peek_undo() is None
    assert history.peek_redo() is None
    assert history.undo_name == ""
    # 空栈上的移位是安全的空操作
    assert history.commit_undo() is None
    assert history.commit_redo() is None


def test_pushing_makes_undo_available_and_names_the_row():
    history = SettingHistory()
    history.push(value_edit("ui.theme", "dark", "light"))

    assert history.can_undo is True
    assert history.can_redo is False
    assert history.undo_count == 1
    assert history.undo_name == "ui.theme"
    assert history.has_undo_for("ui.theme") is True
    assert history.has_undo_for("ui.language") is False


def test_commit_undo_moves_the_top_over_to_redo():
    history = SettingHistory()
    edit = value_edit("ui.theme", "dark", "light")
    history.push(edit)

    assert history.commit_undo() is edit
    assert history.can_undo is False
    assert history.can_redo is True
    assert history.peek_redo() is edit


def test_commit_redo_moves_it_back():
    history = SettingHistory()
    edit = value_edit("ui.theme", "dark", "light")
    history.push(edit)
    history.commit_undo()

    assert history.commit_redo() is edit
    assert history.can_redo is False
    assert history.undo_name == "ui.theme"


def test_the_stack_is_last_in_first_out():
    history = SettingHistory()
    first = value_edit("ui.theme", "a", "b")
    second = value_edit("ui.language", "zh_CN", "en_US")
    history.push(first)
    history.push(second)

    assert history.commit_undo() is second
    assert history.commit_undo() is first


def test_a_new_edit_clears_the_redo_stack():
    """历史分叉：改了一次新的，旧的"未来"就不该再能重做。"""
    history = SettingHistory()
    history.push(value_edit("ui.theme", "dark", "light"))
    history.commit_undo()
    assert history.can_redo is True

    history.push(value_edit("ui.language", "zh_CN", "en_US"))

    assert history.can_redo is False
    assert history.redo_count == 0


def test_clear_drops_both_stacks():
    history = SettingHistory()
    history.push(value_edit("ui.theme", "dark", "light"))
    history.commit_undo()
    history.push(value_edit("ui.theme", "dark", "light"))

    history.clear()

    assert history.can_undo is False and history.can_redo is False
    assert history.undo_count == history.redo_count == 0


def test_the_stack_keeps_at_most_the_limit_and_drops_the_oldest():
    history = SettingHistory(limit=3)
    for index in range(5):
        history.push(value_edit("ui.theme", index, index + 1))

    assert history.undo_count == 3
    # 剩下的是最近三步：undo 载荷 4 / 3 / 2（最旧的两步被丢掉）
    assert [history.commit_undo().undo.value for _ in range(3)] == [4, 3, 2]


def test_the_default_limit_is_bounded():
    history = SettingHistory()
    for index in range(HISTORY_LIMIT + 5):
        history.push(value_edit("ui.theme", index, index + 1))

    assert history.undo_count == HISTORY_LIMIT
