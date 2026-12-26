# conftest: the two test dimensions (orthogonal) and the default selection.

"""Dimension one, *scope*, is decided by whether the command line names a subpackage
directory; dimension two, *layer*, by ``-m``:

============================  ====================================  =========================
                              project level (``tests/`` top)        subpackage level (``tests/<pkg>/``)
============================  ====================================  =========================
no ``-m`` (default)           only the project's own bootstrap       that subpackage's bootstrap
``-m bootstrap``              project + subpackages' bootstrap       that subpackage's bootstrap
``-m full``                   project + subpackages, everything      that subpackage, everything
named file / node             exactly what was named                 exactly what was named
============================  ====================================  =========================

So:

- ``pytest``                             → project smoke (collects ``tests/`` top level only)
- ``pytest -m bootstrap``                → whole-project smoke: subpackage bootstraps included
- ``pytest tests/test_configue``         → one subpackage: its bootstrap layer
- ``pytest tests/test_configue -m full`` → that subpackage, everything

A "subpackage test directory" is a directory under ``tests/`` that has an
``__init__.py`` (``tests/test_configue``); any other directory is project level.

Third dimension: *window tests* (``pytest.mark.headless``)
==========================================================

有些用例**真的把窗口显示出来**（``show()`` / ``activateWindow()`` / 对可见控件投递真实
按键或鼠标 / 抓像素），它们对显示后端敏感，跑起来也慢 —— 无显示器时焦点、命中测试
本来就会失真。这类用例统一打 ``pytest.mark.headless``，**默认跳过**（报成 ``skipped``，
不是静默丢掉）。

想跑它们，三选一：

- ``pytest -m headless``              → 只跑窗口用例（最常用）；
- ``pytest tests/test_ui/window``     → 整窗端到端那一桶（真 ``Window()`` + 主题 + 抓图）；
- ``pytest --gui-tests <其余选择>``   → 照常选，但把窗口用例一起跑；
- 或者直接把要跑的**文件 / 节点**写在命令行上（点了名就是要跑）。

``ALBUSWALL_HEADLESS=0``（``false`` / ``no`` / ``off`` 同义）也是"我要真窗口"的开关，
与 :func:`albuswall.entry.entrypoint.headless_from_env` 同一套语义。

跑窗口用例 ≠ 往你的桌面上摆窗口
==============================

这两件事在这里**刻意分开**：

* **测试会话一律跑离屏后端**（:func:`enforce_test_platform`）—— 唯一例外是显式
  ``ALBUSWALL_HEADLESS=0``（那个开关说的就是"我要真窗口"，那就尊重环境里的
  ``QT_QPA_PLATFORM``）；
* 于是 ``--gui-tests`` / ``-m headless`` / 点名文件只是"**执行**这些用例"：它们照样
  ``show()`` / ``grab()`` / 投递真实事件，只是绘制目标在离屏后端 —— 屏幕上不会冒
  窗口，也不会抢焦点。

为什么要**覆盖**而不是 ``setdefault``
------------------------------------

桌面会话里 ``QT_QPA_PLATFORM`` 往往已经被导出了（本机是 ``wayland;xcb``，那是给
**应用本身**用的）。``setdefault`` 在那种环境下一个字都不改，于是每个 ``show()``
都真的在桌面上开一个窗口：一次全量跑就是几十个窗口轮番闪现、抢焦点；而且合成器的
异步 resize 会让"我自己写进去的尺寸"被改掉，几何断言于是时而失败（本机上
``show()`` 之后行宽从 800 变成 1218 就是这一类）。离屏后端没有合成器，几何就是
用例写进去的那个。

要看真窗口（排错 / 截图）：``ALBUSWALL_HEADLESS=0 pytest -m headless``。

只做界面数据结构（entries / model / rows / kinds）的用例**不带**这个标记：它们不需要
显示后端，离屏 Qt 就够。目录上因此有个约定：``tests/test_ui/window/`` 放"真窗口端到端"
那一类，其余目录里的窗口用例就地打标记（列表见 ``pyproject.toml`` 的 markers 注释）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent
TESTS_ROOT = REPO_ROOT / "tests"
#: src 布局：包本体在 ``src/albuswall``，所以测试的 import 根是 ``src`` 而不是仓库根。
SRC_ROOT = REPO_ROOT / "src"


def _ensure_repo_root_on_path() -> None:
    """Make ``import albuswall.configue`` work from any cwd."""
    root = str(SRC_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


_ensure_repo_root_on_path()


# ---------------------------------------------------------------------------
# 测试会话的 Qt 平台插件：一律离屏（见模块文档的"跑窗口用例 ≠ 往桌面上摆窗口"）
# ---------------------------------------------------------------------------
#: 测试会话使用的平台插件（不是 ``QT_QPA_PLATFORM`` 的默认值，是本文件的**决定**）。
OFFSCREEN_PLATFORM = "offscreen"

#: "我要真窗口"的环境变量与它的否定写法（与 ``entrypoint.headless_from_env`` 同一套）。
HEADLESS_ENV = "ALBUSWALL_HEADLESS"
_FALSEY = frozenset({"0", "false", "no", "off"})


def _test_platform(environ=None) -> str:
    """测试会话该把 ``QT_QPA_PLATFORM`` 设成什么；``""`` = **不动**环境里的值。

    * 默认 :data:`OFFSCREEN_PLATFORM`：屏幕上不冒窗口、不抢焦点，几何也没人改；
    * ``ALBUSWALL_HEADLESS`` 是 ``0`` / ``false`` / ``no`` / ``off`` → 返回空串，
      即"用户明确要真窗口"：环境里那个 ``QT_QPA_PLATFORM``（``wayland;xcb`` 之类）
      原样留着，窗口用例就真的显示在屏幕上（排错 / 抓图时用）。
    """
    env = os.environ if environ is None else environ
    if str(env.get(HEADLESS_ENV, "")).strip().lower() in _FALSEY:
        return ""
    return OFFSCREEN_PLATFORM


def enforce_test_platform() -> str:
    """把测试会话的平台插件定下来（在**第一个** ``QApplication`` 之前调）。

    ``QApplication`` 一旦建好，平台插件就改不了了 —— 所以这里在 conftest 的
    import 期就跑一次；:func:`pytest_configure` 再跑一次兜底（有的入口先建配置
    对象再 import conftest，见 ``tests/test_ui/conftest.py`` 的同一条说明）。

    Returns:
        实际生效的平台名；``""`` = 按环境里的 ``QT_QPA_PLATFORM`` 走（且此时
        那个变量**没有**被本函数碰过）。
    """
    platform = _test_platform()
    if platform:
        os.environ["QT_QPA_PLATFORM"] = platform
    return platform


enforce_test_platform()


def pytest_configure(config: pytest.Config) -> None:
    """兜底再定一次平台插件（幂等；只写同一个 ``QT_QPA_PLATFORM``）。"""
    enforce_test_platform()


def pytest_report_header(config: pytest.Config) -> str:
    """报告头写一行"窗口画在哪儿"：免得有人奇怪窗口用例为什么不出现。

    这条也顺手证明覆盖真的发生了 —— 环境里 ``wayland;xcb`` 被换成了 ``offscreen``。
    """
    platform = os.environ.get("QT_QPA_PLATFORM", "")
    if platform == OFFSCREEN_PLATFORM:
        return (f"qt platform: {platform} (window tests draw offscreen; "
                f"{HEADLESS_ENV}=0 puts them on your screen)")
    return f"qt platform: {platform or '(Qt default)'}"


def _args(config) -> list[str]:
    """Non-option command-line arguments (paths / node ids)."""
    return [arg for arg in config.invocation_params.args if arg and not arg.startswith("-")]


def _named_items(config) -> bool:
    """Whether the command line names a specific test file / node."""
    return any("::" in arg or arg.endswith(".py") for arg in _args(config))


def _project_scope(config) -> bool:
    """Whether the command line points at the project only (no subpackage dir)."""
    for arg in _args(config):
        if "::" in arg or arg.endswith(".py"):
            continue
        path = Path(arg).resolve()
        if path != TESTS_ROOT and TESTS_ROOT in path.parents:
            return False                     # a subdirectory of tests/ was named
    return True


def _subpackage_dir(item) -> Path | None:
    """The test's subpackage directory (``tests/<pkg>``); None for project level."""
    path = Path(getattr(item, "path", None) or item.fspath)
    try:
        rel = path.relative_to(TESTS_ROOT)
    except ValueError:
        return None
    if len(rel.parts) < 2:                   # tests/xxx.py: project level
        return None
    candidate = TESTS_ROOT / rel.parts[0]
    return candidate if (candidate / "__init__.py").exists() else None


