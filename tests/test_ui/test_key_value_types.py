# test_key_value_types: 配置器里的「键位值」——Qt 支持的三种形态。

"""三种形态不是这里发明的，就是 :class:`ShortcutKind` 的三条：

======================  ========================  ========================
类型                     Qt 形态                    例子
======================  ========================  ========================
:class:`SingleKey`      ``SINGLE``                ``F5`` / ``Space``
:class:`Shortcut`       ``MODIFIED``              ``Ctrl+N`` / ``Ctrl+Shift+P``
:class:`KeyChord`       ``CHORD``                 ``G, G`` / ``Ctrl+K, Ctrl+C``
======================  ========================  ========================

所以本模块只押**两件事**：

1. 形态判断、规范化、别名（``esc`` → ``Esc``、``Del``、``Ctrl++``）、和弦步数
   上限、拒绝「只有修饰键」——全部与绑定表同源（``sequence.py``），这里没有第
   二套解析；写错形态是 ``InvalidKeySequence``，不是降级成另一种。
2. 登记落在 **namespace** 上：``register_key_value_types(ns)`` 之后 ``ns`` 的
   转换器表里才有这三个类型与三个别名，换一个 namespace 就没有——但要注意
   「没有」的只是**别名与归属**：三种类型自己就会解析（构造即规范化），所以
   注解直接写类型时不登记也能用。作用域断言因此押在别名上。

配置那一路只在**读值**时转换：``get_raw`` 拿到的仍是文件原文，``flush`` 写回
的也是原文（最后两条用例），与「存储原文、解析时才转换」这条规矩一致。

界面包只在用例内 import：``tests/test_ui/conftest.py`` 说明过，收集期 import
``albuswall.ui`` 会顺带跑一遍 presenter 的 ``@configclass`` 声明，而共享 fixture
每个用例都清 ``DefaultNamespace``。
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    ConfigItem,
    ConversionError,
    convert,
    flush,
    get_raw,
    get_value,
    load,
    new_namespace,
    register_file,
    register_item,
    reload,
    set_value,
)

# Full suite: only ``-m full`` selects these (see the root conftest.py).
pytestmark = pytest.mark.full


def keymap():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见模块注释）。"""
    from albuswall.ui import keymap as module

    return module


def register(namespace=None) -> None:
    keymap().register_key_value_types(namespace)


@pytest.fixture
def keyed():
    """一个已登记键位类型的 namespace（``DefaultNamespace`` 不动）。"""
    namespace = new_namespace()
    register(namespace)
    return namespace


# ===========================================================================
# 三种形态：判定来自 Qt 的 ShortcutKind
# ===========================================================================

def test_a_bare_key_is_a_single_key():
    mod = keymap()

    assert isinstance(mod.SingleKey.from_text("F5"), mod.SingleKey)
    assert mod.SingleKey.from_text("Space").to_text() == "Space"
    assert str(mod.SingleKey.from_text("G")) == "G"


def test_a_modifier_plus_key_is_a_shortcut():
    mod = keymap()

    binding = mod.Shortcut.from_text("Ctrl+Shift+P")

    assert binding.key == "P"
    assert binding.modifiers == frozenset({"Ctrl", "Shift"})
    assert str(binding) == "Ctrl+Shift+P"


def test_several_steps_are_a_chord():
    mod = keymap()

    binding = mod.KeyChord.from_text("G, G")

    assert binding.sequence.chords == ("G", "G")
    assert str(binding) == "G, G"


def test_a_chord_of_shortcuts():
    mod = keymap()

    binding = mod.KeyChord.from_text("ctrl+k, ctrl+c")

    assert str(binding) == "Ctrl+K, Ctrl+C"             # Qt 补齐大小写与空格
    assert binding.key == "K"                           # 派生视图：第一步的键
    assert binding.modifiers == frozenset({"Ctrl"})


def test_the_parser_picks_the_form_qt_says():
    mod = keymap()

    assert isinstance(mod.parse_key_binding("F5"), mod.SingleKey)
    assert isinstance(mod.parse_key_binding("Ctrl+Q"), mod.Shortcut)
    assert isinstance(mod.parse_key_binding("G, G"), mod.KeyChord)


# ===========================================================================
# 规范化与别名：Qt 说了算，不是这层手写的表
# ===========================================================================

