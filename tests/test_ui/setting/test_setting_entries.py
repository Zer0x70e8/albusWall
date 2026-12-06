# test_setting_entries: the pure half of the settings page (no Qt).

"""``ui/setting/entries.py`` 的三块纯逻辑：值的文本形态、段标题 / 顺序、筛选。

这些是"表单长什么样"的规则，全是不碰 Qt 的函数，所以可以先在这里钉死：
视图 / 模型 / presenter 都只是它们的调用方。
"""

from __future__ import annotations

import pytest

from albuswall.ui.setting.entries import (
    INTERNAL_SECTIONS,
    KEY_ORDER,
    SECTION_ORDER,
    SETTING_DESCRIPTIONS,
    SETTING_LABELS,
    SettingEntry,
    filter_entries,
    format_value,
    group_entries,
    is_internal,
    key_rank,
    section_files,
    section_title,
    sort_key,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def entry(
        name: str,
        value: object = "",
        *,
        section: str = "ui",
        key: str | None = None,
        type_name: str = "str",
        file: str = "config.ini",
        loaded: bool = True,
        dirty: bool = False,
        default: object = None,
        has_default: bool = False,
) -> SettingEntry:
    """造一条设置行（只写关心的字段，其余给默认值）。"""
    return SettingEntry(
        name=name,
        section=section,
        key=key if key is not None else name.split(".", 1)[-1],
        value=value,
        default=default,
        has_default=has_default,
        type_name=type_name,
        file=file,
        loaded=loaded,
        dirty=dirty,
    )


# ===========================================================================
# format_value
# ===========================================================================
@pytest.mark.parametrize(("value", "expected"), [
    (None, "null"),
    ("", '""'),
    ("default", "default"),
    (True, "true"),
    (False, "false"),
    (0, "0"),
    (1.5, "1.5"),
    ("\n a\nb \n", "a b"),
    (["F11", "Ctrl+Q"], '["F11", "Ctrl+Q"]'),
    ({"small": 128}, '{"small": 128}'),
])
def test_format_value_is_one_line_and_tells_apart_empty_none(value, expected):
    assert format_value(value) == expected


# ===========================================================================
# 段标题 / 顺序 / 内部段
# ===========================================================================
def test_known_sections_have_a_human_title():
    assert section_title("ui") == "Interface"
    assert section_title("viewer") == "Viewer keys"


def test_unknown_section_falls_back_to_its_own_name():
    assert section_title("brand_new") == "brand_new"
    assert section_title("") == ""


def test_internal_sections_are_the_shipped_written_ones():
    """表里只剩 ``window``（会话状态）；``files`` 已经放出来了。

    ``[files]`` 是资源文件名，用路径格编辑（原文 + 浏览）比让用户翻配置文件强，
    所以它现在是普通段（见 ``INTERNAL_SECTIONS`` 的说明）。
    """
    assert INTERNAL_SECTIONS == ("window",)
    assert is_internal("window") is True
    assert is_internal("files") is False
    assert is_internal("ui") is False


def test_sort_key_follows_the_section_order_then_the_key():
    ordered = sorted(
        [entry("path.temp", section="path"),
         entry("ui.theme", section="ui"),
         entry("ui.language", section="ui")],
        key=sort_key,
    )
    assert [item.name for item in ordered] == [
        "ui.language", "ui.theme", "path.temp",
    ]


def test_unknown_sections_sort_after_the_known_ones():
    rows = [entry("zzz.a", section="zzz"), entry("ui.a")]
    assert [item.name for item in sorted(rows, key=sort_key)] == ["ui.a", "zzz.a"]
    assert set(SECTION_ORDER[:2]) == {"ui", "viewer"}


# ===========================================================================
# filter_entries / group_entries
# ===========================================================================
def test_empty_query_sorts_but_drops_nothing():
    rows = [entry("path.temp", section="path"), entry("ui.theme")]
    assert [item.name for item in filter_entries(rows)] == [
        "ui.theme", "path.temp",
    ]


def test_query_matches_name_value_and_type():
    rows = [
        entry("ui.theme", "dark"),
        entry("ui.width", 128, type_name="int"),
        entry("log.level", "DEBUG"),
    ]
    assert [item.name for item in filter_entries(rows, "theme")] == ["ui.theme"]
    assert [item.name for item in filter_entries(rows, "128")] == ["ui.width"]
    assert [item.name for item in filter_entries(rows, "int")] == ["ui.width"]
    assert [item.name for item in filter_entries(rows, "debug")] == ["log.level"]


def test_query_tokens_are_anded_and_case_insensitive():
    rows = [entry("ui.theme", "dark"), entry("ui.width", "128")]
    found = filter_entries(rows, "UI 128")
    assert [item.name for item in found] == ["ui.width"]


def test_group_entries_keeps_order_and_splits_by_section():
    rows = filter_entries([
        entry("ui.b"), entry("ui.a"), entry("log.level", section="log"),
    ])
    groups = group_entries(rows)
    assert [
        (section, file, [item.key for item in items])
        for section, file, items in groups
    ] == [
        ("ui", "config.ini", ["a", "b"]),
        ("log", "config.ini", ["level"]),
    ]


def test_one_section_split_over_two_files_gets_two_groups():
    """同一个段跨两份文件：分组跟着文件断开，段名重复出现（各带自己的文件）。"""
    rows = filter_entries([
        entry("ui.theme", "dark"),
        entry("ui.width", "128", file="ui.ini"),
        entry("ui.language", "en_US"),
    ])
    groups = group_entries(rows)
    assert [(section, file, [item.key for item in items])
            for section, file, items in groups] == [
        ("ui", "config.ini", ["language", "theme"]),
        ("ui", "ui.ini", ["width"]),
    ]


def test_sort_key_keeps_one_file_together_before_the_keys():
    """文件排在键前面：否则同段两文件的行会按 key 交错，分组切不干净。"""
    rows = filter_entries([
        entry("ui.z", file="ui.ini"),
        entry("ui.a", file="config.ini"),
        entry("ui.m", file="ui.ini"),
        entry("ui.b", file="config.ini"),
    ])
    assert [(item.file, item.key) for item in rows] == [
        ("config.ini", "a"),
        ("config.ini", "b"),
        ("ui.ini", "m"),
        ("ui.ini", "z"),
    ]


def test_section_files_lists_each_file_once_in_first_seen_order():
    rows = [
        entry("ui.a", file="config.ini"),
        entry("ui.b", file="ui.ini"),
        entry("ui.c", file="config.ini"),
        entry("log.level", section="log", file="config.ini"),
    ]
    assert section_files(rows) == {
        "ui": ("config.ini", "ui.ini"),
        "log": ("config.ini",),
    }
    assert section_files([]) == {}



# ===========================================================================
# KEY_ORDER：段内的人工排序
# ===========================================================================
def test_key_order_puts_the_important_keys_first():
    """段里的先后由表说了算：``ui`` 是语言 → 主题 → 实现（不是按名字排）。"""
    assert KEY_ORDER["ui"] == ("language", "theme", "ui")
    rows = [entry("ui.theme"), entry("ui.ui"), entry("ui.language")]
    assert [item.name for item in sorted(rows, key=sort_key)] == [
        "ui.language", "ui.theme", "ui.ui",
    ]


def test_keys_missing_from_the_table_sort_after_the_listed_ones():
    """没登记过的键不丢：落在已登记的那些之后，彼此按名字排。"""
    rows = [
        entry("ui.zzz"), entry("ui.aaa"), entry("ui.theme"), entry("ui.language"),
    ]
    assert [item.name for item in sorted(rows, key=sort_key)] == [
        "ui.language", "ui.theme", "ui.aaa", "ui.zzz",
    ]


def test_key_rank_is_one_for_each_registered_position():
    assert key_rank("ui", "language") == 0
    assert key_rank("ui", "theme") == 1
    # 没登记的键 = 已登记条数（统一的"最后一名"，彼此再按名字比）
    assert key_rank("ui", "nope") == len(KEY_ORDER["ui"])
    # 整段没登记：一律 0，于是只按名字排（老行为）
    assert key_rank("brand_new", "anything") == 0


def test_a_section_without_an_order_keeps_sorting_by_key_name():
    rows = [entry("domain.b"), entry("domain.a")]
    assert [item.name for item in sorted(rows, key=sort_key)] == [
        "domain.a", "domain.b",
    ]


# ===========================================================================
# 名字 / 说明 / 悬停提示
# ===========================================================================
def test_a_registered_setting_has_a_human_label_and_a_description():
    row = entry("ui.theme")
    assert row.label == "Theme"
    assert row.description == "Name of the active theme: a folder under the " \
                             "theme directory."


def test_an_unregistered_setting_falls_back_to_its_key_then_its_name():
    """三级回退：表里的名字 → 段内键名 → 点号全名（永远有字）。"""
    assert entry("thumbnail.write_max_retries").label == "write_max_retries"
    # 没有段 / 没有键（防御性）：退回全名，不会显示空串
    assert SettingEntry(name="debug", section="", key="").label == "debug"


def test_an_unregistered_setting_has_no_description():
    assert entry("thumbnail.write_max_retries").description == ""


def test_the_tooltip_carries_the_full_name_the_description_and_the_meta():
    row = entry("ui.language", type_name="str", file="ui.ini")
    assert row.tooltip.split("\n") == [
        "ui.language",
        "Interface language. Switching takes effect immediately.",
        "str · ui.ini",
    ]


def test_the_tooltip_of_a_setting_without_a_description_still_names_the_file():
    row = entry("viewer.zoom_in", type_name="KeyBinding")
    assert row.tooltip.split("\n") == ["viewer.zoom_in", "KeyBinding · config.ini"]


def test_the_label_and_description_follow_the_language():
    """两条通道都在纯数据层：``keys.ini`` 的 ``setting.*`` 换语言就换字。"""
    from albuswall.ui import i18n_keys

    row = entry("ui.theme")
    try:
        i18n_keys.set_language("zh_CN")
        assert row.label == "主题"
        assert row.description.startswith("当前使用的主题名")

        i18n_keys.set_language("ja_JP")
        assert row.label == "テーマ"

        i18n_keys.set_language("en_US")
        assert row.label == SETTING_LABELS["ui.theme"]
    finally:
        i18n_keys.set_language("")


def test_every_registered_label_has_a_description_and_both_are_english_source():
    """两张表描述的是同一批设置项（只有名字没说明 = 忘了写一行）。"""
    assert set(SETTING_LABELS) == set(SETTING_DESCRIPTIONS)
    # 源文是英文（译文只住在 keys.ini 里）：登记的每一条都得有非空的名字与说明。
    assert all(text.strip() for text in SETTING_LABELS.values())
    assert all(text.strip() for text in SETTING_DESCRIPTIONS.values())
    # key 的写法与点号名一致（段.键）：否则查表永远命中不了。
    assert all("." in name for name in SETTING_LABELS)


def test_the_search_haystack_includes_the_label_and_the_description():
    """搜索面含显示名与说明：记得住"缩略图质量"就能搜到 ``thumbnail.quality``。"""
    rows = [entry("thumbnail.quality", 85, section="thumbnail", type_name="int")]
    assert [item.name for item in filter_entries(rows, "thumbnail quality")] == [
        "thumbnail.quality",
    ]
    assert [item.name for item in filter_entries(rows, "encoding a thumbnail")] == [
        "thumbnail.quality",
    ]


def test_the_haystack_of_an_unregistered_setting_is_unchanged():
    """没登记的行不因为两条新属性而变异：键名 / 段 / 类型照旧能搜。"""
    rows = [entry("domain.mystery", "x", section="domain")]
    assert [item.name for item in filter_entries(rows, "mystery")] == [
        "domain.mystery",
    ]
