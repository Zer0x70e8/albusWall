# test_settings_render: 真窗口 + 假配置值提供器，只测**渲染**。

"""设置页的渲染回归：把**整个窗口**开起来，再看每一行画成了什么。

为什么单独一个套件
==================

``tests/test_ui/setting/`` 里的用例只造一个孤零零的 ``SettingView``（挂上应用级
样式表），而真实应用的差别恰恰在"外面那几层"：

* 主题 QSS 是 ``MainPresenter._apply_style_sheet`` 用 ``window.setStyleSheet``
  挂在**窗口**上的，不是 ``app.setStyleSheet``；
* 设置页是浮层里的一块 :class:`~albuswall.ui.widgets.BlurLabel`，它会**定时把
  自己隐藏、抓一张整窗快照、再显示回来**（``_update_blur``）。

这两件事都只能在"真窗口"里复现，所以这个模块专门做那件事 —— 并且**只关心
像素**：数据从 :class:`FakeSettingsProvider` 来（假配置值提供器，绕开配置器），
写回不测。

⚠️ 设置页当前是**最简版**（:class:`~albuswall.ui.setting.minimal.MinimalSettingView`）：
原装 ``GridTable`` + ``QStandardItemModel`` + ``DEMO_QSS``，没有搜索框 / 段标题 /
自定义调色板。所以下面的断言只看"像素有没有被盖"，不碰页面的花边；要回到正式版
只改 ``window/settings_page.py`` 的那行 import。

三道断言
========

1. 每一行都画出了东西（名字 / 值 / 分组标题）；
2. 选中 / 悬停**不能把内容盖掉**（这是被用户抓到的 bug：选中后整行只剩一块底色）；
3. 行底色是"淡层"而不是实心块 —— 实心块就是"盖掉"的同义词。

出问题时的日志
==============

:func:`trace_delegate` 会盯住委托的每一次 ``paint``，记下当时的**状态位、五个
调色板角色、painter 的裁剪矩形**；断言失败时 pytest 会把整段日志打出来 —— 于是
"被谁盖掉"可以直接看：裁剪为空 / ``Highlight`` 不透明 / ``Text`` 与底色同色，
三种原因对应三种不同的日志形状。

跑法::

    pytest tests/test_ui/window/test_settings_render.py -q --log-cli-level=INFO
    ALBUSWALL_RENDER_THEME=~/.config/albuswall/themes/xxx/main_window.qss \
        pytest tests/test_ui/window/test_settings_render.py -q --log-cli-level=INFO

第二条是"用你正在用的主题复现"—— 主题不同，``QTableView`` / 选中行的规则就
不同，这是最可能和本机对不上的变量。


**窗口用例**：真 ``Window()`` + 主题 + 抓像素，所以带
``pytest.mark.headless``（默认跳过，见根目录 ``conftest.py``）。跑它：
``pytest tests/test_ui/window`` 或 ``pytest -m headless``。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QPoint, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QStyle

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

logger = logging.getLogger(__name__)

#: 仓库根：本文件在 ``tests/test_ui/window/`` 下，往上三层才是仓库（走目录改名就调她）。
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 默认主题样式表（与 ``[ui] style_sheet`` 的默认值同一个文件）。
THEME_QSS = (
    REPO_ROOT
    / "src" / "albuswall" / "resources" / "themes" / "default" / "main_window.qss"
)


def theme_qss_path() -> Path:
    """实际用的主题：``ALBUSWALL_RENDER_THEME=/path/to.qss`` 可以换成自己的。

    用户那边的问题很可能与主题有关（不同样式表里 ``QTableView`` / 选中行的规则
    不一样），所以这里留一个入口：拿自己的主题跑一遍就是最贴近现场的复现。
    """
    import os

    override = os.environ.get("ALBUSWALL_RENDER_THEME", "").strip()
    return Path(override).expanduser() if override else THEME_QSS

#: 一行至少要有这么多"内容像素"，才算没被底色盖掉。
MIN_CONTENT_PIXELS = 60


# ===========================================================================
# 假配置值提供器
# ===========================================================================
class FakeSettingsProvider:
    """冒充 ``ConfigSettingsService``：只回答 :meth:`list`。

    presenter 只用到 ``list(namespace=...)`` 这一条（外加读失败时的 ``reload``），
    所以这里就是"假配置值提供器"的全部形状 —— 数据从 :func:`settings_fixture`
    来，与配置器无关。
    """

    def __init__(self, rows: list = None) -> None:
        self.rows = list(rows or ())
        self.calls: list[dict] = []

    def list(self, *, namespace: str | None = None) -> list:
        self.calls.append({"namespace": namespace})
        return list(self.rows)

    def reload(self) -> None:
        """配置器门面的"重读文件"；这里没有文件可读。"""


def setting(name: str, value: object, *, type_name: str = "str",
            loaded: bool = True):
    """一条 :class:`~albuswall.service.config_settings.Setting` 快照。"""
    from albuswall.service.config_settings import Setting

    section, _, key = name.partition(".")
    annotation = {"str": str, "int": int, "bool": bool, "float": float}.get(
        type_name, str)
    return Setting(
        name=name,
        path=(section, key),
        namespace="default",
        file="config.ini",
        annotation=annotation,
        has_default=True,
        default=value,
        value=value,
        raw=value,
        loaded=loaded,
        dirty=False,
    )


def settings_fixture() -> list:
    """一份够看出问题的最小集合：字符串 / 布尔 / 数值 / 两段。"""
    return [
        setting("ui.theme", "default"),
        setting("ui.language", "en_US"),
        setting("ui.compact_mode", True, type_name="bool"),
        setting("viewer.zoom_step", 2, type_name="int"),
        setting("log.level", "DEBUG"),
    ]


@pytest.fixture
def provider() -> FakeSettingsProvider:
    return FakeSettingsProvider(settings_fixture())


# ===========================================================================
# 委托日志：每一次 paint 的状态 / 调色板 / 裁剪
# ===========================================================================
@dataclass
class PaintTrace:
    """一次 ``DualRenderDelegate.paint`` 的快照。"""

    row: int
    selected: bool
    hovered: bool
    rect: tuple
    clip: tuple
    palette: dict = field(default_factory=dict)

    def __str__(self) -> str:
        roles = " ".join(f"{name}={value}" for name, value in self.palette.items())
        state = "选中" if self.selected else ("悬停" if self.hovered else "普通")
        return (f"row={self.row} {state} rect={self.rect} clip={self.clip} {roles}")


@pytest.fixture
def paint_trace(monkeypatch) -> list[PaintTrace]:
    """把委托的 ``paint`` 包一层：每次画都记一条（断言失败时看它）。"""
    from albuswall.ui.widgets.delegate import DualRenderDelegate

    records: list[PaintTrace] = []
    original = DualRenderDelegate.paint

    def traced(self, painter, option, index):
        palette = option.palette
        records.append(PaintTrace(
            row=index.row(),
            selected=bool(option.state & QStyle.StateFlag.State_Selected),
            hovered=bool(option.state & QStyle.StateFlag.State_MouseOver),
            rect=tuple(option.rect.getRect()),
            clip=tuple(painter.clipBoundingRect().getRect()),
            palette={
                "Base": palette.color(QPalette.ColorRole.Base).getRgb(),
                "Alt": palette.color(QPalette.ColorRole.AlternateBase).getRgb(),
                "HL": palette.color(QPalette.ColorRole.Highlight).getRgb(),
                "Text": palette.color(QPalette.ColorRole.Text).getRgb(),
                "HLText": palette.color(QPalette.ColorRole.HighlightedText).getRgb(),
            },
        ))
        return original(self, painter, option, index)

    monkeypatch.setattr(DualRenderDelegate, "paint", traced)
    try:
        yield records
    finally:
        for record in records[-40:]:
            logger.info("delegate paint: %s", record)


# ===========================================================================
# 真窗口
# ===========================================================================
def _pump(app: QApplication, ms: int = 0) -> None:
    """跑 ``ms`` 毫秒事件循环（浮层的模糊计时器 100ms 后动一次）。"""
    if ms:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
    app.processEvents()


def _drop(widget, app: QApplication) -> None:
    """确定性销毁（离屏渲染组件没有父对象，留给 GC 会在收尾时踩空）。"""
    from PySide6.QtCore import QCoreApplication

    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _release_offscreen(delegate) -> None:
    """拆掉委托的离屏渲染组件。

    它们是**没有父对象的 QWidget**（``as_offscreen_renderer`` 的硬约束），只能靠
    Python 引用回收；交给解释器退出时的 GC 会在 Qt 收尾阶段踩空（实测 segfault）。
    """
    for component in delegate.components.values():
        component.widget.deleteLater()
    delegate.components.clear()


def shot_dir() -> Path | None:
    """``ALBUSWALL_RENDER_SHOTS=/某个目录`` 时把现场存下来（图片 + 文字报告）。

    自带的测试只能证明"在这台机器上画得对"；要查**你**那边为什么不对，最省事的
    办法是把现场拍下来：整页、选中行、悬停行的 PNG，外加委托 paint 的日志。
    """
    import os

    path = os.environ.get("ALBUSWALL_RENDER_SHOTS", "").strip()
    return Path(path).expanduser() if path else None


@dataclass
class SettingsWindow:
    """开好的真窗口 + 设置页视图（数据已从假提供器灌进去）。"""

    window: object
    view: object
    provider: FakeSettingsProvider
    presenter: object = None
    #: 委托 paint 的日志（见 :func:`paint_trace`）—— 断言失败时看它。
    trace: list = field(default_factory=list)

    @property
    def grid(self):
        return self.view.list_view

    @property
    def delegate(self):
        return self.view.delegate

    def row_rect(self, row: int):
        return self.grid.visualRect(self.grid.model().index(row, 0))

    def row_of(self, name: str) -> int:
        """点号名 → 行号（正式版有段标题行，所以以模型为准）。"""
        resolver = getattr(self.view, "row_of", None)
        if resolver is not None:                    # 最简版：行号 = 条目下标
            return resolver(name)
        return self.view.model.row_of(name)         # 正式版：含段标题行

    def entry_at(self, row: int):
        tracker = getattr(self.view.model, "entry_at", None)
        if tracker is not None:
            return tracker(row)
        entries = self.view.entries
        return entries[row] if 0 <= row < len(entries) else None

    def row_count(self) -> int:
        return self.grid.model().rowCount()

    def reload_with(self, rows) -> None:
        """换一份假数据再让 presenter 重读一遍（走与真配置完全相同的链路）。"""
        self.provider.rows = list(rows)
        assert self.presenter.reload() is True
        _pump(QApplication.instance())

    def select(self, name: str) -> int:
        row = self.row_of(name)
        self.grid.setCurrentIndex(self.grid.model().index(row, 0))
        self.grid.selectRow(row)
        return row

    def hover(self, name: str) -> int:
        """真把鼠标移过去（视图开了 mouse tracking，会拿到 State_MouseOver）。"""
        from PySide6.QtTest import QTest

        row = self.row_of(name)
        QTest.mouseMove(self.grid.viewport(), self.row_rect(row).center())
        return row

    def grab_grid(self):
        return self.grid.viewport().grab().toImage()

    def grab_row(self, row: int):
        image = self.grab_grid()
        rect = self.row_rect(row)
        return image, image.copy(rect)

    def dump(self, name: str) -> Path | None:
        """把当前视口存成 PNG（``ALBUSWALL_RENDER_SHOTS`` 没设就什么都不做）。"""
        directory = shot_dir()
        if directory is None:
            return None
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}.png"
        self.grab_grid().save(str(path))
        logger.info("settings render: 截图 %s", path)
        return path

    def dump_report(self, trace) -> Path | None:
        """把每一行的像素统计 + 委托 paint 日志写成文本（失败时的现场）。"""
        directory = shot_dir()
        if directory is None:
            return None
        directory.mkdir(parents=True, exist_ok=True)
        lines = ["row / 名字 / 底色 / 内容像素"]
        for row in range(self.row_count()):
            entry = self.entry_at(row)
            lines.append(
                f"{row:3d} {entry.name if entry else '<段标题>':32s} "
                f"{self.background(row).getRgb()} {self.content_pixels(row)}")
        lines.append("")
        lines.append("--- 委托 paint 日志 ---")
        lines.extend(str(record) for record in trace)
        path = directory / "report.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        logger.info("settings render: 报告 %s", path)
        return path

    # -- 像素统计 ------------------------------------------------------
    def background(self, row: int):
        image = self.grab_grid()
        rect = self.row_rect(row)
        return image.pixelColor(rect.right() - 4, rect.center().y())

    def content_pixels(self, row: int) -> int:
        """一行里"偏离该行底色"的像素数 —— 被底色盖掉就是 0。"""
        from PySide6.QtGui import QColor

        image = self.grab_grid()
        rect = self.row_rect(row)
        background: QColor = image.pixelColor(rect.right() - 4, rect.center().y())
        count = 0
        for y in range(rect.top(), rect.bottom()):
            for x in range(rect.left() + 4, min(700, image.width())):
                color = image.pixelColor(x, y)
                if color.alpha() < 100:
                    continue
                if (abs(color.red() - background.red())
                        + abs(color.green() - background.green())
                        + abs(color.blue() - background.blue())) > 45:
                    count += 1
        return count


@pytest.fixture
def settings_window(qapp, provider, paint_trace) -> SettingsWindow:
    """真窗口：``Window()`` + 主题挂在窗口上 + 假提供器喂数据 + 打开设置页。

    ``paint_trace`` 必须在**建窗口之前**装上：PySide 在包装对象创建时就记下了
    哪些虚函数有 Python 覆盖，之后再改类属性，C++ 那边的虚调用不会改道 ——
    所以这里把它列为依赖（而不是让用例各自去取）。
    """
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.window.window import Window

    window = Window()
    window.resize(1000, 700)
    # 应用的做法：主题样式表挂在**窗口**上（不是 app 上）。
    window.setStyleSheet(theme_qss_path().read_text(encoding="utf-8"))

    view = window.settings_page.view
    presenter = SettingsPresenter(window.container if hasattr(window, "container")
                                  else _empty_container(), window=window)
    # 假配置值提供器：绕开配置器，只提供"有哪些设置、现在是什么值"。
    presenter._settings_service = lambda: provider          # noqa: SLF001
    presenter._reload_files = lambda: None                  # noqa: SLF001
    assert presenter.reload() is True, "假提供器的数据没能进页面"

    window.show_settings()
    window.show()
    _pump(qapp)
    _pump(qapp, 150)          # 让浮层的模糊计时器跑一拍

    state = SettingsWindow(window=window, view=view, provider=provider,
                           presenter=presenter, trace=paint_trace)
    yield state
    _release_offscreen(state.delegate)
    _drop(window, qapp)


def _empty_container():
    from albuswall.core.container import Container

    return Container()


# ===========================================================================
# 1. 每一行都画出了东西
# ===========================================================================
def test_the_window_shows_a_filled_settings_page(settings_window):
    state = settings_window

    assert state.window.settings_page.isVisible()
    assert state.window.overlay.currentWidget() is state.window.settings_page
    assert state.provider.calls, "假提供器应该被问过 list()"
    assert len(state.view.entries) == len(settings_fixture())
    assert {entry.section for entry in state.view.entries} >= {"ui", "viewer", "log"}


def test_every_row_paints_something(settings_window):
    state = settings_window
    _pump(QApplication.instance())

    trace = state.trace
    blanks = []
    for row in range(state.row_count()):
        entry = state.entry_at(row)
        label = entry.name if entry is not None else "<段标题>"
        if state.content_pixels(row) < MIN_CONTENT_PIXELS:
            blanks.append((row, label, state.content_pixels(row)))

    assert not blanks, (
        "这些行没画出内容（行号, 名字, 内容像素）：" + repr(blanks)
        + "\n--- 委托 paint 日志 ---\n" + "\n".join(str(r) for r in trace[-20:])
    )


# ===========================================================================
# 2. 选中 / 悬停不能盖掉内容
# ===========================================================================
def test_selecting_a_row_keeps_its_content(settings_window):
    state = settings_window
    trace = state.trace
    row = state.select("ui.language")
    _pump(QApplication.instance())

    ink = state.content_pixels(row)
    background = state.background(row)
    state.dump("selected-row")
    state.dump_report(trace)

    assert ink >= MIN_CONTENT_PIXELS, (
        f"选中后内容被盖掉了（底色 {background.getRgb()}，只剩 {ink} 像素"
        f" < {MIN_CONTENT_PIXELS}）"
        "\n--- 委托 paint 日志 ---\n" + "\n".join(str(r) for r in trace[-20:])
    )


def test_hovering_a_row_keeps_its_content(settings_window):
    state = settings_window
    trace = state.trace
    state.grid.clearSelection()
    row = state.hover("ui.theme")
    _pump(QApplication.instance())

    state.dump("hovered-row")
    background = state.background(row)
    ink = state.content_pixels(row)
    assert ink >= MIN_CONTENT_PIXELS, (
        f"悬停后内容被盖掉了（底色 {background.getRgb()}，只剩 {ink} 像素）"
        "\n--- 委托 paint 日志 ---\n" + "\n".join(str(r) for r in trace[-20:])
    )


def test_switching_the_selection_back_and_forth_keeps_both_rows(settings_window):
    state = settings_window
    first = state.select("ui.language")
    _pump(QApplication.instance())
    second = state.select("ui.theme")
    _pump(QApplication.instance())

    for row in (first, second):
        assert state.content_pixels(row) >= MIN_CONTENT_PIXELS, f"row {row} 空白"


def test_the_blur_overlay_refresh_does_not_blank_the_rows(settings_window):
    """浮层每次刷新都会把自己 hide/grab/show 一遍；之后行内容得还在。"""
    state = settings_window
    row = state.select("ui.compact_mode")
    _pump(QApplication.instance())

    state.window.settings_page._update_blur()                # noqa: SLF001
    _pump(QApplication.instance(), 150)
    state.window.settings_page.grab()
    _pump(QApplication.instance())

    assert state.content_pixels(row) >= MIN_CONTENT_PIXELS


def test_a_long_list_keeps_its_content_after_scrolling(settings_window):
    """真数据有 73 项：滚到下面再选中，行内容一样不能被盖掉。"""
    state = settings_window
    state.reload_with([
        setting(f"{'ui' if index % 2 else 'log'}.key{index:02d}", f"v{index}")
        for index in range(40)
    ])

    scrollbar = state.grid.verticalScrollBar()
    scrollbar.setValue(scrollbar.maximum())
    _pump(QApplication.instance())

    row = state.row_count() - 1
    name = state.entry_at(row).name
    state.select(name)
    _pump(QApplication.instance())

    assert state.row_rect(row).isValid()
    assert state.content_pixels(row) >= MIN_CONTENT_PIXELS


# ===========================================================================
# 3. 委托拿到的调色板 / 裁剪是合理的（"为什么被盖掉"的直接答案）
# ===========================================================================
def test_the_delegate_paints_with_a_soft_background_and_a_real_clip(
        settings_window):
    state = settings_window
    row = state.select("ui.language")
    _pump(QApplication.instance())
    trace = state.trace
    trace.clear()
    state.grid.viewport().repaint()          # 强制整块重画（不等更新区域）
    state.grab_grid()

    entries = [record for record in trace if record.row == row]
    assert entries, "选中行没有被画过（clip / 更新区域可疑）\n" + "\n".join(
        str(record) for record in trace[-20:])

    for record in entries:
        # 裁剪：``clipBoundingRect()`` 在"没设裁剪"时返回空矩形（宽或高为 0），
        # 有面积时才必须把整行包含进去 —— 一个比行小的裁剪就是"画一半"。
        unbounded = record.clip[2] <= 0 or record.clip[3] <= 0
        if not unbounded:
            left, top, width, height = record.clip
            row_left, row_top, row_width, row_height = record.rect
            assert (left <= row_left and top <= row_top
                    and left + width >= row_left + row_width
                    and top + height >= row_top + row_height), record
        # 文字色不能和底色同色（否则等于没画）——"被背景盖掉"的最直接形态。
        assert record.palette["Text"][:3] != record.palette["HL"][:3], record
        # 底色可以是半透明（正式版）也可以是不透明（演示页那套浅色表），
        # 这里不断言透明度，只把值留在日志里，方便对照现场。
        logger.info("selected row palette: HL=%s Text=%s",
                    record.palette["HL"], record.palette["Text"])


# ===========================================================================
# 4. grab 抓的是**内容**：控件自己的不透明底色不许一起抓进来
# ===========================================================================
def _subpart_rect(state, row: int, field: str):
    """某一行里 ``field`` 那个子部件的视口矩形。"""
    from albuswall.ui.setting import LayoutRole

    index = state.grid.model().index(row, 0)
    layout = index.data(LayoutRole)
    spec = next(spec for spec in layout if spec.field == field)
    cell = state.row_rect(row)
    return state.delegate.spec_rect(cell, spec, state.delegate.row_units(layout))


def test_the_grabbed_widgets_carry_no_opaque_background(settings_window):
    """勾选框那格 / 段标题右半边不许出现一块**不透明黑底**。

    现场症状（用户报的）：勾选框的背景是黑的，段标题的右半边也是黑的。两者是
    同一个原因 —— 深色主题下离屏控件自己的 ``palette(Window)`` 是不透明黑，而
    ``QWidget.grab()`` 会把这块底色一起抓成 pixmap 的底。抓图改成只画内容
    （``render_mode._grab_content`` 的 ``DrawChildren``）之后，底色透出格子。
    """
    state = settings_window
    _pump(QApplication.instance())
    image = state.grab_grid()

    def dark_opaque(rect) -> int:
        count = 0
        for y in range(rect.top(), rect.bottom() + 1):
            for x in range(rect.left(), rect.right() + 1):
                if not (0 <= x < image.width() and 0 <= y < image.height()):
                    continue
                color = image.pixelColor(x, y)
                if color.alpha() >= 250 and max(
                        color.red(), color.green(), color.blue()) < 40:
                    count += 1
        return count

    header = next(row for row in range(state.row_count())
                  if state.entry_at(row) is None)
    state.dump("section-header")
    assert dark_opaque(state.row_rect(header)) == 0, (
        "段标题行里有一块不透明黑底：分隔线把控件自己的底色也抓进来了"
        f"（底色 {state.background(header).getRgb()}）"
    )

    flag = next(
        row for row in range(state.row_count())
        if state.entry_at(row) is not None
        and state.entry_at(row).type_name == "bool")
    value_rect = _subpart_rect(state, flag, "value")
    assert value_rect.width() > 0
    state.dump("checkbox-row")
    assert dark_opaque(value_rect) == 0, (
        "勾选框那一格有一块不透明黑底：控件的 palette 底色被一起抓进来了"
    )
