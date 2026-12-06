#
"""设置页绘制流程的**现场探针**：默认关闭，出问题时自动把现场拍下来。

打开方式::

    ALBUSWALL_TRACE_SETTINGS_PAINT=1 albuswall --main            # 日志 + 看门狗
    ALBUSWALL_TRACE_SETTINGS_PAINT=1 ALBUSWALL_TRACE_MARKS=1 albuswall --main

打开后有四样东西：

:func:`install`
    包住 ``DualRenderDelegate.paint`` / ``OffscreenComponent.prepare|paint``，把每一次
    绘制按顺序打进日志（状态位 / 调色板五个角色 / painter 的 device、opacity、
    裁剪、变换），并把这些记录存进环形缓冲 —— 事后能倒查"刚才到底怎么画的"。

:class:`PaintWatchdog`
    每 ``WATCH_INTERVAL_MS`` 毫秒量一次"当前行 / 鼠标所在行还剩多少墨"。**墨量骤降**
    （例如 400 → 0）就是"内容被盖掉"的那一帧：它立刻把现场 dump 到
    ``ALBUSWALL_TRACE_DUMP``（默认 ``./.settings-paint-dump``）—— 视口 / 整页截图、
    每行统计、组件状态、最近 120 条绘制记录。**不需要复现**，出一次就抓一次。

:func:`replay` / :func:`sweep`
    两个离线工具：前者把一行重放到 ``QImage`` 上逐步量墨（判断"委托自己画出来没有"），
    后者在真实绘制里盖彩色标记、抓图后判读"之后有没有人再画"。

标记只在 ``ALBUSWALL_TRACE_MARKS=1`` 时盖（会污染画面，纯排错用）；看门狗不受影响。

**"内容到底画出来没有"的直接答案**在 ``component`` 那条日志末尾：
``单独渲染的墨=N`` —— 每次画完组件后，它会被单独渲染到一张小图里数墨点。

* ``N > 0``：控件此刻画得出东西 → 屏幕上却没有 = **画被吞了**（painter / 目标 surface
  的问题，看 ``device`` 与 ``clip``）；
* ``N == 0``：控件自己此刻就画不出内容 → **控件状态坏了**（字体 / 调色板 / 尺寸，
  看紧邻的 ``prepare`` 那行）。

开关：``ALBUSWALL_TRACE_RENDER=0`` 可关掉这条探测（它会多渲染一遍，慢一倍）。

**裁切**看 ``component`` 那行的 ``可见比例=``：``100%`` = 完整落在裁剪区内；
``0%`` / 局部 = 被裁掉了。若同时出现 ``**布局越界**`` 行，说明子部件的矩形算到了
行外面（布局问题），否则是 painter 的裁剪区太小（视图更新区域 / 滚动的问题）。
"""

from __future__ import annotations

import logging
import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QRegion
from PySide6.QtWidgets import QStyle, QWidget

__all__ = [
    "DUMP_ENV",
    "grab_widget",
    "ENV_FLAG",
    "MARKS_ENV",
    "PaintWatchdog",
    "TraceReport",
    "dump",
    "enabled",
    "install",
    "marks_enabled",
    "replay",
    "report",
    "sweep",
]

logger = logging.getLogger(__name__)

#: 打开探针的环境变量（值非空且不是 ``0`` / ``false`` 即为打开）。
ENV_FLAG = "ALBUSWALL_TRACE_SETTINGS_PAINT"
#: 是否在画面上盖彩色标记（会污染画面，纯排错用）。
MARKS_ENV = "ALBUSWALL_TRACE_MARKS"
#: 现场 dump 的目录（默认 ``./.settings-paint-dump``）。
DUMP_ENV = "ALBUSWALL_TRACE_DUMP"

#: 看门狗多久量一次墨量（毫秒）。测量本身很便宜（一行 + 480px 窄带 + 隔点采样，
#: 实测 <1ms），而且"这次没人重画"就整拍跳过。
WATCH_INTERVAL_MS = 400
#: 墨量掉到"历史峰值"的这个比例以下就算"被盖掉"。
WATCH_DROP_RATIO = 0.4
#: 记录最近多少次绘制（倒查用）。
HISTORY_SIZE = 120

#: 标记色板。位置刻意错开：``委托入口`` 在行左上角（底色随后盖掉它），
#: ``子部件后`` 在第一个子部件左下角，``委托出口`` 在行右上角。
MARK_COLORS: tuple[str, ...] = ("#ff00ff", "#00ffff", "#ffff00", "#00ff00")
MARK_SIZE = 3

