# test_navigation_integration: 真窗口上的统一导航（端到端）。

"""把调度器装到**真实 ``Window``** 上，验证几件只有集成起来才成立的事：

1. 详情页的 ``J`` 真的翻页（上下文发现 + 模式表 + 动作执行整条链）；
2. ``Esc`` 走详情页自己的层级（关页），而不是窗口的两级 Esc；
3. 内容页的 ``/`` 发出「要搜索」的意图（页面级操作入口 → presenter 接线）；
4. 焦点在文本输入框时页面键让渡（输入期间不触发翻页）；
5. 窗口 / 页面状态机在换页后 dump 出正确状态。

**窗口用例**：真 ``Window()`` + ``show()``，所以带 ``pytest.mark.headless``
（默认跳过，见根目录 ``conftest.py``）。跑它：``pytest tests/test_ui/window`` 或
``pytest -m headless``。
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

_NO_MOD = Qt.KeyboardModifier.NoModifier


def keymap():
    from albuswall.ui import keymap as module

    return module


@pytest.fixture
def window(qapp):
    """离屏真窗口：清掉焦点，保证「接收者 = 目标控件」那一遍生效。"""
    from albuswall.ui.window.window import Window

    widget = Window()
    widget.show()
    qapp.processEvents()
    focused = qapp.focusWidget()
    if focused is not None:
        focused.clearFocus()
    yield widget
    widget.hide()
    widget.deleteLater()


@pytest.fixture
def dispatcher(qapp, window):
    module = keymap()
    instance = module.NavigationDispatcher(
        qapp, owner=window, allow_synthetic=True)
    instance.install()
    yield instance
    instance.uninstall()


def _press(
        dispatcher,
        target,
        key: Qt.Key,
        modifiers: Qt.KeyboardModifier = _NO_MOD,
        *,
        text: str = "",
) -> bool:
    consumed = dispatcher.eventFilter(
        target,
        QKeyEvent(QEvent.Type.KeyPress, int(key), modifiers, text),
    )
    dispatcher.eventFilter(
        target,
        QKeyEvent(QEvent.Type.KeyRelease, int(key), modifiers),
    )
    return consumed


def _collect(signal: Any) -> list[Any]:
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


def test_detail_j_navigates_through_dispatcher(window, dispatcher):
    detail = window.detail
    detail.set_navigation_items([("u-1", None), ("u-2", None)], current="u-1")
    window.overlay.setCurrentWidget(detail)

    navigated = _collect(detail.asset_navigate_requested)
    assert _press(dispatcher, detail, Qt.Key.Key_J, text="j") is True
    assert navigated == ["u-2"]
    # 到头了：翻动函数返回假值 → 不消费（键继续冒泡，不会假装做了事）
    assert _press(dispatcher, detail, Qt.Key.Key_J, text="j") is False
    assert navigated == ["u-2"]


def test_detail_esc_closes_the_page(window, dispatcher):
    detail = window.detail
    detail.set_navigation_items([("u-1", None)], current="u-1")
    window.overlay.setCurrentWidget(detail)

    closed = _collect(detail.close_requested)
    assert _press(dispatcher, detail, Qt.Key.Key_Escape) is True
    assert closed == [None]


def test_detail_edit_mode_dispatches_edit_actions(window, dispatcher):
    detail = window.detail
    window.overlay.setCurrentWidget(detail)
    detail.set_state("edit")

    edits = _collect(detail.edit_action_requested)
    assert _press(dispatcher, detail, Qt.Key.Key_C, text="c") is True
    assert edits == ["crop"]
    # 编辑态里 A 是 adjust，不再是「相册浮层」
    assert _press(dispatcher, detail, Qt.Key.Key_A, text="a") is True
    assert edits == ["crop", "adjust"]


def test_content_slash_requests_search(window, dispatcher):
    content = window.content
    requested = _collect(content.search_requested)
    assert _press(dispatcher, content, Qt.Key.Key_Slash, text="/") is True
    assert requested == [None]


def test_typing_in_a_text_input_yields_page_keys(window, dispatcher):
    """焦点在文本输入框里时，页面键让渡给输入（vim 的插入模式）。"""
    detail = window.detail
    detail.set_navigation_items([("u-1", None), ("u-2", None)], current="u-1")
    window.overlay.setCurrentWidget(detail)
    detail.set_state("organize")
    window.activateWindow()
    window.show()
    window.overlay.show()
    detail.setFocus()
    window.show()

    edit = detail.tag_bar.tag_line_edit
    edit.setFocus()
    if not edit.hasFocus():
        # 前提不成立（离屏平台 / 没有窗口管理器拿不到焦点）：跳过而不是失败 ——
        # 这条用例要验的是"焦点在输入框里让渡页面键"，不是"能不能抢到焦点"。
        pytest.skip("离屏环境拿不到焦点，用例前提不成立")

    navigated = _collect(detail.asset_navigate_requested)
    assert _press(dispatcher, edit, Qt.Key.Key_J, text="j") is False
    assert navigated == []


def test_state_machines_dump_after_page_change(window):
    # 初始：空白层
    assert "window.page=blank" in window.dump_state()
    all_state = window.dump_all()
    assert "detail.mode=browse" in all_state
    assert "search.bar=closed" in all_state
    assert "tags.popup=closed" in all_state
    window.overlay.setCurrentWidget(window.detail)
    assert "window.page=detail" in window.dump_state()
    assert "detail.mode=browse" in window.detail.dump_state()

    window.detail.set_state("edit")
    assert "detail.mode=edit" in window.detail.dump_state()
    assert "settings.mode=normal" in window.settings_page.dump_state()
    window.settings_page.set_mode("edit")
    assert "settings.mode=edit" in window.settings_page.dump_state()


# ---------------------------------------------------------------------------
# 四条关键流程的键盘路径（都是「从打开窗口开始」）
# ---------------------------------------------------------------------------
def test_page_switch_keys_from_the_window_root(window, dispatcher):
    """Alt+A / Alt+S / Alt+P：从初始态直接打开相册 / 导入源 / 设置页。"""
    content = window.content
    alt = Qt.KeyboardModifier.AltModifier
    assert _press(dispatcher, content, Qt.Key.Key_A, alt) is True
    assert window.overlay.currentWidget() is window.album
    assert _press(dispatcher, content, Qt.Key.Key_S, alt) is True
    assert window.overlay.currentWidget() is window.source
    assert _press(dispatcher, content, Qt.Key.Key_P, alt) is True
    assert window.overlay.currentWidget() is window.settings_page


def test_flow_1_tag_editing_cycle(window, dispatcher, qapp):
    """选中资产 → 进标签编辑 → 加标签 → Esc → 下一张 → 再加标签。"""
    from PySide6.QtTest import QTest

    detail = window.detail
    detail.set_navigation_items([("u-1", None), ("u-2", None)], current="u-1")
    window.overlay.setCurrentWidget(detail)
    detail.set_state("organize")
    window.show()
    window.activateWindow()
    edit = detail.tag_bar.tag_line_edit
    edit.setFocus()
    qapp.processEvents()
    if not edit.hasFocus():
        pytest.skip("离屏环境拿不到焦点，用例前提不成立")

    applied = _collect(detail.tag_bar.apply_requested)
    # 输入标签名（支持 父/子 路径）→ Enter 应用
    edit.setText("cat/white")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    qapp.processEvents()
    assert applied == ["cat/white"]

    # Esc：先出「插入模式」，焦点回大图
    QTest.keyClick(edit, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert edit.hasFocus() is False

    # 下一张：J 翻页
    navigated = _collect(detail.asset_navigate_requested)
    qapp.processEvents()
    QTest.keyClick(detail.media_viewer, Qt.Key.Key_J)
    qapp.processEvents()
    assert navigated == ["u-2"]


def test_flow_4_album_membership_from_detail(window, dispatcher, qapp):
    """选中资产 → 打开相册浮层 → j/k 移动 → Space 勾上 → Enter 确认。"""
    from PySide6.QtTest import QTest

    detail = window.detail
    detail.set_navigation_items([("u-1", None)], current="u-1")
    detail.set_album_choices([("al-1", "One"), ("al-2", "Two")], current="al-1")
    window.overlay.setCurrentWidget(detail)
    detail.set_state("organize")
    window.show()
    window.activateWindow()
    assert detail.open_album_picker() is True

    popup = detail.album_picker
    wanted = _collect(detail.album_membership_requested)
    qapp.processEvents()
    assert popup.current_album_id() == "al-1"
    QTest.keyClick(popup.view, Qt.Key.Key_J)
    qapp.processEvents()
    assert popup.current_album_id() == "al-2"
    # 多选：先勾上目标，当前归属（al-1 由 set_album_choices 的 members 决定，
    # 这里没给 → 空），确认时整组上报
    QTest.keyClick(popup.view, Qt.Key.Key_Space)
    qapp.processEvents()
    assert popup.checked_album_ids() == ["al-2"]
    QTest.keyClick(popup.view, Qt.Key.Key_Return)
    qapp.processEvents()
    assert wanted == [["al-2"]]


def test_flow_2_source_add_entry_is_keyboard_reachable(window, dispatcher):
    """Alt+S 打开源页 → N 新建（表单由 presenter 打开，焦点落第一个字段）。"""
    content = window.content
    assert _press(
        dispatcher, content, Qt.Key.Key_S,
        Qt.KeyboardModifier.AltModifier) is True
    assert window.overlay.currentWidget() is window.source

    clicked = _collect(window.source.add_button.clicked)
    assert _press(dispatcher, window.source, Qt.Key.Key_N, text="n") is True
    assert len(clicked) == 1


def test_flow_3_album_delete_entry_is_keyboard_reachable(window, dispatcher):
    """Alt+A 打开相册页 → D 删除当前相册（确认 / 落库在 presenter）。"""
    content = window.content
    assert _press(
        dispatcher, content, Qt.Key.Key_A,
        Qt.KeyboardModifier.AltModifier) is True
    assert window.overlay.currentWidget() is window.album

    deleted = _collect(window.album.delete_requested)
    assert _press(dispatcher, window.album, Qt.Key.Key_D, text="d") is True
    assert deleted == [None]
