#
"""INI codec 值域矩阵：``render_text → parse_text`` 恒等，或者**明确报错**。

永远不允许的第三种结果：写出去、读回来变成别的值。所以每个用例要么断言
往返恒等，要么断言 :class:`ConfigEncodingError`——「悄悄变了一点」不算通过。

矩阵覆盖需求 4.6：换行 / 首尾空白 / 大小写 / ``#`` / ``;`` / ``%`` / ``${}``
/ 引号 / 逗号 / 空串，外加插值环、未定义引用、点号展开与 ``resolve``。
"""

from __future__ import annotations

import pytest

from albuswall.infrastructure.config.ini import (
    DEFAULT_SECTION,
    IniBackend,
    expand_dots,
    expand_interpolation,
    parse_text,
    render_text,
)
from albuswall.infrastructure.config.resolve import (
    AmbiguousConfigFile,
    ConfigFileNotFound,
    resolve_candidates,
)
from albuswall.infrastructure.config.textstore import ConfigEncodingError

BACKEND = IniBackend()


def _roundtrip(value: str) -> str:
    """单值往返：渲染成 INI 文本再读回来，返回读到的值。"""
    text = render_text({"s": {"k": value}})
    return parse_text(text)["s"]["k"]


# ==================== 值域矩阵 ====================

@pytest.mark.parametrize(
    "value",
    [
        "plain",
        "with space",
        "a=b",                     # 值里的 '=' 不影响 key 解析
        "a:b",
        "trailing,comma,",
        "leading#hash",
        "semi;colon",
        "hash # inside",
        "percent %s %d 100%",
        '"quoted"',
        "'single'",
        "caf\u00e9 \u4e2d\u6587",
        "back\\slash",
        "tab\tinside",
        "url=https://example.com/a?b=c",
        "[]brackets",
        "-3.14",
        "",
        " ",
        "\t",
    ],
)
def test_roundtrip_is_identity_or_explicit_error(value):
    try:
        got = _roundtrip(value)
    except ConfigEncodingError:
        return  # 明确报错也是允许的结果
    assert got == value


@pytest.mark.parametrize("value", ["", "plain", "a b", "caf\u00e9"])
def test_common_values_survive_exactly(value):
    assert _roundtrip(value) == value


@pytest.mark.parametrize("value", [" ", "\t", "  "])
def test_whitespace_only_values_are_rejected(value):
    """纯空白会被 INI 解析器吃成空串 → 明确报错，而不是悄悄变成 ``""``。"""
    with pytest.raises(ConfigEncodingError):
        render_text({"s": {"k": value}})


def test_leading_or_trailing_whitespace_is_rejected_not_silently_trimmed():
    """首尾空白会被 INI 解析器吃掉 → 必须报错，不能写一个读不回来的值。"""
    with pytest.raises(ConfigEncodingError):
        render_text({"s": {"k": "  padded  "}})


def test_embedded_newline_is_rejected():
    with pytest.raises(ConfigEncodingError) as excinfo:
        render_text({"s": {"k": "line1\nline2"}})

    assert "line break" in str(excinfo.value)


def test_embedded_crlf_is_rejected():
    with pytest.raises(ConfigEncodingError):
        render_text({"s": {"k": "a\r\nb"}})


def test_key_case_is_preserved():
    """``optionxform = str``：键名大小写归一（不 lower）——写什么读什么。"""
    text = render_text({"S": {"Debug": "true", "PORT": "80"}})
    tree = parse_text(text)

    assert tree == {"S": {"Debug": "true", "PORT": "80"}}


def test_section_name_case_and_content_are_preserved():
    tree = parse_text("[MiXeD]\nKeyName = Value\n")

    assert tree == {"MiXeD": {"KeyName": "Value"}}


def test_values_that_are_not_strings_are_rendered_as_text():
    text = render_text({"s": {"flag": True, "count": 3, "ratio": 1.5, "none": None}})

    assert parse_text(text)["s"] == {
        "flag": "true",
        "count": "3",
        "ratio": "1.5",
        "none": "",
    }


def test_sequence_without_serializing_first_is_rejected():
    with pytest.raises(ConfigEncodingError):
        render_text({"s": {"items": ["a", "b"]}})


# ==================== 插值 ====================

def test_interpolation_within_section():
    tree = parse_text("[path]\nconfig = /c\ntheme = ${config}/theme\n")

    assert tree["path"]["theme"] == "/c/theme"


def test_interpolation_across_sections():
    tree = parse_text("[a]\nbase = /x\n[b]\npath = ${a:base}/sub\n")

    assert tree["b"]["path"] == "/x/sub"


def test_interpolation_is_transitive():
    tree = parse_text("[a]\nx = 1\ny = ${x}\nz = ${y}\n")

    assert tree["a"]["z"] == "1"


def test_undefined_interpolation_is_kept_by_default():
    """随包 ``conf.ini`` 的 ``${path:config}`` 依赖启动期注入，读文件时不存在。"""
    tree = parse_text("[path]\ntheme = ${path:config}/theme\n")

    assert tree["path"]["theme"] == "${path:config}/theme"


