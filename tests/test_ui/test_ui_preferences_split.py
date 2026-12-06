# test_ui_preferences_split: [ui] lives in ui.ini, the main config keeps a mirror.

"""界面偏好（``[ui]``）拆到 ``ui.ini`` 之后的两条硬约束：

1. **真值只有一份**：``[ui]`` 的行声明在偏好文件上，主配置那条 ``[ui] theme``
   只是插值镜像 —— 它不进设置表、不进按名字查找/写回、永远不落盘；
2. **插值照旧**：主配置里的 ``[path] icons`` 是 ``${path:theme}/${ui:theme}/icons``，
   ``${name}`` 又跨不了文件，所以镜像行必须由界面层同步（启动一次、切主题一次）。

这里用真的 ``registry_config`` / ``setup_config`` 装配（不建窗口），因此验的是
"装配 + 配置器"这一层，不依赖 Qt presenter 树。
"""

from __future__ import annotations

import pytest

from albuswall.configue import configclass, get_value, registry_config, setup_config
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    UI_FILE,
    UI_MIRROR_FILE,
    is_ui_mirror,
)
from albuswall.core import Container

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def booted(tmp_path):
    """装好配置门面的容器：``config.ini`` + ``ui.ini`` 都在同一个配置目录里。"""

    @configclass(UI_FILE, ("ui",))
    class UiConf:                       # noqa: F841 - 声明即注册
        theme: str = "default"

    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    facade = setup_config(container)
    config_dir = tmp_path / "config"
    return facade, config_dir / CONFIG_FILE_NAME, config_dir / UI_FILE


def ui_rows(text: str) -> dict[str, str]:
    """``[ui]`` 段里的 ``键 -> 值``（注释行不算；文件里没有这一段就是空 dict）。"""
    rows: dict[str, str] = {}
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1]
            continue
        if current != "ui" or not stripped or stripped[0] in "#;":
            continue
        key, _, value = stripped.partition("=")
        rows[key.strip()] = value.strip()
    return rows


def _reload_with(facade, path, text: str) -> None:
    """把偏好文件改写成 ``text`` 再让门面重读（模拟用户手改 / 换主题）。"""
    path.write_text(text, encoding="utf-8")
    facade.reload()


def test_the_preferences_file_exists_next_to_the_main_config(booted):
    """随包模板两份都播种出来了（``ui.ini`` 与 ``config.ini`` 同目录）。"""
    _facade, main_path, ui_path = booted

    assert main_path.is_file()
    assert ui_path.is_file()
    assert ui_rows(main_path.read_text(encoding="utf-8")) == {}
    assert ui_rows(ui_path.read_text(encoding="utf-8"))["theme"] == "default"


def test_the_ui_section_is_read_from_the_preferences_file(booted):
    facade, _main_path, ui_path = booted
    _reload_with(facade, ui_path, "[ui]\ntheme = nord\nlanguage = zh_CN\n")
    namespace = facade.get_namespace("default")

    assert get_value(namespace, UI_FILE, ("ui", "theme")) == "nord"
    assert get_value(namespace, UI_FILE, ("ui", "language")) == "zh_CN"


def test_the_mirror_is_not_a_setting(booted):
    """镜像行不进设置表：既不列出来，也不能按名字找到（同名两行里真值才是它）。"""
    from albuswall.service.config_settings import ConfigSettingsService

    facade, _main_path, _ui_path = booted
    service = ConfigSettingsService(facade)

    assert [row.name for row in service.list()].count("ui.theme") == 1
    setting = service.get("ui.theme")
    assert setting.file == UI_FILE
    assert not is_ui_mirror(setting.file, setting.path)


def test_the_mirror_stays_in_memory(booted):
    """镜像只服务插值：同步之后落盘一次，主配置里也不会出现 ``[ui] theme``。"""
    from albuswall.ui.presenter.theme import mirror_ui_theme

    facade, main_path, ui_path = booted
    _reload_with(facade, ui_path, "[ui]\ntheme = nord\n")

    assert mirror_ui_theme(facade.get_namespace("default")) == "nord"

    facade.flush()
    assert "theme" not in ui_rows(main_path.read_text(encoding="utf-8"))


