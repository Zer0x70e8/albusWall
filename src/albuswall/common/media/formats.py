#
"""资产格式的**唯一定义处**：根枚举、派生子枚举、后缀 / 能力规格表。

为什么需要这一层
================

在它之前，"这是什么东西"这件事散落在 6 处互不一致的后缀集合里 ——
``repositories/utils/exif.py`` 的 ``SUPPORTED_IMAGE_EXT`` /
``SUPPORTED_VIDEO_EXT``、``service/importer/processing.py`` 的魔数表、
``ui/window/source/detail_widget.py`` 的下拉候选、``ui/delegate/
trash_album_delegate.py`` 的 ``ICON_SUFFIXES``、``service/source/runtime/
scanning.py`` 与 ``service/importer/rules.py`` 各自的后缀归一。同一张照片
在导入路径上算图片、在下拉候选里没有、在缩略图路径上又"试试看"。

本模块只做一件事：**把格式声明成枚举，把后缀与能力挂在同一个规格表上**。
判断"该拿它怎么办"在 :mod:`albuswall.service.media`；读文件头在
:mod:`albuswall.common.media.magic`；本模块不做 IO。

三层结构
========

================  ====================================================
层                内容
================  ====================================================
``MediaKind``     大类型（图 / 视频 / 音频 / 文档 / 未知）——判行为时的粒度
``AssetFormat``   **根枚举**（无成员）：所有格式子枚举的共同父类
派生子枚举        ``ImageFormat`` / ``VideoFormat`` / ``AudioFormat`` /
                  ``DocumentFormat`` / ``UnknownFormat``
================  ====================================================

*"以资产格式为基本单位"* 的落点就是这里的 :class:`AssetFormat`：**枚举成员
的字符串值 = 规范 MIME**，所以它可以直接写进 ``assets.mime_type``（DB 里那个
字符串字段），也可以直接和 ``mimetypes.guess_type`` 的返回值比对；而"这个
格式能不能出缩略图 / 能不能在界面上预览"由 :class:`FormatSpec` 按**每个成员
单独**声明 —— 不是按大类拍脑袋（HEIC 是图片，但 Pillow 不认；PSD 是图片，
Qt 不认）。

派生子枚举"正常处理"
====================

:class:`AssetFormat` 自身不持有成员，因此可以被子枚举继承；子枚举成员
``isinstance(x, AssetFormat)`` 为真，``x.kind`` / ``x.suffixes`` /
``x.can_thumbnail`` 这些属性在基类里实现一次。新增格式只需要：

1. 在对应子枚举里加一行 ``NAME = "mime/type"``；
2. 在 :data:`_FORMAT_SPECS` 里加一行后缀与能力。

漏掉第 2 步会在 **import 期**直接炸（:func:`_build_indexes` 的双向校验），
不会变成"运行时某张图突然没缩略图"。

版本兼容
========

后缀表与魔数表都按"**任意版本**"收录：MIME 不带版本号，魔数只比对稳定的
魔数位（见 :mod:`albuswall.common.media.magic` 的说明），不比对版本字节。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

__all__ = [
    "ALL_FORMATS",
    "FORMAT_SPECS",
    "MIME_INDEX",
    "SUFFIX_INDEX",
    "AssetFormat",
    "AudioFormat",
    "DocumentFormat",
    "FormatSpec",
    "ImageFormat",
    "MediaKind",
    "UnknownFormat",
    "VideoFormat",
    "format_for_mime",
    "format_for_path",
    "format_for_suffix",
    "formats_of",
    "kind_for_mime",
    "kind_for_suffix",
    "known_suffixes",
    "normalize_mime",
    "normalize_suffix",
    "suffixes_of",
]


# ============================================================
# 大类型（根概念上的"类型"）
# ============================================================
class MediaKind(str, Enum):
    """资产大类型：决定**处理方式**的粒度（占位图标 / 能否缩略 / 能否预览）。

    ``UNKNOWN`` 不是异常而是**一种明确的结论**：认不出就是认不出，界面按
    "未知格式"画占位，而不是拿它去试 PIL / Qt 然后炸在别人栈里。

    ``str`` 混入是为了直接落库 / 进 JSON / 进日志；取值与 MIME 顶层域名
    一致（``image`` / ``video`` / ``audio``），``document`` 与 ``unknown``
    是本项目自己的两类。
    """

    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    DOCUMENT = "document"
    UNKNOWN = "unknown"


# ============================================================
# 根枚举：无成员，所以可以被继承
# ============================================================
class AssetFormat(str, Enum):
    """资产格式**根枚举**（不持有成员，只定义公共行为）。

    成员的字符串值恒为**规范小写 MIME**（如 ``"image/png"``），因此：

    * 直接写库：``assets.mime_type`` 就是 ``format.value``；
    * 直接比较：``mimetypes.guess_type()`` 的结果可直接查
      :func:`format_for_mime`；
    * 子枚举各自只管声明成员，行为（大类型 / 后缀 / 能力）在基类里实现。

    ``__str__`` 返回 MIME 而不是 ``"ImageFormat.PNG"``：本项目里这个枚举
    的使用场景几乎都是"和字符串打交道"（日志、DB、DTO），让默认的
    ``Enum.__str__`` 漏进日志只会让排查时多一次翻译。
    """

    def __str__(self) -> str:
        return str(self.value)

    def __format__(self, format_spec: str) -> str:
        return format(str(self.value), format_spec)

    @property
    def mime(self) -> str:
        """规范 MIME（= 枚举值）。"""
        return str(self.value)

    @property
    def kind(self) -> MediaKind:
        """所属大类型。"""
        return _KIND_BY_ENUM[type(self)]

    @property
    def spec(self) -> FormatSpec:
        """后缀与能力规格。"""
        return _FORMAT_SPECS[self]

    @property
    def suffixes(self) -> tuple[str, ...]:
        """该格式的后缀（小写、带前导点；无后缀为空元组）。"""
        return self.spec.suffixes

    @property
    def can_thumbnail(self) -> bool:
        """能不能生成缩略图（= 渲染链路认得它）。

        图片由 Pillow 解码，视频由 ffmpeg 抽一帧（见
        :mod:`albuswall.utils.video`）—— 判据是"这个格式能出图"，不是
        "Pillow 能不能解"。
        """
        return self.spec.thumbnail

    @property
    def can_preview(self) -> bool:
        """能不能在界面上按图预览（= Qt 的解码器认得它）。"""
        return self.spec.preview


# ============================================================
# 派生子枚举：一行一个格式，值 = 规范 MIME
# ============================================================
class ImageFormat(AssetFormat):
    """位图 / 矢量图格式。"""

    JPEG = "image/jpeg"
    PNG = "image/png"
    GIF = "image/gif"
    WEBP = "image/webp"
    BMP = "image/bmp"
    TIFF = "image/tiff"
    ICO = "image/x-icon"
    HEIC = "image/heic"
    AVIF = "image/avif"
    SVG = "image/svg+xml"
    PSD = "image/vnd.adobe.photoshop"


class VideoFormat(AssetFormat):
    """视频容器格式（**能抽帧做缩略图**，不做播放 / 时间轴解码）。

    能力口径：``thumbnail=True``（ffmpeg 抽一帧，见 :mod:`albuswall.utils.video`），
    ``preview=False``（详情页那块由 ``QImageReader`` 按图解码，读不了 mp4）。
    抽帧依赖外部 ffmpeg（系统装的或 ``imageio-ffmpeg`` 自带的）。
    """

    MP4 = "video/mp4"
    QUICKTIME = "video/quicktime"
    MATROSKA = "video/x-matroska"
    WEBM = "video/webm"
    AVI = "video/x-msvideo"
    FLV = "video/x-flv"
    WMV = "video/x-ms-wmv"
    MPEG = "video/mpeg"


class AudioFormat(AssetFormat):
    """音频格式（同上：只识别）。"""

    MP3 = "audio/mpeg"
    FLAC = "audio/flac"
    WAV = "audio/wav"
    OGG = "audio/ogg"
    OPUS = "audio/opus"
    AAC = "audio/aac"
    M4A = "audio/mp4"


class DocumentFormat(AssetFormat):
    """文档格式（同样只识别，用于"这类东西不是图"有个名字）。"""

    PDF = "application/pdf"


class UnknownFormat(AssetFormat):
    """认不出的格式。

    取值就用 ``application/octet-stream`` —— 这正是导入链路
    ``MAGIC_LAX`` 在认不出时写进 ``assets.mime_type`` 的那个字符串，所以
    "库里存的是 octet-stream" 与 "枚举里是 UNKNOWN" 天然对齐，不需要再做
    一次映射。
    """

    UNKNOWN = "application/octet-stream"


#: 子枚举清单；新增子枚举必须同时登记在这里（索引与校验都从它构造）。
_SUB_ENUMS: tuple[type[AssetFormat], ...] = (
    ImageFormat, VideoFormat, AudioFormat, DocumentFormat, UnknownFormat,
)

#: 子枚举 → 大类型。成员一律按子枚举归类，不靠名字猜。
_KIND_BY_ENUM: Mapping[type[AssetFormat], MediaKind] = {
    ImageFormat: MediaKind.IMAGE,
    VideoFormat: MediaKind.VIDEO,
    AudioFormat: MediaKind.AUDIO,
    DocumentFormat: MediaKind.DOCUMENT,
    UnknownFormat: MediaKind.UNKNOWN,
}


@dataclass(frozen=True, slots=True)
class FormatSpec:
    """一个格式的**规格**：后缀 + 两种能力。

    ``thumbnail`` / ``preview`` 分开是因为它们由**两套不同的解码器**实现：

    * ``thumbnail`` —— 渲染链路：图片走 :mod:`albuswall.utils.image`（Pillow），
      视频走 :mod:`albuswall.utils.video`（ffmpeg 抽一帧）；
    * ``preview``   —— 界面预览（:class:`QImageReader`，Qt 的 imageformats）。

    两者不重合：``PSD`` Pillow 能读出合成图、Qt 读不了；``SVG`` Qt 装了
    插件能画、Pillow 完全不能；视频能抽帧做缩略图、但界面的"大图"读不了它。
    默认都是 ``False`` —— "没说能就是不能"，新增格式时必须显式声明能力，
    不会默默被当成图片去试。
    """

    suffixes: tuple[str, ...] = ()
    thumbnail: bool = False
    preview: bool = False


# ============================================================
# 规格表：**唯一**的后缀 / 能力声明处
# ============================================================
#
# 只收"能说清楚自己是什么"的格式；解码能力一律保守（没说 False 就是没能力）。
_FORMAT_SPECS: Mapping[AssetFormat, FormatSpec] = {
    # ---- 位图：Pillow 能解码、Qt 也认 ----
    ImageFormat.JPEG: FormatSpec(
        (".jpg", ".jpeg", ".jpe", ".jfif"), thumbnail=True, preview=True),
    ImageFormat.PNG: FormatSpec(
        (".png", ".apng"), thumbnail=True, preview=True),
    ImageFormat.GIF: FormatSpec((".gif",), thumbnail=True, preview=True),
    ImageFormat.WEBP: FormatSpec((".webp",), thumbnail=True, preview=True),
    ImageFormat.BMP: FormatSpec((".bmp", ".dib"), thumbnail=True, preview=True),
    ImageFormat.TIFF: FormatSpec(
        (".tif", ".tiff"), thumbnail=True, preview=True),
    ImageFormat.ICO: FormatSpec((".ico", ".cur"), thumbnail=True, preview=True),
    # ---- Pillow 读得了合成图，Qt 读不了 ----
    ImageFormat.PSD: FormatSpec(
        (".psd", ".psb"), thumbnail=True, preview=False),
    # ---- Qt 装插件才画得了；Pillow 完全不能 ----
    ImageFormat.SVG: FormatSpec(
        (".svg", ".svgz"), thumbnail=False, preview=True),
    # ---- 两边都读不了：识别出来只为了给出明确的"不支持" ----
    ImageFormat.HEIC: FormatSpec((".heic", ".heif"), thumbnail=False, preview=False),
    ImageFormat.AVIF: FormatSpec((".avif",), thumbnail=False, preview=False),
    # ---- 视频：抽一帧做缩略图（ffmpeg），界面**不能**按图预览 ----
    #
    # 整块容器格式都当"抽得出帧"：只要 ffmpeg 认得就能出图。真正抽不出来
    # （损坏 / 只有音轨）的走永久失败路径，不在这里按后缀逐个猜。
    VideoFormat.MP4: FormatSpec((".mp4", ".m4v"), thumbnail=True),
    VideoFormat.QUICKTIME: FormatSpec((".mov", ".qt"), thumbnail=True),
    VideoFormat.MATROSKA: FormatSpec((".mkv", ".mk3d"), thumbnail=True),
    VideoFormat.WEBM: FormatSpec((".webm",), thumbnail=True),
    VideoFormat.AVI: FormatSpec((".avi",), thumbnail=True),
    VideoFormat.FLV: FormatSpec((".flv",), thumbnail=True),
    VideoFormat.WMV: FormatSpec((".wmv",), thumbnail=True),
    VideoFormat.MPEG: FormatSpec((".mpeg", ".mpg", ".mpe"), thumbnail=True),
    # ---- 音频：只识别，不缩略也不预览（不做专辑封面抽取）----
    AudioFormat.MP3: FormatSpec((".mp3",)),
    AudioFormat.FLAC: FormatSpec((".flac",)),
    AudioFormat.WAV: FormatSpec((".wav", ".wave")),
    AudioFormat.OGG: FormatSpec((".ogg", ".oga")),
    AudioFormat.OPUS: FormatSpec((".opus",)),
    AudioFormat.AAC: FormatSpec((".aac",)),
    AudioFormat.M4A: FormatSpec((".m4a",)),
    # ---- 文档 ----
    DocumentFormat.PDF: FormatSpec((".pdf",)),
    # ---- 未知：没有后缀，两种能力都没有 ----
    UnknownFormat.UNKNOWN: FormatSpec(),
}


@dataclass(frozen=True, slots=True)
class _Indexes:
    """从规格表派生的索引（构造完即只读）。"""

    formats: tuple[AssetFormat, ...]
    mime: Mapping[str, AssetFormat]
    suffix: Mapping[str, AssetFormat]


def _normalize_suffix_value(suffix: str) -> str:
    """``"JPG"`` / ``".JPG"`` / ``"*.jpg"`` → ``".jpg"``；空 → ``""``。"""
    text = str(suffix or "").strip().lower()
    if not text:
        return ""
    if text.startswith("*"):
        text = text[1:]
    if not text.startswith("."):
        text = "." + text
    return text


def _build_indexes() -> _Indexes:
    """校验规格表并构造 MIME / 后缀索引。

    两条不变量在 **import 期** 强制（违背即抛 ``ValueError``，不是警告）：

    1. 每个子枚举成员都必须有规格，且规格表里不许有枚举外的键 —— 防止
       "新加的格式忘了写后缀"；
    2. 同一个后缀不许指向两个格式 —— 防止"``.ts`` 到底是视频还是 TypeScript"
       这种两边都能解释的歧义悄悄进到后缀索引里。
    """
    formats: list[AssetFormat] = []
    for enum_cls in _SUB_ENUMS:
        if not enum_cls:
            raise ValueError(f"format sub-enum {enum_cls!r} declares no members")
        formats.extend(enum_cls)

    missing = [f for f in formats if f not in _FORMAT_SPECS]
    if missing:
        raise ValueError(
            "format(s) without a FormatSpec: "
            + ", ".join(f"{type(f).__name__}.{f.name}" for f in missing)
        )
    extra = [f for f in _FORMAT_SPECS if f not in formats]
    if extra:
        raise ValueError(
            "FormatSpec for unknown format(s): "
            + ", ".join(repr(f) for f in extra)
        )

    mime_index: dict[str, AssetFormat] = {}
    suffix_index: dict[str, AssetFormat] = {}
    for fmt in formats:
        mime = fmt.mime
        owner = mime_index.get(mime)
        if owner is not None and owner is not fmt:
            raise ValueError(
                f"MIME {mime!r} claimed by {owner!r} and {fmt!r}")
        mime_index[mime] = fmt
        for raw in fmt.suffixes:
            suffix = _normalize_suffix_value(raw)
            if not suffix:
                continue
            owner = suffix_index.get(suffix)
            if owner is not None and owner is not fmt:
                raise ValueError(
                    f"suffix {suffix!r} claimed by {owner!r} and {fmt!r}")
            suffix_index[suffix] = fmt

    return _Indexes(
        formats=tuple(formats),
        mime=mime_index,
        suffix=suffix_index,
    )


_INDEXES = _build_indexes()

#: 全部格式（按子枚举顺序：图片 → 视频 → 音频 → 文档 → 未知）。
ALL_FORMATS: tuple[AssetFormat, ...] = _INDEXES.formats
#: 格式 → 规格（就是上面那张表的只读视图）。
FORMAT_SPECS: Mapping[AssetFormat, FormatSpec] = _FORMAT_SPECS
#: 规范 MIME → 格式。
MIME_INDEX: Mapping[str, AssetFormat] = _INDEXES.mime
#: 后缀（带点、小写）→ 格式。
SUFFIX_INDEX: Mapping[str, AssetFormat] = _INDEXES.suffix


# ============================================================
# 归一与查询
# ============================================================
def normalize_suffix(suffix: str) -> str:
    """后缀归一：``"JPG"`` / ``"*.jpg"`` / ``".JPG"`` → ``".jpg"``；认不出 → ``""``。"""
    return _normalize_suffix_value(suffix)


def normalize_mime(mime: str) -> str:
    """MIME 归一：去参数（``; charset=…``）、去空白、小写。

    ``image/JPEG; q=1`` → ``image/jpeg``。空 / 非字符串 → ``""``。
    """
    text = str(mime or "").strip().lower()
    if not text:
        return ""
    return text.split(";", 1)[0].strip()


def format_for_mime(mime: str | None) -> AssetFormat | None:
    """MIME → 格式；认不出返回 ``None``（不是抛异常，也不是返回 UNKNOWN）。"""
    key = normalize_mime(mime) if mime else ""
    return MIME_INDEX.get(key) if key else None


def format_for_suffix(suffix: str | None) -> AssetFormat | None:
    """后缀 → 格式；认不出返回 ``None``。"""
    key = _normalize_suffix_value(suffix) if suffix else ""
    return SUFFIX_INDEX.get(key) if key else None


def format_for_path(path: str | Path | None) -> AssetFormat | None:
    """路径 / 文件名 → 格式（只看后缀，不做 IO）。"""
    if not path:
        return None
    text = str(path).strip()
    if not text:
        return None
    return format_for_suffix(Path(text).suffix)


#: MIME 顶层域 → 大类型。用于"格式没收录、但顶层域说得清"的兜底：
#: ``image/x-weird`` 仍然是图片（只是我们不会给它生成缩略图）。
_KIND_BY_MIME_TOP: Mapping[str, MediaKind] = {
    "image": MediaKind.IMAGE,
    "video": MediaKind.VIDEO,
    "audio": MediaKind.AUDIO,
    "text": MediaKind.DOCUMENT,
}


def kind_for_mime(mime: str | None) -> MediaKind:
    """MIME → 大类型；**先查表，再按顶层域兜底，最后 UNKNOWN**。

    兜底这一档是有意为之：``image/tiff`` 之外的 ``image/x-canon-cr2`` 之类
    依然是图片（界面按图片占位、以后接 RAW 解码器时不用改这里）；而
    ``application/octet-stream`` / 空串这些既不在表里也说不清顶层域的，
    就是 ``UNKNOWN``。
    """
    fmt = format_for_mime(mime)
    if fmt is not None:
        return fmt.kind
    key = normalize_mime(mime) if mime else ""
    if not key:
        return MediaKind.UNKNOWN
    top = key.split("/", 1)[0]
    return _KIND_BY_MIME_TOP.get(top, MediaKind.UNKNOWN)


def kind_for_suffix(suffix: str | None) -> MediaKind:
    """后缀 → 大类型；认不出返回 ``MediaKind.UNKNOWN``。"""
    fmt = format_for_suffix(suffix)
    return fmt.kind if fmt is not None else MediaKind.UNKNOWN


def formats_of(*kinds: MediaKind) -> tuple[AssetFormat, ...]:
    """某（几）个大类型下的全部格式；不传 ``kinds`` 就是全部已知格式
    （不含 :class:`UnknownFormat`）。

    顺序与 :data:`ALL_FORMATS` 一致，调用方拿到的顺序稳定（UI 候选列表
    不跟着 dict 顺序漂）。
    """
    if not kinds:
        return tuple(
            f for f in ALL_FORMATS
            if type(f) is not UnknownFormat
        )
    wanted = {MediaKind(k) for k in kinds}
    return tuple(f for f in ALL_FORMATS if f.kind in wanted)


def suffixes_of(*kinds: MediaKind) -> tuple[str, ...]:
    """某（几）个大类型下的全部后缀（去重、保序）。"""
    seen: set[str] = set()
    out: list[str] = []
    for fmt in formats_of(*kinds):
        for suffix in fmt.suffixes:
            if suffix not in seen:
                seen.add(suffix)
                out.append(suffix)
    return tuple(out)


def known_suffixes(kinds: Iterable[MediaKind] | None = None) -> tuple[str, ...]:
    """:func:`suffixes_of` 的"收 Iterable"写法（``None`` = 全部已知）。"""
    if kinds is None:
        return suffixes_of()
    return suffixes_of(*kinds)
