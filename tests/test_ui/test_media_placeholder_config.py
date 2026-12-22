# test_media_placeholder_config: 「没有预览」的占位外观是配置，不是硬编码。

"""``[ui] unsupported_media_icon`` / ``unsupported_media_text`` 的真装配验证。

为什么单独一个文件、而且用真的 ``registry_config`` + ``setup_config``
======================================================================

占位外观这条链子是「**配置** → 图标（走主题链）→ 视图」，中间任何一段都可以
被 ``monkeypatch`` 掉，那样测的只是我自己的替身。这里装真的配置门面（与
``tests/test_ui/test_ui_preferences_split.py`` 同一套夹具），于是能验：

* ``[ui]`` 的默认值来自声明（用户文件里没写也有值）；
* 用户改 ``ui.ini`` 之后读到的就是他写的那个；
* 图标的**留空语义**与别的图标不同 —— 空 = 不要图标（而不是"去主题目录里
  按名字找一张回来"）；
* 图标路径指向用户自己的文件时，用的是用户那张。

**"能不能预览"不在这里**：那是 :mod:`albuswall.service.media` 的结论，不可配置。
本文件只测"没有预览时长什么样"。
"""

from __future__ import annotations

import pytest

from albuswall.configue import configclass, registry_config, setup_config
from albuswall.configue.bootstrap import CONFIG_FILE_NAME, UI_FILE
from albuswall.core import Container

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def booted(tmp_path):
    """装好配置门面的容器（``config.ini`` + ``ui.ini`` 同目录，随包模板播种）。

    两条占位设置在这里**重新声明一次**，默认值直接取生产代码里的常量
    （:data:`~albuswall.ui.presenter.theme.ICON_EXPR` /
    :data:`~albuswall.ui.presenter.theme.PLACEHOLDER_TEXT_EXPR`）：

    ``tests/conftest.py`` 每个用例前都会 ``DefaultNamespace.clear()``，于是
    ``ThemeConfig`` 在 import 期做的声明活不过一个用例 —— 夹具替它补上，测的
    仍然是"配置 → 外观"这条真链路（默认值没有第二份手写副本）。
    """
    from albuswall.ui.presenter.theme import (
        ICON_EXPR,
        PLACEHOLDER_ICON_KEY,
        PLACEHOLDER_TEXT_EXPR,
    )

    @configclass(UI_FILE, ("ui",))
    class UiConf:                       # noqa: F841 - 声明即注册
        theme: str = "default"
        unsupported_media_icon: str = ICON_EXPR % PLACEHOLDER_ICON_KEY
        unsupported_media_text: str = PLACEHOLDER_TEXT_EXPR

    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    facade = setup_config(container)
    config_dir = tmp_path / "config"
    return facade, config_dir / UI_FILE


def _reload_with(facade, path, text: str) -> None:
    """把偏好文件改写成 ``text`` 再让门面重读（模拟用户手改 / 换主题）。"""
    path.write_text(text, encoding="utf-8")
    facade.reload()


def _style(theme=None):
    """当前配置下的占位外观（import 放在用例里：先有配置，再声明行）。"""
    from albuswall.ui.presenter.media_placeholder import placeholder_style

    return placeholder_style(theme)


def test_the_shipped_defaults_produce_an_icon_and_a_kind_caption(booted):
    """默认：随包那张哭脸图标 + ``{kind}`` 文案（开箱就有占位）。"""
    from albuswall.ui.presenter.theme import resolve_theme

    _facade, _ui_path = booted
    theme = resolve_theme()
    style = _style(theme)

    assert style.icon.endswith("unsupported_media_icon.svg")
    assert style.enabled is True
    assert style.label_for("video") == "video"
    assert style.label_for("image") == "image"


def test_a_user_edited_caption_is_read_back(booted):
    """用户改了文案模板 → 占位就按他的模板画。"""
    facade, ui_path = booted
    _reload_with(
        facade, ui_path,
        "[ui]\ntheme = default\nunsupported_media_text = no preview for {kind}\n")

    style = _style()
    assert style.text == "no preview for {kind}"
    assert style.label_for("audio") == "no preview for audio"


def test_an_empty_caption_leaves_only_the_icon(booted):
    """文案留空 = 不画文案（图标照旧）。"""
    facade, ui_path = booted
    _reload_with(
        facade, ui_path, "[ui]\ntheme = default\nunsupported_media_text =\n")

    style = _style()
    assert style.text == ""
    assert style.label_for("video") == ""
    assert style.icon.endswith("unsupported_media_icon.svg")
    assert style.enabled is True


def test_an_empty_icon_really_means_no_icon(booted):
    """图标留空 = **不要图标**：不会去主题目录里按名字找一张回来。

    这是与其它图标唯一不同的语义：``favorite_icon`` 留空时主题链会兜底找同名
    文件；占位图留空是用户在说"别画"。
    """
    from albuswall.ui.presenter.theme import resolve_theme

    facade, ui_path = booted
    _reload_with(
        facade, ui_path, "[ui]\ntheme = default\nunsupported_media_icon =\n")

    theme = resolve_theme()
    # 主题链本身还找得到那张图（别的入口不受影响）……
    assert theme.icon("unsupported_media_icon") is not None
    # ……但占位外观听配置的：空的就是没有图标
    style = _style(theme)
    assert style.icon == ""
    assert style.enabled is True          # 文案还在


def test_both_empty_turns_the_placeholder_off(booted):
    """两条都留空 = 关掉占位（回到改造前的一片空白）。"""
    facade, ui_path = booted
    _reload_with(
        facade, ui_path,
        "[ui]\ntheme = default\n"
        "unsupported_media_icon =\n"
        "unsupported_media_text =\n")

    assert _style().enabled is False


def test_a_user_icon_file_wins(booted, tmp_path):
    """把 ``unsupported_media_icon`` 指向自己的文件 → 用的就是它。"""
    facade, ui_path = booted
    mine = tmp_path / "my-placeholder.svg"
    mine.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    _reload_with(
        facade, ui_path,
        f"[ui]\ntheme = default\nunsupported_media_icon = {mine}\n")

    assert _style().icon == str(mine)


def test_the_keys_are_ordinary_settings(booted):
    """它们是普通的设置项（设置页列得出来、按名字找得到、能写回去）。"""
    from albuswall.service.config_settings import ConfigSettingsService

    facade, _ui_path = booted
    service = ConfigSettingsService(facade)
    names = {row.name for row in service.list()}

    assert "ui.unsupported_media_icon" in names
    assert "ui.unsupported_media_text" in names
    assert service.get("ui.unsupported_media_text").file == UI_FILE

    service.set("ui.unsupported_media_text", "nope {kind}")
    assert _style().label_for("document") == "nope document"
    assert CONFIG_FILE_NAME != UI_FILE
