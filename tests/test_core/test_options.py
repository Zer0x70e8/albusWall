# tests/test_options: 选项注册表 —— 多个候选 + 按配置选一个。

"""为什么要有这一层（以及这里钉住的每一条）：

* **选择由配置说了算**：同名 key 上的候选不再靠「谁后注册谁赢」（容器 last-wins）
  或 priority（老槽位的仲裁）分胜负，而是被 :meth:`OptionRegistry.resolve` 按
  选择器点名的那个名字挑出来；
* **兜底一定是能提供它的那一个**：配置没表态、或者点名的选项没人登记（插件被
  禁用 / 依赖没装 / 配置里写错），回落到 **默认选项** 并记一条 WARNING ——
  不崩，也不静默；
* **宿主是唯一碰容器的一方**：插件只 ``register`` 选项（带上来源），
  ``CoreApplication.resolve_option`` 负责把选中的东西写进容器那个键；
* **冻结与撤销**：resolve 之后选项表不再接受改动（已经交给容器的不能被悄悄换
  掉）；插件 setup 失败时按 ``source`` 一次撤干净，默认选项撤不掉。

选择器用「读配置」来演：真正的 ``[plugin] main_loop`` 在最后一个用例里走一遍
（``build_default_options`` 那一条接线）。
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from albuswall.configue import (
    ConfigItem,
    DefaultNamespace,
    register_file,
    register_item,
    set_value,
)
from albuswall.core.application import CoreApplication
from albuswall.core.options import (
    HEADLESS_OPTION,
    MAIN_LOOP_KEY,
    build_default_options,
)
from albuswall.core.plugins import PluginContext, PluginManager
from albuswall.utils.options import (
    OptionError,
    OptionFrozenError,
    OptionRegistry,
    UnknownOptionKeyError,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ===========================================================================
# 用的东西
# ===========================================================================

class Config:
    """一个假的「配置」：选择器读它，用例随时改它。"""

    def __init__(self, choice: str | None = None) -> None:
        self.choice = choice

    def __call__(self, _container: Any) -> str | None:
        return self.choice


def registry_with(
        *,
        default: str = "plain",
        select: Any = None,
        options: tuple[str, ...] = ("plain",),
) -> tuple[OptionRegistry, Any]:
    """建一个 ``key='item'`` 的注册表，候选用一票小工厂登记上。"""
    registry = OptionRegistry()
    registry.define("item", default=default, select=select)
    for name in options:
        registry.register("item", name, _factory(name), source=f"src:{name}")
    return registry, select


def _factory(name: str) -> Any:
    """工厂记下自己被调用了几次（``calls`` 挂在函数上，用例读它）。"""

    def build(container: Any) -> str:
        build.calls.append((name, container))  # type: ignore[attr-defined]
        return f"{name}-instance"

    build.calls = []  # type: ignore[attr-defined]
    return build


# ===========================================================================
# 选择
# ===========================================================================

def test_no_selector_takes_the_default_option() -> None:
    registry, _ = registry_with(default="plain", options=("plain", "other"))

    assert registry.resolve("item", None) == "plain-instance"
    assert registry.chosen("item") == "plain"


def test_the_selector_picks_the_option_it_names() -> None:
    config = Config("other")
    registry, _ = registry_with(select=config, options=("plain", "other"))

    assert registry.resolve("item", None) == "other-instance"
    assert registry.chosen("item") == "other"


def test_a_blank_answer_means_no_opinion() -> None:
    for blank in (None, "", "   "):
        registry, _ = registry_with(
            select=Config(blank), options=("plain", "other"))
        assert registry.resolve("item", None) == "plain-instance", blank


def test_an_unknown_name_falls_back_to_the_default_and_says_so(
        caplog: pytest.LogCaptureFixture) -> None:
    """点名的选项没人登记（插件被禁用 / 依赖没装 / 名字写错了）。"""
    registry, _ = registry_with(select=Config("ghost"), options=("plain", "other"))

    with caplog.at_level(logging.WARNING, logger="albuswall.utils"):
        assert registry.resolve("item", None) == "plain-instance"

    assert registry.chosen("item") == "plain"
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    message = record.getMessage()
    assert "'ghost'" in message          # 点了谁
    assert "plain, other" in message     # 现在有谁
    assert "'plain'" in message          # 回落到了谁


def test_no_option_at_all_is_an_error() -> None:
    """默认选项也没人登记 = 没有可用的实现，不能假装起来了。"""
    registry, _ = registry_with(select=Config("ghost"), options=())

    with pytest.raises(OptionError, match="no option to fall back to"):
        registry.resolve("item", None)


def test_choose_answers_the_name_without_constructing() -> None:
    registry, _ = registry_with(select=Config("other"), options=("plain", "other"))

    assert registry.choose("item", None) == "other"
    assert registry.resolved("item") is None       # 没构造


def test_the_selection_is_read_at_resolve_time() -> None:
    """选择器是读时求值的：同一个 key 可以被反复问，答案跟着配置走。"""
    config = Config("plain")
    registry, _ = registry_with(select=config, options=("plain", "other"))

    assert registry.choose("item", None) == "plain"
    config.choice = "other"
    assert registry.choose("item", None) == "other"


# ===========================================================================
# 构造与缓存
# ===========================================================================

def test_the_factory_is_called_once_and_gets_the_container() -> None:
    registry, _ = registry_with(options=())      # 候选由用例自己挂（要数调用次数）
    factory = _factory("plain")
    registry.register("item", "plain", factory, source="host")
    container = object()

    first = registry.resolve("item", container)
    second = registry.resolve("item", container)

    assert first is second
    assert first == "plain-instance"
    assert factory.calls == [("plain", container)]  # type: ignore[attr-defined]


def test_resolve_is_frozen_after_the_first_construction() -> None:
    registry, _ = registry_with(options=("plain", "other"))
    registry.resolve("item", None)

    with pytest.raises(OptionFrozenError):
        registry.register("item", "late", _factory("late"))
    assert registry.unregister("item", "other") is False


# ===========================================================================
# 显式覆盖
# ===========================================================================

def test_an_explicit_value_beats_the_configuration() -> None:
    registry, _ = registry_with(select=Config("other"), options=("plain", "other"))

    registry.set_explicit("item", "explicit-instance")

    assert registry.resolve("item", None) == "explicit-instance"
    assert registry.chosen("item") is None          # 没有「选项」被选中
    with pytest.raises(OptionError, match="explicit value"):
        registry.choose("item", None)


def test_an_explicit_value_does_not_freeze_the_table() -> None:
    """宿主先定了值，插件随后登记的候选照样合法 —— 只是不会被选中。"""
    registry, _ = registry_with(options=("plain",))
    registry.set_explicit("item", "explicit-instance")

    registry.register("item", "late", _factory("late"))     # 不抛

    assert registry.names("item") == ("plain", "late")
    assert registry.resolve("item", None) == "explicit-instance"


def test_an_explicit_value_can_still_replace_a_resolved_one() -> None:
    registry, _ = registry_with(options=("plain",))
    assert registry.resolve("item", None) == "plain-instance"

    registry.set_explicit("item", "explicit-instance")

    assert registry.resolve("item", None) == "explicit-instance"


def test_nothing_is_replaceable_once_the_key_has_started() -> None:
    registry, _ = registry_with(options=("plain",))
    registry.resolve("item", None)
    registry.mark_started("item")

    assert registry.started("item") is True
    with pytest.raises(OptionFrozenError, match="started"):
        registry.set_explicit("item", "late")
    with pytest.raises(OptionFrozenError, match="started"):
        registry.register("item", "late", _factory("late"))


# ===========================================================================
# 登记与撤销
# ===========================================================================

def test_names_reports_the_candidates_in_registration_order() -> None:
    registry, _ = registry_with(options=("plain", "second", "third"))

    assert registry.names("item") == ("plain", "second", "third")
    assert registry.default_of("item") == "plain"


def test_the_default_option_cannot_be_withdrawn() -> None:
    registry, _ = registry_with(options=("plain", "other"))

    assert registry.unregister("item", "plain") is False
    assert registry.names("item") == ("plain", "other")


def test_unregistering_an_unknown_name_is_a_no_op() -> None:
    registry, _ = registry_with(options=("plain",))

    assert registry.unregister("item", "ghost") is False
    assert registry.names("item") == ("plain",)


def test_revoke_source_withdraws_one_plugin_and_nothing_else() -> None:
    registry, _ = registry_with(options=("plain",))
    registry.register("item", "ui", _factory("ui"), source="plugin:ui")
    registry.register("item", "alt", _factory("alt"), source="plugin:alt")

    assert registry.revoke_source("plugin:ui") == 1

    assert registry.names("item") == ("plain", "alt")
    assert registry.revoke_source("plugin:ui") == 0      # 幂等


def test_an_override_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    registry, _ = registry_with(options=("plain",))

    with caplog.at_level(logging.DEBUG, logger="albuswall.utils"):
        registry.register("item", "plain", _factory("plain"), source="plugin:x")

    assert any("overridden" in r.getMessage() for r in caplog.records)


# ===========================================================================
# 装饰器形态：与 Container.register 同形
# ===========================================================================

def test_register_returns_a_decorator_when_the_factory_is_omitted() -> None:
    registry, _ = registry_with(default="decorated", options=())

    @registry.register("item", "decorated", source="plugin:x")
    def make_decorated(_container: Any) -> str:
        """工厂自己的 docstring。"""
        return "decorated-instance"

    # 装饰器把工厂原样返回：名字、docstring、可调用性都还在
    assert make_decorated.__name__ == "make_decorated"
    assert make_decorated.__doc__ == "工厂自己的 docstring。"
    assert make_decorated(None) == "decorated-instance"

    assert registry.names("item") == ("decorated",)
    assert registry.resolve("item", None) == "decorated-instance"


def test_the_app_option_is_the_plugin_side_decorator(plugin_conf: Any) -> None:
    """插件里的写法：``@app.option(key, name, source=...)``（工厂签名不变）。"""
    plugin_conf("mine")
    app = CoreApplication()

    @app.option(MAIN_LOOP_KEY, "mine", source="plugin:demo")
    def make_loop(_container: Any) -> str:
        return "mine-loop"

    assert app.resolve_option(MAIN_LOOP_KEY) == "mine-loop"
    assert app.options.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION, "mine")


def test_the_context_option_decorator_tags_the_plugin_source() -> None:
    app = CoreApplication()
    ctx = PluginContext(name="demo", container=app.container, app=app)

    @ctx.provide_option(MAIN_LOOP_KEY, "demo")
    def make_loop(_container: Any) -> str:
        return "demo-loop"

    assert app.options.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION, "demo")
    assert app.options.revoke_source("plugin:demo") == 1


# ===========================================================================
# key 的形状
# ===========================================================================

def test_an_unknown_key_raises_a_key_error() -> None:
    registry = OptionRegistry()

    with pytest.raises(UnknownOptionKeyError, match="nope"):
        registry.resolve("nope", None)
    assert registry.is_defined("nope") is False
    assert "nope" not in registry


def test_a_key_cannot_be_defined_twice() -> None:
    registry = OptionRegistry()
    registry.define("item", default="plain")

    with pytest.raises(OptionError, match="already defined"):
        registry.define("item", default="other")


def test_dict_shape_and_debug_views() -> None:
    registry, _ = registry_with(select=Config("other"), options=("plain", "other"))
    registry.resolve("item", None)

    assert registry.keys() == ["item"]
    assert list(registry) == ["item"]
    assert len(registry) == 1
    assert repr(registry) == "<OptionRegistry [item:plain|other]>"
    assert "'chosen': 'other'" in str(registry)


# ===========================================================================
# 应用级接线：main_loop
# ===========================================================================

def test_the_default_registry_offers_headless_as_the_fallback() -> None:
    """兜底是 core 自己提供的那一个：不管界面装没装，进程都起得来。"""
    registry = build_default_options()

    assert registry.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION,)
    assert registry.default_of(MAIN_LOOP_KEY) == HEADLESS_OPTION


@pytest.fixture
def plugin_conf() -> Any:
    """声明 ``[plugin] main_loop`` 这一行，交出一个「把它写成某个值」的开关。"""
    register_file(DefaultNamespace, "config.ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("plugin", "main_loop"), file="config.ini",
                   annotation=str, default="builtin"),
    )

    def write(value: str) -> None:
        set_value(DefaultNamespace, "config.ini", ("plugin", "main_loop"), value)

    return write


def test_the_configuration_picks_the_main_loop_option(plugin_conf: Any) -> None:
    """``[plugin] main_loop`` 就是那个「根据配置选择」的入口。"""
    plugin_conf("builtin")
    app = CoreApplication()
    app.provide_option(MAIN_LOOP_KEY, "builtin", lambda _c: "qt-loop",
                       source="plugin:builtin_ui")

    assert app.options.choose(MAIN_LOOP_KEY, app.container) == "builtin"
    assert app.resolve_option(MAIN_LOOP_KEY) == "qt-loop"
    # 宿主是唯一碰容器的一方：选中的东西落在容器那个键上
    assert app.container.require(MAIN_LOOP_KEY) == "qt-loop"


def test_the_command_line_beats_the_configuration_row(plugin_conf: Any) -> None:
    """命令行 ``--main-loop NAME`` 压过 ``[plugin] main_loop``（两个来源，一个决定）。

    ``entry.main._boot`` 把命令行那颗词写进容器的 ``main_loop_choice``；选择器先问它，
    配置行只是「命令行没表态」时的答案。所以换个界面启动不必改配置文件。
    """
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY, configured_main_loop

    plugin_conf("builtin")                      # 配置还写着 builtin
    app = CoreApplication()
    app.container.set(MAIN_LOOP_CHOICE_KEY, "web")
    app.provide_option(MAIN_LOOP_KEY, "builtin", lambda _c: "qt-loop",
                       source="plugin:builtin_ui")
    app.provide_option(MAIN_LOOP_KEY, "web", lambda _c: "web-loop",
                       source="plugin:builtin_web")

    assert configured_main_loop(app.container) == "web"
    assert app.options.choose(MAIN_LOOP_KEY, app.container) == "web"
    assert app.resolve_option(MAIN_LOOP_KEY) == "web-loop"


def test_the_configuration_row_still_wins_when_the_command_line_says_nothing(
        plugin_conf: Any) -> None:
    """命令行没表态（容器里没有那个键）= 回到配置行说了算。"""
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY, configured_main_loop

    plugin_conf("builtin")
    app = CoreApplication()

    assert app.container.get(MAIN_LOOP_CHOICE_KEY) is None
    assert configured_main_loop(app.container) == "builtin"


def test_an_unknown_command_line_name_falls_back_to_headless(
        plugin_conf: Any) -> None:
    """点了一个没人登记的选项名：记 WARNING + 回落默认选项，不起不来。"""
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY

    plugin_conf("builtin")
    app = CoreApplication()
    app.container.set(MAIN_LOOP_CHOICE_KEY, "no-such-loop")

    loop = app.resolve_option(MAIN_LOOP_KEY)

    assert type(loop).__name__ == "HeadlessMainLoop"
    assert app.options.chosen(MAIN_LOOP_KEY) == HEADLESS_OPTION


def test_an_absent_builtin_falls_back_to_headless(plugin_conf: Any) -> None:
    """配置点了 ``builtin``，但没人登记它（PySide6 没装 / 插件被禁用）。"""
    plugin_conf("builtin")
    app = CoreApplication()

    loop = app.resolve_option(MAIN_LOOP_KEY)

    assert loop is app.options.resolved(MAIN_LOOP_KEY)
    assert type(loop).__name__ == "HeadlessMainLoop"
    assert app.options.chosen(MAIN_LOOP_KEY) == HEADLESS_OPTION


def test_set_option_skips_the_configuration(plugin_conf: Any) -> None:
    plugin_conf("builtin")
    app = CoreApplication()
    app.provide_option(MAIN_LOOP_KEY, "builtin", lambda _c: "qt-loop",
                       source="plugin:builtin_ui")

    app.set_option(MAIN_LOOP_KEY, "host-loop")

    assert app.resolve_option(MAIN_LOOP_KEY) == "host-loop"


def test_set_slot_still_claims_the_main_loop(plugin_conf: Any) -> None:
    """兼容形状：``set_slot("main_loop", loop)`` 转发到选项的显式覆盖。"""
    plugin_conf("builtin")
    app = CoreApplication()
    app.provide_option(MAIN_LOOP_KEY, "builtin", lambda _c: "qt-loop",
                       source="plugin:builtin_ui")

    app.set_slot(MAIN_LOOP_KEY, "claimed-loop")     # 老写法，不抛

    assert app.resolve_option(MAIN_LOOP_KEY) == "claimed-loop"
    assert app.container.require(MAIN_LOOP_KEY) == "claimed-loop"
    # 槽位那边没有 main_loop 了：它换了个层，不再是一个 host-only 槽位
    assert "main_loop" not in app.slots


# ===========================================================================
# 插件侧：只提供选项，失败时按来源撤回
# ===========================================================================

def test_the_context_provides_an_option_tagged_with_the_plugin_source() -> None:
    app = CoreApplication()
    ctx = PluginContext(name="demo", container=app.container, app=app)

    ctx.provide_option(MAIN_LOOP_KEY, "demo", lambda _c: "demo-loop")

    assert app.options.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION, "demo")


class OptionPlugin:
    """声明一个候选，然后（可选）把 setup 弄失败。"""

    name = "option_plugin"
    version = "1.0.0"
    requires: tuple[str, ...] = ()

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def setup(self, ctx: PluginContext) -> None:
        ctx.provide_option(MAIN_LOOP_KEY, "option_plugin", lambda _c: "loop")
        if self.fail:
            raise RuntimeError("setup blew up")

    def start(self) -> None:
        """空实现。"""

    def stop(self) -> None:
        """空实现。"""


def test_a_failed_setup_takes_its_option_back() -> None:
    """插件 setup 失败 → 它登记的选项被撤掉，core 的兜底还在。"""
    app = CoreApplication()
    manager = PluginManager(app)
    manager.add(OptionPlugin(fail=True))

    with pytest.raises(RuntimeError, match="setup blew up"):
        manager.setup_all()

    assert app.options.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION,)


def test_a_healthy_setup_keeps_its_option() -> None:
    app = CoreApplication()
    manager = PluginManager(app)
    manager.add(OptionPlugin())

    manager.setup_all()

    assert app.options.names(MAIN_LOOP_KEY) == (HEADLESS_OPTION, "option_plugin")
