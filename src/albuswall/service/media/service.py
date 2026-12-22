#
"""``MediaTypeService`` —— 资产类型的**处理决策**层（问"怎么办"，不做处理）。

它回答的问题只有一个：**拿到这个资产，各处该拿它怎么办。**

===========================  ============================================
问题                          方法
===========================  ============================================
这个 MIME 怎么处理            :meth:`MediaTypeService.plan_for_mime`
这个后缀怎么处理              :meth:`MediaTypeService.plan_for_suffix`
这个名字 / 路径怎么处理       :meth:`MediaTypeService.plan_for_path`
这个文件（看内容）怎么处理    :meth:`MediaTypeService.plan_for_file`
这条资产记录怎么处理          :meth:`MediaTypeService.plan_for_asset`
这类格式的后缀清单            :meth:`MediaTypeService.suffixes`
===========================  ============================================

为什么要单独一层
----------------
在它之前，"这是个什么文件"的判断散落在六处后缀集合、"是不是图片"靠
``mime_type.startswith("image/")`` 现场拼，于是出现了这几种互相打脸的行为：

* 缩略图链路不管格式，直接交给 Pillow 试 —— 视频 / PDF 要炸一次才留下
  永久失败标记；
* 界面预览同样不管格式，直接交给 ``QImageReader`` 试 —— 炸在加载线程里，
  用户只看到一片空白；
* 导入路径认得出视频、缩略图路径与界面却完全不知道视频的存在。

所以判断收口到这里：**一处回答"能不能缩略 / 能不能预览 / 画什么占位"**，
缩略图链路、界面预览、导入规则各自按 :class:`MediaPlan` 办事。

它**不是**文件处理
------------------
本服务不读图、不抽帧、不解码、不写盘、不碰 Qt —— 那是
:mod:`albuswall.utils.image`（Pillow）、``QImageReader``（界面）、
``service/thumbnail/renderer.py``（纯计算）的活。这条边界是硬要求：

* Qt 被限制在 UI 层，服务层不能 import 它；
* 导入链路的进程池里要能直接调用（无 Qt、无 DB、无容器）。

因此本模块是**无状态纯函数 + 一个薄服务壳**：同样的输入永远得到同样的
:class:`MediaPlan`，可以在任意线程 / 子进程里调用，也可以安全地缓存。

唯一一次 IO 在 :meth:`MediaTypeService.plan_for_file`：读文件头做魔数
判断（4 KiB）。要"后缀和内容对不上也认对"就必须读这一下；只要按名字判断
就用 :meth:`plan_for_path`（零 IO）。

未知格式是一种结论，不是异常
----------------------------
认不出的格式得到 ``kind=UNKNOWN`` / ``format=UnknownFormat.UNKNOWN``，
两种能力都是 ``False``，占位是 ``"unknown"``。调用方据此画占位、跳过渲染，
**不要**再自己去试一次解码器 —— 试的结果我们早就知道了。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from albuswall.common.media import (
    AssetFormat,
    MediaKind,
    UnknownFormat,
    detect_file,
    format_for_mime,
    format_for_path,
    format_for_suffix,
    kind_for_mime,
    normalize_mime,
    suffixes_of,
)
from albuswall.service.shared import Described

__all__ = [
    "OCTET_STREAM",
    "MediaPlan",
    "MediaTypeService",
    "plan_for_asset",
    "plan_for_file",
    "plan_for_head",
    "plan_for_mime",
    "plan_for_path",
    "plan_for_suffix",
]

#: 认不出时的 MIME —— 与 ``import_/processing.py`` 的 ``MAGIC_LAX`` 降级值、
#: ``assets.mime_type`` 的默认值同一串。
OCTET_STREAM = UnknownFormat.UNKNOWN.mime

#: 决策依据（写日志 / 诊断用，不参与行为）。
EVIDENCE_MAGIC = "magic"
EVIDENCE_MIME = "mime"
EVIDENCE_SUFFIX = "suffix"
EVIDENCE_FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class MediaPlan:
    """一种资产类型**该怎么处理**。

    ``can_thumbnail`` / ``can_preview`` 都来自格式规格表
    （:class:`~albuswall.common.media.formats.FormatSpec`），不是现场判断：

    * ``can_thumbnail`` —— 缩略图链路（Pillow）能不能渲染它；
    * ``can_preview``   —— 界面（``QImageReader``）能不能按图显示它。

    两者互不蕴含：PSD 能出缩略图但不能预览，SVG 能预览但不能出缩略图
    （Pillow 不认矢量），HEIC 两边都不行。调用方各取所需，不要拿一个当
    另一个用。
    """

    #: 大类型（图 / 视频 / 音频 / 文档 / 未知）。
    kind: MediaKind
    #: 具体格式（认不出就是 :class:`UnknownFormat` 的 ``UNKNOWN``）。
    format: AssetFormat
    #: 规范 MIME —— 可直接写进 ``assets.mime_type``。
    mime: str
    #: 该格式的后缀（小写、带点）。
    suffixes: tuple[str, ...] = ()
    #: 能不能生成缩略图。
    can_thumbnail: bool = False
    #: 能不能在界面上按图预览。
    can_preview: bool = False
    #: 结论的依据：``magic`` / ``mime`` / ``suffix`` / ``fallback``。
    evidence: str = EVIDENCE_FALLBACK

    # ---------------------------------------------------------------- 语义
    @property
    def placeholder(self) -> str:
        """界面占位键 —— 就是大类型的字符串值（``image`` / ``video`` / …）。

        界面按它选占位图标 / 文案，不需要认识 :class:`AssetFormat`。
        """
        return self.kind.value if isinstance(self.kind, MediaKind) else str(self.kind)

    @property
    def is_known(self) -> bool:
        """这个格式我们**认识**（有规格、知道能力）吗。"""
        return self.format is not UnknownFormat.UNKNOWN

    @property
    def is_unknown(self) -> bool:
        """:attr:`is_known` 的反面（读起来顺一点）。"""
        return not self.is_known

    def __bool__(self) -> bool:
        # 永远为真：``if plan:`` 不该被误读成"能不能缩略"。
        # 要判能力请用 ``plan.can_thumbnail`` / ``plan.can_preview``。
        return True


def _plan_from_format(fmt: AssetFormat, *, evidence: str) -> MediaPlan:
    """已知格式 → 计划（能力全部来自规格表，这里不加判断）。"""
    return MediaPlan(
        kind=fmt.kind,
        format=fmt,
        mime=fmt.mime,
        suffixes=fmt.suffixes,
        can_thumbnail=fmt.can_thumbnail,
        can_preview=fmt.can_preview,
        evidence=evidence,
    )


def _plan_unknown(*, mime: str = "", evidence: str = EVIDENCE_FALLBACK) -> MediaPlan:
    """认不出 → 计划：能力全无，MIME 用归一后的输入或 ``octet-stream``。

    注意 ``kind`` 仍可能不是 ``UNKNOWN`` —— ``image/x-canon-cr2`` 这类
    "顶层域说得清、格式没收录"的 MIME 会被归成 ``IMAGE``（占位按图片画），
    但两种能力仍然都是 ``False``（我们确实不会处理它）。要区分"认识"与
    "属于哪一类"，看 :attr:`MediaPlan.is_known` 与 :attr:`MediaPlan.kind`。
    """
    normalized = normalize_mime(mime) if mime else ""
    return MediaPlan(
        kind=kind_for_mime(normalized) if normalized else MediaKind.UNKNOWN,
        format=UnknownFormat.UNKNOWN,
        mime=normalized or OCTET_STREAM,
        suffixes=(),
        can_thumbnail=False,
        can_preview=False,
        evidence=evidence,
    )


# ============================================================
# 纯函数入口（服务层 / 进程池直接调用，不需要实例）
# ============================================================
def plan_for_mime(mime: str | None) -> MediaPlan:
    """MIME → 计划。查不到表就按顶层域归大类，能力一律 ``False``。"""
    fmt = format_for_mime(mime)
    if fmt is not None:
        return _plan_from_format(fmt, evidence=EVIDENCE_MIME)
    return _plan_unknown(mime=mime or "", evidence=EVIDENCE_FALLBACK)


def plan_for_suffix(suffix: str | None) -> MediaPlan:
    """后缀 → 计划（零 IO，只看名字）。认不出返回未知计划。"""
    fmt = format_for_suffix(suffix)
    if fmt is not None:
        return _plan_from_format(fmt, evidence=EVIDENCE_SUFFIX)
    return _plan_unknown(evidence=EVIDENCE_FALLBACK)


def plan_for_path(path: str | Path | None) -> MediaPlan:
    """路径 / 文件名 → 计划（零 IO，只看后缀）。"""
    fmt = format_for_path(path)
    if fmt is not None:
        return _plan_from_format(fmt, evidence=EVIDENCE_SUFFIX)
    return _plan_unknown(evidence=EVIDENCE_FALLBACK)


def plan_for_head(
        head: bytes | None,
        *,
        suffix: str | None = None,
        mime: str | None = None,
) -> MediaPlan:
    """**头部字节** → 计划：魔数优先，认不出才退回后缀 / MIME。

    这是"后缀和内容对不上也认对"的那条路径，纯函数（不读盘），可以在
    进程池里调用。``head`` 为空 / 认不出时用 ``suffix``（次选）和 ``mime``
    （末选）兜底，都认不出才是未知计划。
    """
    fmt = _match_format(head)
    if fmt is not None:
        return _plan_from_format(fmt, evidence=EVIDENCE_MAGIC)
    if suffix:
        fmt = format_for_suffix(suffix)
        if fmt is not None:
            return _plan_from_format(fmt, evidence=EVIDENCE_SUFFIX)
    if mime:
        fmt = format_for_mime(mime)
        if fmt is not None:
            return _plan_from_format(fmt, evidence=EVIDENCE_MIME)
    return _plan_unknown(mime=mime or "", evidence=EVIDENCE_FALLBACK)


def _match_format(head: bytes | None) -> AssetFormat | None:
    """``magic.match_format`` 的薄封装（集中在这里 import，便于裁剪）。"""
    if not head:
        return None
    from albuswall.common.media import match_format

    return match_format(head)


def plan_for_file(path: str | Path | None, *, probe: bool = True) -> MediaPlan:
    """文件 → 计划：**读文件头**做魔数判断，认不出才看后缀。

    :param probe: ``True``（默认）读一次文件头（4 KiB）。``False`` 时等价于
        :func:`plan_for_path`，不碰磁盘。
    """
    if path is None:
        return _plan_unknown(evidence=EVIDENCE_FALLBACK)
    target = Path(str(path))
    suffix = target.suffix
    if probe:
        fmt = detect_file(target)
        if fmt is not None:
            return _plan_from_format(fmt, evidence=EVIDENCE_MAGIC)
    return plan_for_suffix(suffix)


def plan_for_asset(asset: Any) -> MediaPlan:
    """资产（DTO / Row / dict）→ 计划。

    先信 ``mime_type``（导入时按魔数定下的，库里那个字符串字段）；它缺失或
    认不出时退回 ``file_path`` / ``original_name`` 的后缀 —— 老数据、手工
    插库、``MAGIC_LAX`` 降级成 ``octet-stream`` 的行都靠这一步救回来。
    """
    mime = _field(asset, "mime_type") or _field(asset, "mime")
    if mime:
        plan = plan_for_mime(str(mime))
        if plan.is_known:
            return plan
    for key in ("file_path", "path", "original_name", "file_name"):
        path = _field(asset, key)
        if path:
            fallback = plan_for_path(str(path))
            if fallback.is_known:
                return fallback
    if mime:
        return plan_for_mime(str(mime))
    return _plan_unknown(evidence=EVIDENCE_FALLBACK)


def _field(source: Any, key: str) -> Any:
    """从 dict 或任意对象上取字段；取不到返回 ``None``。"""
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(key)
    value = getattr(source, key, None)
    if value is not None:
        return value
    try:  # sqlite3.Row 之类：只有 ``__getitem__`` 的映射
        return source[key]
    except Exception:
        return None


# ============================================================
# 服务壳
# ============================================================
class MediaTypeService(Described):
    """资产类型服务：**唯一的**"这个格式怎么办"入口。

    无状态、无依赖、无信号 —— 构造它就是拿个调用入口（界面侧
    ``self.service("media_type_service")``，装配层放进容器）。所有方法都
    委托给上面的纯函数，因此同一个回答在界面线程、服务层、进程池里完全
    一致。
    """

    def __init__(self) -> None:
        self._plans: dict[str, MediaPlan] = {}

    # ------------------------------------------------------------------ 计划
    def plan_for_mime(self, mime: str | None) -> MediaPlan:
        """MIME → 计划（带一级缓存：MIME 空间是封闭且很小的）。"""
        key = normalize_mime(mime) if mime else ""
        cached = self._plans.get(key)
        if cached is not None:
            return cached
        plan = plan_for_mime(mime)
        self._plans[key] = plan
        return plan

    def plan_for_suffix(self, suffix: str | None) -> MediaPlan:
        """后缀 → 计划。"""
        return plan_for_suffix(suffix)

    def plan_for_path(self, path: str | Path | None) -> MediaPlan:
        """路径 / 文件名 → 计划（零 IO）。"""
        return plan_for_path(path)

    def plan_for_file(self, path: str | Path | None, *, probe: bool = True) -> MediaPlan:
        """文件 → 计划（默认读文件头：魔数优先）。"""
        return plan_for_file(path, probe=probe)

    def plan_for_asset(self, asset: Any) -> MediaPlan:
        """资产记录 → 计划（``mime_type`` 优先，后缀兜底）。"""
        return plan_for_asset(asset)

    # ------------------------------------------------------------------ 便捷
    def can_thumbnail(self, *, mime: str | None = None,
                      suffix: str | None = None) -> bool:
        """这个格式能不能出缩略图（供不关心 :class:`MediaPlan` 的调用方）。"""
        if mime:
            return self.plan_for_mime(mime).can_thumbnail
        return plan_for_suffix(suffix).can_thumbnail

    def can_preview(self, *, mime: str | None = None,
                    suffix: str | None = None) -> bool:
        """这个格式能不能在界面上按图预览。"""
        if mime:
            return self.plan_for_mime(mime).can_preview
        return plan_for_suffix(suffix).can_preview

    def kind_of(self, *, mime: str | None = None,
                suffix: str | None = None) -> MediaKind:
        """这个格式属于哪个大类型。"""
        if mime:
            return self.plan_for_mime(mime).kind
        return plan_for_suffix(suffix).kind

    def suffixes(self, *kinds: MediaKind) -> tuple[str, ...]:
        """某（几）个大类型下的后缀清单（不传 = 全部已知格式）。

        界面候选列表 / 导入规则默认值都从这里取，不再各自写死一份。
        """
        return suffixes_of(*kinds)

    # ------------------------------------------------------------------ 自省
    def _describe_fields(self, *, verbose: bool):
        yield f"cached_plans={len(self._plans)}"
        if verbose:
            yield f"suffixes={len(suffixes_of())}"
