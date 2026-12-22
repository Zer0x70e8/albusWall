#
"""纯计算：源文件 → ``{spec: PIL.Image}``。不碰 DB、不碰磁盘写入。

单独成模块的理由：这是缩略图链路里唯一"可以随便重跑、失败了也没副作用"的
一步。写盘（``storage.py``）有半截文件的顾虑、回填（``service.py``）有事务，
只有本模块是纯函数，测试可以直接喂一个损坏文件看它怎么炸。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Dict, Mapping

from albuswall.common.enums import ThumbSpec
from albuswall.common.media import MediaKind
from albuswall.service.media import MediaPlan, plan_for_file
from albuswall.utils.image import open_normalized
from albuswall.utils.video import (
    FfmpegUnavailable,
    VideoFrameError,
    extract_frame,
)

if TYPE_CHECKING:  # 只为类型标注；Pillow 是可选依赖（缺了走永久失败路径）
    from PIL.Image import Image as PILImage

__all__ = [
    "RENDER_GENERATION",
    "UnsupportedMediaError",
    "base_image",
    "is_permanent_render_error",
    "render",
]

#: 渲染能力代次。**能力变了就 +1**（这次是从"视频不缩略"到"视频抽帧"）。
#:
#: ``ThumbnailService`` 启动时拿它跟 ``<root>/.render-generation`` 比：不一致就
#: 把 ``fail/`` 下的永久失败标记清一遍再写新代次。没有这一步的话，上一版写下的
#: fail 标记会让视频**永远**短路 —— 用户升级了也看不到任何变化，而日志里一片安静。
RENDER_GENERATION = 2


class UnsupportedMediaError(Exception):
    """这个格式**不该**进渲染链路（音频 / 文档 / 认不出的格式）。

    由 :func:`render` 在查询 :mod:`albuswall.service.media` 之后抛出，属于
    **永久失败**：不是文件坏了、不是环境没就绪，而是"我们本来就不处理它"。
    调用方（``ThumbnailService``）据 :func:`is_permanent_render_error` 把它
    落到永久失败路径，不再重试。

    视频**不在**这一类里了：它能抽帧（见 :func:`base_image`）。给 Pillow 一个
    MP4 会得到 ``UnidentifiedImageError``，那与"图片损坏"是同一个异常，日志里
    分不出"不支持"和"坏了"；这两种情况的排查方向完全相反。
    """

    def __init__(self, plan: MediaPlan, src: str | Path) -> None:
        super().__init__(
            f"unsupported media for thumbnail: {plan.mime} "
            f"(kind={plan.placeholder}, format={plan.format.name}) -> {src}"
        )
        self.plan = plan


def is_permanent_render_error(exc: BaseException) -> bool:
    """True 表示「这个文件永远渲染不出来」，重试无意义。

    覆盖三类：

    * :class:`UnsupportedMediaError` —— 格式本来就不在渲染链路里（音频 /
      文档 / 认不出的格式，见 :mod:`albuswall.service.media`）；
    * ``PIL.UnidentifiedImageError`` —— 号称是图片，但 Pillow 解不开
      （损坏文件头、没登记的图片格式）；
    * :class:`~albuswall.utils.video.VideoFrameError` —— 视频抽不出帧
      （损坏的容器 / 只有音轨 / 0 时长）。

    **可重试的**是 :class:`~albuswall.utils.video.FfmpegUnavailable`（没装
    ffmpeg / 起不来 / 超时）：那是环境没就绪，装上工具之后同一个文件就能出图，
    所以这里**不**把它算进永久失败 —— 否则一台没装 ffmpeg 的机器会把整库视频
    一次烧成"永远失败"。

    永久失败走 fail 标记（冷却期内不再重试）。
    """
    if isinstance(exc, (UnsupportedMediaError, VideoFrameError)):
        return True
    if isinstance(exc, FfmpegUnavailable):
        return False
    try:
        from PIL import UnidentifiedImageError
    except ImportError:  # pragma: no cover - Pillow 一定存在
        return False
    return isinstance(exc, UnidentifiedImageError)


def base_image(plan: MediaPlan, src: str | Path, *, max_edge: int = 0) -> "PILImage":
    """源文件 → 一张**原图**：图片走 Pillow，视频抽一帧。

    返回的图片与文件句柄无关，调用方负责 ``close()``。

    Args:
        plan: 类型服务给的处置计划（决定走哪条解码路）。
        src: 源文件路径。
        max_edge: 视频抽帧的长边上限（像素）。图片不用它 —— Pillow 那边是按
            spec 逐级 ``thumbnail()``，多解一次大图而已。``0`` = 不限制。
    """
    if plan.kind is MediaKind.VIDEO:
        return extract_frame(src, max_edge=max_edge or None)
    return open_normalized(src)


def render(
        src: str | Path,
        specs: Mapping[ThumbSpec, int],
) -> Dict[ThumbSpec, "PILImage"]:
    """读取 ``src``，按 ``specs`` 生成多规格缩略图。

    先问类型服务（:func:`albuswall.service.media.plan_for_file`，**按文件头
    魔数判断**，所以后缀写着 ``.jpg`` 其实是 MP4 的文件也会被认对）：格式
    不支持缩略图 → 直接抛 :class:`UnsupportedMediaError`，不把文件交给
    Pillow 试。这一句就是"缩略图链路不再自己 if 判断格式"的落点。

    解码路按格式分岔（:func:`base_image`）：图片由 Pillow 打开（EXIF 转正 +
    规范化），视频由 ffmpeg 抽一帧。之后逐 spec 缩放两边完全同一套。

    任一 spec 生成失败会向上抛；调用方按 :func:`is_permanent_render_error` 分类。
    返回的 ``PIL.Image`` 与文件句柄无关，调用方负责 close。
    """
    plan = plan_for_file(src)
    if not plan.can_thumbnail:
        raise UnsupportedMediaError(plan, src)

    from PIL import Image

    # 兼容老版本 Pillow：Resampling 枚举是 9.1+ 才有的
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

    # 视频：抽帧时就把长边压到最大 spec 的边长，别把 4K 源整张解码进内存。
    base = base_image(plan, src, max_edge=max(specs.values(), default=0))
    result: Dict[ThumbSpec, "PILImage"] = {}
    try:
        for spec, size in specs.items():
            thumb = base.copy()
            thumb.thumbnail((size, size), resample)
            result[spec] = thumb
    finally:
        base.close()
    return result
