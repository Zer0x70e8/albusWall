#
"""Base repository class providing common database access and transaction context.

日志分档（每一档回答一个不同的问题；改之前先读）
================================================

=========  =====================================================================
TRACE      **要复现就跑这一份**：执行前的 SQL 原文（多行、缩进都留着）+ 参数
           （``pprint`` 多行），读回来的那一行也在这里（``dict(row)``，不是
           ``<sqlite3.Row object>`` 那种只有地址的打印）。
DEBUG      **一次查询一行摘要**：哪个仓储、什么操作、几行、多少毫秒、哪条语句
           （SQL 压成一行并截断，见 ``sql_log.compact_query``）。以前这一档只有
           ``Fetched 500 rows.`` / ``Query executed and committed.`` —— 有记录、
           没有信息：看不出查的是哪张表、什么条件、快不快。
WARNING    **慢查询**（≥ :data:`SLOW_QUERY_MS`）：耗时 + 行数 + 语句 + 参数
           （一行）。不必开 TRACE 就能看见「慢的是哪一条、绑了什么值」。
ERROR      写失败 / 事务回滚：``logger.exception`` 并**带上**语句与参数 —— 以前
           只有一句 ``Write query failed; rolled back.``，翻车现场全靠猜。
=========  =====================================================================

logger 名是 ``albuswall.database``（不是 ``__name__``）：整个 DB 层共用它，所以
``log_config.ini`` / ``[log] level`` 可以**一条**开关收掉/放开所有仓储的日志；
「是谁发的」写在消息里（仓储类名 + 操作），不靠 logger 名去猜。
"""

import threading
import time
from contextlib import contextmanager
from sqlite3 import Connection, Cursor, Row
from typing import Any, Generator, List, Optional, Protocol, TypeVar

from albuswall.infrastructure.database import Connector
from albuswall.log import getLogger
from albuswall.utils.sql_log import (
    compact_params,
    compact_query,
    format_params,
    format_query,
)

logger = getLogger("albuswall.database")

#: 一条查询 / 写入慢于这个毫秒数就升到 WARNING。
#:
#: 「能拿去排查」的那条线：DEBUG 的摘要默认看不见，而「某次打开相册卡了 3 秒」的
#: 现场必须留下一条 WARNING。单测可以 monkeypatch 它来验两条分支。
SLOW_QUERY_MS: float = 200.0


class RowConstructible(Protocol):
    """DTO 边界契约：``from_row(row)`` 由 DTO 自己提供。

    DTO 层的 ``from_row`` 固定接受 ``sqlite3.Row``，负责 ``str→UUID`` /
    ``Enum`` / ``bool`` 等边界转换（见 ``dto/CONVENTIONS.md``）。
    仓储只调用它，不再自己拼 DTO：``self._fetch_one_dto(Asset, ...)``。
    """

    @classmethod
    def from_row(cls, row: Row) -> "RowConstructible": ...


_DTO = TypeVar("_DTO", bound=RowConstructible)

# SQLite 单写者：写操作必须串行。保持模块级 RLock 是当前最简且正确的选择。
# 若未来后端换成支持并发写的数据库，应把锁下移到 Connector 层，由后端决定
# 是否真的需要串行化。
_WRITE_LOCK = threading.RLock()


