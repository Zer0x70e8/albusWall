#
"""量化「设置页长什么样」：几何 / 字号 / 配色 / 对比度 / 视觉密度。

我的眼睛不可用（当前模型读不了图），所以这里把 PNG 能回答的问题用数字问一遍：
每个控件在屏幕上的位置、文字的实际宽度与槽宽的关系、行高、列宽、文字与底色的
对比度、页面留白与信息密度。

跑法::

    QT_QPA_PLATFORM=offscreen .venv/bin/python \
        prototypes/diagnostics/measure_settings_page.py ./.shots
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from PySide6.QtCore import QEventLoop, QTimer          # noqa: E402
from PySide6.QtGui import QColor, QFontMetrics         # noqa: E402
from PySide6.QtWidgets import QApplication             # noqa: E402

THEME = REPO / "src" / "albuswall" / "resources" / "themes" / "default" / "main_window.qss"


def pump(ms: int = 0) -> None:
    app = QApplication.instance()
    if ms:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
    app.processEvents()


def luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def contrast(fg: QColor, bg: QColor) -> float:
    a, b = luminance(fg), luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def over(fg: QColor, bg: QColor) -> QColor:
    """半透明 fg 叠在不透明 bg 上 → 实色。"""
    alpha = fg.alphaF()
    return QColor(
        round(fg.red() * alpha + bg.red() * (1 - alpha)),
        round(fg.green() * alpha + bg.green() * (1 - alpha)),
        round(fg.blue() * alpha + bg.blue() * (1 - alpha)),
    )


def describe(widget, label: str) -> None:
    if widget is None:
        print(f"  {label:24s} <缺失>")
        return
    geo = widget.geometry()
    font = widget.font()
    metrics = QFontMetrics(font)
    text = ""
    for attr in ("text",):
        getter = getattr(widget, attr, None)
        if callable(getter):
            text = getter()
            break
    print(f"  {label:24s} xy=({geo.x():4d},{geo.y():4d}) {geo.width():4d}x{geo.height():3d} "
          f"font={font.family()} {font.pixelSize()}px w={font.weight()} "
          f"textw={metrics.horizontalAdvance(text) if text else 0}px "
          f"text={text!r}")


def main() -> int:
    app = QApplication([])

    from albuswall.configue.bootstrap import registry_config, setup_config
    from albuswall.core.container import Container
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.window.window import Window

    container = Container()
    registry_config(container)
    setup_config(container)

    window = Window()
    window.resize(1180, 800)
    window.setStyleSheet(THEME.read_text(encoding="utf-8"))
    presenter = SettingsPresenter(container, window=window)
    presenter.reload()
    window.show_settings()
    window.show()
    pump()
    pump(220)

    page = window.settings_page
    view = page.view
    grid = view.list_view
    model = grid.model()

    print("=" * 78)
    print("窗口 / 页面")
    print("=" * 78)
    print(f"  window         {window.width()}x{window.height()}")
    print(f"  settings_page  {page.width()}x{page.height()}  设备像素比={page.devicePixelRatioF()}")
    describe(page.close_button, "关闭按钮")
    print()
    print("页头 / 搜索 / 表格 / 页脚（页面坐标）")
    for name, widget in (
        ("reload_button", view.reload_button),
        ("search_edit", view.search_edit),
        ("list_view", view.list_view),
        ("status_label", view.status_label),
        ("hint_label", view.hint_label),
    ):
        describe(widget, name)

    outer = view.layout()
    print(f"  页面外框 margins={outer.contentsMargins().left()},{outer.contentsMargins().top()},"
          f"{outer.contentsMargins().right()},{outer.contentsMargins().bottom()} spacing={outer.spacing()}")
    print(f"  页面概览（标题栏副标题）: {view.summary_text!r}")
    print(f"  搜索框到表格: {view.list_view.y() - (view.search_edit.y() + view.search_edit.height())}px")
    print(f"  表格到页脚: {view.status_label.y() - (view.list_view.y() + view.list_view.height())}px")

    print()
    print("=" * 78)
    print("表格")
    print("=" * 78)
    vp = grid.viewport()
    print(f"  viewport {vp.width()}x{vp.height()}")
    print(f"  行数 {model.rowCount()}   默认行高 {grid.verticalHeader().defaultSectionSize()}px "
          f" 实际首行高 {grid.rowHeight(0)}px  第2行高 {grid.rowHeight(1)}px")
    print(f"  可见行数 ≈ {vp.height() // max(1, grid.rowHeight(1))}")
    from albuswall.ui.setting.rows import META_COLS, NAME_COLS, VALUE_COLS

    print(f"  列宽 name={round(vp.width() * NAME_COLS / 12)}px "
          f"value={round(vp.width() * VALUE_COLS / 12)}px "
          f"meta={round(vp.width() * META_COLS / 12)}px  "
          f"(栅格 {NAME_COLS}/{VALUE_COLS}/{META_COLS} 之十二)")
    print(f"  垂直滚动条 visible={grid.verticalScrollBar().isVisible()} width="
          f"{grid.verticalScrollBar().width()}px")

    # 名字列的用满率：最长的名字占名字槽多少
    metrics = QFontMetrics(grid.font())
    lengths = [(metrics.horizontalAdvance(entry.name), entry.name)
               for entry in view.entries]
    lengths.sort(reverse=True)
    name_slot = round(vp.width() * NAME_COLS / 12)
    print(f"  名字槽 {name_slot}px；最长名字 {lengths[0][1]!r} 宽 {lengths[0][0]}px "
          f"→ 用掉 {lengths[0][0] / name_slot:.0%}")
    print(f"  名字平均宽 {sum(w for w, _ in lengths) / len(lengths):.0f}px "
          f"→ 平均只占名字槽 "
          f"{(sum(w for w, _ in lengths) / len(lengths)) / name_slot:.0%}")

    # 段标题 / 类型注解
    headers = [e for e in range(model.rowCount()) if model.entry_at(e) is None]
    print(f"  段标题行 {len(headers)} 个（共 {model.rowCount()} 行）")
    sections = {}
    for entry in view.entries:
        sections.setdefault(entry.section, 0)
        sections[entry.section] += 1
    print("  段分布 " + ", ".join(f"{k}:{v}" for k, v in sections.items()))

    print()
    print("=" * 78)
    print("像素取样（离屏 grab 的真图）")
    print("=" * 78)
    shots = Path(sys.argv[1] if len(sys.argv) > 1 else ".shots")
    image = page.grab().toImage()

    def sample(x: int, y: int) -> QColor:
        return image.pixelColor(x, y)

    print(f"  图尺寸 {image.width()}x{image.height()}")
    probes = {
        "页面左上内边(面板)": (24, 12 + 60),
        "页头左侧空白": (30, 40),
        "搜索框内": (vp.mapTo(view, vp.rect().topLeft()).x() - 20 + 60,
                    view.search_edit.mapTo(view, view.search_edit.rect().center()).y()),
        "表格首行中段": (vp.mapTo(view, vp.rect().topLeft()).x() + 500,
                     vp.mapTo(view, vp.rect().topLeft()).y() + 30),
        "页脚区": (30, view.status_label.mapTo(view, view.status_label.rect().center()).y()),
        "面板底部边缘": (24, page.height() - 6),
    }
    for label, (x, y) in probes.items():
        c = sample(int(min(max(x, 0), image.width() - 1)), int(min(max(y, 0), image.height() - 1)))
        print(f"  {label:16s} ({x:4d},{y:4d}) rgba={c.getRgb()}")

    print()
    print("  文字/底色对比度（按主题声明的色值 × 面板渐变估算）")
    panel_top = QColor(128, 128, 128)
    panel_bottom = QColor(160, 160, 160)
    colors = {
        "页头标题": QColor(255, 255, 255, 245),
        "页头概览": QColor(190, 190, 190, 209),
        "页脚状态": QColor(190, 190, 190, 224),
        "页脚提示": QColor(165, 165, 165, 204),
        "行名字(caption)": QColor(178, 178, 178, 235),
        "行值": QColor(238, 238, 238, 242),
        "右侧注解(value)": QColor(150, 150, 150, 205),
        "段标题(group)": QColor(120, 200, 255, 242),
        "脏标记(dirty)": QColor(255, 205, 120, 235),
    }
    for label, color in colors.items():
        for bg_name, bg in (("面板顶", panel_top), ("面板底", panel_bottom)):
            solid = over(color, bg)
            ratio = contrast(solid, bg)
            flag = "AAA" if ratio >= 7 else ("AA" if ratio >= 4.5 else ("AA-large" if ratio >= 3 else "!!低"))
            print(f"  {label:16s} on {bg_name}: {ratio:4.2f}:1  {flag}")

    print()
    print("  选中行（蓝底 rgba(0,122,255,·) 叠面板）上的文字")
    blue = QColor(0, 122, 255, 190)
    for label, color in (("行名字(选中)", QColor(255, 255, 255)),
                         ("行值(选中)", QColor(255, 255, 255)),
                         ("右侧注解(选中)", QColor(255, 255, 255, 235))):
        bg = over(blue, panel_top)
        ratio = contrast(over(color, bg), bg)
        flag = "AAA" if ratio >= 7 else ("AA" if ratio >= 4.5 else ("AA-large" if ratio >= 3 else "!!低"))
        print(f"  {label:16s} on 选中蓝: {ratio:4.2f}:1  {flag}")

    print()
    print("=" * 78)
    print("实际字段抽样（前 12 个可编辑行）")
    print("=" * 78)
    shown = 0
    for row in range(model.rowCount()):
        entry = model.entry_at(row)
        if entry is None:
            continue
        from albuswall.ui.setting.rows import FIELD_META, FIELD_VALUE, SettingForm
        from albuswall.ui.widgets.delegate import DataRole as _DataRole
        index = model.index(row, 0)
        data = index.data(_DataRole) or {}
        form = SettingForm()
        plan = form.plan_of(entry)
        value = data.get(FIELD_VALUE)
        print(f"  {entry.name:34s} kind={plan.kind:10s} ro={plan.read_only!s:5s} "
              f"value={value!r:28.28s} meta={data.get(FIELD_META)!r}")
        shown += 1
        if shown >= 12:
            break

    print()
    print("页面 PNG 尺寸", page.width(), page.height(), "→", shots)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
