#
"""文件名的 **stem / ext 裁切规则**（SQL 表达式唯一来源）。

口径与 ``os.path.splitext`` 一致（``docs/SEARCH_SYNTAX.md`` §5.1）：

=============  ==================  ==========
文件名          stem                ext
=============  ==================  ==========
``a.b.c.jpeg``  ``a.b.c``          ``.jpeg``
``noext``       ``noext``           ``""``
``.bashrc``     ``.bashrc``         ``""``
``a.``          ``a``               ``.``
``..a.png``     ``..a``             ``.png``
``...``         ``...``             ``""``
=============  ==================  ==========

规则：按**最后一个** ``.`` 切；但切点前面如果**只有点**（全是点）就不切
（``.bashrc`` / ``..`` / ``...`` 都是"没有扩展名"）。

为什么写成 SQL 表达式而不是 Python 函数
--------------------------------------
``assets.stem`` / ``assets.ext`` 是**生成列**（VIRTUAL）：``file:`` / ``stem:`` /
``ext:`` 的过滤与 ``sort:stem`` 都能直接走列名 + 索引，不经过 Python（也就不会
出现"应用层算一套、SQL 算另一套"）。生成列表达式必须是**确定性 SQL**，所以这
里给的就是那段 SQL 文本。

``rtrim(s, replace(s, '.', ''))`` 这一手：第二个参数是"s 里除点以外的**字符集**"，
于是 ``rtrim`` 会把最后一个点之后的尾巴整段剪掉、停在点上 —— 得到的 ``core``
就是"到最后一个点为止"的前缀（没有点时为 ``''``）。这是"取最后一个点"在
SQLite 里不引 UDF 的写法。

生成列表达式里**不能引用别的生成列**（SQLite 限制），所以 :func:`stem_sql` 与
:func:`ext_sql` 各自把 ``core`` 展开一遍 —— 两段文本由同一个 ``_CORE`` 模板生成，
不会漂。
"""

from __future__ import annotations

from typing import Final

__all__ = ["EXT_SQL", "STEM_SQL", "ext_sql", "stem_sql"]

#: ``core`` = 到最后一个 ``.``（含）为止的前缀；没有点 = ``''``。
_CORE: Final[str] = "rtrim({c}, replace({c}, '.', ''))"

#: ``core`` 去掉尾点后的部分是否"只有点"（全是点 / 空）→ 说明这个点不算分隔符。
_LEADING_ONLY: Final[str] = (
    "replace(substr({core}, 1, length({core}) - 1), '.', '') = ''"
)


def stem_sql(column: str = "original_name") -> str:
    """``stem`` 的生成列表达式（``original_name`` → 裁切 stem）。"""
    core = _CORE.format(c=column)
    return (
        f"CASE WHEN {core} = '' THEN {column}"
        f" WHEN {_LEADING_ONLY.format(core=core)} THEN {column}"
        f" ELSE substr({core}, 1, length({core}) - 1) END"
    )


def ext_sql(column: str = "original_name") -> str:
    """``ext`` 的生成列表达式（``original_name`` → 带点的扩展名 / ``''``）。"""
    core = _CORE.format(c=column)
    return (
        f"CASE WHEN {core} = '' THEN ''"
        f" WHEN {_LEADING_ONLY.format(core=core)} THEN ''"
        f" ELSE substr({column}, length({core})) END"
    )


#: 与 ``resources/sql/media_library_schema.sql`` 里逐字相同的两个表达式
#: （生成列在 SQL 脚本里只能写字面量；测试会比对两边，防止漂移）。
STEM_SQL: Final[str] = stem_sql()
EXT_SQL: Final[str] = ext_sql()