#: 每秒最多打多少条详细日志（超出的只进环形缓冲，不写日志）。
LOG_BUDGET_PER_SECOND = 40

_installed = False
_sequence = 0
_budget_reset = 0.0
_budget_used = 0
_budget_dropped = 0
_history: deque[str] = deque(maxlen=HISTORY_SIZE)
#: 最近一笔绘制的目标 surface：``(名字, id)`` —— 用来判断"画到了没人显示的地方"。
_last_device: tuple[str, int] = ("", 0)
#: 当前正在画的那一行是不是"关心行"（自渲染探测只对这类行做）。
_current_row_interesting = False
#: 探针自己正在 ``grab()``（由此引发的重画不算"用户操作导致的"）。
_grabbing = False
#: grab 之后的冷却截止时间：grab 引发的重画可能稍晚一点才到，一并排除。
_grabbing_until = 0.0
#: grab 之后多久内的重画都算"自己引起的"（秒）。
GRAB_COOLDOWN_S = 0.10
#: 只看**外部原因**（用户操作 / 内容变化）触发的重画序号。
_interaction_sequence = 0


def grab_widget(widget, rect=None):
    """``widget.grab()``，但把由此引发的重画排除在"交互序号"之外。

    这是看门狗能便宜的前提：它靠"有没有新的外部重画"来决定要不要再量一次；
    如果连自己 grab 出来的重画也算进去，就会变成"量一次 → 触发重画 → 再量"的
    死循环（实测空闲时每秒重画 **95 次**，界面直接卡死）。
    """
    import time

    global _grabbing, _grabbing_until
    was = _grabbing
    _grabbing = True
    try:
        return widget.grab() if rect is None else widget.grab(rect)
    finally:
        _grabbing = was
        _grabbing_until = time.monotonic() + GRAB_COOLDOWN_S
#: 看门狗上一次测量时的绘制序号（没变化就不重复抓图）。
_last_measured_sequence = -1


def _flag(name: str) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return bool(value) and value not in {"0", "false", "no", "off"}


def enabled() -> bool:
    """探针是否打开。"""
    return _flag(ENV_FLAG)


def _log(record: str, *, important: bool = False) -> None:
    """写一条详细日志，带每秒预算（重要记录不受限）。"""
    global _budget_reset, _budget_used, _budget_dropped
    import time

    if important or _budget_used < LOG_BUDGET_PER_SECOND:
        logger.debug("%s", record)
        _budget_used += 1
        return
    _budget_dropped += 1
    now = time.monotonic()
    if now - _budget_reset >= 1.0:
        logger.debug("（日志限速：这 1 秒里另有 %d 条绘制记录只存进了缓冲区）",
                     _budget_dropped)
        _budget_reset = now
        _budget_used = 0
        _budget_dropped = 0


def _row_of_interest(grid, index) -> bool:
    """这一行是不是"当前行 / 鼠标所在行"（详细日志与自渲染只对这类行做）。"""
    try:
        if grid.currentIndex().row() == index.row():
            return True
        viewport = grid.viewport()
        cursor = grid.cursor()
        if cursor is None:
            return False
        pos = viewport.mapFromGlobal(cursor.pos())
        if not viewport.rect().contains(pos):
            return False
        return grid.indexAt(pos).row() == index.row()
    except Exception:  # noqa: BLE001 - 探测逻辑不该抛
        return False


def marks_enabled() -> bool:
    """是否盖彩色标记。"""
    return _flag(MARKS_ENV)


def _probe_render() -> bool:
    """是否把控件单独渲染一遍数墨（默认开；``ALBUSWALL_TRACE_RENDER=0`` 关）。

    这条是"内容到底画出来没有"的直接答案：日志里 ``单独渲染的墨=0`` 说明**控件
    自己此刻就画不出东西**（状态坏了），``>0`` 而屏幕上没有说明**画被吞了**。
    """
    value = os.environ.get("ALBUSWALL_TRACE_RENDER", "0").strip().lower()
    return value not in {"0", "false", "no", "off", ""}


def dump_dir() -> Path:
    """现场 dump 目录。"""
    return Path(os.environ.get(DUMP_ENV, ".settings-paint-dump")).expanduser()


