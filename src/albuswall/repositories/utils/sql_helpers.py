#
"""SQL 辅助工具函数，纯函数、无状态。

四条契约：

* ``placeholders``  —— 生成 ``?, ?, ?`` 占位符，空集合必须由调用方短路；
* ``chunked``       —— 按 ``IN (...)`` 参数上限切片，批量写读统一走它；
* ``unique_batch``  —— 去重 + 单条查询的变量上限校验（超限抛错，不截断）；
* ``as_uuid_str``   —— UUID 绑定到 SQL 参数前的唯一转换点（sqlite3
  没有默认 ``UUID`` adapter，直接绑定会抛 ``ProgrammingError``）。
"""

from __future__ import annotations

from typing import Final, Iterator, Sequence, TypeVar

from albuswall.dto.utils import UUIDLike

__all__ = [
    "IN_CLAUSE_CHUNK",
    "MAX_PATHS_PER_QUERY",
    "as_uuid_str",
    "build_set_clause",
    "chunked",
    "filter_dict",
    "placeholders",
    "unique_batch",
]

T = TypeVar("T")

IN_CLAUSE_CHUNK: Final[int] = 900
"""单条 ``IN (...)`` 的最大参数个数。

低于 SQLite 默认 ``SQLITE_MAX_VARIABLE_NUMBER = 999``，兼顾旧版上限，
同时给同一条语句的其它参数留出余量。
"""

MAX_PATHS_PER_QUERY: Final[int] = 998
"""单条「``source_id`` + 一批 path」查询能带的最大个数。

SQLite 默认 ``SQLITE_MAX_VARIABLE_NUMBER = 999``；这类查询固定占用 1 个变量
（``source_id``），所以单批最多 998 个 path 占位符。

扫描侧（``service/source/runtime/scanning.SCAN_BATCH_SIZE``）依赖它在导入时断言
批次大小，防止有人调大扫描批次后在运行期撞上 SQLite 的变量上限。两个仓储
（``ImportRepository`` 查 assets，``CandidateRepository`` 查候选缓存）用同一条
上限——它们是同一次扫描的两半，必须能吃到同一批路径。
"""


def placeholders(count: int) -> str:
    if not isinstance(count, int):
        raise TypeError(f"count must be int, got {type(count).__name__}")
    if count <= 0:
        # 空 IN 子句在 SQL 里是非法的，调用方必须自己短路。
        # 这里主动抛错，避免生成 "IN ()" 这种脏 SQL。
        raise ValueError("placeholders(count) requires count >= 1")
    return ", ".join("?" for _ in range(count))


def chunked(
        values: Sequence[T],
        size: int = IN_CLAUSE_CHUNK,
) -> Iterator[Sequence[T]]:
    """把序列切成不超过 ``size`` 的片段，供 ``IN (...)`` 批量语句使用。

    空序列不产出任何片段，调用方无需自己判断；切片保留原序列类型。
    """
    if size <= 0:
        raise ValueError("chunked(size) requires size >= 1")
    for start in range(0, len(values), size):
        yield values[start:start + size]


def as_uuid_str(value: UUIDLike) -> str:
    """写路径 / 绑定路径：``UUID`` → ``str``，``str`` 原样返回。

    契约：DTO 对外统一用 ``UUID``（见 ``dto/CONVENTIONS.md`` · UUID 统一），
    SQL 绑定只接受 ``str``；所有把 uuid 塞进 SQL 参数的地方都必须过本函数。
    """
    return value if isinstance(value, str) else str(value)


def unique_batch(
        values: Sequence[T],
        *,
        limit: int = MAX_PATHS_PER_QUERY,
        what: str = "batch",
) -> list[T]:
    """去重（保持首次出现顺序）并校验「单条查询的变量上限」。

    ``IN (...)`` 一类语句的入参必须先过这里，否则会把 SQLite 的
    ``SQLITE_MAX_VARIABLE_NUMBER`` 变成运行期 ``OperationalError``。契约是
    **抛错而不是静默截断**：少查了几个 path 等于"哪些被跳过了"没人知道。

    两个仓储（``ImportRepository`` 查 assets、``CandidateRepository`` 查候选
    缓存）吃的是同一次扫描的同一批路径，上限与报错文案因此只在这里维护一份。

    Args:
        values: 待去重的入参（可以是任意可哈希序列，通常是 path 或 uuid）。
        limit: 单条查询允许的最大个数，默认 :data:`MAX_PATHS_PER_QUERY`。
        what: 报错时描述这批入参的名字。

    Raises:
        ValueError: 去重后的个数超过 ``limit``。
    """
    unique = list(dict.fromkeys(values))
    if len(unique) > limit:
        raise ValueError(
            "{} has {} unique entries, exceeding the SQLite per-query "
            "variable limit ({}). Split into batches before calling.".format(
                what, len(unique), limit
            )
        )
    return unique


def filter_dict(data: dict, allowed_keys: set) -> dict:
    if not isinstance(data, dict):
        raise TypeError(f"data must be dict, got {type(data).__name__}")
    if not isinstance(allowed_keys, (set, frozenset)):
        raise TypeError(
            f"allowed_keys must be set/frozenset, got {type(allowed_keys).__name__}"
        )
    return {k: v for k, v in data.items() if k in allowed_keys}


def build_set_clause(updates: dict):
    if not isinstance(updates, dict):
        raise TypeError(f"updates must be dict, got {type(updates).__name__}")
    if not updates:
        # 返回空串 + 空 list，让调用方决定是短路还是报错；
        # 比抛异常更中性，也更方便拼 SELECT。
        return "", []
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values())
    return set_clause, values
