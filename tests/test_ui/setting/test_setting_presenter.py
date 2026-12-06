# test_setting_presenter: 读配置 → 表单行（内部段被挡掉）。

"""``ui/presenter/settings_presenter.py`` 的契约：

* 数据来自 ``service.config_settings``（与 ``config.list`` 同源），不是自己
  遍历配置器的表；
* 只在文件里、由程序自己读写的内部段（``window`` / ``files``）不进表单；
* 读失败变成 ``error`` 信号 + 返回 ``False``，页面保持原样（不炸、不空刷）。

窗口用 ``SimpleNamespace`` 冒充：presenter 只用它的三样东西
（``settings_page.view`` / ``overlay.currentWidget`` / ``show_settings``），
所以这里不需要真的起一个 ``Window``。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def configured(tmp_path, make_ini, qapp):
    """一个装配好的容器 + 真的 ``config.ini`` / ``ui.ini``（偏好与内部件分家）。"""
    from albuswall.configue import Configue, configclass, declare_config, field
    from albuswall.configue.bootstrap import CONFIG_FILE_NAME, UI_FILE
    from albuswall.core.container import Container

    make_ini(
        "[window]\ngeometry = 1,2,3,4\n"
        "[files]\ndb = db.db\n",
        name="config.ini",
    )
    # ``[ui]`` 住在偏好文件里（主配置那条同名行是插值镜像，不进表单）。
    make_ini("[ui]\ntheme = dark\nlanguage = zh_CN\n", name=UI_FILE)
    declare_config(file="config.ini", base=tmp_path)

    @configclass(UI_FILE, ("ui",))
    class UiConf:                       # noqa: F841 - 声明即注册
        theme: str = field(default="default")
        language: str = field(default="en_US")

    @configclass(CONFIG_FILE_NAME, ("window",))
    class WindowConf:                   # noqa: F841 - 声明即注册
        geometry: str = field(default="")

    @configclass(CONFIG_FILE_NAME, ("files",))
    class FilesConf:                    # noqa: F841 - 声明即注册
        db: str = field(default="db.db")

    facade = Configue()
    facade.load()
    container = Container()
    container.set("configue", facade)
    return container


@pytest.fixture
def page(qapp):
    """一个真正的设置页（presenter 只会调它的 ``set_entries``）。"""
    from albuswall.ui.setting import SettingView

    instance = SettingView()
    yield instance
    # 确定性销毁：栅格委托的离屏渲染组件没有父对象，留给 GC 会挑 Qt 收尾时炸
    # （见 ``test_setting_view.drop_page``）。
    from PySide6.QtCore import QCoreApplication, QEvent

    instance.close()
    instance.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


@pytest.fixture
def presenter(configured, page):
    """接好 presenter 的假窗口。

    收尾时把 presenter 对页面的引用摘掉：页面由 ``page`` 夹具确定性销毁，
    而 presenter 是个 QObject —— 让它攥着一个"已经没了 C++ 对象"的 Python
    壳子到解释器退出，Qt 收尾时就会踩空（表现是 segfault）。
    """
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter

    opened: list[int] = []
    window = SimpleNamespace(
        settings_page=SimpleNamespace(view=page),
        overlay=SimpleNamespace(currentWidget=lambda: None),
        show_settings=lambda: opened.append(1),
    )
    instance = SettingsPresenter(configured, window=window)
    instance.opened = opened                # type: ignore[attr-defined]
    instance.window = window                # type: ignore[attr-defined]
    yield instance
    instance._view = None                   # noqa: SLF001 - 单测里放手
    instance._window = None                 # noqa: SLF001
    instance._parent = None                 # noqa: SLF001


# ===========================================================================
# 读
# ===========================================================================
def test_reload_lists_the_settings_of_the_configuration(presenter, page):
    assert presenter.reload() is True

    by_name = {entry.name: entry for entry in page.entries}
    assert by_name["ui.theme"].value == "dark"
    assert by_name["ui.theme"].loaded is True
    assert by_name["ui.language"].value == "zh_CN"
    assert by_name["ui.theme"].type_name == "str"
    # 组件决策要的是声明本身。``from __future__ import annotations`` 的模块让它以
    # **文本**到达（``"str"``），先声明的那个赢 —— 两种写法 kinds 都按文本格处理。
    assert by_name["ui.theme"].annotation in (str, "str")
    assert by_name["ui.theme"].file == "ui.ini"          # 偏好文件才是它家


def test_internal_sections_stay_out_of_the_form(presenter, page):
    presenter.reload()

    sections = {entry.section for entry in page.entries}
    assert "window" not in sections       # 每会话的界面状态：程序自己写
    assert {"ui", "files"} <= sections    # 文件名是设置项（路径格编辑）


def test_rows_are_sorted_by_the_section_order(presenter, page):
    from albuswall.ui.setting import sort_key

    presenter.reload()

    # 契约是"按 sort_key 有序"，而不是"恰好这几条"：别的模块也会声明设置项。
    visible = list(page.model.visible_entries)
    assert visible == sorted(visible, key=sort_key)
    names = [entry.name for entry in visible]
    assert names.index("ui.language") < names.index("ui.theme")


def test_open_reads_and_then_shows_the_page(presenter, page):
    presenter.open()

    assert presenter.opened == [1]
    assert page.model.match_count > 0


def test_a_row_set_as_default_carries_the_marker(presenter, page, configured):
    """被设为默认的行：``deleted`` 一并读进表单，注解因此能标 ``default``。"""
    from albuswall.service.config_settings import ConfigSettingsService

    service = ConfigSettingsService(configured.require("configue"))
    service.reset("ui.theme")           # 设置为默认：写回时删掉那一行
    service.flush()                     # 页面重读的是文件，所以先落盘

    presenter.reload()

    by_name = {entry.name: entry for entry in page.entries}
    assert by_name["ui.theme"].deleted is True
    assert by_name["ui.theme"].value == "default"     # 回落成声明的默认值


def test_a_reloaded_row_after_a_value_write_has_no_marker(presenter, page):
    """普通的一行：没有 ``deleted`` 标记（重设过的行也是这样）。"""
    presenter.reload()

    by_name = {entry.name: entry for entry in page.entries}
    assert by_name["ui.theme"].deleted is False


# ===========================================================================
# 失败路径：读不到配置
# ===========================================================================
def test_missing_facade_reports_an_error_and_keeps_the_page(qapp):
    from albuswall.core.container import Container
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.setting import SettingView

    page = SettingView()
    window = SimpleNamespace(
        settings_page=SimpleNamespace(view=page),
        overlay=SimpleNamespace(currentWidget=lambda: None),
        show_settings=lambda: None,
    )
    instance = SettingsPresenter(Container(), window=window)
    seen: list[str] = []
    instance.error.connect(seen.append)

    assert instance.reload() is False
    assert len(seen) == 1
    assert "configuration" in seen[0]
    assert page.entries == ()


# ===========================================================================
# 页面信号 / 开合状态
# ===========================================================================
def test_reload_button_goes_back_through_the_presenter(presenter, page, tmp_path):
    presenter.on_start()
    try:
        presenter.reload()
        before = {entry.name: entry.value for entry in page.entries}

        (tmp_path / "ui.ini").write_text(
            "[ui]\ntheme = light\nlanguage = zh_CN\n", encoding="utf-8")
        page.reload_button.click()

        after = {entry.name: entry.value for entry in page.entries}
        assert before["ui.theme"] == "dark"
        assert after["ui.theme"] == "light"
    finally:
        presenter.on_stop()


def test_is_open_tracks_the_overlay_page(configured, page):
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter

    settings_page = SimpleNamespace(view=page)
    overlay = SimpleNamespace(currentWidget=lambda: settings_page)
    window = SimpleNamespace(
        settings_page=settings_page,
        overlay=overlay,
        show_settings=lambda: None,
    )
    instance = SettingsPresenter(configured, window=window)

    assert instance.is_open() is True
    overlay.currentWidget = lambda: None
    assert instance.is_open() is False


def test_retranslate_is_a_no_op_while_the_page_is_closed(presenter):
    presenter.retranslate()                 # 不该抛、也不该读配置
    assert presenter.view.entries == ()


# ===========================================================================
# 写回：一格被改了 → 主 presenter 的 update_settings → 成功则重读
# ===========================================================================
class _FakeMain:
    """冒充 ``MainPresenter``：只记下"谁被要求写了什么"。

    真实的 ``update_settings``（校验 → 写内存 → 落盘 → 运行期生效）是主
    presenter 的职责，本文件的用例只钉 presenter 这一跳：**拼出的键值对**、
    **传了哪些参数**、**报告怎么翻成一句人话**。
    """

    def __init__(
            self, report: dict | None = None,
            error: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[dict, dict]] = []
        self.report = report if report is not None else {"ok": True}
        self.error = error

    def update_settings(self, values, **kwargs):
        self.calls.append((dict(values), kwargs))
        if self.error is not None:
            raise self.error
        return self.report


@pytest.fixture
def backend(presenter):
    """把假的主 presenter 挂到设置页 presenter 的父位上。"""
    fake = _FakeMain()
    presenter._parent = fake                    # noqa: SLF001 - 单测里直接挂父位
    return fake


def test_write_back_goes_through_update_settings(presenter, page, backend):
    presenter.reload()

    assert presenter.write_back("ui.theme", "light") is True
    assert backend.calls == [({"ui.theme": "light"}, {"collect_errors": True})]


def test_write_back_reloads_the_page_after_a_successful_save(presenter, page, backend):
    presenter.reload()
    reloads: list[int] = []
    original = presenter.reload
    presenter.reload = lambda: reloads.append(1) or original()

    presenter.write_back("ui.theme", "light")

    assert reloads == [1]


def test_a_validation_failure_is_reported_and_the_page_keeps_its_value(
        presenter, page, backend):
    backend.report = {
        "ok": False,
        "validation_errors": [
            {"node": "[ui]theme", "error": "ValueError: not a valid theme"},
        ],
    }
    seen: list[str] = []
    presenter.error.connect(seen.append)
    presenter.reload()
    before = {entry.name: entry.value for entry in page.entries}

    assert presenter.write_back("ui.theme", 123) is False
    assert {entry.name: entry.value for entry in page.entries} == before
    assert len(seen) == 1
    assert "ui.theme" in seen[0] and "not a valid theme" in seen[0]


def test_a_raising_update_settings_becomes_a_toast(presenter, page, backend):
    backend.error = RuntimeError("disk on fire")
    seen: list[str] = []
    presenter.error.connect(seen.append)

    assert presenter.write_back("ui.theme", "light") is False
    assert len(seen) == 1
    assert "disk on fire" in seen[0]


def test_write_back_without_a_main_presenter_reports_it(presenter):
    """没有父 presenter（例如被单独构造出来）：一句 toast，不炸。"""
    seen: list[str] = []
    presenter.error.connect(seen.append)

    assert presenter.write_back("ui.theme", "light") is False
    assert len(seen) == 1
    assert "main presenter" in seen[0]


def test_write_back_accepts_other_values_than_text(presenter, page, backend):
    """勾选框给的是 ``bool``、数值格给的是 ``int`` —— 原样交给配置器转换。"""
    presenter.write_back("ui.compact_mode", True)
    presenter.write_back("thumbnail.size", 256)

    assert backend.calls == [
        ({"ui.compact_mode": True}, {"collect_errors": True}),
        ({"thumbnail.size": 256}, {"collect_errors": True}),
    ]


def test_start_and_stop_wire_the_edit_signal(presenter, page, backend):
    presenter.reload()
    presenter.on_start()
    try:
        page.model.setData(
            page.model.index(page.model.row_of("ui.theme"), 0),
            {"name": "ui.theme", "value": "light"},
            0x0100,                              # DataRole
        )
        assert backend.calls                # on_start 之后写回是接上的
    finally:
        presenter.on_stop()
    count = len(backend.calls)
    presenter.write_back("ui.theme", "light")   # 直接调用不受影响
    assert len(backend.calls) == count + 1


# ===========================================================================
# 右键菜单：设置为默认 / 重设
# ===========================================================================
def _menu_actions(menu) -> dict[str, object]:
    """菜单里"能点的"动作，按文案建表（标题文案就是这几条 tr 源文）。"""
    return {action.text(): action for action in menu.actions() if action.text()}


def test_both_ways_go_through_update_settings(presenter, page, backend):
    """设置为默认 / 重设都只发意图：``defaults=`` / ``resets=`` 两张名单。"""
    assert presenter.set_as_default("ui.theme") is True
    assert presenter.reset_to_default("ui.theme") is True

    assert backend.calls == [
        ({}, {"collect_errors": True, "defaults": ["ui.theme"]}),
        ({}, {"collect_errors": True, "resets": ["ui.theme"]}),
    ]


def test_the_menu_offers_the_two_default_verbs(presenter):
    entry = _entry("ui.theme", has_default=True)

    menu = presenter.build_entry_menu(entry)
    actions = _menu_actions(menu)

    assert set(actions) == {
        "Undo this row", "Set as default", "Reset to the default value"}
    assert all(
        action.isEnabled()
        for text, action in actions.items() if text != "Undo this row")
    # 没有历史 → 「撤销这一行」灰着（灰着比"点了没反应"诚实）。
    assert actions["Undo this row"].isEnabled() is False


def test_the_menu_actions_call_the_right_verbs(presenter, backend):
    entry = _entry("ui.theme", has_default=True)
    menu = presenter.build_entry_menu(entry)

    _menu_actions(menu)["Set as default"].trigger()
    _menu_actions(menu)["Reset to the default value"].trigger()

    assert backend.calls == [
        ({}, {"collect_errors": True, "defaults": ["ui.theme"]}),
        ({}, {"collect_errors": True, "resets": ["ui.theme"]}),
    ]


def test_a_row_without_a_default_has_both_actions_disabled(presenter):
    entry = _entry("nodefault.value", has_default=False)

    menu = presenter.build_entry_menu(entry)
    actions = _menu_actions(menu)

    assert actions["Set as default"].isEnabled() is False
    assert actions["Reset to the default value"].isEnabled() is False
    # 一句说明为什么不给点（disabled 提示项）。
    assert any(action.text() == "This setting declares no default"
               and not action.isEnabled() for action in menu.actions())


def test_a_rejected_mark_is_reported_and_the_page_is_kept(presenter, page, backend):
    backend.report = {
        "ok": False,
        "validation_errors": [
            {"node": "[ui]theme", "error": "ValueError: declares no default"},
        ],
    }
    seen: list[str] = []
    presenter.error.connect(seen.append)
    presenter.reload()

    assert presenter.set_as_default("ui.theme") is False
    assert len(seen) == 1
    assert "ui.theme" in seen[0] and "declares no default" in seen[0]


def test_a_raising_mark_becomes_a_toast(presenter, backend):
    backend.error = RuntimeError("cannot write the file")
    seen: list[str] = []
    presenter.error.connect(seen.append)

    assert presenter.reset_to_default("ui.theme") is False
    assert len(seen) == 1 and "cannot write the file" in seen[0]


def test_a_mark_without_a_main_presenter_reports_it(presenter):
    seen: list[str] = []
    presenter.error.connect(seen.append)

    assert presenter.set_as_default("ui.theme") is False
    assert len(seen) == 1 and "main presenter" in seen[0]


def test_a_mark_reloads_the_page(presenter, backend):
    presenter.reload()
    reloads: list[int] = []
    original = presenter.reload
    presenter.reload = lambda: reloads.append(1) or original()

    presenter.set_as_default("ui.theme")

    assert reloads == [1]


def test_a_right_click_on_no_row_offers_the_page_actions(presenter):
    """空白处右键：弹的是**页面级**菜单（撤销 / 重做 / 重读），不针对任何一行。

    它只动历史与"重读"，不会顺手改掉某一条设置 —— 所以空白处有菜单是安全的。
    这里不 ``exec``（模态会卡住用例），只验菜单内容与可用性。
    """
    menu = presenter.build_page_menu()
    actions = _menu_actions(menu)

    assert set(actions) == {"Undo", "Redo", "Reload"}
    assert actions["Undo"].isEnabled() is False     # 还没改过任何东西
    assert actions["Redo"].isEnabled() is False
    assert actions["Reload"].isEnabled() is True


def test_the_view_signal_reaches_the_presenter(presenter, page, monkeypatch):
    """``context_menu_requested`` 接上 on_start：视图说"点的是哪一条"。

    弹菜单是模态的（``menu.exec``），测试里把"弹"这一步换成记录 —— 要钉的是
    接线，菜单内容与动作另有专门的用例。
    """
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter

    seen: list[object] = []
    monkeypatch.setattr(
        SettingsPresenter, "show_entry_menu",
        lambda self, entry: seen.append(entry))
    presenter.on_start()
    try:
        entry = _entry("ui.theme", has_default=True)
        page.context_menu_requested.emit(entry)
    finally:
        presenter.on_stop()

    assert seen == [entry]


def _entry(name: str, *, has_default: bool):
    """一条表单行（菜单只用到名字 / 有没有默认值）。"""
    from albuswall.ui.setting import SettingEntry

    section, _, key = name.partition(".")
    return SettingEntry(
        name=name, section=section, key=key,
        value="default", raw="default",
        default="default" if has_default else None,
        has_default=has_default, type_name="str", file="config.ini",
        loaded=True, annotation=str,
    )


# ===========================================================================
# 撤销 / 重做：记录、重放、失败留在栈上
# ===========================================================================
class _RealMain:
    """按**真实语义**写配置的主 presenter 替身：配置器服务 + 立刻落盘。

    ``_FakeMain`` 只记"被要求写了什么"，看不到"值真的变了"；撤销 / 重做要钉的
    恰恰是"重放之后页面上的值真的回去了"，所以这一组用例走这条真写的路。
    """

    def __init__(self, container) -> None:
        self.container = container
        self.calls: list[tuple[dict, dict]] = []

    def update_settings(self, values, *, defaults=(), resets=(), **kwargs):
        from albuswall.service.config_settings import ConfigSettingsService

        service = ConfigSettingsService(self.container.require("configue"))
        for name, value in values.items():
            service.set(name, value)
        for name in defaults:
            service.reset(name)
        for name in resets:
            service.reset_value(name)
        service.flush()
        self.calls.append(
            (dict(values), {"defaults": list(defaults), "resets": list(resets)}))
        return {"ok": True}


@pytest.fixture
def real(presenter, configured):
    """把"真写"的主 presenter 挂到设置页 presenter 的父位上。"""
    fake = _RealMain(configured)
    presenter._parent = fake                    # noqa: SLF001 - 单测里直接挂父位
    return fake


def _value_of(presenter, page, name: str):
    return {entry.name: entry.value for entry in page.entries}[name]


def test_a_successful_write_is_pushed_onto_the_undo_stack(presenter, page, backend):
    presenter.reload()

    assert presenter.write_back("ui.theme", "light") is True

    assert presenter.history.can_undo is True
    assert presenter.history.undo_name == "ui.theme"
    assert presenter.history.peek_undo().undo.value == "dark"     # 写之前是 dark
    # 写回之后那次自动重读**不**清栈（否则改一格就忘了刚记下的那一步）
    assert presenter.history.undo_count == 1


def test_a_rejected_write_is_not_pushed_onto_the_stack(presenter, page, backend):
    """失败的那次什么都没改，不该占掉一格撤销。"""
    backend.report = {"ok": False, "validation_errors": [{"node": "[ui]theme"}]}
    presenter.reload()

    assert presenter.write_back("ui.theme", 123) is False
    assert presenter.history.can_undo is False


def test_a_row_with_no_replayable_value_is_not_pushed(presenter, page, backend):
    """没有行快照（没读过盘）= 不知道改之前是什么 → 不入栈，而不是记一条假撤销。"""
    assert presenter.write_back("ui.theme", "light") is True
    assert backend.calls                          # 写是发出去了
    assert presenter.history.can_undo is False


def test_undo_writes_the_previous_value_back_through_the_same_path(
        presenter, page, backend):
    presenter.reload()
    presenter.write_back("ui.theme", "light")

    assert presenter.undo() is True

    assert backend.calls == [
        ({"ui.theme": "light"}, {"collect_errors": True}),
        ({"ui.theme": "dark"}, {"collect_errors": True}),   # 重放的是"改之前"
    ]
    assert presenter.history.can_undo is False
    assert presenter.history.can_redo is True


def test_redo_replays_the_new_value_again(presenter, page, backend):
    presenter.reload()
    presenter.write_back("ui.theme", "light")
    presenter.undo()

    assert presenter.redo() is True

    assert backend.calls[-1] == ({"ui.theme": "light"}, {"collect_errors": True})
    assert presenter.history.can_redo is False
    assert presenter.history.can_undo is True


def test_a_failed_undo_keeps_the_step_on_the_stack(presenter, page, backend):
    """重放失败不能把栈顶悄悄吞掉：用户按一次撤销、看到报错，还敢再按一次。"""
    presenter.reload()
    presenter.write_back("ui.theme", "light")
    backend.report = {"ok": False, "validation_errors": [{"node": "[ui]theme"}]}
    seen: list[str] = []
    presenter.error.connect(seen.append)

    assert presenter.undo() is False

    assert len(seen) == 1
    assert presenter.history.can_undo is True
    assert presenter.history.can_redo is False


def test_a_failed_redo_keeps_it_in_the_redo_stack(presenter, page, backend):
    presenter.reload()
    presenter.write_back("ui.theme", "light")
    presenter.undo()
    backend.report = {"ok": False, "validation_errors": [{"node": "[ui]theme"}]}

    assert presenter.redo() is False

    assert presenter.history.can_redo is True


def test_nothing_to_undo_or_redo_is_a_quiet_false(presenter, page, backend):
    presenter.reload()

    assert presenter.undo() is False
    assert presenter.redo() is False
    assert backend.calls == []


def test_a_mark_is_undone_by_writing_the_value_back(presenter, page, backend):
    """「设置为默认」撤销 = 写回那一行原来的值（不是再发一次意图）。"""
    presenter.reload()

    assert presenter.set_as_default("ui.theme") is True
    assert presenter.history.peek_undo().undo.value == "dark"

    assert presenter.undo() is True

    assert backend.calls == [
        ({}, {"collect_errors": True, "defaults": ["ui.theme"]}),
        ({"ui.theme": "dark"}, {"collect_errors": True}),
    ]


def test_a_mark_is_redone_by_sending_the_same_intent(presenter, page, backend):
    presenter.reload()
    presenter.set_as_default("ui.theme")
    presenter.undo()

    assert presenter.redo() is True

    assert backend.calls[-1] == ({}, {"collect_errors": True,
                                      "defaults": ["ui.theme"]})


def test_reset_is_redone_as_a_reset(presenter, page, backend):
    presenter.reload()
    presenter.reset_to_default("ui.theme")

    assert presenter.history.peek_undo().redo.kind == "resets"


def test_undo_row_only_works_when_that_row_is_on_top(presenter, page, backend):
    """从中间抽一条重放会改掉别的行的前提 —— 所以只认栈顶。"""
    presenter.reload()
    presenter.write_back("ui.theme", "light")
    presenter.write_back("ui.language", "en_US")

    assert presenter.undo_row("ui.theme") is False      # theme 不在栈顶
    assert presenter.undo_row("ui.language") is True    # 栈顶正是它
    assert presenter.undo() is True                     # 再一步才轮到 theme


def test_an_explicit_reload_clears_the_history(presenter, page, backend):
    """``R`` / ⟳：重读之后手上的历史与屏幕上的值不再有连续关系。"""
    presenter.reload()
    presenter.write_back("ui.theme", "light")

    assert presenter.reload_and_clear_history() is True

    assert presenter.history.can_undo is False
    # 页头那个按钮 / 键位 ``R`` 走的是同一条路（接上 on_start 之后）
    presenter.on_start()
    try:
        presenter.write_back("ui.theme", "light")
        assert presenter.history.can_undo is True
        page.reload_button.click()
        assert presenter.history.can_undo is False
    finally:
        presenter.on_stop()


# ---- 端到端：真写配置，撤销之后页面上的值真的回去了 ----------------------
def test_undo_brings_the_value_back_on_the_page(presenter, page, real):
    presenter.reload()
    assert _value_of(presenter, page, "ui.theme") == "dark"

    presenter.write_back("ui.theme", "light")
    assert _value_of(presenter, page, "ui.theme") == "light"

    assert presenter.undo() is True
    assert _value_of(presenter, page, "ui.theme") == "dark"

    assert presenter.redo() is True
    assert _value_of(presenter, page, "ui.theme") == "light"


def test_undo_of_a_mark_restores_the_value_on_the_page(presenter, page, real):
    presenter.reload()

    presenter.set_as_default("ui.theme")
    assert _value_of(presenter, page, "ui.theme") == "default"  # 声明的默认值

    assert presenter.undo() is True
    assert _value_of(presenter, page, "ui.theme") == "dark"


def test_the_view_signals_drive_undo_and_redo(presenter, page, backend):
    """页面层只有两个意图信号：``undo_requested`` / ``redo_requested``。

    键位（``U`` / ``Shift+U``）由 :class:`SettingsPage` 的 ``request_undo`` /
    ``request_redo`` 转到这两个信号上；两个信号都接在 presenter 的同一个出口。
    """
    presenter.reload()
    presenter.write_back("ui.theme", "light")
    presenter.on_start()
    try:
        page.undo_requested.emit()
        assert presenter.history.can_redo is True
        page.redo_requested.emit()
    finally:
        presenter.on_stop()

    assert backend.calls == [
        ({"ui.theme": "light"}, {"collect_errors": True}),
        ({"ui.theme": "dark"}, {"collect_errors": True}),    # 撤销
        ({"ui.theme": "light"}, {"collect_errors": True}),   # 重做
    ]
    assert presenter.history.can_undo is True
    assert presenter.history.can_redo is False