# ===========================================================================
# 墨量
# ===========================================================================
def ink(image: QImage, rect: QRect, background: QColor | None = None,
        *, step: int = 1) -> int:
    """``rect`` 里偏离底色的像素数（= 画上去的东西有多少）。

    ``step > 1`` 时按格抽样（看门狗每秒都要量一次，逐像素扫 2400x40 太贵）。
    """
    rect = rect.intersected(image.rect())
    if rect.isEmpty():
        return 0
    base = background or image.pixelColor(rect.right() - 1, rect.center().y())
    count = 0
    for y in range(rect.top(), rect.bottom() + 1, step):
        for x in range(rect.left(), rect.right() + 1, step):
            color = image.pixelColor(x, y)
            if color.alpha() < 100:
                continue
            if (abs(color.red() - base.red()) + abs(color.green() - base.green())
                    + abs(color.blue() - base.blue())) > 45:
                count += 1
    return count


def _ink_of_row(image: QImage, rect: QRect, *, step: int = 1) -> int:
    """一行的内容像素（右端 12px 是底色取样点，排除掉）。"""
    return ink(image, QRect(rect.left() + 4, rect.top(),
                            max(0, rect.width() - 12), rect.height()), step=step)


#: 看门狗扫描的横向宽度：文字都在左边这一段，内容被盖时这一段最先空。
WATCH_BAND_WIDTH = 480
#: 看门狗两次测量之间的最小间隔（毫秒）。
WATCH_MIN_INTERVAL_MS = 500


@dataclass
class TraceReport:
    """一趟排查的现场记录（:meth:`text` 打印它）。"""

    lines: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        self.lines.append(text)
        logger.info("settings paint trace: %s", text)

    def text(self) -> str:
        return "\n".join(self.lines)


