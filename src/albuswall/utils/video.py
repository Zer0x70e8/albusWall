#
"""视频抽帧：给缩略图链路用的**那一帧**。

只做一件事：``视频文件 → 一张 PIL.Image``。不认识资产、不碰数据库、不写盘
（帧从 ffmpeg 的 stdout 管道读进内存，**不落临时文件**）。

外部工具怎么找
==============

按优先级找一个能用的 ``ffmpeg``：

1. 环境变量 ``ALBUSWALL_FFMPEG`` —— 显式指定，测试与特殊部署用；
2. ``PATH`` 里的 ``ffmpeg`` —— 系统装的；
3. ``imageio-ffmpeg`` 自带的二进制 —— pip 装的那份（``[ui]`` / ``[all]``
   extra 里带上它，所以"装了完整包"就有 ffmpeg，不必另开包管理器）。

三处都找不到时抛 :class:`FfmpegUnavailable` —— 那是**环境**问题，不是文件问题，
调用方必须把它当"可重试"（同 ``exif.HAS_FFPROBE`` 的态度：外部工具是可选的）。

异常分两类（这个区分是刻意的）
==============================

* :class:`FfmpegUnavailable` —— 找不到 / 起不来 / 超时。**重试有意义**：
  用户装上 ffmpeg（或换台机器）之后就能出图，所以调用方不该写永久失败标记；
* :class:`VideoFrameError` —— ffmpeg 跑了但没有吐出可用帧（损坏的容器、只有
  音轨、0 时长）。**重试没意义**，走永久失败路径。

两种混成一个异常的下场与图片那边一样：日志里分不出"没装工具"和"这个文件坏
了"，而排查方向正好相反。

帧取哪一刻
==========

默认取第 :data:`DEFAULT_SEEK_SECONDS` 秒（片头常是黑场 / 台标）；取不到帧再退回
第 0 秒（短片不够 seek 的时候）。要更"有代表性"的帧得换成 ``-vf thumbnail``
（解码若干个候选帧自己挑），代价是多解码一截，默认不做。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage

__all__ = [
    "DEFAULT_SEEK_SECONDS",
    "FRAME_TIMEOUT_SECONDS",
    "FfmpegUnavailable",
    "VideoFrameError",
    "extract_frame",
    "ffmpeg_executable",
    "has_ffmpeg",
]

#: 默认抽哪一刻的帧（秒）。片头黑场很常见，所以不取第 0 帧。
DEFAULT_SEEK_SECONDS = 1.0
#: ffmpeg 单次抽帧的超时（秒）。超了按环境问题处理（可重试）。
FRAME_TIMEOUT_SECONDS = 30.0
#: 显式指定 ffmpeg 的环境变量。
FFMPEG_ENV = "ALBUSWALL_FFMPEG"

#: 输出帧的约束：限制长边（避免 4K 源把整张解码到内存里）。
#: ``-2`` 表示"高度按比例、保持偶数"（mjpeg 要偶数边长）。
_SCALE_FILTER = "scale=min({max_edge}\\,iw):-2"


class FfmpegUnavailable(RuntimeError):
    """没有可用的 ffmpeg（找不到可执行文件 / 起不来 / 超时）。

    **环境问题，可重试**：装上工具之后同一个文件就能出帧。
    """


class VideoFrameError(RuntimeError):
    """ffmpeg 跑了但没给出可用的一帧（损坏 / 无视频轨 / 空文件）。

    **内容问题，永久失败**：重试多少次都是同一帧。
    """


def ffmpeg_executable() -> Optional[str]:
    """找一个可用的 ``ffmpeg``；找不到返回 ``None``（不抛异常）。

    顺序：环境变量 → PATH → ``imageio-ffmpeg`` 自带的二进制。
    """
    explicit = str(os.environ.get(FFMPEG_ENV, "") or "").strip()
    if explicit:
        # 显式指定了就用它 —— 连"存在与否"都不替用户猜：
        # 指错了是配置问题，静默回退到别的 ffmpeg 只会让人更困惑。
        return explicit
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # 可选依赖：没有也能跑（只要系统有 ffmpeg）
    except ImportError:
        return None
    try:
        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001 - 这个包在极端环境下会抛各种错
        return None


def has_ffmpeg() -> bool:
    """当前环境能不能抽帧（有没有可用的 ffmpeg）。"""
    exe = ffmpeg_executable()
    if not exe:
        return False
    return bool(shutil.which(exe) or os.path.isfile(exe))


def extract_frame(
        src: str | os.PathLike[str],
        *,
        at: Optional[float] = None,
        max_edge: Optional[int] = None,
        timeout: Optional[float] = None,
) -> "PILImage":
    """从视频里抽一帧，返回一张**已完全加载**的 ``PIL.Image``（RGB）。

    Args:
        src: 视频文件路径。
        at: 抽哪一刻（秒）；``None`` = :data:`DEFAULT_SEEK_SECONDS`。取不到帧会
            自动退回第 0 秒再试一次。
        max_edge: 输出帧的长边上限（像素）；``None`` = 不缩放（按源分辨率解码，
            4K 源会占更多内存）。缩略图链路会传最大 spec 的边长。
        timeout: 单次 ffmpeg 调用的超时（秒）；``None`` = :data:`FRAME_TIMEOUT_SECONDS`。

    Returns:
        抽到的那一帧；调用方负责 ``close()``。

    Raises:
        FfmpegUnavailable: 找不到 ffmpeg / 起不来 / 超时（**可重试**）。
        VideoFrameError: ffmpeg 跑完但没有可用帧（**永久失败**）。
    """
    executable = ffmpeg_executable()
    if not executable:
        raise FfmpegUnavailable(
            f"no ffmpeg found (set {FFMPEG_ENV}, install ffmpeg, "
            f"or install the imageio-ffmpeg package)")
    if not has_ffmpeg():
        raise FfmpegUnavailable(f"ffmpeg is not executable: {executable}")

    seek = DEFAULT_SEEK_SECONDS if at is None else max(0.0, float(at))
    limit = FRAME_TIMEOUT_SECONDS if timeout is None else float(timeout)

    # 先按默认时刻抽；短片 / 时长不足时退回第 0 帧再来一次。
    attempts = [seek] if seek <= 0.0 else [seek, 0.0]
    errors: list[str] = []
    for position in attempts:
        payload = _run(executable, src, position, max_edge, limit)
        if payload:
            return _decode(payload, src)
        errors.append(f"seek={position:g}s produced no frame")
    raise VideoFrameError(
        f"ffmpeg produced no frame: {src} ({'; '.join(errors)})")


def _run(
        executable: str,
        src: str | os.PathLike[str],
        position: float,
        max_edge: Optional[int],
        timeout: float,
) -> bytes:
    """跑一次 ffmpeg，把帧以 JPEG 的形式读到内存里（stdout 管道）。"""
    cmd = [
        executable, "-v", "error",
        "-ss", f"{position:g}",
        "-i", str(src),
        "-frames:v", "1",
    ]
    if max_edge:
        cmd += ["-vf", _SCALE_FILTER.format(max_edge=int(max_edge))]
    cmd += [
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise FfmpegUnavailable(f"cannot start ffmpeg: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise FfmpegUnavailable(
            f"ffmpeg timed out after {timeout:g}s on {src}") from exc
    except OSError as exc:  # 权限 / 资源耗尽：也是环境问题
        raise FfmpegUnavailable(f"cannot run ffmpeg: {exc}") from exc
    if not proc.stdout:
        return b""
    return proc.stdout


def _decode(payload: bytes, src: str | os.PathLike[str]) -> "PILImage":
    """JPEG 字节 → PIL.Image（RGB，已脱离缓冲区）。"""
    import io

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(payload)) as im:
            return im.convert("RGB").copy()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise VideoFrameError(
            f"ffmpeg returned an unreadable frame: {src}: {exc}") from exc
