# test_setting_row_widgets: 例外行右端那块**真控件**（视图摆的，不是委托画的）。

"""``SettingView.set_row_overrides`` 之后，视图负责把真控件摆到空地上。

这里押的四件事都是"所有权 / 生命周期"的，而不是像素：

1. **真的摆上了**：控件是 ``viewport()`` 的真子控件，几何 == 委托算的
   ``spec_rect``（所以和同一行其它子部件严丝合缝）；
2. **跟得上重建**：搜索 / 折叠 / 写回后重读都会 ``beginResetModel``（行号全变），
   控件按**设置名**重新摆回新行号上，**实例不重造**（状态不丢）；
3. **筛掉就收起来**：行被搜索词去掉时只是先摘下来（``setParent(None)``），实例
   留着；设置项真的没了才删；
4. **动作是它自己的**：点按钮走它自己的回调 —— 委托不知道它存在，也不会因此
   开编辑器 / 选中行。

另外押一下本项目的具体那一条例外（``ui.theme``）：版位是"说明 │ 下拉 │ 按钮"，
按钮打开当前主题的样式表（打开动作在用例里换成记录器，不真去拉外部程序）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QWidget

from albuswall.ui.setting import SettingEntry, SettingView, SettingForm
from albuswall.ui.setting.kinds import ValuePlan
from albuswall.ui.setting.overrides import RowOverride, RowOverrides
from albuswall.ui.setting.rows import META_COLS, NAME_COLS, VALUE_COLS
from albuswall.ui.widgets.delegate import (
    GRID_COLS,
    KIND_COMBO,
    KIND_LABEL,
    KIND_SLOT,
    check_layout,
)

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


def drop_page(page, qapp) -> None:
    """确定性地拆掉页面（离屏渲染组件必须自己删，见 ``test_setting_view``）。"""
    delegate = getattr(page.list_view, "render_delegate", None)
    if delegate is not None:
        for component in delegate.components.values():
            component.widget.deleteLater()
        delegate.components.clear()
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def entry(
        name: str = "ui.theme",
        value: object = "default",
        *,
        choices: tuple[str, ...] = ("default", "dark"),
        section: str = "ui",
) -> SettingEntry:
    return SettingEntry(
        name=name,
        section=section,
        key=name.split(".", 1)[-1],
        value=value,
        type_name="str",
        annotation=str,
        file="ui.ini",
        loaded=True,
        choices=choices,
    )


class _Tag(QWidget):
    """用例自己的"行尾控件"：一个带标签的普通 QWidget（本包完全不认识它）。"""

    def __init__(self, text: str = "动作", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QLabel

        self.label = QLabel(text, self)
        self.resized = 0

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self.resized += 1
        self.label.setGeometry(0, 0, self.width(), self.height())


@pytest.fixture
def view(qapp, ensure_visible):
    """一张带两行的设置页（一行特殊、一行普通），已显示。"""
    from albuswall.ui.widgets.delegate import KIND_COMBO

    page = SettingView()
    page.resize(760, 420)
    page.set_row_overrides(RowOverrides({
        "ui.theme": RowOverride(
            plan=lambda row: ValuePlan(KIND_COMBO, options=row.choices),
            slot_cols=1,
            show_meta=False,
            slot_factory=lambda row: _Tag(row.name),
        ),
    }))
    page.set_entries([entry("ui.theme", "dark"), entry("ui.language", "zh_CN",
                                                       choices=())])
    ensure_visible(page)
    qapp.processEvents()
    yield page
    drop_page(page, qapp)


def slot_rect(page, name: str):
    """``name`` 那一行里空地的矩形（与视图摆控件用的是同一个函数）。"""
    model = page.model
    row = model.row_of(name)
    index = model.index(row, 0)
    spec = next(s for s in model.form_of(row).layout if s.kind == KIND_SLOT)
    delegate = page.delegate
    return delegate.spec_rect(
        page.list_view.visualRect(index), spec, delegate.row_units(
            delegate.layout_of(index)))


# ===========================================================================
# 摆上了
# ===========================================================================
def test_the_override_row_puts_a_real_widget_on_the_slot(view) -> None:
    widget = view.row_action_widget("ui.theme")
    assert isinstance(widget, _Tag)
    assert widget.parent() is view.list_view.viewport()
    assert widget.isVisible() is True
    assert widget.geometry() == slot_rect(view, "ui.theme")


def test_the_row_layout_is_the_three_band_shape(view) -> None:
    """说明 3 列 │ 下拉 8 列 │ 空地 1 列（注解槽让给了值槽）。"""
    form = view.model.form_of(view.model.row_of("ui.theme"))
    assert [(spec.kind, spec.col, spec.w) for spec in form.layout] == [
        (KIND_LABEL, 0, NAME_COLS),
        (KIND_COMBO, NAME_COLS, VALUE_COLS + META_COLS - 1),
        (KIND_SLOT, GRID_COLS - 1, 1),
    ]
    assert check_layout(form.layout) == ()


def test_a_row_without_an_override_gets_no_widget(view) -> None:
    assert view.row_action_widget("ui.language") is None
    assert view.list_view.slot_widgets(view.model.index(
        view.model.row_of("ui.language"), 0)) == ()


def test_the_delegate_does_not_know_about_it(view) -> None:
    """空地不进命中测试、也不算编辑目标：控件是视图的，委托只画别的格子。"""
    model, grid = view.model, view.list_view
    row = model.row_of("ui.theme")
    index = model.index(row, 0)
    spec = next(s for s in model.form_of(row).layout if s.kind == KIND_SLOT)

    assert view.delegate.hit_test(grid.visualRect(index), index,
                                  slot_rect(view, "ui.theme").center()) is None
    assert view.delegate.click_action(spec) == "none"


# ===========================================================================
# 重建：按名字跟着走，实例不换
# ===========================================================================
def test_a_rebuild_keeps_the_widget_instance(view, qapp) -> None:
    before = view.row_action_widget("ui.theme")
    before.resized = 0

    view.set_entries([entry("ui.theme", "default"),
                      entry("ui.language", "en_US", choices=())])
    qapp.processEvents()

    assert view.row_action_widget("ui.theme") is before
    assert before.parent() is view.list_view.viewport()
    assert before.geometry() == slot_rect(view, "ui.theme")


def test_filtering_the_row_out_detaches_but_keeps_the_instance(view, qapp) -> None:
    widget = view.row_action_widget("ui.theme")
    view.set_search_text("language")
    qapp.processEvents()

    assert widget.parent() is None, "被筛掉的行不该把控件留在视口里"
    assert view.row_action_widget("ui.theme") is widget, "实例要留着（状态不丢）"

    view.set_search_text("")
    qapp.processEvents()
    assert widget.parent() is view.list_view.viewport()


def test_the_widget_goes_away_with_its_entry(qapp, ensure_visible) -> None:
    """设置项真的没了（配置重读后不再有这一条）→ 那个控件跟着删。"""
    page = SettingView()
    page.resize(600, 300)
    page.set_row_overrides(RowOverrides({
        "ui.ghost": RowOverride(slot_cols=1,
                                slot_factory=lambda row: _Tag(row.name)),
    }))
    page.set_entries([entry("ui.ghost", "x")])
    ensure_visible(page)
    qapp.processEvents()
    widget = page.row_action_widget("ui.ghost")
    assert widget is not None

    page.set_entries([entry("ui.language", "zh_CN", choices=())])
    qapp.processEvents()

    # ``deleteLater`` 要真的派发才删得掉（``processEvents`` 不派发 DeferredDelete）
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert page.row_action_widget("ui.ghost") is None
    with pytest.raises(RuntimeError):
        widget.width()                       # C++ 对象已经删了
    drop_page(page, qapp)


def test_clearing_the_overrides_puts_the_row_back(view, qapp) -> None:
    """``set_row_overrides(None)``：版位退回普通行，那个控件随之删掉（没人再用了）。"""
    widget = view.row_action_widget("ui.theme")
    view.set_row_overrides(None)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    form = view.model.form_of(view.model.row_of("ui.theme"))
    assert all(spec.kind != KIND_SLOT for spec in form.layout)
    assert view.row_action_widget("ui.theme") is None
    with pytest.raises(RuntimeError):
        widget.width()


# ===========================================================================
# 本项目的具体那一条：ui.theme 的回按钮
# ===========================================================================
def test_the_theme_row_is_a_combo_plus_a_button(qapp, ensure_visible) -> None:
    """两个候选时类型判断会给勾选框；这一行点名了下拉 + 最右一个按钮。"""
    from albuswall.ui.presenter import settings_rows

    form = SettingForm(settings_rows.default_overrides())
    row = form.item(entry("ui.theme", "default", choices=("default", "dark")))

    assert [(spec.kind, spec.col, spec.w) for spec in row.layout] == [
        ("label", 0, NAME_COLS),
        (KIND_COMBO, NAME_COLS, VALUE_COLS + META_COLS - 1),
        (KIND_SLOT, GRID_COLS - 1, 1),
    ]
    assert form.item(entry("ui.theme")).layout[1].options == ("default", "dark")


def test_the_theme_button_runs_its_action(qapp) -> None:
    from albuswall.ui.presenter.settings_rows import ThemeRowButton

    called: list[int] = []
    button = ThemeRowButton(entry("ui.theme", "dark"), action=lambda: called.append(1))
    try:
        assert button.objectName() == "SettingRowAction"
        assert button.parent() is None                  # 造出来还没摆
        assert "ui.theme" in button.toolTip()
        button.run()
        assert called == [1]
    finally:
        button.deleteLater()


def test_opening_the_theme_style_sheet(monkeypatch, tmp_path) -> None:
    """默认动作：把当前主题的样式表交给系统默认程序（用例里换成记录器）。"""
    from PySide6.QtGui import QDesktopServices

    from albuswall.ui.presenter import settings_rows

    qss = tmp_path / "main_window.qss"
    qss.write_text("QWidget {}", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr(settings_rows, "theme_style_sheet", lambda: qss)
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        staticmethod(lambda url: opened.append(url.toLocalFile()) or True))

    assert settings_rows.open_theme_style_sheet() == str(qss)
    assert opened == [str(qss)]


def test_nothing_to_open_stays_silent(monkeypatch) -> None:
    from PySide6.QtGui import QDesktopServices

    from albuswall.ui.presenter import settings_rows

    opened: list[str] = []
    monkeypatch.setattr(settings_rows, "theme_style_sheet", lambda: None)
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        staticmethod(lambda url: opened.append(url.toLocalFile()) or True))

    assert settings_rows.open_theme_style_sheet() == ""
    assert opened == []
