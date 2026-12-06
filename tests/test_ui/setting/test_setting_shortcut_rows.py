# test_setting_shortcut_rows: 全局键位（``[shortcuts]``）也进设置页。

"""``[shortcuts]`` 是一份**独立的文件**（``shortcuts.ini``），不归配置器管。

设置页仍然要把它的每条命令做成一行（"全部的快捷键都能改"），所以这条线是：

    运行期注册表 ──shortcut_config_info──▶ SettingEntry（段 ``shortcuts``）
        ▲                                          │
        └── bind_command + persist ◀── write_back ◀┘

本文件钉四件事：

1. 有注册表才有这一组行（没有"生效键位"的表，改了也不生效）；
2. 行的形状与 ``[viewer]`` / ``[detail]`` 同一套 —— 一条键一个键位格；
3. 写回走注册表：改内存绑定 → ``persist()`` 只把与默认表不同的条目写进用户表；
4. 右键只有「恢复默认键位」一个动作（那边没有"文件里的一行"可删）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from albuswall.ui.keymap.config import user_config_path

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 用户配置目录的隔离：``ShortcutConfig()`` 按 XDG 规则找用户表，测试里指到
#: ``tmp_path``，否则开发机上真有一份 ``shortcuts.ini`` 就会让断言跟着它跑。
@pytest.fixture
def shortcut_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def registry(shortcut_home):
    """一个真的 ``ShortcutRegistry``：两条槽 + 一份显式配置（默认表为空）。

    默认表给 ``None``（只有随包那份、而它整份被注释掉）—— 于是"默认键位"就来自
    槽自己声明的 ``default_keys``，与开箱行为一致；用户表落在 ``tmp_path`` 下。
    """
    from albuswall.ui.keymap import ShortcutConfig, ShortcutRegistry, ShortcutSlot
    from albuswall.ui.keymap.config import user_config_path
    from albuswall.ui.keymap.sequence import parse_sequences

    reg = ShortcutRegistry()
    for slot_id, keys in (
            ("app.quit", ["Ctrl+Q"]),
            ("window.fullscreen", ["F11", "Ctrl+Shift+F"])):
        reg.register_slot(ShortcutSlot(
            id=slot_id,
            handler=lambda: True,
            help=f"{slot_id} help",
            default_keys=parse_sequences(keys),
        ))
    # 用户表与 ``ShortcutConfig()`` 的默认路径**同一个文件**：presenter 那边读
    # 的是默认路径，两边指到不同文件时"写进去看不到"就会被误判成 bug。
    config = ShortcutConfig(defaults_path=None, user_path=user_config_path())
    reg.load(config, strict=False)
    return reg


@pytest.fixture
def configured(tmp_path, make_ini, qapp):
    """最小的一份真配置（一段一行）：设置页读得到，快捷键那一组才轮得上。"""
    from albuswall.configue import Configue, configclass, declare_config, field
    from albuswall.configue.bootstrap import UI_FILE
    from albuswall.core.container import Container

    make_ini("[ui]\ntheme = dark\n", name=UI_FILE)
    declare_config(file="config.ini", base=tmp_path)

    @configclass(UI_FILE, ("ui",))
    class UiConf:                       # noqa: F841 - 声明即注册
        theme: str = field(default="default")

    facade = Configue()
    facade.load()
    container = Container()
    container.set("configue", facade)
    return container


@pytest.fixture
def page(qapp):
    from albuswall.ui.setting import SettingView

    instance = SettingView()
    yield instance
    from PySide6.QtCore import QCoreApplication, QEvent

    instance.close()
    instance.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


@pytest.fixture
def presenter(configured, registry, page):
    """容器里放了 registry 的设置页 presenter（窗口用 ``SimpleNamespace`` 冒充）。"""
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter

    configured.set("shortcuts", registry)
    window = SimpleNamespace(
        settings_page=SimpleNamespace(view=page),
        overlay=SimpleNamespace(currentWidget=lambda: None),
        show_settings=lambda: None,
    )
    instance = SettingsPresenter(configured, window=window)
    yield instance
    instance._view = None                   # noqa: SLF001 - 单测里放手
    instance._window = None                 # noqa: SLF001
    instance._parent = None                 # noqa: SLF001


def _shortcut_entries(page):
    return {
        entry.name: entry for entry in page.entries
        if entry.section == "shortcuts"
    }


# ===========================================================================
# 读：每条命令一行
# ===========================================================================
def test_every_registered_command_becomes_a_row(presenter, page):
    presenter.reload()

    rows = _shortcut_entries(page)
    assert set(rows) == {"shortcuts.app.quit", "shortcuts.window.fullscreen"}
    quit_row = rows["shortcuts.app.quit"]
    assert quit_row.key == "app.quit"
    assert quit_row.file == "shortcuts.ini"
    # 值的形状与 ``[viewer]`` 一致：一组键位（kinds 按 KeyBindings 给键位格）
    assert tuple(quit_row.value) == ("Ctrl+Q",)
    assert quit_row.annotation == "KeyBindings"


def test_the_row_shows_the_keys_that_are_live_right_now(presenter, page, registry):
    """页面显示的是**生效键位**（注册表里此刻绑着的），不是文件原文。"""
    registry.bind_command("window.fullscreen", ["Delete"])
    presenter.reload()

    row = _shortcut_entries(page)["shortcuts.window.fullscreen"]
    assert tuple(row.value) == ("Del",)              # Qt 规范化后的写法


def test_a_command_saved_in_the_user_table_is_marked_as_overridden(
        presenter, page, registry, shortcut_home):
    registry.bind_command("app.quit", ["Ctrl+Shift+Q"])
    registry.persist()
    presenter.reload()

    row = _shortcut_entries(page)["shortcuts.app.quit"]
    assert row.loaded is True                        # 用户表里有这一条
    assert _shortcut_entries(page)["shortcuts.window.fullscreen"].loaded is False


def test_without_a_registry_the_group_is_absent(configured, page, qapp):
    """读不到"生效键位"就不给这一组：改完也不生效的表没有意义。"""
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter

    instance = SettingsPresenter(configured, window=SimpleNamespace(
        settings_page=SimpleNamespace(view=page),
        overlay=SimpleNamespace(currentWidget=lambda: None),
        show_settings=lambda: None,
    ))

    assert instance._shortcut_entries() == []        # noqa: SLF001 - 就测这一步


def test_a_shortcut_row_has_one_key_cell_per_key(presenter, page):
    from albuswall.ui.setting.rows import FIELD_VALUE, SettingForm
    from albuswall.ui.widgets.delegate import KIND_KEYSEQ, check_layout

    presenter.reload()
    row = _shortcut_entries(page)["shortcuts.window.fullscreen"]
    form = SettingForm().item(row)
    cells = [spec for spec in form.layout if spec.kind == KIND_KEYSEQ]

    assert len(cells) == 3                           # 两条键 + 一格空的（录第三条）
    assert form.data[FIELD_VALUE] == "F11"
    assert form.data[cells[1].field] == "Ctrl+Shift+F"
    assert check_layout(form.layout) == ()


# ===========================================================================
# 写：注册表 + 用户表
# ===========================================================================
def test_writing_a_shortcut_binds_it_and_persists_the_user_table(
        presenter, page, registry, shortcut_home):
    presenter.reload()

    assert presenter.write_back("shortcuts.app.quit", '["Ctrl+Q", "F1"]') is True

    assert [str(key) for key in registry.keys_for("app.quit")] == ["Ctrl+Q", "F1"]
    user_file = user_config_path()
    assert user_file.is_file()
    text = user_file.read_text(encoding="utf-8")
    assert "app.quit" in text
    assert "window.fullscreen" not in text           # 没改的命令不落盘


def test_writing_the_default_keys_back_drops_the_user_override(
        presenter, page, registry, shortcut_home):
    """改回默认 = 用户表里那一条被删掉（用户表只存差异）。"""
    registry.bind_command("app.quit", ["Ctrl+Shift+Q"])
    registry.persist()
    presenter.reload()

    assert presenter.write_back("shortcuts.app.quit", '["Ctrl+Q"]') is True

    user_file = user_config_path()
    assert user_file.is_file()
    assert "app.quit" not in user_file.read_text(encoding="utf-8")


def test_an_unusable_key_list_is_rejected_and_the_binding_is_untouched(
        presenter, registry):
    seen: list[str] = []
    presenter.error.connect(seen.append)
    presenter.reload()

    assert presenter.write_back("shortcuts.app.quit", '["no such key"]') is False
    assert len(seen) == 1 and "app.quit" in seen[0]
    assert [str(key) for key in registry.keys_for("app.quit")] == ["Ctrl+Q"]


def test_writing_a_shortcut_reloads_the_page(presenter, registry):
    reloads: list[int] = []
    original = presenter.reload
    presenter.reload = lambda: reloads.append(1) or original()

    presenter.write_back("shortcuts.app.quit", '["Ctrl+Q", "F1"]')

    assert reloads == [1]


def test_restoring_a_default_shortcut_puts_the_slot_keys_back(
        presenter, page, registry):
    registry.bind_command("window.fullscreen", ["Ctrl+Alt+F"])
    registry.persist()
    presenter.reload()

    assert presenter.set_as_default("shortcuts.window.fullscreen") is True
    assert [str(key) for key in registry.keys_for("window.fullscreen")] == [
        "F11", "Ctrl+Shift+F"]


def test_a_shortcut_row_menu_restores_defaults_and_can_clear(presenter, page):
    """全局键位两个动词：恢复默认（绑定表那边没有"几行配置"可写）与清空。

    菜单最上面还有「撤销这一行」——它对每个行都一样，不属于键位行的特例。
    """
    presenter.reload()
    row = _shortcut_entries(page)["shortcuts.app.quit"]
    menu = presenter.build_entry_menu(row)
    # 分隔符的 text() 是空串：这里只数"能点的"那些。
    actions = {action.text(): action for action in menu.actions() if action.text()}

    assert list(actions) == [
        "Undo this row", "Restore the default keys", "Clear all keys"]
    assert actions["Restore the default keys"].isEnabled() is True
    assert actions["Clear all keys"].isEnabled() is True


def test_clearing_all_keys_unbinds_the_command(presenter, registry):
    """键位格只能"录新键盖掉旧键"，所以去掉键的办法是清空整行再重录。"""
    presenter.reload()

    assert presenter.clear_keys("shortcuts.app.quit") is True
    assert tuple(registry.keys_for("app.quit")) == ()


def test_a_shortcut_without_default_keys_cannot_be_restored(
        presenter, page, registry):
    from albuswall.ui.keymap import ShortcutSlot
    from albuswall.ui.keymap.sequence import parse_sequences

    registry.register_slot(ShortcutSlot(
        id="window.album", handler=lambda: True, help="album",
        default_keys=parse_sequences([]),
    ))
    presenter.reload()

    row = _shortcut_entries(page)["shortcuts.window.album"]
    menu = presenter.build_entry_menu(row)
    actions = {action.text(): action for action in menu.actions()}

    assert row.has_default is False
    assert actions["Restore the default keys"].isEnabled() is False


def test_clearing_a_viewer_row_writes_an_empty_key_list(presenter):
    """配置行（``[viewer]``）走配置器：``[]`` 就是显式解绑。"""
    seen: list[tuple[dict, dict]] = []
    presenter._parent = SimpleNamespace(          # noqa: SLF001 - 单测里直接挂父位
        update_settings=lambda values, **kwargs: (
            seen.append((dict(values), kwargs)) or {"ok": True}),
    )
    presenter.reload = lambda: True

    assert presenter.clear_keys("viewer.next_asset") is True
    assert seen == [({"viewer.next_asset": "[]"}, {"collect_errors": True})]


def test_a_single_key_row_offers_no_clear_action(presenter):
    """单键位声明（``Shortcut`` 之类）没有"清空"的写法：清空会被转换器拒掉。"""
    from albuswall.ui.setting import SettingEntry

    entry = SettingEntry(
        name="ui.grid_step", section="ui", key="grid_step", value="Ctrl+Right",
        type_name="Shortcut", file="config.ini", loaded=True,
        annotation="Shortcut",
    )

    assert presenter._can_clear_keys(entry) is False     # noqa: SLF001
    actions = [action.text() for action in
               presenter.build_entry_menu(entry).actions()]
    assert "Clear all keys" not in actions


# ===========================================================================
# ``[viewer]`` / ``[detail]``：写完之后详情页要重读键位
# ===========================================================================
def test_a_viewer_key_write_asks_the_viewer_to_reload_its_shortcuts(
        presenter, monkeypatch):
    reloads: list[int] = []
    viewer = SimpleNamespace(reload_shortcuts=lambda: reloads.append(1))
    presenter._parent = SimpleNamespace(          # noqa: SLF001 - 单测里直接挂父位
        update_settings=lambda values, **kwargs: {"ok": True},
        child=lambda name: viewer if name == "viewer" else None,
    )
    reporter = []
    presenter.reload = lambda: reporter.append(1) or True

    assert presenter.write_back("viewer.next_asset", '["Ctrl+Alt+N"]') is True
    assert reloads == [1]


def test_an_ordinary_setting_does_not_touch_the_viewer(presenter):
    calls: list[str] = []
    presenter._parent = SimpleNamespace(          # noqa: SLF001
        update_settings=lambda values, **kwargs: {"ok": True},
        child=lambda name: calls.append(name),
    )
    presenter.reload = lambda: True

    assert presenter.write_back("ui.theme", "dark") is True
    assert calls == []


# ===========================================================================
# 撤销 / 重做：全局键位也走同一条历史
# ===========================================================================
def test_undo_of_a_shortcut_write_restores_the_previous_keys(
        presenter, page, registry):
    presenter.reload()
    before = [str(key) for key in registry.keys_for("app.quit")]

    assert presenter.write_back("shortcuts.app.quit", ["Ctrl+Alt+Q"]) is True
    assert [str(key) for key in registry.keys_for("app.quit")] == ["Ctrl+Alt+Q"]
    assert presenter.history.can_undo is True

    assert presenter.undo() is True

    assert [str(key) for key in registry.keys_for("app.quit")] == before


def test_undo_of_restoring_the_default_keys_writes_the_user_keys_back(
        presenter, page, registry):
    """「恢复默认键位」也能撤销：撤销写回的是用户表里那一组键。"""
    registry.bind_command("window.fullscreen", ["Ctrl+Alt+F"])
    registry.persist()
    presenter.reload()

    assert presenter.set_as_default("shortcuts.window.fullscreen") is True
    assert [str(key) for key in registry.keys_for("window.fullscreen")] == [
        "F11", "Ctrl+Shift+F"]

    assert presenter.undo() is True

    assert [str(key) for key in registry.keys_for("window.fullscreen")] == [
        "Ctrl+Alt+F"]


def test_a_shortcut_row_remembers_its_own_replay_value(presenter, page, registry):
    """撤销载荷是**整组键位**（一条不缺），与用户再改一次提交的形态一致。"""
    presenter.reload()
    presenter.write_back("shortcuts.window.fullscreen", ["Ctrl+Alt+F"])

    assert presenter.history.peek_undo().undo.value == '["F11", "Ctrl+Shift+F"]'
