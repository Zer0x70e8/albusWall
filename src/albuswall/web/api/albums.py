#
"""``api/albums`` —— 相册域：列表 / 详情 / 资产分页 / 建改名删。

口径与 CLI 的 ``album.*`` 同源（同一个 ``ViewService`` / ``AlbumService``）：
读走 :func:`albuswall.web.api.read`，写走 :func:`albuswall.web.api.write`。

虚拟相册（All / 回收站 / 离线 / 隐藏）与物理相册走**同一批接口**：列表里用
``virtual`` / ``scope`` 两个字段区分（界面据此把四个库视图排到页面底部那栏），
其余字段与行为一致 —— 分派点是 ``ViewService.get_scope``，不是这一层。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from albuswall.dto.album import AlbumCreate, AlbumUpdate
from albuswall.dto.sentinel import UNSET

from . import domain_errors, jsonable, read, write

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["AlbumCreateBody", "AlbumPatchBody", "install"]

#: 一页资产的上限 / 默认值。默认给 200：一屏网格用不了这么多，但滚动到第二屏
#: 不必再发一次请求；``limit`` 的上限拦在 :func:`_page_size`，不做静默截断。
_DEFAULT_LIMIT = 200
_MAX_LIMIT = 1000


class AlbumCreateBody(BaseModel):
    """``POST /api/albums`` 的请求体。"""

    title: str
    description: str = ""


class AlbumPatchBody(BaseModel):
    """``PATCH /api/albums/{album_uuid}`` 的请求体（PATCH 语义）。

    只带**出现过的**字段（``model_fields_set``）：没传就是不改，传了空串就是
    改成空串 —— 这与 ``AlbumUpdate`` 的 ``UNSET`` 三态是同一套语义。
    """

    title: str | None = None
    description: str | None = None


def install(app: Any, container: "Container") -> None:
    """把相册域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api", tags=["albums"])

    # ------------------------------------------------------------------ 读
    @router.get("/albums")
    def list_albums() -> list[dict[str, Any]]:
        """所有可见相册（虚拟相册在前、物理相册在后）。"""
        view = read(container, "view_service")
        return [_album_payload(view, view.get_album(uuid))
                for uuid in view.list_album_uuids()]

    @router.get("/albums/{album_uuid}")
    def get_album(album_uuid: UUID) -> dict[str, Any]:
        """一个相册的详情：DTO + 成员数（相册网格 / 页头用）。"""
        view = read(container, "view_service")
        album = view.get_album(album_uuid)
        if album is None:
            raise HTTPException(status_code=404, detail=f"no album {album_uuid}")
        payload = _album_payload(view, album)
        payload["asset_count"] = _count_members(container, album_uuid)
        return payload

    @router.get("/albums/{album_uuid}/assets")
    def list_album_assets(
            album_uuid: UUID,
            offset: int = 0,
            limit: int = _DEFAULT_LIMIT,
            tag: str = "",
    ) -> dict[str, Any]:
        """某相册里的一页资产。

        ``tag`` 非空时只留挂了这个标签（含子标签）的资产：顺序仍按相册排序口径
        （先取相册的 uuid 序列，再按标签切一刀），所以「网格里能看到的」与
        「翻页前后能看到的」是同一批、同一序。
        """
        view = read(container, "view_service")
        limit = _page_size(limit)
        offset = max(int(offset), 0)

        if tag:
            ordered, assets = _filtered_page(
                container, view, album_uuid, tag, offset, limit)
            return {
                "album_uuid": str(album_uuid),
                "offset": offset,
                "limit": limit,
                "total": len(ordered),
                "items": [jsonable(asset) for asset in assets],
            }

        assets = view.list_assets(album_uuid, offset=offset, limit=limit)
        return {
            "album_uuid": str(album_uuid),
            "offset": offset,
            "limit": limit,
            # 总数只有能拿到 uuid 序列时才算（大库上这条路会多一次查询，读不到
            # 总数不该让整页失败 —— 前端拿 None 就只显示已加载的条数）。
            "total": _total(container, view, album_uuid),
            "items": [jsonable(asset) for asset in assets],
        }

    # ------------------------------------------------------------------ 写
    @router.post("/albums", status_code=201)
    def create_album(body: AlbumCreateBody) -> dict[str, Any]:
        """新建相册。"""
        albums = read(container, "album_service")
        with domain_errors():
            album = write(container, lambda: albums.create(AlbumCreate(
                title=body.title, description=body.description)))
        return _album_payload(read(container, "view_service"), album)

    @router.patch("/albums/{album_uuid}")
    def patch_album(album_uuid: UUID, body: AlbumPatchBody) -> dict[str, Any]:
        """改相册的标题 / 描述（没传的字段不动）。"""
        albums = read(container, "album_service")
        patch = AlbumUpdate(
            title=body.title if "title" in body.model_fields_set else UNSET,
            description=(
                body.description if "description" in body.model_fields_set
                else UNSET),
        )
        if patch.is_empty():
            raise HTTPException(
                status_code=400,
                detail="nothing to patch; provide `title` and/or `description`")
        with domain_errors():
            changed = write(
                container, lambda: albums.update(album_uuid, patch))
        view = read(container, "view_service")
        album = view.get_album(album_uuid)
        if album is None:
            raise HTTPException(status_code=404, detail=f"no album {album_uuid}")
        return _album_payload(view, album) | {"updated": bool(changed)}

    @router.delete("/albums/{album_uuid}")
    def delete_album(album_uuid: UUID, cascade: bool = False) -> dict[str, Any]:
        """删相册（默认不级联删资产，``cascade=true`` 时连成员一起）。"""
        albums = read(container, "album_service")
        with domain_errors():
            deleted = write(
                container, lambda: albums.delete(album_uuid, cascade=cascade))
        return {"album_uuid": str(album_uuid), "deleted": bool(deleted)}

    app.include_router(router)


