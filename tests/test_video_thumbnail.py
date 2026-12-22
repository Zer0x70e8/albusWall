# test_video_thumbnail: 视频缩略图（抽帧 → 永久失败标记的清理）。

"""视频从"不缩略"变成"抽一帧"之后的四层契约：

1. **抽帧工具**（``utils/video.py``）：找得到 ffmpeg 就出帧、找不到抛
   :class:`FfmpegUnavailable`（**可重试**）、抽不出帧抛 :class:`VideoFrameError`
   （**永久失败**）；
2. **渲染器**（``service/thumbnail/renderer.py``）：视频按 spec 出多规格图，
   长边压在最大 spec 上；两种异常分得清；
3. **失败分类**：环境类（没装 ffmpeg）不进永久失败路径 —— 否则一台没装的机器
   会把整库视频一次烧成"永远失败"；
4. **代次迁移**：渲染能力变了之后，上一版留下的 fail 标记必须被清掉，否则
   视频永远短路（``ThumbnailStorage.sync_render_generation``）。

抽帧用例需要本机有可用 ffmpeg（系统装的或 ``imageio-ffmpeg`` 自带的），
没有就 skip —— 被测的是"有工具时对不对"，不是"这台机器装没装"。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from albuswall.utils import video as video_util
from albuswall.utils.video import (
    FfmpegUnavailable,
    VideoFrameError,
    extract_frame,
    ffmpeg_executable,
    has_ffmpeg,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 夹具：一个小 mp4（本机没有 ffmpeg 就 skip 整组）
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def clip(tmp_path_factory) -> Path:
    """用 ffmpeg 现造一个 2 秒的小视频（不往仓库里放二进制）。"""
    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    out = tmp_path_factory.mktemp("video") / "clip.mp4"
    subprocess.run(
        [ffmpeg_executable(), "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10",
         "-t", "2", "-pix_fmt", "yuv420p", str(out)],
        check=True, capture_output=True,
    )
    assert out.is_file() and out.stat().st_size > 0
    return out


@pytest.fixture(scope="module")
def specs():
    from albuswall.common.enums import ThumbSpec

    return {ThumbSpec.SMALL: 128, ThumbSpec.MEDIUM: 512, ThumbSpec.LARGE: 1024}


# --------------------------------------------------------------------------- #
# 1. 抽帧工具
# --------------------------------------------------------------------------- #
def test_the_environment_variable_wins(monkeypatch) -> None:
    """``ALBUSWALL_FFMPEG`` 显式指定就照它说的来（指错了是配置问题，不猜）。"""
    monkeypatch.setenv(video_util.FFMPEG_ENV, "/custom/path/ffmpeg")
    assert ffmpeg_executable() == "/custom/path/ffmpeg"


def test_a_missing_tool_is_an_environment_error(monkeypatch) -> None:
    """找不到 ffmpeg：可重试的 :class:`FfmpegUnavailable`，不是"文件坏了"。"""
    monkeypatch.setattr(video_util, "ffmpeg_executable", lambda: None)
    with pytest.raises(FfmpegUnavailable):
        extract_frame("whatever.mp4")
    assert has_ffmpeg() is False


def test_a_frame_comes_out_at_the_requested_edge(clip: Path) -> None:
    frame = extract_frame(clip, max_edge=160)
    try:
        assert frame.mode == "RGB"
        assert max(frame.size) == pytest.approx(160, abs=2)
        # 等比：320x180 → 长边 160
        assert frame.size[0] > frame.size[1]
    finally:
        frame.close()


def test_seeking_to_zero_also_works(clip: Path) -> None:
    frame = extract_frame(clip, at=0.0, max_edge=128)
    try:
        assert frame.mode == "RGB"
    finally:
        frame.close()


def test_a_broken_file_yields_a_permanent_frame_error(tmp_path: Path) -> None:
    """ffmpeg 跑了但没帧 → :class:`VideoFrameError`（永久失败）。

    没有可用 ffmpeg 时这个用例没意义（抛的是环境异常），跳过。
    """
    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x00\x00\x18ftypmp4" + b"\x00" * 64)
    with pytest.raises(VideoFrameError):
        extract_frame(broken, at=0.0)


def test_an_audio_only_container_has_no_frame(tmp_path: Path) -> None:
    """只有音轨的文件也不是"环境问题"，是抽不出帧。"""
    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    audio = tmp_path / "audio.mp4"
    subprocess.run(
        [ffmpeg_executable(), "-v", "error",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         str(audio)],
        check=True, capture_output=True,
    )
    with pytest.raises(VideoFrameError):
        extract_frame(audio, at=0.0)


# --------------------------------------------------------------------------- #
# 2. 渲染器
# --------------------------------------------------------------------------- #
def test_the_renderer_renders_every_spec_for_a_video(clip: Path, specs) -> None:
    from albuswall.service.thumbnail.renderer import render

    imgs = render(clip, specs)
    try:
        assert set(imgs) == set(specs)
        for spec, img in imgs.items():
            assert max(img.size) <= specs[spec]
            assert img.mode in ("RGB", "RGBA")
    finally:
        for img in imgs.values():
            img.close()


def test_the_video_frame_is_capped_by_the_largest_spec(clip: Path, specs) -> None:
    """抽帧时就压在最大 spec 上（4K 源不该整张解码进内存）。"""
    from albuswall.service.thumbnail.renderer import render

    imgs = render(clip, specs)
    try:
        assert max(imgs[next(iter(specs))].size) <= 128
        assert max(imgs[list(specs)[-1]].size) <= 1024
    finally:
        for img in imgs.values():
            img.close()


def test_the_plan_says_video_is_thumbnailable_but_not_previewable() -> None:
    from albuswall.service.media import plan_for_suffix

    plan = plan_for_suffix(".mp4")
    assert plan.kind.value == "video"
    assert plan.can_thumbnail is True
    assert plan.can_preview is False


# --------------------------------------------------------------------------- #
# 3. 失败分类
# --------------------------------------------------------------------------- #
def test_the_two_failure_kinds_are_classified_differently() -> None:
    from albuswall.service.thumbnail.renderer import is_permanent_render_error

    # 内容问题 → 永久失败（不重试、写 fail 标记）
    assert is_permanent_render_error(VideoFrameError("no frame")) is True
    # 环境问题 → 可重试（绝不写 fail 标记，否则装好 ffmpeg 也不会重跑）
    assert is_permanent_render_error(FfmpegUnavailable("no tool")) is False


def test_a_render_without_ffmpeg_stays_retryable(clip: Path, specs, monkeypatch):
    from albuswall.service.thumbnail.renderer import (
        is_permanent_render_error,
        render,
    )

    monkeypatch.setattr(video_util, "ffmpeg_executable", lambda: None)
    with pytest.raises(FfmpegUnavailable) as excinfo:
        render(clip, specs)
    assert is_permanent_render_error(excinfo.value) is False


# --------------------------------------------------------------------------- #
# 4. 永久失败标记的代次迁移
# --------------------------------------------------------------------------- #
def _storage(root: Path):
    from albuswall.service.thumbnail.storage import ThumbnailStorage

    return ThumbnailStorage(root)


def _write_marker(root: Path, name: str) -> Path:
    marker = root / "fail" / f"{name}.png"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"")
    return marker


def test_the_generation_sync_clears_old_fail_markers(tmp_path: Path) -> None:
    """代次变了 → 旧标记清一遍（上一版对视频写下的"永远失败"必须失效）。"""
    from albuswall.service.thumbnail.renderer import RENDER_GENERATION

    storage = _storage(tmp_path)
    marker = _write_marker(tmp_path, "oldvideo")

    removed = storage.sync_render_generation(RENDER_GENERATION)

    assert removed == 1
    assert not marker.exists()
    # 代次记下来了：下一次启动不该再清
    assert (tmp_path / ".render-generation").read_text().strip() == str(
        RENDER_GENERATION)


def test_the_same_generation_does_nothing(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    storage.sync_render_generation(2)
    marker = _write_marker(tmp_path, "newvideo")

    assert storage.sync_render_generation(2) == 0
    assert marker.exists()          # 同代次：标记照旧留着（失败仍然算失败）


def test_clearing_markers_counts_only_files(tmp_path: Path) -> None:
    storage = _storage(tmp_path)
    _write_marker(tmp_path, "a")
    _write_marker(tmp_path, "b")
    (tmp_path / "fail" / "note.txt").write_text("x", encoding="utf-8")

    assert storage.clear_fail_markers() == 3
    assert storage.clear_fail_markers() == 0


def test_clearing_markers_without_a_fail_dir_is_a_no_op(tmp_path: Path) -> None:
    assert _storage(tmp_path).clear_fail_markers() == 0


def test_the_service_syncs_the_generation_on_start(tmp_path: Path) -> None:
    """``ThumbnailService.start()`` 是那次迁移的入口（失败也不拦启动）。"""
    from albuswall.service.thumbnail.service import ThumbnailService

    class _Task:
        def submit(self, *args, **kwargs):  # pragma: no cover - 不该被调用
            raise AssertionError("start() must not submit tasks")

    service = ThumbnailService(_Task(), object(), None)
    service._root = tmp_path                # 换个临时根，别碰真的缓存目录
    service._storage = _storage(tmp_path)
    marker = _write_marker(tmp_path, "oldvideo")

    service.start()

    assert not marker.exists()


# --------------------------------------------------------------------------- #
# 5. 视频元数据（导入期）
# --------------------------------------------------------------------------- #
def test_video_metadata_is_read_by_ffprobe(tmp_path: Path) -> None:
    """视频行的 ``width/height/taken_at/exif_json`` 现在填得上了。

    改造前只有 Pillow 那一个元数据入口（``parse_image_exif``），视频即使被
    放行也只会白跑一次 Pillow 拿回空结果 —— 库里留着 0×0 的视频行。
    """
    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    from albuswall.repositories.utils.exif import extract_video_metadata

    clip = tmp_path / "meta.mp4"
    subprocess.run(
        [ffmpeg_executable(), "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
         "-t", "1", "-pix_fmt", "yuv420p",
         "-metadata", "creation_time=2026-10-13T23:43:26.000000Z",
         str(clip)],
        check=True, capture_output=True,
    )

    meta = extract_video_metadata(clip)

    assert (meta["width"], meta["height"]) == (640, 360)
    # 时间戳去掉了时区与小数（与图片的 taken_at 同口径，才能混在一列里排序）
    assert meta["taken_at"] == "2026-10-13T23:43:26"
    payload = json.loads(meta["exif_json"])
    assert payload.get("duration") is not None
    assert (payload.get("video") or {}).get("width") == 640


def test_video_metadata_degrades_to_empty_on_a_broken_file(tmp_path: Path):
    from albuswall.repositories.utils.exif import extract_video_metadata

    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video at all")
    assert extract_video_metadata(broken) == {
        "width": 0, "height": 0, "taken_at": None, "exif_json": None,
    }


def test_the_importer_wrapper_keeps_the_four_tuple_contract(clip: Path):
    """导入侧只解包四元组（与图片那条路同一个契约）。"""
    from albuswall.service.importer.processing import _extract_video_metadata

    width, height, taken_at, exif_json = _extract_video_metadata(clip)
    assert width == 320 and height == 180
    assert taken_at is None or isinstance(taken_at, str)
    assert exif_json is None or isinstance(exif_json, str)
