# conftest: 委托控件（widgets.delegate）测试共用的夹具。

"""两个夹具，别的都交给用例自己：

``drd``
    惰性 import ``albuswall.ui.widgets.delegate.dual_render_delegate``。
    不在收集期 import 界面包（见 ``tests/test_ui/conftest.py`` 的说明），
    所以测试模块只拿这个夹具，不写模块级 import。

``pixels``
    像素断言的小工具包（``grab`` / ``ink`` / ``diff`` / ``wait``）。这些
    widget 的 bug（光标满屏闪、左上角多出文本、编辑时叠字）都只在**画出来的
    像素**上才看得见，断言"控件状态对不对"抓不到，所以统一用像素统计判定：
    区域里偏离背景主色的像素数 > 0 = 画出了内容；两帧差异 0 = 没在闪。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture(scope="session")
def drd():
    """``dual_render_delegate`` 子包（惰性 import，避免收集期碰界面层）。"""
    from albuswall.ui.widgets.delegate import dual_render_delegate

    return dual_render_delegate


@pytest.fixture(scope="session")
def entry():
    """``dual_render_delegate.__main__``：启动窗口的流程本体，测试直接复用它。"""
    import importlib

    return importlib.import_module(
        "albuswall.ui.widgets.delegate.dual_render_delegate.__main__"
    )


@pytest.fixture
def click(qapp):
    """``click(widget, pos)``：用 ``QTest`` 真发一次左键点击（按下 + 抬起）。

    走 Qt 的完整事件派发，而不是直接调 ``mousePressEvent``。注意点格子时传的
    是 **``view.viewport()``** —— ``QTableView`` 的鼠标事件在 viewport 上，
    发给视图本体是收不到的。
    """

    def _click(widget, pos):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        QTest.mouseClick(
            widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos
        )
        qapp.processEvents()

    return _click


@pytest.fixture
def make_view(qapp, drd, ensure_visible):
    """``make_view(layout, data)``：造一个只有一行、布局指定的已显示视图。

    组件用例大多只关心「这一格里那个控件」，一行一个布局最省事；
    用例结束统一关掉视图，避免编辑器之类的子控件漏到下一个用例。
    """
    from PySide6.QtGui import QStandardItem, QStandardItemModel

    opened = []

    def _make(layout, data, *, size=(800, 220)):
        model = QStandardItemModel()
        item = QStandardItem()
        item.setData(dict(data), drd.DataRole)
        item.setData(tuple(layout), drd.LayoutRole)
        model.appendRow(item)
        view = drd.GridTable()
        view.resize(*size)
        view.setModel(model)
        ensure_visible(view)
        opened.append(view)
        return view, model

    yield _make

    for view in opened:
        view.close()
        view.deleteLater()
    qapp.processEvents()


@pytest.fixture
def spec_rect(drd):
    """``spec_rect(view, index, spec)``：这个子部件在这一格里的像素矩形。"""

    def _rect(view, index, spec):
        delegate = view.render_delegate
        layout = delegate.layout_of(index)
        return delegate.spec_rect(
            view.visualRect(index), spec, delegate.row_units(layout)
        )

    return _rect


@pytest.fixture
def pixels(qapp):
    """像素统计工具：``grab(view)`` / ``ink(image, rect)`` / ``diff(a, b)``。"""

    def grab(view, *, wait_ms: int = 0):
        """抓当前视口；``wait_ms > 0`` 时先跑这么久事件循环。"""
        if wait_ms:
            wait(wait_ms)
        return view.viewport().grab().toImage()

    def wait(ms: int) -> None:
        """跑 ``ms`` 毫秒事件循环（等绘制 / 定时器真的动起来）。"""
        from PySide6.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
        qapp.processEvents()

    def ink(image, rect) -> int:
        """区域里偏离背景主色的像素数（= 有没有画出东西）。"""
        values = [
            image.pixel(x, y)
            for y in range(rect.top(), rect.bottom() + 1)
            for x in range(rect.left(), rect.right() + 1)
        ]
        if not values:
            return 0
        background = max(set(values), key=values.count)
        return len(values) - values.count(background)

    def diff(a, b) -> int:
        """两张同样大小的图有多少像素不同（0 = 逐像素一致）。"""
        return sum(
            1
            for y in range(a.height())
            for x in range(a.width())
            if a.pixel(x, y) != b.pixel(x, y)
        )

    return SimpleNamespace(grab=grab, ink=ink, diff=diff, wait=wait)
