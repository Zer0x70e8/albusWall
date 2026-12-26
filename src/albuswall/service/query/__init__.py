#
"""查询域：一行查询文本 → 一次集合求值（本模块只做再导出）。

``QueryService`` 只负责"这行字是什么意思"（解析 + 标签路径 → uuid），
真正的读仍然是 :class:`~albuswall.service.view.service.ViewService` 的事 ——
所以**搜索出来的顺序 / 可见性口径 / 上一张下一张** 与相册网格永远同源。

完整语法见 ``docs/SEARCH_SYNTAX.md``；「搜索 = 集合定义的即时求值」见
``docs/ALBUM_QUERY.md`` §7；解析器在 :mod:`albuswall.dto.query_expr`。
"""

from .service import QueryPage, QueryService

__all__ = ["QueryPage", "QueryService"]
