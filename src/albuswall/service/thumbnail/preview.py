#
"""详情页的**预览图**：把原图按显示尺寸缩下来（Web 详情页用）。

为什么需要它
------------
Web 详情页原来直接取 ``/api/assets/<uuid>/media`` —— 那是**原图**。这个库里
原图最大 19.6 MB / 28.7MP，浏览器要把它整个下载再解码一遍：本机上几十毫秒，
走手机隧道就是几秒。实测（2026-12-25）：

    864x30418   19.61 MB      4992x3328   16.20 MB     1242x2208  14.21 MB

而详情页的显示尺寸是**屏幕**（手机上 1000px 左右，桌面上 2000px 上下）——
多出来的像素既没人看，还要用户等。

所以拆成两件事：

* ``/api/assets/<uuid>/preview?max=2560`` —— **给眼睛看的**（本模块）：长边
  不超过 ``max``，JPEG，落盘缓存。一屏的全屏图因此从 ~19 MB 降到 ~0.4 MB；
* ``/api/assets/<uuid>/media`` —— **给"要原样"的**（下载 / 100% 查看 / 视频音频），
  保持原样不动。

缓存
----
``<cache>/preview/<max>/<md5(src|mtime|size)>.jpg`` —— 键里带源文件的 mtime 和
大小：同一张图换了内容（重新导入 / 覆盖写）自然失效，不需要额外的清理逻辑。
目录结构与缩略图那套一样是"按内容寻址"，所以直接删掉整个 preview 目录也安全
（下次用的时候重新生成）。

解码一次就够了：本模块只负责"给一个源文件 + 一个上限 → 一个 JPEG 文件"，
按需生成（第一次慢 ~200ms，之后是文件直读）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

from albuswall.log import getLogger

__all__ = [
    "DEFAULT_MAX_EDGE",
    "PREVIEW_QUALITY",
    "build_preview",
    "preview_cache_path",
    "render_preview_file",
]

_logger = getLogger(__name__)

#: 详情页预览图的默认长边（像素）：比任何屏幕都大，又比原图小一个数量级。
DEFAULT_MAX_EDGE: int = 2560

#: 预览图的 JPEG 质量（92：肉眼看不出与原图的差别，体积约 1/40）。
PREVIEW_QUALITY: int = 92

#: 允许的上限范围（防一个错误参数把内存打爆）。
_MIN_MAX_EDGE: int = 256
_MAX_MAX_EDGE: int = 8192


def preview_cache_path(root: Path, src: str, max_edge: int) -> Path:
    """预览图的落盘路径：``<root>/<max>/<md5>.jpg``（键里带源的 mtime + 大小）。"""
    path = Path(src)
    try:
        stat = path.stat()
        stamp = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:                             # 文件不在：也算一个键（会失败并报错）
        stamp = "missing"
    digest = hashlib.md5(
        f"{path}:{stamp}".encode("utf-8", "replace"), usedforsecurity=False
    ).hexdigest()
    return Path(root) / str(int(max_edge)) / f"{digest}.jpg"


def _clamp(max_edge: int) -> int:
    """把 ``max`` 夹进允许范围（0 / 负数 / 离谱的大值都兜住）。"""
    if max_edge <= 0:
        return DEFAULT_MAX_EDGE
    return max(_MIN_MAX_EDGE, min(_MAX_MAX_EDGE, int(max_edge)))


def build_preview(src: str | Path, dest: Path, *, max_edge: int) -> Path:
    """把 ``src`` 缩成一张长边 ≤ ``max_edge`` 的 JPEG 写到 ``dest``。

    EXIF 方向在这里转正（与缩略图那条链同一件事，浏览器不用再猜）；透明通道
    铺白底再存 JPEG（否则 PNG 转 JPEG 会变黑底）。

    Raises:
        Exception: 解码 / 写盘失败向上抛（调用方把它翻成 4xx/5xx）。
    """
    from PIL import Image, ImageOps

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(Path(src)) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "L"):
            background = Image.new("RGB", image.size, (255, 255, 255))
            if image.mode == "P":
                image = image.convert("RGBA")
            background.paste(image, mask=image.split()[-1])
            image = background
        if max(image.size) > max_edge:
            image = image.copy()
            image.thumbnail((max_edge, max_edge), resample)
        # 先写临时文件再 rename：别人可能正在读这张（并发两次打开详情页）
        tmp = dest.with_suffix(f".{dest.suffix}.tmp")
        image.save(tmp, format="JPEG", quality=PREVIEW_QUALITY, optimize=True)
    tmp.replace(dest)
    return dest


def render_preview_file(
        src: str,
        root: Path,
        *,
        max_edge: int = DEFAULT_MAX_EDGE,
) -> Optional[Path]:
    """取（必要时**生成**）预览图文件；生成不了返回 ``None``（调用方退回原图）。

    缓存命中时只做一次 ``stat`` —— 详情页翻页时这里必须近乎免费。
    """
    edge = _clamp(max_edge)
    dest = preview_cache_path(root, src, edge)
    if dest.is_file():
        return dest
    try:
        return build_preview(src, dest, max_edge=edge)
    except Exception as exc:  # noqa: BLE001 - 解析不了就退回原图，别让详情页 500
        _logger.debug(
            "preview: cannot render %s (max=%d): %s; falling back to the file",
            Path(src).name, edge, exc)
        return None
