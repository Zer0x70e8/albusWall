#
"""管道端到端：``read_document → parse_text → deserialize``（以及反向）。

这条链路就是需求里的「读流程 / 写流程」：

* 读：``textstore.read_document`` → ``ParserBackend.parse_text``（含插值）→
  ``Serializer.deserialize``（默认值合并 + 类型推断）；
* 写：``Serializer.serialize`` → ``ParserBackend.render_text``（可回读校验）→
  ``textstore.write_document``（陈旧检测 + fsync）。

用例全部落在临时目录，不碰用户的 ``~/.config``；只有「存量文件能读」那组读
的是随包 ``resources/config/*.ini``（只读，不改）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from albuswall.configue.ports import DELETE
from albuswall.configue.serializer import DefaultSerializer
from albuswall.infrastructure.config import (
    IniBackend,
    JsonBackend,
    read_document,
    write_document,
)

SHIPPED_CONFIG = (
    Path(__file__).resolve().parents[2] / "src" / "albuswall" / "resources" / "config"
)

INI = IniBackend()
JSON = JsonBackend()
TEXT = DefaultSerializer()          # INI：叶子是文本
NATIVE = DefaultSerializer(native=True)  # JSON：叶子是原生类型

SCHEMA = {
    ("core", "debug"): bool,
    ("core", "port"): int,
    ("core", "ratio"): float,
    ("core", "tags"): list[str],
    ("window", "columns"): int,
}

DEFAULTS = {
    "core": {"debug": False, "port": 8080, "ratio": 1.5, "tags": [], "name": "app"},
    "window": {"columns": 0},
}


# ==================== 读流程 ====================

def test_read_parse_deserialize(tmp_path):
    target = tmp_path / "conf.ini"
    target.write_text(
        "[core]\n"
        "debug = true\n"
        "port = 9000\n"
        "ratio = 2.5\n"
        "tags = a, b\n"
        "name = custom\n"
        "[window]\n"
        "columns = 4\n",
        encoding="utf-8",
    )

    doc = read_document(target)
    typed = TEXT.deserialize(INI.parse_text(doc.text), schema=SCHEMA, defaults=DEFAULTS)

    assert typed == {
        "core": {
            "debug": True,
            "port": 9000,
            "ratio": 2.5,
            "tags": ["a", "b"],
            "name": "custom",
        },
        "window": {"columns": 4},
    }


def test_defaults_are_not_mutated(tmp_path):
    target = tmp_path / "conf.ini"
    target.write_text("[core]\nport = 1\n", encoding="utf-8")

    snapshot = json.loads(json.dumps(DEFAULTS))
    typed = TEXT.deserialize(
        INI.parse_text(read_document(target).text),
        schema=SCHEMA,
        defaults=DEFAULTS,
    )

    assert DEFAULTS == snapshot
    assert typed["core"] is not DEFAULTS["core"]
    assert typed["core"]["tags"] is not DEFAULTS["core"]["tags"]
    typed["core"]["tags"].append("x")
    assert DEFAULTS["core"]["tags"] == []


def test_missing_file_returns_defaults(tmp_path):
    typed = TEXT.deserialize(
        INI.parse_text(read_document(tmp_path / "nope.ini").text),
        schema=SCHEMA,
        defaults=DEFAULTS,
    )

    assert typed == DEFAULTS
    assert typed is not DEFAULTS
    assert typed["core"] is not DEFAULTS["core"]


def test_defaults_none_equals_empty_mapping():
    first = TEXT.deserialize({"core": {"port": "1"}}, schema=SCHEMA, defaults=None)
    second = TEXT.deserialize({"core": {"port": "1"}}, schema=SCHEMA, defaults={})

    assert first == second == {"core": {"port": 1}}


def test_type_inference_falls_back_to_default_value_type():
    """没有 schema 时，用默认值同路径的类型推断（``port`` 是 int）。"""
    typed = TEXT.deserialize(
        {"core": {"port": "1234"}},
        defaults={"core": {"port": 8080}},
    )

    assert typed == {"core": {"port": 1234}}


def test_native_values_pass_through_untouched():
    """codec 原生非 str 透传：JSON 的 ``true`` / ``null`` 不需要再推断。"""
    typed = TEXT.deserialize({"core": {"debug": True, "extra": None}})

    assert typed == {"core": {"debug": True, "extra": None}}


# ==================== 写流程 ====================

def test_serialize_render_write_roundtrip(tmp_path):
    target = tmp_path / "conf.ini"
    typed = {
        "core": {"debug": True, "port": 9000, "ratio": 2.5, "tags": ["a", "b"],
                 "name": "custom"},
        "window": {"columns": 4},
    }

    edit_tree = TEXT.serialize(typed, schema=SCHEMA)
    doc = read_document(target)
    write_document(doc, INI.render_text(edit_tree))

    assert target.read_text(encoding="utf-8") == (
        "[core]\n"
        "debug = true\n"
        "port = 9000\n"
        "ratio = 2.5\n"
        "tags = a, b\n"
        "name = custom\n"
        "\n"  # 追加 section 时 _transform 会用一个空行隔开（与旧写回一致）
        "[window]\n"
        "columns = 4\n"
    )

    again = TEXT.deserialize(
        INI.parse_text(read_document(target).text), schema=SCHEMA, defaults=DEFAULTS,
    )
    assert again == typed


def test_write_path_preserves_comments_and_order(tmp_path):
    target = tmp_path / "conf.ini"
    original = (
        "# top comment\n"
        "[core]\n"
        "debug = false  # keep me\n"
        "port = 8080\n"
        "\n"
        "# trailing comment\n"
    )
    target.write_text(original, encoding="utf-8")
    doc = read_document(target)

    edit_tree = TEXT.serialize({"core": {"port": 9001}}, schema={("core", "port"): int})
    write_document(doc, INI.render_text(edit_tree, original=doc.text))

    text = target.read_text(encoding="utf-8")
    assert "# top comment" in text
    assert "debug = false  # keep me" in text
    assert "port = 9001" in text
    assert "# trailing comment" in text
    assert text.index("[core]") < text.index("debug") < text.index("port")


def test_delete_removes_the_key_end_to_end(tmp_path):
    target = tmp_path / "conf.ini"
    target.write_text("[core]\nport = 8080\ndebug = true\n", encoding="utf-8")
    doc = read_document(target)

    edit_tree = TEXT.serialize({"core": {"debug": DELETE}}, schema=SCHEMA)
    write_document(doc, INI.render_text(edit_tree, original=doc.text))

    assert target.read_text(encoding="utf-8") == "[core]\nport = 8080\n"


def test_json_write_path_roundtrip(tmp_path):
    target = tmp_path / "state.json"
    typed = {"core": {"debug": True, "port": None, "tags": ["a"]}}

    edit_tree = NATIVE.serialize(
        typed, schema={("core", "debug"): bool, ("core", "port"): int,
                       ("core", "tags"): list[str]},
    )
    doc = read_document(target)
    write_document(doc, JSON.render_text(edit_tree))

    text = target.read_text(encoding="utf-8")
    assert '"debug": true' in text
    assert '"port": null' in text
    assert '"tags": [' in text

    again = NATIVE.deserialize(JSON.parse_text(read_document(target).text))
    assert again == typed


# ==================== 跨 codec 等价（P4） ====================

def test_ini_and_json_produce_the_same_typed_tree(tmp_path):
    ini_text = (
        "[core]\n"
        "debug = true\n"
        "port = 9000\n"
        "ratio = 2.5\n"
        "tags = a, b\n"
        "name = custom\n"
        "[window]\n"
        "columns = 4\n"
    )
    json_text = json.dumps({
        "core": {"debug": True, "port": 9000, "ratio": 2.5,
                 "tags": ["a", "b"], "name": "custom"},
        "window": {"columns": 4},
    })

    from_ini = TEXT.deserialize(
        INI.parse_text(ini_text), schema=SCHEMA, defaults=DEFAULTS,
    )
    from_json = NATIVE.deserialize(
        JSON.parse_text(json_text), schema=SCHEMA, defaults=DEFAULTS,
    )

    assert from_ini == from_json


def test_cross_codec_write_is_readable_by_the_other(tmp_path):
    """INI 写出去的东西，用 JSON 读（同一个 typed 树）应当等价。"""
    typed = {"core": {"debug": True, "port": 9000}}
    schema = {("core", "debug"): bool, ("core", "port"): int}

    ini_target = tmp_path / "a.ini"
    write_document(
        read_document(ini_target),
        INI.render_text(TEXT.serialize(typed, schema=schema)),
    )

    json_target = tmp_path / "a.json"
    write_document(
        read_document(json_target),
        JSON.render_text(NATIVE.serialize(typed, schema=schema)),
    )

    ini_tree = INI.parse_text(read_document(ini_target).text)
    json_tree = JSON.parse_text(read_document(json_target).text)
    assert TEXT.deserialize(ini_tree, schema=schema) == typed
    assert NATIVE.deserialize(json_tree, schema=schema) == typed


# ==================== 存量文件 ====================

@pytest.mark.parametrize("name", ["conf.ini", "shortcuts.ini", "log_config.ini"])
def test_shipped_configs_parse_with_the_new_codec(name):
    doc = read_document(SHIPPED_CONFIG / name)
    assert doc.exists

    tree = INI.parse_text(doc.text)

    assert isinstance(tree, dict)
    assert all(isinstance(body, dict) for body in tree.values())


def test_shipped_conf_ini_keeps_its_sections_and_interpolations():
    doc = read_document(SHIPPED_CONFIG / "conf.ini")
    tree = INI.parse_text(doc.text)

    assert {"path", "files", "log", "ui"} <= set(tree)
    # ${path:config} 由启动期注入，读文件时不存在 → 原样保留而不是报错
    assert tree["path"]["theme"] == "${path:config}/theme"
    # 文件内可解析的引用照常展开（默认主题是 "default"）
    assert tree["path"]["icons"] == "${path:config}/theme/default/icons"


def test_shipped_shortcuts_ini_is_all_comments():
    """随包快捷键表整份被注释掉 → 空树，这是正常的、不是解析失败。"""
    doc = read_document(SHIPPED_CONFIG / "shortcuts.ini")

    assert INI.parse_text(doc.text) == {}
