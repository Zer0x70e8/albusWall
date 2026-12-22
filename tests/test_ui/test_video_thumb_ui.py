# test_video_thumb_ui: 视频进缩略图链路之后，界面这两处跟着动的地方。

"""视频能出缩略图之后，界面上只有两件事变了，各押一条：

1. **生成期间的占位**（``ContentPresenter._wants_placeholder``）：视频虽然
   ``can_thumbnail`` 为真，但那一帧是异步来的 —— 期间要先画 ``VIDEO`` 占位；
   能缩略的**图片**仍然保持"空白 = 还没好"（不能把两种情况画成一样）；
2. **播放角标**（``AssetThumbDelegate``）：视频**有**缩略图时正中盖一枚三角
   角标（抽出来的一帧静图和照片长得一模一样）；没有缩略图时不盖 —— 那一格
   已经有占位了。

角标用**抓图采样**判定（同 ``test_asset_thumb_delegate.py``）：纯白缩略图 +
视频格子，看正中是不是被压暗了一圈。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QStyleOptionViewItem

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

CELL = 128


def _plan(*, kind: str, thumbnail: bool, preview: bool | None = None):
    """压缩版的 ``MediaPlan`` 替身（只带被测逻辑读的那几个字段）。

    ``preview`` 缺省按"只有图片能按图预览"给 —— 与真实的规格表一致。
    """
    from albuswall.common.media import MediaKind

    if preview is None:
        preview = kind == "image"
    return SimpleNamespace(
        kind=MediaKind(kind),
        can_thumbnail=thumbnail,
        can_preview=preview,
        placeholder=kind,
    )


# --------------------------------------------------------- 生成期间的占位 ----
def test_a_video_keeps_its_placeholder_while_the_frame_is_rendered() -> None:
    from albuswall.ui.presenter.content_presenter import ContentPresenter

    assert ContentPresenter._wants_placeholder(
        _plan(kind="video", thumbnail=True)) is True


def test_an_image_that_can_thumbnail_stays_blank() -> None:
    """能缩略的图片：空白表示"还没好"，不该被当成"没有"（不能被视频带跑）。"""
    from albuswall.ui.presenter.content_presenter import ContentPresenter

    assert ContentPresenter._wants_placeholder(
        _plan(kind="image", thumbnail=True)) is False


def test_anything_that_cannot_thumbnail_keeps_its_placeholder() -> None:
    from albuswall.ui.presenter.content_presenter import ContentPresenter

    for kind in ("image", "audio", "document", "unknown"):
        assert ContentPresenter._wants_placeholder(
            _plan(kind=kind, thumbnail=False)) is True, kind


# ------------------------------------------------------------- 播放角标 ----
def _index(*, media_kind: str | None, with_pixmap: bool):
    """只实现 ``data()`` 的假 index（角标判定只读 role）。"""
    from albuswall.ui.model.roles import ItemRole

    pixmap = QPixmap(CELL, CELL)
    pixmap.fill(QColor(255, 255, 255)) if with_pixmap else None

    class _Index:
        def data(self, role):
            if role == ItemRole.MediaKind:
                return media_kind
            if role == ItemRole.Pixmap:
                return pixmap if with_pixmap else None
            return None

    return _Index()


@pytest.fixture
def delegate(qapp):
    from albuswall.ui.delegate import AssetThumbDelegate

    return AssetThumbDelegate(padding=0, radius=0)


def _grab(delegate, model, row: int) -> QPixmap:
    canvas = QPixmap(CELL, CELL)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, CELL, CELL)
    delegate.paint(painter, option, model.index(row, 0))
    painter.end()
    return canvas


def _center_luma(pixmap: QPixmap) -> int:
    color = pixmap.toImage().pixelColor(CELL // 2, CELL // 2)
    return (color.red() + color.green() + color.blue()) // 3


def test_the_badge_is_judged_by_kind_and_a_real_pixmap(delegate) -> None:
    assert delegate._has_video_badge(
        _index(media_kind="video", with_pixmap=True)) is True
    # 没有缩略图 → 那一格有占位，不重复画角标
    assert delegate._has_video_badge(
        _index(media_kind="video", with_pixmap=False)) is False
    # 不是视频
    assert delegate._has_video_badge(
        _index(media_kind="image", with_pixmap=True)) is False
    # 类型还没查过：不知道就别画
    assert delegate._has_video_badge(
        _index(media_kind=None, with_pixmap=True)) is False


def test_a_video_cell_with_a_thumbnail_gets_a_darkened_center(qapp, delegate):
    """视频格子的正中被角标压暗；同一张图放在图片格子上则原样透出。"""
    from albuswall.ui.model import AssetEntry, AssetGridModel

    def white() -> QPixmap:
        pixmap = QPixmap(CELL, CELL)
        pixmap.fill(QColor(255, 255, 255))
        return pixmap

    model = AssetGridModel()
    model.set_entries([
        AssetEntry(uuid="clip", pixmap=white(), media_kind="video"),
        AssetEntry(uuid="shot", pixmap=white(), media_kind="image"),
    ])

    video_luma = _center_luma(_grab(delegate, model, 0))
    image_luma = _center_luma(_grab(delegate, model, 1))

    assert video_luma < 200          # 正中压了半透明圆底
    assert image_luma >= 250         # 图片格子一点没动


# --------------------------------------------------- 相册封面（视频封面） ----
class _Media:
    """只实现 ``plan_for_asset`` 的类型服务替身。"""

    def __init__(self, plan) -> None:
        self._plan = plan

    def plan_for_asset(self, _asset):
        return self._plan


class _Thumbs:
    """只实现封面用到的两个方法的缩略图服务替身。"""

    def __init__(self, path: str | None) -> None:
        self._path = path
        self.requested: list[str] = []

    def get_thumbnail_path(self, asset_uuid, _spec):
        return self._path

    def request(self, asset_uuid, **_kwargs):
        self.requested.append(str(asset_uuid))


class _View:
    """只实现封面解析两个方法的视图服务替身。"""

    def __init__(self, full_path: str | None) -> None:
        self._full_path = full_path

    def get_cover_asset(self, _album_uuid):
        return SimpleNamespace(uuid="cover-uuid")

    def get_cover_full_path(self, _album_uuid):
        return self._full_path


def _cover_presenter(*, plan, thumb_path, full_path):
    """一个只装了封面解析所需三个依赖的 ``AlbumPresenter``。

    走 ``__new__`` 而不是构造：这套逻辑只用到那三个服务，没必要为它拉整棵
    presenter 树（容器 / 窗口 / Qt 模型）。
    """
    from albuswall.ui.presenter.album_presenter import AlbumPresenter

    presenter = AlbumPresenter.__new__(AlbumPresenter)
    presenter._media = _Media(plan)
    presenter._thumb_service = _Thumbs(thumb_path)
    presenter._view_service = _View(full_path)
    return presenter


def test_a_video_cover_resolves_to_its_thumbnail_not_the_source() -> None:
    """视频封面：解原图只会空白（Qt 读不了容器格式），换成抽出来的那一帧。"""
    from albuswall.ui.presenter.album_presenter import AlbumPresenter

    fake = _cover_presenter(
        plan=_plan(kind="video", thumbnail=True),
        thumb_path="/thumbs/clip/x-large.png",
        full_path="/media/clip.mp4",
    )

    assert AlbumPresenter._resolve_cover_path(fake, "album-1") == (
        "/thumbs/clip/x-large.png")


def test_a_video_cover_asks_for_the_frame_when_it_is_missing() -> None:
    """帧还没生成：先请求一次，这次返回 ``None``（等 ``thumbnail_ready`` 回来）。"""
    from albuswall.ui.presenter.album_presenter import AlbumPresenter

    fake = _cover_presenter(
        plan=_plan(kind="video", thumbnail=True),
        thumb_path=None,
        full_path="/media/clip.mp4",
    )

    assert AlbumPresenter._resolve_cover_path(fake, "album-1") is None
    assert fake._thumb_service.requested == ["cover-uuid"]


def test_an_image_cover_still_resolves_to_the_source_file() -> None:
    """图片封面走老路（原图），不因为视频这条分支被带偏。"""
    from albuswall.ui.presenter.album_presenter import AlbumPresenter

    fake = _cover_presenter(
        plan=_plan(kind="image", thumbnail=True),
        thumb_path="/thumbs/shot/x-large.png",
        full_path="/media/shot.jpg",
    )

    assert AlbumPresenter._resolve_cover_path(fake, "album-1") == "/media/shot.jpg"


def test_without_a_media_service_the_cover_falls_back_to_the_old_behaviour():
    """类型服务缺席：退回改造前（一律原图），不擅自换文件。"""
    from albuswall.ui.presenter.album_presenter import AlbumPresenter

    fake = _cover_presenter(
        plan=_plan(kind="video", thumbnail=True),
        thumb_path="/thumbs/clip/x-large.png",
        full_path="/media/clip.mp4",
    )
    fake._media = None

    assert AlbumPresenter._resolve_cover_path(fake, "album-1") == "/media/clip.mp4"


# --------------------------------------------------- 详情页：抽一帧当大图 ----
def test_the_preview_source_is_decided_by_plan_and_the_tools(qapp, monkeypatch):
    """详情页大图的四分判断：原图 / **播视频** / 抽一帧 / 没有。

    优先级是「能真播就真播」：装了 QtMultimedia 就交给播放器，只有 ffmpeg 时
    退回一帧静图，两个都没有才是占位。判据里不许出现"假装能预览"的乐观分支。
    """
    from albuswall.ui.presenter import viewer_presenter as vp

    presenter = vp.ViewerPresenter.__new__(vp.ViewerPresenter)

    # 1) 装了 QtMultimedia + ffmpeg：视频真的播
    monkeypatch.setattr(vp, "has_ffmpeg", lambda: True)
    monkeypatch.setattr(vp.MediaViewer, "supports_playback",
                        staticmethod(lambda: True))
    assert presenter._preview_source(_plan(kind="image", thumbnail=True)) == (
        presenter.PREVIEW_IMAGE)
    assert presenter._preview_source(_plan(kind="video", thumbnail=True)) == (
        presenter.PREVIEW_PLAY)
    assert presenter._preview_source(_plan(kind="audio", thumbnail=False)) == (
        presenter.PREVIEW_NONE)
    # 类型服务缺席 / 还没查到：照旧按图片试（不能因为拿不到结论就显示不出来）
    assert presenter._preview_source(None) == presenter.PREVIEW_IMAGE

    # 2) 没有 QtMultimedia、只有 ffmpeg：退回一帧静图
    monkeypatch.setattr(vp.MediaViewer, "supports_playback",
                        staticmethod(lambda: False))
    assert presenter._preview_source(_plan(kind="video", thumbnail=True)) == (
        presenter.PREVIEW_FRAME)

    # 3) 两个都没有：占位
    monkeypatch.setattr(vp, "has_ffmpeg", lambda: False)
    assert presenter._preview_source(_plan(kind="video", thumbnail=True)) == (
        presenter.PREVIEW_NONE)


def test_the_loader_turns_a_video_into_a_picture(qapp, tmp_path):
    """``load_full(path, token, video_frame=True)`` 出的是抽帧的位图。"""
    import shutil

    from PySide6.QtTest import QTest

    from albuswall.utils.video import ffmpeg_executable, has_ffmpeg

    if not has_ffmpeg():
        pytest.skip("no usable ffmpeg on this machine")
    if shutil.which("ffmpeg") is None and ffmpeg_executable() is None:
        pytest.skip("no usable ffmpeg on this machine")

    clip = tmp_path / "clip.mp4"
    import subprocess

    subprocess.run(
        [ffmpeg_executable(), "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10",
         "-t", "2", "-pix_fmt", "yuv420p", str(clip)],
        check=True, capture_output=True,
    )

    from albuswall.ui.widgets.widget.image_loader import ImageLoader

    loader = ImageLoader()
    loaded: list[tuple[str, object]] = []
    loader.full_loaded.connect(lambda token, pixmap: loaded.append((token, pixmap)))

    # 先跑一张小图：把线程池热起来。冷池子里第一次起 worker 线程 + 起 ffmpeg
    # 在这个沙箱里要好几秒，热了之后同一个视频 1 秒内就回来 —— 这条用例测的是
    # "视频抽帧这条路的接线对不对"，不是"冷启动多慢"。
    from PIL import Image

    warmup = tmp_path / "warmup.jpg"
    Image.new("RGB", (64, 64), (9, 9, 9)).save(warmup)
    loader.load_full(str(warmup), "warmup")
    for _ in range(200):
        if loaded:
            break
        QTest.qWait(50)
    loaded.clear()

    loader.load_full(str(clip), "clip-token", video_frame=True)
    # 预算给宽一点：这台机器上"worker 线程里第一次起 ffmpeg"要好几秒
    # （主线程抽帧只要 0.07s —— 是环境特性，不是这条链路的性能问题），
    # 而这里要等的是"抽帧真的回来了"。
    for _ in range(400):                    # 最多等 20 秒
        if loaded:
            break
        QTest.qWait(50)

    assert loaded, "the loader never emitted full_loaded for the video"
    token, pixmap = loaded[0]
    assert token == "clip-token"
    assert not pixmap.isNull()
    assert pixmap.width() > 0 and pixmap.height() > 0
    loader.shutdown(1000)


def test_the_loader_reports_failure_when_no_tool_can_extract(qapp, tmp_path,
                                                             monkeypatch):
    """没有 ffmpeg：抽帧失败走 ``load_failed``（不会卡住等一张永远不来的图）。"""
    from PySide6.QtTest import QTest

    from albuswall.ui.widgets.widget.image_loader import ImageLoader
    from albuswall.utils import video as video_util

    clip = tmp_path / "fake.mp4"
    clip.write_bytes(b"\x00" * 128)
    monkeypatch.setattr(video_util, "ffmpeg_executable", lambda: None)

    loader = ImageLoader()
    failed: list[tuple[str, str]] = []
    loader.load_failed.connect(lambda token, path: failed.append((token, path)))

    loader.load_full(str(clip), "bad-token", video_frame=True)
    for _ in range(200):
        if failed:
            break
        QTest.qWait(50)

    assert failed and failed[0][0] == "bad-token"
    loader.shutdown(1000)