# ===========================================================================
# 安装探针
# ===========================================================================
def install() -> None:
    """包住委托与组件的绘制（幂等）。"""
    global _installed
    if _installed:
        return
    _installed = True

    from albuswall.ui.widgets.delegate import DualRenderDelegate, OffscreenComponent

    original_paint = DualRenderDelegate.paint
    original_prepare = OffscreenComponent.prepare
    original_component_paint = OffscreenComponent.paint

    def traced_paint(self, painter, option, index):
        global _sequence, _interaction_sequence, _last_device
        import time

        _sequence += 1
        if not _grabbing and time.monotonic() >= _grabbing_until:
            _interaction_sequence += 1
        palette = option.palette
        device = painter.device()
        try:
            device_name = f"{type(device).__name__}#{device.objectName()}"
        except Exception:  # noqa: BLE001 - 不是 QWidget 就没有 objectName
            device_name = type(device).__name__
        record = (
            f"paint #{_sequence} row={index.row()} "
            f"sel={bool(option.state & QStyle.StateFlag.State_Selected)} "
            f"hover={bool(option.state & QStyle.StateFlag.State_MouseOver)} "
            f"rect={option.rect.getRect()} "
            f"device={device_name} id=0x{id(device):x} "
            f"opacity={painter.opacity():.2f} "
            f"clip={painter.clipBoundingRect().getRect()} "
            f"transform={painter.transform()} "
            f"Base={palette.color(QPalette.ColorRole.Base).getRgb()} "
            f"Alt={palette.color(QPalette.ColorRole.AlternateBase).getRgb()} "
            f"HL={palette.color(QPalette.ColorRole.Highlight).getRgb()} "
            f"Text={palette.color(QPalette.ColorRole.Text).getRgb()} "
            f"HLText={palette.color(QPalette.ColorRole.HighlightedText).getRgb()}"
        )
        # 坐标空间对照：委托拿到的 rect 与视图自己算的 visualRect 差多少 ——
        # "偏了几行"就是这里的差值（一行 = GRID_ROW_H = 40px）。
        grid = self.parent()
        try:
            visual = grid.visualRect(index).getRect()
            scroll = grid.verticalScrollBar().value()
        except Exception:  # noqa: BLE001 - 不是表格就当没有
            visual, scroll = None, None
        record += f" 行rect={visual} 滚动={scroll}"
        if visual is not None and visual[1] != option.rect.top():
            record += (f" **坐标偏差 dy={option.rect.top() - visual[1]}"
                       f"（{(option.rect.top() - visual[1]) / 40:.0f} 行）**")
        _history.append(record)
        _log(record)
        _last_device = (device_name, id(device))

        global _current_row_interesting
        _current_row_interesting = _row_of_interest(
            self.parent() if isinstance(self.parent(), QWidget) else None, index)

        if marks_enabled():
            painter.fillRect(option.rect.left(), option.rect.top(),
                             MARK_SIZE, MARK_SIZE, QColor(MARK_COLORS[0]))
        result = original_paint(self, painter, option, index)
        layout = self.layout_of(index)
        units = self.row_units(layout)
        for spec in layout:
            rect = self.spec_rect(option.rect, spec, units)
            outside = rect.right() > option.rect.right() or rect.bottom() > option.rect.bottom()
            if outside:
                message = (
                    f"  **布局越界** row={index.row()} kind={spec.kind} "
                    f"spec={rect.getRect()} 行={option.rect.getRect()}："
                    f"右端 {rect.right()} > 行右端 {option.rect.right()} / "
                    f"下端 {rect.bottom()} > 行下端 {option.rect.bottom()}"
                )
                _history.append(message)
                logger.warning("%s", message)
        if marks_enabled():
            painter.fillRect(option.rect.right() - MARK_SIZE, option.rect.top(),
                             MARK_SIZE, MARK_SIZE, QColor(MARK_COLORS[3]))
        return result

    def traced_prepare(self, rect, ctx, value, spec):
        record = (
            f"  prepare kind={spec.kind} field={spec.field} rect={rect.getRect()} "
            f"value={value!r} text_color={ctx.text_color.name()} "
            f"base_bg={ctx.base_bg.name()} "
            f"font={ctx.font.family() if ctx.font else None}"
            f"/{ctx.font.pointSizeF() if ctx.font else 0:.1f}"
        )
        _history.append(record)
        _log(record)
        return original_prepare(self, rect, ctx, value, spec)

    def _probe_widget_ink(component) -> tuple[int, int, int]:
        """把控件单独渲染到一张图里数墨：>0 说明"此刻控件自己画得出内容"。"""
        widget = component.widget
        width = max(1, widget.width())
        height = max(1, widget.height())
        scratch = QImage(width, height, QImage.Format.Format_ARGB32)
        scratch.fill(QColor(24, 24, 24))
        painter = QPainter(scratch)
        try:
            widget.render(painter, QPoint(0, 0), QRegion(),
                          QWidget.RenderFlag.DrawChildren)
        finally:
            painter.end()
        return _ink_of_row(scratch, QRect(0, 0, width, height)), width, height

    def _visible_ratio(painter, rect: QRect) -> float:
        """``rect`` 有多少落在 painter 的裁剪区里（1.0 = 没被裁）。"""
        if rect.width() <= 0 or rect.height() <= 0:
            return 0.0
        clip = painter.clipBoundingRect().toRect()
        if clip.width() <= 0 or clip.height() <= 0:
            return 1.0                     # 没设裁剪 = 不限
        seen = rect.intersected(clip)
        return (seen.width() * seen.height()) / (rect.width() * rect.height())

    def traced_component_paint(self, painter, rect):
        if marks_enabled():
            painter.fillRect(rect.left(), rect.bottom() - MARK_SIZE,
                             MARK_SIZE, MARK_SIZE, QColor(MARK_COLORS[1]))
        result = original_component_paint(self, painter, rect)
        if marks_enabled():
            painter.fillRect(rect.left(), rect.bottom() - MARK_SIZE,
                             MARK_SIZE, MARK_SIZE, QColor(MARK_COLORS[2]))
        probe = ""
        if _probe_render() and _current_row_interesting:
            ink, width, height = _probe_widget_ink(self)
            probe = f" 单独渲染的墨={ink}（{width}x{height}）"
        ratio = _visible_ratio(painter, rect)
        _history.append(
            f"  component kind={self.kind} rect={rect.getRect()} "
            f"widget=({self.widget.width()},{self.widget.height()}) "
            f"text={getattr(self.widget, 'text', lambda: '')()!r} "
            f"opacity={painter.opacity():.2f} 可见比例={ratio:.0%}{probe}"
        )
        _log(_history[-1])
        return result

    original_create = DualRenderDelegate.createEditor
    original_destroy = DualRenderDelegate.destroyEditor
    original_set_data = DualRenderDelegate.setEditorData

    def traced_create(self, parent, option, index):
        editor = original_create(self, parent, option, index)
        record = (
            f"**编辑器打开** row={index.row()} spec={self._edit_spec} "
            f"geometry={editor.geometry().getRect()} "
            f"widget={type(editor).__name__} 样式表={len(editor.styleSheet())} 字符"
        )
        _history.append(record)
        _log(record, important=True)
        return editor

    def traced_set_data(self, editor, index):
        result = original_set_data(self, editor, index)
        text = getattr(editor, "text", lambda: None)()
        record = f"  编辑器数据 row={index.row()} text={text!r} geometry={editor.geometry().getRect()}"
        _history.append(record)
        _log(record, important=True)
        return result

    def traced_destroy(self, editor, index):
        record = f"**编辑器关闭** row={index.row()} geometry={editor.geometry().getRect()}"
        _history.append(record)
        _log(record, important=True)
        return original_destroy(self, editor, index)

    DualRenderDelegate.paint = traced_paint
    OffscreenComponent.prepare = traced_prepare
    OffscreenComponent.paint = traced_component_paint
    DualRenderDelegate.createEditor = traced_create
    DualRenderDelegate.setEditorData = traced_set_data
    DualRenderDelegate.destroyEditor = traced_destroy
    logger.info("settings paint trace: 已安装（%s，标记=%s）",
                ENV_FLAG, marks_enabled())


