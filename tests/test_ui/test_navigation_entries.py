# test_navigation_entries: 各 UI 的操作入口（navigation_context）一致性。

"""每个视图实现 ``navigation_context()``，把自己的操作声明成动作表。

本模块逐类验证「入口」是**真实可用**的：

1. **声明合法**：id 前缀属于上下文、键位可解析、处理函数可调用（机制层
   已在构造时校验，这里确保视图都走同一套构造）；
2. **与既有键层对齐**：详情页基线表 == :data:`DEFAULT_KEY_BINDINGS`、
   编辑态覆盖表 == :data:`DEFAULT_EDIT_ACTION_BINDINGS`（迁移期不能漂移）；
3. **模式分层**：``edit`` 覆盖表里 ``a`` / ``f`` 覆盖基线的 album / favorite；
4. **入口有效**：处理函数真的走到既有的信号 / 按钮出口，而不是空壳。
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _collect(signal: Any) -> list[Any]:
    """把信号载荷收集进列表；无参信号记一个 ``None``。"""
    seen: list[Any] = []

    def record(*payload: Any) -> None:
        seen.append(payload[0] if len(payload) == 1 else (payload or None))

    signal.connect(record)
    return seen


def _keys(item) -> list[str]:
    return [str(key) for key in item.keys]


# ---------------------------------------------------------------------------
# 声明合法性（所有视图共用的不变量）
# ---------------------------------------------------------------------------
@pytest.fixture
def views(qapp):
    """一组最小可用的视图实例（不接 presenter / 容器）。"""
    from albuswall.ui.window.album import Album
    from albuswall.ui.window.album_picker import AlbumPickerPopup
    from albuswall.ui.window.detail import Detail
    from albuswall.ui.window.menu import Menu
    from albuswall.ui.window.panel import InformationPanel
    from albuswall.ui.window.settings_page import SettingsPage
    from albuswall.ui.window.source import IngestSource
    from albuswall.ui.window.tagbar import TagBar
    from albuswall.ui.window.titlebar import TitleBar

    created = [
        Album(), IngestSource(), Detail(), SettingsPage(), TagBar(),
        AlbumPickerPopup(), InformationPanel(), TitleBar(), Menu(),
    ]
    yield created
    for view in created:
        view.deleteLater()


def test_every_context_declares_ids_handlers_and_modes(views):
    for view in views:
        ctx = view.navigation_context()
        prefix = f"{ctx.name}."
        assert ctx.name
        for item in ctx.table().actions:
            assert item.id.startswith(prefix), (type(view).__name__, item.id)
            assert callable(item.handler)
        for mode_name, mode_table in ctx.modes.items():
            assert mode_name
            for item in mode_table.actions:
                assert item.id.startswith(prefix), (type(view).__name__, item.id)


def test_window_root_context_declares_esc_and_pages(qapp):
    from albuswall.ui.window.window import Window

    window = Window()
    try:
        ctx = window.navigation_context()
        assert ctx.name == "window"
        actions = {item.id: item for item in ctx.table().actions}
        for action_id in (
                "window.esc", "window.close_overlay", "window.album",
                "window.source", "window.settings", "window.fullscreen",
                "window.close_layer", "window.focus_content"):
            assert action_id in actions
        # Esc 与 Shift+Esc 是导航键：必须显式认领
        assert actions["window.esc"].claim_navigation is True
        assert actions["window.close_overlay"].claim_navigation is True
        # 页面切换有默认键（Alt+…），可从窗口初始态直接打开各页
        assert [str(key) for key in actions["window.album"].keys] == ["Alt+A"]
        assert [str(key) for key in actions["window.source"].keys] == ["Alt+S"]
        assert [str(key) for key in actions["window.settings"].keys] == ["Alt+P"]
        # 根表不认领导航键的那几条
        assert actions["window.fullscreen"].claim_navigation is False
    finally:
        window.deleteLater()


# ---------------------------------------------------------------------------
# 详情页：基线 / 编辑态覆盖 / 模式状态
# ---------------------------------------------------------------------------
def test_detail_baseline_matches_legacy_key_layer(qapp):
    from albuswall.ui.window.detail import (
        DEFAULT_EDIT_ACTION_BINDINGS,
        DEFAULT_KEY_BINDINGS,
        Detail,
    )

    detail = Detail()
    try:
        ctx = detail.navigation_context()
        baseline = {item.id: item for item in ctx.baseline.actions}
        for name, texts in DEFAULT_KEY_BINDINGS.items():
            action_id = f"detail.{name}"
            assert action_id in baseline, action_id
            assert _keys(baseline[action_id]) == list(texts)

        edit = {item.id: item for item in ctx.modes["edit"].actions}
        for name, texts in DEFAULT_EDIT_ACTION_BINDINGS.items():
            action_id = f"detail.edit.{name}"
            assert action_id in edit, action_id
            assert _keys(edit[action_id]) == list(texts)
    finally:
        detail.deleteLater()


def test_detail_edit_mode_overrides_album_and_favorite(qapp):
    from albuswall.ui.keymap import KeySequence
    from albuswall.ui.window.detail import Detail

    detail = Detail()
    try:
        ctx = detail.navigation_context()
        # 基线：a = 相册浮层，f = 收藏
        assert ctx.lookup("browse", KeySequence.parse("A")).id == "detail.album"
        assert ctx.lookup("browse", KeySequence.parse("F")).id == "detail.favorite"
        # 编辑态：同一把键换成 adjust / filter（覆盖表赢）
        assert ctx.lookup("edit", KeySequence.parse("A")).id == "detail.edit.adjust"
        assert ctx.lookup("edit", KeySequence.parse("F")).id == "detail.edit.filter"
        # 没被覆盖的动作照常在
        assert ctx.lookup("edit", KeySequence.parse("V")).id == "detail.organize"
    finally:
        detail.deleteLater()


def test_detail_navigation_mode_follows_state(qapp):
    from albuswall.ui.window.detail import Detail
    from albuswall.ui.window.detail_status_bar import DetailState

    detail = Detail()
    try:
        assert detail.navigation_mode == "browse"
        detail.set_state(DetailState.EDIT)
        assert detail.navigation_mode == "edit"
        detail.set_state(DetailState.ORGANIZE)
        assert detail.navigation_mode == "organize"
    finally:
        detail.deleteLater()


def test_detail_entries_use_existing_exits(qapp):
    from albuswall.ui.window.detail import Detail
    from albuswall.ui.window.detail_status_bar import DetailState

    detail = Detail()
    try:
        context = detail.navigation_context()
        closed = _collect(detail.close_requested)
        assert context.find("detail.close").handler() is True
        assert len(closed) == 1

        # ``i`` 开关信息面板：入口与点按钮同一条路径
        assert context.find("detail.information").handler() is True
        assert detail.information_button.isChecked() is True

        edits = _collect(detail.edit_action_requested)
        detail.set_state(DetailState.EDIT)
        context.find("detail.edit.crop").handler()
        assert edits == ["crop"]
    finally:
        detail.deleteLater()


# ---------------------------------------------------------------------------
# 相册页 / 导入源页
# ---------------------------------------------------------------------------
def test_album_entries_emit_close_and_clicks(qapp):
    from albuswall.ui.window.album import Album

    page = Album()
    try:
        context = page.navigation_context()
        closed = _collect(page.close_requested)
        clicked = _collect(page.add_button.clicked)

        assert context.find("album.close").handler() is True
        assert closed == [None]
        context.find("album.new").handler()
        # PySide6 把 ``clicked(bool)`` 当成可省略实参的信号：只关心「点了一次」
        assert len(clicked) == 1
        assert context.find("album.close").claim_navigation is True
    finally:
        page.deleteLater()


def test_source_entries_emit_close_and_clicks(qapp):
    from albuswall.ui.window.source import IngestSource

    page = IngestSource()
    try:
        context = page.navigation_context()
        closed = _collect(page.close_requested)
        clicked = _collect(page.add_button.clicked)

        assert context.find("source.close").handler() is True
        assert closed == [None]
        context.find("source.add").handler()
        assert len(clicked) == 1
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# 相册选择浮层
# ---------------------------------------------------------------------------
def test_picker_entries_move_and_toggle(qapp):
    from albuswall.ui.window.album_picker import AlbumPickerPopup

    popup = AlbumPickerPopup()
    try:
        popup.set_albums([("u-1", "One"), ("u-2", "Two")], current="u-1")
        confirmed = _collect(popup.albums_confirmed)
        context = popup.navigation_context()

        assert context.find("picker.next").handler() is True
        assert popup.current_album_id() == "u-2"
        # 到头停住，不环绕
        assert context.find("picker.next").handler() is True
        assert popup.current_album_id() == "u-2"
        assert context.find("picker.previous").handler() is True
        assert popup.current_album_id() == "u-1"

        # Space 勾上当前行（浮层是多选：勾选集就是这张图的归属）
        assert context.find("picker.toggle").handler() is True
        assert popup.checked_album_ids() == ["u-1"]

        assert context.find("picker.activate").handler() is True
        assert confirmed == [["u-1"]]
    finally:
        popup.deleteLater()


# ---------------------------------------------------------------------------
# 设置页：两种模式
# ---------------------------------------------------------------------------
def test_settings_page_modes_and_entries(qapp):
    from albuswall.ui.keymap import KeySequence
    from albuswall.ui.utils import widget_state
    from albuswall.ui.window.settings_page import SettingMode, SettingsPage

    page = SettingsPage()
    try:
        context = page.navigation_context()
        assert context.mode_names() == ("normal", "edit")
        assert page.mode is SettingMode.NORMAL
        assert page.navigation_mode == "normal"

        page.set_mode(SettingMode.EDIT)
        assert page.navigation_mode == "edit"
        assert widget_state(page) == "edit"
        page.set_mode("normal")
        assert page.mode is SettingMode.NORMAL

        assert context.find("settings.search").keys == (KeySequence.parse("/"),)
        assert context.find("settings.close").claim_navigation is True
        assert context.lookup("edit", KeySequence.parse("Q")).id == "settings.close"
        # 撤销 / 重做：裸 U / Shift+U（Ctrl+Z 会被行内编辑器抢走）
        assert context.find("settings.undo").keys == (KeySequence.parse("U"),)
        assert context.find("settings.redo").keys == (
            KeySequence.parse("Shift+U"),)
        assert context.lookup("normal", KeySequence.parse("U")).id == (
            "settings.undo")
    finally:
        page.deleteLater()


def test_settings_page_enter_opens_the_editor_and_switches_mode(qapp):
    """``settings.edit_current`` 真的把编辑器开出来，并切到 ``edit`` 模式。

    回归点：``GridTable`` 覆写 ``edit()`` 之后，页面里那句 ``view.edit(index)``
    抛 ``TypeError: missing 2 required positional arguments`` —— ``Enter`` 于是
    变成了"日志里一串 traceback，屏幕上什么都不发生"。
    """
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractItemView

    from albuswall.ui.setting import SettingEntry
    from albuswall.ui.window.settings_page import SettingMode, SettingsPage

    page = SettingsPage()
    page.view.set_entries([SettingEntry(
        name="ui.theme", section="ui", key="theme", value="default",
        type_name="str", file="config.ini", loaded=True,
    )])
    page.show()
    try:
        grid = page.view.list_view
        grid.setCurrentIndex(page.view.model.index(
            page.view.model.row_of("ui.theme"), 0))
        grid.setFocus(Qt.FocusReason.OtherFocusReason)
        qapp.processEvents()

        assert page.edit_current_row() is True
        assert page.mode is SettingMode.EDIT
        assert grid.state() == QAbstractItemView.State.EditingState
        editor = page.view.delegate.open_editor
        assert editor is not None

        # 焦点离开编辑器（= 用户改完去看别处）→ 提交 + 关编辑器 → 模式自己回来
        seen: list[tuple[str, object]] = []
        page.view.value_edited.connect(
            lambda name, value: seen.append((name, value)))
        editor.setText("light")
        page.view.search_edit.setFocus()
        QTest.qWait(50)                     # 提交是推迟一拍判断的（见委托）
        assert seen == [("ui.theme", "light")]
        assert page.mode is SettingMode.NORMAL
    finally:
        page.view.delegate.components.clear()
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_settings_page_undo_and_redo_emit_intents(qapp):
    """``U`` / ``Shift+U`` 的入口只发意图（历史与重放在 presenter 里）。"""
    from albuswall.ui.window.settings_page import SettingsPage

    page = SettingsPage()
    try:
        undos = _collect(page.view.undo_requested)
        redos = _collect(page.view.redo_requested)
        context = page.navigation_context()

        assert context.find("settings.undo").handler() is True
        assert context.find("settings.redo").handler() is True
        assert undos == [None]
        assert redos == [None]
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# 标签栏 / 信息面板 / 标题栏 / 菜单 / 搜索栏
# ---------------------------------------------------------------------------
def test_tagbar_entries_emit_tag_intents(qapp):
    from albuswall.ui.window.tagbar import TagBar

    tagbar = TagBar()
    try:
        context = tagbar.navigation_context()
        created = _collect(tagbar.tag_create_requested)

        # 没有选中节点时：重命名 / 删除不认领
        assert context.find("tags.rename").handler() is False
        assert context.find("tags.delete").handler() is False
        # 新建根标签总是可以
        assert context.find("tags.create").handler() is True
        assert created == [""]
        assert context.find("tags.create_root").handler() is True
        assert created == ["", ""]
    finally:
        tagbar.deleteLater()


def test_information_panel_entries_close(qapp):
    from albuswall.ui.window.panel import InformationPanel

    panel = InformationPanel()
    try:
        context = panel.navigation_context()
        closed = _collect(panel.close_requested)
        assert context.find("info.close").handler() is True
        assert closed == [None]
    finally:
        panel.deleteLater()


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_titlebar_and_menu_entries(qapp):
    from albuswall.ui.window.menu import Menu
    from albuswall.ui.window.titlebar import TitleBar

    titlebar = TitleBar()
    menu = Menu()
    try:
        tb_ctx = titlebar.navigation_context()
        ids = {item.id for item in tb_ctx.table().actions}
        assert ids == {"titlebar.album", "titlebar.search", "titlebar.menu"}
        assert tb_ctx.find("titlebar.search").handler() is True

        menu_ctx = menu.navigation_context()
        ids = {item.id for item in menu_ctx.table().actions}
        assert ids == {"menu.source", "menu.settings", "menu.exit"}
        # 触发菜单项本身不抛错（真正的接线在窗口层）
        menu_ctx.find("menu.settings").handler()
    finally:
        titlebar.deleteLater()
        menu.deleteLater()


@pytest.mark.headless  # 会显示窗口：默认跳过（见 conftest.py）
def test_search_bar_entries_gate_on_suggestions(qapp):
    from PySide6.QtWidgets import QPushButton, QWidget

    from albuswall.ui.keymap import KeySequence
    from albuswall.ui.widgets import FloatingSearchBar

    host = QWidget()
    target = QWidget(host)
    placeholder = QPushButton(target)
    bar = FloatingSearchBar(
        widget_parent=host, target=target, placeholder=placeholder)
    try:
        context = bar.navigation_context()
        # 建议列表没开：方向键 / 回车都不认领（让给控件 / 页面）
        assert context.lookup(None, KeySequence.parse("Down")) is None
        assert context.find("search.next").handler() is False

        # 打开搜索栏：``/`` 动作 + Esc 阶梯
        assert context.find("search.open").handler() is True
        assert bar.is_expanded is True
        assert context.find("search.close").handler() is True
        assert bar.is_expanded is False
        # 已经收起：Esc 不再认领
        assert context.find("search.close").handler() is False
    finally:
        bar.deleteLater()
        host.deleteLater()


# ---------------------------------------------------------------------------
# 状态机与 dump（各部分自己的状态）
# ---------------------------------------------------------------------------
def test_state_dumps_are_available(qapp):
    from albuswall.ui.window.album_picker import AlbumPickerPopup
    from albuswall.ui.window.detail import Detail
    from albuswall.ui.window.panel import InformationPanel
    from albuswall.ui.window.settings_page import SettingsPage
    from albuswall.ui.window.source import IngestSource
    from albuswall.ui.window.tagbar import TagBar

    detail = Detail()
    settings = SettingsPage()
    source = IngestSource()
    tagbar = TagBar()
    panel = InformationPanel()
    picker = AlbumPickerPopup()
    try:
        assert "detail.mode=browse" in detail.dump_state()
        assert "settings.mode=normal" in settings.dump_state()
        assert "source.form=list" in source.dump_state()
        assert "tags.popup=closed" in tagbar.dump_state()
        assert "info.panel=hidden" in panel.dump_state()
        assert "picker.popup=closed" in picker.dump_state()

        detail.set_state("edit")
        assert "detail.mode=edit" in detail.dump_state()
        settings.set_mode("edit")
        assert "settings.mode=edit" in settings.dump_state()
    finally:
        for view in (detail, settings, source, tagbar, panel, picker):
            view.deleteLater()


def test_modal_contexts_declare_absorb(qapp):
    from albuswall.ui.window.album_picker import AlbumPickerPopup
    from albuswall.ui.window.panel import InformationPanel
    from albuswall.ui.window.tagbar import TagBar

    panel = InformationPanel()
    picker = AlbumPickerPopup()
    tagbar = TagBar()
    try:
        # 盖住画面的模态层：没绑的键不往底层页交代
        assert panel.navigation_context().absorb is True
        assert picker.navigation_context().absorb is True
        # 页面内的子面板不吸收：标签树没认的键继续往页面找
        assert tagbar.navigation_context().absorb is False
    finally:
        panel.deleteLater()
        picker.deleteLater()
        tagbar.deleteLater()


# ---------------------------------------------------------------------------
# 内容页 / 设置页新增入口
# ---------------------------------------------------------------------------
def test_content_page_declares_slash_search(qapp):
    from albuswall.ui.keymap import KeySequence
    from albuswall.ui.window.content import Content

    content = Content()
    try:
        ctx = content.navigation_context()
        assert ctx.find("content.search").keys == (KeySequence.parse("/"),)
        requested = _collect(content.search_requested)
        assert ctx.find("content.search").handler() is True
        assert requested == [None]
    finally:
        content.deleteLater()


def test_settings_normal_mode_declares_row_actions(qapp):
    from albuswall.ui.keymap import KeySequence
    from albuswall.ui.window.settings_page import SettingsPage

    page = SettingsPage()
    try:
        ctx = page.navigation_context()
        assert ctx.find("settings.next_row").keys == (KeySequence.parse("J"),)
        assert ctx.find("settings.previous_row").keys == (KeySequence.parse("K"),)
        assert ctx.find("settings.edit_current").keys == (
            KeySequence.parse("Enter"),)
        # Esc 留给表格 / 搜索框自己的阶梯，``settings.close`` 只认 Q
        assert KeySequence.parse("Escape") not in ctx.find(
            "settings.close").keys
    finally:
        page.deleteLater()


def test_album_entries_declare_rename_and_delete(qapp):
    from albuswall.ui.window.album import Album

    page = Album()
    try:
        ctx = page.navigation_context()
        assert ctx.find("album.rename").keys[0].text == "E"
        assert ctx.find("album.delete") is not None
        deleted = _collect(page.delete_requested)
        assert ctx.find("album.delete").handler() is True
        assert deleted == [None]
    finally:
        page.deleteLater()


def test_content_declares_tag_and_album_entries(qapp):
    from albuswall.ui.window.content import Content

    content = Content()
    try:
        ctx = content.navigation_context()
        tags = _collect(content.tag_input_requested)
        albums = _collect(content.album_move_requested)
        assert ctx.find("content.tag_input").handler() is True
        assert ctx.find("content.album_move").handler() is True
        assert tags == [None]
        assert albums == [None]
    finally:
        content.deleteLater()