def test_the_mirror_keeps_the_main_file_expression_expanding(booted):
    """``[path] icons`` 在主配置里，靠镜像行才展得开 ``${ui:theme}``。"""
    from albuswall.ui.presenter.theme import mirror_ui_theme

    facade, _main_path, ui_path = booted
    _reload_with(facade, ui_path, "[ui]\ntheme = nord\n")
    namespace = facade.get_namespace("default")

    # 同步之前：镜像还是声明的默认值，展开出 default 主题的目录
    assert get_value(namespace, CONFIG_FILE_NAME, ("path", "icons")).endswith(
        "/theme/default/icons")

    mirror_ui_theme(namespace)

    assert get_value(namespace, CONFIG_FILE_NAME, ("path", "icons")).endswith(
        "/theme/nord/icons")


def test_a_theme_write_goes_to_the_preferences_file(booted):
    """写 ``ui.theme`` 落在 ``ui.ini``，主配置那条同名行不接这个写。"""
    from albuswall.ui.window import settings as window_settings

    facade, main_path, ui_path = booted

    report = window_settings.update_settings({"ui.theme": "nord"}, config=facade)

    assert report["ok"] is True, report
    assert report["by_file"] == {UI_FILE: ["[ui]theme"]}
    assert "theme = nord" in ui_path.read_text(encoding="utf-8")
    assert "theme = nord" not in main_path.read_text(encoding="utf-8")


def test_set_as_default_drops_the_line_from_the_preferences_file(booted, tmp_path):
    """「设置为默认」删的是偏好文件里那一行（镜像行不在写回链路里）。"""
    from albuswall.ui.window import settings as window_settings

    facade, main_path, ui_path = booted
    window_settings.update_settings({"ui.theme": "nord"}, config=facade)

    report = window_settings.update_settings(
        {}, defaults=["ui.theme"], config=facade)

    assert report["ok"] is True, report
    assert "theme" not in ui_rows(ui_path.read_text(encoding="utf-8"))
    assert "theme" not in ui_rows(main_path.read_text(encoding="utf-8"))


def test_the_settings_page_lists_the_ui_rows_once(booted):
    """页面上 ``[ui]`` 只有一份：镜像行被服务层挡在门外。"""
    from albuswall.ui.presenter.settings_presenter import _to_entry
    from albuswall.service.config_settings import ConfigSettingsService

    facade, _main_path, _ui_path = booted
    service = ConfigSettingsService(facade)

    entries = [_to_entry(row) for row in service.list()]
    names = [entry.name for entry in entries]

    assert names.count("ui.theme") == 1
    ui_rows = [entry for entry in entries if entry.section == "ui"]
    assert ui_rows and {entry.file for entry in ui_rows} == {UI_FILE}


def test_a_page_refresh_resyncs_the_mirror(booted, qapp):
    """设置页重读文件之后镜像会重新同步：主配置里残留的旧值不会赢。"""
    from types import SimpleNamespace

    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.setting import SettingView

    facade, main_path, ui_path = booted
    _reload_with(facade, ui_path, "[ui]\ntheme = nord\n")
    # 主配置里残留一行旧值（拆分之前的老配置），重读会把它填回镜像
    main_text = main_path.read_text(encoding="utf-8")
    main_path.write_text("[ui]\ntheme = legacy\n" + main_text, encoding="utf-8")

    page = SettingView()
    window = SimpleNamespace(
        settings_page=SimpleNamespace(view=page),
        overlay=SimpleNamespace(currentWidget=lambda: None),
        show_settings=lambda: None,
    )
    presenter = SettingsPresenter(
        SimpleNamespace(get=lambda key: facade if key == "configue" else None),
        window=window,
    )
    try:
        assert presenter.reload() is True
        namespace = facade.get_namespace("default")
        assert get_value(namespace, CONFIG_FILE_NAME, ("path", "icons")).endswith(
            "/theme/nord/icons")
        # 表单里仍然是偏好文件那一条（主配置的旧行不影响设置表）
        assert {entry.name: entry for entry in page.entries}["ui.theme"].value == "nord"
    finally:
        presenter._view = None                   # noqa: SLF001 - 单测里放手
        page.close()
        page.deleteLater()


