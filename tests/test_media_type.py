# test_media_type: 资产类型只有一处定义 —— 枚举 + 规格表 + 魔数 + 处置计划。

"""这个模块钉住**资产类型**这套东西的四层契约。

=====================  ================================================
层                     模块
=====================  ================================================
大类型 / 格式枚举       ``common/media/formats.py``（根枚举 + 派生子枚举）
后缀 / 能力规格表      同上（``FormatSpec``，**唯一**的能力声明处）
魔数（按内容判断）      ``common/media/magic.py``
"怎么办"（处置计划）    ``service/media``（``MediaPlan`` / ``MediaTypeService``）
=====================  ================================================

四件必须成立的事：

1. **枚举是树**：派生子枚举的成员 ``isinstance(…, AssetFormat)`` 为真，值就是
   MIME（能直接落 ``assets.mime_type``），能力按**格式**声明而不是按大类拍脑袋；
2. **按内容判断**：后缀写着 ``.png`` 其实是 JPEG 的文件要被认成 JPEG；
3. **未知是一种结论**：认不出的格式 ``can_thumbnail`` / ``can_preview`` 都是
   ``False``，占位是 ``unknown`` —— 不去试解码器；
4. **一处决定，多处执行**：缩略图链路、界面预览、导入链路、界面下拉候选、
   exif 解析用的都是这同一份数据（本模块用"派生关系"把它们钉死）。
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from albuswall.common.media import (
    ALL_FORMATS,
    FORMAT_SPECS,
    MIME_INDEX,
    SUFFIX_INDEX,
    AssetFormat,
    AudioFormat,
    DocumentFormat,
    ImageFormat,
    MediaKind,
    UnknownFormat,
    VideoFormat,
    detect_file,
    format_for_mime,
    format_for_path,
    format_for_suffix,
    formats_of,
    kind_for_mime,
    kind_for_suffix,
    known_suffixes,
    match_format,
    match_mime,
    suffixes_of,
)
from albuswall.service.media import (
    OCTET_STREAM,
    MediaPlan,
    MediaTypeService,
    plan_for_asset,
    plan_for_file,
    plan_for_head,
    plan_for_mime,
    plan_for_path,
    plan_for_suffix,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ============================================================
# 1. 枚举树：根枚举 + 派生子枚举
# ============================================================
def test_every_sub_enum_member_is_an_asset_format():
    """派生子枚举的成员必须**也是**根枚举的实例（正常处理的前提）。"""
    for enum_cls in (ImageFormat, VideoFormat, AudioFormat,
                     DocumentFormat, UnknownFormat):
        for member in enum_cls:
            assert isinstance(member, AssetFormat)
            assert isinstance(member, str)  # 能直接进 SQL / JSON / 日志


def test_format_value_is_the_canonical_mime():
    """成员的字符串值 = 规范 MIME（``assets.mime_type`` 里那个字符串）。"""
    for fmt in ALL_FORMATS:
        assert fmt.value == fmt.mime
        assert str(fmt) == fmt.mime
        assert f"{fmt}" == fmt.mime
        assert MIME_INDEX[fmt.mime] is fmt


def test_kind_follows_the_sub_enum_not_the_name():
    """大类型按**子枚举**归类，不靠成员名猜。"""
    assert ImageFormat.PNG.kind is MediaKind.IMAGE
    assert VideoFormat.MP4.kind is MediaKind.VIDEO
    assert AudioFormat.MP3.kind is MediaKind.AUDIO
    assert DocumentFormat.PDF.kind is MediaKind.DOCUMENT
    assert UnknownFormat.UNKNOWN.kind is MediaKind.UNKNOWN


def test_capabilities_are_declared_per_format_not_per_kind():
    """能力是**逐格式**的：同为图片，能力可以完全不同。"""
    # Pillow 能解码、Qt 也认
    assert ImageFormat.JPEG.can_thumbnail and ImageFormat.JPEG.can_preview
    # Pillow 能读合成图，Qt 读不了
    assert ImageFormat.PSD.can_thumbnail and not ImageFormat.PSD.can_preview
    # Qt 装插件能画，Pillow 完全不能
    assert ImageFormat.SVG.can_preview and not ImageFormat.SVG.can_thumbnail
    # 两边都不行
    assert not ImageFormat.HEIC.can_thumbnail
    assert not ImageFormat.HEIC.can_preview
    # 视频：能抽帧做缩略图（ffmpeg），但界面**不能**按图预览（QImageReader 读不了 mp4）
    for fmt in formats_of(MediaKind.VIDEO):
        assert fmt.can_thumbnail, fmt
        assert not fmt.can_preview, fmt
    # 音频 / 文档：一律不缩略不预览（本项目只识别，不解码）
    for fmt in formats_of(MediaKind.AUDIO, MediaKind.DOCUMENT):
        assert not fmt.can_thumbnail, fmt
        assert not fmt.can_preview, fmt


def test_every_format_has_a_spec_and_no_spec_is_orphaned():
    """规格表与枚举双向对齐（新增格式忘了写规格会在 import 期就炸）。"""
    assert set(FORMAT_SPECS) == set(ALL_FORMATS)
    assert len(SUFFIX_INDEX) == len(
        {s for fmt in ALL_FORMATS for s in fmt.suffixes})


def test_suffix_index_is_unique_and_case_insensitive():
    """一个后缀只指向一个格式；大小写 / 前导点 / 通配写法都归一。"""
    assert SUFFIX_INDEX[".jpg"] is ImageFormat.JPEG
    assert format_for_suffix("JPG") is ImageFormat.JPEG
    assert format_for_suffix(".JPG") is ImageFormat.JPEG
    assert format_for_suffix("*.jpg") is ImageFormat.JPEG
    assert format_for_suffix("") is None
    assert format_for_suffix(None) is None
    assert format_for_path("/a/b/c.MP4") is VideoFormat.MP4
    assert format_for_path("no-extension") is None


def test_mime_lookup_normalizes_parameters_and_case():
    assert format_for_mime("IMAGE/JPEG; q=1") is ImageFormat.JPEG
    assert format_for_mime("  image/png  ") is ImageFormat.PNG
    assert format_for_mime("image/x-not-a-real-format") is None
    assert format_for_mime(None) is None


def test_kind_falls_back_to_the_mime_top_level():
    """没收录的 MIME 也能说清大类（只是两种能力都是 False）。"""
    assert kind_for_mime("image/x-canon-cr2") is MediaKind.IMAGE
    assert kind_for_mime("video/x-whatever") is MediaKind.VIDEO
    assert kind_for_mime("application/octet-stream") is MediaKind.UNKNOWN
    assert kind_for_mime("") is MediaKind.UNKNOWN
    assert kind_for_mime(None) is MediaKind.UNKNOWN
    assert kind_for_suffix(".jpg") is MediaKind.IMAGE
    assert kind_for_suffix(".nope") is MediaKind.UNKNOWN


def test_common_formats_are_covered():
    """常见格式都在表里（别再出现"下拉里有、exif 里没有"）。"""
    images = set(suffixes_of(MediaKind.IMAGE))
    for suffix in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
                   ".tif", ".tiff", ".ico", ".heic", ".avif", ".svg", ".psd"):
        assert suffix in images, suffix
    videos = set(suffixes_of(MediaKind.VIDEO))
    for suffix in (".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".wmv",
                   ".mpeg", ".mpg"):
        assert suffix in videos, suffix
    audios = set(suffixes_of(MediaKind.AUDIO))
    for suffix in (".mp3", ".flac", ".wav", ".ogg", ".opus", ".aac", ".m4a"):
        assert suffix in audios, suffix
    assert ".pdf" in set(suffixes_of(MediaKind.DOCUMENT))
    # 不带 kinds 的写法 = 全部已知格式（不含 UNKNOWN）
    assert UnknownFormat.UNKNOWN not in formats_of()
    assert ".png" in known_suffixes()


# ============================================================
# 2. 魔数：按内容判断，后缀对不上也认对
# ============================================================
#: 每种格式的头部样本（只写够触发识别的那几个字节）。
_HEADERS: dict[AssetFormat, bytes] = {
    ImageFormat.JPEG: b"\xff\xd8\xff\xe0\x00\x10JFIF",
    ImageFormat.PNG: b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
    ImageFormat.GIF: b"GIF89a\x01\x00\x01\x00",
    ImageFormat.WEBP: b"RIFF\x24\x00\x00\x00WEBPVP8 ",
    ImageFormat.BMP: b"BM\x8a\x00\x00\x00\x00\x00",
    ImageFormat.TIFF: b"II*\x00\x08\x00\x00\x00",
    ImageFormat.ICO: b"\x00\x00\x01\x00\x01\x00",
    ImageFormat.HEIC: b"\x00\x00\x00\x18ftypheic",
    ImageFormat.AVIF: b"\x00\x00\x00\x1cftypavif",
    ImageFormat.SVG: b"<?xml version='1.0'?><svg xmlns='...'>",
    ImageFormat.PSD: b"8BPS\x00\x01",
    VideoFormat.MP4: b"\x00\x00\x00\x18ftypisom",
    VideoFormat.QUICKTIME: b"\x00\x00\x00\x14ftypqt  ",
    VideoFormat.MATROSKA: b"\x1a\x45\xdf\xa3" + b"\x00" * 16 + b"matroska",
    VideoFormat.WEBM: b"\x1a\x45\xdf\xa3" + b"\x00" * 16 + b"webm",
    VideoFormat.AVI: b"RIFF\x24\x00\x00\x00AVI LIST",
    VideoFormat.FLV: b"FLV\x01\x05\x00\x00\x00\x09",
    VideoFormat.WMV: b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\x00\x00",
    VideoFormat.MPEG: b"\x00\x00\x01\xba\x44\x00",
    AudioFormat.MP3: b"ID3\x03\x00\x00\x00\x00\x00\x00",
    AudioFormat.FLAC: b"fLaC\x00\x00\x00\x22",
    AudioFormat.WAV: b"RIFF\x24\x00\x00\x00WAVEfmt ",
    AudioFormat.OGG: b"OggS\x00\x02\x00\x00",
    AudioFormat.M4A: b"\x00\x00\x00\x14ftypM4A ",
    DocumentFormat.PDF: b"%PDF-1.4\n",
}


@pytest.mark.parametrize("fmt,head", sorted(
    _HEADERS.items(), key=lambda pair: str(pair[0].value)))
def test_magic_recognizes_each_format_by_content(fmt, head):
    assert match_format(head) is fmt
    assert match_mime(head) == fmt.mime


def test_magic_matches_any_version():
    """版本 / 层 / 保护位变了照样认得（"任意版本"的写法）。"""
    # MP3 帧头：0xFFE0 掩码只比对 11 个同步位
    for second in (0xFB, 0xF3, 0xF2, 0xFA, 0xE3):
        head = bytes([0xFF, second, 0x90, 0x00])
        assert match_mime(head) == AudioFormat.MP3.mime, hex(second)
    # ISOBMFF 的 minor version（偏移 8 起的 4 字节）随便改
    assert match_mime(b"\x00\x00\x00\x18ftypmp42") == VideoFormat.MP4.mime
    assert match_mime(b"\x00\x00\x00\x18ftypisom\xff\xff\xff\xff") == (
        VideoFormat.MP4.mime)
    # TIFF 两个字节序都要认
    assert match_mime(b"II*\x00") == ImageFormat.TIFF.mime
    assert match_mime(b"MM\x00*") == ImageFormat.TIFF.mime


def test_magic_prefers_the_specific_brand_over_the_generic_one():
    """``ftypheic`` / ``ftypM4A`` 必须排在笼统的 ``ftyp`` 之前。"""
    assert match_format(b"\x00\x00\x00\x18ftypheic") is ImageFormat.HEIC
    assert match_format(b"\x00\x00\x00\x18ftypisom") is VideoFormat.MP4
    assert match_format(b"\x00\x00\x00\x14ftypM4A ") is AudioFormat.M4A


def test_magic_returns_none_for_unknown_content():
    assert match_format(b"") is None
    assert match_mime(b"\x01\x02\x03\x04\x05") is None
    assert match_mime(b"just some text") is None


def test_detect_file_reads_content_not_the_name(tmp_path: Path):
    """后缀写着 .png、内容其实是 JPEG —— 按内容认成 JPEG。"""
    lying = tmp_path / "screenshot.png"
    lying.write_bytes(_HEADERS[ImageFormat.JPEG] + b"\x00" * 16)
    assert detect_file(lying) is ImageFormat.JPEG
    # 同一条路径按名字看会得到 PNG（这就是"只看后缀"的代价）
    assert format_for_path(lying) is ImageFormat.PNG


def test_detect_file_on_missing_file_is_none(tmp_path: Path):
    assert detect_file(tmp_path / "nope.bin") is None


# ============================================================
# 3. 处置计划：一处决定"能不能缩略 / 能不能预览 / 画什么占位"
# ============================================================
def test_plan_for_known_mime():
    plan = plan_for_mime("image/png")
    assert plan.kind is MediaKind.IMAGE
    assert plan.format is ImageFormat.PNG
    assert plan.mime == "image/png"
    assert plan.can_thumbnail and plan.can_preview
    assert plan.is_known
    assert plan.evidence == "mime"


def test_plan_carries_both_capabilities_separately():
    """PSD 能缩略不能预览、SVG 能预览不能缩略 —— 别拿一个当另一个用。"""
    psd = plan_for_suffix(".psd")
    assert psd.can_thumbnail and not psd.can_preview
    svg = plan_for_suffix(".svg")
    assert svg.can_preview and not svg.can_thumbnail
    # 视频是第三个例子：能缩略（抽帧）、不能预览（Qt 读不了容器格式）
    video = plan_for_mime("video/mp4")
    assert video.can_thumbnail and not video.can_preview
    assert video.placeholder == "video"


def test_unknown_format_is_a_conclusion_not_an_exception():
    plan = plan_for_mime("application/octet-stream")
    assert plan.kind is MediaKind.UNKNOWN
    assert plan.format is UnknownFormat.UNKNOWN
    assert not plan.can_thumbnail and not plan.can_preview
    assert plan.placeholder == "unknown"
    assert plan.is_unknown
    assert plan.mime == OCTET_STREAM


def test_unknown_mime_still_reports_the_broad_kind():
    """``image/x-weird``：大类说得清，能力一个都没有。"""
    plan = plan_for_mime("image/x-canon-cr2")
    assert plan.kind is MediaKind.IMAGE
    assert plan.placeholder == "image"
    assert not plan.can_thumbnail and not plan.can_preview
    assert plan.is_unknown


def test_plan_for_head_prefers_content_over_suffix():
    """后缀和内容对不上：内容赢。"""
    plan = plan_for_head(
        _HEADERS[VideoFormat.MP4], suffix=".png")
    assert plan.format is VideoFormat.MP4
    assert plan.kind is MediaKind.VIDEO
    # 能力跟着**内容**走：这是视频 → 能缩略（抽帧）、不能按图预览
    assert plan.can_thumbnail is True
    assert plan.can_preview is False
    assert plan.evidence == "magic"


def test_plan_for_head_falls_back_to_suffix_then_mime():
    unknown = plan_for_head(b"\x01\x02\x03", suffix=".png")
    assert unknown.format is ImageFormat.PNG
    assert unknown.evidence == "suffix"
    by_mime = plan_for_head(b"\x01\x02\x03", mime="image/webp")
    assert by_mime.format is ImageFormat.WEBP
    assert by_mime.evidence == "mime"
    nothing = plan_for_head(b"", suffix=".nope", mime="nope/nope")
    assert nothing.format is UnknownFormat.UNKNOWN
    assert nothing.is_unknown


def test_plan_for_file_probes_magic_and_can_be_turned_off(tmp_path: Path):
    lying = tmp_path / "clip.png"
    lying.write_bytes(_HEADERS[VideoFormat.MP4] + b"\x00" * 16)
    probed = plan_for_file(lying)
    assert probed.format is VideoFormat.MP4
    assert probed.can_thumbnail is True
    # probe=False：只看名字（零 IO）
    by_name = plan_for_file(lying, probe=False)
    assert by_name.format is ImageFormat.PNG
    assert by_name.can_thumbnail is True


def test_plan_for_file_on_missing_path_falls_back_to_suffix(tmp_path: Path):
    plan = plan_for_file(tmp_path / "gone.mp4")
    assert plan.format is VideoFormat.MP4
    assert plan.evidence == "suffix"


def test_plan_for_asset_prefers_mime_then_suffix():
    class Asset:
        def __init__(self, mime_type, file_path):
            self.mime_type = mime_type
            self.file_path = file_path

    assert plan_for_asset(Asset("image/jpeg", "x.png")).format is ImageFormat.JPEG
    # mime 认不出（老数据 / MAGIC_LAX 降级的 octet-stream）→ 后缀兜底
    fallback = plan_for_asset(
        Asset("application/octet-stream", "a/b/clip.webm"))
    assert fallback.format is VideoFormat.WEBM
    assert fallback.evidence == "suffix"
    # dict 也行（鸭子类型取字段）
    assert plan_for_asset(
        {"mime_type": "audio/flac"}).format is AudioFormat.FLAC
    # 什么都没有 → 未知
    assert plan_for_asset(Asset(None, None)).is_unknown


def test_plan_is_always_truthy_but_capabilities_are_explicit():
    """``if plan:`` 不能被误读成"能缩略" —— 未知计划也是真值。"""
    unknown = plan_for_mime(None)
    assert bool(unknown) is True
    assert unknown.can_thumbnail is False
    assert isinstance(unknown, MediaPlan)


# ============================================================
# 4. 服务壳：同一份数据，一处分发
# ============================================================
def test_service_answers_the_same_as_the_module_functions():
    service = MediaTypeService()
    for mime in ("image/png", "video/mp4", "application/pdf",
                 "image/x-weird", OCTET_STREAM, None):
        assert service.plan_for_mime(mime) == plan_for_mime(mime)
    assert service.plan_for_suffix(".jpg") == plan_for_suffix(".jpg")
    assert service.plan_for_path("a/b.mkv") == plan_for_path("a/b.mkv")
    assert service.plan_for_mime("image/png").can_thumbnail is True
    assert service.can_thumbnail(suffix=".psd") is True
    assert service.can_preview(suffix=".psd") is False
    assert service.kind_of(mime="video/webm") is MediaKind.VIDEO


def test_service_suffixes_come_from_the_same_table():
    service = MediaTypeService()
    assert service.suffixes() == known_suffixes()
    assert ".png" in service.suffixes(MediaKind.IMAGE)
    assert ".mp4" not in service.suffixes(MediaKind.IMAGE)
    assert ".pdf" in service.suffixes(MediaKind.DOCUMENT)


def test_service_is_self_describing():
    service = MediaTypeService()
    service.plan_for_mime("image/png")
    assert "cached_plans=1" in service.describe()
    assert "suffixes=" in f"{service:v}"


# ============================================================
# 5. 下游按同一份数据办事（派生关系，不再各写一份）
# ============================================================
def test_thumbnail_renderer_refuses_unsupported_media(tmp_path: Path):
    """缩略图链路：不在渲染链路里的格式不交给 Pillow 试，直接抛永久失败。

    用音频当例子 —— 视频**已经**进了渲染链路（抽帧，见
    :mod:`albuswall.utils.video`），不再是"不支持"的那一类。
    """
    from albuswall.common.enums import ThumbSpec
    from albuswall.service.thumbnail.renderer import (
        UnsupportedMediaError,
        is_permanent_render_error,
        render,
    )

    clip = tmp_path / "song.mp3"
    clip.write_bytes(b"ID3" + b"\x00" * 64)
    with pytest.raises(UnsupportedMediaError) as excinfo:
        render(clip, {ThumbSpec.SMALL: 128})
    assert excinfo.value.plan.kind is MediaKind.AUDIO
    # 这是"永久失败"：调用方据此写 fail 标记、不再重试
    assert is_permanent_render_error(excinfo.value) is True


def test_thumbnail_renderer_accepts_video_now(tmp_path: Path):
    """视频不再被"不支持"拒绝：能抽帧就出图，抽不出来是**另一类**永久失败。

    这里塞的是一个只有魔数的假 mp4（没有可解码的帧）：
    * 不再抛 ``UnsupportedMediaError``（格式本身是支持的）；
    * 抽不出帧 → ``VideoFrameError``，仍然是永久失败（重试没意义）。
    没有可用 ffmpeg 的机器上它是 ``FfmpegUnavailable`` —— **可重试**。
    """
    pytest.importorskip("PIL")
    from albuswall.common.enums import ThumbSpec
    from albuswall.service.thumbnail.renderer import (
        UnsupportedMediaError,
        is_permanent_render_error,
        render,
    )
    from albuswall.utils.video import FfmpegUnavailable, VideoFrameError

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(_HEADERS[VideoFormat.MP4] + b"\x00" * 64)
    try:
        render(clip, {ThumbSpec.SMALL: 128})
    except FfmpegUnavailable:
        pytest.skip("no usable ffmpeg on this machine")
    except VideoFrameError as exc:
        assert is_permanent_render_error(exc) is True
    except UnsupportedMediaError:  # pragma: no cover - 回归即失败
        pytest.fail("video is supported now; it must not be refused as unsupported")
    else:  # pragma: no cover - 假文件理论上抽不出帧
        pytest.fail("a fake mp4 cannot produce a frame")


def test_thumbnail_renderer_still_renders_real_images(tmp_path: Path):
    """正常的图片照旧出图（门控不该挡住该干的事）。"""
    pytest.importorskip("PIL")
    from PIL import Image

    from albuswall.common.enums import ThumbSpec
    from albuswall.service.thumbnail.renderer import render

    photo = tmp_path / "photo.png"
    Image.new("RGB", (64, 32), (200, 100, 50)).save(photo)
    result = render(photo, {ThumbSpec.SMALL: 32, ThumbSpec.MEDIUM: 64})
    assert set(result) == {ThumbSpec.SMALL, ThumbSpec.MEDIUM}
    assert result[ThumbSpec.SMALL].width == 32


def test_exif_supported_sets_are_derived_from_the_spec_table():
    """exif 的图片 / 视频后缀集合 = 规格表派生（不再手写一份）。"""
    from albuswall.repositories.utils.exif import (
        SUPPORTED_IMAGE_EXT,
        SUPPORTED_VIDEO_EXT,
    )

    expected_images = {
        suffix
        for fmt in formats_of(MediaKind.IMAGE)
        if fmt.can_thumbnail
        for suffix in fmt.suffixes
    }
    expected_videos = {
        suffix
        for fmt in formats_of(MediaKind.VIDEO)
        for suffix in fmt.suffixes
    }
    assert SUPPORTED_IMAGE_EXT == expected_images
    assert SUPPORTED_VIDEO_EXT == expected_videos
    # Pillow 读不了的图片不进图片解析器（SVG / HEIC / AVIF）
    assert SUPPORTED_IMAGE_EXT.isdisjoint({".svg", ".heic", ".avif"})


def test_ui_suffix_candidates_and_icon_suffixes_are_derived():
    """界面下拉候选与图标后缀同样派生自规格表。"""
    pytest.importorskip("PySide6")
    from albuswall.ui.delegate.trash_album_delegate import ICON_SUFFIXES
    from albuswall.ui.window.source.detail_widget import _DEFAULT_SUFFIXES

    assert set(_DEFAULT_SUFFIXES) == set(
        suffixes_of(MediaKind.IMAGE, MediaKind.VIDEO,
                    MediaKind.AUDIO, MediaKind.DOCUMENT))
    assert ICON_SUFFIXES == {
        suffix
        for fmt in formats_of(MediaKind.IMAGE)
        if fmt.can_preview
        for suffix in fmt.suffixes
    }


def test_placeholder_style_renders_the_caption_template():
    """占位文案口径：``{kind}`` 换成大类名，模板写坏了也不抛。"""
    pytest.importorskip("PySide6")
    from albuswall.ui.utils.media_placeholder import (
        DEFAULT_PLACEHOLDER_STYLE,
        PlaceholderStyle,
    )

    default = DEFAULT_PLACEHOLDER_STYLE
    for kind in MediaKind:
        # 默认模板就是 {kind}：枚举与字符串口径一致
        assert default.label_for(kind) == default.label_for(kind.value)
        assert default.label_for(kind) == kind.value
    # 自定义模板
    style = PlaceholderStyle(icon="/tmp/x.svg", text="no preview for {kind}")
    assert style.label_for("video") == "no preview for video"
    # 空模板 = 不画文案；空大类 = 不画
    assert PlaceholderStyle(text="").label_for("video") == ""
    assert default.label_for(None) == ""
    # 模板写坏了：退回大类名，不把异常甩到绘制路径上
    assert PlaceholderStyle(text="{nope}").label_for("video") == "video"
    assert PlaceholderStyle(text="{").label_for("audio") == "audio"
    # 两条都空 = 关掉占位
    assert PlaceholderStyle(icon="", text="").enabled is False
    assert PlaceholderStyle(icon="/a.svg").enabled is True
    assert PlaceholderStyle(text="{kind}").enabled is True


def test_importer_magic_uses_the_shared_table(tmp_path: Path):
    """导入链路的 ``detect_magic`` 走同一张表（不再自带一份）。"""
    from albuswall.service.importer.processing import detect_magic

    photo = tmp_path / "a.png"
    photo.write_bytes(_HEADERS[ImageFormat.PNG] + b"\x00" * 16)
    assert detect_magic(photo) == ImageFormat.PNG.mime

    clip = tmp_path / "b.mp4"
    clip.write_bytes(struct.pack(">I", 0x18) + b"ftypisom" + b"\x00" * 16)
    assert detect_magic(clip) == VideoFormat.MP4.mime

    junk = tmp_path / "c.bin"
    junk.write_bytes(b"\x01\x02\x03\x04")
    assert detect_magic(junk) is None
    assert detect_magic(tmp_path / "missing") is None


# ============================================================
# 6. 界面侧：占位是"一处决定、视图照画"
# ============================================================
def _qapp():
    """拿一个离屏 ``QApplication``（同 ``tests/test_ui/conftest.py`` 的口径）。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    return app if app is not None else QApplication([])