@pytest.mark.parametrize(
    ("written", "canonical"),
    [
        ("ctrl+q", "Ctrl+Q"),
        ("SHIFT+ctrl+p", "Ctrl+Shift+P"),
        ("esc", "Esc"),
        ("return", "Return"),
        ("shift+tab", "Shift+Tab"),
        ("ctrl++", "Ctrl++"),
        ("ctrl+,", "Ctrl+,"),
        ("ctrl+k,ctrl+c", "Ctrl+K, Ctrl+C"),
    ],
)
def test_qt_canonicalizes_whatever_the_user_wrote(written, canonical):
    assert str(keymap().parse_key_binding(written)) == canonical


def test_the_comma_and_plus_keys_survive_canonicalization():
    """``Ctrl+,`` 与 ``Ctrl++`` 的按键本身是符号，不能被结构吃掉。"""
    mod = keymap()

    assert mod.Shortcut.from_text("Ctrl+,").key == ","
    assert mod.Shortcut.from_text("Ctrl++").key == "+"


def test_text_round_trip_is_stable():
    mod = keymap()

    for text in ("F5", "Space", "Ctrl+Q", "Ctrl+Shift+P", "G, G", "Ctrl+K, Ctrl+C"):
        once = mod.parse_key_binding(text)
        assert str(mod.parse_key_binding(str(once))) == str(once)


def test_parsing_an_already_parsed_value_is_idempotent():
    mod = keymap()

    binding = mod.parse_key_binding("G, G")

    assert mod.parse_key_binding(binding) is binding
    assert mod.key_binding_of(binding) is binding


# ===========================================================================
# 形态不匹配 / 键位非法：都是 InvalidKeySequence（也就是 ValueError）
# ===========================================================================

def test_a_class_accepts_only_its_own_form():
    mod = keymap()

    with pytest.raises(mod.InvalidKeySequence, match="expected a single"):
        mod.SingleKey.from_text("Ctrl+Q")
    with pytest.raises(mod.InvalidKeySequence, match="expected a modified"):
        mod.Shortcut.from_text("F5")
    with pytest.raises(mod.InvalidKeySequence, match="expected a chord"):
        mod.KeyChord.from_text("Ctrl+Q")


@pytest.mark.parametrize("text", ["", "   ", "Ctrl+Shift", "Ctrl+Banana"])
def test_qt_rejects_what_it_cannot_parse(text):
    mod = keymap()

    with pytest.raises(mod.InvalidKeySequence):
        mod.parse_key_binding(text)


def test_qt_refuses_a_chord_longer_than_four_steps():
    mod = keymap()

    with pytest.raises(mod.InvalidKeySequence, match="too many chord steps"):
        mod.parse_key_binding("G, G, G, G, G")


# ===========================================================================
# 登记：三种类型 + 三个别名，落在 namespace 上
# ===========================================================================

def test_the_three_types_and_their_names_are_registered(keyed):
    mod = keymap()

    assert keyed.converters[mod.SingleKey] is keyed.converters["single_key"]
    assert keyed.converters[mod.Shortcut] is keyed.converters["shortcut"]
    assert keyed.converters[mod.KeyChord] is keyed.converters["key_chord"]


def test_registration_is_namespace_scoped():
    """别名只存在于登记过的 namespace；类型注解则处处可写（类型自解析）。"""
    mod = keymap()
    mine, other = new_namespace(), new_namespace()
    register(mine)

    assert convert(mine, "ctrl+q", "shortcut") == mod.Shortcut("Ctrl+Q")
    with pytest.raises(ConversionError):
        convert(other, "ctrl+q", "shortcut")            # 没登记：这个名字没人认

    # 类型本身不靠登记：构造就是解析，所以另一种写法两边都行
    assert convert(other, "ctrl+q", mod.Shortcut) == mod.Shortcut("Ctrl+Q")


def test_registration_is_idempotent():
    mod = keymap()
    namespace = new_namespace()

    register(namespace)
    register(namespace)

    assert convert(namespace, "Ctrl+Q", mod.Shortcut).to_text() == "Ctrl+Q"


def test_converting_by_name_and_by_type_agree(keyed):
    mod = keymap()

    assert convert(keyed, "space", "single_key") == convert(
        keyed, "space", mod.SingleKey
    )
    assert convert(keyed, "ctrl+q", "shortcut") == convert(
        keyed, "Ctrl+Q", mod.Shortcut
    )
    assert convert(keyed, "G,G", "key_chord") == convert(keyed, "G, G", mod.KeyChord)


