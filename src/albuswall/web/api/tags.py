#
"""``api/tags`` —— 标签域：搜索建议 / 标签树 / 建·改名·删。

口径与 Qt 的 ``SearchPresenter`` + ``TagBarPresenter`` + ``TagEditorPresenter``
同源，一个动作一个端点：

========================================================  ==========================
``GET  /api/tags?q=``                                     搜索建议（带作用域内资产数）
``POST /api/tags``                                        打标入口：``父/子`` 路径
                                                          建（``ensure_path``）或
                                                          ``name`` + ``parent`` 新建
``GET  /api/tags/tree``                                   整棵标签树（标签页 / 树弹窗）
``PATCH /api/tags/{uuid}``                                改名（``name``）
``DELETE /api/tags/{uuid}?cascade=``                      软删；有子标签且未级联是 409
========================================================  ==========================

搜索作用域规则（与 presenter 逐条对齐）
=======================================

* 相册是物理相册（``get_scope`` 回 ``None``）→ ``search(album_uuid=…)``；
* 相册是虚拟相册（``scope`` 为 ``deleted`` 之类）→ ``search(scope=…)``；
* 没给相册（搜索栏在别处展开）→ 按 ``active`` 作用域搜。

「整理」这一半（树 / 建 / 改名 / 删）是 2026-12-23 补的：Qt 那边由
``TagEditorPresenter`` 承担（新建 / 重命名 / 删除，有子标签时二次确认级联），
Web 之前只有打标（``ensure_path``）一条写路径。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from albuswall.dto.utils import normalize_tag_name
from albuswall.service.tag.errors import TagHasChildren

from . import domain_errors, jsonable, read, write

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["SUGGEST_LIMIT", "TagCreateBody", "TagRenameBody", "install"]

#: 搜索建议的条数上限（与 ``ui/presenter/search_presenter.SUGGEST_LIMIT`` 一致）。
SUGGEST_LIMIT = 20

#: 孤儿策略（``TagService.list_tree`` 的取值）：默认隐藏，与 CLI ``tag.list`` 一致。
_ORPHAN_POLICIES = ("hide", "promote")


class TagCreateBody(BaseModel):
    """``POST /api/tags`` 的请求体。

    两条入口，字段二选一：

    * ``path``：``父/子`` 路径 → ``TagService.ensure_path``（详情页标签栏打字就是它，
      中间层缺就补建）；
    * ``name``（+ 可选 ``parent``）→ ``TagService.create``（标签页的「新建根标签 /
      新建子标签」）—— 重名时是 400（``TagNameConflict``），不像 ``ensure_path``
      那样复用已有标签。
    """

    path: str = ""
    name: str = ""
    parent: UUID | None = None


class TagRenameBody(BaseModel):
    """``PATCH /api/tags/{uuid}`` 的请求体（改名）。"""

    name: str


def install(app: Any, container: "Container") -> None:
    """把标签域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api", tags=["tags"])

    # ---- 写：ensure_path / create（打标入口 + 标签页的「新建」）----
    @router.post("/tags", status_code=201)
    def create_tag(body: TagCreateBody) -> dict[str, Any]:
        """新建（或复用）一个标签，返回它的完整信息。

        * ``path``：``父/子`` 路径，与 Qt 标签栏的 ``TagService.ensure_path`` 同一个
          入口 —— 已经存在就复用，中间层缺就补建；
        * ``name`` + ``parent``：与 Qt 的 ``TagEditorPresenter.create`` 同一入口 ——
          在指定父标签下新建一层，重名是 400。
        """
        tags = read(container, "tag_service")
        path = body.path.strip()
        name = body.name.strip()
        with domain_errors():
            if path:
                tag_uuid = write(container, lambda: tags.ensure_path(path))
            elif name:
                tag_uuid = write(
                    container, lambda: tags.create(name, body.parent))
            else:
                raise ValueError(
                    "give a `path` (parent/child) or a `name` (+ optional `parent`)")
            tag = tags.get(tag_uuid)
            label = tags.path_label(tag_uuid)
        return jsonable(tag) | {
            "uuid": str(tag.uuid),
            "label": label,
            "path": label,
        }

    # ---- 读：搜索建议 ----
    @router.get("/tags")
    def search_tags(
            q: str = "",
            album: UUID | None = None,
            limit: int = SUGGEST_LIMIT,
    ) -> list[dict[str, Any]]:
        """按名称模糊搜标签，带上作用域内资产数与完整路径。

        空关键字直接空列表（不是 400）：搜索栏边打字边查，清空输入是常态。
        """
        keyword = q.strip()
        if not keyword:
            return []
        limit = max(1, min(int(limit), SUGGEST_LIMIT))

        tags = read(container, "tag_service")
        scope = "active"
        physical: UUID | None = album
        if album is not None:
            view = container.get("view_service")
            scope_of = getattr(view, "get_scope", None)
            if callable(scope_of):
                raw = scope_of(album)
                if raw:
                    scope = raw
                    # 虚拟相册：作用域口径，不按相册过滤（它没有成员表）
                    physical = None

        if scope == "active" and physical is not None:
            matches = tags.search(keyword, album_uuid=physical, limit=limit)
        else:
            matches = tags.search(keyword, scope=scope, limit=limit)

        return [
            jsonable(match) | {
                "uuid": str(match.uuid),
                "label": match.label,
                "name": match.tag.name,
                # 精确命中判断交给前端（与 presenter 的 _exact_match 同一口径）
                "norm_name": normalize_tag_name(match.tag.name),
                "norm_label": normalize_tag_name(match.label),
            }
            for match in matches
        ]

    # ---- 读：整棵树（标签页 / 树弹窗）----
    # 注意顺序：``/tags/tree`` 是静态路径，要排在 ``/tags/{uuid}`` 那几条之前注册，
    # 免得被 UUID 路径吃掉（FastAPI 按注册顺序匹配）。
    @router.get("/tags/tree")
    def tag_tree(orphan: str = "hide") -> dict[str, Any]:
        """整棵可见标签树 + 每层的资产数。

        ``orphans`` 单独列一份：父链指向**软删**标签的那些（``list_tree`` 默认
        把它们连同子树一起藏起来，界面据此提示「有个标签挂在回收站里的父标签
        下」而不是当成根节点）。
        """
        policy = (orphan or "hide").strip().lower()
        if policy not in _ORPHAN_POLICIES:
            raise HTTPException(
                status_code=400,
                detail=f"unknown orphan policy {orphan!r}; "
                       f"expected one of {_ORPHAN_POLICIES}",
            )
        tags = read(container, "tag_service")
        with domain_errors():
            roots = tags.list_tree(orphan_policy=policy)
            stats = {str(row.tag.uuid): row
                     for row in tags.list_with_stats(include_subtree=True)}
            orphans = tags.list_orphans()

        def node(item: Any, prefix: tuple[str, ...]) -> dict[str, Any]:
            label = item.tag.display_name or item.tag.name
            chain = prefix + (label,)
            row = stats.get(str(item.tag.uuid))
            return jsonable(item.tag) | {
                "uuid": str(item.tag.uuid),
                "label": label,
                "path": "/".join(chain),
                "asset_count": int(getattr(row, "asset_count", 0) or 0),
                "child_count": int(getattr(row, "child_count", len(item.children)) or 0),
                "subtree_asset_count": int(
                    getattr(row, "subtree_asset_count", 0) or 0),
                "children": [node(child, chain) for child in item.children],
            }

        return {
            "roots": [node(root, ()) for root in roots],
            "orphans": [
                jsonable(tag) | {
                    "uuid": str(tag.uuid),
                    "label": tag.display_name or tag.name,
                }
                for tag in orphans
            ],
            "total": len(stats),
        }

    # ---- 写：改名 ----
    @router.patch("/tags/{tag_uuid}")
    def rename_tag(tag_uuid: UUID, body: TagRenameBody) -> dict[str, Any]:
        """改标签名（与 Qt 的 ``TagEditorPresenter.rename`` 同一入口）。

        同层重名是 400（``TagNameConflict``），空名是 400，标签不存在是 404。
        """
        tags = read(container, "tag_service")
        name = body.name.strip()
        with domain_errors():
            if not name:
                raise ValueError("tag name must be non-empty")
            write(container, lambda: tags.rename(tag_uuid, name))
            tag = tags.get(tag_uuid)
            label = tags.path_label(tag_uuid)
        return jsonable(tag) | {"uuid": str(tag.uuid), "label": label, "path": label}

    # ---- 写：软删（有子标签要显式级联）----
    @router.delete("/tags/{tag_uuid}")
    def delete_tag(tag_uuid: UUID, cascade: bool = False) -> dict[str, Any]:
        """软删一个标签。

        有子标签且没带 ``cascade=true`` 时回 **409**，正文是
        ``{"message": …, "children": [uuid…]}`` —— 界面据此问一句「连子标签一起
        删吗」，与 Qt 的 ``TagHasChildren`` → ``QMessageBox.question`` 同一条路。
        """
        tags = read(container, "tag_service")
        with domain_errors():
            try:
                write(container, lambda: tags.delete(tag_uuid, cascade=cascade))
            except TagHasChildren as exc:
                children = list(exc.children_uuids)
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": (
                            f"this tag has {len(children)} child tag(s); "
                            f"delete them as well with cascade=true"
                        ),
                        "children": children,
                    },
                ) from exc
        return {"uuid": str(tag_uuid), "deleted": True, "cascade": bool(cascade)}

    app.include_router(router)
