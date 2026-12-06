# test_keymap_identity: 一个物理键 = 一个身份（Qt 的文本不是）。

"""``ui/keymap/keys.py`` 存在的唯一理由是：**Qt 的 PortableText 不等于身份**。

Qt 对 ``Delete`` / ``Insert`` / ``Escape`` 这类写法会自己归一（`Del` / `Ins` /
`Esc`），所以这几种拼写不需要别名；但另外两组 Qt **不**归一，而它们又确实是
同一把物理键：

=====================  ==============================================
配置里可能写的          按键事件转出来的文本
=====================  ==============================================
``Shift+Tab``          ``Shift+Backtab``（Qt 把 Shift+Tab 当成 Backtab 键）
``Backtab``
``Enter``              主回车 → ``Return``；小键盘回车 → ``Enter``
``Return``
=====================  ==============================================

所以绑定表**按身份比**，不按文本比：两侧都先过 :func:`step_identity`。

本目录可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def keys():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui.keymap import keys as module

    return module


# ---------------------------------------------------------------------------
# 两组必须归一的写法
# ---------------------------------------------------------------------------
def test_enter_and_return_are_one_identity() -> None:
    """主回车与小键盘回车在 Qt 里是两把键，在这里是同一个身份。"""
    module = keys()
    assert module.step_identity("Enter") == module.step_identity("Return")
    assert module.step_identity("Ctrl+Enter") == module.step_identity(
        "Ctrl+Return",
    )
    assert module.key_alias_of("Enter") is module.KeyAlias.RETURN


def test_qt_itself_does_not_merge_enter_and_return() -> None:
    """钉住上一条的理由：Qt 的 ``QKeySequence`` 认为它们是不同的键。

    这条不是测我们的代码，是测**前提**。哪天 Qt 改了（归一了），
    :class:`KeyAlias` 里这一组就该删——测试会先失败提醒。
    """
    from PySide6.QtGui import QKeySequence

    assert QKeySequence("Enter") != QKeySequence("Return")


def test_backtab_spellings_are_one_identity() -> None:
    """``Shift+Tab`` / ``Backtab`` / ``Shift+Backtab`` 是同一把物理键。"""
    module = keys()
    identity = module.step_identity("Shift+Tab")
    assert identity == module.step_identity("Backtab")
    assert identity == module.step_identity("Shift+Backtab")
    # Qt 把 Shift 算进 Backtab 这个键本身里：身份里的修饰键集合必须带 Shift，
    # 否则 ``Shift+Tab`` 与裸 ``Backtab`` 会跟别的键撞车。
    assert identity[0] == frozenset({"Shift"})
    assert identity[1] is module.KeyAlias.BACKTAB


def test_plain_tab_is_not_backtab() -> None:
    """不带 Shift 的 Tab 是另一把键（焦点链用的那个）。"""
    module = keys()
    assert module.step_identity("Tab") != module.step_identity("Shift+Tab")
    assert module.step_identity("Tab")[1] is module.KeyAlias.TAB


# ---------------------------------------------------------------------------
# Qt 已经归一的写法：这里只需要认得规范形态
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("raw", "alias"), [
    ("Esc", "ESCAPE"),
    ("Tab", "TAB"),
    ("PgUp", "PAGE_UP"),
    ("PgDown", "PAGE_DOWN"),
    ("Home", "HOME"),
    ("End", "END"),
    ("Left", "LEFT"),
    ("Space", "SPACE"),
])
def test_classified_keys_have_identities(raw: str, alias: str) -> None:
    """分类锚点：让渡判定要按名字认出这些键。"""
    module = keys()
    assert module.key_alias_of(raw) is module.KeyAlias[alias]


@pytest.mark.parametrize("raw", ["Del", "Ins"])
def test_qt_normalized_keys_need_no_alias(raw: str) -> None:
    """``Del`` / ``Ins`` 不需要身份成员：Qt 已经把它们归一，且不参与分类。

    身份退化成键名本身，绑定表照样按文本比对上。
    """
    module = keys()
    assert module.key_alias_of(raw) is None
    assert module.step_identity(raw) == (frozenset(), raw)


@pytest.mark.parametrize("spelling", ["Delete", "Insert", "Escape", "PageUp"])
def test_non_qt_spellings_never_reach_the_identity_layer(spelling: str) -> None:
    """``Delete`` / ``PageUp`` 这些拼写在进身份层之前就被 Qt 归一或拒掉。

    所以别名表里**不需要**它们（``PageUp`` 更是根本解析不出来）：
    ``canonical_sequence`` 要么给出规范文本，要么抛 ``InvalidKeySequence``。
    """
    from albuswall.ui.keymap.sequence import InvalidKeySequence, canonical_sequence

    if spelling == "PageUp":
        with pytest.raises(InvalidKeySequence):
            canonical_sequence(spelling)
        return
    canonical = canonical_sequence(spelling)
    assert canonical != spelling          # 已经被归一
    assert canonical in ("Del", "Ins", "Esc")


def test_unknown_key_has_no_alias() -> None:
    """没有别名的键身份就是键名本身（``F11`` / ``A`` / ``+``）。"""
    module = keys()
    assert module.key_alias_of("F11") is None
    modifiers, name = module.step_identity("Ctrl+F11")
    assert modifiers == frozenset({"Ctrl"})
    assert name == "F11"


# ---------------------------------------------------------------------------
# 让渡给控件的两组键
# ---------------------------------------------------------------------------
def test_navigation_keys_are_never_taken() -> None:
    """焦点链 + 窗口 Esc 层级：绑了也不生效。"""
    module = keys()
    for step in ("Tab", "Shift+Tab", "Left", "Right", "Up", "Down",
                 "Home", "End", "PgUp", "PgDown", "Esc"):
        assert module.is_navigation_step(step), step
        assert module.key_alias_of(step) in module.NAVIGATION_KEYS
    # 带修饰键也算：``Alt+Left`` 同样是控件的导航键
    assert module.is_navigation_step("Alt+Left")


def test_widget_keys_are_only_yielded_on_passthrough_widgets() -> None:
    """空格 / 回车的归属取决于焦点落在哪（binder 判断，不在本层）。"""
    module = keys()
    assert module.is_widget_step("Space")
    assert module.is_widget_step("Return")
    assert module.is_widget_step("Enter")      # 同一身份，两种写法都算
    assert not module.is_widget_step("Ctrl+D")


def test_split_step_keeps_the_plus_and_comma_keys() -> None:
    """``Ctrl++`` / ``Ctrl+,`` 的键名分别是 ``+`` 和 ``,``。"""
    module = keys()
    assert module.split_step("Ctrl++") == (("Ctrl",), "+")
    assert module.split_step("Ctrl+,") == (("Ctrl",), ",")
    assert module.split_step("Ctrl+Shift+P") == (("Ctrl", "Shift"), "P")