def test_the_union_annotation_accepts_any_of_the_three(keyed):
    mod = keymap()

    assert isinstance(convert(keyed, "F5", mod.KeyBinding), mod.SingleKey)
    assert isinstance(convert(keyed, "Ctrl+Q", mod.KeyBinding), mod.Shortcut)
    assert isinstance(convert(keyed, "G, G", mod.KeyBinding), mod.KeyChord)


def test_a_wrong_shape_becomes_a_conversion_error(keyed):
    mod = keymap()

    with pytest.raises(ConversionError, match="expected a SingleKey"):
        convert(keyed, "Ctrl+Q", mod.SingleKey)
    with pytest.raises(ConversionError, match="expected a KeyChord"):
        convert(keyed, "F5", mod.KeyChord)


def test_an_unparsable_key_becomes_a_conversion_error(keyed):
    with pytest.raises(ConversionError, match="InvalidKeySequence"):
        convert(keyed, "Ctrl+Banana", keymap().Shortcut)


# ===========================================================================
# 落到配置项上：读值才转换，写回仍是原文
# ===========================================================================

def test_a_config_item_reads_as_a_typed_binding(tmp_path, keyed):
    mod = keymap()
    path = tmp_path / "ui.ini"
    path.write_text(
        "[ui]\ngrid_step = ctrl+shift+p\nquick = space\nchord = G, G\n",
        encoding="utf-8",
    )
    key = str(path)
    register_file(keyed, key)
    for node, annotation in (
        ("grid_step", mod.Shortcut),
        ("quick", mod.SingleKey),
        ("chord", mod.KeyChord),
    ):
        register_item(
            keyed, ConfigItem(path=("ui", node), file=key, annotation=annotation)
        )
    keyed.base_dir = tmp_path

    assert load(keyed, key) == 3

    assert get_raw(keyed, key, ("ui", "grid_step")) == "ctrl+shift+p"      # 原文
    assert str(get_value(keyed, key, ("ui", "grid_step"))) == "Ctrl+Shift+P"
    assert get_value(keyed, key, ("ui", "quick")) == mod.SingleKey("Space")
    assert str(get_value(keyed, key, ("ui", "chord"))) == "G, G"


def test_a_bad_value_fails_where_it_is_read_not_where_it_is_stored(tmp_path, keyed):
    path = tmp_path / "ui.ini"
    path.write_text("[ui]\ngrid_step = Ctrl+Banana\n", encoding="utf-8")
    key = str(path)
    register_file(keyed, key)
    register_item(
        keyed,
        ConfigItem(path=("ui", "grid_step"), file=key, annotation=keymap().Shortcut),
    )
    keyed.base_dir = tmp_path

    assert load(keyed, key) == 1                             # 存的进去
    assert get_raw(keyed, key, ("ui", "grid_step")) == "Ctrl+Banana"

    with pytest.raises(ConversionError):
        get_value(keyed, key, ("ui", "grid_step"))           # 读的时候才炸


def test_a_value_written_back_keeps_the_text_the_caller_set(tmp_path, keyed):
    path = tmp_path / "ui.ini"
    path.write_text("[ui]\ngrid_step = Ctrl+Shift+P\n", encoding="utf-8")
    key = str(path)
    register_file(keyed, key)
    register_item(
        keyed,
        ConfigItem(path=("ui", "grid_step"), file=key, annotation=keymap().Shortcut),
    )
    keyed.base_dir = tmp_path
    load(keyed, key)

    set_value(keyed, key, ("ui", "grid_step"), "alt+1")      # 原文怎么写就怎么存
    assert flush(keyed, key) == 1

    assert "grid_step = alt+1" in path.read_text(encoding="utf-8")
    reload(keyed, key)
    assert str(get_value(keyed, key, ("ui", "grid_step"))) == "Alt+1"


# ===========================================================================
# 界面 boot：登记落在门面的 ``default`` namespace 上
# ===========================================================================

def test_the_boot_targets_the_main_namespace():
    """``setup_ui`` 登记的 namespace 是门面里的 ``default``，不是进程级兜底。"""
    from albuswall.ui.bootstrap import default_config_namespace

    namespace = new_namespace()

    class _Facade:
        namespaces = {"default": namespace}

    assert default_config_namespace({"configue": _Facade()}) is namespace
    assert default_config_namespace({}) is None              # 没有门面 → 用默认表


