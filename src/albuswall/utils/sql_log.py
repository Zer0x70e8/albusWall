#
"""SQL 日志格式化工具，只处理 SQL 语句和参数。"""

import pprint
from typing import Any

_PPRINT_KW: dict[str, Any] = dict(
    indent=2,
    width=120,
    sort_dicts=False,
    compact=False,
)


def format_query(query: str) -> str:
    """把 SQL 语句整理成适合日志输出的多行字符串。

    去掉首尾空白，保留内部换行和缩进。
    """
    if not query:
        return ""
    return query.strip()


def format_params(params: Any) -> str:
    """把 SQL 参数格式化成多行字符串。

    - None -> "()"
    - tuple/list/dict -> pprint 多行
    - 其它 -> str(params)
    """
    if params is None:
        return "()"

    if isinstance(params, (tuple, list, dict, set, frozenset)):
        return pprint.pformat(params, **_PPRINT_KW)

    return str(params)


# ---------------------------------------------------------------------------
# 一行化：DEBUG / WARNING 的摘要用（TRACE 仍然打上面那两份原文）
# ---------------------------------------------------------------------------

def compact_query(query: str, limit: int = 240) -> str:
    """把 SQL 压成**一行**并截断（用于「一次查询一行」的摘要）。

    与 :func:`format_query` 的分工：那份是**原文**（多行、缩进、换行都留着），
    给 TRACE —— 要拿去 ``sqlite3`` 里复现问题时直接抄它。这份是**摘要**：慢查询
    与 DEBUG 那一行必须是**一条**记录，不是十几行（``MultilineFormatter`` 会给
    每一物理行都加一遍日志头，一条多行 SQL 于是变成 10~20 行）。

    Args:
        query: SQL 原文。
        limit: 摘要的最大长度；超了截断并加 ``…``。

    Returns:
        空白折叠后的单行 SQL。
    """
    text = " ".join((query or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def compact_params(params: Any, limit: int = 200) -> str:
    """把 SQL 参数压成**一行**并截断（与 :func:`compact_query` 配套）。

    ``params`` 是 ``()`` 时返回 ``"()"``（没绑参数这件事本身就有信息量）；列表 /
    字典不打缩进、不换行 —— 慢查询那一行里要看到的是「这条语句绑了什么值」。
    """
    if params is None:
        return "()"
    if isinstance(params, (tuple, list, set, frozenset)):
        text = ", ".join(repr(item) for item in params)
        text = f"({text})"
    elif isinstance(params, dict):
        text = ", ".join(f"{key}={value!r}" for key, value in params.items())
        text = f"{{{text}}}"
    else:
        text = str(params)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"