# ===========================================================================
# 看门狗：墨量骤降就拍现场
# ===========================================================================
class PaintWatchdog(QObject):
    """盯着"当前行 / 鼠标所在行"的墨量，掉下去就把现场 dump 下来。

    不依赖复现：应用照常跑，哪一帧内容被盖掉了，立刻得到
    ``<dump>/report.txt`` + ``viewport.png`` + ``page.png``。
    """

    def __init__(self, view, *, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._view = view
        self._last_ms = 0.0
        self._peak: dict[int, int] = {}
        self._miss: dict[int, int] = {}
        self._dumped: set[int] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(WATCH_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _rows_of_interest(self) -> tuple[int, ...]:
        """只挑**一行**来量（当前行优先，其次是鼠标所在行）。"""
        grid = self._view.list_view
        current = grid.currentIndex()
        if current.isValid():
            return (current.row(),)
        viewport = grid.viewport()
        cursor = grid.cursor()
        if cursor is not None:
            pos = viewport.mapFromGlobal(cursor.pos())
            if viewport.rect().contains(pos):
                index = grid.indexAt(pos)
                if index.isValid():
                    return (index.row(),)
        return ()

    def _tick(self) -> None:
        try:
            self._measure()
        except Exception:  # noqa: BLE001 - 看门狗自己不能把应用搞崩
            logger.exception("settings paint trace: watchdog 测量失败")

    def _measure(self) -> None:
        global _last_measured_sequence
        import time

        now = time.monotonic()
        if (now - self._last_ms) * 1000 < WATCH_MIN_INTERVAL_MS:
            return
        self._last_ms = now
        grid = self._view.list_view
        if not grid.isVisible() or self._view.delegate.open_editor is not None:
            return                      # 页面没开 / 正在编辑：不算数
        if _interaction_sequence == _last_measured_sequence:
            return                      # 这一拍没有外部重画：不必再抓一次整块视口
        _last_measured_sequence = _interaction_sequence
        model = grid.model()
        rows = self._rows_of_interest()
        if not rows:
            return
        image = grab_widget(grid.viewport()).toImage()
        for row in rows:
            rect = grid.visualRect(model.index(row, 0))
            if not rect.isValid() or rect.height() < 8:
                continue
            band = QRect(rect.left() + 4, rect.top(),
                         min(WATCH_BAND_WIDTH, max(0, rect.width() - 12)),
                         rect.height())
            count = ink(image, band, step=2)
            peak = self._peak.get(row, 0)
            if count > peak:
                self._peak[row] = count
                self._miss[row] = 0
                continue
            if peak < 40:               # 本来就没内容（空行 / 段标题）
                continue
            if count > peak * WATCH_DROP_RATIO:
                self._miss[row] = 0
                continue
            self._miss[row] = self._miss.get(row, 0) + 1
            if self._miss[row] < 2 or row in self._dumped:
                continue                # 连续两帧都掉，才认定是真被盖了
            self._dumped.add(row)
            path = dump(self._view, reason=f"row {row} 墨量 {peak} → {count}")
            logger.error(
                "settings paint trace: **内容被盖掉了**（row=%d，墨量 %d → %d），"
                "现场已存到 %s", row, peak, count, path)

    def stop(self) -> None:
        self._timer.stop()


# ===========================================================================
# 现场 dump
# ===========================================================================
def dump(view, *, reason: str = "", directory: Path | None = None) -> Path:
    """把当前现场写下来：截图 + 每行统计 + 组件状态 + 最近绘制日志。"""
    target = Path(directory) if directory is not None else dump_dir()
    target.mkdir(parents=True, exist_ok=True)
    app = None
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
    except Exception:  # noqa: BLE001
        app = None

    grid = view.list_view
    image = grab_widget(grid.viewport()).toImage()
    image.save(str(target / "viewport.png"))
    try:
        view.grab().save(str(target / "page.png"))
    except Exception:  # noqa: BLE001 - 整页抓不到就算了
        logger.exception("settings paint trace: 整页截图失败")

    viewport = grid.viewport()
    lines = [
        f"# 现场：{reason or '手动 dump'}",
        f"# 视口身份：{type(viewport).__name__}#{viewport.objectName()} "
        f"id=0x{id(viewport):x} visible={viewport.isVisible()} "
        f"size={viewport.width()}x{viewport.height()}",
        f"# 绘制目标：最近一笔 paint 的 device={_last_device[0]} "
        f"id=0x{_last_device[1]:x} → "
        + ("与本视口一致" if _last_device[1] == id(viewport)
           else "**与本视口不一致：委托在画一块没人显示的 surface！**"),
        f"# 页面：{type(view).__name__}#{view.objectName()} "
        f"visible={view.isVisible()} size={view.width()}x{view.height()}",
        f"# 平台：{os.environ.get('QT_QPA_PLATFORM', '(默认)')}",
        f"# 视图：{type(view).__name__}  委托：{type(view.delegate).__name__}",
        f"# 视口：{image.width()}x{image.height()}  "
        f"DPR={grid.viewport().devicePixelRatioF()}  "
        f"应用样式表={len(app.styleSheet()) if app else 0} 字符  "
        f"窗口样式表={len(view.window().styleSheet())} 字符",
        f"# 委托：open_editor={view.delegate.open_editor!r} "
        f"edit_spec={view.delegate.edit_spec!r}",
        "",
        "row / 名字 / 底色 / 墨量",
    ]
    model = grid.model()
    for row in range(model.rowCount()):
        rect = grid.visualRect(model.index(row, 0))
        if not rect.isValid():
            continue
        data = model.index(row, 0).data(0x0100) or {}
        lines.append(
            f"{row:3d} {str(data.get('name', '')):32s} "
            f"{image.pixelColor(rect.right() - 4, rect.center().y()).getRgb()} "
            f"{_ink_of_row(image, rect)}")
    lines.append("")
    lines.append("组件状态")
    for kind, component in view.delegate.components.items():
        widget = component.widget
        lines.append(
            f"  {kind:10s} size=({widget.width()},{widget.height()}) "
            f"text={getattr(widget, 'text', lambda: '')()!r} "
            f"palette Text={widget.palette().color(QPalette.ColorRole.Text).getRgb()}")
    lines.append("")
    if marks_enabled():
        lines.append("标记扫描（看是哪一层最后落笔）")
        lines.extend(sweep(view).lines)
        lines.append("")
    lines.append(f"最近 {len(_history)} 条绘制记录")
    lines.extend(_history)
    (target / "report.txt").write_text("\n".join(lines), encoding="utf-8")
    logger.warning("settings paint trace: 现场已写入 %s", target)
    return target


# ===========================================================================
# 离线工具
# ===========================================================================
def replay(delegate, model, row: int, *, width: int = 900,
           height: int = 40) -> TraceReport:
    """把第 ``row`` 行按委托逻辑重放到 QImage，逐步量墨量。"""
    from albuswall.ui.widgets.delegate import PaintContext
    from albuswall.ui.widgets.delegate.dual_render_delegate.spec import DataRole

    report_ = TraceReport()
    index = model.index(row, 0)
    layout = delegate.layout_of(index)
    units = delegate.row_units(layout)
    data = index.data(DataRole) or {}
    cell = QRect(0, 0, width, height)

    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    painter = QPainter(image)
    painter.fillRect(cell, QColor(32, 32, 32))        # 假的底色，便于量墨
    report_.add(f"重放 row={row}: 底色后墨量={_ink_of_row(image, cell)}")

    font = delegate.parent().font() if delegate.parent() else None
    ctx = PaintContext(font=font, text_color=QColor(238, 238, 238),
                       base_bg=QColor(0, 0, 0, 0))
    for spec in layout:
        rect = delegate.spec_rect(cell, spec, units)
        component = delegate.components.get(spec.kind)
        if component is None:
            report_.add(f"  跳过 kind={spec.kind}（没有注册组件）")
            continue
        component.prepare(rect, ctx, data.get(spec.field), spec)
        component.paint(painter, rect)
        painter.end()
        image = image.copy()
        painter = QPainter(image)
        report_.add(
            f"  +{spec.kind:<9s} rect={rect.getRect()} 墨量={_ink_of_row(image, cell)}")
    painter.end()
    return report_


#: 标记色 → 人话。
_MEANING = {
    MARK_COLORS[0]: "委托入口的标记（说明入口之后没再画）",
    MARK_COLORS[1]: "子部件之前的标记",
    MARK_COLORS[2]: "子部件之后的标记（说明子部件之后没再画）",
    MARK_COLORS[3]: "委托出口的标记（说明**委托之后没人再画**）",
}


def _describe(color: str, row_bg: str) -> str:
    if color in _MEANING:
        return _MEANING[color]
    if color == row_bg:
        return "被行底色盖掉"
    return f"被别的颜色盖掉（{color}）"


def sweep(view) -> TraceReport:
    """抓图检查 :func:`install` 盖的标记还在不在（需先开 ``MARKS_ENV``）。"""
    report_ = TraceReport()
    image = grab_widget(view.list_view.viewport()).toImage()
    model = view.list_view.model()
    report_.add(f"视口 {image.width()}x{image.height()}，行数={model.rowCount()}")
    for row in range(model.rowCount()):
        rect = view.list_view.visualRect(model.index(row, 0))
        if not rect.isValid() or rect.bottom() >= image.height():
            report_.add(f"  row {row}: 在视口外，跳过")
            continue
        row_bg = image.pixelColor(rect.right() - 4, rect.center().y()).name()
        layout = view.delegate.layout_of(model.index(row, 0))
        first = view.delegate.spec_rect(
            rect, layout[0], view.delegate.row_units(layout)) if layout else rect
        samples = {
            "入口": image.pixelColor(rect.left(), rect.top()).name(),
            "子部件后": image.pixelColor(
                first.left(), first.bottom() - MARK_SIZE + 1).name(),
            "出口": image.pixelColor(
                rect.right() - MARK_SIZE + 1, rect.top() + 1).name(),
        }
        report_.add(
            f"  row {row}: 行底色={row_bg} 墨量={_ink_of_row(image, rect)}"
            f" 标记={samples}")
        for name, color in samples.items():
            report_.add(f"      {name}: {color} → {_describe(color, row_bg)}")
    return report_


def report(view, rows: tuple[int, ...] = ()) -> TraceReport:
    """完整现场报告：行统计 + 重放对照 + 标记扫描。"""
    from albuswall.ui.widgets.delegate.dual_render_delegate.spec import DataRole

    report_ = TraceReport()
    model = view.list_view.model()
    rows = rows or tuple(range(model.rowCount()))

    report_.add("=" * 60)
    report_.add("每行的真实像素")
    image = grab_widget(view.list_view.viewport()).toImage()
    for row in rows:
        rect = view.list_view.visualRect(model.index(row, 0))
        if not rect.isValid():
            continue
        data = model.index(row, 0).data(DataRole) or {}
        report_.add(
            f"  row {row}: rect={rect.getRect()} "
            f"底色={image.pixelColor(rect.right() - 4, rect.center().y()).getRgb()} "
            f"墨量={_ink_of_row(image, rect)} 名字={data.get('name')!r}")

    report_.add("=" * 60)
    report_.add("重放（委托自己画）对照")
    for row in rows:
        report_.lines.extend(replay(view.delegate, model, row).lines)

    report_.add("=" * 60)
    report_.add(f"最近 {min(len(_history), 20)} 条绘制记录（尾部）")
    report_.lines.extend(_history[-20:])

    report_.add("=" * 60)
    if marks_enabled():
        report_.lines.extend(sweep(view).lines)
    else:
        report_.add(f"标记扫描：跳过（设 {MARKS_ENV}=1 才盖标记）")
    return report_
