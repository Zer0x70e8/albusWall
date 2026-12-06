# test_setting_kinds: 类型 → 组件 (计划)，纯策略，不建任何控件。

"""``ui/setting/kinds.py`` 的契约：类型 → :class:`ValuePlan`（组件 + 能不能改）。

这层刻意不认识 ``SettingEntry``、不 import 任何 QWidget，所以用例只喂类型 /
注解字符串，一眼能看出"哪种类型配哪种格子、能不能改"。测试因此钉住几条**产品
决定**（不是实现细节）：``float`` 留文本、``int`` 用全幅数值格、``Optional[int]``
落文本、容器与认不出的声明只读 —— 改这些等于改页面行为，用例该跟着改。

三种"声明"的拼写都要认（现实里三种都出现）：

1. 类型对象（``int`` / ``bool`` / ``Path`` / ``Enum`` 子类）；
2. ``typing`` 构造（``Optional[str]`` / ``list[str]`` / ``Literal[...]``）；
3. **名字字符串**（``"bool"`` / ``"Optional[bool]"`` / ``"KeyBindings"`` ——
   ``from __future__ import annotations`` 的模块里注解全是字符串）。
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Dict, Literal, Optional

import pytest

from albuswall.ui.setting.kinds import (
    DEFAULT_LIMITS,
    EXTERNAL_KINDS,
    INT_LIMITS,
    KIND_CHOICE,
    KIND_NULLABLE_NUMBER,
    ValuePlan,
    as_read_only,
    kind_for,
    label_spec,
    plan_for,
    value_spec,
)
from albuswall.ui.widgets.delegate import (
    KINDS,
    KIND_CHECK,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_NUMBER,
    KIND_RAW_PATH,
    VARIANT_CAPTION,
    VARIANT_VALUE,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


class Mood(Enum):
    """全是文本值的枚举：能画成下拉。"""

    CALM = "calm"
    LOUD = "loud"


class Code(Enum):
    """值不是文本的枚举：构造器只认成员值，写不回文本 → 只读。"""

    HTTP = 200
    NOT_FOUND = 404


# ===========================================================================
# 类型对象 / typing 构造 → 组件
# ===========================================================================
@pytest.mark.parametrize(("annotation", "expected"), [
    (str, KIND_INPUT),
    (int, KIND_NUMBER),
    (bool, KIND_CHECK),
    (float, KIND_NUMBER),           # 小数位跟着值走，见 test_setting_rows
    (Path, KIND_RAW_PATH),
    (Optional[str], KIND_INPUT),
    (Optional[Path], KIND_RAW_PATH),
    (Optional[bool], KIND_CHECK),
])
def test_the_declared_types_map_to_their_component(annotation, expected):
    assert plan_for(annotation).kind == expected


def test_a_float_gets_a_number_box_whose_decimals_follow_the_value():
    """浮点也用数值格：小数位由 rows 按**值**定（表示不了的值才退回文本）。"""
    plan = plan_for(float)

    assert (plan.kind, plan.target) == (KIND_NUMBER, "float")
    assert plan.decimals == 0            # 声明里没有精度信息，留给 rows 看值


def test_int_gets_the_full_32bit_range():
    """配置器里没有"数值范围"这类声明：默认的 0..99 会静默截断真实值。"""
    plan = plan_for(int)

    assert (plan.kind, plan.decimals, plan.step) == (KIND_NUMBER, 0, 1.0)
    assert plan.limits == INT_LIMITS
    assert INT_LIMITS == (-2147483648.0, 2147483647.0)


def test_non_numeric_kinds_keep_the_default_limits():
    """没声明范围的种类不该顺手带上 32 位整数范围（那是数值格的事）。"""
    assert plan_for(str).limits == DEFAULT_LIMITS


def test_an_optional_number_gets_the_disableable_number_box():
    """数值格没有"未设"这一态，所以带 None 的数值换成"可禁用"的那种。"""
    for annotation in (Optional[int], int | None, Optional[float]):
        plan = plan_for(annotation)
        assert plan.kind == KIND_NULLABLE_NUMBER, annotation
        assert plan.target in ("int", "float")
        assert "未设" in plan.reason


# ===========================================================================
# 固定候选：Literal / Enum
# ===========================================================================
def test_a_literal_carries_its_candidates():
    plan = plan_for(Literal["a", "b"])

    assert plan.options == ("a", "b")


def test_literal_candidates_are_the_text_that_gets_written_back():
    """候选就是写回时的文本：配置器按候选自己的类型转（``int("1")`` / ``_to_bool``）。"""
    assert plan_for(Literal[1, 2]).options == ("1", "2")


def test_two_candidates_become_a_check_box():
    """两个候选就是一个两态开关：勾选框比下拉少一步。"""
    plan = plan_for(Literal["dark", "light"])

    assert (plan.kind, plan.options) == (KIND_CHOICE, ("dark", "light"))
    assert "两个候选" in plan.reason


def test_three_candidates_become_a_combo():
    plan = plan_for(Literal["a", "b", "c"])

    assert (plan.kind, plan.options) == (KIND_COMBO, ("a", "b", "c"))


def test_a_single_candidate_is_read_only():
    """只有一个候选 = 没有可选的，给控件只会让人以为能改。"""
    plan = plan_for(Literal["only"])

    assert plan.read_only is True


def test_a_two_value_text_enum_becomes_a_check_box():
    assert (plan_for(Mood).kind, plan_for(Mood).options) == (
        KIND_CHOICE, ("calm", "loud"))


def test_a_non_text_enum_degrades_to_read_only():
    """``Code(200)`` 这种构造器只认成员值，写不回文本 —— 不给编辑器。"""
    plan = plan_for(Code)

    assert plan.read_only is True
    assert plan.kind == KIND_LABEL


# ===========================================================================
# 容器 / 字节串 / 认不出的声明：只读
# ===========================================================================
@pytest.mark.parametrize("annotation", [
    list[str], dict[str, int], tuple[int, ...], set[str], frozenset[int],
    Dict[str, int], list, dict, tuple,
])
def test_containers_are_read_only(annotation):
    """值显示成 ``["a", "b"]``，而配置器按分隔符拆元素 —— 原样写回会拆错。"""
    plan = plan_for(annotation)

    assert plan.kind == KIND_LABEL and plan.read_only is True
    assert "容器" in plan.reason


def test_bytes_are_read_only():
    assert plan_for(bytes).read_only is True


def test_an_unknown_object_type_is_read_only():
    """不认识的构造器语义不明：给个编辑器只会换来一次失败。"""
    plan = plan_for(object)

    assert plan.read_only is True
    assert "不认识" in plan.reason


def test_key_types_use_the_key_recorder():
    """键位声明（单键与一组键）都走键位格；一组键的条数由 rows 按**值**收口。"""
    for annotation in ("Shortcut", "shortcut", "SingleKey", "KeyChord",
                       "KeyBinding", "KeyBindings", "key_bindings"):
        assert plan_for(annotation, annotation).kind == KIND_KEYSEQ, annotation


def test_a_key_collection_type_object_is_a_key_recorder_too():
    from albuswall.ui.keymap.value_types import KeyBindings

    assert plan_for(KeyBindings).kind == KIND_KEYSEQ


def test_no_declaration_at_all_means_text():
    """没有注解（值本来就是文本）：照常给文本格，不是只读。"""
    assert plan_for(None, "").kind == KIND_INPUT
    assert plan_for(None).kind == KIND_INPUT


# ===========================================================================
# 字符串注解（一）：单个名字 —— 配置器能按名字配出转换器才可写
# ===========================================================================
@pytest.mark.parametrize(("name", "expected"), [
    ("str", KIND_INPUT),
    ("int", KIND_NUMBER),
    ("bool", KIND_CHECK),
    ("float", KIND_NUMBER),
    ("path", KIND_RAW_PATH),
    ("Shortcut", KIND_KEYSEQ),
    ("key_binding", KIND_KEYSEQ),
    ("KeyBindings", KIND_KEYSEQ),      # 一组键：一条时就是那个键（多条见 rows）
])
def test_a_servable_name_annotation_is_editable(name, expected):
    assert plan_for(name, name).kind == expected


@pytest.mark.parametrize("name", [
    "Path",                          # 大写拼写不是配置器的名字（"path" 才是）
    "Decimal",                       # 同上（"decimal"）
    "wat",
])
def test_an_unservable_name_annotation_is_read_only(name):
    """名字查不到转换器：文本读得回、写不回，给编辑器只会换来一次报错。"""
    plan = plan_for(name, name)

    assert plan.read_only is True, (name, plan)
    assert "不是配置器认得的类型名" in plan.reason


# ===========================================================================
# 字符串注解（二）：复合表达式 —— 与**同一个类型的对象写法**给同一种格子
# ===========================================================================
@pytest.mark.parametrize(("text", "same"), [
    ("str | None", Optional[str]),
    ("Optional[str]", Optional[str]),
    ("Optional[bool]", Optional[bool]),
    ("int | None", int | None),
    ("Optional[int]", Optional[int]),
    ("list[str]", list[str]),
    ("Dict[str, int]", Dict[str, int]),
    ("Optional[Dict[str, str]]", Optional[Dict[str, str]]),
    ("Literal['a', 'b']", Literal["a", "b"]),
])
def test_a_compound_text_annotation_matches_its_object_spelling(text, same):
    """``from __future__ import annotations`` 让注解全变成文本，页面行为不该跟着变。

    这是 P2 的那条：``task.max_concurrency``（``int | None`` 的对象注解）可编辑，
    ``source_trash.xdg_compat``（``Optional[bool]`` 的字符串注解）当初只读 —— 两种
    写法是同一种语义，所以现在同一种格子。
    """
    from_text = plan_for(text, text)
    from_object = plan_for(same)

    assert from_text.kind == from_object.kind, (text, from_text, from_object)
    assert from_text.read_only == from_object.read_only, text
    assert from_text.options == from_object.options, text
    assert from_text.target == from_object.target, text


def test_an_optional_bool_text_annotation_is_a_check_box():
    """勾选框没有第三态：``None`` 显示成未勾选（与对象写法一样，代价写在用例里）。"""
    plan = plan_for("Optional[bool]", "Optional[bool]")

    assert (plan.kind, plan.read_only) == (KIND_CHECK, False)


def test_a_compound_text_with_an_unservable_member_is_read_only():
    """表达式里有一个名字配置器不认，整条就写不回去 —— 一个编辑器都少不了。"""
    for text in ("Optional[Path]", "Path | None", "Dict[str, Decimal]"):
        plan = plan_for(text, text)
        assert plan.read_only is True, (text, plan)
        assert "不是配置器认得的类型名" in plan.reason


def test_a_container_text_annotation_stays_read_only_for_the_split_rule():
    """容器按显示/拆分的理由只读（与注解怎么写无关），不是"配不出转换器"。"""
    for text in ("list[str]", "Dict[str, int]", "Optional[Dict[str, str]]",
                 "Mapping[str, int]"):
        plan = plan_for(text, text)
        assert plan.read_only is True, text
        assert "容器" in plan.reason, text


def test_the_servable_names_match_what_the_configurator_serves(qapp):
    """交叉验证：``kinds`` 认为可写的名字，配置器真的能配出转换器。

    这张表是 configue 的私有事实（``_NAMED_TARGETS`` + 项目登记的键位名），
    抄一份在这里是为了不 import 私有 API；这条用例负责别让两份漂开。
    """
    from albuswall.configue import Configue, DefaultNamespace
    from albuswall.configue.resolver._convert import _serves_key
    from albuswall.ui.keymap.value_types import register_key_value_types
    from albuswall.ui.setting.kinds import _SERVABLE_NAMES

    register_key_value_types(DefaultNamespace)
    namespace = Configue().namespaces["default"]

    unserved = sorted(name for name in _SERVABLE_NAMES
                      if not _serves_key(namespace, name))
    assert not unserved, f"这些名字被当成可写，配置器却不认：{unserved}"


# ===========================================================================
# 值槽的规格（组件 + 跟着种类走的约束）
# ===========================================================================
def test_the_spec_carries_its_grid_position():
    spec = value_spec(plan_for(str), "value", col=4, w=8)

    assert (spec.field, spec.col, spec.row, spec.w, spec.h) == ("value", 4, 0, 8, 1)


def test_the_spec_takes_the_constraints_from_the_plan():
    spec = value_spec(plan_for(int), "value", col=4, w=8)

    assert (spec.kind, spec.limits, spec.decimals) == (KIND_NUMBER, INT_LIMITS, 0)


def test_the_spec_takes_the_options_from_the_plan():
    spec = value_spec(plan_for(Literal["a", "b"]), "value", col=4, w=8)

    assert (spec.kind, spec.options) == (KIND_CHOICE, ("a", "b"))


def test_a_read_only_plan_becomes_a_value_label():
    """只读的值仍是**值槽**（同一列、同一版位），只是不可点、不开编辑器。"""
    spec = value_spec(plan_for(list[str]), "value", col=4, w=8)

    assert (spec.kind, spec.variant) == (KIND_LABEL, VARIANT_VALUE)
    assert (spec.col, spec.w) == (4, 8)


def test_every_planned_kind_is_a_known_component():
    """计划里出现的种类，要么是共享包的，要么是本页注册的（``EXTERNAL_KINDS``）。"""
    annotations = [str, int, bool, float, Path, bytes, list[str],
                   Literal["a", "b"], Mood, Code, Optional[str], Optional[int],
                   Optional[float], None, "bool", "KeyBindings", "Optional[bool]"]
    planned = {plan_for(item).kind for item in annotations}

    assert planned <= set(KINDS) | set(EXTERNAL_KINDS)
    assert set(EXTERNAL_KINDS) == {KIND_CHOICE, KIND_NULLABLE_NUMBER}


def test_a_plan_can_be_downgraded_to_read_only():
    plan = as_read_only(plan_for(str), "值不在候选里")

    assert (plan.kind, plan.read_only, plan.reason) == (
        KIND_LABEL, True, "值不在候选里")


def test_plans_are_frozen():
    plan = ValuePlan(KIND_INPUT)

    with pytest.raises(Exception):
        plan.kind = KIND_CHECK                 # type: ignore[misc]


# ===========================================================================
# 说明文字的规格
# ===========================================================================
def test_label_spec_is_field_driven_not_static_text():
    """说明文字走字段：静态 text 会让「说明槽恒为 CAPTION_COLS 列」那条基准线生效。"""
    spec = label_spec("name", col=0, w=4)

    assert spec.kind == KIND_LABEL
    assert spec.text == ""
    assert spec.variant == VARIANT_CAPTION


def test_label_spec_takes_other_variants():
    spec = label_spec("title", col=0, w=4, variant=VARIANT_VALUE)

    assert spec.variant == VARIANT_VALUE


def test_kind_for_is_the_short_form_of_plan_for():
    assert kind_for("int") == plan_for(None, "int").kind
    assert kind_for(annotation=bool) == KIND_CHECK