def test_asset_grid_model_carries_the_media_kind_role():
    """网格模型把大类型带进 role —— 委托靠它画占位，不用认识服务。"""
    _qapp()
    from albuswall.ui.model.asset_model import AssetGridModel
    from albuswall.ui.model.roles import ItemRole

    model = AssetGridModel()
    model.append_asset("a1", "clip.mp4")
    model.set_media_kind(0, "video")
    index = model.index(0, 0)
    assert index.data(int(ItemRole.MediaKind)) == "video"
    # 未知 / 还没查过：``None``（委托什么都不画，不会误画成"未知格式"）
    model.set_media_kind(0, None)
    assert index.data(int(ItemRole.MediaKind)) is None


def test_media_viewer_shows_and_clears_the_placeholder():
    """大图视图：占位由 presenter 传字符串进来，收到真图就自动撤掉。"""
    _qapp()
    from PySide6.QtGui import QPixmap

    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = MediaViewer()
    try:
        assert viewer.placeholder() is None
        viewer.set_placeholder("video", "video/mp4")
        assert viewer.placeholder() == ("video", "video/mp4")
        viewer.clear_placeholder()
        assert viewer.placeholder() is None
        viewer.set_placeholder("unknown", OCTET_STREAM)
        viewer.set_pixmap(QPixmap(4, 4))
        assert viewer.placeholder() is None
    finally:
        viewer.deleteLater()


