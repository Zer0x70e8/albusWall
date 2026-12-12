# test_source_rules_editor: 源详情页的「导入规则」列表 + 单条编辑器 + 表单桥。

"""UI 这一侧有三块，用例分别钉：

* **列表**（``ImportRuleListModel`` + ``ImportRuleDelegate``）：一行一条规则，
  左半条件 / 右半处理；行文字由 ``service/importer/rules.py`` 的
  ``describe_*`` 生成（形状解释只有一份），模型自己不解析 JSON；
* **控件**（``IngestSourceDetailWidget``）：增 / 删 / 上移 / 下移 + 选中行的
  **下拉 / 输入表单**（不再手写 JSON：选项就那两个手数得过来的来源 ——
  ``AssetCreate`` 的列名、库里的相簿标题与标签路径）；改任何一格立刻写回
  选中行，``import_rules()`` 永远返回一份数组副本；
* **桥**（``ui/presenter/source_form.py``）：``install_import_rules_editor``
  注入行文字的格式化器，``install_rule_candidates`` 从库里取相簿 / 标签候选，
  ``read_form`` / ``apply_form`` 走列表而不是文本。

顺带钉住委托本身：它派生自设置页那套栅格委托，行高更矮、版位是
「左 6 列条件 + 右 6 列处理」。
"""

from __future__ import annotations

import json

import pytest

