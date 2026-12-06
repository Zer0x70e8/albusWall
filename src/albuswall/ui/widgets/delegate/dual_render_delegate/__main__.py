# -*- coding: utf-8 -*-
"""``python -m albuswall.ui.widgets.delegate.dual_render_delegate`` —— 启动演示窗口。

这里只放**启动流程**，不放断言：

:func:`prepare_platform`
    选平台插件：有显示环境就交给 Qt（xcb / wayland），否则退到 ``offscreen``。
:func:`open_window`
    造一份演示数据 + 视图，设好样式与尺寸，``show()`` 出来。
:func:`run`
    ``QApplication`` → 开窗 → ``exec()``（``--auto-close`` 便于冒烟跑）。

断言全在测试里，而且测试是**真的把这个窗口开起来**、再用 ``QTest`` 自动点击来
验证的：见 ``tests/test_ui/widgets/delegate/test_dual_render_window.py``。

    uv run -m albuswall.ui.widgets.delegate.dual_render_delegate
    uv run -m albuswall.ui.widgets.delegate.dual_render_delegate --grid
    uv run -m albuswall.ui.widgets.delegate.dual_render_delegate --rows 20 \
        --auto-close 2
"""

from __future__ import annotations

import argparse
import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .demo import build_demo_model, build_demo_view
from .view import GridTable

#: 默认行数（够滚出几屏，也够看清多种布局轮换）。
DEFAULT_ROWS = 50

#: 没有显示环境时用的平台插件。
OFFSCREEN = "offscreen"


# ------------------------------------------------------------------ 平台 --
def has_display() -> bool:
    """当前环境有没有可用的显示服务。"""
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def prepare_platform() -> str:
    """决定 Qt 平台插件，返回实际使用的名字（用于启动日志）。

    只在**还没有 QApplication** 时调用才有意义 —— 平台插件在第一个
    ``QApplication`` 创建时就定死了。
    """
    if has_display():
        return os.environ.get("QT_QPA_PLATFORM") or "（Qt 默认：xcb / wayland）"
    os.environ["QT_QPA_PLATFORM"] = OFFSCREEN
    return OFFSCREEN


# ------------------------------------------------------------------ 开窗 --
def open_window(*, rows: int = DEFAULT_ROWS, grid: bool = False) -> GridTable:
    """造演示视图并 ``show()`` 出来，返回它（调用方负责留着引用）。

    需要已有 ``QApplication``；平台插件由 :func:`prepare_platform` 决定。
    """
    # 演示页顺手给"空地"那一行摆上真控件：两种玩法（委托画 / 视图摆）都在
    view = build_demo_view(build_demo_model(rows), fill_slots=True)
    if grid:
        view.set_show_grid(True)
    view.show()
    return view


# ------------------------------------------------------------------ 入口 --
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dual_render_delegate",
        description="12 栅格离屏渲染表格演示：启动窗口（无显示环境自动退回 offscreen）。",
    )
    parser.add_argument(
        "--rows", dest="rows", type=int, metavar="N", default=DEFAULT_ROWS,
        help=f"演示数据的行数（默认 {DEFAULT_ROWS}）",
    )
    parser.add_argument(
        "--grid", dest="grid", action="store_true",
        help="打开栅格线调试层，便于核对每个子部件占了哪些格",
    )
    parser.add_argument(
        "--auto-close", dest="auto_close", type=float, metavar="SEC", default=None,
        help="窗口显示 SEC 秒后自动退出，便于无头冒烟跑",
    )
    return parser


def run(argv: list[str] | None = None) -> int:
    """选平台 → 建 QApplication（若还没有）→ 开窗 → 跑事件循环。"""
    args = build_parser().parse_args(argv)
    app = QApplication.instance()
    if app is None:
        print(f"平台：{prepare_platform()}")
        app = QApplication(sys.argv[:1])

    view = open_window(rows=args.rows, grid=args.grid)
    if args.auto_close is not None:
        QTimer.singleShot(int(args.auto_close * 1000), app.quit)
    try:
        return app.exec()
    finally:
        view.close()


def main(argv: list[str] | None = None) -> int:
    """``python -m albuswall.ui.widgets.delegate.dual_render_delegate`` 的实现。"""
    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