def test_detail_window_exposes_the_placeholder_api():
    """详情页把占位口子暴露给 presenter（清图 + 设占位是一件事）。"""
    _qapp()
    pytest.importorskip("PySide6")
    from albuswall.ui.window.detail import Detail

    detail = Detail()
    try:
        detail.set_media_placeholder("audio", "audio/mpeg")
        assert detail.media_placeholder() == ("audio", "audio/mpeg")
        detail.clear_image()
        assert detail.media_placeholder() is None
    finally:
        detail.deleteLater()


# ============================================================
# 7. 占位外观可配置（配置器）—— 但"能不能预览"不可配置
# ============================================================
def test_placeholder_style_comes_from_the_config(monkeypatch):
    """``[ui] unsupported_media_icon`` / ``_text`` → ``PlaceholderStyle``。"""
    pytest.importorskip("PySide6")
    from albuswall.ui.presenter import theme as theme_module
    from albuswall.ui.presenter.media_placeholder import placeholder_style_from

    icon_file = "/tmp/my-placeholder.svg"

    class FakeConfig:
        unsupported_media_icon = "${path:icons}/${files:unsupported_media_icon}"
        unsupported_media_text = "no preview for {kind}"

    class FakeTheme:
        def icon(self, name):
            assert name == theme_module.PLACEHOLDER_ICON_KEY
            return Path(icon_file)

    monkeypatch.setattr(theme_module, "ThemeConfig", FakeConfig)
    style = placeholder_style_from(FakeTheme())
    assert style.icon == icon_file
    assert style.text == "no preview for {kind}"
    assert style.label_for("video") == "no preview for video"


