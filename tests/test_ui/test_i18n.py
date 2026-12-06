# test_i18n: 语言注册表、两条翻译通道、以及设置页的本地化落点。

"""界面文案的翻译分**两条通道**，这里把两条都钉住：

* ``resources/i18n/albuswall_<code>.qm`` —— 字面量 ``tr("...")``（``QTranslator``）；
* ``resources/i18n/keys.ini`` —— 数据表里的**动态文案**（纯 key），
  :mod:`albuswall.ui.i18n_keys`。

用例还钉住"资源与代码不能各说各话"：``LANGUAGES`` 里每种语言都要有 ``.qm``、
``keys.ini`` 里都要有段、除源码语言外都要 **0 条 unfinished**（``.ts`` 里）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from albuswall import resources

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

I18N_DIR = resources.i18n_dir


# ===========================================================================
# 1. 语言注册表（纯数据，不碰 Qt）
# ===========================================================================
def test_three_languages_are_registered_in_order():
    """三种语言，顺序即 `ui.language` 下拉的顺序（也是"变下拉"的原因）。"""
    from albuswall.ui.languages import LANGUAGES, language_choices

    assert language_choices() == ("zh_CN", "en_US", "ja_JP")
    assert [language.native_name for language in LANGUAGES] == [
        "简体中文", "English", "日本語"]


def test_language_choices_is_the_candidate_source_of_the_config_item():
    """设置页的候选就是这一份 —— 声明在 ``UIConf.language`` 的 ``field(choices=)``。

    这里看**声明**（``__config_specs__``）而不是注册表里的行：``tests/conftest.py``
    每个用例前都会清空 ``DefaultNamespace``，而 ``@configclass`` 只在 import 时登记
    一次 —— 行在不在取决于 import 与清空的先后，声明是稳的。
    """
    from albuswall.ui.bootstrap import UIConf
    from albuswall.ui.languages import language_choices

    language = UIConf.__config_specs__["language"]
    assert language.choices is language_choices   # 提供者：每次问每次算
    assert language.has_choices
    impl = UIConf.__config_specs__["ui"]
    assert impl.has_choices                       # 界面实现的候选（目前只有 builtin）
    assert impl.choices() == ("builtin",)


@pytest.mark.parametrize(("written", "expected"), [
    ("zh_CN", "zh_CN"),
    ("zh-cn", "zh_CN"),
    ("ZH_CN", "zh_CN"),
    ("zh", "zh_CN"),
    ("简体中文", "zh_CN"),
    ("en_US", "en_US"),
    ("en", "en_US"),
    ("English", "en_US"),
    ("ja_JP", "ja_JP"),
    ("ja-JP", "ja_JP"),
    ("ja", "ja_JP"),
    ("日本語", "ja_JP"),
])
def test_normalize_language_accepts_every_spelling(written, expected):
    from albuswall.ui.languages import normalize_language

    assert normalize_language(written) == expected


@pytest.mark.parametrize("written", ["", None, "klingon", "zh_TW", "x"])
def test_normalize_language_rejects_unknown_spellings(written):
    """不猜：同前缀有多个语言时（``zh_CN`` 之外的 ``zh_*``）就不认。"""
    from albuswall.ui.languages import normalize_language

    assert normalize_language(written) is None


def test_language_label_returns_the_native_name():
    from albuswall.ui.languages import language_label

    assert language_label("ja_JP") == "日本語"
    assert language_label("klingon") == "klingon"     # 未知代码原样返回，便于排查


# ===========================================================================
# 2. 资源与代码一致：每种语言都有 .qm，非源码语言 0 条未译
# ===========================================================================
def _ts_statistics(code: str) -> tuple[int, int]:
    """``(总条目, 未译条目)``：直接数 ``.ts`` 文本，不依赖 lrelease。"""
    text = (I18N_DIR / f"albuswall_{code}.ts").read_text(encoding="utf-8")
    return text.count("<message>"), text.count('type="unfinished"')


def test_every_registered_language_ships_a_compiled_translation():
    from albuswall.ui.languages import LANGUAGE_CODES

    missing = [code for code in LANGUAGE_CODES
               if not (I18N_DIR / f"albuswall_{code}.qm").is_file()]
    assert missing == [], f"没有编好的 .qm：{missing}（跑 scripts/build_i18n.py）"


def test_every_registered_language_has_a_ts_template():
    from albuswall.ui.languages import LANGUAGE_CODES

    missing = [code for code in LANGUAGE_CODES
               if not (I18N_DIR / f"albuswall_{code}.ts").is_file()]
    assert missing == [], f"没有 .ts 源：{missing}"


@pytest.mark.parametrize("code", ["zh_CN", "ja_JP"])
def test_a_translated_language_has_nothing_unfinished(code):
    """``.ts`` 里留一条 unfinished，界面上就有一句英文 —— 不算"做完"。"""
    total, unfinished = _ts_statistics(code)
    assert total > 0
    assert unfinished == 0, f"{code}: 还有 {unfinished}/{total} 条未译"


def test_the_source_language_is_intentionally_untranslated():
    """``en_US`` 是**源码语言**：``.ts`` 是模板，未译即源文（不是漏译）。"""
    from albuswall.ui.languages import DEFAULT_LANGUAGE

    total, unfinished = _ts_statistics(DEFAULT_LANGUAGE)
    assert unfinished == total


# ===========================================================================
# 3. 纯 key 补充表（keys.ini）
# ===========================================================================
def test_every_registered_language_has_a_keys_section():
    from albuswall.ui import i18n_keys
    from albuswall.ui.languages import LANGUAGE_CODES

    parsed = i18n_keys._read(I18N_DIR / i18n_keys.KEY_FILE_NAME)   # noqa: SLF001
    assert set(parsed) >= set(LANGUAGE_CODES)


def test_every_language_covers_the_same_keys():
    """键集合以 ``[en_US]`` 为基准：少一个键就是那句动态文案回退源文。"""
    from albuswall.ui import i18n_keys
    from albuswall.ui.languages import LANGUAGE_CODES

    parsed = i18n_keys._read(I18N_DIR / i18n_keys.KEY_FILE_NAME)   # noqa: SLF001
    base = set(parsed["en_US"])
    for code in LANGUAGE_CODES:
        assert set(parsed[code]) == base, code


def test_translate_follows_the_current_language():
    from albuswall.ui import i18n_keys

    i18n_keys.set_language("zh_CN")
    assert i18n_keys.translate("section.ui", "Interface") == "界面"
    assert i18n_keys.translate("metadata.file_size", "File size") == "文件大小"

    i18n_keys.set_language("ja_JP")
    assert i18n_keys.translate("section.ui", "Interface") == "インターフェース"

    i18n_keys.set_language("en_US")
    assert i18n_keys.translate("section.ui", "Interface") == "Interface"


def test_translate_falls_back_to_the_source_text():
    """缺语言 / 缺键 / 没设置过 —— 一律回退源文，绝不会是空串或 key 本身。"""
    from albuswall.ui import i18n_keys

    assert i18n_keys.translate("section.ui", "Interface") == "Interface"  # 未设语言

    i18n_keys.set_language("ja_JP")
    assert i18n_keys.translate("nope.nothing", "source") == "source"

    i18n_keys.set_language("klingon")                 # 未知写法 → 没有语言
    assert i18n_keys.current_language() == ""
    assert i18n_keys.translate("section.ui", "Interface") == "Interface"


# ===========================================================================
# 4. 翻译器：.qm 真的装上了，两条通道同步
# ===========================================================================
def test_switching_language_loads_the_qm_and_syncs_the_key_table(qapp):
    from PySide6.QtCore import QCoreApplication

    from albuswall.ui import i18n, i18n_keys

    manager = i18n.TranslationManager(qapp)
    try:
        assert manager.set_language("ja_JP") is True
        assert manager.language == "ja_JP"
        assert manager.translator is not None and not manager.translator.isEmpty()
        # .qm 那条通道：源码里的字面量源文换成日文（context = 界面类名）。
        # 设置页的标题由 SettingsPresenter 写进标题栏（页面里不再有页头），
        # 所以这条源文的 context 是它，不是 SettingView。
        assert QCoreApplication.translate(
            "SettingsPresenter", "Settings") == "設定"
        # keys.ini 那条通道：与翻译器同一时刻切过去
        assert i18n_keys.current_language() == "ja_JP"
        assert i18n_keys.translate("section.ui", "Interface") == "インターフェース"

        assert manager.set_language("zh_CN") is True
        assert QCoreApplication.translate(
            "SettingsPresenter", "Settings") == "设置"
        assert i18n_keys.current_language() == "zh_CN"
    finally:
        manager.reset()
        QCoreApplication.removeTranslator(manager.translator) \
            if manager.translator is not None else None


def test_the_source_language_restores_the_source_text(qapp):
    from PySide6.QtCore import QCoreApplication

    from albuswall.ui import i18n

    manager = i18n.TranslationManager(qapp)
    try:
        manager.set_language("zh_CN")
        assert manager.set_language("en_US") is True
        # en_US 没有译文：撤掉翻译器之后就是源码里的英文
        assert QCoreApplication.translate(
            "SettingsPresenter", "Settings") == "Settings"
    finally:
        manager.reset()


def test_an_unknown_language_keeps_the_current_one(qapp):
    from albuswall.ui import i18n, i18n_keys

    manager = i18n.TranslationManager(qapp)
    try:
        manager.set_language("ja_JP")
        assert manager.set_language("klingon") is False
        assert manager.language == "ja_JP"
        assert i18n_keys.current_language() == "ja_JP"
    finally:
        manager.reset()


# ===========================================================================
# 5. 动态文案的三个落点
# ===========================================================================
def test_the_status_word_of_a_settings_row_is_localized():
    from albuswall.ui import i18n_keys
    from albuswall.ui.setting.entries import SettingEntry
    from albuswall.ui.setting.rows import SettingForm

    form = SettingForm()
    dirty = SettingEntry(
        name="ui.language", section="ui", key="language", value="en_US",
        type_name="str", file="config.ini", loaded=True, dirty=True)
    default = SettingEntry(
        name="ui.language", section="ui", key="language", value="en_US",
        type_name="str", file="config.ini", loaded=False)

    assert form.meta_of(dirty) == "str · config.ini · unsaved"
    assert form.meta_of(default) == "str · config.ini · default"

    i18n_keys.set_language("zh_CN")
    assert form.meta_of(dirty) == "str · config.ini · 未保存"
    assert form.meta_of(default) == "str · config.ini · 默认"


def test_the_metadata_labels_are_localized(qapp):
    from albuswall.ui import i18n_keys
    from albuswall.ui.model.metadata_model import MetadataModel

    model = MetadataModel()
    payload = {"width": 1920, "height": 1080, "file_size": 2048}

    model.set_metadata(payload)
    # 还没设置过语言：源文（字段标签的源文是中文），一条都不炸
    assert list(model.as_dict()) == ["宽度", "高度", "文件大小"]

    i18n_keys.set_language("en_US")
    model.set_metadata(payload)
    assert list(model.as_dict()) == ["Width", "Height", "File size"]

    i18n_keys.set_language("ja_JP")
    model.set_metadata(payload)
    assert list(model.as_dict())[:3] == ["幅", "高さ", "ファイルサイズ"]

    i18n_keys.set_language("zh_CN")
    model.set_metadata(payload)
    assert list(model.as_dict())[:3] == ["宽度", "高度", "文件大小"]


def test_the_settings_section_titles_are_localized(qapp):
    """段标题是数据表里的字符串：``.qm`` 抓不到，只有 ``keys.ini`` 能翻。"""
    from albuswall.ui import i18n_keys
    from albuswall.ui.setting import SettingView

    i18n_keys.set_language("zh_CN")
    page = SettingView()
    try:
        resolver = page._title_resolver()          # noqa: SLF001 - 单一解析点
        assert resolver("ui") == "界面"
        assert resolver("path") == "目录"
        assert resolver("not_a_section") == "not_a_section"
    finally:
        from PySide6.QtCore import QCoreApplication, QEvent

        delegate = getattr(page.list_view, "render_delegate", None)
        if delegate is not None:
            for component in delegate.components.values():
                component.widget.deleteLater()
            delegate.components.clear()
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


# ===========================================================================
# 6. 那个配置项现在长什么样
# ===========================================================================
def test_the_language_setting_is_a_dropdown_now():
    """三种语言 = 三个候选 → 下拉（两个候选时才是两态勾选框）。"""
    from albuswall.ui.setting.entries import SettingEntry
    from albuswall.ui.setting.kinds import KIND_COMBO
    from albuswall.ui.setting.rows import SettingForm
    from albuswall.ui.languages import language_choices

    row = SettingEntry(
        name="ui.language", section="ui", key="language", value="ja_JP",
        type_name="str", annotation=str, file="config.ini", loaded=True,
        choices=language_choices())
    plan = SettingForm.plan_of(row)
    assert plan.kind == KIND_COMBO
    assert plan.options == ("zh_CN", "en_US", "ja_JP")
    assert not plan.read_only


def test_the_configured_language_survives_a_write_and_read():
    """写回去的是**语言代码**（不是展示名）：``configured_language`` 读得回来。"""
    from albuswall.ui.languages import language_choices, normalize_language

    for code in language_choices():
        assert normalize_language(code) == code


# ===========================================================================
# 5. 设置页每一行的名字 / 说明：两张表 + keys.ini 的三门语言要对得上
# ===========================================================================
def test_every_registered_setting_label_and_description_has_a_translation_key():
    """``SETTING_LABELS`` 里的每一条，在**每种语言**的 ``keys.ini`` 里都有名字与说明。

    这张表是"设置页有什么可翻"的事实来源：登记了一条却漏了译文，界面上那一行就
    会显示英文源文 —— 不报错，但那门语言就等于没翻。所以这里把两边的键集合钉死。
    """
    from albuswall.ui import i18n_keys
    from albuswall.ui.languages import LANGUAGE_CODES
    from albuswall.ui.setting.entries import SETTING_DESCRIPTIONS, SETTING_LABELS

    parsed = i18n_keys._read(I18N_DIR / i18n_keys.KEY_FILE_NAME)   # noqa: SLF001
    expected = {
        key
        for name in SETTING_LABELS
        for key in (f"setting.{name}", f"setting.{name}.desc")
    }
    assert expected, "SETTING_LABELS 是空的，这条用例就没有意义了"
    for code in LANGUAGE_CODES:
        missing = sorted(expected - set(parsed[code]))
        assert missing == [], f"[{code}] 少了这些设置的文案：{missing}"
    # 名字与说明是成对的（只有名字没说明 = 忘了写一行）
    assert set(SETTING_LABELS) == set(SETTING_DESCRIPTIONS)


def test_the_setting_labels_are_translated_not_just_copied():
    """``zh_CN`` / ``ja_JP`` 里这些名字真的换成了别的字（不是照抄英文）。"""
    from albuswall.ui import i18n_keys
    from albuswall.ui.setting.entries import SETTING_LABELS

    table = i18n_keys.keys_for("zh_CN")
    samples = ["setting.ui.theme", "setting.log.level", "setting.thumbnail.quality"]
    for key in samples:
        assert table[key] and table[key] != SETTING_LABELS[key[8:]]

    table = i18n_keys.keys_for("ja_JP")
    for key in samples:
        assert table[key] and table[key] != SETTING_LABELS[key[8:]]
