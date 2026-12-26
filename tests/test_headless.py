# test_headless: the ``--headless`` flag and the plugin gate that honours it.

"""``--headless`` 有两半，这里各测一层，且两层都不需要真的起 Qt：

* :mod:`albuswall.entry.entrypoint` —— 标志本身：认得出、从命令行里摘得掉、走主实例、
  与 ``--cli`` 冲突时报用法错误；
* :mod:`albuswall.plugins.builtin_ui` —— 界面侧的门：``loop`` hook 在 headless
  时**不**调 ``show_ui``，而 ``init`` 阶段的装配照旧（presenter / 服务 /
  快捷键都在，只是不显示）。

约定
====

* ``probe_instance`` 一律替换成「端点没人占」：否则入口判断会去探（甚至写脏）
  用户真实的 runtime 目录；
* 插件里那三个 import 是**函数内**的，所以 ``albuswall.ui`` / ``albuswall.ui.
  bootstrap`` / ``albuswall.ui.application`` 用 ``sys.modules`` 里的替身顶掉，
  本文件因此不 import 真实的 UI 包 —— 也就不会在别的用例之前提前触发
  ``[ui]`` / ``[window]`` 的 ``configclass`` 声明；
* ``hooks_map`` 是进程级全局表：插件装完就从快照还原，不给后续用例留 hooked
  的界面。
"""

from __future__ import annotations

import sys
import types
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest

from albuswall.core import ExitCode
from albuswall.core.container import Container
from albuswall.entry.entrypoint import (
    HEADLESS_ENV,
    HEADLESS_KEY,
    MODE_CLI,
    MODE_HEADLESS,
    MODE_MAIN,
    PYTEST_ENV,
    dispatch_argv,
    headless_from_env,
    is_headless,
    should_launch_main,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 插件装 hook 的两个表（``loop`` 的显示门就是这里测的东西）。
HOOK_NAMES = ("init", "loop")


@pytest.fixture(autouse=True)
def no_running_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """端点视为没人占：``--main`` / ``--headless`` 的前置检查直接通过。"""
    import albuswall.infrastructure.ipc as ipc

    monkeypatch.setattr(ipc, "probe_instance", lambda: None)


@pytest.fixture(autouse=True)
def showing_is_possible(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认把环境摆成「照常显示」，否则「显示」那条路根本测不到。

    pytest 在每个用例期间都设 ``PYTEST_CURRENT_TEST``，而且**每次阶段切换都会
    重设**——``monkeypatch.delenv`` 删掉它没用（下个阶段又回来了）。所以这里用
    文档里的「显式否定写法」把默认值掰回显示；要测环境掩码的用例自己
    ``setenv``/``delenv`` 覆盖这一行。
    """
    monkeypatch.setenv(HEADLESS_ENV, "0")


# ---------------------------------------------------------------------------
# entrypoint：标志本身
# ---------------------------------------------------------------------------
def test_flag_is_recognised_in_argv() -> None:
    assert is_headless([MODE_HEADLESS]) is True
    assert is_headless([MODE_MAIN]) is False
    assert is_headless([]) is False


def test_flag_is_stripped_before_the_command_line() -> None:
    """``--headless`` 是入口开关，不是命令：客户端拿不到它。"""
    assert dispatch_argv([MODE_HEADLESS, "status"]) == ["status"]
    assert dispatch_argv([MODE_HEADLESS]) == []


def test_headless_launches_a_main_instance() -> None:
    assert should_launch_main([MODE_HEADLESS]) is True


def test_headless_may_be_combined_with_main() -> None:
    assert should_launch_main([MODE_MAIN, MODE_HEADLESS]) is True


def test_headless_with_cli_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as excinfo:
        should_launch_main([MODE_CLI, MODE_HEADLESS])
    assert excinfo.value.code == int(ExitCode.USAGE_ERROR)


# ---------------------------------------------------------------------------
# entrypoint：环境版开关
# ---------------------------------------------------------------------------
def test_the_environment_can_ask_for_headless(
        monkeypatch: pytest.MonkeyPatch) -> None:
    assert headless_from_env() is False           # autouse 夹具已清干净

    monkeypatch.setenv(HEADLESS_ENV, "1")

    assert headless_from_env() is True


def test_the_negative_spellings_mean_show(
        monkeypatch: pytest.MonkeyPatch) -> None:
    for word in ("0", "false", "FALSE", "no", "off"):
        monkeypatch.setenv(HEADLESS_ENV, word)
        assert headless_from_env() is False, word


def test_a_blank_flag_says_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """只有空白 = 没表态，于是回到 pytest 标记（跑到这里就是 True）。"""
    monkeypatch.setenv(PYTEST_ENV, "tests/x.py::t (call)")
    monkeypatch.setenv(HEADLESS_ENV, "   ")

    assert headless_from_env() is True


def test_a_pytest_run_counts_as_headless(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """没配任何开关，跑测试本身就等于 headless。"""
    monkeypatch.delenv(HEADLESS_ENV)          # 摘掉夹具给的「照常显示」
    monkeypatch.setenv(PYTEST_ENV, "tests/x.py::t (call)")

    assert headless_from_env() is True


def test_an_explicit_flag_beats_the_pytest_marker(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """``ALBUSWALL_HEADLESS=0`` 是「测试里我也要真窗口」的开关。"""
    monkeypatch.setenv(PYTEST_ENV, "tests/x.py::t (call)")
    monkeypatch.setenv(HEADLESS_ENV, "0")

    assert headless_from_env() is False


# ---------------------------------------------------------------------------
# 插件：headless 时不 show
# ---------------------------------------------------------------------------
@pytest.fixture
def ui_stubs() -> Iterator[list[str]]:
    """把插件里延迟 import 的三个 UI 名字换成记录器（真实 UI 包不 import）。"""
    calls: list[str] = []

    package = types.ModuleType("albuswall.ui")
    package.__path__ = []                       # 一个「包」，但底下只有替身
    bootstrap = types.ModuleType("albuswall.ui.bootstrap")
    bootstrap.UI_APP_KEY = "ui_app"
    bootstrap.setup_ui = lambda container, app: calls.append("setup")
    bootstrap.show_ui = lambda container: calls.append("show")
    application = types.ModuleType("albuswall.ui.application")
    application.Application = type("Application", (), {})

    stubs = {
        "albuswall.ui": package,
        "albuswall.ui.bootstrap": bootstrap,
        "albuswall.ui.application": application,
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        yield calls
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.fixture
def plugin(ui_stubs: list[str]) -> Iterator[SimpleNamespace]:
    """装一次 ``builtin_ui``，交出它的 ``init`` / ``loop`` hook、容器与上下文。

    上下文来自一个真的 :class:`~albuswall.core.application.CoreApplication`：插件
    现在**只经 ``PluginContext``**（``ctx.provide_option`` 登记候选、``ctx.on``
    挂 hook、``ctx.set`` 放常量值），所以工厂收的是 ctx，不是容器。
    """
    from albuswall.core.application import CoreApplication
    from albuswall.core.plugins import PluginContext
    from albuswall.core.registry import hooks_map
    from albuswall.plugins.builtin_ui import builtin_ui

    saved = {name: list(hooks_map[name]) for name in HOOK_NAMES}
    app = CoreApplication()
    container = app.container
    container.set("ui_app", object())           # 界面装配的入场券
    ctx = PluginContext(name="builtin_ui", container=container, app=app)
    try:
        builtin_ui(ctx)
        yield SimpleNamespace(
            container=container,
            app=app,
            ctx=ctx,
            calls=ui_stubs,
            init=hooks_map["init"][0],
            loop=hooks_map["loop"][0],
        )
    finally:
        for name, hooks in saved.items():
            hooks_map[name][:] = hooks


def test_loop_hook_shows_the_window_by_default(plugin: SimpleNamespace) -> None:
    plugin.init()
    plugin.loop(object())
    assert plugin.calls == ["setup", "show"]


def test_loop_hook_skips_the_window_when_headless(
        plugin: SimpleNamespace) -> None:
    plugin.container.set(HEADLESS_KEY, True)
    plugin.init()
    plugin.loop(object())
    # 装配照旧（init 照跑），只有显示被跳过。
    assert plugin.calls == ["setup"]


def test_the_loop_hook_skips_the_window_in_a_test_run(
        plugin: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest 的用例标记等于 headless：装配照旧，只是不 show。"""
    monkeypatch.delenv(HEADLESS_ENV)          # 别让夹具的「照常显示」掺和
    monkeypatch.setenv(PYTEST_ENV, "tests/x.py::t (call)")
    plugin.init()
    plugin.loop(object())
    assert plugin.calls == ["setup"]


def test_the_environment_beats_the_container_flag(
        plugin: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """命令行没要 headless（容器里写着 False），环境说要 —— 环境赢。"""
    plugin.container.set(HEADLESS_KEY, False)
    monkeypatch.setenv(HEADLESS_ENV, "1")

    plugin.init()
    plugin.loop(object())

    assert plugin.calls == ["setup"]


def test_window_hidden_falls_back_to_the_process_argv(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """容器里没人写过这个键时（宿主自己调 hook），看 argv。"""
    from albuswall.plugins import builtin_ui as module

    monkeypatch.setattr(module, "is_headless", lambda argv=None: True)
    assert module.window_hidden(Container()) is True


def test_container_flag_wins_over_the_process_argv(
        monkeypatch: pytest.MonkeyPatch) -> None:
    from albuswall.plugins import builtin_ui as module

    monkeypatch.setattr(module, "is_headless", lambda argv=None: True)
    container = Container()
    container.set(HEADLESS_KEY, False)
    assert module.window_hidden(container) is False


# ---------------------------------------------------------------------------
# 插件：登记的是主循环的**选项**，不是「往容器里注册」
# ---------------------------------------------------------------------------
def test_the_plugin_offers_an_option_instead_of_touching_the_container(
        plugin: SimpleNamespace) -> None:
    """``builtin_ui`` 只往选项注册表放一个 ``builtin`` 候选。

    谁被选中由宿主按 ``[plugin] main_loop`` 决定：这里既没有把主循环写进容器，
    也没有把 core 的 ``headless`` 挤掉（老的 provide_slot 是靠 priority 挤的）。
    """
    options = plugin.app.options

    assert options.names("main_loop") == ("headless", "builtin")
    assert options.default_of("main_loop") == "headless"
    assert options.resolved("main_loop") is None          # 宿主还没选
    assert "main_loop" not in plugin.container            # 容器也还没被写


def test_the_option_source_is_the_plugin_name(plugin: SimpleNamespace) -> None:
    """来源由 ``ctx.provide_option`` 自己记（``plugin:builtin_ui``）：插件不写字符串。"""
    from albuswall.plugins import builtin_ui as module

    assert not hasattr(module, "SOURCE")            # 手写的那个常量已经消失
    # 来源正是插件名 —— 按它就能把这条候选撤掉（setup 失败路径就是这么做的）
    assert plugin.app.options.revoke_source("plugin:builtin_ui") == 1
    assert plugin.app.options.names("main_loop") == ("headless",)


def test_the_hooks_are_ledgered_at_the_head(ui_stubs: list[str]) -> None:
    """``init`` / ``loop`` 插到表头，并且记在回滚账本上（不再直接改 ``hooks_map``）。"""
    from albuswall.core.application import CoreApplication
    from albuswall.core.plugins import PluginContext
    from albuswall.core.registry import hooks_map
    from albuswall.plugins.builtin_ui import builtin_ui

    saved = {name: list(hooks_map[name]) for name in HOOK_NAMES}
    app = CoreApplication()
    ctx = PluginContext(name="builtin_ui", container=app.container, app=app)
    try:
        builtin_ui(ctx)

        # 插队：新登记的这一条排在表头（表里原有的都退到它后面）
        assert hooks_map["init"][0] not in saved["init"]
        assert hooks_map["loop"][0] not in saved["loop"]
        added = {name: hooks_map[name][0] for name in HOOK_NAMES}

        ctx._rollback()                            # setup 失败时管理器走的就是这一步

        assert hooks_map["init"] == saved["init"]  # 连原来的顺序都回来了
        assert hooks_map["loop"] == saved["loop"]
        assert all(added[name] not in hooks_map[name] for name in HOOK_NAMES)
    finally:
        for name, hooks in saved.items():
            hooks_map[name][:] = hooks


@pytest.fixture
def ui_implementation() -> Iterator[Callable[[str], None]]:
    """声明 ``[ui] ui`` 这一行，并交出一个「把它写成某个值」的开关。"""
    from albuswall.configue import (
        ConfigItem,
        DefaultNamespace,
        register_file,
        register_item,
        set_value,
    )
    from albuswall.configue.bootstrap import UI_FILE

    register_file(DefaultNamespace, UI_FILE)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("ui", "ui"), file=UI_FILE, annotation=str,
                   default="builtin"),
    )

    def write(value: str) -> None:
        set_value(DefaultNamespace, UI_FILE, ("ui", "ui"), value)

    yield write


def test_ui_switch_off_keeps_qt_out_of_the_process(
        ui_implementation: Callable[[str], None],
        ui_stubs: list[str]) -> None:
    """``[ui] ui`` 不是 ``builtin`` → 插件整个 stand down：不 import Qt、不登记选项。

    这是``[ui] ui`` 与 ``[plugin] main_loop`` 的分工：前者管「Qt 进不进进程」
    （插件自己读），后者管「主循环用哪个选项」（宿主读）。
    """
    from albuswall.core.application import CoreApplication
    from albuswall.core.plugins import PluginContext
    from albuswall.core.registry import hooks_map
    from albuswall.plugins.builtin_ui import builtin_ui

    ui_implementation("headless")
    saved = {name: list(hooks_map[name]) for name in HOOK_NAMES}
    app = CoreApplication()
    ctx = PluginContext(name="builtin_ui", container=app.container, app=app)
    try:
        builtin_ui(ctx)
        assert app.options.names("main_loop") == ("headless",)
        assert app.container.get("ui_app") is None
        assert hooks_map["init"] == saved["init"]
        assert hooks_map["loop"] == saved["loop"]
    finally:
        for name, hooks in saved.items():
            hooks_map[name][:] = hooks
