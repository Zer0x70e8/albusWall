#
"""
Thread-safe SQLite database connector. Each thread keeps its own connection.

线程模型:
    - 每个线程通过 threading.local 持有一个独立连接（正常使用路径）
    - check_same_thread 保持默认 True：sqlite3 层强制线程隔离，
      任何跨线程误用会立即抛 ProgrammingError，而不是静默产生数据竞争
    - 不提供 close_all()：它需要跨线程 close，与本模型的约束直接冲突。
      线程退出前自行 close()，或用 keep_alive() / release_keep_alive()

内存库:
    - db_path 为 None 时使用每实例唯一的 shared-cache URI：
      ``file:albuswall_<uuid>?mode=memory&cache=shared``
    - 同一 Connector 实例内所有线程看到同一个库；不同实例相互隔离
    - 只要还有任意一条连接活着，内存库就存在；最后一条连接关闭后库销毁。
      若想在 worker 全部退出后继续访问数据，让主线程调用 keep_alive()
      作为库的"锚点"。

一个进程里有几个库:
    - ``db``       主库：用户数据（源 / 资产 / 相簿 / 标签），
      schema 见 :data:`DEFAULT_SCHEMA_FILE`
    - ``cache_db`` 缓存库：派生数据（导入候选），
      schema 见 :data:`CACHE_SCHEMA_FILE`

    两者是**两个 Connector、两个文件**：缓存库可以整份删掉重建，主库不行。

版本策略（无迁移）:
    - 结构一变就把 :data:`SCHEMA_VERSION` +1，同时只改建表脚本；
    - 库里的 ``PRAGMA user_version`` 与代码不一致时**直接拒绝启动**
      （:class:`SchemaVersionError`），唯一升级路径是删掉库文件重建；
    - 因此这里**没有任何** ALTER / 数据搬运代码，schema 只有"当前形态"一种。
"""

import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional, Set

from albuswall.log import getLogger
from albuswall.resources import cache_schema, schema

__all__ = [
    "CACHE_SCHEMA_FILE",
    "DEFAULT_SCHEMA_FILE",
    "SCHEMA_VERSION",
    "Connector",
    "SchemaVersionError",
]

#: 主库的建表脚本（用户数据：源 / 资产 / 相簿 / 标签）。
DEFAULT_SCHEMA_FILE = schema

#: 缓存库的建表脚本（派生数据：导入候选）。缓存库不和主库共用文件，
#: 因此也不会共用 schema。
CACHE_SCHEMA_FILE = cache_schema

PRAGMA_FOREIGN_KEYS_ON = "PRAGMA foreign_keys = ON"
PRAGMA_JOURNAL_WAL = "PRAGMA journal_mode = WAL"
PRAGMA_BUSY_TIMEOUT = "PRAGMA busy_timeout = 5000"
PRAGMA_RESOURCE_TRIGGERS = "PRAGMA recursive_triggers = OFF"

# 当前 schema 版本，落在库里的 ``PRAGMA user_version`` 上。
#
# 没有迁移框架：结构一变就把这个数字 +1，同时改 ``resources/sql`` 下的建表
# 脚本。版本对不上的库一律拒绝打开（见 ``_assert_schema_version``），升级路径
# 只有一条 —— 删掉库文件重建。缓存库删了只丢导入进度，主库删了丢用户数据，
# 但这是作者自用项目里刻意接受的代价：不留兼容代码，schema 永远只有一种形态。
SCHEMA_VERSION = 3

logger = getLogger(__package__)


class SchemaVersionError(RuntimeError):
    """库文件里的 ``user_version`` 与 :data:`SCHEMA_VERSION` 不一致。

    本程序不迁移旧库，遇到它只能删库重建；异常信息里直接给出要删的文件路径。
    """

    def __init__(self, path: str, found: int, expected: int):
        super().__init__(
            f"数据库 schema 版本不匹配：{path} 的 user_version={found}，"
            f"本程序需要 {expected}。本项目不提供旧库迁移，"
            f"请删除该文件后重新启动（缓存库删掉只丢导入进度）。"
        )
        self.path = path
        self.found = found
        self.expected = expected


