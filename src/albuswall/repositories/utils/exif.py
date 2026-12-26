#!/usr/bin/env python3
"""
EXIF / 元数据解析工具 (函数式)
支持图片 (需 Pillow) 和视频 (需 ffprobe)
"""

import datetime as _dt
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

from albuswall.common.media import MediaKind, formats_of

# EXIF 拍摄时间标签，按优先级尝试
_TAKEN_AT_TAGS = ("DateTimeOriginal", "DateTimeDigitized", "DateTime")

# ---------- 依赖检查 ----------
try:
    # noinspection PyUnusedImports
    from PIL import Image, ExifTags

    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False


def _has_ffprobe() -> bool:
    try:
        subprocess.run(
            ["ffprobe", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


HAS_FFPROBE = _has_ffprobe()


# ---------- 返回类型定义 ----------
class FileInfo(TypedDict):
    name: str
    size: int
    type: str  # "image" | "video" | "unknown"


class ParseResult(TypedDict):
    file: FileInfo
    metadata: Dict[str, Any]
    error: Optional[str]       # 明确标记可能为 None
    error_kind: Optional[str]  # "unsupported" | "parse" | "io" | None


# ---------- 工具函数 ----------
def _safe_value(val: Any) -> Any:
    if isinstance(val, bytes):
        # noinspection PyBroadException
        try:
            return val.decode("utf-8", errors="replace")
        except Exception:
            return val.hex()
    if isinstance(val, tuple):
        return list(val)
    return val


def _convert_gps(val: Any) -> Any:
    if isinstance(val, tuple) and len(val) == 2:
        return f"{val[0]} {val[1]}"
    return val


# ---------- 图片解析 ----------
#: Exif 子 IFD 的 tag id。IFD0 里只有一个指针（``ExifOffset``），
#: ``DateTimeOriginal(36867)`` / ``DateTimeDigitized(36868)`` 以及曝光 / 光圈 /
#: ISO / 镜头这些**真正的拍摄信息**都住在这个子 IFD 里 —— 只遍历 IFD0 的话
#: 一张照片的拍摄时间永远读不出来（见 ``_TAKEN_AT_TAGS``）。
_EXIF_SUB_IFD = 0x8769
#: 子 IFD 里优先填进 meta 的"关键"字段：同名的先到先得（IFD0 的 ``DateTime``
#: 与子 IFD 的 ``DateTimeOriginal`` 不冲突，但别的重复键不该被子 IFD 覆盖）。
_SUB_IFD_TAGS = frozenset({
    "DateTimeOriginal", "DateTimeDigitized", "ExposureTime", "FNumber",
    "ISOSpeedRatings", "PhotographicSensitivity", "FocalLength",
    "LensModel", "LensMake", "WhiteBalance", "ExposureProgram",
    "MeteringMode", "Flash", "ExposureBiasValue", "SceneCaptureType",
    "UserComment", "SubsecTimeOriginal",
})


def _read_exif_sub_ifd(exif: Any) -> Dict[str, Any]:
    """Exif 子 IFD（``0x8769``）→ ``{tag 名: 值}``；读不到就空 dict。

    边界函数：Pillow 的 ``get_ifd`` 在坏 Exif 上会抛（结构越界 / 类型不对），
    这里一律降级成"没有子 IFD"，不让一个像素文件拖垮整条导入。
    """
    try:
        raw = exif.get_ifd(_EXIF_SUB_IFD) or {}
    except Exception:  # noqa: BLE001 - 坏 Exif 是常态，不是异常路径
        return {}
    out: Dict[str, Any] = {}
    for tid, val in raw.items():
        name = ExifTags.TAGS.get(tid, str(tid))
        out[name] = _safe_value(val)
    return out


def parse_image_exif(path: Path) -> Dict[str, Any]:
    if not HAS_PILLOW:
        raise RuntimeError("Pillow 未安装，无法解析图片。请执行: pip install Pillow")
    meta: Dict[str, Any] = {}
    with Image.open(path) as img:
        meta["format"] = img.format
        meta["mode"] = img.mode
        meta["width"] = img.width
        meta["height"] = img.height
        exif = img.getexif()
        if exif:
            for tid, val in exif.items():
                # 未登记的 tag 原本拿 int 当键；契约（json.dumps）只要 str。
                tag = ExifTags.TAGS.get(tid, str(tid))
                if tag == "GPSInfo":
                    gps: Dict[str, Any] = {}
                    for gid, gval in val.items():
                        gtag = ExifTags.GPSTAGS.get(gid)
                        if gtag is None:  # 未登记的 GPS tag
                            gtag = str(gid)
                        gps[gtag] = _convert_gps(gval)
                    meta["GPS"] = gps
                else:
                    meta[tag] = _safe_value(val)
            # 子 IFD：拍摄时间那一类字段只在这里。键已在 IFD0 出现时不覆盖
            # （IFD0 是主信息，子 IFD 是补充）；只把我们要的那一组填进来，
            # 免得把 ``ExifOffset`` / ``InteropOffset`` 这类指针与内部尺寸
            # （ExifImageWidth/Height，和真宽高可能不一致）灌进 meta。
            sub = _read_exif_sub_ifd(exif)
            for tag in _SUB_IFD_TAGS:
                if tag in sub and tag not in meta:
                    meta[tag] = sub[tag]
    return meta


# ---------- 视频解析 ----------
def parse_video_meta(path: Path) -> Dict[str, Any]:
    if not HAS_FFPROBE:
        raise RuntimeError("未找到 ffprobe，请安装 FFmpeg 并确保可执行文件在 PATH 中")
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 错误: {proc.stderr.strip()}")
    try:
        probe = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("ffprobe 返回无效 JSON")
    meta: Dict[str, Any] = {}
    fmt = probe.get("format", {})
    meta["format_name"] = fmt.get("format_name")
    meta["duration"] = fmt.get("duration")
    meta["bit_rate"] = fmt.get("bit_rate")
    meta["tags"] = fmt.get("tags", {})
    video = None
    audio: List[Dict[str, Any]] = []
    for st in probe.get("streams", []):
        ctype = st.get("codec_type")
        info: Dict[str, Any] = {
            "index": st.get("index"),
            "codec_name": st.get("codec_name"),
            "codec_long_name": st.get("codec_long_name"),
            "tags": st.get("tags", {}),
        }
        if ctype == "video":
            info.update({
                "width": st.get("width"),
                "height": st.get("height"),
                "pix_fmt": st.get("pix_fmt"),
                "r_frame_rate": st.get("r_frame_rate"),
                "avg_frame_rate": st.get("avg_frame_rate"),
            })
            video = info
        elif ctype == "audio":
            info.update({
                "sample_rate": st.get("sample_rate"),
                "channels": st.get("channels"),
                "channel_layout": st.get("channel_layout"),
            })
            audio.append(info)
    if video:
        meta["video"] = video
    if audio:
        meta["audio"] = audio
    return meta


# ---------- 统一入口 ----------
# 后缀集合从 ``common/media`` 的格式规格表派生，**不再在这里手写**：
# 这里硬编码一份的下场是与导入 / 缩略图 / 界面三处各说各话（见
# ``common/media/formats.py`` 的模块说明）。语义保持不变 ——
# "本模块能解析的图片后缀" = 规格表里声明 ``thumbnail=True`` 的图片格式
# （Pillow 解不开的不路由到 ``parse_image_exif``），视频同理。
SUPPORTED_IMAGE_EXT = {
    suffix
    for fmt in formats_of(MediaKind.IMAGE)
    if fmt.can_thumbnail
    for suffix in fmt.suffixes
}
SUPPORTED_VIDEO_EXT = {
    suffix
    for fmt in formats_of(MediaKind.VIDEO)
    for suffix in fmt.suffixes
}


def parse_exif(file_path: str) -> ParseResult:
    """
    解析图片或视频的元数据。
    返回标准化的 ParseResult 字典，error 字段为 None 时表示成功。
    """
    path = Path(file_path)
    if not path.exists():
        return ParseResult(
            file=FileInfo(name=path.name, size=0, type="unknown"),
            metadata={},
            error="文件不存在",
            error_kind="io",
        )

    file_size = path.stat().st_size
    suffix = path.suffix.lower()
    file_info = FileInfo(name=path.name, size=file_size, type="unknown")

    # noinspection PyBroadException
    # 边界函数：PIL / ffprobe 会抛各种具体异常，此处统一转成 ParseResult。
    try:
        if suffix in SUPPORTED_IMAGE_EXT:
            file_info["type"] = "image"
            metadata = parse_image_exif(path)
        elif suffix in SUPPORTED_VIDEO_EXT:
            file_info["type"] = "video"
            metadata = parse_video_meta(path)
        else:
            return ParseResult(
                file=file_info,
                metadata={},
                error=f"不支持的文件类型: {suffix}",
                error_kind="unsupported",
            )
        return ParseResult(
            file=file_info,
            metadata=metadata,
            error=None,
            error_kind=None,
        )
    except Exception as e:
        return ParseResult(
            file=file_info,
            metadata={},
            error=str(e),
            error_kind="parse",
        )


# ============================================================
# ImportService 专用入口：扁平契约
# 契约：返回 dict，键为 width / height / taken_at / exif_json；
#       本函数保证不抛异常，任何失败返回全 None/0 的空结果。
# ============================================================
def _normalize_taken_at(raw: Any) -> Optional[str]:
    """EXIF 时间 'YYYY:MM:DD HH:MM:SS' → ISO8601；失败返回 None。"""
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = _dt.datetime.strptime(raw.strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    return dt.isoformat()


#: ffprobe 里放"拍摄时间"的常见位置（format tags 先看，再看视频流 tags）。
_VIDEO_TAKEN_AT_TAGS = (
    "creation_time",
    "com.apple.quicktime.creationdate",
    "date",
)


def _normalize_video_taken_at(raw: Any) -> Optional[str]:
    """ffprobe 的时间戳 → ISO8601（**去掉时区**，与图片口径一致）。

    ``creation_time`` 是 ``"2026-10-13T23:43:26.000000Z"`` 这种带小数和时区
    的写法；图片那边（EXIF 的 ``YYYY:MM:DD HH:MM:SS``）出来的是没有时区的
    本地挂钟时间。库里 ``taken_at`` 只有一列，两种来源混用就等于拿 UTC 和
    本地时间比大小 —— 排序会错，所以这里统一剥掉时区。
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=None).isoformat()


def extract_video_metadata(path: Path) -> Dict[str, Any]:
    """视频版的 :func:`extract_image_metadata`：ffprobe → 同一个扁平契约。

    为什么单独一个入口而不是把两者合并：图片的解析器是 Pillow、视频的是
    ffprobe，两个外部依赖各自可以缺失（``HAS_PILLOW`` / ``HAS_FFPROBE``），
    合并成一个函数只会让"缺哪个"这件事被一个总的 ``except`` 吃掉。

    返回:
        {
            "width":     int,             # 解析不出为 0
            "height":    int,             # 解析不出为 0
            "taken_at":  Optional[str],   # ISO8601（无时区），无则 None
            "exif_json": Optional[str],   # 完整的 ffprobe 输出（含时长 / fps / 音轨）
        }

    任何失败（ffprobe 缺失 / 文件坏 / 脏数据）都返回空契约，不抛异常 ——
    与图片那条路同一个契约（调用方只解包四元组）。
    """
    empty: Dict[str, Any] = {
        "width": 0, "height": 0, "taken_at": None, "exif_json": None,
    }
    if not HAS_FFPROBE:
        return empty
    try:
        meta = parse_video_meta(path)
    except Exception:  # noqa: BLE001 - 边界函数：不向上抛任何异常
        return empty

    stream = meta.get("video") or {}
    try:
        width = int(stream.get("width") or 0)
    except (TypeError, ValueError):
        width = 0
    try:
        height = int(stream.get("height") or 0)
    except (TypeError, ValueError):
        height = 0

    # 时间戳先看 format 级 tags，再看视频流自己的 tags（ mov 两种都写过）。
    tags_sources: List[Dict[str, Any]] = [
        meta.get("tags") or {},
        (stream.get("tags") or {}),
    ]
    taken_at: Optional[str] = None
    for tags in tags_sources:
        for name in _VIDEO_TAKEN_AT_TAGS:
            taken_at = _normalize_video_taken_at(tags.get(name))
            if taken_at:
                break
        if taken_at:
            break

    try:
        exif_json: Optional[str] = json.dumps(
            meta, ensure_ascii=False, default=str,
        )
    except Exception:  # noqa: BLE001
        exif_json = None

    return {
        "width": width,
        "height": height,
        "taken_at": taken_at,
        "exif_json": exif_json,
    }


def extract_image_metadata(path: Path) -> Dict[str, Any]:
    """ImportService 唯一入口：把 parse_image_exif 的输出压缩成扁平契约。

    只对图片有意义；调用方应先判断 mime_type。
    任何失败（依赖缺失 / 解析异常 / 脏数据）都返回空契约，不抛异常。

    返回:
        {
            "width":     int,             # 解析不出为 0
            "height":    int,             # 解析不出为 0
            "taken_at":  Optional[str],   # ISO8601，无则 None
            "exif_json": Optional[str],   # 完整原始 EXIF 的 JSON 字符串
        }
    """
    empty: Dict[str, Any] = {
        "width": 0, "height": 0, "taken_at": None, "exif_json": None,
    }

    # noinspection PyBroadException
    # 边界函数：不向上抛任何异常，最坏情况返回 empty。
    try:
        meta = parse_image_exif(path)
    except Exception:
        return empty

    try:
        width = int(meta.get("width") or 0)
    except (TypeError, ValueError):
        width = 0
    try:
        height = int(meta.get("height") or 0)
    except (TypeError, ValueError):
        height = 0

    taken_at: Optional[str] = None
    for tag in _TAKEN_AT_TAGS:
        taken_at = _normalize_taken_at(meta.get(tag))
        if taken_at:
            break

    # noinspection PyBroadException
    # json.dumps 对极端脏数据可能抛各种异常，一律降级为 None。
    try:
        exif_json: Optional[str] = json.dumps(
            meta, ensure_ascii=False, default=str,
        )
    except Exception:
        exif_json = None

    return {
        "width": width,
        "height": height,
        "taken_at": taken_at,
        "exif_json": exif_json,
    }


# ---------- 命令行接口 ----------
if __name__ == "__main__":
    import sys

    args = [a for a in sys.argv[1:] if a != "--flat"]
    use_flat = "--flat" in sys.argv[1:]

    if not args:
        print("Usage: python exif.py [--flat] <file path>")
        print("  --flat  emit the flattened ImportService contract (images only)")
        sys.exit(1)

    target = args[0]

    if use_flat:
        from pathlib import Path
        result = extract_image_metadata(Path(target))
    else:
        result = parse_exif(target)

    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