# ===========================================================================
# 内部
# ===========================================================================

def _album_payload(view: Any, album: Any) -> dict[str, Any]:
    """相册 DTO → JSON + ``virtual`` / ``scope`` 两个界面要用的判定位。

    ``scope`` 来自 ``ViewService.get_scope``（``None`` = 物理相册）。界面用它在
    相册页底部单列那个「库视图」栏（回收站 / 离线 / 隐藏），不需要自己认 uuid。
    """
    payload = jsonable(album)
    scope_of = getattr(view, "get_scope", None)
    scope = None
    if callable(scope_of):
        try:
            scope = scope_of(album.uuid)
        except Exception:  # noqa: BLE001 - 探不到就当物理相册
            scope = None
    payload["scope"] = scope
    payload["virtual"] = scope is not None
    return payload


def _page_size(limit: int) -> int:
    """把 ``limit`` 卡在 ``[1, _MAX_LIMIT]``；非法值回 400（不静默截断）。"""
    if limit <= 0:
        raise HTTPException(status_code=400, detail="limit must be positive")
    if limit > _MAX_LIMIT:
        raise HTTPException(
            status_code=400, detail=f"limit must be <= {_MAX_LIMIT}")
    return limit


def _total(container: "Container", view: Any, album_uuid: UUID) -> int | None:
    """相册成员总数（读不到就 ``None``，不拦请求）。

    优先问 ``count_assets`` —— 它回答的是**展示行数**（组展开时会比可见资产数多：
    一张资产属两个组就出现两次）。退回去数 ``get_asset_uuids`` 的长度在展开流下
    会把整条展开流拉出来算一遍，既慢又只在 flat 下才对。
    """
    counter = getattr(view, "count_assets", None)
    if callable(counter):
        try:
            return int(counter(album_uuid))
        except Exception:  # noqa: BLE001 - 总数只是提示，不该拖垮这一页
            pass
    uuids_of = getattr(view, "get_asset_uuids", None)
    if not callable(uuids_of):
        return None
    try:
        return len(uuids_of(album_uuid))
    except Exception:  # noqa: BLE001
        return None


def _count_members(container: "Container", album_uuid: UUID) -> int | None:
    """成员数：优先问 ``album_service``，缺席/不支持时退回 ``None``。"""
    service = container.get("album_service")
    counter = getattr(service, "count_members", None)
    if not callable(counter):
        return None
    try:
        return int(counter(album_uuid))
    except Exception:  # noqa: BLE001 - 虚拟相册 / 服务差异，按未知处理
        return None


def _filtered_page(
        container: "Container",
        view: Any,
        album_uuid: UUID,
        tag: str,
        offset: int,
        limit: int,
) -> tuple[list[str], list[Any]]:
    """按标签过滤的一页资产：相册顺序 ∩ 标签子树命中。

    Returns:
        ``(ordered_uuids, assets)`` —— 前者是过滤后的完整 uuid 序列（给 ``total``），
        后者是这一页的 DTO（顺序与前者一致）。
    """
    tags = read(container, "tag_service")
    scope = "active"
    scope_of = getattr(view, "get_scope", None)
    if callable(scope_of):
        raw = scope_of(album_uuid) or ""
        # 标签服务只区分 active / deleted 两个作用域；offline / hidden 是
        # 「当前作用域内的可见性切片」，对 tag_service 来说都还是 active。
        scope = raw if raw in ("active", "deleted") else "active"

    with domain_errors():
        hit = {str(u) for u in tags.asset_uuids(tag, scope=scope)}

    album_uuids = [str(u) for u in view.get_asset_uuids(album_uuid)]
    ordered = [u for u in album_uuids if u in hit]
    page = ordered[offset:offset + limit]
    assets = []
    for uuid in page:
        asset = view.get_asset(uuid)
        if asset is not None:
            assets.append(asset)
    return ordered, assets
