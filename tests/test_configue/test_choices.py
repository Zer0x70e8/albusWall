# test_choices: 一条配置项的候选值（field(choices=...) + 三个动词）。

"""候选是**提示**，不是校验：配置器照样读得进、写得回不在候选里的值。这里钉住

* 声明侧：``field(choices=...)`` 归一化的两种形态（提供者 / 静态序列），以及它
  不是合法候选源时的 ``TypeError``；
* 存储侧：候选住在命名空间自己的 ``item_choices`` 表里，按 ``(file_id, path)``
  分区，删行跟着删、``clear()`` 跟着清；
* 读侧：:func:`get_choices` 每次问都是当下的答案（提供者被**再调用一次**），
  ``None`` / ``()`` / 一组候选是三种不同的回答；
* 重新声明：候选**可以后加**（行往往先由 ``declare_config`` / 更早的模块声明），
  但两份**互相矛盾**的候选项是一次 ``RedeclarationError``。
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    MISSING,
    ConfigItem,
    RedeclarationError,
    configclass,
    declared_choices,
    field,
    get_choices,
    get_item,
    get_value,
    new_namespace,
    register_choices,
    register_file,
    register_item,
    set_value,
    unregister_choices,
    unregister_item,
)
pytestmark = pytest.mark.full

FILE = "f"


@pytest.fixture
def ns():
    """一个独立库 + 一个已登记的文件（``f``）。"""
    namespace = new_namespace()
    register_file(namespace, FILE)
    return namespace


# ===========================================================================
# 声明侧：field(choices=...)
# ===========================================================================

def test_a_static_sequence_is_frozen_into_a_tuple():
    spec = field(choices=["zh_CN", "en_US"])
    assert spec.choices == ("zh_CN", "en_US")
    assert spec.has_choices is True

    declared = ["a"]
    spec = field(choices=declared)
    declared.append("b")                     # 声明之后改原序列：不影响已冻结的那份
    assert spec.choices == ("a",)


def test_a_provider_is_kept_and_not_called_at_declaration():
    calls: list[int] = []

    def provider():
        calls.append(1)
        return ("a",)

    spec = field(choices=provider)
    assert spec.choices is provider
    assert calls == []                       # 声明不取值：问的时候才问它


def test_leaving_choices_out_and_passing_none_mean_the_same():
    assert field().choices is MISSING
    assert field(choices=None).choices is MISSING
    assert field().has_choices is False


def test_a_bare_string_is_refused():
    """``choices="en_US"`` 会被读成字母序列 —— 只报错，不猜。"""
    with pytest.raises(TypeError, match="single candidate"):
        field(choices="en_US")


def test_a_non_iterable_is_refused():
    with pytest.raises(TypeError, match="provider"):
        field(choices=3)


def test_default_and_default_factory_stay_exclusive():
    with pytest.raises(ValueError, match="both"):
        field(default="a", default_factory=lambda: "b")


# ===========================================================================
# 一个 @configclass 声明的候选
# ===========================================================================

def test_configclass_registers_the_candidates_with_the_row(ns):
    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        language: str = field(default="en_US", choices=("zh_CN", "en_US"))

    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")
    assert declared_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


def test_a_declared_row_without_candidates_answers_none(ns):
    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        theme: str = field(default="default")

    assert get_choices(ns, FILE, ("ui", "theme")) is None
    assert declared_choices(ns, FILE, ("ui", "theme")) is MISSING


def test_a_provider_is_asked_every_time(ns):
    answers = ("a", "b")

    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        mode: str = field(default="a", choices=lambda: answers)

    assert get_choices(ns, FILE, ("ui", "mode")) == ("a", "b")

    answers = ("a", "b", "c")                # 提供者读的是"此刻"：没有缓存要失效
    assert get_choices(ns, FILE, ("ui", "mode")) == ("a", "b", "c")


def test_a_provider_answering_none_reads_as_an_empty_answer(ns):
    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        mode: str = field(default="a", choices=lambda: None)

    assert get_choices(ns, FILE, ("ui", "mode")) == ()


# ===========================================================================
# 后装 / 换掉 / 撤掉
# ===========================================================================

def test_candidates_may_be_installed_after_the_declaration(ns):
    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        language: str = field(default="en_US")

    assert get_choices(ns, FILE, ("ui", "language")) is None
    register_choices(ns, FILE, ("ui", "language"), ("zh_CN", "en_US"))
    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


def test_install_replaces_and_unregister_withdraws(ns):
    register_item(ns, ConfigItem(path=("ui", "ui"), file=FILE, annotation=str))

    register_choices(ns, FILE, ("ui", "ui"), ("builtin",))
    assert get_choices(ns, FILE, ("ui", "ui")) == ("builtin",)

    register_choices(ns, FILE, ("ui", "ui"), lambda: ("builtin", "qt"))
    assert get_choices(ns, FILE, ("ui", "ui")) == ("builtin", "qt")

    assert unregister_choices(ns, FILE, ("ui", "ui")) is True
    assert get_choices(ns, FILE, ("ui", "ui")) is None
    assert unregister_choices(ns, FILE, ("ui", "ui")) is False   # 宽松：再来一次


def test_install_needs_a_declared_row(ns):
    from albuswall.configue import ItemNotRegisteredError

    with pytest.raises(ItemNotRegisteredError):
        register_choices(ns, FILE, ("ui", "language"), ("zh_CN",))


def test_install_refuses_nothing_to_install(ns):
    register_item(ns, ConfigItem(path=("ui", "ui"), file=FILE, annotation=str))
    with pytest.raises(TypeError, match="unregister_choices"):
        register_choices(ns, FILE, ("ui", "ui"), None)
    with pytest.raises(TypeError, match="provider"):
        register_choices(ns, FILE, ("ui", "ui"), "builtin")


# ===========================================================================
# 重新声明：可以后加，不能互相矛盾
# ===========================================================================

def test_a_later_declaration_may_add_the_candidates(ns):
    """行先声明（``default`` 已经定了），候选后来才有人声明 —— 这是常规顺序。"""
    register_item(
        ns,
        ConfigItem(
            path=("ui", "language"), file=FILE, annotation=str,
            default="en_US"),
    )

    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        language: str = field(choices=("zh_CN", "en_US"))

    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


def test_the_same_candidates_twice_is_not_an_error(ns):
    @configclass(FILE, ("ui",), ns)
    class First:                             # noqa: F841
        language: str = field(default="en_US", choices=("zh_CN", "en_US"))

    @configclass(FILE, ("ui",), ns)
    class Second:                            # noqa: F841
        language: str = field(default="en_US", choices=("zh_CN", "en_US"))

    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


def test_conflicting_candidates_are_a_redeclaration_error(ns):
    @configclass(FILE, ("ui",), ns)
    class First:                             # noqa: F841
        language: str = field(default="en_US", choices=("zh_CN", "en_US"))

    with pytest.raises(RedeclarationError, match="choices"):
        @configclass(FILE, ("ui",), ns)
        class Second:                        # noqa: F841
            language: str = field(default="en_US", choices=("en_US",))


def test_a_declaration_without_candidates_does_not_withdraw_them(ns):
    register_item(
        ns,
        ConfigItem(
            path=("ui", "language"), file=FILE, annotation=str,
            default="en_US"),
    )
    register_choices(ns, FILE, ("ui", "language"), ("zh_CN", "en_US"))

    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841
        language: str = field(default="en_US")

    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


# ===========================================================================
# 候选是提示，不是校验
# ===========================================================================

def test_a_value_outside_the_candidates_is_still_writable(ns):
    @configclass(FILE, ("ui",), ns)
    class Cfg:                               # noqa: F841 - 声明即注册
        language: str = field(default="en_US", choices=("zh_CN", "en_US"))

    set_value(ns, FILE, ("ui", "language"), "fr_FR")

    assert get_value(ns, FILE, ("ui", "language")) == "fr_FR"
    assert get_choices(ns, FILE, ("ui", "language")) == ("zh_CN", "en_US")


# ===========================================================================
# 表的生命周期：删行 / clear()
# ===========================================================================

def test_unregistering_the_item_drops_its_candidates(ns):
    register_item(ns, ConfigItem(path=("ui", "ui"), file=FILE, annotation=str))
    register_choices(ns, FILE, ("ui", "ui"), ("builtin",))

    assert unregister_item(ns, FILE, ("ui", "ui")) is not None
    assert get_choices(ns, FILE, ("ui", "ui")) is None
    assert ns.item_choices == {}


def test_clear_drops_the_candidates(ns):
    register_item(ns, ConfigItem(path=("ui", "ui"), file=FILE, annotation=str))
    register_choices(ns, FILE, ("ui", "ui"), ("builtin",))

    ns.clear()
    assert ns.item_choices == {}


def test_a_redeclaration_with_reset_runtime_keeps_the_candidates(ns):
    """``reset_runtime`` 丢的是**运行期的值**，候选是声明，不是值。"""
    register_item(
        ns,
        ConfigItem(
            path=("ui", "ui"), file=FILE, annotation=str, default="builtin"),
    )
    register_choices(ns, FILE, ("ui", "ui"), ("builtin",))

    @configclass(FILE, ("ui",), ns, reset_runtime=True)
    class Cfg:                               # noqa: F841
        ui: str = field(default="builtin")

    assert get_item(ns, FILE, ("ui", "ui")) is not None
    assert get_choices(ns, FILE, ("ui", "ui")) == ("builtin",)
