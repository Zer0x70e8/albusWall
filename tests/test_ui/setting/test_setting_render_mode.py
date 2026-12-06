# test_setting_render_mode: 三种渲染实现（off-screen / grab / native）。

"""``ui/setting/render_mode.py`` 的契约。

背景：``QWidget::render()`` 把离屏控件画进别人的 painter，在**某些 Qt / 平台
组合上完全不落笔** —— 而点开编辑后出现的真编辑器却正常。所以设置页留了三条路，
用 ``ALBUSWALL_SETTINGS_RENDER`` 切换，这里的用例保证三条路都真的"装上了"。
"""

from __future__ import annotations

import pytest

from albuswall.ui.setting import render_mode

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


# ===========================================================================
# 开关
# ===========================================================================
@pytest.mark.parametrize(("value", "expected"), [
    (None, "grab"),            # 默认：现场验证过 render() 不落笔、grab() 正常
    ("", "grab"),
    ("offscreen", "offscreen"),
    ("grab", "grab"),
    ("native", "native"),
    ("NATIVE", "native"),
    ("nonsense", "grab"),
])
def test_the_mode_comes_from_the_env(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("ALBUSWALL_SETTINGS_RENDER", raising=False)
    else:
        monkeypatch.setenv("ALBUSWALL_SETTINGS_RENDER", value)

    assert render_mode.current_mode() == expected


def test_the_default_is_the_one_that_actually_renders():
    """默认必须是 ``grab``：``render()`` 在部分 Qt / 平台上不落笔（现场已证）。"""
    assert render_mode.DEFAULT_MODE == "grab"
    assert set(render_mode.MODES) == {"offscreen", "grab", "native"}


# ===========================================================================
# native：每行一个真控件
# ===========================================================================
def test_native_mode_installs_one_widget_per_row(qapp, ensure_visible, monkeypatch):
    from albuswall.ui.setting import SettingEntry
    from albuswall.ui.setting.minimal import MinimalSettingView

    monkeypatch.setenv("ALBUSWALL_SETTINGS_RENDER", "native")
    page = MinimalSettingView()
    page.resize(900, 400)
    page.set_entries([
        SettingEntry("ui.theme", "ui", "theme", "default", type_name="str",
                     file="config.ini", loaded=True),
        SettingEntry("ui.language", "ui", "language", "en_US", type_name="str",
                     file="config.ini", loaded=True),
    ])
    ensure_visible(page)
    try:
        rows = page.native_rows
        assert len(rows) == 2
        assert rows[0].name_label.text() == "ui.theme"
        assert rows[0].value() == "default"
        # 真控件必须挂在视图里（setIndexWidget），否则等于没装
        assert page.list_view.indexWidget(page.model.index(0, 0)) is rows[0]
        rows[0].set_value("light")
        assert rows[0].value() == "light"
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_offscreen_mode_installs_no_extra_widgets(qapp, ensure_visible, monkeypatch):
    from albuswall.ui.setting import SettingEntry
    from albuswall.ui.setting.minimal import MinimalSettingView

    monkeypatch.setenv("ALBUSWALL_SETTINGS_RENDER", "offscreen")
    page = MinimalSettingView()
    page.set_entries([
        SettingEntry("ui.theme", "ui", "theme", "default", type_name="str",
                     file="config.ini", loaded=True),
    ])
    ensure_visible(page)
    try:
        assert page.native_rows == ()
        assert page.list_view.indexWidget(page.model.index(0, 0)) is None
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


# ===========================================================================
# grab：把 render 换成 grab + drawPixmap（幂等）
# ===========================================================================
def test_the_grab_painter_is_installed_once(qapp):
    from albuswall.ui.widgets.delegate import OffscreenComponent

    render_mode.install_grab_painter()
    patched = OffscreenComponent.paint
    render_mode.install_grab_painter()          # 第二次必须是 no-op

    assert OffscreenComponent.paint is patched
    assert getattr(OffscreenComponent, "_grab_painter", False) is True