from albuswall.dto.source.command import (
    IngestSourceForm,
    form_from_source,
    import_rules_from_text,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

RULES = [
    {
        "name": "walls",
        "match": {"parent_dirs": ["walls"], "suffixes": [".png"]},
        "set": {"city": "Shanghai"},
        "albums": ["Wallpapers"],
        "tags": ["source/walls"],
    },
    {"match": {"names": ["catppuccin-*"]}, "tags": ["palette"]},
]


def _presenter_formatter():
    """presenter 注入的那份格式化器（规则语义的唯一显示实现）。"""
    from albuswall.ui.presenter.source_form import import_rule_row

    return import_rule_row


@pytest.fixture
def widget(qapp):
    """一个装好即时提交的表单（用例内 import：见 tests/test_ui/conftest.py）。"""
    from albuswall.ui.presenter.source_form import install_import_rules_editor
    from albuswall.ui.window.source.detail_widget import (
        IngestSourceDetailWidget,
    )

    form = IngestSourceDetailWidget()
    install_import_rules_editor(form)
    # 与真实装配一致：先把 ``set`` 的字段候选装上（相簿 / 标签由各自的用例注入）
    form.set_rule_candidates(set_fields=_set_field_candidates())
    yield form
    form.deleteLater()


def _set_field_candidates():
    from albuswall.ui.presenter.source_form import _set_field_candidates as impl

    return impl()


# --------------------------------------------------------------------------- #
# 列表模型：一行 = 一条规则，左边条件 / 右边处理
# --------------------------------------------------------------------------- #
def test_the_model_renders_conditions_on_the_left_and_actions_on_the_right(
        qapp,
):
    from albuswall.ui.model.import_rules import (
        ImportRuleListModel,
        rule_layout,
    )
    from albuswall.ui.widgets.delegate import DataRole, LayoutRole

    model = ImportRuleListModel(format_rule=_presenter_formatter())
    model.set_rules(RULES)

    assert model.rowCount() == 2 and model.columnCount() == 1

    layout = model.data(model.index(0, 0), LayoutRole)
    assert layout == rule_layout()
    assert layout[0].field == "conditions" and layout[0].col == 0
    assert layout[1].field == "actions" and layout[1].col == 6

    cells = model.data(model.index(0, 0), DataRole)
    assert cells["conditions"] == "dirs: walls · suffix: .png"
    assert cells["actions"] == (
        "set city=Shanghai · album Wallpapers · tags source/walls")

    info = model.row_info(1)
    assert info.actions == "tags palette"
    assert info.conditions == "names: catppuccin-*"


def test_the_model_marks_empty_actions_and_invalid_rules(qapp):
    from albuswall.ui.model.import_rules import ImportRuleListModel
    from albuswall.ui.widgets.delegate import DataRole

    model = ImportRuleListModel(format_rule=_presenter_formatter())
    # 第 1 条是"合法 JSON、但导入链路看不懂"的规则（match 不是对象）：
    # 列表要如实说它无效，而不是装作一条空规则。
    model.set_rules([{}, {"match": "not-an-object"}, "not-a-dict"])

    assert model.row_info(0).valid is True
    assert model.data(model.index(0, 0), DataRole) == {
        "conditions": "*", "actions": model.tr("no action"),
    }
    assert model.row_info(1).valid is False
    assert model.data(model.index(1, 0), DataRole) == {
        "conditions": model.tr("invalid rule"), "actions": "",
    }
    # 连 dict 都不是的条目按"空规则"收进来（模型只认 Mapping，不做二次校验）
    assert model.row_info(2).valid is True
    assert model.rules()[2] == {}


def test_the_model_without_a_formatter_falls_back_to_raw_json(qapp):
    from albuswall.ui.model.import_rules import ImportRuleListModel

    model = ImportRuleListModel()
    model.set_rules([{"tags": ["a"]}])

    row = model.row_info(0)
    assert row.valid is True
    assert '"tags"' in row.conditions        # 兜底：整条规则压成一行 JSON


def test_the_model_survives_a_broken_formatter(qapp):
    from albuswall.ui.model.import_rules import ImportRuleListModel

    def boom(_rule):
        raise RuntimeError("formatter is broken")

    model = ImportRuleListModel(format_rule=boom)
    model.set_rules([{"tags": ["a"]}])

    assert model.row_info(0).valid is False    # 降级成"读不懂"，不炸列表


def test_model_mutations_keep_rows_in_sync(qapp):
    from albuswall.ui.model.import_rules import ImportRuleListModel

    model = ImportRuleListModel(format_rule=_presenter_formatter())
    model.set_rules(RULES)

    added = model.insert_rule(None, {"tags": ["new"]})
    assert added == 2 and model.rowCount() == 3
    assert model.row_info(2).actions == "tags new"

    assert model.move_rule(2, -1) == 1
    assert model.row_info(1).actions == "tags new"

    assert model.remove_rule(1) is True
    assert [rule.get("name") for rule in model.rules()] == ["walls", None]

    # ``rules()`` 是副本：改它不影响模型
    snapshot = model.rules()
    snapshot[0]["name"] = "changed"
    assert model.rule_at(0)["name"] == "walls"


def test_the_delegate_is_a_derived_settings_delegate(qapp):
    from albuswall.ui.delegate.import_rule_delegate import (
        RULE_ROW_H,
        ImportRuleDelegate,
    )
    from albuswall.ui.widgets.delegate import DualRenderDelegate

    delegate = ImportRuleDelegate()

    assert isinstance(delegate, DualRenderDelegate)
    assert delegate.GRID_ROW_H == RULE_ROW_H < DualRenderDelegate.GRID_ROW_H
    assert [spec.field for spec in delegate.layout()] == [
        "conditions", "actions"]


# --------------------------------------------------------------------------- #
# 控件：列表 + 工具条 + 单条编辑器
# --------------------------------------------------------------------------- #
def test_the_page_has_a_rules_list_with_toolbar_and_combo_form(widget):
    assert widget.grp_rules.title()
    assert widget.import_rules_count() == 0
    # 行只读：编辑在右侧的下拉 / 输入表单里
    assert widget.import_rules_view.editTriggers() == (
        widget.import_rules_view.EditTrigger.NoEditTriggers)
    assert widget.rules_remove_button.isEnabled() is False
    # ``set`` 的字段名是**封闭集合**（DTO 的列），不可编辑
    assert widget.rule_set_widget.field_combo.isEditable() is False

    order = widget.tab_order()
    for control in (widget.import_rules_view, widget.rules_add_button,
                    widget.rule_name_edit, widget.rule_dirs_edit):
        assert control in order
    assert order.index(widget.import_rules_view) < order.index(
        widget.rule_name_edit)


def test_setting_rules_fills_the_form_for_the_first_rule(widget):
    widget.set_import_rules(RULES)

    assert widget.import_rules_count() == 2
    assert widget.selected_import_rule_index() == 0
    assert widget.rule_name_edit.text() == "walls"
    assert widget.rule_dirs_edit.text() == "walls"
    assert widget.rule_suffixes_widget.values() == [".png"]
    assert widget.rule_set_widget.entries() == {"city": "Shanghai"}
    assert widget.rule_albums_widget.values() == ["Wallpapers"]
    assert widget.rule_tags_widget.values() == ["source/walls"]
    assert widget.import_rule_row_text(0)[0] == "dirs: walls · suffix: .png"


def test_buttons_add_remove_and_move_rules(widget):
    widget.set_import_rules(RULES)

    added = widget.add_import_rule({"tags": ["third"]})
    assert added == 1 and widget.import_rules_count() == 3
    assert widget.selected_import_rule_index() == 1
    assert widget.import_rule_row_text(1)[1] == "tags third"

    assert widget.move_current_import_rule(-1) == 0
    assert widget.import_rules()[0] == {"tags": ["third"]}
    assert widget.rules_move_up_button.isEnabled() is False

    widget.remove_current_import_rule()
    assert widget.import_rules_count() == 2
    assert all(rule != {"tags": ["third"]} for rule in widget.import_rules())


def test_every_form_control_writes_back_into_the_selected_row(widget):
    widget.set_import_rules(RULES)

    # 输入框：逻辑名（逗号分隔 → 数组）
    widget.rule_names_edit.setText("catppuccin-*, screenshot.*")
    assert widget.import_rules()[0]["match"]["names"] == [
        "catppuccin-*", "screenshot.*"]

    # 下拉（可编辑）：加一个相簿，标题就是新值
    widget.rule_albums_widget.combo.setEditText("Ricing")
    widget.rule_albums_widget.add_current()
    assert widget.import_rules()[0]["albums"] == ["Wallpapers", "Ricing"]

    # 字段下拉 + 值：is_favorite=1 → 布尔 / 数字按 JSON 语义解析
    widget.rule_set_widget.field_combo.setCurrentText("is_favorite")
    widget.rule_set_widget.value_edit.setText("1")
    widget.rule_set_widget.add_current()
    assert widget.import_rules()[0]["set"] == {
        "city": "Shanghai", "is_favorite": 1}

    # 行上的两段文字跟着重画
    assert "album Wallpapers, Ricing" in widget.import_rule_row_text(0)[1]
    assert "is_favorite=1" in widget.import_rule_row_text(0)[1]


def test_loading_a_rule_does_not_count_as_a_user_edit(widget):
    widget.set_import_rules(RULES)
    before = widget.import_rules()

    # 切到第二条再切回来：回填过程不该改动任何一条规则
    widget.import_rules_view.selectRow(1)
    widget.import_rules_view.selectRow(0)

    assert widget.import_rules() == before
    assert widget.selected_import_rule_index() == 0


def test_removing_the_last_condition_leaves_a_match_less_rule(widget):
    widget.set_import_rules([{"match": {"parent_dirs": ["walls"]}}])

    widget.rule_dirs_edit.setText("")

    # 条件空了 → 连 ``match`` 键都不写（= 命中该源全部资产）
    assert widget.import_rules()[0] == {}
    assert widget.import_rule_row_text(0) == ("*", "no action")


def test_clearing_the_form_empties_the_list_and_the_editor(widget):
    widget.set_import_rules(RULES)

    widget.clear()

    assert widget.import_rules() == []
    assert widget.import_rules_count() == 0
    assert widget.rule_name_edit.text() == ""
    assert widget.rule_set_widget.entries() == {}
    assert widget.import_rules_status() == ""


# --------------------------------------------------------------------------- #
# 候选：相簿 / 标签来自库里，字段名来自 AssetCreate
# --------------------------------------------------------------------------- #
def _fake_services():
    """假的 ``ViewService`` / ``TagService``（只提供下拉候选那两个方法）。"""

    class _Album:
        def __init__(self, title):
            self.title = title

    class _View:
        def list_virtual_album_uuids(self):
            # 虚拟相册（All / Trash / …）：不是"能被加入的地方"，候选里要剔掉
            return ["v1"]

        def list_album_uuids(self):
            return ["v1", "a1", "a2"]

        def get_album(self, album_uuid):
            return _Album({"a1": "Wallpapers", "a2": "Ricing",
                           "v1": "Trash"}[album_uuid])

    class _Node:
        def __init__(self, name, path=(), children=()):
            self.tag = type("Tag", (), {"display_name": name, "name": name})()
            self.path = path
            self.children = children

    class _Tags:
        def list_tree(self):
            return [
                _Node("source", (), [_Node("walls", ("source",))]),
                _Node("palette", (), [_Node("catppuccin", ("palette",))]),
            ]

    return _View(), _Tags()


def test_candidates_come_from_the_services(widget, qapp):
    from albuswall.ui.presenter.source_form import install_rule_candidates

    view_service, tag_service = _fake_services()

    count = install_rule_candidates(
        widget, view_service=view_service, tag_service=tag_service)

    # 2 个**物理**相簿（虚拟的 Trash 被剔掉）+ 4 个标签路径
    # （父标签也能绑定，所以父节点也有路径）
    assert count == 6
    albums = [widget.rule_albums_widget.combo.itemText(i)
              for i in range(widget.rule_albums_widget.combo.count())]
    tags = [widget.rule_tags_widget.combo.itemText(i)
            for i in range(widget.rule_tags_widget.combo.count())]
    assert albums == ["Wallpapers", "Ricing"]
    assert tags == ["source", "source/walls", "palette", "palette/catppuccin"]
    # ``set`` 的字段名来自 DTO 的列（19 个），不是硬编码清单
    from albuswall.dto.import_ import AssetCreate

    fields = [widget.rule_set_widget.field_combo.itemText(i)
              for i in range(widget.rule_set_widget.field_combo.count())]
    assert fields == list(AssetCreate.COLUMNS)


def test_missing_services_degrade_to_no_candidates(widget, qapp):
    from albuswall.ui.presenter.source_form import install_rule_candidates

    assert install_rule_candidates(widget) == 0
    assert widget.rule_albums_widget.combo.count() == 0
    # 下拉仍可编辑：库里没有的标题也能手写（导入时会建）
    assert widget.rule_albums_widget.combo.isEditable() is True


def test_a_broken_service_does_not_break_the_form(widget, qapp):
    from albuswall.ui.presenter.source_form import install_rule_candidates

    class _Broken:
        def list_album_uuids(self):
            raise RuntimeError("db is gone")

    assert install_rule_candidates(
        widget, view_service=_Broken(), tag_service=None) == 0
    assert widget.rule_albums_widget.combo.count() == 0


# --------------------------------------------------------------------------- #
# DTO：文本 ⇄ 数组（整份 / 单条）
# --------------------------------------------------------------------------- #
def test_import_rules_from_text_accepts_json_array_and_blank():
    assert import_rules_from_text(json.dumps(RULES)) == RULES
    assert import_rules_from_text("") == []
    assert import_rules_from_text("   ") == []


@pytest.mark.parametrize("text", [
    "{not json",
    '{"a": 1}',                 # 不是数组
    '["not-an-object"]',        # 元素不是对象
    "42",
])
def test_import_rules_from_text_rejects_bad_shapes(text):
    with pytest.raises(ValueError):
        import_rules_from_text(text)


def test_rule_dicts_round_trip_through_the_form(widget):
    from albuswall.ui.presenter.source_form import apply_form, read_form

    apply_form(widget, IngestSourceForm(import_rules=RULES))

    # 界面只做"结构化控件 ⇄ dict"，数组的原文一字不差地回来
    assert read_form(widget).import_rules == RULES


# --------------------------------------------------------------------------- #
# 桥：控件 ⇄ 表单 ⇄ 写模型
# --------------------------------------------------------------------------- #
def test_read_form_reads_the_list(widget):
    from albuswall.ui.presenter.source_form import read_form

    widget.set_import_rules(RULES)

    assert read_form(widget).import_rules == RULES


def test_apply_form_fills_the_list(widget):
    from albuswall.ui.presenter.source_form import apply_form

    apply_form(widget, IngestSourceForm(import_rules=RULES))

    assert widget.import_rules() == RULES
    assert widget.import_rules_count() == 2
    assert widget.import_rules_status() == ""


def test_form_to_create_and_update_carry_the_rules():
    from albuswall.ui.presenter.source_form import form_to_create, form_to_update

    form = IngestSourceForm(title="Walls", source_path="/m", import_rules=RULES)

    assert form_to_create(form, "fallback").import_rules == RULES
    assert form_to_update(form).import_rules == RULES


def test_form_from_source_round_trips_the_rules():
    from albuswall.dto.source.query import IngestSource

    source = IngestSource(
        id=3, title="Walls", source_path="/media/walls", import_rules=RULES,
    )

    form = form_from_source(source)

    assert form.import_rules == RULES
    # 表单侧的规则是**副本**：改表单不会改到读模型。
    form.import_rules[0]["albums"].append("Other")
    assert source.import_rules[0]["albums"] == ["Wallpapers"]


def test_the_form_normalizes_rules_and_rejects_non_lists():
    assert IngestSourceForm(import_rules=None).import_rules == []      # type: ignore[arg-type]

    with pytest.raises(ValueError):
        IngestSourceForm(import_rules={"a": 1})                        # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# 文案：中文下标题与状态前缀都跟着翻译
# --------------------------------------------------------------------------- #
def test_the_rules_group_is_translated(widget, qapp):
    from albuswall.ui import set_language

    set_language("zh_CN")
    try:
        qapp.processEvents()
        assert widget.grp_rules.title() != "Import rules"
        widget.set_import_rules([{}])       # 空规则 → 行上出现"无处理"
        # 占位文案的翻译上下文在**模型**那边（它是 QObject，也是文案的出处）
        model = widget.import_rules_view.model()
        assert widget.import_rule_row_text(0)[1] == model.tr("no action")
    finally:
        set_language("en_US")
        qapp.processEvents()

    assert widget.grp_rules.title() == "Import rules"
