# test_detail_state: 详情页三态（浏览 / 编辑 / 整理）与 HUD 收放。

"""详情页把「状态」变成**露多少东西**：

================  ==============================================
浏览 browse       HUD 全收，只剩底部一条状态线（尽可能少的遮挡）
编辑 edit         HUD 全收，状态栏中间换成占位按钮（功能未实现）
整理 organize     HUD 全开（缩略图导航 + 标签栏 + 操作按钮）
================  ==============================================

这里同时守住「视图层自足」这条线：整组用例**不构造 presenter / 容器 / 服务**，
``Detail`` 自己就能建起来、切状态、收放 HUD、把数据写进状态栏。视图与它下游
的模块级隔离在 ``test_layering.py`` 里断言。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtGui import QPixmap

from albuswall.ui.utils import widget_state
from albuswall.ui.window.detail import Detail
from albuswall.ui.window.detail_status_bar import (
    STATUS_BAR_HEIGHT,
    DetailState,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 浏览 / 编辑态收起、整理态展开的那组「重家伙」。
HUD_WIDGETS = (
    "tag_bar",
    "item_line_viewer",
    "operation_container_widget",
    "multiple_choice_button",
    "trash_button",
)


@pytest.fixture
def detail(qapp) -> Iterator[Detail]:
    """一个独立的（离屏）详情页。"""
    page = Detail()
    yield page
    page.deleteLater()


def _collect(signal: Any) -> list[Any]:
    """把信号载荷收集进列表；无参信号记一个 ``None``。"""
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


def _hud_hidden(detail: Detail) -> dict[str, bool]:
    """HUD 各组件是否 ``isHidden()``（用 isHidden 而不是 isVisible：页面本身
    可能还没 show，``isVisible()`` 会连带看父链）。"""
    return {name: getattr(detail, name).isHidden() for name in HUD_WIDGETS}


# ---------------------------------------------------------------------------
# 默认态：浏览
# ---------------------------------------------------------------------------
def test_starts_in_browse_with_the_hud_put_away(detail: Detail) -> None:
    assert detail.state is DetailState.BROWSE
    assert all(_hud_hidden(detail).values()), _hud_hidden(detail)
    assert not detail.status_bar.isHidden()
    assert detail.close_button.isHidden() is False


def test_browse_overlay_is_about_one_line_tall(detail: Detail) -> None:
    """「尽可能少的遮挡」是可度量的：浏览态的 HUD 只剩状态栏那一条线。"""
    assert detail.overlay.sizeHint().height() <= STATUS_BAR_HEIGHT + 24


# ---------------------------------------------------------------------------
# 状态 → HUD 收放
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("state", list(DetailState), ids=lambda s: s.value)
def test_state_decides_how_much_hud_is_shown(
        detail: Detail, state: DetailState) -> None:
    detail.set_state(state)

    hidden = _hud_hidden(detail)
    expected = state is not DetailState.ORGANIZE
    assert set(hidden.values()) == {expected}, hidden


def test_organize_overlay_is_taller_than_browse(detail: Detail) -> None:
    detail.set_state(DetailState.BROWSE)
    browse_height = detail.overlay.sizeHint().height()
    detail.set_state(DetailState.ORGANIZE)

    assert detail.overlay.sizeHint().height() > browse_height
    assert detail.overlay.sizeHint().height() > STATUS_BAR_HEIGHT + 60


def test_state_is_published_as_a_qss_property(detail: Detail) -> None:
    """状态写进动态属性，样式表能按 ``[state="..."]`` 分别化妆。"""
    for state in DetailState:
        detail.set_state(state)
        assert detail.property("state") == state.value
        assert widget_state(detail) == state.value
        assert widget_state(detail.status_bar) == state.value


def test_state_changed_fires_once_per_actual_change(detail: Detail) -> None:
    seen = _collect(detail.state_changed)

    detail.set_state("organize")
    detail.set_state(DetailState.ORGANIZE)      # 同一个状态：不重复发
    detail.cycle_state()                        # organize → browse

    assert seen == ["organize", "browse"]


def test_cycle_state_walks_the_three_states(detail: Detail) -> None:
    assert detail.state is DetailState.BROWSE
    assert detail.cycle_state() is DetailState.EDIT
    assert detail.cycle_state() is DetailState.ORGANIZE
    assert detail.cycle_state() is DetailState.BROWSE


def test_mode_label_click_cycles_the_detail_state(detail: Detail) -> None:
    """状态栏只发意图，真正的切换是 Detail 干的。"""
    detail.status_bar.mode_button.click()

    assert detail.state is DetailState.EDIT
    assert detail.status_bar.state is DetailState.EDIT


# ---------------------------------------------------------------------------
# 状态栏里的数据（全部来自视图自己的展示数据）
# ---------------------------------------------------------------------------
def test_navigation_pushes_position_into_the_status_bar(detail: Detail) -> None:
    detail.set_navigation_items(
        [("a", None), ("b", None), ("c", None)], current="b")

    assert detail.status_bar.index_label.text() == "2 / 3"

    detail.clear_navigation()
    assert detail.status_bar.index_label.text() == "-"


def test_metadata_feeds_the_browse_name_and_the_organize_summary(
        detail: Detail) -> None:
    detail.set_metadata({"title": "2024-05-01_hyprland.png", "width": 1920})

    assert detail.status_bar.file_label.text() == "2024-05-01_hyprland.png"
    summary = detail.status_bar.summary_label.text()
    assert "2024-05-01_hyprland.png" in summary
    assert "1920" in summary
    assert " · " in summary


def test_file_name_can_be_overridden_by_the_caller(detail: Detail) -> None:
    """外部（presenter）知道更好的文件名时可以直接指定，``None`` 收回覆盖。"""
    detail.set_metadata({"title": "来自元信息的标题"})
    detail.set_status_file_name("photo.png")
    assert detail.status_bar.file_label.text() == "photo.png"

    detail.set_metadata({"title": "来自元信息的标题"})
    assert detail.status_bar.file_label.text() == "photo.png"

    detail.set_status_file_name(None)
    assert detail.status_bar.file_label.text() == "来自元信息的标题"


def test_clearing_metadata_clears_the_status_bar(detail: Detail) -> None:
    detail.set_metadata({"title": "a.png"})
    detail.set_metadata(None)

    assert detail.status_bar.file_label.text() == ""
    assert detail.status_bar.summary_label.text() == ""


def test_zoom_reaches_the_status_bar(detail: Detail) -> None:
    detail.media_viewer.resize(400, 300)
    detail.set_image(QPixmap(400, 300))

    assert detail.status_bar.zoom_label.text() == "100%"

    detail.zoom_in()

    assert detail.status_bar.zoom_label.text() != "100%"
    assert detail.status_bar.zoom_label.text().endswith("%")


# ---------------------------------------------------------------------------
# 收藏 / 信息：HUD 按钮与状态栏整理页是同一份状态
# ---------------------------------------------------------------------------
def test_favorite_state_syncs_both_buttons_silently(detail: Detail) -> None:
    seen = _collect(detail.favorite_toggle_requested)

    detail.set_favorite_state(True)

    assert detail.favourite_button.isChecked() is True
    assert detail.status_bar.favorite_button.isChecked() is True
    assert seen == []


def test_status_bar_favorite_emits_the_intent_and_syncs_the_hud(
        detail: Detail) -> None:
    seen = _collect(detail.favorite_toggle_requested)

    detail.status_bar.favorite_button.click()

    assert seen == [True]
    assert detail.favourite_button.isChecked() is True


def test_information_button_and_summary_button_stay_in_sync(
        detail: Detail) -> None:
    detail.show_information(True)
    assert detail.information_button.isChecked() is True
    assert detail.status_bar.information_button.isChecked() is True
    assert detail.panel.isHidden() is False

    # 面板是整页覆盖层：打开期间它自己接管交互（overlay 连同状态栏整块禁用），
    # 所以「关面板」走面板自己的关闭按钮，状态栏跟着复原。
    assert detail.status_bar.isEnabled() is False
    detail.panel.close_requested.emit()

    assert detail.information_button.isChecked() is False
    assert detail.status_bar.information_button.isChecked() is False
    assert detail.panel.isHidden() is True
    assert detail.status_bar.isEnabled() is True


def test_status_bar_information_button_opens_the_panel(detail: Detail) -> None:
    """整理态状态栏上的「信息」按钮与 HUD 的 Info 按钮是同一个开关。"""
    assert detail.panel.isHidden() is True

    detail.status_bar.information_button.click()

    assert detail.information_button.isChecked() is True
    assert detail.panel.isHidden() is False


# ---------------------------------------------------------------------------
# 编辑态占位按钮：转发成 Detail 的意图
# ---------------------------------------------------------------------------
def test_edit_actions_are_forwarded_from_the_status_bar(detail: Detail) -> None:
    seen = _collect(detail.edit_action_requested)
    detail.set_state(DetailState.EDIT)

    detail.status_bar.edit_buttons["rotate"].click()

    assert seen == ["rotate"]


# ---------------------------------------------------------------------------
# 视图自足
# ---------------------------------------------------------------------------
def test_view_works_without_any_presenter(detail: Detail) -> None:
    """没有容器 / presenter / 服务，界面照样能建起来并跑完三态。"""
    from albuswall.ui.presenter.base import Presenter

    assert not any(isinstance(value, Presenter) for value in vars(detail).values())
    for state in ("browse", "edit", "organize", "browse"):
        detail.set_state(state)
        assert detail.property("state") == state


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_preview_mode_still_hides_the_whole_hud(detail: Detail) -> None:
    """快速预览（只看图）压过状态：HUD 整体藏起来，状态栏也在里面。"""
    detail.set_state(DetailState.ORGANIZE)
    detail.set_preview_mode(True)

    assert detail.overlay.isHidden() is True
    assert detail.status_bar.isVisible() is False

    detail.set_preview_mode(False)

    assert detail.overlay.isHidden() is False
    assert all(not hidden for hidden in _hud_hidden(detail).values())
