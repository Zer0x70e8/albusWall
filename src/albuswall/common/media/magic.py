#
"""魔数（文件头）识别：表驱动的格式判定，**不靠后缀**。

为什么按魔数而不是后缀
======================

后缀是用户能改、程序能写错的东西："截图.png" 里装着 JPEG、"a.jpg" 其实是
MP4，这两种情况在真实图库里非常常见。后缀判断会把它们送进错误的解码器，
失败之后又只留一句"渲染失败"。魔数判断读的是**内容**，所以尾缀和内容对
不上的文件照样被认对（见 :func:`match_head`）。

表在 :data:`MAGIC_RULES`：一行一个 ``(偏移, 签名, 格式)``，可选掩码与
子串条件。命中第一条即为答案，所以**先具体后笼统**的顺序有意义
（``ftypheic`` 必须排在通用 ``ftyp`` 之前）。

版本兼容
========

MIME 不带版本号，魔数也按"**任意版本**"收录：

* 只比对**稳定魔数位**，绝不比对版本 / 长度 / 校验字段。JPEG 的
  ``FFD8FF``、PNG 的 8 字节签名、TIFF 的 ``II*\\0`` / ``MM\\0*``、
  ``ftyp`` 的品牌（偏移 4）在所有版本上都一样；
* 版本号写在魔数里的格式（MP3 帧头里的 MPEG 版本 / 层 / 保护位、
  Matroska 的 EBML 版本）用**掩码**（:attr:`MagicRule.mask`）只比对不随
  版本变化的那些位 —— 见 ``MP3`` 那条（``0xFF & 0xE0``）；
* 同一个魔数对应多个格式时（EBML 既是 ``.mkv`` 也是 ``.webm``，靠
  ``DocType`` 区分），用**子串条件**（:attr:`MagicRule.needle`）在头部窗口
  里找区分标记，找不到才落回笼统的那一条。

为稳妥起见，前缀太短、误判代价高的签名（如 ``BM``）放在表尾，且不参与
"识别成功即信任"的最高优先级 —— 顺序本身就是优先级。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .formats import AssetFormat, AudioFormat, DocumentFormat, ImageFormat, VideoFormat

__all__ = [
    "HEAD_SIZE",
    "MAGIC_RULES",
    "MagicRule",
    "detect_file",
    "match_format",
    "match_mime",
    "read_head",
]

#: 读多少字节做识别：表内最大偏移 8 + 签名长度，4096 留足余量给"子串条件"
#: （EBML 的 DocType 通常在前 64 字节内）与未来的表项。
HEAD_SIZE = 4096


@dataclass(frozen=True, slots=True)
class MagicRule:
    """一条魔数规则。

    :param offset: 签名在文件头里的偏移（正数）或从头算起的绝对位置。
    :param signature: 要匹配的字节。
    :param fmt: 命中后认定的格式。
    :param mask: 可选掩码；给出时按位比对（``(b & m) == (s & m)``），
        用来匹配"版本位会变"的签名（MP3 帧头）。
    :param needle: 可选子串；给出时还要求它出现在头部窗口里，用来区分
        共用同一魔数的格式（EBML 的 webm / matroska）。
    """

    offset: int
    signature: bytes
    fmt: AssetFormat
    mask: bytes | None = None
    needle: bytes | None = None

    def matches(self, head: bytes) -> bool:
        """头部窗口是否命中本规则（越界 / 不足长度一律按不命中）。"""
        end = self.offset + len(self.signature)
        if len(head) < end:
            return False
        window = head[self.offset:end]
        if self.mask is None:
            if window != self.signature:
                return False
        else:
            if any(
                    (b & m) != (s & m)
                    for b, s, m in zip(window, self.signature, self.mask, strict=False)
            ):
                return False
        return self.needle is None or self.needle in head


#: 魔数表。**顺序即优先级**：特定品牌在前，笼统签名在后。
MAGIC_RULES: tuple[MagicRule, ...] = (
    # ---- 图片：位图 ----
    MagicRule(0, b"\xff\xd8\xff", ImageFormat.JPEG),  # JFIF / EXIF / 原始 JPEG
    MagicRule(0, b"\x89PNG\r\n\x1a\n", ImageFormat.PNG),
    MagicRule(0, b"GIF87a", ImageFormat.GIF),
    MagicRule(0, b"GIF89a", ImageFormat.GIF),
    MagicRule(0, b"II*\x00", ImageFormat.TIFF),        # 小端
    MagicRule(0, b"MM\x00*", ImageFormat.TIFF),        # 大端
    MagicRule(8, b"WEBP", ImageFormat.WEBP),           # RIFF....WEBP
    MagicRule(0, b"\x00\x00\x01\x00", ImageFormat.ICO),  # ICO
    MagicRule(0, b"\x00\x00\x02\x00", ImageFormat.ICO),  # CUR
    MagicRule(0, b"8BPS", ImageFormat.PSD),            # Photoshop（v1 起未变）
    # ---- 图片：SVG 是文本，认标记不认魔数 ----
    MagicRule(0, b"<", ImageFormat.SVG, needle=b"<svg"),
    # ---- ISOBMFF（ftyp）：先品牌后笼统 ----
    MagicRule(4, b"ftypheic", ImageFormat.HEIC),
    MagicRule(4, b"ftypheix", ImageFormat.HEIC),
    MagicRule(4, b"ftyphevc", ImageFormat.HEIC),
    MagicRule(4, b"ftyphevx", ImageFormat.HEIC),
    MagicRule(4, b"ftypheim", ImageFormat.HEIC),
    MagicRule(4, b"ftypheis", ImageFormat.HEIC),
    MagicRule(4, b"ftyphevm", ImageFormat.HEIC),
    MagicRule(4, b"ftyphevs", ImageFormat.HEIC),
    MagicRule(4, b"ftypmif1", ImageFormat.HEIC),
    MagicRule(4, b"ftypmsf1", ImageFormat.HEIC),
    MagicRule(4, b"ftypavif", ImageFormat.AVIF),
    MagicRule(4, b"ftypavis", ImageFormat.AVIF),
    MagicRule(4, b"ftypqt  ", VideoFormat.QUICKTIME),
    MagicRule(4, b"ftypM4A ", AudioFormat.M4A),   # 只有音频轨的 MP4
    MagicRule(4, b"ftypM4B ", AudioFormat.M4A),
    MagicRule(4, b"ftyp", VideoFormat.MP4),       # 其余品牌（isom/mp41/mp42/…）
    # ---- 视频 ----
    MagicRule(0, b"\x1a\x45\xdf\xa3", VideoFormat.WEBM, needle=b"webm"),
    MagicRule(0, b"\x1a\x45\xdf\xa3", VideoFormat.MATROSKA),  # EBML 兜底
    MagicRule(0, b"FLV\x01", VideoFormat.FLV),
    MagicRule(8, b"AVI ", VideoFormat.AVI),       # RIFF....AVI
    MagicRule(0, b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", VideoFormat.WMV),  # ASF
    MagicRule(0, b"\x00\x00\x01\xba", VideoFormat.MPEG),  # MPEG-PS
    MagicRule(0, b"\x00\x00\x01\xb3", VideoFormat.MPEG),  # MPEG 视频序列头
    # ---- 音频 ----
    MagicRule(0, b"ID3", AudioFormat.MP3),
    # MPEG 音频帧同步：只比对 11 个同步位，版本 / 层 / 保护位随版本走
    # 会被掩码屏蔽 —— 这就是"任意版本"的写法。
    MagicRule(0, b"\xff\xe0", AudioFormat.MP3, mask=b"\xff\xe0"),
    MagicRule(0, b"fLaC", AudioFormat.FLAC),
    MagicRule(8, b"WAVE", AudioFormat.WAV),       # RIFF....WAVE
    MagicRule(0, b"OggS", AudioFormat.OGG),
    # ---- 文档 ----
    MagicRule(0, b"%PDF", DocumentFormat.PDF),
    # ---- 弱签名放最后：只有前面所有规则都没命中才会走到这里 ----
    MagicRule(0, b"BM", ImageFormat.BMP),
)


def match_format(head: bytes) -> AssetFormat | None:
    """头部字节 → 格式；识别不出返回 ``None``。

    纯函数、不碰磁盘，可在进程池 / 任意线程安全调用。
    """
    if not head:
        return None
    for rule in MAGIC_RULES:
        if rule.matches(head):
            return rule.fmt
    return None


def match_mime(head: bytes) -> str | None:
    """头部字节 → 规范 MIME；识别不出返回 ``None``。

    始终返回**已知格式**的 MIME（不会返回 ``application/octet-stream``）：
    认不出就是 ``None``，由调用方按策略决定是跳过还是降级 —— 这两条路径
    在 ``FileTypeCheckMode`` 的 ``MAGIC`` / ``MAGIC_LAX`` 里是分开的。
    """
    fmt = match_format(head)
    return fmt.mime if fmt is not None else None


def read_head(path: str | Path, size: int = HEAD_SIZE) -> bytes | None:
    """读文件头；打不开 / 读失败返回 ``None``（不抛异常）。

    只读 ``size`` 字节（默认 4096），不读整个文件，不访问 DB。
    """
    try:
        with open(path, "rb") as handle:
            return handle.read(size)
    except OSError:
        return None


def detect_file(path: str | Path) -> AssetFormat | None:
    """路径 → 格式（读头部做魔数判断）；读不出 / 认不出返回 ``None``。

    与 :func:`albuswall.common.media.formats.format_for_path` 的分工：
    那个只看名字（零 IO），这个看内容（一次 4 KiB 读）。要"后缀和内容对不上
    也认对"就用这个。
    """
    head = read_head(path)
    if head is None:
        return None
    return match_format(head)