# ===========================================================================
# 旧配置的搬家：config.ini 里残留的 [ui] 行
# ===========================================================================
def _boot_legacy(config_dir, tmp_path):
    """在已写好的旧配置目录上装配一遍（不建窗口）；返回 ``(门面, 两个文件)``。"""

    @configclass(UI_FILE, ("ui",))
    class UiConf:                       # noqa: F841 - 声明即注册
        theme: str = "default"

    container = Container()
    registry_config(container, config_dir=config_dir, cache_dir=tmp_path / "cache")
    facade = setup_config(container)
    return facade, config_dir / CONFIG_FILE_NAME, config_dir / UI_FILE


@pytest.fixture
def legacy_booted(tmp_path):
    """上一版播种的配置目录：``[ui]`` 还整段留在 ``config.ini`` 里，没有 ``ui.ini``。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / CONFIG_FILE_NAME).write_text(
        "[ui]\n"
        "# 拆分之前的写法：偏好住在主配置里。\n"
        "language = zh_CN\n"
        "ui = builtin\n"
        "theme = default\n",
        encoding="utf-8",
    )
    return _boot_legacy(config_dir, tmp_path)


def test_the_legacy_rows_are_moved_into_the_preferences_file(legacy_booted):
    """``[ui] language`` / ``[ui] ui`` 从旧主配置搬进偏好文件，只搬一次。

    搬家在装配阶段就落盘了：界面阶段那次 ``reload()`` 之前必须写完，否则旧文件里
    那几行会被读回来。
    """
    facade, main_path, ui_path = legacy_booted

    rows = ui_rows(ui_path.read_text(encoding="utf-8"))
    assert rows["language"] == "zh_CN"       # 旧值赢过刚播种的模板文本
    assert rows["ui"] == "builtin"
    assert rows["theme"] == "default"
    # 主配置里那两行没了，注释和剩下的行都还在。
    main_text = main_path.read_text(encoding="utf-8")
    assert "language = zh_CN" not in main_text
    assert set(ui_rows(main_text)) == {"theme"}
    assert "拆分之前的写法" in main_text
    # 搬完就没有脏行了：退出时那次写回什么也不做。
    assert facade.flush() == {"default": 0, "cache": 0, "state": 0}


def test_the_legacy_rows_are_not_reported_as_undeclared(legacy_booted, caplog):
    """读盘不再为这两行报 "not declared; skipped"：它们被声明成遗留行。"""
    facade, _main_path, _ui_path = legacy_booted

    with caplog.at_level("WARNING", logger="albuswall.configue.loader"):
        facade.reload()

    assert "ui.language" not in caplog.text
    assert "ui.ui" not in caplog.text


def test_the_preferences_file_wins_over_a_conflicting_legacy_value(
        tmp_path, caplog,
):
    """偏好文件里已经有别的值：它赢，旧行照样被删掉，但会说出来。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / CONFIG_FILE_NAME).write_text(
        "[ui]\nlanguage = zh_CN\nui = builtin\n", encoding="utf-8",
    )
    # 偏好文件早就在，而且里面已经写了一个别的值
    (config_dir / UI_FILE).write_text("[ui]\nlanguage = ja_JP\n", encoding="utf-8")

    with caplog.at_level("WARNING", logger="albuswall.configue.bootstrap"):
        facade, main_path, ui_path = _boot_legacy(config_dir, tmp_path)
    facade.flush()

    assert ui_rows(ui_path.read_text(encoding="utf-8"))["language"] == "ja_JP"
    assert set(ui_rows(main_path.read_text(encoding="utf-8"))) == set()
    assert "ignored" in caplog.text
    assert "zh_CN" in caplog.text


def test_the_move_is_idempotent(legacy_booted, tmp_path):
    """搬完之后再启动一次：没有遗留行可搬，两个文件都不变。"""
    facade, main_path, ui_path = legacy_booted
    facade.flush()
    main_before = main_path.read_text(encoding="utf-8")
    ui_before = ui_path.read_text(encoding="utf-8")

    container = Container()
    registry_config(container, config_dir=tmp_path / "config",
                    cache_dir=tmp_path / "cache")
    again = setup_config(container)
    assert again.flush()["default"] == 0

    assert main_path.read_text(encoding="utf-8") == main_before
    assert ui_path.read_text(encoding="utf-8") == ui_before