def test_the_boot_uses_the_registration_verb():
    """装配层拿的是同一个函数对象：这条线被删掉会立刻掉这条断言。"""
    from albuswall.ui import bootstrap as ui_bootstrap

    assert ui_bootstrap.register_key_value_types is keymap().register_key_value_types


# ===========================================================================
# 一对多：KeyBindings（一组键位）
# ===========================================================================

def test_a_single_text_is_a_one_element_collection():
    mod = keymap()

    bindings = mod.KeyBindings.from_text("Ctrl+N")

    assert len(bindings) == 1
    assert bindings.texts == ("Ctrl+N",)
    assert isinstance(bindings.items[0], mod.Shortcut)
    assert bool(bindings) is True


def test_a_json_list_holds_several_keys():
    mod = keymap()

    bindings = mod.KeyBindings.from_text('["F11", "Ctrl+Shift+F"]')

    assert bindings.texts == ("F11", "Ctrl+Shift+F")
    assert isinstance(bindings.items[0], mod.SingleKey)
    assert isinstance(bindings.items[1], mod.Shortcut)


def test_a_chord_inside_a_list_stays_one_key():
    """``G, G`` 是**一个**和弦，不是两个键。"""
    mod = keymap()

    bindings = mod.KeyBindings.from_text('["G, G", "F5"]')

    assert len(bindings) == 2
    assert isinstance(bindings.items[0], mod.KeyChord)
    assert bindings.items[0].text == "G, G"


def test_an_empty_collection_means_unbind():
    mod = keymap()

    for empty in ("", "  ", "[]", [], ()):
        bindings = mod.KeyBindings.from_text(empty)
        assert bindings.texts == ()
        assert bool(bindings) is False


def test_an_iterable_of_values_is_accepted():
    mod = keymap()

    bindings = mod.KeyBindings.from_text(
        [mod.SingleKey("F5"), "Ctrl+N", mod.KeySequence.parse("G, G")])

    assert bindings.texts == ("F5", "Ctrl+N", "G, G")


def test_duplicates_are_dropped_keeping_the_first_order():
    mod = keymap()

    bindings = mod.KeyBindings.from_text('["Left", "H", "Left"]')

    assert bindings.texts == ("Left", "H")


def test_the_text_form_is_a_json_list_and_round_trips():
    mod = keymap()

    bindings = mod.KeyBindings.from_text('["ctrl+n", "F5"]')

    assert bindings.to_text() == '["Ctrl+N", "F5"]'
    assert str(bindings) == bindings.to_text()
    assert mod.KeyBindings.from_text(bindings.to_text()) == bindings
    assert mod.KeyBindings.from_text("").to_text() == "[]"


def test_the_collection_is_registered_by_class_and_by_name(keyed):
    mod = keymap()

    assert keyed.converters[mod.KeyBindings] is keyed.converters["key_bindings"]
    assert convert(keyed, '["F5"]', "key_bindings").texts == ("F5",)
    assert convert(keyed, "", mod.KeyBindings).texts == ()


def test_a_config_item_reads_a_key_collection(tmp_path, keyed):
    """写在配置行上的「一组键」，读出来就是 KeyBindings（注解是字符串名）。"""
    mod = keymap()
    key = "keys.ini"
    path = tmp_path / key
    path.write_text(
        '[detail]\nnext = ["Right", "L"]\nunbound = []\n', encoding="utf-8")
    register_file(keyed, key)
    for node in ("next", "unbound"):
        register_item(
            keyed,
            ConfigItem(
                path=("detail", node), file=key, annotation="KeyBindings"),
        )
    keyed.base_dir = tmp_path

    assert load(keyed, key) == 2

    next_keys = get_value(keyed, key, ("detail", "next"))
    assert isinstance(next_keys, mod.KeyBindings)
    assert next_keys.texts == ("Right", "L")
    assert get_value(keyed, key, ("detail", "unbound")).texts == ()
    # 写回仍是原文（存储原文、读时转换）
    assert get_raw(keyed, key, ("detail", "next")) == '["Right", "L"]'


def test_a_bad_element_fails_the_whole_collection(keyed):
    with pytest.raises(ConversionError, match="InvalidKeySequence"):
        convert(keyed, '["F5", "Ctrl+Banana"]', "key_bindings")
