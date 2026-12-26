#
"""SQLite ``REGEXP`` 的 Python 实现（唯一来源）。

查询语法里的正则（``file:/^vacation_\\d{4}$/i``）要落到 SQL 的 ``REGEXP`` 运算符，
而 SQLite 自己不带正则 —— 它把 ``value REGEXP pattern`` 交给连接上注册的
``regexp(pattern, value)`` 函数。**实现只有这一份**：

* ``infrastructure/database/connector.py`` 在每条新连接上把 :func:`regexp` 注册成
  ``regexp(pattern, value)``（确定性函数，见 ``create_function(..., deterministic=True)``）；
* ``repositories/utils/query_expr.py`` 的 ``text`` 叶子生成 ``expr REGEXP ?``。

字面量解析（``/pattern/flags`` → :class:`re.Pattern`）也在这里，因为它是
"正则怎么写"这件事的唯一答案：默认**区分**大小写，``/…/i`` 才忽略。

缓存放在 ``compile_regex`` 上（``lru_cache``）：一条查询里同一个正则字面量在
每一行上都会调一次，编译只该发生一次。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Final, Optional

__all__ = ["ALLOWED_FLAGS", "compile_regex", "is_regex_literal", "regexp"]

#: 允许的正则 flag（``i`` = 忽略大小写）。别的字母报 ValueError。
ALLOWED_FLAGS: Final[frozenset[str]] = frozenset({"i"})

#: ``/pattern/flags`` —— 最后一个 ``/`` 之后是 flags。
_LITERAL = re.compile(r"^/(?P<pattern>.*)/(?P<flags>[A-Za-z]*)$", re.DOTALL)


def is_regex_literal(text: str) -> bool:
    """``text`` 是不是 ``/pattern/flags`` 那个写法（值含 ``/`` 时的分流依据）。"""
    return _LITERAL.match(str(text or "")) is not None


@lru_cache(maxsize=256)
def compile_regex(literal: str) -> "re.Pattern[str]":
    """``/pattern/flags`` → 编译好的正则（带缓存）。

    Raises:
        ValueError: 不是正则字面量 / flags 不认识 / 正则本身非法。
    """
    match = _LITERAL.match(literal)
    if match is None:
        raise ValueError(f"not a regex literal: {literal!r}")
    flags = match.group("flags")
    unknown = set(flags) - ALLOWED_FLAGS
    if unknown:
        raise ValueError(
            f"unsupported regex flags {''.join(sorted(unknown))!r}; known: i")
    pattern = match.group("pattern")
    if "i" in flags:
        pattern = f"(?i){pattern}"
    try:
        return re.compile(pattern)
    except re.error as error:
        raise ValueError(f"invalid regex {literal!r}: {error}") from None


def regexp(pattern: str, value: Optional[str]) -> bool:
    """``value REGEXP pattern`` → 本函数（连接上注册成 ``regexp(pattern, value)``）。

    值是 NULL 时**不命中** —— NULL 不该被当成"匹配了"。
    """
    if value is None:
        return False
    return compile_regex(pattern).search(str(value)) is not None
