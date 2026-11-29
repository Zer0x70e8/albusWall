#
"""JSON codec：类型保真、``DELETE`` 删键、可读性错误。

JSON 侧的失败模式与 INI 完全不同：这里没有「文本歧义」，只有「结构不合法」
与「类型丢失」。所以用例集中在两件事：**原生类型原样进出**，以及**删除标记
只删它该删的那一个键**（``0`` / ``False`` / ``""`` / ``[]`` / ``{}`` 都不是
删除标记，这一点必须钉死）。
"""

from __future__ import annotations

import json

import pytest

from albuswall.configue.ports import DELETE
from albuswall.infrastructure.config.json_ import (
    JsonBackend,
    is_delete,
    parse_text,
    render_text,
)
from albuswall.infrastructure.config.resolve import ConfigFileNotFound
from albuswall.infrastructure.config.textstore import ConfigEncodingError

BACKEND = JsonBackend()


# ==================== 类型保真 ====================

def test_native_types_survive_the_roundtrip():
    tree = {
        "core": {
            "debug": True,
            "hidden": False,
            "port": 8080,
            "ratio": 1.5,
            "name": "app",
            "nothing": None,
            "tags": ["a", "b"],
            "nested": {"k": 1},
        },
    }

    assert parse_text(render_text(tree)) == tree


def test_true_is_not_stringified():
    text = render_text({"core": {"debug": True}})

    assert '"debug": true' in text
    assert '"True"' not in text
    assert parse_text(text)["core"]["debug"] is True


def test_null_is_preserved():
    text = render_text({"core": {"port": None}})

    assert '"port": null' in text
    assert parse_text(text)["core"]["port"] is None


def test_unicode_is_not_escaped():
    text = render_text({"core": {"name": "\u4e2d\u6587"}})

    assert "\u4e2d\u6587" in text


def test_render_is_stable_and_ends_with_a_newline():
    tree = {"b": {"z": 1, "a": 2}, "a": {"m": 3}}

    text = render_text(tree)

    assert text.endswith("\n")
    assert text == render_text(tree)
    # 键序稳定（sort_keys），diff 才不会满屏噪音
    assert text.index('"a"') < text.index('"b"')
    assert text.index('"a": 2') < text.index('"z": 1')


def test_empty_text_parses_to_empty_tree():
    assert parse_text("") == {}
    assert parse_text("\n  \n") == {}


def test_render_of_empty_tree_is_an_empty_object():
    assert parse_text(render_text({})) == {}


# ==================== DELETE ====================

def test_delete_removes_the_key():
    tree = {"core": {"port": 80, "host": DELETE}}

    assert parse_text(render_text(tree)) == {"core": {"port": 80}}


def test_delete_that_empties_a_section_drops_the_section():
    assert parse_text(render_text({"core": {"host": DELETE}})) == {}


def test_empty_section_is_kept():
    assert parse_text(render_text({"core": {}})) == {"core": {}}


def test_delete_is_not_confused_with_falsy_values():
    assert is_delete(DELETE) is True
    for value in (0, False, "", [], {}, None, "DELETE"):
        assert is_delete(value) is False

    tree = {"core": {"zero": 0, "no": False, "empty": "", "list": [], "obj": {}}}
    assert parse_text(render_text(tree)) == tree


# ==================== 结构错误 ====================

def test_invalid_json_raises():
    with pytest.raises(ConfigEncodingError):
        parse_text("{not json")


def test_root_must_be_an_object():
    with pytest.raises(ConfigEncodingError):
        parse_text("[1, 2, 3]")


def test_section_must_be_an_object():
    with pytest.raises(ConfigEncodingError):
        parse_text('{"core": 1}')


def test_render_rejects_non_mapping_section_body():
    with pytest.raises(ConfigEncodingError):
        render_text({"core": "not a dict"})


# ==================== 后端接口 ====================

def test_backend_name_and_delegation():
    tree = {"core": {"debug": True}}

    assert BACKEND.name == "json"
    assert BACKEND.parse_text(BACKEND.render_text(tree)) == tree


def test_backend_resolve(tmp_path):
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")

    assert BACKEND.resolve(tmp_path / "state") == target

    with pytest.raises(ConfigFileNotFound):
        BACKEND.resolve(tmp_path / "missing")


def test_render_output_is_valid_json():
    text = render_text({"core": {"debug": True, "tags": ["a"]}})

    assert json.loads(text) == {"core": {"debug": True, "tags": ["a"]}}
