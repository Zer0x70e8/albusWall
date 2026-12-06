# test_setting_choices: 声明的候选值怎么变成选择器。

"""一条设置的**候选**从配置器走到栅格，中间只多一个字段，这里把三段都钉住：

1. ``service.config_settings`` —— ``Setting.choices`` 是声明的那份的**当下答案**
   （提供者每次问每次算），坏提供者不拖垮整页读；
2. ``ui.presenter.settings_presenter._to_entry`` —— 值 → **文本**（选择器的候选
   一向是文本），``None`` 与 ``()`` 都落到"没有候选"；
3. ``ui.setting.kinds.plan_for`` / ``rows.plan_of`` —— 有候选就按候选给控件
   （两态勾选 / 下拉），候选里没有当前值就降级只读；没有候选时照注解的类型走。

候选**不是校验**（配置器照样写得进不在候选里的值），所以界面只在"值 ⇄ 候选
对不上"时降级展示，不拦写回。
"""

from __future__ import annotations

import pytest

from albuswall.ui.setting.entries import SettingEntry
from albuswall.ui.setting.kinds import (
    KIND_CHOICE,
    KIND_COMBO,
    KIND_INPUT,
    KIND_LABEL,
    plan_for,
)
from albuswall.ui.setting.rows import SettingForm

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def entry(
        name: str,
        value: object = "",
        *,
        type_name: str = "str",
        annotation: object = None,
        choices: tuple[str, ...] = (),
) -> SettingEntry:
    """造一条设置行；``choices`` 是已落成文本的候选（与 presenter 的做法一致）。"""
    return SettingEntry(
        name=name,
        section=name.split(".", 1)[0],
        key=name.split(".", 1)[-1],
        value=value,
        raw=value,
        type_name=type_name,
        file="config.ini",
        loaded=True,
        annotation=annotation,
        choices=choices,
    )


@pytest.fixture
def form() -> SettingForm:
    return SettingForm()


# ===========================================================================
# 1. kinds：候选优先于注解
# ===========================================================================
def test_no_candidates_keeps_the_annotation_plan():
    """没有候选、也没有候选概念时，一条 ``str`` 就是文本框。"""
    assert plan_for(str, "str").kind == KIND_INPUT
    assert plan_for(str, "str", ()).kind == KIND_INPUT


def test_two_candidates_are_a_checkbox():
    plan = plan_for(str, "str", ("zh_CN", "en_US"))
    assert plan.kind == KIND_CHOICE
    assert plan.options == ("zh_CN", "en_US")


def test_three_candidates_are_a_combo():
    plan = plan_for(str, "str", ("a", "b", "c"))
    assert plan.kind == KIND_COMBO
    assert plan.options == ("a", "b", "c")


def test_a_single_candidate_does_not_take_the_cell_over():
    """声明只有一个候选 = "现在没得挑"，不是"只许这一个"：照注解给文本框。

    候选是**动态**的（主题目录、以后插件登记的界面实现），锁成只读会让一个马上
    就会变长的候选表看起来是坏的。真要锁死取值，写在**注解**里（``Literal[...]`` /
    单值 ``Enum``）—— 那条路仍然是只读（见 ``test_setting_kinds``）。
    """
    assert plan_for(str, "str", ("builtin",)).kind == KIND_INPUT
    assert plan_for(str, "str", ("builtin",)).read_only is False


def test_candidates_beat_the_annotation():
    """注解只说"这是 ``str``"，候选说的是"能取哪几个"—— 后者才是选择器的依据。"""
    plan = plan_for(str, "str", ("a", "b"))
    assert plan.kind != plan_for(str, "str").kind


# ===========================================================================
# 2. rows：值 ⇄ 候选对不上就降级只读
# ===========================================================================
def test_the_current_value_is_one_of_the_candidates(form):
    plan = form.plan_of(entry("ui.language", "en_US", choices=("zh_CN", "en_US")))
    assert plan.kind == KIND_CHOICE
    assert form.value_of(entry("ui.language", "en_US",
                               choices=("zh_CN", "en_US")), plan) == "en_US"


def test_a_value_outside_the_candidates_degrades_to_read_only(form):
    """下拉控件找不到匹配项会默默显示第 0 个候选 = 改显示了值。"""
    row = entry("ui.language", "fr_FR", choices=("zh_CN", "en_US"))
    plan = form.plan_of(row)
    assert plan.read_only
    assert plan.kind == KIND_LABEL


def test_an_empty_answer_is_not_a_constraint(form):
    """``()`` = 声明了候选，但动态来源此刻一个也没给 —— 照常给文本框。"""
    row = entry("ui.language", "en_US", choices=())
    assert form.plan_of(row).kind == KIND_INPUT


# ===========================================================================
# 3. 服务层：Setting.choices 是从配置器读出来的
# ===========================================================================
@pytest.fixture
def service(tmp_path):
    from albuswall.configue import (
        Configue,
        configclass,
        field,
        new_namespace,
        register_file,
    )
    from albuswall.service.config_settings import ConfigSettingsService

    def boom():
        raise RuntimeError("candidate provider exploded")

    namespace = new_namespace(base_dir=tmp_path)
    register_file(namespace, "config.ini")

    @configclass("config.ini", ("ui",), namespace)
    class UiConf:                            # noqa: F841 - 声明即注册
        language: str = field(
            default="en_US", choices=("zh_CN", "en_US"))
        ui: str = field(default="builtin", choices=lambda: ("builtin",))
        theme: str = field(default="default")
        broken: str = field(default="x", choices=boom)

    return ConfigSettingsService(Configue({"default": namespace}))


def test_the_service_reports_the_declared_candidates(service):
    assert service.get("ui.language").choices == ("zh_CN", "en_US")
    assert service.get("ui.ui").choices == ("builtin",)


def test_a_row_without_candidates_reports_none(service):
    assert service.get("ui.theme").choices is None


def test_a_broken_provider_does_not_blank_the_page(service):
    """候选只是提示：一个坏提供者不该让整页读失败（值本身照样读得出）。"""
    rows = {row.name: row for row in service.list()}

    assert rows["ui.broken"].choices is None
    assert rows["ui.broken"].value == "x"
    assert rows["ui.language"].choices == ("zh_CN", "en_US")


def test_the_cli_report_carries_the_candidates(service):
    from albuswall.cli.commands.config import setting_view

    view = setting_view(service.get("ui.language"))

    assert view["choices"] == ["zh_CN", "en_US"]
    assert setting_view(service.get("ui.theme"))["choices"] is None
