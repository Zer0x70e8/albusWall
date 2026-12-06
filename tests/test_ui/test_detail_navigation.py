# test_detail_navigation: 详情页导航接口（查询 / 翻页 / 键位 / 状态栏箭头）。

"""导航的四层，各测一段：

1. **查询**：``navigation_count`` / ``current_navigation_index`` /
   ``navigation_id_at`` / ``navigation_index_of``；
2. **动作**：``navigate_next`` / ``navigate_previous`` / ``navigate_by`` /
   ``navigate_first`` / ``navigate_last`` / ``navigate_to_index`` —— 都返回
   「真的翻动了没有」，并且只发 ``asset_navigate_requested`` 这一个意图；
3. **键位**：方向键 / Home / End / PgUp / PgDn / ``h j k l`` 归控件层
   （带 Ctrl/Alt 的放行给快捷键系统）；
4. **状态栏箭头**：浏览态的「‹ / ›」调的是同一组接口，到头 / 到尾置灰。

用例只 import 视图层：导航在没有任何 presenter 的情况下也要能单独驱动。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from albuswall.ui.window.detail import Detail

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 一小相册：三张，标识就是 uuid 的样子。
ALBUM = (("u-1", None), ("u-2", None), ("u-3", None))


@pytest.fixture
def detail(qapp) -> Iterator[Detail]:
    """装好三张导航项、当前停在第一张的详情页。"""
    page = Detail()
    page.set_navigation_items(ALBUM, current="u-1")
    yield page
    page.deleteLater()


def _collect(signal: Any) -> list[Any]:
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


def _press(
        detail: Detail,
        key: Qt.Key,
        modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> bool:
    """把一次按键投给详情页；返回事件是否被它吃掉。"""
    event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers)
    QApplication.sendEvent(detail, event)
    return event.isAccepted()


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def test_navigation_is_queryable(detail: Detail) -> None:
    assert detail.navigation_count() == 3
    assert detail.is_navigation_empty() is False
    assert detail.current_navigation_index() == 0
    assert detail.current_navigation_id() == "u-1"
    assert detail.navigation_id_at(0) == "u-1"
    assert detail.navigation_id_at(2) == "u-3"
    assert detail.navigation_id_at(3) == ""
    assert detail.navigation_id_at(-1) == ""
    assert detail.navigation_index_of("u-2") == 1
    assert detail.navigation_index_of("nope") == -1
    assert detail.navigation_index_of(None) == -1


def test_empty_navigation_answers_safely(detail: Detail) -> None:
    detail.clear_navigation()

    assert detail.navigation_count() == 0
    assert detail.is_navigation_empty() is True
    assert detail.current_navigation_index() == -1
    assert detail.current_navigation_id() == ""
    assert detail.navigation_id_at(0) == ""


# ---------------------------------------------------------------------------
# 动作
# ---------------------------------------------------------------------------
def test_navigate_next_moves_and_emits_one_intent(detail: Detail) -> None:
    requested = _collect(detail.asset_navigate_requested)

    assert detail.navigate_next() is True

    assert requested == ["u-2"]
    assert detail.current_navigation_id() == "u-2"
    assert detail.current_navigation_index() == 1
    assert detail.status_bar.index_label.text() == "2 / 3"


def test_navigate_previous_moves_back(detail: Detail) -> None:
    detail.navigate_to_index(2)

    assert detail.navigate_previous() is True
    assert detail.current_navigation_id() == "u-2"


def test_navigation_stops_at_the_edges_without_wrap(detail: Detail) -> None:
    requested = _collect(detail.asset_navigate_requested)
    detail.navigate_last()

    assert detail.navigate_next() is False
    assert detail.current_navigation_id() == "u-3"

    detail.navigate_first()
    assert detail.navigate_previous() is False
    assert detail.current_navigation_id() == "u-1"
    # 只发了两次成功的意图（first / last 各一次），被挡住的不发
    assert requested == ["u-3", "u-1"]


def test_wrap_goes_round_the_album(detail: Detail) -> None:
    assert detail.set_navigation_wrap(True) is True
    assert detail.navigation_wraps is True

    detail.navigate_last()
    assert detail.navigate_next() is True
    assert detail.current_navigation_id() == "u-1"

    assert detail.navigate_previous() is True
    assert detail.current_navigation_id() == "u-3"


def test_navigate_by_jumps_several(detail: Detail) -> None:
    assert detail.navigate_by(2) is True
    assert detail.current_navigation_id() == "u-3"

    assert detail.navigate_by(-2) is True
    assert detail.current_navigation_id() == "u-1"

    # 越界（未开环绕）：不动
    assert detail.navigate_by(3) is False
    assert detail.navigate_by(0) is False
    assert detail.navigate_by("x") is False            # type: ignore[arg-type]


def test_navigate_first_and_last(detail: Detail) -> None:
    assert detail.navigate_last() is True
    assert detail.current_navigation_index() == 2
    assert detail.navigate_last() is False             # 已经最后一张

    assert detail.navigate_first() is True
    assert detail.current_navigation_index() == 0
    assert detail.navigate_first() is False            # 已经第一张


def test_navigate_to_index_rejects_bad_rows(detail: Detail) -> None:
    assert detail.navigate_to_index(9) is False
    assert detail.navigate_to_index(-1) is False
    assert detail.navigate_to_index(1) is True
    assert detail.current_navigation_id() == "u-2"


def test_navigation_reports_position_changes(detail: Detail) -> None:
    seen = _collect(detail.navigation_position_changed)

    detail.navigate_next()
    detail.clear_navigation()

    assert seen == [(1, 3), (-1, 0)]


def test_set_navigation_current_is_silent_by_default(detail: Detail) -> None:
    """外部同步「当前是哪张」不该被当成一次翻页（presenter 用它对齐状态）。"""
    requested = _collect(detail.asset_navigate_requested)

    assert detail.set_navigation_current("u-3") is True
    assert requested == []
    assert detail.current_navigation_id() == "u-3"

    assert detail.set_navigation_current("nope") is False
    assert detail.current_navigation_id() == "u-3"


def test_set_navigation_current_can_request_the_move(detail: Detail) -> None:
    requested = _collect(detail.asset_navigate_requested)

    detail.set_navigation_current("u-2", emit=True)

    assert requested == ["u-2"]


def test_unknown_current_starts_from_an_edge(detail: Detail) -> None:
    """还不知道在哪张时：往后从第一张起，往前从最后一张起。"""
    detail.set_navigation_items(ALBUM)                 # 不指定 current

    assert detail.current_navigation_index() == -1
    assert detail.navigate_next() is True
    assert detail.current_navigation_id() == "u-1"

    detail.set_navigation_items(ALBUM)
    assert detail.navigate_previous() is True
    assert detail.current_navigation_id() == "u-3"


# ---------------------------------------------------------------------------
# 键位（控件层自己的导航键）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "key, expected",
    [
        (Qt.Key.Key_Right, "u-3"),
        (Qt.Key.Key_Down, "u-3"),
        (Qt.Key.Key_PageDown, "u-3"),
        (Qt.Key.Key_L, "u-3"),
        (Qt.Key.Key_J, "u-3"),
        (Qt.Key.Key_Left, "u-1"),
        (Qt.Key.Key_Up, "u-1"),
        (Qt.Key.Key_PageUp, "u-1"),
        (Qt.Key.Key_H, "u-1"),
        (Qt.Key.Key_K, "u-1"),
    ],
)
def test_navigation_keys_move(detail: Detail, key, expected: str) -> None:
    detail.set_navigation_current("u-2")

    assert _press(detail, key) is True
    assert detail.current_navigation_id() == expected


def test_home_and_end_jump_to_the_edges(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_End) is True
    assert detail.current_navigation_index() == 2

    assert _press(detail, Qt.Key.Key_Home) is True
    assert detail.current_navigation_index() == 0


def test_navigation_keys_are_not_taken_with_modifiers(detail: Detail) -> None:
    """Ctrl/Alt/Meta 的组合属于快捷键系统，详情页不抢。"""
    for modifier in (
            Qt.KeyboardModifier.ControlModifier,
            Qt.KeyboardModifier.AltModifier,
            Qt.KeyboardModifier.MetaModifier,
    ):
        assert _press(detail, Qt.Key.Key_Right, modifier) is False
        assert detail.current_navigation_id() == "u-1"


def test_other_keys_fall_through(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_F5) is False
    assert detail.current_navigation_id() == "u-1"


def test_navigation_yields_while_the_information_panel_covers_the_page(
        detail: Detail) -> None:
    detail.show_information(True)

    assert _press(detail, Qt.Key.Key_Right) is False
    assert detail.current_navigation_id() == "u-1"

    detail.show_information(False)
    assert _press(detail, Qt.Key.Key_Right) is True
    assert detail.current_navigation_id() == "u-2"


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_navigation_still_works_in_preview_mode(detail: Detail) -> None:
    """快速预览（只看图）里也能翻页：翻页是数据，不是 HUD。"""
    detail.set_preview_mode(True)

    assert detail.navigate_next() is True
    assert detail.current_navigation_id() == "u-2"

    detail.set_preview_mode(False)


# ---------------------------------------------------------------------------
# 状态栏的「‹ / ›」
# ---------------------------------------------------------------------------
def test_status_bar_arrows_follow_the_position(detail: Detail) -> None:
    assert detail.status_bar.previous_button.isEnabled() is False
    assert detail.status_bar.next_button.isEnabled() is True

    detail.navigate_last()
    assert detail.status_bar.previous_button.isEnabled() is True
    assert detail.status_bar.next_button.isEnabled() is False

    detail.set_navigation_wrap(True)
    assert detail.status_bar.previous_button.isEnabled() is True
    assert detail.status_bar.next_button.isEnabled() is True


def test_status_bar_arrows_are_dead_when_nothing_to_page(detail: Detail) -> None:
    detail.set_navigation_items((("only", None),))

    assert detail.status_bar.previous_button.isEnabled() is False
    assert detail.status_bar.next_button.isEnabled() is False


def test_status_bar_arrow_click_navigates(detail: Detail) -> None:
    requested = _collect(detail.asset_navigate_requested)

    detail.status_bar.next_button.click()
    assert requested == ["u-2"]

    detail.status_bar.previous_button.click()
    assert requested == ["u-2", "u-1"]


def test_status_bar_arrows_report_state(detail: Detail) -> None:
    assert detail.status_bar.navigation_state() == (0, 3, False)
    detail.set_navigation_wrap(True)
    assert detail.status_bar.navigation_state() == (0, 3, True)
