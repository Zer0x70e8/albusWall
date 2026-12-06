# test_setting_rows: 一条配置 → (data, layout)，段就是分组。

"""``ui/setting/rows.py`` 的契约：**版位**与**值形态**。

两件事都不碰控件，所以可以脱离窗口测：

1. 版位 —— 名字槽固定、值槽补到第 12 列，两份规格都过
   :func:`~albuswall.ui.widgets.delegate.check_layout` 的基准线体检；
2. 值形态 —— ``bool`` 给勾选框要真是 ``bool``，``int`` 给数值格要真是 ``int``，
   其余给文本（**空串就是空串**：它会被写进编辑器再写回配置）。

段 = 分组（INI 语义）的断言落在模型那一侧（段标题行由模型插），这里只管
"一组标题长什么样"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from albuswall.ui.setting.entries import SettingEntry
from albuswall.ui.setting.kinds import KIND_CHOICE, KIND_NULLABLE_NUMBER
from albuswall.ui.setting.rows import (
    FIELD_COUNT,
    FIELD_META,
    FIELD_NAME,
    FIELD_TITLE,
    FIELD_VALUE,
    META_COLS,
    NAME_COLS,
    VALUE_COLS,
    FormRow,
    SettingForm,
)
from albuswall.ui.widgets.delegate import (
    BROWSE_DIR,
    BROWSE_FILE,
    BROWSE_NAME,
    GRID_COLS,
    KIND_CHECK,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_NUMBER,
    KIND_RAW_PATH,
    KIND_SEPARATOR,
    VARIANT_CAPTION,
    VARIANT_FIELD,
    VARIANT_GROUP,
    VARIANT_VALUE,
    check_layout,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


_UNSET = object()


def entry(
        name: str,
        value: object = "",
        *,
        type_name: str = "str",
        annotation: object = None,
        raw: object = _UNSET,
) -> SettingEntry:
    """造一条设置行（段 + 键由名字切出来）；``raw`` 默认与 ``value`` 相同。"""
    return SettingEntry(
        name=name,
        section=name.split(".", 1)[0],
        key=name.split(".", 1)[-1],
        value=value,
        raw=value if raw is _UNSET else raw,
        type_name=type_name,
        file="config.ini",
        loaded=True,
        annotation=annotation,
    )


@pytest.fixture
def form() -> SettingForm:
    return SettingForm()


# ===========================================================================
# 版位
# ===========================================================================
def test_the_three_slots_fill_the_row_and_reach_the_right_edge(form):
    row = form.item(entry("ui.theme", "dark"))
    name, value, meta = row.layout

    assert (NAME_COLS + VALUE_COLS + META_COLS) == GRID_COLS
    assert (value.col, value.w) == (NAME_COLS, VALUE_COLS)
    assert (meta.col, meta.w) == (NAME_COLS + VALUE_COLS, META_COLS)
    assert meta.col + meta.w == GRID_COLS


def test_the_slots_touch_each_other(form):
    row = form.item(entry("ui.theme", "dark"))
    name, value, meta = row.layout

    assert (name.col, name.w, name.kind) == (0, NAME_COLS, KIND_LABEL)
    # 表单字段名用 ``field`` 变体（左对齐）：``caption`` 的右对齐是给窄槽短标签的。
    assert name.variant == VARIANT_FIELD
    assert name.col + name.w == value.col          # 首尾相接，行内没有空洞
    assert value.col + value.w == meta.col


def test_all_three_specs_pass_the_layout_health_check(form):
    """名字 / 分组行都得上 :func:`check_layout` 的基准线（右缘到 12 列、无空洞）。"""
    assert check_layout(form.item(entry("ui.theme", "dark")).layout) == ()
    keep = entry("ui.keep", True, type_name="bool")
    assert check_layout(form.item(keep).layout) == ()
    assert check_layout(form.item(entry("path.theme", Path("/tmp")) ).layout) == ()
    assert check_layout(form.group("Interface", "3").layout) == ()


def test_the_group_row_is_a_title_plus_a_separator_to_the_edge(form):
    row = form.group("Interface", "3")
    title, separator, count = row.layout

    assert (title.kind, title.variant) == (KIND_LABEL, VARIANT_GROUP)
    assert (title.col, title.w) == (0, NAME_COLS)
    assert separator.kind == KIND_SEPARATOR
    # 分隔线给右端的条数让出最后一列
    assert (separator.col, separator.w) == (NAME_COLS, VALUE_COLS + META_COLS - 1)
    assert count.kind == KIND_LABEL
    assert count.col + count.w == GRID_COLS


# ===========================================================================
# DataRole 里的键
# ===========================================================================
def test_an_item_row_carries_its_name_value_and_meta(form):
    row = form.item(entry("ui.theme", "dark"))

    # 名字槽显示**显示名**：``ui.theme`` 登记过名字，所以是 "Theme"（不是点号全名，
    # 也不是键名 —— 段标题已经说明这是哪一段）。全名在悬停提示里（见 model 的用例）。
    assert row.data[FIELD_NAME] == "Theme"
    assert row.data[FIELD_VALUE] == "dark"
    assert row.data[FIELD_META] == "str · config.ini"
    assert set(row.data) == {FIELD_NAME, FIELD_VALUE, FIELD_META}


def test_a_group_row_carries_its_title_and_count(form):
    row = form.group("Interface", "3/8")

    assert row.data[FIELD_TITLE] == "Interface"
    assert row.data[FIELD_COUNT] == "3/8"
    assert set(row.data) == {FIELD_TITLE, FIELD_COUNT}


def test_form_rows_are_frozen():
    row = FormRow(data={}, layout=())

    with pytest.raises(Exception):
        row.data = {FIELD_NAME: "x"}            # type: ignore[misc]


# ===========================================================================
# 值的形态（决定组件怎么读它）
# ===========================================================================
def test_kinds_decide_the_shape_of_the_value(form):
    keep = entry("ui.keep", True, type_name="bool")
    assert form.item(keep).layout[1].kind == KIND_CHECK
    assert form.item(entry("ui.n", 3, type_name="int")).layout[1].kind == KIND_NUMBER
    assert form.item(entry("ui.s", "x")).layout[1].kind == KIND_INPUT
    assert form.item(
        entry("path.theme", Path("/tmp"), type_name="Path")).layout[1].kind == (
            KIND_RAW_PATH)


def test_bools_stay_bools(form):
    """``"false"`` 字符串在 ``setChecked(bool(...))`` 眼里是真 —— 所以必须是真 bool。"""
    assert form.value_of(entry("ui.keep", True, type_name="bool")) is True
    assert form.value_of(entry("ui.keep", False, type_name="bool")) is False


def test_ints_stay_ints_and_bad_values_fall_back_to_zero(form):
    assert form.value_of(entry("ui.n", 42, type_name="int")) == 42
    assert form.value_of(entry("ui.n", "not-a-number", type_name="int")) == 0
    assert form.value_of(entry("ui.n", None, type_name="int")) == 0


def test_text_is_the_raw_string_not_the_formatted_one(form):
    """编辑器里的文本会被写回配置：空串必须是空串，而不是 ``format_value`` 的 ``""``。"""
    assert form.value_of(entry("ui.empty", "")) == ""
    assert form.value_of(entry("ui.none", None)) == "null"
    assert form.value_of(entry("viewer.key", "F11")) == "F11"


def test_non_string_values_use_the_one_line_form(form):
    assert form.value_of(entry("thumbs.sizes", ["a", "b"])) == '["a", "b"]'
    assert form.value_of(
        entry("path.theme", Path("/tmp"), type_name="Path")) == "/tmp"


# ===========================================================================
# 数字：小数位跟着值走；表示不了就退回文本
# ===========================================================================
def test_a_float_takes_its_decimal_places_from_the_value(form):
    """``0.25`` 要两位、``600.0`` 不要小数位：声明里没有精度信息，值才有。"""
    for value, decimals, step in ((0.25, 2, 0.01), (0.2, 1, 0.1), (600.0, 0, 1.0)):
        plan = form.plan_of(entry("ui.ratio", value, type_name="float",
                                  annotation=float))
        assert (plan.kind, plan.decimals, plan.step) == (
            KIND_NUMBER, decimals, step), value


def test_a_float_the_number_box_could_not_hold_stays_text(form):
    """科学计数法 / 超范围的值：数值格会把它抹平或截断，那就别给数值格。"""
    for value in (1e-07, 1e12):
        plan = form.plan_of(entry("ui.ratio", value, type_name="float",
                                  annotation=float))
        assert plan.kind == KIND_INPUT, value


def test_an_int_declared_with_a_fraction_stays_text(form):
    """声明是整数、值却是 3.5：数值格会四舍五入，等于改值。"""
    plan = form.plan_of(entry("task.proc", 3.5, type_name="int | None",
                              annotation=int | None))

    assert plan.kind == KIND_INPUT
    assert "不是整数" in plan.reason


def test_an_optional_number_is_the_disableable_box(form):
    row = form.item(entry("task.proc", 4, type_name="int | None",
                          annotation=int | None))

    assert row.layout[1].kind == KIND_NULLABLE_NUMBER
    assert row.data[FIELD_VALUE] == 4


def test_an_unset_optional_number_shows_as_unset_not_as_null(form):
    row = form.item(entry("task.proc", None, type_name="int | None",
                          annotation=int | None))

    assert row.layout[1].kind == KIND_NULLABLE_NUMBER
    assert row.data[FIELD_VALUE] is None         # 数值格自己表达"未设"


# ===========================================================================
# 从类型到组件的判断（见 ui/setting/kinds.py）：只读 / 下拉 / 声明优先
# ===========================================================================
def test_a_container_becomes_a_read_only_value(form):
    """容器只显示：文本形态按分隔符拆元素，原样写回会拆错。"""
    row = form.item(entry("thumb.specs", {"small": 128}, type_name="Dict[str, int]",
                          annotation=dict[str, int]))
    value = row.layout[1]

    assert (value.kind, value.variant) == (KIND_LABEL, VARIANT_VALUE)
    assert (value.col, value.w) == (NAME_COLS, VALUE_COLS)     # 版位与可改的值一致
    assert row.data[FIELD_VALUE] == '{"small": 128}'            # 一行展示写法


def test_two_candidates_become_a_check_box(form):
    from typing import Literal

    row = form.item(entry("ui.mode", "a", annotation=Literal["a", "b"]))
    value = row.layout[1]

    assert (value.kind, value.options) == (KIND_CHOICE, ("a", "b"))
    assert row.data[FIELD_VALUE] == "a"


def test_three_candidates_become_a_combo(form):
    from typing import Literal

    row = form.item(entry("ui.mode", "a", annotation=Literal["a", "b", "c"]))

    assert row.layout[1].kind == KIND_COMBO


def test_a_value_outside_the_declared_candidates_is_read_only(form):
    """下拉找不到当前值时会默默显示第一个候选 —— 那等于改显示了值，不如只读。"""
    from typing import Literal

    row = form.item(entry("ui.mode", "zzz", annotation=Literal["a", "b"]))

    assert (row.layout[1].kind, row.layout[1].variant) == (KIND_LABEL, VARIANT_VALUE)
    assert row.data[FIELD_VALUE] == "zzz"


def test_the_annotation_wins_over_the_displayed_type_name(form):
    """``type_name`` 是给人看的化名；能写不能写要看声明本身。

    声明有两种写法，页面给同一种格子：真 ``Optional[bool]`` 对象与注解字符串
    ``"Optional[bool]"``（``from __future__ import annotations`` 的模块里注解全是
    第二种）。而 ``type_name`` 只是它的展示形态 —— 声明说写不回去，就写不回去，
    哪怕 ``type_name`` 看着像个能写的类型。
    """
    from typing import Optional

    as_object = entry("source.xdg", True, type_name="Optional[bool]",
                      annotation=Optional[bool])
    as_text = entry("source.xdg", "true", type_name="Optional[bool]",
                    annotation="Optional[bool]")
    unservable = entry("source.xdg", "x", type_name="bool", annotation="wat")

    assert form.item(as_object).layout[1].kind == KIND_CHECK
    assert form.item(as_text).layout[1].kind == KIND_CHECK
    assert form.item(unservable).layout[1].variant == VARIANT_VALUE


def test_a_single_key_binding_is_a_key_recorder_showing_that_key(form):
    """``[viewer]`` 这种"一条键"的设置：格子里是那个键，点下去就能录。"""
    row = form.item(entry("viewer.next_asset", "Ctrl+Alt+N",
                          type_name="KeyBindings", annotation="KeyBindings"))

    assert row.layout[1].kind == KIND_KEYSEQ
    assert row.data[FIELD_VALUE] == "Ctrl+Alt+N"        # 不是集合的 JSON 形态


def test_a_key_collection_value_from_the_live_config_shows_the_key(form):
    """界面 boot 之后读出来的是 ``KeyBindings`` 对象，不是原文。"""
    from albuswall.ui.keymap.value_types import key_bindings_of

    row = form.item(entry("viewer.next_asset", key_bindings_of("Ctrl+Alt+N"),
                          type_name="KeyBindings", annotation="KeyBindings"))

    assert (row.layout[1].kind, row.data[FIELD_VALUE]) == (KIND_KEYSEQ, "Ctrl+Alt+N")


def test_an_unbound_key_collection_is_an_empty_key_recorder(form):
    """空集合 = 显式解绑：格子里是空的（录一下就绑上）。"""
    row = form.item(entry("detail.first", "[]",
                          type_name="KeyBindings", annotation="KeyBindings"))

    assert (row.layout[1].kind, row.data[FIELD_VALUE]) == (KIND_KEYSEQ, "")


def test_a_key_collection_with_several_keys_gets_one_cell_per_key(form):
    """一组键 = 同一行里并排几个键位格，末尾再留一格空的（录新键用）。

    委托没有"多键"控件，也不需要：``GridSpec`` 本来就一格一个子部件，值从
    ``data[spec.field]`` 取 —— 所以"多键"是**排法**，不是新组件。
    """
    row = form.item(entry("detail.previous", '["Left", "Up", "PgUp"]',
                          type_name="KeyBindings", annotation="KeyBindings"))

    cells = [spec for spec in row.layout if spec.kind == KIND_KEYSEQ]
    assert len(cells) == 4                      # 三条键 + 一格等着的空格子
    assert [cell.field for cell in cells] == [
        FIELD_VALUE, "value#1", "value#2", "value#3"]
    assert [row.data[cell.field] for cell in cells] == [
        "Left", "Up", "PgUp", ""]
    # 键位格铺满值槽：说明在左、注解在右，中间没有空洞
    assert check_layout(row.layout) == ()


def test_committing_one_key_cell_keeps_the_other_keys(form):
    """改一格 = 只改那一格：整行还原成一组键位（逗号仍是**和弦**分隔符）。"""
    row = form.item(entry("detail.previous", '["Left", "Up", "PgUp"]',
                          type_name="KeyBindings", annotation="KeyBindings"))
    edited = dict(row.data)
    edited["value#1"] = "Ctrl+Up"

    assert row.assemble(edited) == '["Left", "Ctrl+Up", "PgUp"]'


def test_clearing_a_key_cell_drops_that_key(form):
    """清空一格再提交 = 去掉那个键（空格子不写回去，``[]`` 是显式解绑）。"""
    row = form.item(entry("detail.previous", '["Left", "Up"]',
                          type_name="KeyBindings", annotation="KeyBindings"))
    edited = dict(row.data)
    edited[FIELD_VALUE] = ""

    assert row.assemble(edited) == '["Up"]'

    edited["value#1"] = ""
    assert row.assemble(edited) == "[]"


def test_a_chord_is_one_cell_not_two_keys(form):
    """和弦（``G, G``）是**一个**键位：它占一格，不会被拆成两条键。"""
    row = form.item(entry("detail.organize", "G, G",
                          type_name="KeyBindings", annotation="KeyBindings"))
    cells = [spec for spec in row.layout if spec.kind == KIND_KEYSEQ]

    assert row.data[FIELD_VALUE] == "G, G"
    assert row.data[cells[1].field] == ""
    assert row.assemble(row.data) == '["G, G"]'


def test_an_unchanged_key_row_is_not_reported_as_a_change(form):
    """同一组键位的三种写法（JSON / 单个文本 / KeyBindings）是同一件事。"""
    from albuswall.ui.keymap.value_types import key_bindings_of

    row = form.item(entry("detail.previous", '["Left", "Up"]',
                          type_name="KeyBindings", annotation="KeyBindings"))

    assert row.same('["Left", "Up"]', key_bindings_of(["Left", "Up"]))
    assert row.same('["Left", "Up"]', '["Left", "Up"]')
    assert not row.same('["Left", "Up", "PgUp"]', '["Left", "Up"]')


def test_key_cells_are_spread_evenly_over_the_bands(form):
    """四格不排成 3+1（最后一格会独占整个值槽），而是 2+2。"""
    from albuswall.ui.setting.rows import key_band_sizes

    assert key_band_sizes(1) == (1,)
    assert key_band_sizes(2) == (2,)
    assert key_band_sizes(3) == (3,)
    assert key_band_sizes(4) == (2, 2)
    assert key_band_sizes(7) == (3, 2, 2)

    row = form.item(entry("detail.previous", '["Left", "Up", "PgUp"]',
                          type_name="KeyBindings", annotation="KeyBindings"))
    cells = [spec for spec in row.layout if spec.kind == KIND_KEYSEQ]
    widths = {(spec.row, spec.w) for spec in cells}
    assert widths == {(0, 3), (1, 3)}       # 两带、各两格、各 3 列
    assert check_layout(row.layout) == ()


def test_a_long_key_group_grows_downwards_instead_of_dropping_keys(form):
    """一组键没有上限：放满一行就往下排，不能悄悄丢掉看不见的那几条。"""
    texts = ["Left", "Up", "PgUp", "H", "K", "J"]
    row = form.item(entry(
        "detail.previous", '["Left", "Up", "PgUp", "H", "K", "J"]',
        type_name="KeyBindings", annotation="KeyBindings"))

    cells = [spec for spec in row.layout if spec.kind == KIND_KEYSEQ]
    assert len(cells) == len(texts) + 1
    # 三个一行，往下排（六条键 + 一格空的 = 三带）
    assert {cell.row for cell in cells} == {0, 1, 2}
    assert check_layout(row.layout) == ()
    assert row.assemble(row.data) == json.dumps(texts)


def test_every_key_row_shape_passes_the_layout_health_check(form):
    """一条键 / 多条键 / 空集合 / 和弦：四种形状的行都要符合基准线。"""
    for text in ("Ctrl+Alt+N", '["Left", "Up"]', "[]", "G, G"):
        row = form.item(entry(
            "viewer.next_asset", text,
            type_name="KeyBindings", annotation="KeyBindings"))

        assert check_layout(row.layout) == (), text


def test_a_value_that_is_not_a_key_binding_is_read_only(form):
    row = form.item(entry("viewer.next_asset", "not a key",
                          type_name="KeyBindings", annotation="KeyBindings"))

    assert row.layout[1].variant == VARIANT_VALUE


def test_read_only_rows_still_pass_the_layout_health_check(form):
    layout = form.item(entry("thumb.specs", {"a": 1}, annotation=dict[str, int])).layout

    assert check_layout(layout) == ()


# ===========================================================================
# 路径行：编辑**原文**，浏览目录或文件（见 rows.browse_of）
# ===========================================================================
# `[path]` 的值是 `${path:preference}/theme` 这种模板、`[files]` 的值是
# `log_config.ini` 这种相对名 —— 那些就是文件里真正写的文本。把它换算成绝对路径
# 再让用户改，等于悄悄改掉设置的意思；所以格子里是原文，浏览只负责"往原文里填一段
# 路径"。目录 / 文件由设置本身决定（不是两个控件）。

def test_a_directory_row_shows_the_raw_template_and_browses_dirs(form):
    row = form.item(entry(
        "path.theme", "/home/u/.local/share/a/theme",
        raw="${path:preference}/theme"))

    value = row.layout[1]
    assert (value.kind, value.browse) == (KIND_RAW_PATH, BROWSE_DIR)
    assert row.data[FIELD_VALUE] == "${path:preference}/theme"   # 原文，不是解析结果
    assert value.resolved == "/home/u/.local/share/a/theme"      # ⇄ 预览


def test_a_file_name_row_browses_files_and_keeps_the_name(form):
    """``[files]`` 的值是**文件名**：选完只写名字，别写成绝对路径（模板一拼就错）。"""
    row = form.item(entry("files.log", "log_config.ini"))

    value = row.layout[1]
    assert (value.kind, value.browse) == (KIND_RAW_PATH, BROWSE_NAME)
    assert row.data[FIELD_VALUE] == "log_config.ini"
    # 没有模板 → 原文与解析结果一样，没有可预览的东西
    assert value.resolved == ""


def test_a_path_row_outside_the_two_sections_is_recognised_by_name(form):
    """``[log]`` 里只有 ``config`` 是路径；``level`` 还是普通文本格。"""
    config = form.item(entry(
        "log.config", "/home/u/.config/a/log_config.ini",
        raw="${path:config}/${files:log}", type_name="str | None",
        annotation="str | None"))
    level = form.item(entry("log.level", "DEBUG", type_name="str | None",
                           annotation="str | None"))

    assert (config.layout[1].kind, config.layout[1].browse) == (
        KIND_RAW_PATH, BROWSE_FILE)
    assert config.data[FIELD_VALUE] == "${path:config}/${files:log}"
    assert level.layout[1].kind == KIND_INPUT


def test_a_declared_path_is_a_directory_cell(form):
    """声明是 ``Path`` 的行（``path.cache`` 这些）本来就是目录。"""
    row = form.item(entry("path.cache", Path("/home/u/.cache/a"),
                          type_name="Path", annotation=Path))

    assert (row.layout[1].kind, row.layout[1].browse) == (KIND_RAW_PATH, BROWSE_DIR)
    assert row.data[FIELD_VALUE] == "/home/u/.cache/a"


def test_a_read_only_row_is_not_turned_into_a_path_cell(form):
    """写不回去的行不升级成路径格：给个编辑器只会换来一次报错。"""
    row = form.item(entry("files.log", "x", annotation="wat"))

    assert row.layout[1].kind == KIND_LABEL
    assert row.layout[1].browse == ""


def test_an_ordinary_text_setting_stays_a_text_cell(form):
    assert form.item(entry("ui.theme", "dark")).layout[1].kind == KIND_INPUT
    assert form.item(entry("thumbnail.image_format", "JPEG")).layout[1].kind == (
        KIND_INPUT)


# ===========================================================================
# 注解：设置为默认 / 重设 的行怎么标
# ===========================================================================
def _annotated(**kwargs) -> SettingEntry:
    """一行"有默认值、文件里有一行"的设置，按需改状态字段。"""
    base = dict(
        name="ui.theme", section="ui", key="theme", value="dark", raw="dark",
        default="default", has_default=True, type_name="str", file="config.ini",
        loaded=True,
    )
    base.update(kwargs)
    return SettingEntry(**base)


def test_an_ordinary_row_has_no_state_annotation(form):
    assert form.meta_of(_annotated()) == "str · config.ini"


def test_a_row_set_as_default_is_annotated_default(form):
    """右键「设置为默认」之后：文件里没有这一行，注解标 ``default``。"""
    meta = form.meta_of(_annotated(deleted=True))

    assert meta.endswith("· default")


def test_a_row_never_configured_is_also_default(form):
    """没有配置过也是"当前值就是默认值"：同一句话。"""
    assert form.meta_of(_annotated(loaded=False)).endswith("· default")


def test_a_reset_row_is_not_annotated(form):
    """「重设」把默认值写成普通的值：这一行没有 ``default`` 标记。"""
    meta = form.meta_of(_annotated(deleted=False, loaded=True))

    assert "default" not in meta.split(" · ")[1:]


def test_a_pending_default_is_unsaved_first(form):
    """还没落盘时先报 ``unsaved``（那是更急的状态）。"""
    meta = form.meta_of(_annotated(deleted=True, dirty=True))

    assert meta.endswith("· unsaved")