def test_emptying_a_key_turns_that_half_of_the_placeholder_off(monkeypatch):
    """两条配置留空 = 关掉那一半；两条都空 = 完全关掉占位。"""
    pytest.importorskip("PySide6")
    from albuswall.ui.presenter import theme as theme_module
    from albuswall.ui.presenter.media_placeholder import placeholder_style_from

    class FakeTheme:
        def icon(self, name):  # 主题链找得到文件，但配置是空的
            return "/tmp/unsupported_media.svg"

    class NoIcon:
        unsupported_media_icon = "   "
        unsupported_media_text = "{kind}"

    monkeypatch.setattr(theme_module, "ThemeConfig", NoIcon)
    no_icon = placeholder_style_from(FakeTheme())
    # **空配置就是"不要图标"**：不能因为主题链找得到就把图标画回来
    assert no_icon.icon == ""
    assert no_icon.enabled is True            # 还有文案

    class NoText:
        unsupported_media_icon = "${path:icons}/${files:unsupported_media_icon}"
        unsupported_media_text = ""

    monkeypatch.setattr(theme_module, "ThemeConfig", NoText)
    no_text = placeholder_style_from(FakeTheme())
    assert no_text.text == ""
    assert no_text.label_for("video") == ""
    assert no_text.icon.endswith(".svg")

    class Neither:
        unsupported_media_icon = ""
        unsupported_media_text = ""

    monkeypatch.setattr(theme_module, "ThemeConfig", Neither)
    assert placeholder_style_from(FakeTheme()).enabled is False


