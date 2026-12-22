#
"""音量条子组件（``MediaVolumeBar``）：一条竖直的级别条。

它和 :class:`~albuswall.ui.widgets.view.media_progress_bar.MediaProgressBar`
一样只是**控件**：不读配置、不认识服务、不解码。

* 级别（``0.0``–``1.0``）由外部推：:meth:`MediaVolumeBar.set_volume`；
* 用户点击 / 拖动 / 滚轮只发 :attr:`MediaVolumeBar.volume_changed`，
  谁来改音量由外部决定；
* **它不定位自己**：位置由宿主决定（:class:`~albuswall.ui.widgets.view
  .media_viewer.MediaViewer` 把它锚在进度条的音量按钮上），所以这里既不是
  布局的一环、也不依赖父控件的类型 —— 单独拿出来用也成立。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

__all__ = ["MediaVolumeBar"]

#: 控件尺寸与轨道宽度。
BAR_WIDTH = 28
BAR_HEIGHT = 104
TRACK_WIDTH = 4
KNOB_RADIUS = 6.0
TRACK_MARGIN = 8

#: 滚轮一格（120）改变的级别。
WHEEL_STEP = 0.05
#: 拖动时相对轨道两端的留白（让滑块中心不贴边）。
KNOB_INSET = 6

#: 配色与进度条同一套（轨道 / 已选段 / 滑块）。
TRACK_COLOR = QColor(255, 255, 255, 70)
FILL_COLOR = QColor(10, 132, 255, 230)
KNOB_COLOR = QColor(255, 255, 255, 245)


class MediaVolumeBar(QWidget):
    """竖直音量级别条：级别 0（静音）到 1（最大）。"""

    #: 用户要求改音量（``0.0``–``1.0``）。
    volume_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("MediaVolumeBar")
        self._volume = 1.0

        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        #: 不吃键：详情页的方向键 / 缩放键位归页面。
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    # ------------------------------------------------------------------ #
    # 级别
    # ------------------------------------------------------------------ #
    def volume(self) -> float:
        """当前级别（``0.0``–``1.0``）。"""
        return self._volume

    def set_volume(self, value: float) -> None:
        """设置级别；夹到 ``0.0``–``1.0``，**不发** ``volume_changed``。"""
        clamped = _clamp_unit(value)
        if abs(clamped - self._volume) < 1e-6:
            return
        self._volume = clamped
        self.update()

    # ------------------------------------------------------------------ #
    # 几何
    # ------------------------------------------------------------------ #
    def sizeHint(self) -> QSize:
        return QSize(BAR_WIDTH, BAR_HEIGHT)

    def _track_rect(self) -> QRectF:
        """竖直轨道的矩形：左右居中，上下各留 :data:`TRACK_MARGIN`。"""
        center = self.width() / 2.0
        top = float(TRACK_MARGIN)
        height = max(1.0, float(self.height()) - 2.0 * TRACK_MARGIN)
        return QRectF(
            center - TRACK_WIDTH / 2.0, top, TRACK_WIDTH, height)

    def _knob_center(self) -> QPointF:
        """滑块中心：级别 1 在上、0 在下（与竖直条的手感一致）。"""
        track = self._track_rect()
        return QPointF(
            track.center().x(),
            track.top() + track.height() * (1.0 - self._volume),
        )

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            track = self._track_rect()
            radius = TRACK_WIDTH / 2.0

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(TRACK_COLOR)
            painter.drawRoundedRect(track, radius, radius)

            knob = self._knob_center()
            if knob.y() < track.bottom():
                painter.setBrush(FILL_COLOR)
                painter.drawRoundedRect(
                    QRectF(track.left(), knob.y(),
                           track.width(), track.bottom() - knob.y()),
                    radius, radius,
                )

            painter.setBrush(KNOB_COLOR)
            painter.drawEllipse(knob, KNOB_RADIUS, KNOB_RADIUS)
        finally:
            painter.end()

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._apply_y(event.position().y())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._apply_y(event.position().y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        angle = event.angleDelta().y()
        if not angle:
            event.ignore()
            return
        self._request(self._volume + (WHEEL_STEP if angle > 0 else -WHEEL_STEP))
        event.accept()

    def _apply_y(self, y: float) -> None:
        """纵向坐标 → 级别（上 = 大）→ 请外部改音量。"""
        track = self._track_rect()
        inset = min(float(KNOB_INSET), track.height() / 2.0)
        span = max(1.0, track.height() - 2.0 * inset)
        ratio = 1.0 - (y - track.top() - inset) / span
        self._request(ratio)

    def _request(self, value: float) -> None:
        """把新级别发给外部（本控件不改自己的级别 —— 以外部回声为准）。"""
        self.volume_changed.emit(_clamp_unit(value))


def _clamp_unit(value: object) -> float:
    """把任意数值夹到 ``0.0``–``1.0``（脏数据 / NaN 视为 ``0.0``）。"""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return max(0.0, min(1.0, number))
