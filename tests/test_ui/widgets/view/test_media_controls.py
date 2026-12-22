# test_media_controls: MediaProgressBar / MediaVolumeBar 两个子组件自己的行为。

"""两个控件条子组件的契约：

1. **级别由外部推**（``set_position`` / ``set_volume``）：夹到 ``0``–``1``，
   推的时候**不**发用户意图信号（那是回声，不是操作）；
2. **用户操作只发信号**：点 / 拖进度条发 ``seek_requested``、按音量按钮发
   ``mute_toggled``、点 / 滚音量条发 ``volume_changed``，控件自己不偷偷改状态；
3. **不吃键**：整条控件与音量按钮都 ``NoFocus`` —— 详情页的翻页 / 缩放键位
   归页面自己（见 ``ui/window/detail.py`` 的导航上下文），滑块不许截走。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def bar(qapp):
    from albuswall.ui.widgets.view.media_progress_bar import MediaProgressBar

    widget = MediaProgressBar()
    widget.resize(360, widget.sizeHint().height())
    return widget


@pytest.fixture
def volume_bar(qapp):
    from albuswall.ui.widgets.view.media_volume_bar import MediaVolumeBar

    widget = MediaVolumeBar()
    widget.resize(widget.sizeHint())
    return widget


def _click_x(widget, x: float, y: float | None = None):
    """在 ``widget`` 的 ``(x, y)`` 处真发一次左键点击（走 Qt 的完整派发）。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    QTest.mouseClick(
        widget,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(int(x), int(widget.height() / 2 if y is None else y)),
    )


# ------------------------------------------------------ MediaProgressBar ----
def test_position_starts_at_zero_and_is_clamped(bar) -> None:
    assert bar.position() == 0.0

    bar.set_position(0.4)
    assert bar.position() == pytest.approx(0.4)

    bar.set_position(9.0)
    assert bar.position() == 1.0

    bar.set_position(-3.0)
    assert bar.position() == 0.0

    bar.set_position("junk")
    assert bar.position() == 0.0


def test_pushing_a_position_does_not_emit_a_seek(bar) -> None:
    seen: list[float] = []
    bar.seek_requested.connect(seen.append)

    bar.set_position(0.6)

    assert seen == []


def test_clicking_the_track_asks_for_a_seek(bar) -> None:
    seen: list[float] = []
    bar.seek_requested.connect(seen.append)
    track = bar._track_rect()

    _click_x(bar, track.left() + track.width() * 0.25)

    assert len(seen) == 1
    assert seen[0] == pytest.approx(0.25, abs=0.02)


def test_a_track_click_does_not_move_the_knob_by_itself(bar) -> None:
    """控件不改自己的位置：位置以外部回声为准（否则"拖了却没生效"看不出来）。"""
    _click_x(bar, bar._track_rect().left() + bar._track_rect().width() * 0.8)

    assert bar.position() == 0.0


def test_the_volume_button_emits_mute_toggled(bar) -> None:
    seen: list[bool] = []
    bar.mute_toggled.connect(seen.append)

    bar.volume_button.click()
    assert seen == [True]
    assert bar.is_muted()

    bar.volume_button.click()
    assert seen == [True, False]
    assert not bar.is_muted()


def test_setting_mute_does_not_emit_mute_toggled(bar) -> None:
    seen: list[bool] = []
    bar.mute_toggled.connect(seen.append)

    bar.set_muted(True)

    assert seen == []
    assert bar.is_muted()
    assert bar.volume_button.isChecked()


def test_the_bar_and_its_volume_button_refuse_focus(bar) -> None:
    from PySide6.QtCore import Qt

    assert bar.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert bar.volume_button.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_the_volume_button_sits_inside_the_bar(bar) -> None:
    """音量按钮是进度条的一部分（音量条要锚在它上面）。"""
    rect = bar.volume_button_rect()

    assert bar.rect().contains(rect)
    assert rect.width() > 0 and rect.height() > 0


# -------------------------------------------------------- MediaVolumeBar ----
def test_volume_is_clamped_and_pushed_without_an_echo(volume_bar) -> None:
    seen: list[float] = []
    volume_bar.volume_changed.connect(seen.append)

    volume_bar.set_volume(1.5)
    assert volume_bar.volume() == 1.0

    volume_bar.set_volume(-1.0)
    assert volume_bar.volume() == 0.0

    assert seen == []


def test_the_wheel_asks_for_a_volume_change(volume_bar) -> None:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    seen: list[float] = []
    volume_bar.volume_changed.connect(seen.append)
    volume_bar.set_volume(0.5)

    volume_bar.wheelEvent(QWheelEvent(
        QPointF(5.0, 5.0), QPointF(5.0, 5.0),
        QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    ))

    assert len(seen) == 1
    assert seen[0] > 0.5


def test_clicking_near_the_top_asks_for_more_volume(volume_bar) -> None:
    seen: list[float] = []
    volume_bar.volume_changed.connect(seen.append)
    volume_bar.set_volume(0.2)

    _click_x(volume_bar, volume_bar.width() / 2.0, 2.0)

    assert len(seen) == 1
    assert seen[0] > 0.8


def test_the_volume_bar_refuses_focus(volume_bar) -> None:
    from PySide6.QtCore import Qt

    assert volume_bar.focusPolicy() == Qt.FocusPolicy.NoFocus