def pytest_addoption(parser) -> None:
    """新增 ``--gui-tests``：照常选择，但把打了 ``headless`` 的窗口用例也跑起来。

    它只管"**执行**这些用例"，不管"窗口摆在哪"：测试会话仍然跑离屏后端
    （见 :func:`enforce_test_platform`），所以屏幕上不会突然冒出几十个窗口。
    要真的显示窗口：``ALBUSWALL_HEADLESS=0``。
    """
    parser.addoption(
        "--gui-tests",
        action="store_true",
        default=False,
        dest="gui_tests",
        help="also run the tests marked `headless` (they create real windows, "
             "rendered offscreen unless ALBUSWALL_HEADLESS=0)",
    )


def _named_paths(config) -> list[str]:
    """用户点名的测试路径（``pytest tests/test_ui`` / 一个文件 / 一个节点 id）。

    "裸跑"不算点名：那时 pytest 把 ``testpaths`` 填进 ``config.args``，看起来像一条
    路径，其实是默认值。``invocation_params.args`` 不能用 —— 选项的**值**（例如
    ``-m "bootstrap or full"`` 里那串）也在里面。
    """
    named = [str(arg) for arg in config.args]
    defaults = [str(path) for path in (config.getini("testpaths") or ())]
    try:
        if [Path(arg).resolve() for arg in named] == [
                Path(path).resolve() for path in defaults]:
            return []
    except (OSError, ValueError):
        if named == defaults:
            return []
    return named


