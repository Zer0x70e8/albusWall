# test_state: 轻量状态机（模式迁移 + dump 日志）。

"""``ui/state.py`` 是「所有模式」共用的状态机：

1. **声明**：状态集合 / 允许的迁移 / 初始态在构造时校验，声明错当场炸；
2. **迁移**：非法迁移只记 warning、保持原状（界面不该因此崩）；
3. **dump**：一行 ``name=current (allowed: a|b|c)``，每次真实迁移打进 trace。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def machine():
    from albuswall.ui.state import StateMachine

    return StateMachine


# ---------------------------------------------------------------------------
# 构造校验
# ---------------------------------------------------------------------------
def test_construction_rejects_bad_declarations():
    StateMachine = machine()

    with pytest.raises(ValueError):
        StateMachine("demo", [])
    with pytest.raises(ValueError):
        StateMachine("demo", ["a", "a"])
    with pytest.raises(ValueError):
        StateMachine("demo", ["a", "b"], initial="c")
    with pytest.raises(ValueError):
        StateMachine(
            "demo", ["a", "b"],
            transitions={"a": ("b",), "c": ("b",)})
    with pytest.raises(ValueError):
        StateMachine(
            "demo", ["a", "b"], transitions={"a": ("nope",)})


def test_default_transitions_are_free_between_states():
    StateMachine = machine()
    sm = StateMachine("detail.mode", ["browse", "edit", "organize"])
    assert sm.current == "browse"          # 首个状态 = 初始态
    assert sm.allowed == frozenset({"browse", "edit", "organize"})
    assert sm.go("edit") == "edit"
    assert sm.go("organize") == "organize"


def test_explicit_transitions_are_respected():
    StateMachine = machine()
    sm = StateMachine(
        "settings.mode", ["normal", "edit"],
        transitions={"normal": ("edit",), "edit": ("normal",)},
        initial="normal",
    )
    assert sm.can("edit") is True
    assert sm.can("normal") is False       # 自己不可「迁移」到自查无意义
    assert sm.go("edit") == "edit"
    assert sm.go("normal") == "normal"


def test_illegal_transition_is_ignored_not_raised():
    StateMachine = machine()
    sm = StateMachine(
        "settings.mode", ["normal", "edit"],
        transitions={"normal": ("edit",), "edit": ()},
        initial="normal",
    )
    sm.go("edit")
    # edit 没有出口：非法迁移保持原状，不炸
    assert sm.go("normal") == "edit"
    assert sm.go("unknown-state") == "edit"


def test_same_state_is_noop():
    StateMachine = machine()
    sm = StateMachine("demo", ["a", "b"])
    assert sm.go("a") == "a"


def test_reset_returns_to_first_state():
    StateMachine = machine()
    sm = StateMachine("demo", ["a", "b"])
    sm.go("b")
    assert sm.reset() == "a"


def test_dump_is_one_readable_line():
    StateMachine = machine()
    sm = StateMachine("detail.mode", ["browse", "edit", "organize"])
    text = sm.dump()
    assert text.startswith("detail.mode=browse")
    assert "allowed:" in text
    assert "edit" in text and "organize" in text

    sm.go("edit")
    assert sm.dump().startswith("detail.mode=edit")


def test_transitions_are_logged_with_dump(caplog):
    """每次真实迁移都打一条可读的 trace（级别由日志配置决定）。"""
    from albuswall.log import TRACE

    caplog.set_level(TRACE, logger="albuswall.ui.state")
    StateMachine = machine()
    sm = StateMachine(
        "detail.mode", ["browse", "edit", "organize"])
    sm.go("edit")

    lines = [r.getMessage() for r in caplog.records
             if r.name == "albuswall.ui.state"]
    assert any("state: detail.mode browse -> edit" in line for line in lines)