class Connector:
    """SQLite 连接管理器：每线程独立连接，不跨线程共享。

    说明
    ----
    * ``check_same_thread`` 保持默认 True。跨线程误用会被 sqlite3 立即
      拒绝（ProgrammingError），而不是静默产生数据竞争。
    * 不提供 ``close_all()``：跨线程 close 与上面的约束直接冲突。线程应在
      退出前自行 ``close()``，或用 ``keep_alive()`` / ``release_keep_alive()``。
    * 内存库使用每实例唯一的 shared-cache URI，使同实例内多个线程看到同一
      个库，与文件库的语义一致（同一 Connector = 同一数据源）。
    * Connector 是工厂，不是上下文管理器；事务语义由 sqlite3.Connection
      提供：``with connector.connect() as conn: ...``
    """

    # 进程级：同一进程内多个 Connector 共用，避免重复初始化同一文件。
    # key 为解析后的路径（文件库）或每实例唯一的内存库 URI。
    _initialized_dbs: Set[str] = set()
    _init_dbs_lock = threading.Lock()

    logger = logger

    _resolved_path: Optional[str]

    def __init__(self, db_path: Optional[str] = None,
                 schema_file=None,
                 must_exist: bool = False):
        self.db_path = db_path
        self._must_exist = must_exist
        self._schema_file = schema_file or DEFAULT_SCHEMA_FILE
        self._schema_sql = self._load_schema(self._schema_file)

        self._resolved_path: Optional[str] = None
        self._resolve_lock = threading.Lock()

        self._local = threading.local()

        # 每实例唯一的 shared-cache 内存库 URI；用 uuid 而非 id(self)，
        # 避免对象回收后 id 复用导致不同实例撞到同一个 URI。
        self._memory_uri = (
            f"file:albuswall_{uuid.uuid4().hex}?mode=memory&cache=shared"
        )

        self.logger.debug("Connector init: db_path=%s, must_exist=%s",
                          self.db_path, self._must_exist)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _load_schema(schema_resource):
        try:
            return schema_resource.read_text(encoding='utf-8')
        except AttributeError:
            with open(str(schema_resource), 'r', encoding='utf-8') as f:
                return f.read()

    @property
    def _is_memory(self) -> bool:
        return self.db_path is None

    def _resolve_db_path(self) -> str:
        if self._resolved_path is not None:
            return self._resolved_path
        with self._resolve_lock:
            if self._resolved_path is not None:
                # noinspection bad-return
                return self._resolved_path
            if self.db_path is None:
                self.logger.info("No db_path given; using in-memory database")
                self._resolved_path = self._memory_uri
            else:
                self._resolved_path = str(Path(self.db_path).resolve())
                self.logger.info("Database path resolved: %s", self._resolved_path)
            # noinspection bad-return
            return self._resolved_path

    def _check_file_must_exist(self, resolved_path: str) -> None:
        if self._must_exist and not self._is_memory:
            if not Path(resolved_path).exists():
                raise FileNotFoundError(
                    f"Database file does not exist and must_exist=True: {resolved_path}"
                )

    # ---------------------------------------------------------------- connect
    def connect(self) -> sqlite3.Connection:
        """返回当前线程的连接；首次调用时创建。

        线程内重复调用返回同一条连接（``threading.local`` 保证）。
        """
        conn = getattr(self._local, "connection", None)
        if conn is not None:
            self.logger.trace("Reusing connection for thread %s",
                              threading.current_thread().name)
            # noinspection bad-return
            return conn

        self.logger.debug("Creating connection for thread %s",
                          threading.current_thread().name)
        conn = self._create_connection()
        self._local.connection = conn
        return conn

    def _create_connection(self) -> sqlite3.Connection:
        resolved = self._resolve_db_path()
        self._check_file_must_exist(resolved)

        fresh = False
        if self._is_memory:
            # uri=True 是必须的：否则 sqlite3 会把 "file:..." 当成普通文件名，
            # 在当前目录创建一个名为 file:albuswall_xxx?mode=memory... 的文件。
            conn = sqlite3.connect(resolved, uri=True)
        else:
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
            # 文件在连接前还不存在 = 这是**新建**的库。对缓存库来说这是常态：
            # 用户随时可以删掉它，下一次连接要按 schema 重建（见
            # ``_prepare_database`` 的 ``fresh``）。
            fresh = not Path(resolved).exists()
            # check_same_thread 保持默认 True
            conn = sqlite3.connect(resolved)

        try:
            conn.row_factory = sqlite3.Row
            conn.execute(PRAGMA_FOREIGN_KEYS_ON)
            # ``busy_timeout`` 必须在任何要拿写锁的语句之前设置，否则并发场景
            # 下会直接抛 "database is locked"（没有重试窗口）。
            conn.execute(PRAGMA_BUSY_TIMEOUT)
            conn.execute(PRAGMA_RESOURCE_TRIGGERS)
            # WAL 切换 + schema 初始化都是"一次性、需要写锁"的动作：
            # 放进同一把进程级锁里，避免两个线程同时给同一个新库做初始化
            # （``journal_mode = WAL`` 是写操作，且不会走 busy handler 重试）。
            self._prepare_database(conn, resolved, fresh=fresh)
        except Exception:
            # 初始化失败时主动关掉，避免半初始化连接泄漏
            try:
                conn.close()
            except Exception as close_err:
                self.logger.debug("Cleanup close failed: %s", close_err)
            raise
        return conn

    # --------------------------------------------------------- initialization
    @staticmethod
    def _journal_mode_is_wal(conn: sqlite3.Connection) -> bool:
        """当前连接看到的 journal_mode 是否已是 WAL（只读查询，不加锁）。"""
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
        except sqlite3.Error:  # pragma: no cover - 查询失败就当不是 WAL
            return False
        return bool(row) and str(row[0]).lower() == "wal"

    def _prepare_database(
            self,
            conn: sqlite3.Connection,
            resolved: str,
            *,
            fresh: bool = False,
    ) -> None:
        """一次性准备工作：校验版本 + 切 WAL + 建 schema（进程内每库只做一次）。

        内存库：每实例唯一 URI → 不同实例互不影响
        文件库：解析后的路径 → 同一文件在同进程内只初始化一次。
        ``fresh=True`` 表示这次连接**刚把文件建出来**（文件此前不存在）：
        缓存库被用户删掉后重建正是这种情况，此时 ``_initialized_dbs`` 里那条
        记忆已经过期，必须重新建表，否则连着的是一个空库。

        建表脚本本身完全幂等（全部是 ``CREATE ... IF NOT EXISTS`` +
        ``INSERT OR IGNORE``），``_initialized_dbs`` 既是性能优化，也是**并发
        正确性**的保证点：``PRAGMA journal_mode = WAL`` 是写操作，且 SQLite 在
        拿不到锁时**不**走 busy handler 重试（会直接报 "database is locked"）。
        多个线程同时首次连同一个新库时，必须由这把进程级锁串行化，否则第二个
        线程会随机失败。
        """
        with Connector._init_dbs_lock:
            if resolved in Connector._initialized_dbs and not fresh:
                return
            self._assert_schema_version(conn, resolved, fresh=fresh)
            if not self._is_memory and not self._journal_mode_is_wal(conn):
                conn.execute(PRAGMA_JOURNAL_WAL)
            self.logger.info("Initializing database: %s", resolved)
            conn.executescript(self._schema_sql)
            # 版本盖章在建表成功之后：库要是只建了一半就崩，版本还是 0，
            # 下次启动会被当成空库重建，而不是被误判成"当前版本"的半成品。
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            Connector._initialized_dbs.add(resolved)
            self.logger.info("Database ready: %s (schema v%s)",
                             resolved, SCHEMA_VERSION)

    # ------------------------------------------------------------ 版本校验
    @staticmethod
    def _user_version(conn: sqlite3.Connection) -> int:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _has_tables(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
        ).fetchone()
        return row is not None

    def _assert_schema_version(
            self,
            conn: sqlite3.Connection,
            resolved: str,
            *,
            fresh: bool,
    ) -> None:
        """只接受两种库：版本与 :data:`SCHEMA_VERSION` 一致的，和**空的**。

        空库 = 刚建出来的文件（``fresh``）或被清空过的文件：``user_version`` 为
        0 且一张表都没有，按建表脚本初始化即可。除此外的任何情况 —— 老库、
        新库、结构被手改过的库 —— 一律 :class:`SchemaVersionError`：
        本项目不做迁移，继续跑只会在某条 SQL 上炸得莫名其妙。
        """
        version = self._user_version(conn)
        if version == SCHEMA_VERSION:
            return
        if not fresh and self._has_tables(conn):
            raise SchemaVersionError(resolved, version, SCHEMA_VERSION)

    # ------------------------------------------------------------------ close
    def close(self):
        """关闭当前线程的连接。只影响本线程，不影响其他线程的连接。"""
        conn = getattr(self._local, "connection", None)
        if conn is None:
            return
        # 先清引用，即使 close() 抛错也不会留下坏引用
        self._local.connection = None
        try:
            # noinspection unresolved-references
            conn.close()
        except Exception as e:
            self.logger.warning("Close error: %s", e)
        else:
            self.logger.debug("Closed connection for thread %s",
                              threading.current_thread().name)

    # -------------------------------------------------------------- keep-alive
    def keep_alive(self) -> None:
        """在当前线程持有一条连接，用于防止 shared-cache 内存库被销毁。

        - 内存库：只要还有任意一条连接活着，库就存在。让主线程调用本方法
          作为"锚点"，可以确保 worker 全部退出后数据仍然可访问。
        - 文件库：本方法等价于 ``connect()``，无副作用。
        - 必须在同一线程调用 ``release_keep_alive()``。
        - 返回的连接就是 ``connect()`` 的线程本地连接，可与常规读写混用；
          但不要在本连接上开启长期未提交的写事务，否则会阻塞其他线程的写。
        """
        self.connect()

    def release_keep_alive(self) -> None:
        """释放当前线程的 keep-alive 连接。等价于 ``close()``。"""
        self.close()
