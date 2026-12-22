#
"""共享内核枚举：按域分文件，此处汇总导出。

DTO / repo / service / UI 一律从这里取枚举，不在各层声明平行枚举。

资产格式枚举（``MediaKind`` / ``AssetFormat`` 与其派生子枚举）定义在
:mod:`albuswall.common.media.formats` —— 因为它们和**后缀 / 能力的规格表**
必须放在一起（同一个成员声明处 + 同一张能力表，import 期双向校验），
这里只做汇总导出，取用方仍然只认这个入口。
"""

from ..media.formats import (
    AssetFormat,
    AudioFormat,
    DocumentFormat,
    ImageFormat,
    MediaKind,
    UnknownFormat,
    VideoFormat,
)
from .import_ import FileTypeCheckMode
from .ipc import IpcErrorCode
from .source import CandidateStatus, SourceAvailability
from .task import BackpressureReason, ExecutorType, PermitKind
from .thumbnail import ThumbSpec
from .trigger import UpdateMode
from .visibility import DELETED_REASONS, HiddenReason

__all__ = [
    "BackpressureReason",
    "CandidateStatus",
    "DELETED_REASONS",
    "HiddenReason",
    "ExecutorType",
    "FileTypeCheckMode",
    "IpcErrorCode",
    "PermitKind",
    "SourceAvailability",
    "ThumbSpec",
    "UpdateMode",
    "AssetFormat",
    "AudioFormat",
    "DocumentFormat",
    "ImageFormat",
    "MediaKind",
    "UnknownFormat",
    "VideoFormat",
]