class BaseRepository:
    """Base repository encapsulating thread-safe read/write operations and transactions.

    Concurrency model
    -----------------
    * SQLite 在 WAL 模式下运行。读不阻塞写，``_fetchone`` / ``_fetchall``
      各自看到语句开始时刻的一致快照。
    * 所有写（``_execute`` 与 ``_transaction``）共用同一个 ``_WRITE_LOCK``
      串行化，避免 ``SQLITE_BUSY``。
    * ``Connector`` 保证每线程独立连接，同一线程内 ``connect()`` 返回同一条
      连接。事务块内所有读写看到同一视图。
    * 禁止在 ``_transaction`` 块内调用 ``_execute``：二者共用同一条线程本地
      连接，``_execute`` 的 ``commit()`` 会提前结束外层事务。检测到活动事务
      时直接抛错，让调用方显式发现误用。
    """

    def __init__(self, db: Connector):
        self._db: Connector = db
        self.logger = logger

    # ---------- write ----------
    def _execute(self, query: str, params=None) -> Cursor:
        """执行写语句并提交。

        不允许在 ``_transaction()`` 块内调用；事务内请直接使用 ``yield`` 出的
        连接 ``conn.execute(...)``。

        注意：不使用 ``with self._db.connect() as conn``。``sqlite3.Connection
        .__exit__`` 在异常时会 rollback，会把"拒绝调用"的异常副作用放大为
        "回滚外层事务"。这里手动管理 commit / rollback，边界清晰。
        """
        with _WRITE_LOCK:
            logger.trace(
                "Executing query: %s | params: %s",
                format_query(query),
                format_params(params),
            )
            conn = self._db.connect()
            if conn.in_transaction:
                raise RuntimeError(
                    "_execute() called inside an active transaction; "
                    "use the connection yielded by _transaction() instead."
                )
            started = time.perf_counter()
            try:
                cursor = conn.execute(query, params or ())
                conn.commit()
            except Exception:
                conn.rollback()
                # 现场要留全：哪条语句、绑了什么值。以前只有一句 rolled back。
                logger.exception(
                    "Write query failed; rolled back: %s | params: %s",
                    compact_query(query),
                    compact_params(params),
                )
                raise
            # ``cursor.rowcount`` 对没有行数概念的语句（DDL / 部分 PRAGMA）是 -1：
            # 那不是「-1 行」，是「没有行数」—— 摘要里打 ``-``，别把人带沟里。
            affected = cursor.rowcount if cursor.rowcount is not None and cursor.rowcount >= 0 else None
            self._log_done("execute", query, params,
                           rows=affected, started=started)
            return cursor

    # ---------- read ----------
    def _fetchone(self, query: str, params=None) -> Optional[Row]:
        """Fetch a single row from the database, or ``None`` if no row matches."""
        logger.trace(
            "Fetching one row with query: %s | params: %s",
            format_query(query),
            format_params(params),
        )
        started = time.perf_counter()
        conn = self._db.connect()
        cursor = conn.execute(query, params or ())
        row = cursor.fetchone()
        self._log_done("fetchone", query, params,
                       rows=0 if row is None else 1, started=started)
        if row is not None:
            # 行内容只在 TRACE：DEBUG 那一档要的是「一行摘要」，不是把表 dump 出来。
            # ``sqlite3.Row`` 的 repr 只有对象地址（``<sqlite3.Row object at 0x…>``），
            # 所以这里转成 dict 打 —— 以前那行等于什么都没说。
            logger.trace("Row: %s", dict(row))
        return row

    def _fetchall(self, query: str, params=None) -> List[Row]:
        """Fetch all rows from the database.

        Always returns a list; an empty list when no rows match. Callers never
        need to handle ``None`` here.
        """
        logger.trace(
            "Fetching all rows with query: %s | params: %s",
            format_query(query),
            format_params(params),
        )
        started = time.perf_counter()
        conn = self._db.connect()
        cursor = conn.execute(query, params or ())
        rows: List[Row] = cursor.fetchall()
        self._log_done("fetchall", query, params, rows=len(rows), started=started)
        return rows

    # ---------- logging ----------
    def _log_done(
            self,
            kind: str,
            query: str,
            params: Any,
            *,
            rows: Optional[int],
            started: float,
    ) -> None:
        """一次语句的**结果**：DEBUG 一行摘要，慢到阈值就升 WARNING（带参数）。

        消息里的两样东西是「能排查」的关键：**谁发的**（仓储类名 + 操作）与
        **什么样**（行数 / 耗时 / 一行化的 SQL）。``rows is None`` 表示这条语句
        没有行数概念（只写了 SQL，没写 NUMBER），此时按「-」打。

        Args:
            kind: 操作名（``fetchone`` / ``fetchall`` / ``execute``）。
            query: SQL 原文（这里只取一行化摘要）。
            params: 绑定参数（慢查询那一档才打，且一行化）。
            rows: 行数 / 受影响行数。
            started: ``time.perf_counter()`` 的起点。
        """
        elapsed_ms = (time.perf_counter() - started) * 1000
        subject = f"{type(self).__name__}.{kind}"
        count = "-" if rows is None else str(rows)
        if elapsed_ms >= SLOW_QUERY_MS:
            logger.warning(
                "slow query: %s rows=%s elapsed=%.1f ms | %s | params: %s",
                subject, count, elapsed_ms,
                compact_query(query), compact_params(params),
            )
            return
        logger.debug(
            "%s rows=%s elapsed=%.1f ms | %s",
            subject, count, elapsed_ms, compact_query(query),
        )

    # ---------- read → DTO ----------
    def _fetch_one_dto(
            self,
            dto_cls: type[_DTO],
            query: str,
            params=None,
    ) -> Optional[_DTO]:
        """读单行并交给 ``dto_cls.from_row`` 构造 DTO；无行返回 ``None``。

        统一了各仓储里满地的 ``X.from_row(row) if row else None``，
        并保证行 → DTO 的边界转换只发生在 DTO 自己手里。
        """
        row = self._fetchone(query, params)
        if row is None:
            return None
        return dto_cls.from_row(row)

    def _fetch_all_dtos(
            self,
            dto_cls: type[_DTO],
            query: str,
            params=None,
    ) -> List[_DTO]:
        """读多行并逐行构造 DTO；无行返回空列表。"""
        return [dto_cls.from_row(row) for row in self._fetchall(query, params)]

    # ---------- transaction ----------
    @contextmanager
    def _transaction(self) -> Generator[Connection, None, None]:
        """Provide a transactional scope around a series of operations.

        连接生命周期
        ------------
        ``Connector.connect()`` 返回线程本地连接，不关闭。这里直接使用它，
        **不**走 ``with``：``sqlite3.Connection.__exit__`` 会在块退出时
        commit / rollback，与本方法手动管理的事务边界重叠，语义容易看走眼。
        手动 commit / rollback 边界明确，误用时不会意外提交。
        """
        with _WRITE_LOCK:
            conn: Connection = self._db.connect()
            # 事务边界属于「细节」：TRACE 才看（DEBUG 那一档留给「一次查询一行」）。
            logger.trace("Transaction started (thread=%s)",
                         threading.current_thread().name)
            started = time.perf_counter()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                logger.exception(
                    "Transaction rolled back after %.1f ms",
                    (time.perf_counter() - started) * 1000,
                )
                raise
            logger.trace("Transaction committed in %.1f ms",
                         (time.perf_counter() - started) * 1000)
