# test_navigation_dispatch: 调度器（按键 → 上下文动作）的解析顺序与让渡规则。

"""``ui/keymap/dispatch.py`` 把按键按「焦点 → 祖先链上的上下文」分发。

本模块逐条押模块文档里的规则：

1. 命中动作并消费；处理函数返回假值 = 不消费（继续冒泡）；
2. 导航键必须 ``claim_navigation``（否则焦点链 / 控件优先）；
3. 文本 / 编辑控件拿到焦点时**让渡一切**（打字、Esc 阶梯、IME 归控件）；
4. 模式覆盖表生效（当前模式由 ``navigation_mode`` 提供）；
5. 模态上下文（``absorb``）没绑的键不往底层交代；
6. 焦点为空时兜底到当前浮层页；
7. auto-repeat / 合成事件 / 重复派发不重复触发。

这里用**最小 widget 树 + 手写上下文**，不依赖真实页面；真实页面的接线在
``test_navigation_entries.py`` 里断言。
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QLineEdit, QWidget

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


def keymap():
    """延迟 import：不在收集期碰 ``albuswall.ui``。"""
    from albuswall.ui import keymap as module

    return module


def _context(name: str, actions: dict[str, tuple[Any, ...]],
             *, modes: dict[str, dict[str, tuple[Any, ...]]] | None = None,
             absorb: bool = False):
    """``actions`` 是 ``id -> (keys, handler[, claim])`` 的简写。"""
    module = keymap()
    nav = module.action
    table = module.table

    def build(entries):
        out = []
        for action_id, spec in entries.items():
            keys, handler = spec[0], spec[1]
            claim = bool(spec[2]) if len(spec) > 2 else False
            out.append(nav(action_id, keys, handler=handler,
                           claim_navigation=claim))
        return table(*out)

    return module.context(
        name,
        baseline=build(actions),
        modes={mode: build(entries) for mode, entries in (modes or {}).items()},
        absorb=absorb,
    )


class Page(QWidget):
    """最小页面：自带导航上下文 + 模式。"""

    def __init__(self, parent: QWidget | None = None, **kwargs) -> None:
        super().__init__(parent)
        self.calls: list[str] = []
        self.mode = kwargs.pop("mode", None)
        self.ctx = kwargs.pop("ctx")
        self.navigation_context = lambda: self.ctx  # type: ignore[method-assign]

    @property
    def navigation_mode(self) -> str | None:
        return self.mode


def _window(qapp):
    """一个顶层窗口 + 两个页面（一个普通页、一个弹层面板）。

    不主动设焦点：调度器只在「接收者 == 焦点控件」时处理那一遍，焦点为空
    时测试直接投事件即可命中（与真实使用中「焦点在页面里」等价）。
    """
    window = QWidget()
    window.show()
    qapp.processEvents()
    focused = qapp.focusWidget()
    if focused is not None:
        focused.clearFocus()

    page = Page(window, ctx=_context("page", {
        "page.next": (("J",), lambda: True),
        "page.prev": (("K",), lambda: True),
        "page.enter": (("Enter",), lambda: True),
        "page.falsy": (("F",), lambda: False),            # 假值 = 不消费
    }))

    modal = Page(window, ctx=_context("modal", {
        "modal.close": (("Esc",), lambda: True, True),
    }, absorb=True))

    return window, page, modal


def _dispatcher(qapp, window):
    module = keymap()
    dispatcher = module.NavigationDispatcher(
        qapp, owner=window, allow_synthetic=True)
    dispatcher.install()
    return dispatcher


def _press(dispatcher, target: QWidget, key: Qt.Key,
           modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
           *, text: str = "", auto_repeat: bool = False) -> bool:
    consumed = dispatcher.eventFilter(
        target,
        QKeyEvent(QEvent.Type.KeyPress, int(key), modifiers, text, auto_repeat),
    )
    dispatcher.eventFilter(
        target, QKeyEvent(QEvent.Type.KeyRelease, int(key), modifiers))
    return consumed


def test_matching_action_is_consumed(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("next") or True),
        })
        assert _press(dispatcher, page, Qt.Key.Key_J, text="j") is True
        assert calls == ["next"]
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_unbound_key_is_left_to_the_widget(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        assert _press(dispatcher, page, Qt.Key.Key_Z, text="z") is False
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_falsy_handler_does_not_consume(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        assert _press(dispatcher, page, Qt.Key.Key_F, text="f") is False
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_navigation_key_requires_explicit_claim(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        page.ctx = _context("page", {
            "page.left": (("Left",), lambda: True),   # 绑定但不认领
        })
        assert _press(dispatcher, page, Qt.Key.Key_Left) is False
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_claimed_navigation_key_is_consumed(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        page.ctx = _context("page", {
            "page.left": (("Left",), lambda: True, True),
        })
        assert _press(dispatcher, page, Qt.Key.Key_Left) is True
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_editing_widget_yields_everything(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("next") or True),
            "page.enter": (("Enter",), lambda: calls.append("enter") or True),
        })
        edit = QLineEdit(page)
        edit.show()
        edit.setFocus()
        qapp.processEvents()
        assert _press(dispatcher, edit, Qt.Key.Key_J, text="j") is False
        assert _press(dispatcher, edit, Qt.Key.Key_Return, text="") is False
        assert calls == []
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_mode_overlay_wins(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context(
            "page",
            {"page.album": (("A",), lambda: calls.append("album") or True)},
            modes={"edit": {
                "page.edit.adjust": (("A",), lambda: calls.append("adjust") or True),
            }},
        )
        page.mode = "browse"
        assert _press(dispatcher, page, Qt.Key.Key_A, text="a") is True
        assert calls == ["album"]

        page.mode = "edit"
        assert _press(dispatcher, page, Qt.Key.Key_A, text="a") is True
        assert calls == ["album", "adjust"]
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_modal_context_absorbs_unbound_keys(qapp):
    window, page, modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("page") or True),
        })
        # 焦点在模态面板（它是 page 的子控件）：J 不被它绑，也不该穿透到 page
        assert _press(dispatcher, modal, Qt.Key.Key_J, text="j") is False
        assert calls == []
        # 它自己绑的 Esc 生效
        assert _press(dispatcher, modal, Qt.Key.Key_Escape) is True
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_non_modal_context_falls_through_to_outer(qapp):
    window, page, modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("page") or True),
        })
        inner = Page(page, ctx=_context("inner", {}))  # 不吸收、不绑 J
        assert _press(dispatcher, inner, Qt.Key.Key_J, text="j") is True
        assert calls == ["page"]
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_duplicate_press_is_ignored_until_release(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("next") or True),
        })
        press = QEvent.Type.KeyPress
        event = QKeyEvent(press, int(Qt.Key.Key_J),
                          Qt.KeyboardModifier.NoModifier, "j")
        assert dispatcher.eventFilter(page, event) is True
        # 同一次按下的重复投递（还没有 KeyRelease）：吞掉但不重复触发
        duplicate = dispatcher.eventFilter(
            page,
            QKeyEvent(press, int(Qt.Key.Key_J),
                      Qt.KeyboardModifier.NoModifier, "j"))
        assert duplicate is True
        assert calls == ["next"]
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_auto_repeat_is_ignored(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("next") or True),
        })
        assert _press(
            dispatcher, page, Qt.Key.Key_J, text="j", auto_repeat=True) is False
        assert calls == []
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_focus_empty_falls_back_to_overlay_page(qapp):
    """焦点被取消 / 焦点丢失时，按键按「当前浮层页」的上下文解析。

    ``watched`` 传应用对象 = 没有接收控件 → 走兜底链。
    """

    class FakeWindow(QWidget):
        """只带 ``overlay`` 的最小窗口（真实 Window 太重）。"""

        def __init__(self, page: QWidget) -> None:
            super().__init__()
            self._page = page
            page.setParent(self)

            class Overlay:
                def __init__(self, page: QWidget) -> None:
                    self._page = page

                def is_blank(self) -> bool:
                    return False

                def currentWidget(self) -> QWidget:
                    return self._page

            self.overlay = Overlay(page)

    calls = []
    page = Page(None, ctx=_context("page", {
        "page.next": (("J",), lambda: calls.append("next") or True),
    }))
    window = FakeWindow(page)
    window.show()
    qapp.processEvents()
    focused = qapp.focusWidget()
    if focused is not None:
        focused.clearFocus()

    dispatcher = _dispatcher(qapp, window)
    try:
        assert _press(dispatcher, qapp, Qt.Key.Key_J, text="j") is True
        assert calls == ["next"]
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_key_in_another_window_is_out_of_scope(qapp):
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    other = QWidget()
    other.show()
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append("next") or True),
        })
        assert _press(dispatcher, other, Qt.Key.Key_J, text="j") is False
        assert calls == []
    finally:
        dispatcher.uninstall()
        other.deleteLater()
        window.deleteLater()


def test_install_is_idempotent(qapp):
    """同一个应用只装一个调度器；重复安装只更新 owner（界面换窗口）。"""
    module = keymap()
    owner = QWidget()
    try:
        first = module.install_navigation_dispatcher(qapp, owner=owner)
        second = module.install_navigation_dispatcher(qapp, owner=owner)
        assert first is second
    finally:
        module.uninstall_navigation_dispatcher(qapp)
        owner.deleteLater()


def test_editing_widget_still_dispatches_modified_keys(qapp):
    """编辑控件只让渡「无修饰」键：Ctrl+S 这类命令在输入框里照常分发。"""
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.save": (("Ctrl+S",), lambda: calls.append("save") or True),
        })
        edit = QLineEdit(page)
        edit.show()
        edit.setFocus()
        qapp.processEvents()
        assert _press(
            dispatcher, edit, Qt.Key.Key_S,
            Qt.KeyboardModifier.ControlModifier) is True
        assert calls == ["save"]
        # 无修饰键照旧让渡（打字）
        assert _press(dispatcher, edit, Qt.Key.Key_S, text="s") is False
    finally:
        dispatcher.uninstall()
        window.deleteLater()


# ---------------------------------------------------------------------------
# trace：一次按键的所有日志行可用 nav[n] 串起来
# ---------------------------------------------------------------------------
_DISPATCH_LOG = "albuswall.ui.keymap.dispatch"


def test_trace_records_key_chain_action_and_result(qapp, caplog):
    from albuswall.log import TRACE

    caplog.set_level(TRACE, logger=_DISPATCH_LOG)
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        calls = []
        page.ctx = _context("page", {
            "page.next": (("J",), lambda: calls.append(1) or True),
        })
        assert _press(dispatcher, page, Qt.Key.Key_J, text="j") is True
        lines = [r.getMessage() for r in caplog.records
                 if r.name == _DISPATCH_LOG]
        assert any("nav[1] key='j'" in line for line in lines), lines
        assert any("chain=" in line and "Page" in line for line in lines), lines
        assert any(
            "hit action=page.next provider=Page" in line
            and "consumed=True" in line for line in lines), lines

        # 未命中：给出原因分类，而不是笼统的「没反应」
        assert _press(dispatcher, page, Qt.Key.Key_Z, text="z") is False
        lines = [r.getMessage() for r in caplog.records
                 if r.name == _DISPATCH_LOG]
        assert any("nav[2] miss reason=no-match" in line for line in lines), lines
    finally:
        dispatcher.uninstall()
        window.deleteLater()


def test_trace_explains_why_a_key_was_left_alone(qapp, caplog):
    from albuswall.log import TRACE

    caplog.set_level(TRACE, logger=_DISPATCH_LOG)
    window, page, _modal = _window(qapp)
    dispatcher = _dispatcher(qapp, window)
    try:
        page.ctx = _context("page", {
            "page.left": (("Left",), lambda: True),  # 绑了但没认领导航键
        })
        assert _press(dispatcher, page, Qt.Key.Key_Left) is False
        lines = [r.getMessage() for r in caplog.records
                 if r.name == _DISPATCH_LOG]
        assert any(
            "miss reason=nav-key-not-claimed action=page.left" in line
            for line in lines), lines

        # 编辑控件让渡：给出 editing-widget
        edit = QLineEdit(page)
        edit.show()
        edit.setFocus()
        qapp.processEvents()
        assert _press(dispatcher, edit, Qt.Key.Key_J, text="j") is False
        lines = [r.getMessage() for r in caplog.records
                 if r.name == _DISPATCH_LOG]
        assert any(
            "miss reason=editing-widget" in line and "QLineEdit" in line
            for line in lines), lines
    finally:
        dispatcher.uninstall()
        window.deleteLater()