def _selects_marked(expression: str, word: str = "headless") -> bool:
    """``-m`` / ``-k`` 的表达式是不是**正面**选中了 ``word``（``not word`` 不算）。

    ``-m "not headless"`` 是"别跑它们"，与默认行为一致，不能被当成"我要跑"。表达式
    只按空格 / 括号切词、记一个 ``not`` 前缀，够用且不引 eval。
    """
    negated = False
    for token in expression.replace("(", " ").replace(")", " ").split():
        if token == "not":
            negated = True
            continue
        if token == word:
            if not negated:
                return True
        negated = False
    return False


def _wants_window_tests(config) -> bool:
    """这一跑要不要执行窗口用例（``pytest.mark.headless``）。

    四种"我想要"：点了名（文件 / 目录 / 节点）、``-m`` / ``-k`` 正面提到 headless、
    ``--gui-tests``、``ALBUSWALL_HEADLESS`` 显式否定。其余一律跳过。
    """
    if _named_paths(config):
        return True                          # 点了名就是要跑（含 tests/test_ui/window）
    if config.getoption("gui_tests", False):
        return True
    for option in ("markexpr", "keyword"):
        if _selects_marked(str(config.getoption(option, "") or "")):
            return True
    if _test_platform() == "":
        return True                          # ALBUSWALL_HEADLESS=0：要真窗口
    return False


def pytest_runtest_setup(item):
    """窗口用例默认跳过（报告的 ``skipped`` 里写明怎么开）。

    放在 ``setup`` 阶段而不是收集期：用例仍然会出现在报告里（一行 ``s``），比"悄悄
    少了一批"好排查；而且此时夹具一个都还没建，跳过是免费的。
    """
    if item.get_closest_marker("headless") is None:
        return
    if _wants_window_tests(item.config):
        return
    pytest.skip(
        "窗口用例（pytest.mark.headless）：默认跳过；跑它用 "
        "`pytest -m headless`、`--gui-tests` 或直接点名 tests/test_ui/window",
    )


def pytest_collection_modifyitems(config, items):
    """Trim by scope x layer: keep only the ``bootstrap`` layer of the given scope."""
    if config.getoption("markexpr", "") or config.getoption("keyword", ""):
        return                               # -m / -k is the user's own choice
    if _named_items(config):
        return                               # named: run exactly that

    with_subpackages = not _project_scope(config)
    kept = [
        item
        for item in items
        if "bootstrap" in item.keywords
        and (with_subpackages or _subpackage_dir(item) is None)
    ]
    deselected = [item for item in items if item not in kept]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = kept
