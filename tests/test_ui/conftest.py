# conftest: fixtures shared by the UI tests.

"""UI 测试的两条前提：跑得起来（离屏 Qt）+ 不污染别的用例。

离屏 Qt
=======

widget 用例要造 ``QWidget``，就必须有 ``QApplication``，而它能起来的前提是
平台插件在**第一个 QApplication 之前**就定好。会话里只造一个 ``QApplication``
—— Qt 断言「一个进程只能有一个应用对象」。

平台插件由**根目录** ``conftest.py`` 定（:func:`enforce_test_platform`）：测试
会话一律离屏，`ALBUSWALL_HEADLESS=0` 时才让窗口真的上屏。这里那两行
``setdefault`` 只是兜底（万一本 conftest 被单独加载，根 conftest 没跑过），
不要在这里另立一条规则 —— 两处各说一套，就会出现"跑了 `--gui-tests` 桌面上
噼里啪啦开窗口"那种事。

不在收集期 import ``albuswall.ui``
==================================

``albuswall.ui`` 的 import 会顺带跑一遍 presenter 包的 ``@configclass``
声明，而 ``tests/conftest.py`` 在**每个**用例前都会 ``DefaultNamespace.
clear()``。收集期就先 import 的话，此后清空过的声明表不会再被补回来，别的
用例（例如 ``tests/test_bootstrap.py`` 的启动流程）读配置时会拿不到行。
所以本目录**只在用例内** import 界面包（见 ``tests/test_headless.py`` 里
同一约定的说明）。
"""

from __future__ import annotations

import os

import pytest

#: 兜底的平台插件（真正的判定在根 conftest 的 :func:`enforce_test_platform`）。
_OFFSCREEN = "offscreen"

os.environ.setdefault("QT_QPA_PLATFORM", _OFFSCREEN)


def pytest_configure(config: pytest.Config) -> None:
    """再兜一层：万一本 conftest 先被加载（根 conftest 还没跑）。"""
    os.environ.setdefault("QT_QPA_PLATFORM", _OFFSCREEN)


#: 会话级 QApplication 的强引用（局部变量会被回收，Qt 应用对象不能回收）。
_APP: object | None = None


@pytest.fixture(autouse=True)
def clean_i18n_state():
    """``i18n_keys`` 的"当前语言"是**进程状态**（同 ``DefaultNamespace``）。

    一个用例切了语言（或直接 ``i18n_keys.set_language``），下一个用例的名词就会
    跟着变 —— 中文段标题出现在断言英文的用例里。前后各复位一次。
    """
    from albuswall.ui import i18n_keys

    i18n_keys.set_language("")
    i18n_keys.clear_cache()
    yield
    i18n_keys.set_language("")
    i18n_keys.clear_cache()


@pytest.fixture(scope="session")
def qapp():
    """整个 UI 测试会话共用的一个（离屏）``QApplication``。"""
    global _APP
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP = app
    return app


# 窗口用例：``pytest.mark.headless``
# =================================
#
# "要一个真的在屏幕上的窗口"是用例自己的事（见下面的 ``ensure_visible``），而这种
# 用例**默认跳过**：判定与开关都在根目录 ``conftest.py``（第三个维度）——
# ``-m headless`` / ``--gui-tests`` / 点名文件或目录才跑。``tests/test_ui/window/``
# 是"整窗端到端"那一桶，``setting/`` 与 ``widgets/delegate/`` 里只造控件而不显示的
# 用例不带标记。

#: 需要**可见**窗口的用例（快捷键投递、焦点、命中测试）用这个夹具。
#:
#: 界面层在测试环境里不 show 自己（``builtin_ui`` 的显示门认
#: ``PYTEST_CURRENT_TEST`` / ``ALBUSWALL_HEADLESS``，见
#: :func:`albuswall.entry.entrypoint.headless_from_env`），所以"我要一个真的在屏幕上
#: 的窗口"是用例自己的事。这里只补齐、不重复 ``show()``：重复显示会再触发一次
#: map / 激活事件，计时类用例（chord 超时）会因此变脆。
@pytest.fixture
def ensure_visible(qapp):
    """``ensure_visible(widget)``：没显示就 ``show()`` 一次，已显示就不动。"""
    def _ensure_visible(widget):
        if not widget.isVisible():
            widget.show()
        qapp.processEvents()
        return widget

    return _ensure_visible
