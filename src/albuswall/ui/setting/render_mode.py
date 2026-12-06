#
"""设置页的**三种渲染实现**，用环境变量 ``ALBUSWALL_SETTINGS_RENDER`` 切换。

为什么要有这个开关
==================

``dual_render_delegate`` 的渲染路径是「离屏控件 + ``QWidget::render()` 画进别人的
painter」。在**某些 Qt / 平台组合**上这条路会**一笔都不落**：委托照常被调用、
日志里每行每格都有正确文本与矩形，但屏幕上什么都没有 —— 而点开编辑后出现的
**真编辑器**（视图的子控件）却正常。也就是说：坏的只有 ``render()`` 往别人
painter 里画这一步。

于是这里提供三条路，用 ``ALBUSWALL_SETTINGS_RENDER`` 选：

======================  ==============================================
值                      说明
======================  ==============================================
``grab``（**默认**）     离屏控件先抓成 pixmap 再 ``drawPixmap``（按内容缓存）。
                        这是现场验证过的**能显示**的那条路；抓的是**内容**
                        （透明底，见 :func:`_grab_content`）—— 用
                        ``QWidget.grab()`` 会把控件自己的不透明底色一起抓进来
                        （勾选框 / 段标题的黑底就是这么来的）
``offscreen``           原装：离屏控件 + ``render()``。快，但在部分 Qt / 平台上
                        一个像素都不落（就是它害的）
``native``              每行塞**真子控件**（``setIndexWidget``）：布局、绘制、
                        滚动全交给 Qt —— 和"编辑器能正常显示"是同一套机制，
                        兼容性最好
======================  ==============================================

``native`` 是给"离屏渲染画不出来"的环境准备的兜底：73 行 × 2 个控件，Qt 自己
画，滚动时也只重画可见行。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap, QRegion
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QWidget

__all__ = ["MODES", "current_mode", "install_grab_painter", "make_row_widget"]

#: 可选的渲染方式。
MODES: tuple[str, ...] = ("offscreen", "grab", "native")

#: 默认走 ``grab``：实测 ``render()`` 在用户的 Qt / 平台上不落笔，``grab()`` 正常。
DEFAULT_MODE = "grab"

_ENV = "ALBUSWALL_SETTINGS_RENDER"


def current_mode() -> str:
    """当前选的渲染方式（不认识的值按默认 ``grab`` 处理）。"""
    value = os.environ.get(_ENV, DEFAULT_MODE).strip().lower()
    return value if value in MODES else DEFAULT_MODE


# ===========================================================================
# grab：离屏控件先抓成 pixmap，再 drawPixmap
# ===========================================================================
def _grab_content(widget: QWidget) -> QPixmap:
    """把离屏控件的**内容**抓成一张透明底的 pixmap（不带它自己的窗口底色）。

    为什么不用 ``QWidget.grab()``：那条路按 ``RenderFlag.DrawWindowBackground``
    画，控件自己的 ``palette(Window)`` / ``palette(Base)`` 会被整块铺上去。离屏
    控件的调色板**不一定是透明的** —— 勾选框、段标题那条分隔线就没有被
    ``components._bare_background`` 调成透明，它们在深色主题下的底色是不透明
    黑。于是屏幕上多出一块黑方块（勾选框）和半行黑底（段标题右边那半行）。

    这里走**同一条** ``render()`` 路径，只把 ``DrawWindowBackground`` 去掉：
    文字 / 指示器 / 子控件照旧，底色留透明 —— 格子的行底色（普通 / 悬停 / 选中）
    照常透出来。这也正好和 ``OffscreenComponent.paint`` 那条路一致（它本来用的
    就是 ``DrawChildren``），所以在两种渲染方式之间换不会看出差别。

    ⚠️ 不要再退回 ``grab()`` 图省事：``grab()`` 的底色是**不透明**的，画进格子
    就是"一块色砖"，而这块色砖的几何**恰好**是子部件的矩形 —— 错位不算，但
    视觉上和委托铺的行底色是两笔，选中行会被叠成两层蓝。
    """
    dpr = widget.devicePixelRatioF()
    size = widget.size()
    pixmap = QPixmap(max(1, round(size.width() * dpr)),
                     max(1, round(size.height() * dpr)))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        widget.render(painter, QPoint(0, 0), QRegion(),
                      QWidget.RenderFlag.DrawChildren)
    finally:
        painter.end()
    return pixmap


def _grab_paint(component, painter, rect) -> None:
    """把组件画成一张 pixmap 再贴上去（内容没变就复用缓存）。"""
    key = getattr(component, "_grab_key", None)
    if key is None or getattr(component, "_grab_cached_key", None) != key:
        widget = component.widget
        widget.ensurePolished()
        component._grab_pixmap = _grab_content(widget)
        component._grab_cached_key = key
    painter.drawPixmap(rect.topLeft(), component._grab_pixmap)


def install_grab_painter(delegate=None) -> None:
    """把绘制换成"先抓成 pixmap 再 ``drawPixmap``"（见 :func:`_grab_content`）。

    ``delegate=None`` 时**类级**安装（全进程生效）；传一个委托则只改它的组件
    （推荐：不会影响进程里别的表格，例如 delegate 自己的演示页与测试）。

    为什么需要它：``QWidget::render(painter, …)`` 在部分 Qt / 平台上对离屏控件
    **一个像素都不落**（委托照常被调用、日志一切正常、屏幕空白），而真子控件
    （点开编辑后的编辑器）却正常 —— 抓成 pixmap 走的是另一条路径，能正常出图。

    pixmap 按（尺寸 / 值 / 颜色 / spec）缓存：内容不变就不重新抓，滚动几乎零成本。
    """
    components = (
        list(delegate.components.values()) if delegate is not None else []
    )
    if delegate is None:                       # 类级：全局生效
        from albuswall.ui.widgets.delegate import OffscreenComponent

        if getattr(OffscreenComponent, "_grab_painter", False):
            return
        original_prepare = OffscreenComponent.prepare

        def prepare(self, rect, ctx, value, spec):
            self._grab_key = (
                rect.width(), rect.height(), repr(value), spec,
                ctx.text_color.rgba(), ctx.base_bg.rgba(),
            )
            return original_prepare(self, rect, ctx, value, spec)

        OffscreenComponent.prepare = prepare
        OffscreenComponent.paint = _grab_paint
        OffscreenComponent._grab_painter = True
        return

    for component in components:
        if getattr(component, "_grab_installed", False):
            continue
        original_prepare = component.prepare

        def prepare(rect, ctx, value, spec, _component=component,
                    _prepare=original_prepare):
            _component._grab_key = (
                rect.width(), rect.height(), repr(value), spec,
                ctx.text_color.rgba(), ctx.base_bg.rgba(),
            )
            return _prepare(rect, ctx, value, spec)

        component.prepare = prepare
        component.paint = _grab_paint.__get__(component, type(component))
        component._grab_installed = True


# ===========================================================================
# native：一行 = 真子控件
# ===========================================================================
class NativeRow(QWidget):
    """一行设置项的真子控件：左边名字、右边值（都可选中、可复制）。"""

    def __init__(self, name: str, value: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SettingNativeRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(10)

        self.name_label = QLabel(name, self)
        self.name_label.setObjectName("SettingNativeName")
        self.name_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.name_label.setMinimumWidth(240)
        self.name_label.setWordWrap(False)

        self.value_edit = QLineEdit(value, self)
        self.value_edit.setObjectName("SettingNativeValue")
        self.value_edit.setFrame(False)
        self.value_edit.setCursorPosition(0)

        layout.addWidget(self.name_label, 0)
        layout.addWidget(self.value_edit, 1)

    def set_value(self, value: str) -> None:
        """换值（不触发信号）。"""
        self.value_edit.setText(value)
        self.value_edit.setCursorPosition(0)

    def value(self) -> str:
        return self.value_edit.text()


def make_row_widget(name: str, value: str, parent: QWidget | None = None,
                    *, dark: bool = False) -> NativeRow:
    """造一行真控件（``dark`` 时套上透明底 + 浅色字，配合深色面板）。"""
    row = NativeRow(name, value, parent)
    if dark:
        row.name_label.setStyleSheet("color: rgba(178,178,178,0.95);")
        row.value_edit.setStyleSheet(
            "QLineEdit { color: rgba(238,238,238,0.95);"
            " background: transparent; border: none; }")
    else:
        row.name_label.setStyleSheet("color: #888888;")
        row.value_edit.setStyleSheet(
            "QLineEdit { color: #888888; background: transparent; border: none; }")
    palette = row.value_edit.palette()
    palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
    row.value_edit.setPalette(palette)
    return row
