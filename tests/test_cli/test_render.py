# test_render: the output layer (table / JSON / CJK alignment / option stripping).

"""``cli.render`` 是 CLI 唯一的渲染层，钉住四件事：

1. **两种格式**：默认 ``table``（给人看），``--json`` 才给 JSON；``--format=json``
   与 ``--format json`` 两种写法等价；
2. **递归排版**：``key: value`` 对齐块、同构 dict 列表 → 表格、嵌套容器缩进展开、
   标量列表挤成一行；
3. **对齐与标记**：CJK 字符按两列宽算，表格单元格里的布尔是 ``✓`` / ``-``；
4. **输出选项只属于客户端**：``--json`` / ``--format`` 从请求里摘掉，不转发给
   实例、不进 handler 参数。
"""

from __future__ import annotations

import json

import pytest

from albuswall.cli.argv import ArgvError, parse_command_line
from albuswall.cli.render import (
    DEFAULT_FORMAT,
    FORMATS,
    mark,
    output_options,
    render,
    render_table,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ---------------------------------------------------------------------------
# 格式解析 + 摘除输出选项
# ---------------------------------------------------------------------------

def test_default_format_is_the_human_one():
    assert DEFAULT_FORMAT == "table"
    assert DEFAULT_FORMAT in FORMATS


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("config list", "table"),
        ("config list --json", "json"),
        ("config list --format=json", "json"),
        ("config list --format json", "json"),
        ("config list --format=table", "table"),
        ("config list --format table", "table"),
    ],
)
def test_output_options_read_every_spelling(line, expected):
    fmt, _ = output_options(parse_command_line(line))
    assert fmt == expected


def test_output_options_strip_themselves_from_the_request():
    request = parse_command_line("config list keep --json")
    fmt, cleaned = output_options(request)

    assert fmt == "json"
    assert cleaned == {"cmd": "config", "args": ["list", "keep"], "kwargs": {}}
    # 入参不被改写：调用方可能还要用原始请求
    assert request["kwargs"]["json"] is True


def test_output_options_keep_real_arguments():
    _, cleaned = output_options(
        parse_command_line("config set path.cache /tmp/x --namespace=all"),
    )
    assert cleaned["args"] == ["set", "path.cache", "/tmp/x"]
    assert cleaned["kwargs"] == {"namespace": "all"}


@pytest.mark.parametrize(
    "line", ["config list --format=yaml", "config list --format yaml"],
)
def test_unknown_format_is_a_usage_error(line):
    with pytest.raises(ArgvError, match="unknown --format"):
        output_options(parse_command_line(line))


# ---------------------------------------------------------------------------
# 表格
# ---------------------------------------------------------------------------

def test_render_table_aligns_cjk_by_display_width():
    """``名字`` 占 4 列（两个 CJK 宽字符），``ablum`` 占 5 列：列宽按显示宽度取大。

    按 ``len()`` 补空格会得到 ``名字   size`` 这种歪掉的表——这条用例钉住
    第二列从同一显示列开始。
    """
    table = render_table(["名字", "size"], [["歌", 1], ["ablum", 22]])

    assert table.splitlines() == [
        "名字   size",
        "-----  ----",
        "歌     1",
        "ablum  22",
    ]


def test_render_table_marks_booleans():
    table = render_table(["name", "dirty"], [["a", True], ["b", False]])
    lines = table.splitlines()[2:]
    assert lines[0].endswith("✓")
    assert lines[1].endswith("-")


def test_render_table_without_rows_still_gives_a_header():
    assert render_table(["a"], []).splitlines()[0] == "a"


def test_mark_is_the_source_of_the_marks():
    assert mark(True) == "✓"
    assert mark(False) == "-"


# ---------------------------------------------------------------------------
# render：人读 / JSON
# ---------------------------------------------------------------------------

def test_render_json_is_indented_and_keeps_chinese():
    text = render({"名": [1, 2]}, "json")
    assert '"名"' in text
    assert json.loads(text) == {"名": [1, 2]}


def test_render_strings_pass_through_in_both_formats():
    assert render("hello", "json") == "hello"
    assert render("hello") == "hello"


def test_render_mapping_is_an_aligned_key_value_block():
    assert render({"a": 1, "bb": "x"}) == "a : 1\nbb: x"


def test_render_scalar_lists_stay_on_one_line():
    assert render({"items": [1, 2]}) == "items: 1, 2"
    assert render({"keys": ["Ctrl+Q"]}) == "keys: Ctrl+Q"
    assert render({"none": [], "empty": {}}) == "none : -\nempty: -"