def test_placeholder_style_never_raises_when_the_config_is_broken(monkeypatch):
    """配置读不出来（未装配 / 缺节点）时退回默认外观，不炸绘制路径。"""
    pytest.importorskip("PySide6")
    from albuswall.ui.presenter import media_placeholder as presenter_module
    from albuswall.ui.presenter import theme as theme_module
    from albuswall.ui.utils.media_placeholder import DEFAULT_PLACEHOLDER_STYLE

    class Exploding:
        @property
        def unsupported_media_icon(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(theme_module, "ThemeConfig", Exploding)
    assert presenter_module.placeholder_style(None) == DEFAULT_PLACEHOLDER_STYLE


def test_a_missing_case_shows_no_placeholder():
    """**只有**"类型不支持"才画占位；"图片不在"不画（这是硬约束）。"""
    _qapp()
    from PySide6.QtGui import QPixmap

    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = MediaViewer()
    try:
        # 1) 刚建出来：没有占位
        assert viewer.placeholder() is None
        # 2) 图片"不在"（pixmap 为 None / clear）：仍然没有占位
        viewer.set_pixmap(None)
        assert viewer.placeholder() is None
        viewer.clear()
        assert viewer.placeholder() is None
        # 3) 只有 presenter 明确说"这类资产预览不了"才设上
        viewer.set_placeholder("video", "video/mp4")
        assert viewer.placeholder() == ("video", "video/mp4")
        # 4) 真图到了：占位撤掉
        viewer.set_pixmap(QPixmap(8, 8))
        assert viewer.placeholder() is None
    finally:
        viewer.deleteLater()


def test_viewer_placeholder_style_is_pushed_not_read():
    """视图只接 presenter 推来的外观，自己也就不必读配置。"""
    _qapp()
    from albuswall.ui.utils.media_placeholder import PlaceholderStyle
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = MediaViewer()
    try:
        assert viewer.placeholder_style().icon == ""
        style = PlaceholderStyle(icon="/tmp/x.svg", text="nope {kind}")
        viewer.set_placeholder_style(style)
        assert viewer.placeholder_style() == style
        viewer.set_placeholder("audio", "audio/mpeg")
        # 换外观不影响"有没有占位"，只影响长什么样
        assert viewer.placeholder() == ("audio", "audio/mpeg")
        viewer.set_placeholder_style(None)
        assert viewer.placeholder_style().text == "{kind}"
    finally:
        viewer.deleteLater()


def test_detail_window_pushes_the_style_to_the_media_viewer():
    """详情页把外观转发给大图视图（它自己不读配置）。"""
    _qapp()
    from albuswall.ui.utils.media_placeholder import PlaceholderStyle
    from albuswall.ui.window.detail import Detail

    detail = Detail()
    try:
        style = PlaceholderStyle(icon="/tmp/x.svg", text="{kind}")
        detail.set_media_placeholder_style(style)
        assert detail.media_viewer.placeholder_style() == style
    finally:
        detail.deleteLater()


def test_placeholder_keys_are_declared_and_documented():
    """``[ui]`` 两条占位设置：声明默认值 + 图标键 + 设置页文案都在。"""
    pytest.importorskip("PySide6")
    from albuswall.common.constants.ui import ICON_KEYS
    from albuswall.ui.presenter.theme import (
        PLACEHOLDER_ICON_KEY,
        PLACEHOLDER_TEXT_EXPR,
    )
    from albuswall.ui.setting.entries import (
        SETTING_DESCRIPTIONS,
        SETTING_LABELS,
    )

    assert PLACEHOLDER_ICON_KEY == "unsupported_media_icon"
    assert PLACEHOLDER_ICON_KEY in ICON_KEYS
    assert PLACEHOLDER_TEXT_EXPR == "{kind}"
    for name in ("ui.unsupported_media_icon", "ui.unsupported_media_text"):
        assert name in SETTING_LABELS
        assert name in SETTING_DESCRIPTIONS


def test_the_placeholder_svg_ships_with_the_default_theme():
    """默认占位图 = 随包主题里那张哭脸的媒体文件（能被 Qt 解出来）。"""
    pytest.importorskip("PySide6")
    from albuswall.resources import get

    path = get("theme") / "icons" / "unsupported_media_icon.svg"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    # 是 SVG，而且是"媒体文件"（有播放三角）+ 哭脸（有泪滴）的样子
    assert "<svg" in text and "viewBox" in text
    assert "7fb3ff" in text.lower()          # 泪滴的淡蓝

    _qapp()
    from PySide6.QtGui import QIcon

    icon = QIcon(str(path))
    assert not icon.isNull()
    assert not icon.pixmap(64, 64).isNull()
