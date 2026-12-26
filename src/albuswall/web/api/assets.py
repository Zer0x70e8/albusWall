#
"""``api/assets`` —— 资产域：详情 / 缩略图 / 原图 / 收藏 / 隐藏 / 删除 / 标签 / 相册。

读走 :func:`albuswall.web.api.read`（请求线程直接调），写走
:func:`albuswall.web.api.write`（排队回主循环线程）—— 这条分工与本包其余模块一致，
也与 IPC 的 ``asset.*`` 命令面同源。

两个「文件」端点的分工
======================

* ``GET /api/assets/{uuid}/thumbnail?spec=small`` —— **缩略图**（PNG，来自
  ``ThumbnailRepository``）。网格用它；还没有就回 404，**同时**把这一张交给
  ``ThumbnailService`` 按需生成（见 :func:`get_thumbnail` 的注释），前端退避
  重试几次就拿到了；
* ``GET /api/assets/{uuid}/media`` —— **原图 / 原文件**（``FileResponse``，
  ``Content-Type`` 跟着文件走）。详情页的大图 / 视频 / 音频用它。

为什么原图用 ``ALLOW_ALL`` 口径取路径：回收站里的资产也要能在详情页看（进去
就是「恢复还是硬删」的判断依据），隐藏 / 离线同理。这两个端点的定位是「把这一行
实体的字节交出去」，可见性由**路由之外的列表**决定（能打开详情页说明已经在列表
里见过了）；这台服务只跑在回环地址上，没有账号体系那套授权要做。

详情页那一整份数据（``GET /api/assets/{uuid}``）是同一套纪律，口径见
:func:`_detail_visibility`：视图口径**只放宽、不收窄**（放行它允许的隐藏原因 +
恒定放行被隐藏），但**不**要求这张还属于这个集合 —— 否则改个标签 / 改个相册
归属（"加个标签这张图就变成被隐藏了"这种）在列表刷新之前点开就是
``no asset <uuid>``，连把标签摘掉 / 取消隐藏的入口都没了。删除例外：删掉就是要
「不在这儿了」，普通视图照旧 404。
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.visibility import (
    ALLOW_ALL,
    THUMBNAIL_ON_DEMAND,
    VISIBLE,
    AssetVisibility,
)
from albuswall.log import getLogger

from . import domain_errors, jsonable, read, write

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = [
    "AlbumMembershipBody",
    "FavoriteBody",
    "HiddenBody",
    "TagsBody",
    "install",
]

from albuswall.service.thumbnail.preview import render_preview_file
from albuswall.utils.timing import Stopwatch

_logger = getLogger(__name__)

#: 详情页一次请求超过这个耗时（毫秒）就按 WARNING 记一条（安静日志也看得见）。
_SLOW_DETAIL_MS: float = 300.0

#: 原图超过这个大小（字节）就在 DEBUG 里点名"客户端要下载 + 解码这么大一张"。
_BIG_MEDIA_BYTES: int = 2 * 1024 * 1024

#: 详情页预览图的缓存根（``<cache>/preview``）；进程内只解析一次。
_preview_root_cache: Path | None = None


def _preview_root(container: "Container") -> Path:
    """预览图放哪：``<cache>/preview``（跟着 ``--path cache=…`` 走）。"""
    global _preview_root_cache
    if _preview_root_cache is not None:
        return _preview_root_cache
    root: Path | None = None
    try:
        from albuswall.__about__ import __config_file_name__
        from albuswall.configue import MISSING, get_value
        from albuswall.plugin.conf import config_namespace

        value = get_value(config_namespace(container), __config_file_name__,
                          ("path", "cache"))
        if value is not MISSING and value and str(value).strip():
            root = Path(str(value)) / "preview"
    except Exception:  # noqa: BLE001 - 取不到配置就用平台默认缓存目录
        root = None
    if root is None:
        from albuswall.infrastructure.platform.paths import get_cache_dir

        root = get_cache_dir("AlbusWall", "Zer0x70e8") / "preview"
    _preview_root_cache = root
    return root


#: 缩略图规格名（``ThumbSpec`` 的取值）。写在这里是为了给 400 一个明确的候选
#: 列表；真正的拼路径口径还是在 ``ThumbnailPaths.resolve`` 那边。
_THUMB_SPECS = ("small", "medium", "large")


class FavoriteBody(BaseModel):
    """``POST /api/assets/{uuid}/favorite`` 的请求体。"""

    favorite: bool = True


class HiddenBody(BaseModel):
    """``POST /api/assets/{uuid}/hidden`` 的请求体。"""

    hidden: bool = True


class TagsBody(BaseModel):
    """``POST /api/assets/{uuid}/tags`` 的请求体（全量设置，不是增量）。"""

    tags: list[UUID]


class AlbumMembershipBody(BaseModel):
    """``POST /api/assets/{uuid}/albums`` 的请求体：这张图**应该**在哪些相册里。

    传的是**目标的完整集合**（不是差量）：这一层算出增删，再分别调
    ``add_to_album`` / ``remove_from_album`` —— 界面只表达「想要的结果」，
    与 Qt 详情页的相册选择浮层同一个口径（``album_membership_requested``）。
    """

    albums: list[UUID]


def install(app: Any, container: "Container") -> None:
    """把资产域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api/assets", tags=["assets"])

    # ------------------------------------------------------------------ 读
    @router.get("/{asset_uuid}")
    def get_asset(asset_uuid: UUID, album: str = "", expr: str = ""
                  ) -> dict[str, Any]:
        """详情页的一整份数据：资产 + 标签 + 所属相册 + 导航定位。

        ``album`` 是详情页从哪个相册点进来的（查询参数）：给了它才有
        ``navigation``（上一张 / 下一张 / 第几张 / 共几张）。不给就只回前三个 ——
        详情页不依赖它，只是少了翻页能力。

        ``expr`` 是**当前视图的查询表达式**（搜索栏那一行字）：给了它就按这个
        集合定位 —— 搜索结果的第 3 张点开显示"3 / 12"，不会变成整本相册的
        "第 47 张 / 共 200 张"。它与 ``album`` 二选一（``expr`` 优先，因为它里面
        已经写了 ``in:<相册>``）。

        这两个参数**只决定「放宽哪些隐藏原因」与翻页定位**，不决定这一行是不是
        还在集合里：单张读的口径见 :func:`_detail_visibility`（只放宽、不收窄，
        删除照旧挡）。
        """
        sw = Stopwatch("web.detail")
        view = read(container, "view_service")
        with sw.phase("asset"):
            asset = view.get_asset(
                asset_uuid,
                visibility=_detail_visibility(container, view, album, expr))
        if asset is None:
            raise HTTPException(status_code=404, detail=f"no asset {asset_uuid}")

        with sw.phase("tags"):
            tags = _tags_of(container, asset_uuid)
        with sw.phase("albums"):
            albums = _albums_of(view, asset_uuid)
        with sw.phase("navigation"):
            navigation = _navigation(container, view, album, asset_uuid, expr)
        sw.log(_logger, slow_ms=_SLOW_DETAIL_MS,
               asset=str(asset_uuid)[:8], album=(album or "")[:8] or "-")
        return {
            "asset": jsonable(asset),
            "tags": tags,
            "albums": albums,
            "navigation": navigation,
        }

    @router.get("/{asset_uuid}/thumbnail")
    def get_thumbnail(asset_uuid: UUID, spec: str = "medium") -> FileResponse:
        """某个资产的一张缩略图（PNG）。

        没有缩略图（还没生成 / 这个格式没有）回 404 —— 前端据此画占位，而不是
        把失败吞掉。生成是**按需**的，而且**就在这里按需**：这一次 404 顺手把
        「这张图有人要看」交给 ``ThumbnailService`` 排任务（见
        :func:`_request_generation`），前端退避重试几次就拿到了。

        为什么端点自己排任务，而不是只靠 ``ViewService.assets_viewed`` 那条
        广播：那条广播是**一页一批**的，而 ``request_bulk`` 一次最多排
        ``batch_size``（默认 32）个，Web 网格一页是 60 张 —— 一页里排在后面的
        那二十几张**永远排不上**，滚回去重看也不会再广播（那一页已经加载过）。
        结果就是"整页整片地出不来"，正是这个端点要修的症状。让每一次 404 只
        排**它自己这一张**（``request`` 的上限是 1），谁被看到谁生成，页大小与
        ``batch_size`` 的差值不再决定谁出图。
        """
        if spec not in _THUMB_SPECS:
            raise HTTPException(
                status_code=400,
                detail=f"unknown spec {spec!r}; expected one of {_THUMB_SPECS}",
            )
        paths = read(container, "thumbnail_repo").get_paths(asset_uuid)
        full = paths.resolve(spec) if paths is not None else None
        if not full or not Path(full).is_file():
            _request_generation(container, asset_uuid)
            raise HTTPException(status_code=404, detail="no thumbnail for this asset")
        return FileResponse(full, media_type="image/png")

    @router.get("/{asset_uuid}/preview")
    def get_preview(asset_uuid: UUID, max: int = 2560) -> FileResponse:
        """**详情页看的那张图**：原图按显示尺寸缩下来的 JPEG（长边 ≤ ``max``）。

        与 ``/media`` 的分工：

        * 这个 —— 给眼睛看的。原图 19.6 MB / 28.7MP，浏览器要整份下载 + 解码；
          缩到 2560 长边之后是 ~0.4 MB，掉一个数量级（手机隧道上是几秒 vs 几十
          毫秒）；
        * ``/media`` —— 给"要原样"的：下载原图、100% 查看、视频 / 音频。

        按需生成 + 落盘缓存（``service/thumbnail/preview.py``）：第一次 ~200ms，
        之后是文件直读。解码不了（不是图片 / 文件坏了）就 **302 回 ``/media``** ——
        详情页宁可慢一点，也不能没图。
        """
        view = read(container, "view_service")
        raw = view.get_asset_full_path(asset_uuid, visibility=ALLOW_ALL)
        if not raw:
            raise HTTPException(
                status_code=404,
                detail="this asset has no readable file (offline source?)")
        path = Path(raw)
        if not path.is_file():
            raise HTTPException(
                status_code=404, detail=f"file is gone on disk: {path.name}")

        mime = (view.get_asset(asset_uuid, visibility=ALLOW_ALL).mime_type
                if view.get_asset(asset_uuid, visibility=ALLOW_ALL) else "") or ""
        if not str(mime).startswith("image/"):
            # 视频 / 音频 / 文档没有"缩一下"这回事：直接给原文件
            return FileResponse(
                path,
                media_type=mimetypes.guess_type(path.name)[0]
                or "application/octet-stream")
        rendered = render_preview_file(raw, _preview_root(container), max_edge=max)
        if rendered is None:
            return FileResponse(
                path, media_type=mimetypes.guess_type(path.name)[0]
                or "application/octet-stream")
        return FileResponse(
            rendered, media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=86400"})

    @router.get("/{asset_uuid}/media")
    def get_media(asset_uuid: UUID) -> FileResponse:
        """原图 / 原文件（详情页的大图、视频、音频都从这里取）。"""
        view = read(container, "view_service")
        raw = view.get_asset_full_path(asset_uuid, visibility=ALLOW_ALL)
        if not raw:
            raise HTTPException(
                status_code=404,
                detail="this asset has no readable file (offline source?)")
        path = Path(raw)
        if not path.is_file():
            raise HTTPException(
                status_code=404, detail=f"file is gone on disk: {path.name}")
        media_type, _encoding = mimetypes.guess_type(path.name)
        # 记一句"这个原图多大"：详情页拿的是**原文件**（不缩放），浏览器要把它
        # 整个下载 + 解码 —— 十几 MB / 28MP 的图就是"打开详情页慢"的那种。
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size >= _BIG_MEDIA_BYTES:
            _logger.debug(
                "web.media: serving the ORIGINAL of %s (%.1f MB) — the client "
                "has to download and decode all of it",
                str(asset_uuid)[:8], size / 1e6)
        # 视频 / 音频要能拖动进度条：FileResponse 自己带 Range 支持。
        return FileResponse(path, media_type=media_type or "application/octet-stream")

    # ------------------------------------------------------------------ 写
    @router.post("/{asset_uuid}/favorite")
    def set_favorite(asset_uuid: UUID, body: FavoriteBody) -> dict[str, Any]:
        """收藏 / 取消收藏（写路径：排队回主循环线程）。"""
        ops = read(container, "asset_ops_service")
        with domain_errors():
            result = write(
                container,
                lambda: ops.set_favorite(asset_uuid, body.favorite))
        return jsonable(result)

    @router.post("/{asset_uuid}/hidden")
    def set_hidden(asset_uuid: UUID, body: HiddenBody) -> dict[str, Any]:
        """隐藏 / 取消隐藏（不删、不进回收站，只是从句默认读路径里消失）。"""
        ops = read(container, "asset_ops_service")
        with domain_errors():
            result = write(
                container,
                lambda: ops.set_hidden([asset_uuid], body.hidden))
        return jsonable(result)

    @router.post("/{asset_uuid}/trash")
    def trash_asset(asset_uuid: UUID) -> dict[str, Any]:
        """软删（进回收站，保留期到期后才真的清文件）。"""
        ops = read(container, "asset_ops_service")
        with domain_errors():
            result = write(container, lambda: ops.trash([asset_uuid]))
        return jsonable(result)

    @router.post("/{asset_uuid}/restore")
    def restore_asset(asset_uuid: UUID) -> dict[str, Any]:
        """从回收站恢复。"""
        ops = read(container, "asset_ops_service")
        with domain_errors():
            result = write(container, lambda: ops.restore([asset_uuid]))
        return jsonable(result)

    @router.post("/{asset_uuid}/tags")
    def set_tags(asset_uuid: UUID, body: TagsBody) -> dict[str, Any]:
        """全量设置这张图的标签（多退少补，幂等）。"""
        tagging = read(container, "asset_tag_service")
        with domain_errors():
            result = write(
                container,
                lambda: tagging.set(asset_uuid, list(body.tags)))
        return jsonable(result) | {"tags": _tags_of(container, asset_uuid)}

    @router.post("/{asset_uuid}/albums")
    def set_albums(asset_uuid: UUID, body: AlbumMembershipBody) -> dict[str, Any]:
        """把这张图的相册归属改成这一组（差量由服务层算，这里只算增删两次调用）。"""
        view = read(container, "view_service")
        ops = read(container, "asset_ops_service")
        current = {str(u) for u in view.list_asset_album_uuids(asset_uuid)}
        wanted = {str(u) for u in body.albums}
        to_add = [u for u in dict.fromkeys(map(str, body.albums))
                  if u not in current]
        to_remove = [u for u in current if u not in wanted]

        with domain_errors():
            added = write(
                container,
                lambda: _membership(ops, "add_to_album", to_add, asset_uuid))
            removed = write(
                container,
                lambda: _membership(ops, "remove_from_album", to_remove,
                                    asset_uuid))
        return {
            "asset_uuid": str(asset_uuid),
            "added": jsonable(added),
            "removed": jsonable(removed),
            "albums": _albums_of(read(container, "view_service"), asset_uuid),
        }

    app.include_router(router)


# ===========================================================================
# 内部
# ===========================================================================

def _request_generation(container: "Container", asset_uuid: UUID) -> bool:
    """告诉缩略图服务「这张图现在有人要看」（不等到出图）。

    这是 :func:`get_thumbnail` 的 404 分支。三件事刻意这样定：

    * **用 ``container.get`` 而不是 :func:`read`** —— 缩略图服务缺席（单测 /
      只装了仓储的装配）时不该把一次 404 变成 503，图该是什么还是什么；
    * **不抛异常** —— 排不上任务就老老实实 404，前端会退避重试；一次生成排不上
      不该让「取一张图」变成 500；
    * **可见性用 ``THUMBNAIL_ON_DEMAND``** —— 与装配层 ``assets_viewed`` 那条
      转发同一个口径：「回收站」与「被隐藏」库视图里的资产都要能出图（隐藏的
      资产界面上看得见，凭什么不给缩略图）；「源离线」照旧不放行，拔盘时不该
      为一张旧图去碰读不出来的挂载点。
    """
    try:
        service = container.get("thumbnail_service")
        request = getattr(service, "request", None)
        if not callable(request):
            return False
        return bool(request(asset_uuid, visibility=THUMBNAIL_ON_DEMAND))
    except Exception:  # noqa: BLE001 - 排不上任务不该让取图变 500
        _logger.exception(
            "web: requesting a thumbnail for %s failed; serving 404", asset_uuid)
        return False


def _membership(ops: Any, method: str, target_albums: list[str],
                asset_uuid: UUID) -> Any:
    """对一组相册逐个执行 ``add_to_album`` / ``remove_from_album``。

    ``AssetOpsService`` 的两个动词是「一个相册 × 一批资产」，而详情页收集到的是
    「一张资产 × 一批相册」—— 方向相反，所以这里循环一次。空集合直接跳过（不白
    调服务，也不让服务报"空批次"）。
    """
    runner = getattr(ops, method)
    results = [runner(album_uuid, [asset_uuid]) for album_uuid in target_albums]
    return {
        "albums": target_albums,
        "results": [jsonable(item) for item in results],
    }


def _detail_visibility(
        container: "Container", view: Any, album: str, expr: str,
) -> AssetVisibility:
    """详情页读**单张**资产的可见性口径 —— **只放宽、不收窄**，删除照旧挡。

    两半，职责不同。

    **放宽（跟着当前视图口径走）**
        ``expr`` 给了就用它：那一行就是当前视图，``QueryService.visibility_for``
        算出它放行哪些隐藏原因（回收站放行软删 / 被隐藏页看隐藏 / 未挂载页看离线
        切片）；没给 ``expr`` 就退回 ``album`` 换算的 scope 口径
        （``ViewService.scope_visibility``）。读失败（坏表达式 / 替身没这个方法）
        退回默认口径，不让详情页 500。

        在视图口径之上**恒定再放行 ``USER_HIDDEN``**：「被隐藏」的内容口径是挂着
        ``hidden`` 标签闭包的资产（含挂在该子树下的别名 → 别名指向的标签及其子树，
        见 ``repositories/utils/visibility.py``），所以**给一张图加个落在闭包里的
        标签，它就当场变成「被隐藏」**。这时列表还没刷新（网格里那一格还在），
        点同一格要是 404，界面就弹 ``cannot open this asset: no asset …`` 并关掉
        详情页 —— 连把标签摘掉 / 取消隐藏的入口都没了。**除删除以外的编辑，到
        列表刷新之前这张都得还看得见。**

    **不收窄**
        VIEW 口径里那些**正条件切片**一律丢掉：``only`` 的「只看已删 / 只看隐藏 /
        只看离线」、``in:<物理相册>`` 的 ``member_album_uuids``、
        ``in:<重复>`` 的 ``member_tag_uuids``。它们说的是「这张是不是**还在**这个
        集合里」，而改标签 / 改相册归属恰恰会改成员 —— 拿它读单张就又变成
        「格子里有、点开 404」。成员关系归列表管：口径放宽到「这个视图允许看见
        哪些隐藏原因」就够了。

    **删除照旧挡**
        ``DELETED`` / ``SOURCE_DELETED`` 只在视图口径自己放行时才放行（回收站
        视图与 ``deleted:true`` 会给）。普通视图点一张刚被删掉的图仍然是 404 ——
        删掉就是要「不在这儿了」，与其它编辑不是一回事（删完详情页那边自己也
        立刻把它从网格里摘掉，见 ``app.js::removeFromGrid``）。
    """
    base = _view_visibility(container, view, album, expr)
    # ``only`` 里的原因本来就是放行的（见 AssetVisibility.allows）—— 收进 allow，
    # 丢掉切片本身：回收站视图照样读得到已删的那张，但不再要求「它必须是删掉的」。
    allow = set(base.allow) | set(base.only or frozenset())
    allow.add(HiddenReason.USER_HIDDEN)
    return AssetVisibility(
        allow=frozenset(allow), offline_sources=base.offline_sources)


def _view_visibility(
        container: "Container", view: Any, album: str, expr: str,
) -> AssetVisibility:
    """当前视图的可见性口径（不含切片的那一半，见 :func:`_detail_visibility`）。

    有 ``expr`` 时以表达式为准（与列表 / 邻居定位同一个算法）；
    只有没给 ``expr`` 时才退回 ``album`` 参数换算的 scope 口径；都没给 = 默认口径。
    """
    if expr:
        query = container.get("query_service")
        resolve = getattr(query, "visibility_for", None)
        if callable(resolve):
            try:
                resolved = resolve(expr)
            except Exception:  # noqa: BLE001 - 表达式坏了不该让详情页 500
                resolved = None
            if resolved is not None:
                return resolved
    scope_of = getattr(view, "scope_visibility", None)
    if album and callable(scope_of):
        try:
            return scope_of(album)
        except Exception:  # noqa: BLE001 - 相册 uuid 坏了不该让详情页打不开
            return VISIBLE
    return VISIBLE


def _tags_of(container: "Container", asset_uuid: UUID) -> list[dict[str, Any]]:
    """这张资产挂的标签（读不到就空列表 —— 标签是锦上添花，不该拦详情页）。"""
    tagging = container.get("asset_tag_service")
    lister = getattr(tagging, "list_of_asset", None)
    if not callable(lister):
        return []
    try:
        return [jsonable(tag) for tag in lister(asset_uuid)]
    except Exception:  # noqa: BLE001 - 标签读失败不该让详情页 500
        return []


def _albums_of(view: Any, asset_uuid: UUID) -> list[dict[str, Any]]:
    """这张资产所属的物理相册（uuid + title；只读路径）。"""
    try:
        uuids = view.list_asset_album_uuids(asset_uuid)
    except Exception:  # noqa: BLE001 - 旧口径 / 替身没有这个方法
        return []
    albums = []
    for album_uuid in uuids:
        album = view.get_album(album_uuid)
        if album is None:
            continue
        albums.append({"uuid": str(album.uuid), "title": album.title})
    return albums


def _navigation(
        container: "Container",
        view: Any,
        album: str,
        asset_uuid: UUID,
        expr: str = "",
) -> dict[str, Any] | None:
    """详情页的翻页定位：``(上一张, 下一张, 第几张, 共几张)``。

    ``album`` 为空（详情页不是从某个相册点进来的）时返回 ``None`` —— 没有作用域
    就没有"上一张 / 下一张"可言。

    ``expr`` 给了就按**查询集合**定位（搜索栏那一行字，含排序与条件）；
    否则按相册集合定位。两者都走同一个「集合 → 上下一张」实现。
    """
    target = album
    if expr:
        query = container.get("query_service")
        runner = getattr(query, "neighbours", None)
        if callable(runner):
            try:
                previous, following, index, total = runner(expr, asset_uuid)
            except Exception:  # noqa: BLE001 - 表达式坏了不该让详情页打不开
                return None
            return _navigation_payload(expr, previous, following, index, total)
    if not album:
        return None
    neighbours = getattr(view, "get_asset_neighbours", None)
    if not callable(neighbours):
        return None
    try:
        previous, following, index, total = neighbours(album, asset_uuid)
    except Exception:  # noqa: BLE001 - 定位失败不该让详情页打不开
        return None
    return _navigation_payload(target, previous, following, index, total)


def _navigation_payload(
        scope: str,
        previous: Any,
        following: Any,
        index: int,
        total: int,
) -> dict[str, Any]:
    return {
        "scope": scope,
        "album": scope,
        "previous": str(previous) if previous else None,
        "next": str(following) if following else None,
        "index": int(index),
        "total": int(total),
    }
