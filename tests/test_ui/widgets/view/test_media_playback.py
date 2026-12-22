# test_media_playback: MediaViewer 真的放视频（QtMultimedia）这一层的契约。

"""视频从"一帧静图"变成"能播"之后，押这几条：

1. **能力探测**：``MediaViewer.supports_playback()`` 反映环境有没有 QtMultimedia
   （缺它时调用方退回去显示静帧，不是崩）；
2. **播放**：``play_video(path)`` 之后确实在放 —— 时长读得到、位置在走、
   解出来的帧进了视图（``_video_image`` 非空、``QImage`` 尺寸对得上）；
3. **控制条接线**：进度条的 0..1 = ``position / duration``；拖进度条会真的
   ``setPosition``；音量 / 静音落到 ``QAudioOutput``；
4. **换资产**：``set_pixmap`` / ``stop_video`` 会把播放停掉并松开文件
   （否则声音会跟着上一张资产响下去）。

抽帧那一路（``tests/test_video_thumbnail.py``）是"没有播放器时的退路"，与这里
互不覆盖。整组需要本机有 ffmpeg（现造一个小 mp4）**且**装了 QtMultimedia，
缺任一个就 skip —— 被测的是"能播的时候对不对"。
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from albuswall.utils.video import ffmpeg_executable, has_ffmpeg

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _can_play() -> bool:
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    return MediaViewer.supports_playback()


@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    """一个 2 秒的小视频（音频轨也带上，方便测音量那一路）。"""
    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    out = tmp_path_factory.mktemp("playback") / "clip.mp4"
    subprocess.run(
        [ffmpeg_executable(), "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-t", "2", "-pix_fmt", "yuv420p", "-shortest", str(out)],
        check=True, capture_output=True,
    )
    assert out.is_file() and out.stat().st_size > 0
    return out


@pytest.fixture
def viewer(qapp):
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    if not _can_play():
        pytest.skip("no QtMultimedia in this environment")
    widget = MediaViewer()
    widget.resize(640, 400)
    widget.show()
    yield widget
    widget.stop_video()
    widget.close()
    qapp.processEvents()


def _pump(qapp, predicate, *, timeout_ms: int = 8000):
    """跑到 ``predicate()`` 为真（或超时）；返回最后那次的结果。"""
    from PySide6.QtTest import QTest

    waited = 0
    while waited < timeout_ms:
        qapp.processEvents()
        if predicate():
            return True
        QTest.qWait(50)
        waited += 50
    return bool(predicate())


# --------------------------------------------------------------- 能力探测 ----
def test_playback_support_is_reported_not_guessed(qapp) -> None:
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    support = MediaViewer.supports_playback()
    assert isinstance(support, bool)
    # 这个环境里 PySide6 装的是完整包（essentials + addons），所以应该是 True；
    # 万一将来换成精简装，这里的断言会提示"整组用例被 skip 了"。
    assert support is True


# ------------------------------------------------------------------- 播放 ----
def test_playing_a_video_delivers_frames_and_duration(viewer, clip, qapp) -> None:
    assert viewer.play_video(str(clip)) is True

    assert _pump(qapp, lambda: viewer.duration_ms() > 0 and _has_frame(viewer))
    assert viewer.has_video()
    assert viewer.video_path() == str(clip)
    # 建了播放器，进度条也自动装上了（不然用户连暂停都按不到）
    assert viewer.progress_bar is not None
    assert viewer.controls_visible()


def _has_frame(viewer) -> bool:
    frame = getattr(viewer, "_video_image", None)
    return frame is not None and not frame.isNull()


def test_the_position_walks_while_it_plays(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing() and viewer.duration_ms() > 0)

    first = viewer.position()
    assert _pump(qapp, lambda: viewer.position() > first)


def test_clicking_the_video_toggles_playback(viewer, clip, qapp) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing())

    QTest.mouseClick(viewer, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, QPoint(320, 200))
    assert _pump(qapp, lambda: not viewer.is_playing())

    QTest.mouseClick(viewer, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, QPoint(320, 200))
    assert _pump(qapp, lambda: viewer.is_playing())


def test_stopping_releases_the_video(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing())

    viewer.stop_video()

    assert viewer.has_video() is False
    assert viewer.video_path() == ""
    assert viewer.is_playing() is False
    assert viewer.controls_visible() is False


def test_switching_back_to_a_picture_stops_the_video(viewer, clip, qapp) -> None:
    """换资产 = 换内容：图片进来时播放必须停（否则声音跟着上一张走）。"""
    from PySide6.QtGui import QColor, QPixmap

    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing())

    pixmap = QPixmap(120, 80)
    pixmap.fill(QColor(10, 20, 30))
    viewer.set_pixmap(pixmap)

    assert viewer.has_video() is False
    assert viewer.is_playing() is False


def test_a_placeholder_stops_the_video_too(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing())

    viewer.set_placeholder("audio", "audio/mpeg")

    assert viewer.has_video() is False
    assert viewer.is_playing() is False


def test_play_video_refuses_when_playback_is_unavailable(qapp, monkeypatch):
    """没装 QtMultimedia：``play_video`` 老实返回 ``False``（不接受文件）。"""
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    monkeypatch.setattr(MediaViewer, "supports_playback",
                        staticmethod(lambda: False))
    viewer = MediaViewer()
    assert viewer.play_video("/whatever.mp4") is False
    assert viewer.has_video() is False


# ------------------------------------------------------------- 控制条接线 ----
def test_dragging_the_bar_seeks_the_player(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.is_playing() and viewer.duration_ms() > 0)

    bar = viewer.progress_bar
    bar.seek_requested.emit(0.5)
    assert _pump(qapp, lambda: viewer.position() > 0.3)


def test_the_volume_and_mute_reach_the_audio_output(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer._audio is not None)

    viewer.set_volume(0.25)
    assert viewer._audio.volume() == pytest.approx(0.25, abs=0.01)

    viewer.set_muted(True)
    assert viewer._audio.isMuted() is True

    # 用户按音量按钮（走进度条那条路）
    viewer.progress_bar.volume_button.click()
    assert viewer._audio.isMuted() is False
    assert viewer.is_muted() is False


def test_the_position_is_pushed_to_the_bar(viewer, clip, qapp) -> None:
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: viewer.duration_ms() > 0)

    viewer.set_position(0.4)

    assert viewer.progress_bar.position() == pytest.approx(0.4)


def test_a_frame_from_another_file_resets_the_view(viewer, clip, qapp) -> None:
    """换视频同换图片：缩放 / 平移复位（视图状态不跨资产）。"""
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: _has_frame(viewer))

    viewer.zoom_actual()
    assert viewer.effective_scale != pytest.approx(viewer._fit_scale())

    viewer.play_video(str(clip))          # 同一个文件：继续播，不复位
    viewer.stop_video()
    viewer.play_video(str(clip))

    assert _pump(qapp, lambda: _has_frame(viewer))
    assert viewer.offset().x() == 0.0


# ------------------------------------------------------------------ 键盘 ----
def test_the_detail_page_exposes_a_play_action_on_the_p_key(qapp, clip) -> None:
    """``detail.play`` 绑 ``P``（Space 归快速预览的退出，不能抢）。

    只查动作表 + 处理函数，不装全局调度器 —— 真实按键的端到端在
    ``tests/test_ui/window/`` 那一桶里（那里有窗口 + 调度器）。
    """
    from albuswall.ui.window.detail import Detail

    detail = Detail()
    try:
        ctx = detail.navigation_context()
        item = ctx.baseline.by_id("detail.play")
        assert item is not None
        assert [str(key) for key in item.keys] == ["P"]
        # 处理函数调得动（当前没有视频 → 返回 False，不抛）
        assert item.handler() is False
    finally:
        detail.deleteLater()


# ------------------------------------------------- 帧转换不在 GUI 线程上 ----
def test_frames_are_converted_on_a_worker_thread(viewer, clip, qapp) -> None:
    """贵的 ``toImage()`` 走 worker：专用池 1 个线程，串行 => 帧不乱序。

    这是"卡顿"那次修复的核心：转换要是留在 GUI 线程，2560×1600@120fps 的录屏
    一秒钟能吃掉 70% 的主线程预算（实测 6.4ms/帧）。
    """
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: _has_frame(viewer))

    pool = viewer._frame_thread_pool()
    assert pool.maxThreadCount() == 1


def test_frames_faster_than_max_fps_are_dropped(viewer, clip, qapp, monkeypatch):
    """限流：``MAX_FPS`` 之上的帧不进转换（显示器也画不了那么多）。"""
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    assert MediaViewer.MAX_FPS > 0
    calls: list[object] = []
    monkeypatch.setattr(viewer, "_start_frame_conversion",
                        lambda: calls.append(1))

    viewer._last_frame_at = time.monotonic()
    for _ in range(10):                     # 同一个瞬间连来 10 帧
        viewer._on_video_frame(object())

    assert calls == []                      # 全被限流丢掉

    viewer._last_frame_at = 0.0             # 时间过去了：这一帧该放行
    viewer._on_video_frame(object())
    assert calls == [1]


def test_a_late_frame_from_the_previous_video_is_dropped(viewer, clip, qapp):
    """换文件 / 停播之后，worker 里那份迟到的帧不许再贴上去。"""
    from PySide6.QtGui import QColor, QImage

    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: _has_frame(viewer))
    stale_generation = viewer._video_generation

    viewer.stop_video()
    image = QImage(64, 36, QImage.Format.Format_RGB32)
    image.fill(QColor(200, 30, 30))
    viewer._deliver_frame(image, stale_generation)

    assert viewer._video_image is None      # 迟到的帧被代次挡掉了


def test_hidden_view_burns_no_frames(viewer, clip, qapp) -> None:
    """控件不可见（详情页被盖住 / 切走）时一帧都不转 —— 声音照旧。"""
    viewer.play_video(str(clip))
    assert _pump(qapp, lambda: _has_frame(viewer))

    viewer.hide()
    qapp.processEvents()
    viewer._video_image = None              # 假装还没画过
    viewer._pending_frame = None
    for _ in range(20):
        viewer._on_video_frame(object())

    assert viewer._pending_frame is None     # 一帧都没接下来
