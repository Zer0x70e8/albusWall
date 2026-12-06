# test_setting_model: the list model (section headers + rows, filtering).

"""``ui/setting/model.py`` 的契约：行 = 段标题 / 设置项，筛选由模型负责。

需要的只是 ``QAbstractListModel``（不画、不显示），所以用一个离屏
``QApplication`` 就够了 —— 会话级的 ``qapp`` 夹具在 ``tests/test_ui/conftest.py``。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from albuswall.ui.setting.entries import SettingEntry
from albuswall.ui.setting.model import (
    MARK_EXPANDED,
    EntryRole,
    HeaderCountRole,
    HeaderRole,
    SettingHeader,
    SettingListModel,
)

#: 段标题前面的折叠标记（展开态）。
_MARK = MARK_EXPANDED

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def entry(
        name: str,
        value: object = "",
        *,
        section: str = "ui",
        file: str = "config.ini",
) -> SettingEntry:
    """造一条设置行（段 + 键由名字切出来）。"""
    return SettingEntry(
        name=name,
        section=section,
        key=name.split(".", 1)[-1],
        value=value,
        type_name="str",
        file=file,
        loaded=True,
    )


@pytest.fixture
def rows() -> list[SettingEntry]:
    """两段三行：``ui`` 两行、``log`` 一行。"""
    return [
        entry("ui.theme", "default"),
        entry("ui.language", "en_US"),
        entry("log.level", section="log"),
    ]


def test_rows_are_section_headers_then_entries(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.rowCount() == 5               # 2 个段标题 + 3 个设置项
    assert model.match_count == 3
    assert model.total_count == 3
    assert model.section_count == 2
    assert [model.entry_at(row) is None for row in range(5)] == [
        True, False, False, True, False,
    ]
    # 段内按 key 排序：language 在 theme 前面（输入顺序不保留）
    assert [model.entry_at(1).name, model.entry_at(2).name] == [
        "ui.language", "ui.theme",
    ]


def test_header_row_carries_title_and_count(qapp, rows):
    model = SettingListModel(title_resolver=lambda section: f"<{section}>")
    model.set_entries(rows)
    index = model.index(0, 0)

    assert index.data(HeaderRole) is True
    assert index.data(Qt.ItemDataRole.DisplayRole) == f"{_MARK} <ui>"
    assert index.data(HeaderCountRole) == "2"
    assert index.data(EntryRole) is None


def test_entry_row_carries_the_entry(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)
    index = model.index(1, 0)

    assert index.data(HeaderRole) is False
    # 名字槽显示的是**显示名**（登记过的名字，没登记就是键名），不是点号全名 ——
    # 段归属已经由分组标题说了。全名在悬停提示的第一行。
    assert index.data(Qt.ItemDataRole.DisplayRole) == "Language"
    assert index.data(EntryRole) is rows[1]


def test_entry_row_tooltip_carries_the_full_name_and_the_description(qapp, rows):
    """悬停提示：点号全名 + 一句说明 + ``类型 · 文件``（名字槽只显示键名）。"""
    model = SettingListModel()
    model.set_entries(rows)
    index = model.index(1, 0)                   # ui.language

    tip = index.data(Qt.ItemDataRole.ToolTipRole)
    lines = tip.split("\n")
    assert lines[0] == "ui.language"            # 身份永远在这里
    assert lines[1] == "Interface language. Switching takes effect immediately."
    assert lines[-1] == "str · config.ini"


def test_entry_row_without_a_registered_name_shows_its_key(qapp):
    """没登记名字的设置项回退到**段内键名**（永远有字，不会显示空）。"""
    model = SettingListModel()
    model.set_entries([entry("thumbnail.write_max_retries")])

    index = model.index(1, 0)
    assert index.data(Qt.ItemDataRole.DisplayRole) == "write_max_retries"
    assert index.data(Qt.ItemDataRole.ToolTipRole).startswith(
        "thumbnail.write_max_retries")


def test_header_rows_are_not_selectable(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)
    header = model.flags(model.index(0, 0))
    item = model.flags(model.index(1, 0))

    assert header == Qt.ItemFlag.NoItemFlags
    assert item & Qt.ItemFlag.ItemIsSelectable


def test_query_filters_rows_and_drops_empty_sections(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.set_query("theme") == 1
    assert model.rowCount() == 2               # 一个段标题 + 一行
    assert model.section_count == 1
    assert model.entry_at(model.first_entry_row()).name == "ui.theme"

    assert model.set_query("level") == 1
    assert model.first_entry_row() == 1        # 段标题之后的第一行
    assert model.entry_at(1).section == "log"

    assert model.set_query("nope") == 0
    assert model.rowCount() == 0
    assert model.first_entry_row() == -1


def test_headers_show_hit_over_total_while_filtering(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)
    model.set_query("language")

    index = model.index(0, 0)
    assert index.data(HeaderCountRole) == "1/2"


def test_set_entries_keeps_the_current_query(qapp, rows):
    model = SettingListModel()
    model.set_query("theme")
    model.set_entries(rows)

    assert model.query == "theme"
    assert model.match_count == 1


def test_row_of_maps_a_visible_name_to_its_row(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.row_of("ui.language") == 1
    assert model.row_of("log.level") == 4
    assert model.row_of("ui.missing") == -1


def test_entry_at_is_guarded_against_out_of_range(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.entry_at(-1) is None
    assert model.entry_at(99) is None
    assert model.entry_at(0) is None            # 段标题


def test_row_key_identifies_rows_across_a_rebuild(qapp, rows):
    """``row_key`` / ``row_of_key``：整表重建后行号会变，身份不会。

    视图靠这一对把「用户原来停在哪一行」找回来（写完值 presenter 会立刻重读
    整表，模型随之 ``beginResetModel``）。
    """
    model = SettingListModel()
    model.set_entries(rows)

    assert model.row_key(0) == ("section", "ui", "config.ini")  # 段标题：段 + 文件
    assert model.row_key(1) == "ui.language"         # 设置项用点号名
    assert model.row_key(-1) is None
    assert model.row_key(99) is None
    assert model.row_of_key(("section", "log", "config.ini")) == 3
    assert model.row_of_key("ui.theme") == 2
    assert model.row_of_key("ui.missing") == -1
    assert model.row_of_key(None) == -1


def test_row_key_survives_a_filtered_rebuild(qapp, rows):
    """搜索词变了行号全变，``row_key`` 仍然指得回同一条设置。"""
    model = SettingListModel()
    model.set_entries(rows)
    assert model.row_of_key("ui.theme") == 2

    model.set_query("theme")

    assert model.row_of_key("ui.theme") == 1
    assert model.row_of_key("log.level") == -1       # 被筛掉了


def test_data_of_an_invalid_index_is_none(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.data(model.index(-1, -1), HeaderRole) is None
    assert model.data(model.index(0, 0), 9999) is None
    assert model.rowCount(model.index(0, 0)) == 0
    assert model.flags(model.index(-1, -1)) == Qt.ItemFlag.NoItemFlags


def test_empty_model_reports_nothing(qapp):
    model = SettingListModel()

    assert (model.rowCount(), model.match_count, model.total_count,
            model.section_count, model.first_entry_row()) == (0, 0, 0, 0, -1)


def test_header_dataclass_is_frozen():
    header = SettingHeader(section="ui", title="Interface", count=1, total=2)

    with pytest.raises(Exception):
        header.count = 3                        # type: ignore[misc]


# ===========================================================================
# 委托的两条 role（DataRole / LayoutRole）与「段 = 分组」
# ===========================================================================
def test_the_delegate_roles_are_distinct_from_the_internal_ones(qapp, rows):
    """两套 role 挂在同一个 index 上：撞车时段标题行会在 layout 上返回 True。

    这正是 ``HeaderRole`` 从 ``UserRole + 1`` 挪到 ``UserRole + 10`` 的原因，
    所以用断言钉住，而不是靠注释。
    """
    from albuswall.ui.setting.model import DataRole, LayoutRole

    internal = {HeaderRole, EntryRole, HeaderCountRole}
    assert not (internal & {DataRole, LayoutRole})


def test_an_entry_row_exposes_data_and_layout_for_the_delegate(qapp, rows):
    from albuswall.ui.setting.model import DataRole, LayoutRole
    from albuswall.ui.setting.rows import FIELD_NAME, FIELD_VALUE
    from albuswall.ui.widgets.delegate import KIND_LABEL

    model = SettingListModel()
    model.set_entries(rows)
    index = model.index(1, 0)                   # ui.language

    data = index.data(DataRole)
    assert data[FIELD_NAME] == "Language"       # 显示名，不是点号全名
    assert data[FIELD_VALUE] == "en_US"
    layout = index.data(LayoutRole)
    assert [spec.kind for spec in layout][0] == KIND_LABEL
    assert len(layout) == 3                      # 名字 / 值 / 右侧注解


def test_a_header_row_is_a_title_plus_a_separator(qapp, rows):
    from albuswall.ui.setting.model import DataRole, LayoutRole
    from albuswall.ui.setting.rows import FIELD_COUNT, FIELD_TITLE
    from albuswall.ui.widgets.delegate import KIND_SEPARATOR

    model = SettingListModel(title_resolver=lambda section: f"<{section}>")
    model.set_entries(rows)
    index = model.index(0, 0)

    assert index.data(DataRole) == {FIELD_TITLE: f"{_MARK} <ui>",
                                    FIELD_COUNT: "2"}
    # 标题 / 分隔线 / 条数：最后一条是右端的条数格
    assert [spec.kind for spec in index.data(LayoutRole)] == [
        "label", KIND_SEPARATOR, "label"]


def test_the_sections_group_the_rows_in_ini_order(qapp, rows):
    """INI 语义：一条段标题 + 该段的行，段与段之间不混排。"""
    model = SettingListModel(title_resolver=lambda section: section)
    model.set_entries(rows)

    shape = [model.entry_at(row).section if model.entry_at(row) else "<header>"
             for row in range(model.rowCount())]
    assert shape == ["<header>", "ui", "ui", "<header>", "log"]


def test_a_section_in_one_file_keeps_its_plain_title(qapp, rows):
    """没被拆开的段不加噪音：标题就是段名，不带文件名。"""
    model = SettingListModel(title_resolver=lambda section: f"<{section}>")
    model.set_entries(rows)

    assert model.index(0, 0).data(Qt.ItemDataRole.DisplayRole) == f"{_MARK} <ui>"


def test_a_section_split_over_two_files_repeats_the_header_with_the_file(qapp):
    """同段跨两份文件：段标题**重复出现**，每条都补上文件名（不是同一个文件）。

    分组键是 ``(段, 文件)``，所以标题不再唯一；条数按组算、总数按整段算，而
    段数仍是一个段 —— 计数不因为多了一条标题而虚高。
    """
    model = SettingListModel(title_resolver=lambda section: section.upper())
    model.set_entries([
        entry("ui.theme", "dark"),                          # config.ini
        entry("ui.language", "en_US", file="ui.ini"),
        entry("ui.width", "128", file="ui.ini"),
    ])

    titles = [
        model.index(row, 0).data(Qt.ItemDataRole.DisplayRole)
        for row in range(model.rowCount())
        if model.index(row, 0).data(HeaderRole)
    ]
    assert titles == [f"{_MARK} UI · config.ini", f"{_MARK} UI · ui.ini"]
    # 每条标题只报自己那一组的命中，总数仍是整段的
    assert model.index(0, 0).data(HeaderCountRole) == "1/3"
    assert model.index(2, 0).data(HeaderCountRole) == "2/3"
    assert model.section_count == 1
    # 每组的行仍然跟在**自己**那条标题下面
    assert [model.entry_at(1).name, model.entry_at(3).name] == [
        "ui.theme", "ui.language",
    ]


def test_the_two_headers_of_a_split_section_have_distinct_row_keys(qapp):
    """标题行身份带文件：两条同名标题不能撞成同一个 ``row_key``。"""
    model = SettingListModel()
    model.set_entries([
        entry("ui.theme", "dark"),
        entry("ui.width", "128", file="ui.ini"),
    ])

    keys = [model.row_key(0), model.row_key(2)]
    assert keys == [("section", "ui", "config.ini"),
                    ("section", "ui", "ui.ini")]
    assert model.row_of_key(("section", "ui", "ui.ini")) == 2


def test_a_file_note_disappears_when_the_filter_hides_its_rows(qapp):
    """搜索把另一份文件的行筛光之后，屏幕上只剩一份文件 —— 标题不再加文件名。"""
    model = SettingListModel(title_resolver=lambda section: section.upper())
    model.set_entries([
        entry("ui.theme", "dark"),
        entry("ui.width", "128", file="ui.ini"),
    ])
    assert model.index(0, 0).data(
        Qt.ItemDataRole.DisplayRole) == f"{_MARK} UI · config.ini"

    model.set_query("width")

    assert model.rowCount() == 2
    assert model.index(0, 0).data(Qt.ItemDataRole.DisplayRole) == f"{_MARK} UI"



def test_entry_rows_are_editable_and_header_rows_are_not(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.flags(model.index(1, 0)) & Qt.ItemFlag.ItemIsEditable
    assert model.flags(model.index(0, 0)) == Qt.ItemFlag.NoItemFlags


# ===========================================================================
# setData：只发意图，不写配置、不做乐观更新
# ===========================================================================
def test_set_data_reports_the_edit_as_an_intent(qapp, rows):
    from albuswall.ui.setting.model import DataRole
    from albuswall.ui.setting.rows import FIELD_NAME, FIELD_VALUE

    model = SettingListModel()
    model.set_entries(rows)
    seen: list[tuple[str, object]] = []
    model.value_edited.connect(lambda name, value: seen.append((name, value)))

    index = model.index(model.row_of("ui.theme"), 0)
    edited = {FIELD_NAME: "ui.theme", FIELD_VALUE: "light"}
    assert model.setData(index, edited, DataRole)
    assert seen == [("ui.theme", "light")]


def test_set_data_ignores_an_unchanged_value(qapp, rows):
    from albuswall.ui.setting.model import DataRole
    from albuswall.ui.setting.rows import FIELD_NAME, FIELD_VALUE

    model = SettingListModel()
    model.set_entries(rows)
    seen: list[str] = []
    model.value_edited.connect(lambda name, value: seen.append(name))

    index = model.index(model.row_of("ui.theme"), 0)
    assert model.setData(index, {FIELD_NAME: "ui.theme", FIELD_VALUE: "default"},
                         DataRole) is False
    assert seen == []


def test_set_data_keeps_the_old_snapshot_until_the_page_is_reloaded(qapp, rows):
    """写回由 presenter 负责：模型自己不改值（写失败时界面不能假装成功）。"""
    from albuswall.ui.setting.model import DataRole
    from albuswall.ui.setting.rows import FIELD_NAME, FIELD_VALUE

    model = SettingListModel()
    model.set_entries(rows)
    index = model.index(model.row_of("ui.theme"), 0)

    model.setData(index, {FIELD_NAME: "ui.theme", FIELD_VALUE: "light"}, DataRole)

    assert model.entry_at(index.row()).value == "default"
    assert index.data(DataRole)[FIELD_VALUE] == "default"


def test_set_data_rejects_other_roles_and_header_rows(qapp, rows):
    from albuswall.ui.setting.model import DataRole
    from albuswall.ui.setting.rows import FIELD_VALUE

    model = SettingListModel()
    model.set_entries(rows)
    seen: list[str] = []
    model.value_edited.connect(lambda name, value: seen.append(name))

    edit_role = Qt.ItemDataRole.EditRole
    assert model.setData(model.index(1, 0), {FIELD_VALUE: "x"}, edit_role) is False
    assert model.setData(model.index(0, 0), {FIELD_VALUE: "x"}, DataRole) is False
    assert model.setData(model.index(99, 0), {FIELD_VALUE: "x"}, DataRole) is False
    assert model.setData(model.index(1, 0), "not-a-mapping", DataRole) is False
    assert seen == []


# ===========================================================================
# 一行装多个子值：一组键位（FormRow.assemble）
# ===========================================================================
def _key_rows() -> list[SettingEntry]:
    """``[viewer]`` 那种"一个动作挂多个键"的一行。"""
    return [SettingEntry(
        name="viewer.next_asset", section="viewer", key="next_asset",
        value="Ctrl+Alt+N", raw="Ctrl+Alt+N", type_name="KeyBindings",
        file="config.ini", loaded=True, annotation="KeyBindings",
    )]


def test_committing_one_key_cell_reports_the_whole_group(qapp):
    """委托交回来的是**整行 data**：模型要还原成一组键位再发意图。"""
    from albuswall.ui.setting.model import DataRole
    from albuswall.ui.setting.rows import FIELD_VALUE

    model = SettingListModel()
    model.set_entries(_key_rows())
    seen: list[tuple[str, object]] = []
    model.value_edited.connect(lambda name, value: seen.append((name, value)))

    index = model.index(model.row_of("viewer.next_asset"), 0)
    edited = dict(index.data(DataRole))
    edited["value#1"] = "Ctrl+Alt+M"                 # 第二格：录上第二条键

    assert model.setData(index, edited, DataRole) is True
    assert seen == [("viewer.next_asset", '["Ctrl+Alt+N", "Ctrl+Alt+M"]')]


def test_committing_a_key_row_without_changes_is_not_an_edit(qapp):
    """什么都不改就提交（点一下又走开）→ 不发意图，也不会白写一次文件。"""
    from albuswall.ui.setting.model import DataRole

    model = SettingListModel()
    model.set_entries(_key_rows())
    seen: list[str] = []
    model.value_edited.connect(lambda name, value: seen.append(name))

    index = model.index(model.row_of("viewer.next_asset"), 0)
    assert model.setData(index, dict(index.data(DataRole)), DataRole) is False
    assert seen == []


def test_form_of_returns_the_row_form(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)

    assert model.form_of(0) is not None
    assert model.form_of(-1) is None
    assert model.form_of(99) is None


# ===========================================================================
# 段折叠
# ===========================================================================
def test_collapsing_a_section_hides_its_rows_and_flips_the_mark(qapp, rows):
    from albuswall.ui.setting.model import MARK_COLLAPSED

    model = SettingListModel(title_resolver=lambda section: section)
    model.set_entries(rows)                     # ui 两条 + log 一条
    assert model.rowCount() == 5                # 2 段标题 + 3 行

    # 分组键是 (段, 文件)：这份夹具里的行都在 config.ini 里。
    assert model.set_collapsed("ui", "config.ini") is True

    assert model.rowCount() == 3                # ui 标题 + log 标题 + log 的那 1 行
    assert model.is_collapsed("ui", "config.ini") is True
    assert model.index(0, 0).data(
        Qt.ItemDataRole.DisplayRole) == f"{MARK_COLLAPSED} ui"
    # 收起的段仍然报自己那几条
    assert model.index(0, 0).data(HeaderCountRole) == "2"
    # 别的段不受影响
    assert model.entry_at(model.rowCount() - 1).section == "log"


def test_toggling_a_section_back_restores_its_rows(qapp, rows):
    model = SettingListModel()
    model.set_entries(rows)
    before = model.rowCount()

    assert model.toggle_collapsed("ui", "config.ini") is True
    assert model.toggle_collapsed("ui", "config.ini") is False

    assert model.rowCount() == before
    assert model.collapsed_groups == ()


def test_a_search_query_expands_collapsed_sections(qapp, rows):
    """折叠是浏览手段：一旦搜索，命中行必须看得见（否则"搜到了却找不到"）。"""
    model = SettingListModel()
    model.set_entries(rows)
    model.set_collapsed("ui", "config.ini")
    assert model.match_count == 1               # 只剩 log 那条可见

    model.set_query("theme")

    assert model.match_count == 1
    assert model.visible_entries[0].name == "ui.theme"
    # 折叠状态本身没被改掉：清空搜索后还是收起的
    assert model.collapsed_groups == (("ui", "config.ini"),)


def test_collapse_state_survives_a_table_reload(qapp, rows):
    """写回一次会整表重建（``set_entries``）：折叠状态不该被重置。"""
    model = SettingListModel()
    model.set_entries(rows)
    model.set_collapsed("ui", "config.ini")

    model.set_entries(list(rows))

    assert model.is_collapsed("ui", "config.ini") is True
    assert model.header_at(0).title.endswith("Interface")
