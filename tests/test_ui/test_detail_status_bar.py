# test_detail_status_bar: 详情页底部状态栏（vim 风格一行 + 每状态一页组件）。

"""状态栏的契约：

* 一行高（:data:`STATUS_BAR_HEIGHT`），左边模式、中间每状态一页、右边提示；
* 状态写进**动态属性** ``state``，QSS 能选到（``[state="edit"]``）；
* 所有动作只发意图信号，不查数据、不认识 DTO；
* 展示内容由外部推进来（序号 / 文件名 / 缩放 / 速览）。

用例只 import 视图层：状态栏必须能在没有 presenter / 服务的情况下单独用。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from albuswall.ui.utils import set_widget_state, widget_state
from albuswall.ui.window.detail_status_bar import (
    EDIT_ACTIONS,
    STATUS_BAR_HEIGHT,
    DetailState,
    DetailStatusBar,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 状态栏自己声明的那几个「状态」页，顺序同画面上从左到右。
STATES = (DetailState.BROWSE, DetailState.EDIT, DetailState.ORGANIZE)


@pytest.fixture
def bar(qapp) -> Iterator[DetailStatusBar]:
    """一个独立的（离屏）状态栏。"""
    widget = DetailStatusBar()
    yield widget
    widget.deleteLater()


def _page_of(bar: DetailStatusBar, state: DetailState):
    return {
        DetailState.BROWSE: bar.browse_page,
        DetailState.EDIT: bar.edit_page,
        DetailState.ORGANIZE: bar.organize_page,
    }[state]


def _collect(signal: Any) -> list[Any]:
    """把信号载荷收集进列表；无参信号记一个 ``None``。"""
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


# ---------------------------------------------------------------------------
# 一行 + 默认状态
# ---------------------------------------------------------------------------
def test_defaults_to_browse_and_stays_one_line(bar: DetailStatusBar) -> None:
    assert bar.state is DetailState.BROWSE
    assert bar.height() == STATUS_BAR_HEIGHT
    assert bar.state_stack.currentWidget() is bar.browse_page
    assert bar.mode_button.text() == "-- BROWSE --"


def test_every_state_page_is_built_exactly_once(bar: DetailStatusBar) -> None:
    """三页都在（切状态只换页，不建控件），且状态栏里能取到它们。"""
    pages = [bar.state_stack.widget(i) for i in range(bar.state_stack.count())]
    assert pages == [bar.browse_page, bar.edit_page, bar.organize_page]
    for state in STATES:
        assert _page_of(bar, state) is not None


# ---------------------------------------------------------------------------
# 状态 → 组件页 + Qt 动态属性
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("state", STATES, ids=lambda s: s.value)
def test_set_state_switches_page_and_writes_qss_property(
        bar: DetailStatusBar, state: DetailState) -> None:
    returned = bar.set_state(state)

    assert returned is state
    assert bar.state is state
    assert bar.state_stack.currentWidget() is _page_of(bar, state)
    # QSS 侧：本体 / 堆叠 / 每页都能按属性选中
    for widget in (bar, bar.state_stack, bar.browse_page,
                   bar.edit_page, bar.organize_page):
        assert widget.property("state") == state.value
        assert widget_state(widget) == state.value


def test_state_accepts_loose_values(bar: DetailStatusBar) -> None:
    assert bar.set_state("edit") is DetailState.EDIT
    assert bar.set_state("  Organize ") is DetailState.ORGANIZE
    assert DetailState.coerce("nope") is DetailState.BROWSE
    assert DetailState.coerce(None) is DetailState.BROWSE


def test_cycle_walks_browse_edit_organize(bar: DetailStatusBar) -> None:
    assert bar.cycle_state() is DetailState.EDIT
    assert bar.cycle_state() is DetailState.ORGANIZE
    assert bar.cycle_state() is DetailState.BROWSE


def test_mode_button_only_asks_for_a_cycle(bar: DetailStatusBar) -> None:
    """模式标签不自己改状态（状态归 Detail），只发「请切下一个」。"""
    seen = _collect(bar.state_cycle_requested)

    bar.mode_button.click()

    assert seen == [None]
    assert bar.state is DetailState.BROWSE


def test_set_widget_state_helper_repolishes_without_a_stylesheet(
        bar: DetailStatusBar) -> None:
    """没有样式表时重算样式也不能炸（qss 还没写的那段时期）。"""
    set_widget_state(bar, DetailState.EDIT)
    assert widget_state(bar) == "edit"
    set_widget_state(bar, None)
    assert widget_state(bar) == ""


# ---------------------------------------------------------------------------
# 浏览页：序号 / 文件名 / 缩放
# ---------------------------------------------------------------------------
def test_browse_page_shows_position_and_zoom(bar: DetailStatusBar) -> None:
    bar.set_index(2, 7)
    assert bar.index_label.text() == "3 / 7"

    bar.set_index(-1, 7)
    assert bar.index_label.text() == "-"

    bar.set_index(0, 0)
    assert bar.index_label.text() == "-"

    bar.set_file_name("2024-05-01_hyprland.png")
    assert bar.file_label.text() == "2024-05-01_hyprland.png"
    assert bar.file_label.toolTip() == "2024-05-01_hyprland.png"

    bar.set_zoom(1.0)
    assert bar.zoom_label.text() == "100%"
    bar.set_zoom(0.4237)
    assert bar.zoom_label.text() == "42%"


def test_set_zoom_tolerates_garbage(bar: DetailStatusBar) -> None:
    bar.set_zoom("not a number")            # type: ignore[arg-type]
    assert bar.zoom_label.text() == "100%"


# ---------------------------------------------------------------------------
# 编辑页：占位按钮只发意图
# ---------------------------------------------------------------------------
def test_edit_page_has_placeholder_buttons(bar: DetailStatusBar) -> None:
    assert tuple(bar.edit_buttons) == tuple(name for name, _ in EDIT_ACTIONS)
    for button in bar.edit_buttons.values():
        assert button.property("placeholder") is True
        assert button.text()                      # 文案已本地化落上
        assert button.toolTip() is None or button.toolTip() == ""


@pytest.mark.parametrize(
    "action", [name for name, _ in EDIT_ACTIONS], ids=lambda a: a)
def test_edit_button_emits_its_action(bar: DetailStatusBar, action: str) -> None:
    seen = _collect(bar.edit_action_requested)

    bar.edit_buttons[action].click()

    assert seen == [action]


# ---------------------------------------------------------------------------
# 整理页：速览 + 收藏 / 信息
# ---------------------------------------------------------------------------
def test_organize_page_shows_the_summary(bar: DetailStatusBar) -> None:
    bar.set_summary("标题: a.png · 宽度: 1920 px")

    assert bar.summary_label.text() == "标题: a.png · 宽度: 1920 px"
    assert bar.summary_label.toolTip() == bar.summary_label.text()


def test_organize_toggles_emit_intents(bar: DetailStatusBar) -> None:
    favorites = _collect(bar.favorite_toggle_requested)
    information = _collect(bar.information_toggle_requested)

    bar.favorite_button.click()
    assert favorites == [True]
    bar.favorite_button.click()
    assert favorites == [True, False]

    bar.information_button.click()
    assert information == [True]


def test_state_sync_helpers_are_silent(bar: DetailStatusBar) -> None:
    """外部同步选中态（presenter / 视图）不能回头再发一遍意图。"""
    favorites = _collect(bar.favorite_toggle_requested)
    information = _collect(bar.information_toggle_requested)

    bar.set_favorite_state(True)
    bar.set_information_state(True)

    assert bar.favorite_button.isChecked() is True
    assert bar.information_button.isChecked() is True
    assert favorites == []
    assert information == []


# ---------------------------------------------------------------------------
# 右侧提示
# ---------------------------------------------------------------------------
def test_hint_follows_the_state(bar: DetailStatusBar) -> None:
    assert "Ctrl+wheel zoom" in bar.hint_label.text()
    bar.set_state(DetailState.EDIT)
    assert "not implemented" in bar.hint_label.text()
    bar.set_state(DetailState.ORGANIZE)
    assert "chip" in bar.hint_label.text()


def test_hint_can_be_overridden_per_state(bar: DetailStatusBar) -> None:
    bar.set_hint("F2 edit · F3 organize", state=DetailState.BROWSE)
    assert bar.hint_label.text() == "F2 edit · F3 organize"

    # 覆盖只作用于那一个状态
    bar.set_state(DetailState.EDIT)
    assert "not implemented" in bar.hint_label.text()

    # 空串 = 恢复默认
    bar.set_hint("", state=DetailState.BROWSE)
    bar.set_state(DetailState.BROWSE)
    assert "Ctrl+wheel zoom" in bar.hint_label.text()
