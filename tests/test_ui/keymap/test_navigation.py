# test_navigation: 导航动作表（NavAction / NavTable / NavContext）的声明契约。

"""``ui/keymap/navigation.py`` 是「UI 自己声明操作入口」的机制层，负责四件事：

1. **解析**：动作的默认键位一律走 ``parse_sequences``（``""`` / ``[]`` =
   不绑；拼错的键位必须当场抛错，而不是静默失效）；
2. **去重**：同一张表里动作 id 唯一、键位**身份**唯一（``Shift+Tab`` 与
   ``Backtab`` 是同一把物理键，算重复）；
3. **分层**：模式覆盖表在前、基线表在后；覆盖表按「同名 id」或「同一把键」
   赢 —— 这正好表达「编辑态里 ``a`` 是 adjust，不再是 album」；
4. **归属**：动作 id 必须以上下文名为前缀；上下文名与模式名非空。

本模块只测机制，不碰任何 QWidget（视图侧的入口一致性在
``tests/test_ui/test_navigation_entries.py``）。

本目录可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def nav():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui.keymap import navigation as module

    return module


def sequence(text: str):
    from albuswall.ui.keymap import KeySequence

    return KeySequence.parse(text)


# ---------------------------------------------------------------------------
# 构造：键位解析 / 必填项校验
# ---------------------------------------------------------------------------
def test_action_coerces_key_text():
    module = nav()
    item = module.action("ctx.save", "Ctrl+S", handler=lambda: True)
    assert [str(key) for key in item.keys] == ["Ctrl+S"]

    many = module.action("ctx.next", ("J", "Down"), handler=lambda: True)
    assert [str(key) for key in many.keys] == ["J", "Down"]

    empty = module.action("ctx.none", "", handler=lambda: True)
    assert empty.keys == ()


def test_action_rejects_bad_declarations():
    module = nav()
    from albuswall.ui.keymap import InvalidKeySequence

    with pytest.raises(module.NavigationError):
        module.action("", handler=lambda: True)
    with pytest.raises(module.NavigationError):
        module.action("ctx.bad", handler="not-callable")
    with pytest.raises(InvalidKeySequence):
        module.action("ctx.bad", "NopeKey", handler=lambda: True)
    with pytest.raises(module.NavigationError):
        module.action(
            "ctx.bad", enabled=1, handler=lambda: True)


def test_action_defaults_are_off_for_navigation_claims():
    """默认**不认领**导航键：认领必须显式声明（页面不碰方向键 / Tab / Esc）。"""
    module = nav()
    assert module.action("ctx.open", "Enter", handler=lambda: True).claim_navigation is False
    assert module.action(
        "ctx.next", "Down", handler=lambda: True,
        claim_navigation=True).claim_navigation is True


# ---------------------------------------------------------------------------
# NavTable：id 唯一、键位身份唯一、按身份查找
# ---------------------------------------------------------------------------
def test_table_rejects_duplicate_ids_and_keys():
    module = nav()
    with pytest.raises(module.NavigationError):
        module.table(
            module.action("ctx.a", "A", handler=lambda: True),
            module.action("ctx.a", "B", handler=lambda: True),
        )
    # Shift+Tab / Backtab 是同一把物理键：身份相同 → 重复
    with pytest.raises(module.NavigationError):
        module.table(
            module.action("ctx.a", "Shift+Tab", handler=lambda: True),
            module.action("ctx.b", "Backtab", handler=lambda: True),
        )


def test_table_lookup_by_key_identity():
    module = nav()
    table = module.table(
        module.action("ctx.delete", ("Delete",), handler=lambda: True),
        module.action("ctx.back", ("Esc",), handler=lambda: True),
    )
    # 配置写 ``Delete``、注册表存 Qt 规范化的 ``Del``：查找按身份，不按文本
    assert table.lookup(sequence("Del")).id == "ctx.delete"
    assert table.lookup(sequence("Escape")).id == "ctx.back"
    assert table.lookup(sequence("Z")) is None
    assert table.keys_for("ctx.delete") == (sequence("Del"),)


def test_table_skips_disabled_actions():
    module = nav()
    table = module.table(
        module.action(
            "ctx.next", "Down", handler=lambda: True, enabled=lambda: False),
    )
    assert table.lookup(sequence("Down")) is None


# ---------------------------------------------------------------------------
# NavContext：前缀归属 + 模式覆盖
# ---------------------------------------------------------------------------
def _demo_context(module):
    return module.context(
        "demo",
        baseline=module.table(
            module.action("demo.album", ("A",), handler=lambda: True),
            module.action("demo.close", ("Q",), handler=lambda: True),
        ),
        modes={
            "edit": module.table(
                module.action("demo.edit.adjust", ("A",), handler=lambda: True),
                module.action("demo.edit.save", ("S",), handler=lambda: True),
            ),
        },
    )


def test_context_enforces_id_prefix():
    module = nav()
    with pytest.raises(module.NavigationError):
        module.context(
            "demo",
            baseline=module.table(
                module.action("other.close", ("Q",), handler=lambda: True)),
        )


def test_mode_table_wins_by_same_key_or_id():
    module = nav()
    ctx = _demo_context(module)
    assert ctx.lookup("browse", sequence("A")).id == "demo.album"
    assert ctx.lookup("edit", sequence("A")).id == "demo.edit.adjust"
    # 基线里没有被覆盖的动作照常可用
    assert ctx.lookup("edit", sequence("Q")).id == "demo.close"
    # 未知模式按「没有额外覆盖」处理
    assert ctx.lookup("no-such-mode", sequence("A")).id == "demo.album"


def test_mode_table_wins_by_same_action_id():
    module = nav()
    ctx = module.context(
        "demo",
        baseline=module.table(
            module.action("demo.close", ("Q",), handler=lambda: True)),
        modes={
            "edit": module.table(
                module.action("demo.close", ("E",), handler=lambda: True)),
        },
    )
    merged = ctx.table("edit")
    assert [item.id for item in merged.actions] == ["demo.close"]
    assert merged.keys_for("demo.close") == (sequence("E"),)
    # 基线的那颗键不再出现（覆盖的是动作，不只是键）
    assert merged.lookup(sequence("Q")) is None


def test_context_find_and_mode_names():
    module = nav()
    ctx = _demo_context(module)
    assert ctx.mode_names() == ("edit",)
    assert ctx.find("demo.album").id == "demo.album"
    assert ctx.find("demo.edit.save").id == "demo.edit.save"
    assert ctx.find("demo.nope") is None


def test_provider_protocol_is_runtime_checkable():
    module = nav()

    class Fake:
        def navigation_context(self):
            return None

    assert isinstance(Fake(), module.NavigationActionsProvider)
    assert not isinstance(object(), module.NavigationActionsProvider)
