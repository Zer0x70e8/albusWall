#
"""媒体进度条子组件（``MediaProgressBar``）：轨道 + 已播放段 + 滑块 + 音量按钮。

它只是**控件**，不是播放器：自己不解码、不认识服务、不读配置。

* 位置（``0.0``–``1.0``）由外部推：:meth:`MediaProgressBar.set_position`；
* 用户拖动 / 点击轨道只发 :attr:`MediaProgressBar.seek_requested`，
  谁来跳转由外部决定；
* 音量**按钮**（:attr:`MediaProgressBar.volume_button`）是这条进度条的一部分，
  只发 :attr:`MediaProgressBar.mute_toggled`；真正的音量条由
  :class:`~albuswall.ui.widgets.view.media_volume_bar.MediaVolumeBar` 承担，
  位置锚在这个按钮上（由 :class:`~albuswall.ui.widgets.view.media_viewer
  .MediaViewer` 负责）。

为什么不继承 ``QSlider``
========================

``QSlider`` 会抢方向键：详情页的 ``hjkl`` / 方向键翻页、``+ -`` 缩放是页面级
动作（见 ``ui/window/detail.py`` 的导航上下文），一个能吃焦点的滑块插进来就
会把它们截走。这里整条控件 ``NoFocus``，键位仍然归页面，鼠标操作只发信号。

也可以被自己的音量条当成**锚点**：它自己不知道音量条存在，只暴露按钮几何
（:meth:`MediaProgressBar.volume_button_rect`），谁要定位谁去问。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QToolButton, QWidget

__all__ = ["MediaProgressBar"]

#: 控件高度（进度条 + 上下留白）。
BAR_HEIGHT = 28
#: 轨道高度与滑块直径。
TRACK_HEIGHT = 4
KNOB_RADIUS = 6.0
#: 轨道左右留白、与音量按钮之间的间距。
TRACK_MARGIN = 8
VOLUME_BUTTON_GAP = 8
#: 音量按钮边长。
VOLUME_BUTTON_SIZE = 20

#: 配色：轨道 / 已播放段 / 滑块 —— 半透明中性色，压在亮暗画面上都看得见。
TRACK_COLOR = QColor(255, 255, 255, 70)
FILL_COLOR = QColor(10, 132, 255, 230)
KNOB_COLOR = QColor(255, 255, 255, 245)

#: 音量图标里喇叭与声波的颜色（图标在运行时画成 ``QPixmap``，不占资源文件）。
VOLUME_GLYPH_COLOR = QColor(235, 235, 235, 235)

_ICON_EDGE = 32


def _build_volume_pixmap(muted: bool) -> QPixmap:
    """画一枚喇叭图标（``muted`` 时带一条斜杠）。"""
    pixmap = QPixmap(_ICON_EDGE, _ICON_EDGE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(VOLUME_GLYPH_COLOR, 2.6, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(VOLUME_GLYPH_COLOR)

        # 喇叭本体：一个梯形 + 一个矩形
        body = QPainterPath()
        body.moveTo(6.0, 13.0)
        body.lineTo(11.0, 13.0)
        body.lineTo(18.0, 7.0)
        body.lineTo(18.0, 25.0)
        body.lineTo(11.0, 19.0)
        body.lineTo(6.0, 19.0)
        body.closeSubpath()
        painter.drawPath(body)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        if muted:
            painter.drawLine(QPointF(21.0, 12.0), QPointF(28.0, 20.0))
            painter.drawLine(QPointF(21.0, 20.0), QPointF(28.0, 12.0))
        else:
            painter.drawArc(QRectF(17.0, 10.0, 8.0, 12.0), -60 * 16, 120 * 16)
            painter.drawArc(QRectF(17.0, 6.0, 14.0, 20.0), -60 * 16, 120 * 16)
    finally:
        painter.end()
    return pixmap


class MediaProgressBar(QWidget):
    """进度条 + 音量按钮：只画、只发信号，不管播放。"""

    #: 用户要求跳到某个位置（``0.0``–``1.0``）。
    seek_requested = Signal(float)
    #: 音量按钮被按（``True`` = 静音）。
    mute_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("MediaProgressBar")
        #: 位置（``0.0``–``1.0``），只由外部推。
        self._position = 0.0
        self._muted = False

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        #: 整条控件与音量按钮都不吃键：详情页的翻页 / 缩放键位归页面自己。
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._volume_button = QToolButton(self)
        self._volume_button.setObjectName("MediaVolumeButton")
        self._volume_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._volume_button.setAutoRaise(True)
        self._volume_button.setCheckable(True)
        self._volume_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly)
        self._volume_button.setIconSize(QSize(VOLUME_BUTTON_SIZE - 4,
                                              VOLUME_BUTTON_SIZE - 4))
        self._volume_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._volume_button.toggled.connect(self._on_mute_toggled)
        self._apply_volume_icon()

    # ------------------------------------------------------------------ #
    # 位置
    # ------------------------------------------------------------------ #
    def position(self) -> float:
        """当前位置（``0.0``–``1.0``）。"""
        return self._position

    def set_position(self, value: float) -> None:
        """设置位置；夹到 ``0.0``–``1.0``，**不发** ``seek_requested``。"""
        clamped = _clamp_unit(value)
        if abs(clamped - self._position) < 1e-6:
            return
        self._position = clamped
        self.update()

    # ------------------------------------------------------------------ #
    # 音量按钮
    # ------------------------------------------------------------------ #
    @property
    def volume_button(self) -> QToolButton:
        """音量按钮（音量条锚在它上面）。"""
        return self._volume_button

    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        """设置静音态（不重发 ``mute_toggled``）。"""
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        if self._volume_button.isChecked() != muted:
            self._volume_button.blockSignals(True)
            try:
                self._volume_button.setChecked(muted)
            finally:
                self._volume_button.blockSignals(False)
        self._apply_volume_icon()

    def volume_button_rect(self) -> QRect:
        """音量按钮在本控件坐标系里的矩形（给音量条定位用）。

        **算**出来而不是读 ``geometry()``：隐藏的控件收不到 ``resizeEvent``
        （Qt 攒着等 ``show`` 再发），那时读几何会得到还没摆过的默认矩形。
        """
        return self._volume_button_geometry()

    def _volume_button_geometry(self) -> QRect:
        """音量按钮该在的位置：贴右下角，垂直居中。"""
        size = VOLUME_BUTTON_SIZE
        return QRect(
            max(0, self.width() - TRACK_MARGIN - size),
            max(0, (self.height() - size) // 2),
            size, size,
        )

    def _apply_volume_icon(self) -> None:
        self._volume_button.setIcon(QIcon(_build_volume_pixmap(self._muted)))

    def _on_mute_toggled(self, checked: bool) -> None:
        self._muted = bool(checked)
        self._apply_volume_icon()
        self.mute_toggled.emit(self._muted)

    # ------------------------------------------------------------------ #
    # 几何
    # ------------------------------------------------------------------ #
    def sizeHint(self) -> QSize:
        return QSize(360, BAR_HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, BAR_HEIGHT)

    def _track_rect(self) -> QRectF:
        """轨道的矩形：左右留白，右端让出音量按钮那一段。"""
        left = float(TRACK_MARGIN)
        right = float(max(0, self.width() - TRACK_MARGIN))
        if not self._volume_button.isHidden():
            right -= VOLUME_BUTTON_SIZE + VOLUME_BUTTON_GAP
        width = max(1.0, right - left)
        center = self.height() / 2.0
        return QRectF(left, center - TRACK_HEIGHT / 2.0, width, TRACK_HEIGHT)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._volume_button.setGeometry(self._volume_button_geometry())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 隐藏期间的 resizeEvent 会被 Qt 攒着 —— 显示前再摆一次，保证按钮位置
        # 与 ``volume_button_rect()`` 算出来的一致（音量条的锚点靠它）。
        self._volume_button.setGeometry(self._volume_button_geometry())
        super().showEvent(event)

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            track = self._track_rect()
            radius = TRACK_HEIGHT / 2.0

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(TRACK_COLOR)
            painter.drawRoundedRect(track, radius, radius)

            filled_width = track.width() * self._position
            if filled_width > 0.0:
                painter.setBrush(FILL_COLOR)
                painter.drawRoundedRect(
                    QRectF(track.left(), track.top(),
                           filled_width, track.height()),
                    radius, radius,
                )

            painter.setBrush(KNOB_COLOR)
            painter.drawEllipse(
                QPointF(track.left() + filled_width, track.center().y()),
                KNOB_RADIUS, KNOB_RADIUS,
            )
        finally:
            painter.end()

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._seek_to(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._seek_to(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _seek_to(self, x: float) -> None:
        """把横向坐标换成 ``0.0``–``1.0`` 并请外部跳转（本控件不改自己的位置）。"""
        track = self._track_rect()
        if track.width() <= 0.0:
            return
        ratio = _clamp_unit((x - track.left()) / track.width())
        self.seek_requested.emit(ratio)


def _clamp_unit(value: object) -> float:
    """把任意数值夹到 ``0.0``–``1.0``（脏数据 / NaN 视为 ``0.0``）。"""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return max(0.0, min(1.0, number))
