# test_keymap_sequence: 键位文本 —— 规范化、形态判定、拒绝静默失败。

"""``ui/keymap/sequence.py`` 只对 Qt 的 PortableText 做三件事：

1. **规范化**（``ctrl+n`` → ``Ctrl+N``、``del`` → ``Del``）；
2. **拒绝** Qt 会静默吞掉的写法（拼错的键名 → 空串、只有修饰键、5 步和弦）；
3. **分类**（单按键 / 修饰组合 / 多步和弦），只用于内省与文档。

这一层是整张绑定表的地基：它一旦「静默放过」一个坏键位，用户在配置文件里
写的错字就会变成「按了没反应」，而且没有任何日志。所以这里的断言几乎全是
**反向**的——押「什么必须被拒」。

本目录（``tests/test_ui/keymap/``）自成一体，可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def sequence():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui.keymap import sequence as module

    return module


# ---------------------------------------------------------------------------
# 规范化：同一把物理键的多种写法都要收敛到 Qt 的规范形态
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("raw", "canonical"), [
    ("ctrl+n", "Ctrl+N"),
    ("Ctrl+Shift+p", "Ctrl+Shift+P"),
    ("del", "Del"),
    ("Delete", "Del"),
    ("escape", "Esc"),
    ("Escape", "Esc"),
    ("ins", "Ins"),
    ("Insert", "Ins"),
    ("Space", "Space"),
    ("F11", "F11"),
    ("Ctrl+,", "Ctrl+,"),
    ("Ctrl++", "Ctrl++"),
    ("G, G", "G, G"),
    ("Ctrl+K, Ctrl+C", "Ctrl+K, Ctrl+C"),
])
def test_canonical_sequence_normalizes(raw: str, canonical: str) -> None:
    """各种写法都收敛成 PortableText 的规范形式（``Delete`` 就是 ``Del``）。"""
    assert sequence().canonical_sequence(raw) == canonical


@pytest.mark.parametrize("raw", [
    "PageUp",          # Qt 认 PgUp，不认 PageUp（返回空串 = 静默失败）
    "PageDown",
    "Ctrl+Foo",        # 键名不存在
    "Ctrl+K, Foo",     # 和弦里某一步不存在：Qt 截成 "Ctrl+K,"（残缺）
    "Ctrl+K, Foo, Bar",
    "",                # 空串
    "   ",             # 空白
])
def test_canonical_sequence_rejects_unknown(raw: str) -> None:
    """Qt 会静默降级的写法，这里必须转成异常。

    ``QKeySequence("Ctrl+Foo")`` 不抛异常而是给出 ``""``；``Ctrl+K, Foo`` 给出
    ``"Ctrl+K,"``（少一步的残骸）。不在这里拦住，配置文件里的错字就会变成
    「按了没反应」，而且绑定表里还多出一条永远匹配不上的死键位。
    """
    with pytest.raises(sequence().InvalidKeySequence):
        sequence().canonical_sequence(raw)


@pytest.mark.parametrize("raw", ["Ctrl+Shift", "Alt", "Meta+Ctrl"])
def test_canonical_sequence_rejects_modifier_only(raw: str) -> None:
    """只有修饰键的组合不是快捷键（按下去什么也代表不了）。"""
    with pytest.raises(sequence().InvalidKeySequence):
        sequence().canonical_sequence(raw)


def test_canonical_sequence_rejects_too_many_chords() -> None:
    """Qt 最多 4 步和弦；第 5 步会被 Qt 悄悄截断，必须提前拒。"""
    module = sequence()
    assert module.MAX_CHORDS == 4
    module.canonical_sequence("G, G, G, G")
    with pytest.raises(module.InvalidKeySequence):
        module.canonical_sequence("G, G, G, G, G")


# ---------------------------------------------------------------------------
# KeySequence：构造即规范
# ---------------------------------------------------------------------------
def test_key_sequence_refuses_non_canonical_text() -> None:
    """``KeySequence`` 只接受规范文本，构造前必须走 ``parse``。"""
    module = sequence()
    with pytest.raises(module.InvalidKeySequence):
        module.KeySequence("ctrl+p")

    assert module.KeySequence.parse("ctrl+p") == module.KeySequence("Ctrl+P")
    already = module.KeySequence("Ctrl+P")
    assert module.KeySequence.parse(already) is already


@pytest.mark.parametrize(("raw", "kind", "chord_count"), [
    ("F5", "SINGLE", 1),
    ("Space", "SINGLE", 1),
    ("Ctrl+N", "MODIFIED", 1),
    ("Ctrl+Shift+P", "MODIFIED", 1),
    ("G, G", "CHORD", 2),
    ("Ctrl+K, Ctrl+C", "CHORD", 2),
])
def test_kind_and_chords(raw: str, kind: str, chord_count: int) -> None:
    """形态只用于内省：单按键 / 修饰组合 / 多步和弦。"""
    module = sequence()
    parsed = module.KeySequence.parse(raw)
    assert parsed.kind.value == kind.lower()
    assert len(parsed.chords) == chord_count
    assert parsed.is_single_key is (kind == "SINGLE")


def test_modifiers_property_is_a_set_of_names() -> None:
    module = sequence()
    assert module.KeySequence.parse("Ctrl+Shift+P").modifiers == frozenset(
        {"Ctrl", "Shift"},
    )
    assert module.KeySequence.parse("F5").modifiers == frozenset()


# ---------------------------------------------------------------------------
# 一组快捷键（配置值）：字符串 / JSON 数组 / 可迭代都认
# ---------------------------------------------------------------------------
def test_parse_sequences_accepts_json_list_and_dedupes() -> None:
    """配置里 `["F11", "ctrl+shift+f"]` 是**两个**快捷键，重复项要去掉。"""
    module = sequence()
    keys = module.parse_sequences('["F11", "ctrl+shift+f", "F11"]')
    assert [str(key) for key in keys] == ["F11", "Ctrl+Shift+F"]


def test_parse_sequences_treats_comma_as_chord_not_separator() -> None:
    """``"G, G"`` 是一个和弦，不是两个快捷键。"""
    module = sequence()
    keys = module.parse_sequences("G, G")
    assert len(keys) == 1
    assert keys[0].kind is module.ShortcutKind.CHORD


@pytest.mark.parametrize("value", ["", "[]"])
def test_parse_sequences_empty_means_unbind(value: str) -> None:
    """空串 / 空数组 = 显式解绑（配置里用它关掉一条默认绑定）。"""
    assert sequence().parse_sequences(value) == ()


def test_parse_sequences_rejects_bad_json() -> None:
    module = sequence()
    with pytest.raises(module.InvalidKeySequence):
        module.parse_sequences("[not json")
    with pytest.raises(module.InvalidKeySequence):
        module.parse_sequences('[1, 2]')


def test_format_sequences_round_trips() -> None:
    """写回配置的形态能被读回来（``parse`` ∘ ``format`` 幂等）。"""
    module = sequence()
    text = module.format_sequences(["f11", "Ctrl+Shift+F"])
    assert module.format_sequences(module.parse_sequences(text)) == text
