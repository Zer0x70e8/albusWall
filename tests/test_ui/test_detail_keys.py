# test_detail_keys: 详情页的 vim 键层（全键盘操作）。

"""整页不用鼠标：这里逐条钉住 :meth:`Detail._handle_key` 的三层按键。

1. **翻页**：方向键 / ``hjkl`` / ``Home End`` / ``g G`` —— 焦点在哪个子控件上
   都算数，包括会自己吞方向键的缩略图条（``QListView``）；
2. **命令键**：``v`` 整理、``e`` 编辑、``i`` 信息面板、``f`` 收藏、``x``
   删除 / 恢复、``t`` 标签输入、``q`` 关页、``+ - 0`` 缩放；
3. **层级退出**：``Esc`` 关面板 → 回浏览态 → 关页；面板铺满期间只认 ``Esc``。

外加两条「不该抢」的：带 Ctrl / Alt / Meta 的组合放行，标签输入框里的字母
还是打字。用例只 import 视图层，不需要 presenter / 容器 / 服务。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication

from albuswall.log import TRACE
from albuswall.ui.window import detail as detail_module
from albuswall.ui.window.detail import Detail
from albuswall.ui.window.detail_status_bar import EDIT_ACTIONS, DetailState

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 一小相册：三张，标识就是 uuid 的样子。
ALBUM = (("u-1", None), ("u-2", None), ("u-3", None))

_NO_MODIFIER = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def detail(qapp) -> Iterator[Detail]:
    """装好三张导航项、当前停在第一张的详情页。"""
    page = Detail()
    page.set_navigation_items(ALBUM, current="u-1")
    yield page
    # 浮层是独立窗口：先收掉再销毁，离屏会话退出时不会留下悬挂的回调
    page.close_album_picker()
    page.deleteLater()


def _collect(signal: Any) -> list[Any]:
    """把信号载荷收集进列表；无参信号记一个 ``None``。"""
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


def _press(
        widget: Any,
        key: Qt.Key,
        modifiers: Qt.KeyboardModifier = _NO_MODIFIER,
) -> bool:
    """把一次按键投给某个控件；返回事件是否被吃掉。"""
    event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers)
    QApplication.sendEvent(widget, event)
    return event.isAccepted()


# ---------------------------------------------------------------------------
# 翻页：焦点在哪儿都算
# ---------------------------------------------------------------------------
def test_navigation_keys_work_on_the_page(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_Right) is True
    assert detail.current_navigation_id() == "u-2"

    assert _press(detail, Qt.Key.Key_K) is True
    assert detail.current_navigation_id() == "u-1"


def test_navigation_keys_work_on_the_thumbnail_strip(detail: Detail) -> None:
    """缩略图条是会吞方向键的 ``QListView`` —— 抢在它之前接，大图要跟着动。"""
    strip = detail.item_line_viewer

    assert _press(strip, Qt.Key.Key_Right) is True
    assert detail.current_navigation_id() == "u-2"
    # 高亮和「当前这张」不许错位（这正是原先的 bug）
    assert strip.currentIndex().row() == 1

    assert _press(strip, Qt.Key.Key_L) is True
    assert detail.current_navigation_id() == "u-3"
    assert strip.currentIndex().row() == 2


def test_g_and_shift_g_jump_to_the_edges(detail: Detail) -> None:
    """``Shift+g`` = 最后一张，``g`` = 第一张。"""
    assert _press(
        detail, Qt.Key.Key_G, Qt.KeyboardModifier.ShiftModifier) is True
    assert detail.current_navigation_index() == 2

    assert _press(detail, Qt.Key.Key_G) is True
    assert detail.current_navigation_index() == 0


def test_home_and_end_still_jump(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_End) is True
    assert detail.current_navigation_index() == 2
    assert _press(detail, Qt.Key.Key_Home) is True
    assert detail.current_navigation_index() == 0


# ---------------------------------------------------------------------------
# 模式：v / e / Esc
# ---------------------------------------------------------------------------
def test_v_and_e_switch_the_state(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_V) is True
    assert detail.state is DetailState.ORGANIZE
    assert detail.item_line_viewer.isHidden() is False

    assert _press(detail, Qt.Key.Key_E) is True
    assert detail.state is DetailState.EDIT
    assert detail.item_line_viewer.isHidden() is True


def test_escape_walks_back_one_layer_at_a_time(detail: Detail) -> None:
    closed = _collect(detail.close_requested)

    detail.set_state(DetailState.ORGANIZE)
    assert _press(detail, Qt.Key.Key_Escape) is True
    assert detail.state is DetailState.BROWSE
    assert closed == []                       # 回浏览态，页面还在

    assert _press(detail, Qt.Key.Key_Escape) is True
    assert closed == [None]                   # 浏览态再按一次才关页


def test_q_closes_the_page(detail: Detail) -> None:
    closed = _collect(detail.close_requested)

    assert _press(detail, Qt.Key.Key_Q) is True
    assert closed == [None]


# ---------------------------------------------------------------------------
# 信息面板：i 开关、Esc 先关面板
# ---------------------------------------------------------------------------
def test_i_toggles_the_information_panel(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_I) is True
    assert detail.panel.isHidden() is False

    assert _press(detail, Qt.Key.Key_I) is True
    assert detail.panel.isHidden() is True


def test_information_panel_works_from_browse_state(detail: Detail) -> None:
    """浏览态 HUD 是收起的 —— 但 ``i`` 仍然要能开面板（原先只有鼠标能开）。"""
    assert detail.state is DetailState.BROWSE
    assert detail.information_button.isVisibleTo(detail) is False

    assert _press(detail, Qt.Key.Key_I) is True
    assert detail.panel.isHidden() is False


def test_escape_closes_the_panel_before_leaving_the_page(detail: Detail) -> None:
    closed = _collect(detail.close_requested)
    detail.set_state(DetailState.ORGANIZE)
    detail.show_information(True)

    assert _press(detail, Qt.Key.Key_Escape) is True
    assert detail.panel.isHidden() is True
    assert detail.state is DetailState.ORGANIZE      # 只退了面板这一层
    assert closed == []


def test_only_escape_is_live_while_the_panel_covers_the_page(
        detail: Detail) -> None:
    detail.show_information(True)

    assert _press(detail, Qt.Key.Key_Right) is False
    assert _press(detail, Qt.Key.Key_V) is False
    assert detail.state is DetailState.BROWSE
    assert detail.current_navigation_id() == "u-1"


# ---------------------------------------------------------------------------
# 动作：f / x / t / 缩放
# ---------------------------------------------------------------------------
def test_f_asks_for_the_opposite_favorite_state(detail: Detail) -> None:
    wanted = _collect(detail.favorite_toggle_requested)

    assert _press(detail, Qt.Key.Key_F) is True
    assert wanted == [True]
    assert detail.favourite_button.isChecked() is True

    assert _press(detail, Qt.Key.Key_F) is True
    assert wanted == [True, False]


def test_x_trashes_and_then_recovers(detail: Detail) -> None:
    trashed = _collect(detail.trash_requested)
    recovered = _collect(detail.recover_requested)

    assert _press(detail, Qt.Key.Key_X) is True
    assert trashed == [None]
    assert recovered == []

    detail.set_deleted_state(True)
    assert _press(detail, Qt.Key.Key_X) is True
    assert recovered == [None]
    assert trashed == [None]


def test_t_focuses_the_tag_input_only_in_organize(detail: Detail) -> None:
    # 浏览态标签栏是收起的：这个键不该被吃掉（它可能还想冒泡）
    assert _press(detail, Qt.Key.Key_T) is False

    detail.set_state(DetailState.ORGANIZE)
    assert _press(detail, Qt.Key.Key_T) is True


def test_zoom_keys_are_live(detail: Detail) -> None:
    pixmap = QPixmap(4, 4)
    pixmap.fill(Qt.GlobalColor.red)
    detail.set_image(pixmap)
    baseline = detail.media_viewer.effective_scale

    def scale() -> float:
        return detail.media_viewer.effective_scale

    assert _press(detail, Qt.Key.Key_Plus) is True
    after_plus = scale()
    assert after_plus > baseline

    assert _press(detail, Qt.Key.Key_Equal) is True
    after_equal = scale()
    assert after_equal > after_plus

    assert _press(detail, Qt.Key.Key_Minus) is True
    assert scale() < after_equal

    assert _press(detail, Qt.Key.Key_0) is True
    assert scale() == pytest.approx(baseline)


# ---------------------------------------------------------------------------
# 编辑态：字母直接对应占位动作
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "key, action",
    [
        (Qt.Key.Key_C, "crop"),
        (Qt.Key.Key_R, "rotate"),
        (Qt.Key.Key_A, "adjust"),
        (Qt.Key.Key_F, "filter"),
        (Qt.Key.Key_S, "save"),
    ],
)
def test_edit_state_letters_ask_for_the_action(
        detail: Detail, key, action: str) -> None:
    asked = _collect(detail.edit_action_requested)
    detail.set_state(DetailState.EDIT)

    assert _press(detail, key) is True
    assert asked == [action]


def test_f_is_filter_while_editing_and_favorite_otherwise(detail: Detail) -> None:
    asked = _collect(detail.edit_action_requested)
    wanted = _collect(detail.favorite_toggle_requested)

    detail.set_state(DetailState.EDIT)
    assert _press(detail, Qt.Key.Key_F) is True
    assert asked == ["filter"]
    assert wanted == []                       # 编辑态里不碰收藏

    detail.set_state(DetailState.BROWSE)
    assert _press(detail, Qt.Key.Key_F) is True
    assert wanted == [True]
    assert asked == ["filter"]


def test_every_edit_letter_maps_to_a_real_placeholder_action() -> None:
    """键表不能和状态栏的占位按钮脱节（改名了要一起改）。"""
    known = {action for action, _label in EDIT_ACTIONS}
    assert set(detail_module.DEFAULT_EDIT_ACTION_BINDINGS) <= known


# ---------------------------------------------------------------------------
# 不抢别人的键
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "key",
    [Qt.Key.Key_V, Qt.Key.Key_E, Qt.Key.Key_I, Qt.Key.Key_F, Qt.Key.Key_X],
)
def test_command_keys_are_released_with_modifiers(detail: Detail, key) -> None:
    for modifier in (
            Qt.KeyboardModifier.ControlModifier,
            Qt.KeyboardModifier.AltModifier,
            Qt.KeyboardModifier.MetaModifier,
    ):
        assert _press(detail, key, modifier) is False
    assert detail.state is DetailState.BROWSE
    assert detail.panel.isHidden() is True


def test_unknown_keys_still_fall_through(detail: Detail) -> None:
    assert _press(detail, Qt.Key.Key_F5) is False
    assert _press(detail, Qt.Key.Key_Z) is False


def test_letters_typed_in_the_tag_input_stay_text(detail: Detail) -> None:
    """标签输入框里 ``v`` / ``f`` / ``x`` 是打字，不是命令。"""
    wanted = _collect(detail.favorite_toggle_requested)
    trashed = _collect(detail.trash_requested)
    detail.set_state(DetailState.ORGANIZE)

    edit = detail.tag_bar.tag_line_edit
    for letter in ("v", "f", "x"):
        event = QKeyEvent(
            QEvent.Type.KeyPress, getattr(Qt.Key, f"Key_{letter.upper()}"),
            _NO_MODIFIER, letter)
        QApplication.sendEvent(edit, event)

    assert edit.text() == "vfx"
    assert detail.state is DetailState.ORGANIZE
    assert wanted == []
    assert trashed == []


def test_keys_work_while_the_tag_chips_have_focus(detail: Detail) -> None:
    """chip 列表也是 ``QListView``：命令键与翻页键都要能进去。"""
    chips = detail.tag_bar.tags_view
    detail.set_state(DetailState.ORGANIZE)

    assert _press(chips, Qt.Key.Key_I) is True
    assert detail.panel.isHidden() is False
    detail.show_information(False)

    # 翻页键在 chip 列表上也照样翻页（不该变成「在列表里挪一格」）
    assert detail._capture_mode(chips) is True
    assert detail._capture_mode(detail.item_line_viewer) is True
    assert detail._capture_mode(detail.media_viewer) is None
    assert _press(chips, Qt.Key.Key_Right) is True
    assert detail.current_navigation_id() == "u-2"


# ---------------------------------------------------------------------------
# 相册归属（整理态：a 键 / 「相册」按钮）
# ---------------------------------------------------------------------------
ALBUM_CHOICES = (("al-1", "旅行"), ("al-2", "工作"))


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_a_opens_the_album_picker_only_in_organize(detail: Detail) -> None:
    detail.set_album_choices(ALBUM_CHOICES)

    assert _press(detail, Qt.Key.Key_A, _NO_MODIFIER) is False   # 浏览态：不弹
    assert detail.album_picker.isVisible() is False

    detail.set_state(DetailState.ORGANIZE)
    assert _press(detail, Qt.Key.Key_A) is True
    assert detail.album_picker.isVisible() is True


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_album_picker_asks_for_data_before_opening(detail: Detail) -> None:
    asked = _collect(detail.album_picker_open_requested)
    detail.set_state(DetailState.ORGANIZE)

    assert detail.open_album_picker() is False    # 没数据 → 不弹空框
    assert asked == [None]

    detail.set_album_choices(ALBUM_CHOICES)
    assert detail.open_album_picker() is True
    assert detail.album_picker.isVisible() is True


def test_album_choices_follow_the_pushed_data(detail: Detail) -> None:
    detail.set_album_choices(ALBUM_CHOICES, current="al-2")

    assert detail.album_choices() == list(ALBUM_CHOICES)
    assert detail.album_picker.current_album_id() == "al-2"


def test_album_name_lands_on_the_hud_button(detail: Detail) -> None:
    detail.set_album_name("旅行")

    assert detail.album_name == "旅行"
    assert detail.album_button.text() == "Album: 旅行"

    detail.set_album_name(None)
    assert detail.album_name == ""
    assert detail.album_button.text() == "Album"


def test_album_choices_echo_the_current_membership(detail: Detail) -> None:
    """浮层的勾选集来自数据面：一张图可以同时在多个相册里。"""
    detail.set_album_choices(ALBUM_CHOICES, current="al-1", members=["al-2"])

    assert detail.album_picker.checked_album_ids() == ["al-2"]
    assert detail.album_picker.current_album_id() == "al-1"

    detail.album_picker.set_checked(["al-1", "al-2"])
    assert detail.album_picker.checked_album_ids() == ["al-1", "al-2"]


def test_album_names_count_the_extra_memberships(detail: Detail) -> None:
    """按钮只放第一个相册名，其余用 ``+N`` 收住（tooltip 里有全量）。"""
    detail.set_album_names(["旅行", "工作", "精选"])

    assert detail.album_names == ["旅行", "工作", "精选"]
    assert detail.album_name == "旅行"
    assert detail.album_button.text() == "Album: 旅行 +2"
    assert "工作 / 精选" in detail.album_button.toolTip()


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_confirming_the_picker_reports_the_checked_set(detail: Detail) -> None:
    wanted = _collect(detail.album_membership_requested)
    detail.set_album_choices(ALBUM_CHOICES, current="al-1", members=["al-1"])
    detail.set_state(DetailState.ORGANIZE)
    detail.open_album_picker()

    detail.album_picker.set_checked(["al-1", "al-2"])
    assert detail.album_picker.confirm() is True

    assert wanted == [["al-1", "al-2"]]
    assert detail.album_picker.isVisible() is False


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_confirming_without_changes_reports_nothing(detail: Detail) -> None:
    """纯粹弹出又确认 = 空操作，不该惊动服务层。"""
    wanted = _collect(detail.album_membership_requested)
    detail.set_album_choices(ALBUM_CHOICES, current="al-1", members=["al-1"])
    detail.set_state(DetailState.ORGANIZE)
    detail.open_album_picker()

    assert detail.album_picker.confirm() is False
    assert wanted == []


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_leaving_organize_closes_the_album_picker(detail: Detail) -> None:
    detail.set_album_choices(ALBUM_CHOICES)
    detail.set_state(DetailState.ORGANIZE)
    detail.open_album_picker()
    assert detail.album_picker.isVisible() is True

    detail.set_state(DetailState.BROWSE)
    assert detail.album_picker.isVisible() is False


def test_escape_leaves_the_tag_input_before_anything_else(
        detail: Detail, monkeypatch: pytest.MonkeyPatch) -> None:
    """vim 的「先出插入模式」：输入框里按 Esc 只退出输入，不切态、不关页。"""
    closed = _collect(detail.close_requested)
    detail.set_state(DetailState.ORGANIZE)
    # 「焦点在输入框里」由 leave_tag_input 判定（那需要真窗口焦点，离屏下
    # 不稳定）；这里只要钉住它的出口：Esc 被它接走，页面不动。
    monkeypatch.setattr(detail, "leave_tag_input", lambda: True)

    assert _press(detail, Qt.Key.Key_Escape) is True
    assert detail.state is DetailState.ORGANIZE
    assert detail.panel.isHidden() is True
    assert closed == []


def test_leave_tag_input_is_inert_without_focus_in_the_input(
        detail: Detail) -> None:
    """焦点不在输入框里时它什么都不做（Esc 继续走后面的层级）。"""
    assert detail.leave_tag_input() is False
    detail.hide()


# ---------------------------------------------------------------------------
# trace 日志：每个按键都留下「落到谁身上 / 怎么处理的」
# ---------------------------------------------------------------------------
def test_every_key_leaves_a_trace_record(detail: Detail, caplog) -> None:
    """默认静音，但把级别开到 TRACE 就能看清按键是怎么被处理的。"""
    caplog.set_level(TRACE, logger="albuswall.ui.window.detail")

    assert _press(detail, Qt.Key.Key_Right) is True

    messages = [
        record.getMessage() for record in caplog.records
        if record.name == "albuswall.ui.window.detail"
    ]
    assert any("navigate next" in line for line in messages), messages
    assert any("handled=True" in line for line in messages), messages


def test_closing_the_page_leaves_a_trace_record(detail: Detail, caplog) -> None:
    caplog.set_level(TRACE, logger="albuswall.ui.window.detail")

    assert _press(detail, Qt.Key.Key_Q) is True

    messages = [
        record.getMessage() for record in caplog.records
        if record.name == "albuswall.ui.window.detail"
    ]
    assert any("closing the page" in line for line in messages), messages


# ---------------------------------------------------------------------------
# 可配置：键层是一张「动作 → 一组键」的表
# ---------------------------------------------------------------------------
def test_the_built_in_table_matches_the_shipped_defaults() -> None:
    """视图的内置默认与 ``[detail]`` 的预声明默认必须一致（防漂移）。"""
    from albuswall.configue.bootstrap import DETAIL_KEY_DEFAULTS
    from albuswall.ui.keymap import KeyBindings

    shipped = {
        action: KeyBindings.from_text(text).texts
        for action, text in DETAIL_KEY_DEFAULTS
    }
    built_in = {
        **detail_module.DEFAULT_KEY_BINDINGS,
        **detail_module.DEFAULT_EDIT_ACTION_BINDINGS,
    }
    assert shipped == built_in


def test_the_default_table_binds_the_documented_keys(detail: Detail) -> None:
    assert detail.key_bindings()["next"] == ("Right", "Down", "PgDown", "L", "J")
    assert detail.key_bindings()["previous"] == ("Left", "Up", "PgUp", "H", "K")
    assert detail.key_bindings()["album"] == ("A",)


def test_a_configured_action_replaces_its_default_keys(detail: Detail) -> None:
    detail.set_key_bindings({"next": ("N",), "previous": ("P",)})

    assert _press(detail, Qt.Key.Key_N) is True
    assert detail.current_navigation_id() == "u-2"
    assert _press(detail, Qt.Key.Key_P) is True
    assert detail.current_navigation_id() == "u-1"

    # 被替换掉的默认键不再翻页（这一项只有配置给的那几个键）
    assert _press(detail, Qt.Key.Key_Right) is False
    assert detail.current_navigation_id() == "u-1"


def test_several_keys_can_drive_one_action(detail: Detail) -> None:
    detail.set_key_bindings({"next": ("N", "Space")})

    for key in (Qt.Key.Key_N, Qt.Key.Key_Space):
        detail.set_navigation_current("u-1")
        assert _press(detail, key) is True
        assert detail.current_navigation_id() == "u-2"


def test_an_empty_list_unbinds_an_action(detail: Detail) -> None:
    wanted = _collect(detail.favorite_toggle_requested)
    detail.set_key_bindings({"favorite": ()})

    assert _press(detail, Qt.Key.Key_F) is False
    assert wanted == []
    assert detail.key_bindings()["favorite"] == ()


def test_untouched_actions_keep_their_defaults(detail: Detail) -> None:
    detail.set_key_bindings({"next": ("N",)})

    assert _press(detail, Qt.Key.Key_V) is True          # organize 仍是默认的 v
    assert detail.state is DetailState.ORGANIZE


def test_an_unknown_action_name_is_reported(detail: Detail) -> None:
    assert detail.set_key_bindings({"nope": ("N",)}) == ["nope"]
    # 认不出的动作被忽略，其余照旧
    assert detail.key_bindings()["next"] == ("Right", "Down", "PgDown", "L", "J")


def test_keys_the_page_cannot_own_are_skipped_with_a_warning(
        detail: Detail, caplog) -> None:
    """``Ctrl+N`` 归快捷键系统、``G, G`` 是要攒状态的和弦 —— 这一层都不接。"""
    caplog.set_level(TRACE, logger="albuswall.ui.window.detail")

    detail.set_key_bindings({"next": ("Ctrl+N", "G, G", "N")})

    assert detail.key_bindings()["next"] == ("Ctrl+N", "G, G", "N")  # 原样记住
    assert _press(detail, Qt.Key.Key_N) is True                      # 只有 N 生效
    assert _press(
        detail, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier) is False
    warnings = [r.getMessage() for r in caplog.records
                if r.levelname == "WARNING"]
    assert any("Ctrl+N" in line for line in warnings), warnings
    assert any("G, G" in line for line in warnings), warnings


def test_resetting_the_table_restores_the_built_in_keys(detail: Detail) -> None:
    detail.set_key_bindings({"next": ("N",)})

    assert detail.set_key_bindings(None) == []
    assert _press(detail, Qt.Key.Key_Right) is True
    assert detail.current_navigation_id() == "u-2"


def test_shift_distinguishes_first_and_last(detail: Detail) -> None:
    """``G`` 与 ``Shift+G`` 是同一颗键的两种按法，默认分别绑到首 / 尾。"""
    assert _press(
        detail, Qt.Key.Key_G, Qt.KeyboardModifier.ShiftModifier) is True
    assert detail.current_navigation_index() == 2
    assert _press(detail, Qt.Key.Key_G) is True
    assert detail.current_navigation_index() == 0


def test_edit_state_letters_are_configurable_too(detail: Detail) -> None:
    asked = _collect(detail.edit_action_requested)
    wanted = _collect(detail.favorite_toggle_requested)
    detail.set_key_bindings({"crop": ("K",), "filter": ()})
    detail.set_state(DetailState.EDIT)

    assert _press(detail, Qt.Key.Key_K) is True
    assert asked == ["crop"]

    # filter 被解绑 → 编辑态不再认 f，于是落到与状态无关的命令表（收藏）
    assert _press(detail, Qt.Key.Key_F) is True
    assert asked == ["crop"]
    assert wanted == [True]