def test_render_nested_mappings_are_indented():
    text = render({"files": {"defaults": "a.ini", "user": "-"}})
    assert text.splitlines() == ["files:", "  defaults: a.ini", "  user    : -"]


def test_render_nested_uniform_dicts_become_an_indented_table():
    """``ui.shortcuts`` 的形状：顶层几个键，``commands`` 是表。"""
    text = render({
        "files": {"defaults": "d.ini"},
        "commands": [
            {"command": "app.quit", "effective_keys": ["Ctrl+Q"]},
            {"command": "app.settings", "effective_keys": ["Ctrl+,"]},
        ],
        "conflicts": [],
    })
    lines = text.splitlines()
    assert lines[0] == "files:"
    assert lines[1] == "  defaults: d.ini"
    assert lines[2] == "commands:"
    assert lines[3].split() == ["command", "effective_keys"]
    assert lines[5].split()[0] == "app.quit"
    assert lines[-1] == "conflicts: -"


def test_render_list_of_uniform_dicts_becomes_a_table():
    text = render([{"name": "a", "n": 1}, {"name": "b", "n": 2}])
    assert text.splitlines() == ["name  n", "----  -", "a     1", "b     2"]


def test_render_ragged_list_is_numbered():
    text = render([{"a": 1}, {"b": 2}])
    assert text.splitlines()[0] == "1. a: 1"
    assert text.splitlines()[1] == "2. b: 2"


def test_render_nested_list_inside_a_table_is_joined():
    text = render([{"name": "a", "keys": [1, 2]}])
    assert "1, 2" in text and "[" not in text


def test_render_scalars_and_empty_containers():
    assert render(7) == "7"
    assert render(True) == "True"
    assert render(None) == "-"
    assert render([]) == "-"
    assert render({}) == "-"


# ---------------------------------------------------------------------------
# 自动美化 JSON（结果里的 JSON 文本也解出来）+ --compact
# ---------------------------------------------------------------------------

def test_json_output_is_pretty_by_default():
    text = render({"a": 1, "b": [1, 2]}, "json")
    assert text == json.dumps({"a": 1, "b": [1, 2]}, ensure_ascii=False, indent=2)


def test_a_json_string_result_is_decoded_and_prettified():
    """命令把 JSON 当字符串返回（或某列存的是 JSON 文本）→ 解出来再美化。"""
    payload = json.dumps({"tags": ["a", "b"], "n": 2}, ensure_ascii=False)

    text = render(payload, "json")

    assert text == json.dumps(
        {"tags": ["a", "b"], "n": 2}, ensure_ascii=False, indent=2,
    )
    assert "\n" in text                      # 真的换行缩进了，不是一行


def test_a_plain_string_is_left_alone():
    """不是 JSON 文本 → 「字符串就是最终输出」的惯例不变。"""
    assert render("hello", "json") == "hello"
    assert render("  两行\n文本 ", "json") == "  两行\n文本 "


def test_scalar_json_like_strings_are_not_touched():
    """``"123"`` / ``"true"`` 这种没有形状的标量 JSON 不该被"美化"。"""
    for text in ("123", "true", '"abc"', "null"):
        assert render(text, "json") == text


def test_a_broken_json_string_is_left_alone():
    assert render("[1, 2", "json") == "[1, 2"


def test_compact_format_is_the_same_json_without_indentation():
    value = {"a": 1, "b": [1, 2]}

    assert render(value, "compact") == json.dumps(value, ensure_ascii=False)
    assert "\n" not in render(value, "compact")


def test_compact_leaves_json_strings_alone():
    payload = json.dumps({"a": 1})
    assert render(payload, "compact") == payload


@pytest.mark.parametrize(("line", "expected"), [
    ("config list --compact", "compact"),
    ("config list --compact=true", "compact"),
    ("config list --compact=false", "table"),
    ("config list --format=compact", "compact"),
    ("config list --format compact", "compact"),
    # 两个都给时 compact 赢（更具体的那一个；与书写顺序无关）
    ("config list --json --compact", "compact"),
    ("config list --compact --json", "compact"),
])
def test_compact_is_a_format_and_an_option(line, expected):
    fmt, _ = output_options(parse_command_line(line))
    assert fmt == expected


def test_compact_is_stripped_from_the_request():
    """``--compact`` 与 ``--json`` 一样只属于客户端，不转发给实例。"""
    fmt, cleaned = output_options(parse_command_line("config list --compact"))
    assert fmt == "compact"
    assert cleaned == {"cmd": "config", "args": ["list"], "kwargs": {}}
