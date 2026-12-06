#
"""把整窗的布局树打出来：控件层级 / 几何 / 尺寸策略 / 边距 / 间距 / 焦点策略。

布局审查用：不看图，直接读「谁占多大、能不能伸缩、边距多少、焦点落在哪」。

跑法::

    QT_QPA_PLATFORM=offscreen .venv/bin/python \
        prototypes/diagnostics/dump_layout.py [page] [宽] [高]

``page`` 可选 ``blank`` / ``album`` / ``source`` / ``detail`` / ``settings``，
默认把每个页面各打一遍。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from PySide6.QtCore import Qt                        # noqa: E402
from PySide6.QtWidgets import (                      # noqa: E402
    QApplication,
    QLayout,
    QSizePolicy,
    QWidget,
)

THEME = REPO / "src" / "albuswall" / "resources" / "themes" / "default" / "main_window.qss"

_POLICY = {
    QSizePolicy.Policy.Fixed: "Fixed",
    QSizePolicy.Policy.Minimum: "Min",
    QSizePolicy.Policy.Maximum: "Max",
    QSizePolicy.Policy.Preferred: "Pref",
    QSizePolicy.Policy.Expanding: "Exp",
    QSizePolicy.Policy.MinimumExpanding: "MinExp",
    QSizePolicy.Policy.Ignored: "Ignore",
}

_FOCUS = {
    Qt.FocusPolicy.NoFocus: "-",
    Qt.FocusPolicy.TabFocus: "Tab",
    Qt.FocusPolicy.ClickFocus: "Click",
    Qt.FocusPolicy.StrongFocus: "Strong",
    Qt.FocusPolicy.WheelFocus: "Wheel",
}


def policy(widget: QWidget) -> str:
    size = widget.sizePolicy()
    return f"{_POLICY.get(size.horizontalPolicy(), '?')}/{_POLICY.get(size.verticalPolicy(), '?')}"


def layout_info(layout: QLayout) -> str:
    margins = layout.contentsMargins()
    parts = [f"sp={layout.spacing()}",
             f"m={margins.left()},{margins.top()},{margins.right()},{margins.bottom()}"]
    return " ".join(parts)


def walk(widget: QWidget, depth: int = 0, max_depth: int = 14) -> None:
    if depth > max_depth:
        print("  " * depth + "…")
        return
    geo = widget.geometry()
    name = widget.objectName() or ""
    cls = type(widget).__name__
    extra = []
    if not widget.isVisible():
        extra.append("hidden")
    if widget.minimumWidth() or widget.minimumHeight():
        extra.append(f"min={widget.minimumWidth()}x{widget.minimumHeight()}")
    if widget.maximumWidth() < 16777215 or widget.maximumHeight() < 16777215:
        extra.append(f"max={widget.maximumWidth()}x{widget.maximumHeight()}")
    layout = widget.layout()
    if isinstance(layout, QLayout):
        extra.append(layout_info(layout))
    print("  " * depth
          + f"{cls}{('#' + name) if name else ''} "
          + f"[{geo.x()},{geo.y()}] {geo.width()}x{geo.height()} "
          + f"{policy(widget)} focus={_FOCUS.get(widget.focusPolicy(), '?')}"
          + (" " + " ".join(extra) if extra else ""))
    for child in widget.findChildren(
            QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
        walk(child, depth + 1, max_depth)


def main() -> int:
    page = sys.argv[1] if len(sys.argv) > 1 else "all"
    width = int(sys.argv[2]) if len(sys.argv) > 2 else 1180
    height = int(sys.argv[3]) if len(sys.argv) > 3 else 800

    app = QApplication([])
    from albuswall.ui.window.window import Window

    window = Window()
    window.resize(width, height)
    window.setStyleSheet(THEME.read_text(encoding="utf-8"))
    window.show()
    app.processEvents()

    pages = {
        "album": window.album,
        "source": window.source,
        "detail": window.detail,
        "settings": window.settings_page,
    }
    targets = pages if page in ("all", "pages") else {page: pages.get(page)}
    for name, widget in targets.items():
        if widget is None:
            print(f"\n### {name}: (没有这个页面)" if page == name else "")
            continue
        if page not in ("all", "pages"):
            if name == "album":
                window.show_album()
            elif name == "source":
                window.show_source()
            elif name == "detail":
                window.overlay.setCurrentWidget(window.detail)
            else:
                window.show_settings()
            app.processEvents()
            app.processEvents()
        print()
        print("=" * 100)
        print(f"### {name}  窗口 {window.width()}x{window.height()}")
        print("=" * 100)
        walk(widget)

    print()
    print("=" * 100)
    print("窗口自身")
    print("=" * 100)
    walk(window, max_depth=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
