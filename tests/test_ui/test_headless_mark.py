# test_headless_mark: 窗口用例的"默认跳过"策略本身（不造窗口）。

"""``pytest.mark.headless`` 是**第三个测试维度**（见根目录 ``conftest.py``）：会真的把
窗口显示出来的用例默认跳过，只在"用户明说要跑"的时候执行。

这里钉的是**判定**、**归属**、**平台**三件事：

1. 判定（:func:`_wants_window_tests`）认四种"我想要"：点名（文件 / 目录 / 节点）、
   ``-m`` / ``-k`` 正面提到 headless、``--gui-tests``、``ALBUSWALL_HEADLESS`` 显式否定；
   并且 ``-m "not headless"`` **不**算"我想要"；
2. 归属：``tests/test_ui/window/`` 里的每个用例模块都带这个标记（整桶都是真窗口端到端），
   否则那一桶会在默认运行里被意外执行；
3. 平台（:func:`_test_platform` / :func:`enforce_test_platform`）：**跑窗口用例不等于
   往开发者桌面上摆窗口** —— 会话一律离屏，``ALBUSWALL_HEADLESS=0`` 才让窗口上屏。
   这一条是回归钉：本机 ``QT_QPA_PLATFORM`` 常年导成 ``wayland;xcb``，
   ``setdefault`` 那种写法一个字都不改，于是跑一次全量就在桌面上开几十个窗口、
   顺带把几何断言踩挂。

本模块自己不造任何控件（纯文本 + 纯函数 + 一个 ``platformName()`` 询问），所以
**不带** ``headless`` 标记。
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

TESTS_ROOT = Path(__file__).resolve().parents[1]
WINDOW_DIR = Path(__file__).resolve().parent / "window"


def _conftest():
    """仓库根那个 conftest（三个维度都在里面）：按路径加载，不走 import 名字。"""
    path = TESTS_ROOT.parent / "conftest.py"
    spec = importlib.util.spec_from_file_location("_root_conftest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(*, args=("tests",), marks="", keyword="", gui=False):
    """冒充 ``pytest.Config``：只回答策略读到的那三样东西。"""
    options = {"markexpr": marks, "keyword": keyword, "gui_tests": gui}

    def getoption(name, default=None):
        return options.get(name, default)

    return SimpleNamespace(
        args=list(args),
        getini=lambda name: ["tests"] if name == "testpaths" else [],
        getoption=getoption,
    )


# ===========================================================================
# 判定：这一跑要不要执行窗口用例
# ===========================================================================
def test_a_bare_run_does_not_want_window_tests(monkeypatch):
    """``pytest`` / ``pytest -m bootstrap``：``config.args`` 只是 ``testpaths``，不算点名。

    这几条判定用例**不吃环境里的开关**：``ALBUSWALL_HEADLESS=0`` 是"我要真窗口"的
    正常用法，它不该让策略用例变成红的（``env`` 由用例自己给）。
    """
    monkeypatch.delenv("ALBUSWALL_HEADLESS", raising=False)
    conftest = _conftest()

    assert conftest._wants_window_tests(_config()) is False
    assert conftest._wants_window_tests(_config(marks="bootstrap or full")) is False


def test_naming_a_path_asks_for_window_tests():
    """点名 = 我要跑（``pytest tests/test_ui/window`` / 一个文件 / 一个节点 id）。"""
    conftest = _conftest()

    assert conftest._wants_window_tests(_config(args=["tests/test_ui/window"]))
    assert conftest._wants_window_tests(
        _config(args=["tests/test_ui/window/test_settings_render.py"]))
    assert conftest._wants_window_tests(
        _config(args=["tests/test_ui/test_detail_keys.py::test_x"]))


def test_the_marker_expression_can_select_them():
    conftest = _conftest()

    assert conftest._wants_window_tests(_config(marks="headless")) is True
    assert conftest._wants_window_tests(_config(marks="full and headless")) is True
    assert conftest._wants_window_tests(_config(keyword="headless")) is True


def test_the_negative_marker_expression_stays_a_negative(monkeypatch):
    """``-m "not headless"`` 是"别跑它们"，不能被当成"我要跑"。"""
    monkeypatch.delenv("ALBUSWALL_HEADLESS", raising=False)
    conftest = _conftest()

    assert conftest._wants_window_tests(
        _config(marks="bootstrap and not headless")) is False
    assert conftest._wants_window_tests(
        _config(marks="full and not (headless)")) is False
    assert conftest._selects_marked("headless and not a.b") is True


def test_gui_tests_option_and_the_env_switch_ask_for_them(monkeypatch):
    conftest = _conftest()

    assert conftest._wants_window_tests(_config(gui=True)) is True

    monkeypatch.setenv("ALBUSWALL_HEADLESS", "0")
    assert conftest._wants_window_tests(_config()) is True

    monkeypatch.setenv("ALBUSWALL_HEADLESS", "off")
    assert conftest._wants_window_tests(_config()) is True

    monkeypatch.setenv("ALBUSWALL_HEADLESS", "1")
    assert conftest._wants_window_tests(_config()) is False


# ===========================================================================
# 平台：窗口用例跑在离屏后端，不往桌面上摆窗口
# ===========================================================================
def test_the_session_platform_is_offscreen_by_default():
    """不管环境里导了什么 ``QT_QPA_PLATFORM``，测试会话都用离屏后端。"""
    conftest = _conftest()

    assert conftest.OFFSCREEN_PLATFORM == "offscreen"
    assert conftest._test_platform({}) == "offscreen"
    # 桌面会话里那个值是给**应用本身**用的，不能拿来跑测试
    assert conftest._test_platform({"QT_QPA_PLATFORM": "wayland;xcb"}) == "offscreen"
    assert conftest._test_platform({"ALBUSWALL_HEADLESS": "1"}) == "offscreen"


def test_an_explicit_real_window_request_keeps_the_ambient_platform():
    """``ALBUSWALL_HEADLESS=0``（false / no / off）：要真窗口，别动环境里的值。"""
    conftest = _conftest()

    for value in ("0", "false", "NO", "Off", " off "):
        assert conftest._test_platform({"ALBUSWALL_HEADLESS": value}) == "", value


def test_enforce_overrides_an_exported_platform(monkeypatch):
    """兜底必须在**第一个 QApplication 之前**把变量覆盖掉（这里验覆盖本身）。"""
    conftest = _conftest()
    monkeypatch.delenv("ALBUSWALL_HEADLESS", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland;xcb")

    assert conftest.enforce_test_platform() == "offscreen"
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"


def test_enforce_leaves_the_platform_alone_when_a_real_window_is_wanted(monkeypatch):
    conftest = _conftest()
    monkeypatch.setenv("ALBUSWALL_HEADLESS", "0")
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland;xcb")

    assert conftest.enforce_test_platform() == ""
    assert os.environ["QT_QPA_PLATFORM"] == "wayland;xcb"


def test_this_session_really_runs_on_the_offscreen_platform(qapp):
    """活会话的回归钉：``--gui-tests`` 也不能把窗口开到桌面上。

    ``platformName()`` 是唯一能在构建期之后问到的事实 —— 它一旦不是
    ``offscreen``，说明 ``QT_QPA_PLATFORM`` 被环境值抢先了（现象：桌面上噼里啪啦
    开窗口、几何断言随机失败）。
    """
    if os.environ.get("ALBUSWALL_HEADLESS", "").strip().lower() in {
            "0", "false", "no", "off"}:
        pytest.skip("ALBUSWALL_HEADLESS=0：这一跑就是要真窗口")
    assert qapp.platformName() == "offscreen"


# ===========================================================================
# 归属：整窗端到端那一桶都带标记
# ===========================================================================
def test_every_module_in_the_window_bucket_carries_the_marker():
    """``tests/test_ui/window/`` 是"真窗口"这一桶：漏一个就会被默认跑掉。"""
    modules = sorted(WINDOW_DIR.glob("test_*.py"))

    assert modules, "window/ 里应该有整窗端到端用例"
    missing = [
        path.name for path in modules
        if "pytest.mark.headless" not in path.read_text(encoding="utf-8")
    ]
    assert missing == []


def test_the_marker_is_registered():
    """没登记的标记会让 pytest 报 ``PytestUnknownMarkWarning``（还跑得下去，所以更该钉）。"""
    import tomllib

    config = tomllib.loads((TESTS_ROOT.parent / "pyproject.toml").read_text(
        encoding="utf-8"))
    markers = config["tool"]["pytest"]["ini_options"]["markers"]

    assert any(marker.startswith("headless:") for marker in markers)
