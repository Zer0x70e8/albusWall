# test_theme_choices: `[ui] theme` 的候选（随包主题 + 用户主题目录）。

"""主题候选与语言候选是同一条约定（``field(choices=...)``），但来源不同：

* :func:`~albuswall.ui.presenter.theme.available_themes` —— 随包
  ``resources/themes/<name>/``（目录里有入口样式表才算一个主题）；
* :func:`~albuswall.ui.presenter.theme.user_themes` —— 用户主题目录
  ``${path:theme}/<name>/``（同一判据）。

:func:`~albuswall.ui.presenter.theme.theme_choices` 把两者拼起来，作为
``ThemeConfig.theme`` 的**提供者**：每次问每次算，所以用户把一套主题扔进目录之后，
设置页下一次刷新就能选到它。用例钉住"来源 / 顺序 / 去重 / 动态"这四件事。

**不碰配置器**：两个函数都接受一个显式的 ``ThemeLayout``（``${path:theme}`` →
``theme_root``、``[files] main_window_qss`` → ``qss_name``），所以用例只需要一个
tmp 目录；``@configclass`` 只在 import 时登记一次，而 ``tests/conftest.py`` 每个
用例前都会清空 ``DefaultNamespace`` —— 走真配置反而测的是夹具的运气。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from albuswall.common.constants.ui import DEFAULT_THEME, THEME_QSS_NAME
from albuswall.ui.presenter.theme import (
    ThemeLayout,
    theme_choices,
    user_themes,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def make_theme(root: Path, name: str, *, qss: str = THEME_QSS_NAME) -> Path:
    """在 ``root/<name>/`` 造一个"像主题"的目录（有入口样式表才算）。"""
    target = root / name
    target.mkdir(parents=True, exist_ok=True)
    (target / qss).write_text("/* theme */", encoding="utf-8")
    return target


@pytest.fixture
def user_root(tmp_path) -> Path:
    root = tmp_path / "user-themes"
    root.mkdir()
    return root


@pytest.fixture
def layout(user_root) -> ThemeLayout:
    """一个"用户主题根目录指向 tmp"的布局（等价于 ``[path] theme`` 的配置）。"""
    return ThemeLayout(theme_root=user_root, qss_name=THEME_QSS_NAME)


# ===========================================================================
# 来源
# ===========================================================================
def test_the_bundled_theme_is_always_a_candidate():
    """随包 ``resources/themes/default`` 永远可选 —— 设置页不会给出空候选表。"""
    from albuswall.ui.presenter.theme import available_themes

    assert DEFAULT_THEME in available_themes()
    assert DEFAULT_THEME in theme_choices()


def test_a_user_theme_dir_is_a_candidate(user_root, layout):
    make_theme(user_root, "nord")
    make_theme(user_root, "solarized")

    assert user_themes(layout) == ("nord", "solarized")
    names = theme_choices(layout)
    assert "nord" in names and "solarized" in names
    assert DEFAULT_THEME in names                   # 随包主题照样在


def test_a_directory_without_the_entry_stylesheet_is_not_a_theme(user_root, layout):
    """判据是"目录里有 ``[files] main_window_qss``"那个文件，不是"有个目录"。"""
    (user_root / "not-a-theme").mkdir()
    make_theme(user_root, "real")

    assert user_themes(layout) == ("real",)


def test_the_entry_name_comes_from_the_layout(tmp_path):
    """入口样式表名是配置项（``[files] main_window_qss``），不是硬编码。"""
    root = tmp_path / "user-themes"
    root.mkdir()
    make_theme(root, "custom", qss="brand.qss")

    assert user_themes(ThemeLayout(theme_root=root, qss_name=THEME_QSS_NAME)) == ()
    assert user_themes(ThemeLayout(theme_root=root, qss_name="brand.qss")) == (
        "custom",)


def test_a_missing_theme_dir_is_not_an_error(tmp_path):
    """用户一个主题都没做（目录都没有）是常态：空元组，不抛异常。"""
    assert user_themes(ThemeLayout(theme_root=tmp_path / "nope")) == ()
    assert user_themes(ThemeLayout(theme_root=None)) == ()
    assert theme_choices(ThemeLayout(theme_root=None)) == (DEFAULT_THEME,)


# ===========================================================================
# 顺序 / 去重
# ===========================================================================
def test_bundled_themes_come_first_and_names_are_unique(user_root, layout):
    make_theme(user_root, DEFAULT_THEME)            # 用户也做了同名主题（覆盖随包）
    make_theme(user_root, "aaa-elsewhere")

    names = theme_choices(layout)
    assert names[0] == DEFAULT_THEME                # 随包在前
    assert names.count(DEFAULT_THEME) == 1          # 同名只出现一次
    assert names[-1] == "aaa-elsewhere"             # 用户主题排在随包之后


# ===========================================================================
# 动态：候选是"问的时候算"，不是声明时快照
# ===========================================================================
def test_the_candidates_follow_the_directory(user_root, layout):
    before = theme_choices(layout)
    make_theme(user_root, "dracula")

    after = theme_choices(layout)
    assert "dracula" not in before
    assert "dracula" in after


# ===========================================================================
# 声明：`ThemeConfig.theme` 用的就是这个提供者
# ===========================================================================
def test_the_theme_field_declares_the_provider():
    from albuswall.ui.presenter.theme import ThemeConfig

    spec = ThemeConfig.__config_specs__["theme"]
    assert spec.choices is theme_choices            # 提供者，不是一份快照
    assert spec.has_choices
    assert spec.default == DEFAULT_THEME


# ===========================================================================
# 设置页：候选怎么变成控件
# ===========================================================================
def entry(value: str, choices: tuple[str, ...]):
    from albuswall.ui.setting.entries import SettingEntry

    return SettingEntry(
        name="ui.theme", section="ui", key="theme", value=value,
        type_name="str", annotation=str, file="config.ini", loaded=True,
        choices=choices)


def test_one_theme_leaves_the_cell_editable():
    """刚装好只有随包 default：格子仍是文本框（用户可能正要加一套主题）。"""
    from albuswall.ui.setting.kinds import KIND_INPUT
    from albuswall.ui.setting.rows import SettingForm

    plan = SettingForm.plan_of(entry("default", ("default",)))
    assert plan.kind == KIND_INPUT
    assert plan.read_only is False


def test_two_themes_become_a_check_box():
    from albuswall.ui.setting.kinds import KIND_CHOICE
    from albuswall.ui.setting.rows import SettingForm

    plan = SettingForm.plan_of(entry("nord", ("default", "nord")))
    assert plan.kind == KIND_CHOICE


def test_several_themes_become_a_dropdown():
    from albuswall.ui.setting.kinds import KIND_COMBO
    from albuswall.ui.setting.rows import SettingForm

    plan = SettingForm.plan_of(entry("nord", ("default", "nord", "solarized")))
    assert plan.kind == KIND_COMBO
    assert plan.options == ("default", "nord", "solarized")


def test_a_theme_outside_the_candidates_degrades_to_read_only():
    """目录里没有这个名字（配错了 / 主题被删了）：显示出来，但别让人一格一格改。"""
    from albuswall.ui.setting.rows import SettingForm

    plan = SettingForm.plan_of(entry("ghost", ("default", "nord")))
    assert plan.read_only is True


def test_writing_a_theme_outside_the_candidates_is_still_allowed():
    """候选只是提示：配置器照样写得进任意名字（``resolve_theme`` 会回退 default）。"""
    from albuswall.configue import (
        ConfigItem,
        get_value,
        new_namespace,
        register_file,
        register_item,
        set_value,
        get_choices,
        register_choices,
    )

    namespace = new_namespace()
    register_file(namespace, "config.ini")
    register_item(namespace, ConfigItem(
        path=("ui", "theme"), file="config.ini", annotation=str,
        default=DEFAULT_THEME))
    register_choices(namespace, "config.ini", ("ui", "theme"),
                     ("default", "nord"))

    set_value(namespace, "config.ini", ("ui", "theme"), "ghost")

    assert get_value(namespace, "config.ini", ("ui", "theme")) == "ghost"
    assert get_choices(namespace, "config.ini", ("ui", "theme")) == (
        "default", "nord")
