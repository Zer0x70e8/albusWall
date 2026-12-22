#
"""资产格式与格式识别（魔数）——共享内核，**不含任何处理逻辑**。

两个子模块，边界刻意分开：

=========================  ============================================
子模块                      内容
=========================  ============================================
:mod:`.formats`            格式枚举 + 后缀 / 能力规格表（纯数据）
:mod:`.magic`              魔数表 + 头部字节匹配（一次 IO，其余纯函数）
=========================  ============================================

"拿到一个格式该**怎么办**"（能不能出缩略图、界面上画什么占位）在
:mod:`albuswall.service.media` —— 本包只回答"**它是什么**"。

本包不 import Qt、不 import 仓储、不碰 DB：导入链路的进程池与界面侧都能
直接用它。枚举同样从 :mod:`albuswall.common.enums` 取（那里统一再导出一次，
避免各层养成两个 import 习惯）。

用法::

    from albuswall.common.media import detect_file, format_for_suffix

    detect_file(src)                      # 按内容：魔术判断，后缀对不上也认对
    format_for_suffix(".jpg")             # 按名字：零 IO
    ImageFormat.JPEG.kind                 # → MediaKind.IMAGE
    ImageFormat.JPEG.suffixes             # → (".jpg", ".jpeg", ".jpe", ".jfif")
"""

from .formats import (
    ALL_FORMATS,
    FORMAT_SPECS,
    MIME_INDEX,
    SUFFIX_INDEX,
    AssetFormat,
    AudioFormat,
    DocumentFormat,
    FormatSpec,
    ImageFormat,
    MediaKind,
    UnknownFormat,
    VideoFormat,
    format_for_mime,
    format_for_path,
    format_for_suffix,
    formats_of,
    kind_for_mime,
    kind_for_suffix,
    known_suffixes,
    normalize_mime,
    normalize_suffix,
    suffixes_of,
)
from .magic import (
    HEAD_SIZE,
    MAGIC_RULES,
    MagicRule,
    detect_file,
    match_format,
    match_mime,
    read_head,
)

__all__ = [
    "ALL_FORMATS",
    "FORMAT_SPECS",
    "HEAD_SIZE",
    "MAGIC_RULES",
    "MIME_INDEX",
    "SUFFIX_INDEX",
    "AssetFormat",
    "AudioFormat",
    "DocumentFormat",
    "FormatSpec",
    "ImageFormat",
    "MagicRule",
    "MediaKind",
    "UnknownFormat",
    "VideoFormat",
    "detect_file",
    "format_for_mime",
    "format_for_path",
    "format_for_suffix",
    "formats_of",
    "kind_for_mime",
    "kind_for_suffix",
    "known_suffixes",
    "match_format",
    "match_mime",
    "normalize_mime",
    "normalize_suffix",
    "read_head",
    "suffixes_of",
]
