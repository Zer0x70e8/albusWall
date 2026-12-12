# test_setting_view: the settings form (grid + search jump + edit intent).

"""``ui/setting/view.py``：把行塞进去、按关键字筛、回车跳到第一个命中。

视图是**被动**的：它不认识配置器，也不需要 presenter —— 直接
``set_entries()`` 就能测。这些用例因此只看「用户看到的计数 / 选中 / 焦点」，
以及"改了值之后视图中继一条意图信号"这一条边（写回本身在 presenter 测）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QLineEdit,
    QTableView,
)

from albuswall.ui.setting import DataRole, LayoutRole, SettingEntry, SettingView

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


def drop_page(page, qapp) -> None:
    """确定性地拆掉一个页面。

    设置页里挂着栅格委托的离屏渲染组件（**没有父对象的 QWidget**，见
    ``as_offscreen_renderer`` 的三条硬约束）。留给解释器退出时 GC 回收，Qt 可能
    在应用对象之后析构它们 —— 表现为 pytest 收尾时 segment fault。所以用例自己
    把页面交给 Qt 删：``deleteLater()`` 要真的派发（``processEvents()`` 不派发
    ``DeferredDelete``），否则等于没删。
    """
    delegate = getattr(page.list_view, "render_delegate", None)
    if delegate is not None:
        for component in delegate.components.values():
            component.widget.deleteLater()
        delegate.components.clear()
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def entry(name: str, value: object = "", *, section: str = "ui") -> SettingEntry:
    """造一条设置行（段 + 键由名字切出来）。"""
    return SettingEntry(
        name=name,
        section=section,
        key=name.split(".", 1)[-1],
        value=value,
        type_name="str",
        file="config.ini",
        loaded=True,
    )


@pytest.fixture
def rows() -> list[SettingEntry]:
    """两段三行，够测"段标题 + 行"的计数与跳转。"""
    return [
        entry("ui.theme", "default"),
        entry("ui.language", "en_US"),
        entry("log.level", "DEBUG", section="log"),
    ]


@pytest.fixture
def view(qapp, rows, ensure_visible):
    """装好三行的设置页（离屏显示：焦点断言需要窗口真的"在屏幕上"）。

    收尾交给 :func:`drop_page`（见那里关于离屏渲染组件为什么必须确定性销毁）。
    """
    page = SettingView()
    page.resize(720, 480)
    page.set_entries(rows)
    ensure_visible(page)
    yield page
    drop_page(page, qapp)


# ===========================================================================
# 版面骨架
# ===========================================================================
def test_page_has_a_search_box_and_a_grid(view):
    assert isinstance(view.search_edit, QLineEdit)
    assert isinstance(view.list_view, QTableView)       # 栅格委托要 QTableView
    assert view.list_view.model() is view.model
    assert view.objectName() == "SettingSetting"


def test_entries_are_reported_back(view, rows):
    assert view.entries == tuple(rows)
    assert view.model.match_count == 3


def test_labels_report_the_counts(view):
    """概览（段数 · 条数）走标题栏，状态行留在这页（见 SettingView.summary_text）。"""
    assert view.summary_text == "2 sections · 3 settings"
    assert view.status_label.text() == "3 settings"


# ===========================================================================
# 搜索：输入即过滤
# ===========================================================================
def test_typing_filters_the_list_and_updates_the_counts(view):
    view.set_search_text("theme")

    assert view.model.match_count == 1
    assert view.summary_text == "1 sections · 1 settings"
    assert view.status_label.text() == "1/3 matched"
    assert view.current_entry().name == "ui.theme"


def test_search_text_is_trimmed_to_the_model_query(view):
    view.set_search_text("  level  ")

    assert view.search_text == "  level  "
    assert view.model.query == "  level  "       # 原样保存，分词在纯函数里做
    assert [item.name for item in view.model.visible_entries] == ["log.level"]


def test_a_query_with_no_hit_selects_nothing(view):
    view.set_search_text("nothing-matches-this")

    assert view.model.match_count == 0
    assert view.current_entry() is None
    assert view.status_label.text() == "No match"


def test_clearing_the_query_restores_every_row(view):
    view.set_search_text("theme")
    view.set_search_text("")

    assert view.model.match_count == 3
    assert view.status_label.text() == "3 settings"


# ===========================================================================
# 跳转：回车把焦点交给列表并停在第一个命中行
# ===========================================================================
def test_enter_jumps_to_the_first_match(view):
    view.set_search_text("level")

    assert view.jump_to_first_match() is True
    # 键盘焦点真的进了列表（跨窗口激活的 hasFocus 在离屏平台不可靠，
    # 所以按"本控件树的焦点落点"判）
    assert view.focusWidget() is view.list_view
    assert view.current_entry().name == "log.level"


def test_enter_with_no_match_does_not_jump(view):
    view.set_search_text("nothing-matches-this")

    assert view.jump_to_first_match() is False
    assert view.focusWidget() is not view.list_view


def test_the_selected_row_follows_the_filter(view):
    view.set_search_text("language")
    selected = view.list_view.currentIndex()
    assert view.model.entry_at(selected.row()).name == "ui.language"


# ===========================================================================
# Esc 的两层语义
# ===========================================================================
def _press(widget, key: Qt.Key) -> None:
    """把一个按键事件喂给控件（走它的 keyPressEvent）。"""
    event = QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    widget.keyPressEvent(event)


def test_escape_in_the_search_box_clears_the_query_first(view):
    view.set_search_text("theme")
    view.search_edit.setFocus()

    _press(view.search_edit, Qt.Key.Key_Escape)

    assert view.search_text == ""
    assert view.model.match_count == 3


def test_escape_in_the_grid_goes_back_to_the_search_box(view):
    view.list_view.setFocus()

    _press(view.list_view, Qt.Key.Key_Escape)

    assert view.focusWidget() is view.search_edit


# ===========================================================================
# 页头 / 脏标记
# ===========================================================================
def test_reload_button_emits_the_intent(qapp, rows):
    page = SettingView()
    page.set_entries(rows)
    seen: list[int] = []
    page.reload_requested.connect(lambda: seen.append(1))

    page.reload_button.click()

    assert seen == [1]


def test_dirty_rows_are_reported_by_the_page(qapp, rows):
    dirty = SettingEntry(
        name="ui.theme", section="ui", key="theme", value="dark",
        type_name="str", file="config.ini", loaded=True, dirty=True,
    )
    page = SettingView()
    page.set_entries([dirty])

    # 注解行（类型 / 文件 / unsaved）这一版没进表格；页面只保证把脏标记原样
    # 交出去，等行里加回第二行时直接读它。
    assert page.entries[0].dirty is True
    assert page.entries[0].value_text == "dark"


# ===========================================================================
# 焦点落点 / 空页
# ===========================================================================
def test_focus_first_lands_on_the_search_box(view):
    assert view.focus_first() is True
    assert view.focusWidget() is view.search_edit


def test_focus_first_reports_false_when_there_is_nothing_to_show(qapp):
    page = SettingView()
    page.set_entries([])

    assert page.focus_first() is False
    assert page.status_label.text() == "No settings to show"


# ===========================================================================
# 改值：视图只中继意图（写回在 presenter）
# ===========================================================================
def _value_point(page, row: int):
    """某一行**值槽**的中心点（视口坐标）。"""
    index = page.model.index(row, 0)
    rect = page.list_view.visualRect(index)
    layout = index.data(LayoutRole)
    spec = next(spec for spec in layout if spec.field == "value")
    return page.delegate.spec_rect(rect, spec, page.delegate.row_units(layout)).center()


def test_the_page_relays_the_edit_intent(view):
    seen: list[tuple[str, object]] = []
    view.value_edited.connect(lambda name, value: seen.append((name, value)))

    index = view.model.index(view.model.row_of("ui.theme"), 0)
    data = dict(index.data(DataRole))
    data["value"] = "light"
    assert view.model.setData(index, data, DataRole)

    assert seen == [("ui.theme", "light")]


def test_clicking_a_value_opens_the_editor_on_that_subpart(qapp, rows, ensure_visible):
    """点值 → 委托在那个子部件上开真编辑器（几何与格子重合，见委托文档）。"""
    page = SettingView()
    page.resize(720, 480)
    page.set_entries(rows)
    ensure_visible(page)
    try:
        row = page.model.row_of("ui.theme")
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, row))

        assert page.list_view.state() == QAbstractItemView.State.EditingState
        assert page.delegate.edit_spec is not None
        assert page.delegate.open_editor is not None
        page.list_view.closeEditor(page.delegate.open_editor,
                                   QAbstractItemDelegate.EndEditHint.NoHint)
    finally:
        drop_page(page, qapp)


def test_enter_can_open_the_editor_without_a_click(qapp, rows, ensure_visible):
    """键盘路径（设置页的 ``Enter``）走 ``edit_cell``：不开鼠标也能开编辑器。

    回归点：``GridTable`` 覆写了 ``edit()``，于是 Qt 那条 ``edit(index)`` 的便捷
    重载被吃掉 —— 页面里的 ``view.edit(index)`` 曾直接抛
    ``TypeError: missing 2 required positional arguments``，按 ``Enter`` 一点反应
    都没有（只在日志里留一串 traceback）。
    """
    page = SettingView()
    page.resize(720, 480)
    page.set_entries(rows)
    ensure_visible(page)
    try:
        index = page.model.index(page.model.row_of("ui.theme"), 0)
        page.list_view.setCurrentIndex(index)

        assert page.list_view.edit_cell(index) is True

        assert page.list_view.state() == QAbstractItemView.State.EditingState
        assert page.delegate.open_editor is not None
        page.list_view.closeEditor(page.delegate.open_editor,
                                   QAbstractItemDelegate.EndEditHint.NoHint)
    finally:
        drop_page(page, qapp)


def test_edit_cell_on_a_toggle_row_opens_no_editor(qapp, ensure_visible):
    """勾选框那一行没有可编辑子部件：``edit_cell`` 老实返回 ``False``。"""
    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="ui.compact_mode", section="ui", key="compact_mode", value=False,
        type_name="bool", file="config.ini", loaded=True,
    )])
    ensure_visible(page)
    try:
        index = page.model.index(page.model.row_of("ui.compact_mode"), 0)
        assert page.list_view.edit_cell(index) is False
        assert page.list_view.state() != QAbstractItemView.State.EditingState
    finally:
        drop_page(page, qapp)


def test_edit_keeps_the_qt_convenience_signature(view):
    """``edit(index)`` 这条便捷重载必须还在：参数有默认值，调用不炸。"""
    index = view.model.index(view.model.row_of("ui.theme"), 0)
    assert view.list_view.edit(index) is False     # 没有鼠标命中目标 → 不开编辑器


def test_clicking_a_checkbox_toggles_without_an_editor(
        qapp, rows, ensure_visible):
    """勾选框是"点一下直接改值"，不开编辑器 —— 但仍然只发意图。"""
    flag = SettingEntry(
        name="ui.compact_mode", section="ui", key="compact_mode", value=False,
        type_name="bool", file="config.ini", loaded=True,
    )
    page = SettingView()
    page.resize(720, 480)
    page.set_entries([flag])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))

        assert seen == [("ui.compact_mode", True)]
        assert page.list_view.state() != QAbstractItemView.State.EditingState
    finally:
        drop_page(page, qapp)


def test_group_titles_use_the_readable_section_names(view):
    """分组标题是 ``SECTION_TITLES`` 的可读名（``ui`` → ``Interface``），不是段名。"""
    index = view.model.index(0, 0)
    # 标题前面是折叠标记（▾ 展开 / ▸ 收起），标记之后才是可读段名。
    assert index.data(Qt.ItemDataRole.DisplayRole).endswith("Interface")


# ===========================================================================
# 值的组件由声明决定（见 ui/setting/kinds.py）
# ===========================================================================
def test_clicking_a_multi_candidate_row_opens_a_combo_editor(qapp, ensure_visible):
    """候选多于两个 → 下拉：点开是 ``QComboBox``，选一个就交出新值。"""
    from typing import Literal

    from PySide6.QtWidgets import QComboBox

    from albuswall.ui.setting import SettingEntry

    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="ui.mode", section="ui", key="mode", value="calm",
        type_name="Literal['calm', 'loud', 'off']", file="config.ini",
        loaded=True, annotation=Literal["calm", "loud", "off"],
    )])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))
        editor = page.delegate.open_editor

        assert isinstance(editor, QComboBox)
        editor.setCurrentIndex(editor.findText("loud"))
        editor.activated.emit(editor.currentIndex())        # 用户真的选了
        assert seen == [("ui.mode", "loud")]
    finally:
        drop_page(page, qapp)


def test_clicking_a_key_binding_opens_the_key_recorder(qapp, ensure_visible):
    """键位设置（``[viewer]`` 那种"一条键"）点开就是录制控件，录完交出新键。"""
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QKeySequenceEdit

    from albuswall.ui.setting import SettingEntry

    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="viewer.next_asset", section="viewer", key="next_asset",
        value="Ctrl+Alt+N", type_name="KeyBindings", file="config.ini",
        loaded=True, annotation="KeyBindings",
    )])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))
        editor = page.delegate.open_editor

        assert isinstance(editor, QKeySequenceEdit)
        assert editor.keySequence().toString() == "Ctrl+Alt+N"
        editor.setKeySequence(QKeySequence("Ctrl+Shift+X"))
        editor.editingFinished.emit()                  # 录完 = 提交
        # ``KeyBindings`` 是一组键位：写回的永远是那组的 JSON 写法（一条也是数组）
        assert seen == [("viewer.next_asset", '["Ctrl+Shift+X"]')]
    finally:
        drop_page(page, qapp)


def test_each_key_of_a_multi_key_row_has_its_own_recorder(qapp,
                                                        ensure_visible):
    """一组键位 = 一行几个键位格：点第二格录的是**第二条**键，提交时整组写回。

    这条钉的是"多键位不改委托"：同一个 ``KIND_KEYSEQ`` 组件在同一个单元格里出现
    了两次，命中测试 / 编辑几何 / 提交都由委托本来那套逻辑处理。
    """
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QKeySequenceEdit

    from albuswall.ui.setting import SettingEntry

    page = SettingView()
    page.resize(900, 320)
    page.set_entries([SettingEntry(
        name="detail.previous", section="detail", key="previous",
        value=["Left", "Up"], type_name="KeyBindings", file="config.ini",
        loaded=True, annotation="KeyBindings",
    )])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        index = page.model.index(1, 0)
        layout = index.data(LayoutRole)
        rect = page.list_view.visualRect(index)
        units = page.delegate.row_units(layout)
        second = next(spec for spec in layout if spec.field == "value#1")
        point = page.delegate.spec_rect(rect, second, units).center()

        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, point)
        editor = page.delegate.open_editor

        assert isinstance(editor, QKeySequenceEdit)
        assert editor.keySequence().toString() == "Up"      # 点的是第二条
        editor.setKeySequence(QKeySequence("Ctrl+Up"))
        editor.editingFinished.emit()
        assert seen == [("detail.previous", '["Left", "Ctrl+Up"]')]
    finally:
        drop_page(page, qapp)


def test_clicking_a_two_candidate_row_flips_to_the_other_candidate(qapp,
                                                                  ensure_visible):
    """两个候选 = 一个勾选框：点一下就在两个候选之间翻，不开编辑器。"""
    from typing import Literal

    from albuswall.ui.setting import SettingEntry

    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="ui.theme", section="ui", key="theme", value="dark",
        type_name="Literal['dark', 'light']", file="config.ini", loaded=True,
        annotation=Literal["dark", "light"],
    )])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))

        assert seen == [("ui.theme", "light")]
        assert page.list_view.state() != QAbstractItemView.State.EditingState
    finally:
        drop_page(page, qapp)


def test_clicking_an_unset_optional_number_edits_it_with_the_switch(
        qapp, ensure_visible):
    """``int | None`` 的格子是"可禁用数值格"：编辑器里取消勾选 = 值变成 None。"""
    from albuswall.ui.setting import SettingEntry
    from albuswall.ui.setting.fields import NullableNumberField

    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="task.proc", section="task", key="proc", value=4,
        type_name="int | None", file="config.ini", loaded=True,
        annotation=int | None,
    )])
    ensure_visible(page)
    seen: list[tuple[str, object]] = []
    page.value_edited.connect(lambda name, value: seen.append((name, value)))
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))
        editor = page.delegate.open_editor

        assert isinstance(editor, NullableNumberField)
        assert editor.value() == 4
        editor.enable.setChecked(False)          # 取消启用 = 未设
        editor.editingFinished.emit()            # 填完了 → 提交
        assert seen == [("task.proc", None)]
    finally:
        drop_page(page, qapp)


def test_clicking_a_read_only_value_opens_no_editor(qapp, ensure_visible):
    """容器 / 认不出的声明是只读值：点它不开编辑器（写回会被配置器拒绝）。"""
    from albuswall.ui.setting import SettingEntry

    page = SettingView()
    page.resize(720, 320)
    page.set_entries([SettingEntry(
        name="thumb.specs", section="thumb", key="specs",
        value={"small": 128}, type_name="Dict[str, int]", file="config.ini",
        loaded=True, annotation=dict[str, int],
    )])
    ensure_visible(page)
    try:
        QTest.mouseClick(page.list_view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, _value_point(page, 1))

        assert page.delegate.open_editor is None
        assert page.list_view.state() != QAbstractItemView.State.EditingState
        assert page.model.entry_at(1).name == "thumb.specs"     # 只是选中了行
    finally:
        drop_page(page, qapp)


# ===========================================================================
# 整表重建（写完值 presenter 立刻重读）：观感不能跳
# ===========================================================================
@pytest.fixture
def long_page(qapp, ensure_visible):
    """一个滚得动的页面：40 行（够把视口顶出好几屏）。"""
    page = SettingView()
    page.resize(720, 480)
    page.set_entries([entry(f"ui.key_{i:02d}", f"v{i}") for i in range(40)])
    ensure_visible(page)
    yield page
    drop_page(page, qapp)


def test_a_refresh_keeps_the_scroll_position_and_the_selected_row(long_page):
    """写完一格 → presenter 重读整表 → ``beginResetModel``。

    模型复位会把滚动位置和选中行一起清掉，用户看到的就是"改一格，页面自己弹回
    顶部"。``set_entries`` 因此在换表前后把「看到哪儿 / 选中哪条」记下来再放回去。
    """
    page = long_page
    grid = page.list_view
    bar = grid.verticalScrollBar()
    assert bar.maximum() > 0, "这个页面必须真的能滚（否则用例没意义）"

    bar.setValue(bar.maximum() // 2 + 7)
    page.list_view.setCurrentIndex(page.model.index(page.model.row_of("ui.key_30"), 0))
    page.list_view.selectRow(page.model.row_of("ui.key_30"))
    anchor = grid.rowAt(0)
    before_rect = grid.visualRect(page.model.index(anchor, 0)).getRect()
    before_value = bar.value()

    # 同结构、只有值变了 —— 正是"勾一下 / 提交一次"之后的那份数据
    page.set_entries([entry(f"ui.key_{i:02d}", f"v{i}!") for i in range(40)])

    assert grid.rowAt(0) == anchor
    assert grid.visualRect(page.model.index(anchor, 0)).getRect() == before_rect
    assert bar.value() == before_value
    assert page.current_entry().name == "ui.key_30"


def test_a_refresh_that_loses_the_selected_row_falls_back_to_the_first_match(long_page):
    """原来那条不见了（消失 / 被筛掉）：退回"选中第一个命中行"，不是空白。"""
    page = long_page
    page.list_view.setCurrentIndex(page.model.index(page.model.row_of("ui.key_30"), 0))

    page.set_entries([entry("ui.key_00", "v0"), entry("ui.key_01", "v1")])

    assert page.current_entry() is not None
    assert page.current_entry().name == "ui.key_00"


def test_the_first_load_still_selects_the_first_entry(qapp, rows, ensure_visible):
    """没有"刷新前"可言时保持老规矩：选中第一个命中行（视觉指示）。"""
    page = SettingView()
    page.resize(720, 480)
    page.set_entries(rows)
    ensure_visible(page)
    try:
        assert page.current_entry().name == "ui.language"
    finally:
        drop_page(page, qapp)


def test_the_page_does_not_keep_itself_alive(qapp):
    """视图与模型之间不能有引用环。

    模型攥着「段名 → 标题」的解析器；如果它直接攥 ``self.tr``（绑定方法），
    「视图 → 模型 → 视图」就成了环 —— 环里的 Qt 对象只能等循环 GC 回收，回收
    顺序不确定，实测会在解释器收尾时 segment fault。所以解析器只拿弱引用：这里
    用一条 ``weakref`` 断言它真的不吊着视图。
    """
    import gc
    import weakref

    page = SettingView()
    page.set_entries([entry("ui.theme", "default")])
    ref = weakref.ref(page)
    page.close()
    del page

    gc.collect()

    assert ref() is None


# ===========================================================================
# 右键：只把"点的是哪一条"说出去
# ===========================================================================
def _row_point(page, row: int):
    """某一行的中心点（视口坐标）。"""
    index = page.model.index(row, 0)
    return page.list_view.visualRect(index).center()


def test_a_right_click_reports_the_row_under_the_cursor(view):
    seen: list[object] = []
    view.context_menu_requested.connect(seen.append)

    view.list_view.customContextMenuRequested.emit(
        _row_point(view, view.model.row_of("ui.language")))

    assert [entry.name for entry in seen] == ["ui.language"]


def test_a_right_click_makes_the_row_current(view):
    """右键即选中：动作作用在看得见的那一条上。"""
    view.list_view.setCurrentIndex(view.model.index(view.model.row_of("ui.theme"), 0))

    view.list_view.customContextMenuRequested.emit(
        _row_point(view, view.model.row_of("log.level")))

    assert view.current_entry().name == "log.level"


def test_a_right_click_on_blank_space_reports_nothing(view):
    """空白处 / 段标题行：带 ``None`` 发出去，当前行不变。"""
    view.list_view.setCurrentIndex(view.model.index(view.model.row_of("ui.theme"), 0))
    seen: list[object] = []
    view.context_menu_requested.connect(seen.append)

    # 视口最下面超出最后一行的地方。
    view.list_view.customContextMenuRequested.emit(
        view.list_view.viewport().rect().bottomLeft())

    assert seen == [None]
    assert view.current_entry().name == "ui.theme"


def test_the_menu_policy_is_custom(view):
    """右键事件必须交给视图（Qt 自己的默认菜单不会有我们的两条动作）。"""
    assert (view.list_view.contextMenuPolicy()
            == Qt.ContextMenuPolicy.CustomContextMenu)


# ===========================================================================
# 段折叠：点标题 = 收 / 展
# ===========================================================================
def test_clicking_a_section_header_collapses_it(view, qapp):
    """段标题不可选（``NoItemFlags``），所以折叠只走点击这一条路。"""
    header_row = 0
    assert view.model.entry_at(header_row) is None
    before = view.model.rowCount()

    view._on_row_clicked(view.model.index(header_row, 0))     # noqa: SLF001
    qapp.processEvents()

    assert view.model.is_collapsed("ui", "config.ini") is True
    assert view.model.rowCount() == before - 2               # ui 的两行被收起来
    assert view.current_entry() is None or view.model.row_of(
        view.current_entry().name) >= 0

    view._on_row_clicked(view.model.index(header_row, 0))     # noqa: SLF001
    qapp.processEvents()
    assert view.model.rowCount() == before


def test_clicking_a_setting_row_does_not_collapse_anything(view, qapp):
    view._on_row_clicked(view.model.index(1, 0))             # noqa: SLF001
    qapp.processEvents()

    assert view.model.collapsed_groups == ()
