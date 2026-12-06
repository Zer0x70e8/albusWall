"""设置页绘制诊断：把"选中之后内容被盖掉"这件事拆成可读的数字。

跑法::

    QT_QPA_PLATFORM=offscreen python prototypes/diagnostics/trace_settings_paint.py

    # 用你自己的主题（最贴近现场）
    python prototypes/diagnostics/trace_settings_paint.py \\
        --theme ~/.config/albuswall/themes/<主题>/main_window.qss

    # 顺便把现场存成图片
    python prototypes/diagnostics/trace_settings_paint.py --shots ./.render_shots

它在**真窗口**里跑（``Window()`` + 浮层 + 主题挂在窗口上），数据用假的设置项灌进去，
然后把三组数字打出来：

1. 每一行在真实视口里的底色与"墨量"（= 有多少内容像素）；
2. 同一行**重放**到离屏 QImage 上，每走一步量一次墨量（委托自己画出来多少）；
3. 真实绘制里盖的彩色标记抓图后还在不在（是谁盖的）。

怎么读
======

* **``component`` 日志里 ``单独渲染的墨=0``** → 控件此刻自己就画不出东西（状态坏了）；
* **视口墨量少，但 ``单独渲染的墨 > 0``** → 画被吞了（painter / 目标 surface）；
* **视口墨量少、重放墨量也少** → 委托内部就没画出来（组件状态 / 调色板问题）；
* **重放墨量正常、视口墨量少** → 委托之外有人在上面又画了一层（页面 / 浮层 /
  Qt 给 item 画的背景）—— 看第 3 组的标记，哪一步的标记没了就是它；
* **两边都正常** → 这台机器上没复现，把 ``--theme`` 换成现场那个主题再跑。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:              # 未安装时也能直接跑
    sys.path.insert(0, str(SRC_ROOT))

DEFAULT_THEME = (
    SRC_ROOT / "albuswall" / "resources" / "themes" / "default" / "main_window.qss"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trace_settings_paint",
        description="设置页绘制的现场诊断（真窗口 + 假数据 + 逐行墨量）",
    )
    parser.add_argument("--theme", default=str(DEFAULT_THEME),
                        help=f"主题 QSS（默认 {DEFAULT_THEME.name}）")
    parser.add_argument("--shots", default="", metavar="DIR",
                        help="把每个状态的视口存成 PNG（目录不存在会建）")
    parser.add_argument("--rows", default="", metavar="A,B,C",
                        help="只测这些行号（默认全部）")
    parser.add_argument("--offscreen", action="store_true",
                        help="强制离屏跑（没有显示器 / CI 用）")
    return parser


def sample_entries():
    """一小组能代表各种类型的设置项。"""
    from albuswall.ui.setting.entries import SettingEntry

    return [
        SettingEntry("ui.theme", "ui", "theme", "default", type_name="str",
                     file="config.ini", loaded=True),
        SettingEntry("ui.language", "ui", "language", "zh_CN", type_name="str",
                     file="config.ini", loaded=True),
        SettingEntry("ui.compact_mode", "ui", "compact_mode", True,
                     type_name="bool", file="config.ini", loaded=True),
        SettingEntry("viewer.zoom_step", "viewer", "zoom_step", 2,
                     type_name="int", file="config.ini", loaded=True),
        SettingEntry("path.theme", "path", "theme",
                     "/home/user/.config/albuswall/themes", type_name="Path",
                     file="config.ini", loaded=True),
        SettingEntry("log.level", "log", "level", "DEBUG", type_name="str",
                     file="config.ini", loaded=True),
        SettingEntry("thumbnail.size", "thumbnail", "size", 256,
                     type_name="int", file="config.ini", loaded=True),
        SettingEntry("task.workers", "task", "workers", 4, type_name="int",
                     file="config.ini", loaded=True),
    ]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.offscreen:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ.setdefault("ALBUSWALL_TRACE_SETTINGS_PAINT", "1")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # 探针的逐笔绘制记录是 DEBUG 级：脚本里放开，方便直接对照。
    logging.getLogger("albuswall.ui.setting._paint_trace").setLevel(logging.DEBUG)

    from PySide6.QtWidgets import QApplication

    from albuswall.ui.setting import _paint_trace
    from albuswall.ui.window.window import Window

    app = QApplication(sys.argv[:1])
    _paint_trace.install()

    theme_path = Path(args.theme).expanduser()
    window = Window()
    window.resize(1100, 760)
    if theme_path.is_file():
        window.setStyleSheet(theme_path.read_text(encoding="utf-8"))
        print(f"# 主题：{theme_path}")
    else:
        print(f"# 主题文件不存在，跳过：{theme_path}")

    window.show_settings()
    view = window.settings_page.view
    view.set_entries(sample_entries())
    window.show()
    app.processEvents()
    app.processEvents()

    print(f"# 平台：{os.environ.get('QT_QPA_PLATFORM', '(默认)')}  "
          f"视图：{type(view).__name__}  委托：{type(view.delegate).__name__}")
    print(f"# 视口：{view.list_view.viewport().width()}x"
          f"{view.list_view.viewport().height()}  "
          f"DPR={view.list_view.viewport().devicePixelRatioF()}")

    rows = tuple(int(part) for part in args.rows.split(",") if part.strip())

    def dump(name: str) -> None:
        if not args.shots:
            return
        directory = Path(args.shots).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"settings-{name}.png"
        view.list_view.viewport().grab().save(str(path))
        print(f"# 截图：{path}")

    view.list_view.clearSelection()
    app.processEvents()
    print("\n### 1. 未选中")
    print(_paint_trace.report(view, rows).text())
    dump("plain")

    first = 1 if len(view.entries) > 1 else 0
    view.list_view.setCurrentIndex(view.list_view.model().index(first, 0))
    view.list_view.selectRow(first)
    app.processEvents()
    app.processEvents()
    print("\n### 2. 选中第 %d 行" % first)
    print(_paint_trace.report(view, rows or (first,)).text())
    dump("selected")

    view.list_view.clearSelection()
    app.processEvents()
    hover = 2 if len(view.entries) > 2 else first
    rect = view.list_view.visualRect(view.list_view.model().index(hover, 0))
    from PySide6.QtTest import QTest

    QTest.mouseMove(view.list_view.viewport(), rect.center())
    app.processEvents()
    print("\n### 3. 悬停第 %d 行" % hover)
    print(_paint_trace.report(view, (hover,)).text())
    dump("hovered")

    print("\n# 完成。把上面的输出（尤其「重放对照」与「标记」两段）发出来即可定位。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
