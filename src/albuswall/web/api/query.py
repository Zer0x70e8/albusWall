#
"""``api/query`` —— 查询域：**一行查询文本 → 一页资产**。

这是搜索栏背后那个端点（``docs/ALBUM_QUERY.md`` §7）。它只做三件事：

1. 收 ``expr``（文本 DSL，语法见 :mod:`albuswall.dto.query_expr` 与
   ``docs/SEARCH_SYNTAX.md``）与分页参数（``offset`` / ``tail`` / ``cursor``）；
2. 调 :class:`~albuswall.service.query.service.QueryService` 求值；
3. 把结果（**规范化后的表达式**、排序链、分页方式与下一页 cursor、命中总数、
   这一页的资产）交回去。

分页两档（响应里的 ``pagination`` 说了算）：

* ``"cursor"`` —— 排序稳定（默认）：把上一页的 ``next_cursor`` 原样带回来即可
  续读（``offset`` 被忽略）；
* ``"offset"`` —— ``sort:random``：随机顺序没有可续的键，只能 ``offset``。

为什么不是 ``GET``：``expr`` 里有空格 / 引号 / 中文，塞进 query string 只会让
两端各写一遍转义。读语义仍然走 :func:`albuswall.web.api.read`（不排主循环队列）。

相册视图 = ``in:<相册 uuid>``：界面把"当前相册的口径"写成表达式的一条，
再把用户敲的搜索词接在后面 —— 于是「相册」与「搜索」是同一套求值，不是两条路。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import domain_errors, jsonable, read

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["QueryBody", "install"]

#: 一页的上限 / 默认值（与 ``api/albums.py`` 同一档）。
_DEFAULT_LIMIT = 200
_MAX_LIMIT = 1000


class QueryBody(BaseModel):
    """``POST /api/query/assets`` 的请求体。

    ``tail=True`` = 「取**最后一页**」（``offset`` 无视）：网格的默认落点在列表末尾
    （"最新那张"），而首屏必须一次请求就拿到它 —— 先要 ``total`` 再要尾页是两次往返。
    """

    expr: str = ""
    offset: int = 0
    limit: int = _DEFAULT_LIMIT
    tail: bool = False
    #: 上一页响应里的 ``next_cursor``（给了就按它续读，``offset`` 忽略）。
    cursor: str = ""


def install(app: Any, container: "Container") -> None:
    """把查询域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api/query", tags=["query"])

    @router.post("/assets")
    def query_assets(body: QueryBody) -> dict[str, Any]:
        """按一行查询文本取一页资产。

        空表达式 = 全局可见资产（默认排序）。表达式非法 → 400（``ValueError``
        由 :func:`domain_errors` 翻译）。
        """
        limit = _page_size(body.limit)
        offset = max(int(body.offset), 0)
        query = read(container, "query_service")
        cursor = body.cursor.strip()
        with domain_errors():
            if body.tail:
                # 先量总数（这一步本来就要做 —— 响应里带 ``total``），再算尾页的
                # 起点。两次查询同一个集合，口径完全一致。
                head = query.run(body.expr, offset=0, limit=limit)
                offset = max(int(head.total) - limit, 0)
                page = head if offset == 0 else query.run(
                    body.expr, offset=offset, limit=limit)
            else:
                page = query.run(
                    body.expr, offset=offset, limit=limit,
                    cursor=cursor or None)
        return {
            "expr": page.expr,
            "order": page.order_key,
            "sort": list(page.sort),
            "pagination": page.pagination,
            "next_cursor": page.next_cursor,
            "offset": offset,
            "limit": limit,
            "total": int(page.total),
            "items": [jsonable(asset) for asset in page.items],
        }

    app.include_router(router)


def _page_size(limit: int) -> int:
    """把 ``limit`` 卡在 ``[1, _MAX_LIMIT]``；非法值回 400（不静默截断）。"""
    if limit <= 0:
        raise HTTPException(status_code=400, detail="limit must be positive")
    if limit > _MAX_LIMIT:
        raise HTTPException(
            status_code=400, detail=f"limit must be <= {_MAX_LIMIT}")
    return limit