def test_undefined_interpolation_is_an_error_in_strict_mode():
    with pytest.raises(ConfigEncodingError) as excinfo:
        parse_text("[path]\ntheme = ${path:config}/theme\n", strict_interpolation=True)

    assert "undefined interpolation" in str(excinfo.value)


def test_circular_interpolation_is_always_an_error():
    with pytest.raises(ConfigEncodingError) as excinfo:
        parse_text("[a]\nx = ${y}\ny = ${x}\n")

    assert "circular reference" in str(excinfo.value)


def test_self_reference_is_a_cycle():
    with pytest.raises(ConfigEncodingError):
        parse_text("[a]\nx = ${x}\n")


def test_all_interpolation_problems_are_reported_at_once():
    """一次把问题指全，而不是遇到第一个就抛。"""
    with pytest.raises(ConfigEncodingError) as excinfo:
        parse_text(
            "[a]\nx = ${missing1}\ny = ${missing2}\n",
            strict_interpolation=True,
        )

    message = str(excinfo.value)
    assert "missing1" in message
    assert "missing2" in message


def test_expand_interpolation_accepts_a_flat_mapping():
    flat = {("a", "x"): "1", ("a", "y"): "${x}"}

    assert expand_interpolation(flat) == {("a", "x"): "1", ("a", "y"): "1"}


# ==================== 点号展开 ====================

def test_dotted_keys_become_nested_dicts():
    tree = parse_text("[a]\nx.y = 1\nx.z.w = 2\n")

    assert tree == {"a": {"x": {"y": "1", "z": {"w": "2"}}}}
    # 反向：嵌套 dict 渲染回点号键
    assert parse_text(render_text(tree)) == tree


def test_dotted_key_collision_is_rejected():
    with pytest.raises(ConfigEncodingError):
        parse_text("[a]\nx = 1\nx.y = 2\n")


def test_key_with_empty_dot_segment_is_kept_literal():
    tree = expand_dots({("a", "x..y"): "1"})

    assert tree == {"a": {"x..y": "1"}}


# ==================== 解析边界 ====================

def test_empty_text_parses_to_empty_tree():
    assert parse_text("") == {}
    assert BACKEND.parse_text("   \n\n") == {}


def test_keys_without_section_go_to_the_default_section():
    assert parse_text("key = value\n") == {DEFAULT_SECTION: {"key": "value"}}


def test_comments_are_ignored():
    assert parse_text("# c\n; c\n[a]\n# c\nk = v\n") == {"a": {"k": "v"}}


def test_continuation_lines_are_folded():
    """``configparser`` 用 ``\\n`` 拼接续行（与旧 ``RawINIParser`` 一致）。

    这种值**写不回去**：``render_text`` 会以 D1 明确报错，而不是写出一条
    读回来会变形的行——需要多行内容请先序列化成 JSON 之类的单行形态。
    """
    tree = parse_text("[a]\nk = one\n  two\n")

    assert tree["a"]["k"] == "one\ntwo"
    with pytest.raises(ConfigEncodingError):
        render_text(tree)


def test_duplicate_option_is_an_encoding_error():
    with pytest.raises(ConfigEncodingError):
        parse_text("[a]\nk = 1\nk = 2\n")


def test_render_keeps_unrelated_lines_of_the_original():
    original = "# header\n[a]\nkeep = 1\ndrop = 2\n\n# tail\n"

    text = render_text({"a": {"keep": "9"}}, original=original)

    assert "# header" in text
    assert "keep = 9" in text
    assert "drop = 2" in text
    assert "# tail" in text


def test_render_appends_a_brand_new_section():
    text = render_text({"b": {"k": "1"}}, original="[a]\nk = v\n")

    assert parse_text(text) == {"a": {"k": "v"}, "b": {"k": "1"}}


def test_render_of_empty_tree_with_original_is_a_no_op():
    original = "[a]\nk = v\n"

    assert render_text({}, original=original) == original


# ==================== resolve ====================

def test_resolve_finds_existing_file(tmp_path):
    target = tmp_path / "conf.ini"
    target.write_text("[a]\n", encoding="utf-8")

    assert BACKEND.resolve(tmp_path / "conf") == target


def test_resolve_missing_file_raises(tmp_path):
    with pytest.raises(ConfigFileNotFound):
        BACKEND.resolve(tmp_path / "nope")


def test_resolve_ambiguous_is_an_error(tmp_path):
    (tmp_path / "conf").write_text("", encoding="utf-8")
    (tmp_path / "conf.ini").write_text("", encoding="utf-8")

    with pytest.raises(AmbiguousConfigFile):
        BACKEND.resolve(tmp_path / "conf")


def test_resolve_candidates_keeps_the_old_semantics(tmp_path):
    """已带后缀 + 再补一次后缀的形态也算候选（手滑产物要报歧义）。"""
    (tmp_path / "state.json").write_text("{}", encoding="utf-8")
    (tmp_path / "state.json.json").write_text("{}", encoding="utf-8")

    with pytest.raises(AmbiguousConfigFile):
        resolve_candidates(tmp_path / "state.json", ".json")
