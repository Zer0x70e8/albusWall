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
      schema 见 :data:`DEFAULT_SCHEMA_FILE`，版本号 :data:`SCHEMA_VERSION`
    - ``cache_db`` 缓存库：派生数据（导入候选），
      schema 见 :data:`CACHE_SCHEMA_FILE`，版本号 :data:`CACHE_SCHEMA_VERSION`

    两者是**两个 Connector、两个文件**：缓存库可以整份删掉重建，主库不行。

版本策略（对后续版本负责）:
    库文件里的 ``PRAGMA user_version`` 记着它自己的 schema 版本，和本程序需要的
    版本一比，只有三种结果：

    - **一致**：正常启动。
    - **库比代码旧**：按 :mod:`albuswall.infrastructure.database.migrations` 里的
      更新脚本一步步升上来（文件名就是版本区间），每一步一个事务、失败整步
      回滚；**只要真的跑了更新脚本就打印 WARNING**（升级前、每个脚本、升级后
      各一条），并记进 ``schema_migrations`` 历史表。缺脚本就是
      :class:`MigrationPathError` —— 不猜、不跳版本。
    - **库比代码新**：:class:`SchemaVersionError`，拒绝启动。老程序不该去碰新
      程序写过的库（降级不在契约里）；升级程序即可。

    缓存库走另一条路：它是派生数据，版本对不上就**整份删掉按当前 schema 重建**
    （``rebuild_on_mismatch=True``），不写迁移脚本，同样打印 WARNING。

元数据（``schema_meta``）:
    版本号本身落在 ``PRAGMA user_version``（和建表同事务、原子）；此外每个库都
    会写一张 ``schema_meta`` 表，记 ``schema_version`` / ``created_at`` /
    ``schema_updated_at`` / ``app_version``（最近一次建库或迁移它的程序版本），
    主库另有 ``schema_migrations`` 记每一次升级（谁把哪一版搬到了哪一版）。
    这些只在**新建库**或**真的迁移过**时写，不会因为每次启动重放幂等的建表
    脚本就把时间戳刷新。
"""

import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional, Set

from albuswall.__about__ import __version__
from albuswall.log import getLogger
from albuswall.resources import cache_schema, schema
from albuswall.utils.regexp import regexp

from .migrations import (
    Migration,
    MigrationError,
    MigrationPathError,
    load,
    plan,
)

__all__ = [
    "CACHE_SCHEMA_FILE",
    "CACHE_SCHEMA_VERSION",
    "DEFAULT_SCHEMA_FILE",
    "META_KEY_APP_VERSION",
    "META_KEY_CREATED_AT",
    "META_KEY_SCHEMA_UPDATED_AT",
    "META_KEY_SCHEMA_VERSION",
    "META_TABLE",
    "MIGRATION_HISTORY_TABLE",
    "SCHEMA_VERSION",
    "Connector",
    "MigrationError",
    "MigrationPathError",
    "SchemaVersionError",
    "record_schema_metadata",
]

#: 主库的建表脚本（用户数据：源 / 资产 / 相簿 / 标签）。
DEFAULT_SCHEMA_FILE = schema

#: 缓存库的建表脚本（派生数据：导入候选）。缓存库不和主库共用文件，
#: 因此也不会共用 schema。
CACHE_SCHEMA_FILE = cache_schema

PRAGMA_FOREIGN_KEYS_ON = "PRAGMA foreign_keys = ON"
PRAGMA_FOREIGN_KEYS_OFF = "PRAGMA foreign_keys = OFF"
PRAGMA_JOURNAL_WAL = "PRAGMA journal_mode = WAL"
PRAGMA_BUSY_TIMEOUT = "PRAGMA busy_timeout = 5000"
PRAGMA_RESOURCE_TRIGGERS = "PRAGMA recursive_triggers = OFF"

#: 元数据表（两个库都有）：键值 + 每行的写入时间。
META_TABLE = "schema_meta"

#: 迁移历史表：每一次升级一行（主库才有实际数据，缓存库不迁移）。
MIGRATION_HISTORY_TABLE = "schema_migrations"

#: ``schema_meta`` 的键 —— 值的形态一律 TEXT（版本号也是字符串，SQL 里再 CAST）。
META_KEY_SCHEMA_VERSION = "schema_version"
META_KEY_CREATED_AT = "created_at"
META_KEY_SCHEMA_UPDATED_AT = "schema_updated_at"
META_KEY_APP_VERSION = "app_version"

#: 时间戳的取法：与各表 ``DEFAULT`` 里的表达式**同源**（UTC、毫秒精度），
#: 不在 Python 侧另算一个时钟，免得两种时间写法混在一个库里。
_NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%f','now')"

# 当前 schema 版本，落在库里的 ``PRAGMA user_version`` 上。
#
# 编号从 1 重新起算：v1 = 第一个「有迁移通道」的版本。此后的每一次结构变更都是
# 两件事一起做 —— 改建表脚本（``resources/sql/*.sql`` 永远只有**当前形态**）
# + 把这里的数字 +1，同时在 ``infrastructure/database/migrations`` 下放一个
# ``v{旧}_to_v{新}.py`` 把旧库搬上来。旧库由 ``Connector`` 自动升级并打印警告，
# 库比代码新则拒绝启动。
#
# v2：本轮**全部**结构变更，一步到位（v1 是眼下唯一落到过磁盘的版本，所以
#     中间的 2/3/4 从未存在过，不拆脚本 —— 见 ``migrations/v1_to_v2.py``）：
#     * ``ingest_source.dedupe_rules``（按源配置的去重规则）+
#       ``idx_assets_dedupe_hash``（同源内按 hash / 尺寸分组的扫描索引）；
#     * 「被隐藏」从 ``assets.is_hidden`` 那两列改成**总根下的系统标签**
#       ``hidden``（+ 系统标签种子行与哨兵 uuid）；五个内置虚拟相册焊进
#       ``albums``（种子行 + ``album_type`` 语义位 2..6）。见 docs/ALBUM_QUERY.md §5；
#     * ``assets`` 加 ``stem`` / ``ext`` / ``duration`` 三个生成列、收藏放宽成
#       0..5、``tag_aliases.display_name``。见 docs/SEARCH_SYNTAX.md §5 / §7；
#     * **组** 两张表 ``groups`` + ``group_assets``（比相册更轻的通用容器，与
#       albums 同级并列、彼此正交）+ 它们的索引与 ``trg_groups_modified_at``。
#       组表**没有** title / description（用户只看资产平铺流，不展示组）。
SCHEMA_VERSION = 2

# 缓存库的版本号，与主库**各管各的**：缓存库是派生数据，不写迁移脚本，
# 版本对不上就把整个文件删掉按当前 schema 重建（见 ``rebuild_on_mismatch``）。
# 它也要版本号，是因为"按缓存 schema 建出来的库"这一形态本身会变，得有个数
# 说明当前文件是哪一版，否则删了重建之后连"该不该重建"都判断不了。
CACHE_SCHEMA_VERSION = 1

logger = getLogger(__package__)


class SchemaVersionError(RuntimeError):
    """库文件里的 ``user_version`` 比本程序需要的**新**（本程序不会去降级）。

    新版本程序写过的库，旧版本程序不该碰：结构它不认识，硬跑只会在某条 SQL 上
    炸得莫名其妙。升级程序即可；缓存库同理，删掉它只会丢导入进度。
    """

    def __init__(self, path: str, found: int, expected: int):
        super().__init__(
            f"数据库 schema 版本高于本程序：{path} 的 user_version={found}，"
            f"本程序支持到 {expected}。请升级程序；"
            f"或删除该文件后重新启动（缓存库删掉只丢导入进度）。"
        )
        self.path = path
        self.found = found
        self.expected = expected


def _upsert_meta(
        conn: sqlite3.Connection,
        key: str,
        value: Optional[str] = None,
) -> None:
    """写一行 ``schema_meta``；``value=None`` 表示值就取当前时间。"""
    value_sql = _NOW_SQL if value is None else "?"
    params = (key,) if value is None else (key, value)
    conn.execute(
        f"INSERT INTO {META_TABLE} (key, value, updated_at) "
        f"VALUES (?, {value_sql}, {_NOW_SQL}) "
        f"ON CONFLICT(key) DO UPDATE SET "
        f"value = excluded.value, updated_at = excluded.updated_at",
        params,
    )


def record_schema_metadata(
        conn: sqlite3.Connection,
        *,
        schema_version: int,
        created: bool = False,
        app_version: Optional[str] = None,
) -> None:
    """把 schema 元数据写进 ``schema_meta``（不提交，事务边界由调用方管）。

    * ``created=True`` = 这库是刚建出来的：落 ``created_at``；否则保留已有的
      ``created_at``（万一缺了补一条，不留"有 updated 没 created"的半截状态）。
    * ``schema_updated_at`` 每次都刷新 —— 建库和迁移都算一次 schema 变更。
    * ``app_version`` 记最近一次建库 / 迁移它的**程序**版本（不是 schema 版本），
      排查"这个库被哪个版本的程序动过"时靠它。

    时间戳一律用 SQLite 的 ``strftime('%Y-%m-%dT%H:%M:%f','now')``（UTC，与各表
    的 DEFAULT 同源），不在 Python 侧另算一个时钟。

    本函数只应该在**新建库**或**真的迁移过**之后调用：建表脚本每次启动都会重放
    （幂等），但元数据不是，"刚刚升级过"这种信息不能被重放冲掉。
    """
    _upsert_meta(conn, META_KEY_SCHEMA_VERSION, str(int(schema_version)))
    _upsert_meta(conn, META_KEY_APP_VERSION,
                 __version__ if app_version is None else app_version)
    _upsert_meta(conn, META_KEY_SCHEMA_UPDATED_AT)
    if created:
        _upsert_meta(conn, META_KEY_CREATED_AT)
    else:
        conn.execute(
            f"INSERT OR IGNORE INTO {META_TABLE} (key, value, updated_at) "
            f"VALUES (?, {_NOW_SQL}, {_NOW_SQL})",
            (META_KEY_CREATED_AT,),
        )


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

    版本相关的三个参数（都有默认值，主库直接用默认就对了）
    ------------------------------------------------------
    * ``schema_version``：本连接器要求的 schema 版本，默认 :data:`SCHEMA_VERSION`；
      缓存库传 :data:`CACHE_SCHEMA_VERSION`。
    * ``migrate``：库比代码旧时是否按 ``migrations`` 目录的更新脚本升级它。
      默认 True（主库）。设为 False 就只能重建。
    * ``rebuild_on_mismatch``：版本对不上（旧或新）时**整份删掉重建**，不打印
      迁移警告而是重建警告 —— 缓存库专用。它会关掉 ``migrate``（一个库要么
      升级、要么重建，没有第三条路）。
    * ``migrations_dir``：迁移脚本目录，默认是本包内
      :data:`albuswall.infrastructure.database.migrations.MIGRATION_DIR`；
      测试 / 外部工具可以指到别处。
    """

    # 进程级：同一进程内多个 Connector 共用，避免重复初始化同一文件。
    # key 为解析后的路径（文件库）或每实例唯一的内存库 URI。
    _initialized_dbs: Set[str] = set()
    _init_dbs_lock = threading.Lock()

    logger = logger

    _resolved_path: Optional[str]

    def __init__(self, db_path: Optional[str] = None,
                 schema_file=None,
                 must_exist: bool = False,
                 *,
                 schema_version: Optional[int] = None,
                 migrate: bool = True,
                 rebuild_on_mismatch: bool = False,
                 migrations_dir=None):
        self.db_path = db_path
        self._must_exist = must_exist
        self._schema_file = schema_file or DEFAULT_SCHEMA_FILE
        self._schema_sql = self._load_schema(self._schema_file)

        self._schema_version = (
            SCHEMA_VERSION if schema_version is None else int(schema_version)
        )
        self._rebuild_on_mismatch = bool(rebuild_on_mismatch)
        # 重建语义下不允许迁移：缓存库没有、也不该有迁移脚本。
        self._migrate = bool(migrate) and not self._rebuild_on_mismatch
        self._migrations_dir = migrations_dir

        self._resolved_path: Optional[str] = None
        self._resolve_lock = threading.Lock()

        self._local = threading.local()

        # 每实例唯一的 shared-cache 内存库 URI；用 uuid 而非 id(self)，
        # 避免对象回收后 id 复用导致不同实例撞到同一个 URI。
        self._memory_uri = (
            f"file:albuswall_{uuid.uuid4().hex}?mode=memory&cache=shared"
        )

        self.logger.debug(
            "Connector init: db_path=%s, must_exist=%s, schema_version=%s, "
            "migrate=%s, rebuild_on_mismatch=%s",
            self.db_path, self._must_exist, self._schema_version,
            self._migrate, self._rebuild_on_mismatch)

    @property
    def schema_version(self) -> int:
        """本连接器要求的 schema 版本（主库 / 缓存库各一个）。"""
        return self._schema_version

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
            # 复用**不打日志**：每线程一条连接，这条「Reusing …」会在每次查询前
            # 刷一遍（一次启动上百行），而它不带任何可变的诊断信息 —— 谁在查、
            # 查了什么、多久，都在调用方（``repositories.base``）那一行里。
            # noinspection bad-return
            return conn

        # 建连才是事件：新开一个 DB 文件句柄，值得留痕（哪个线程、哪个库）。
        self.logger.debug("Creating connection for thread %s (db=%s)",
                          threading.current_thread().name, self.db_path)
        conn = self._create_connection()
        self._local.connection = conn
        return conn

    def _create_connection(self) -> sqlite3.Connection:
        resolved = self._resolve_db_path()
        self._check_file_must_exist(resolved)

        # 最多两轮：第二轮只会发生在"版本对不上且这个库允许重建"（缓存库）——
        # 第一轮把文件删掉，第二轮按当前 schema 建出来。
        for _attempt in (1, 2):
            conn = self._open(resolved)
            try:
                needs_rebuild = self._prepare_database(conn, resolved)
            except Exception:
                self._close_quietly(conn)
                raise
            if not needs_rebuild:
                return conn
            self._close_quietly(conn)
            self._discard_database_file(resolved)
        # noinspection PyUnreachableCode
        raise RuntimeError(   # pragma: no cover - 第二轮一定建得出来
            f"数据库重建后仍然无法初始化：{resolved}"
        )

    def _open(self, resolved: str) -> sqlite3.Connection:
        """连上库并把每条连接都要的 PRAGMA 摆好（不做版本 / 建表的事）。"""
        if self._is_memory:
            # uri=True 是必须的：否则 sqlite3 会把 "file:..." 当成普通文件名，
            # 在当前目录创建一个名为 file:albuswall_xxx?mode=memory... 的文件。
            conn = sqlite3.connect(resolved, uri=True)
        else:
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread 保持默认 True
            conn = sqlite3.connect(resolved)

        try:
            conn.row_factory = sqlite3.Row
            # ``REGEXP`` 运算符的 Python 实现（查询语法的正则谓词要用）。
            # 每条连接都要注册：函数是**连接级**的，不落库。
            conn.create_function("regexp", 2, regexp, deterministic=True)
            conn.execute(PRAGMA_FOREIGN_KEYS_ON)
            # ``busy_timeout`` 必须在任何要拿写锁的语句之前设置，否则并发场景
            # 下会直接抛 "database is locked"（没有重试窗口）。
            conn.execute(PRAGMA_BUSY_TIMEOUT)
            conn.execute(PRAGMA_RESOURCE_TRIGGERS)
        except Exception:
            self._close_quietly(conn)
            raise
        return conn

    @staticmethod
    def _close_quietly(conn: sqlite3.Connection) -> None:
        try:
            conn.close()
        except Exception as close_err:
            logger.debug("Cleanup close failed: %s", close_err)

    @staticmethod
    def _discard_database_file(resolved: str) -> None:
        """删掉库文件及其 sidecar（WAL / SHM / 回滚日志）。

        只给"可以重建"的库用（缓存库）：它的内容全都是派生数据，删掉只丢进度。
        """
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(resolved + suffix).unlink(missing_ok=True)

    # --------------------------------------------------------- initialization
    @staticmethod
    def _journal_mode_is_wal(conn: sqlite3.Connection) -> bool:
        """当前连接看到的 journal_mode 是否已是 WAL（只读查询，不加锁）。"""
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
        except sqlite3.Error:  # pragma: no cover - 查询失败就当不是 WAL
            return False
        return bool(row) and str(row[0]).lower() == "wal"

    def _ensure_wal(self, conn: sqlite3.Connection) -> None:
        """把文件库切到 WAL（内存库没有 journal，跳过）。

        调用方必须持有 ``_init_dbs_lock``：``PRAGMA journal_mode = WAL`` 是写操作，
        且 SQLite 在拿不到锁时**不**走 busy handler 重试（直接报 "database is
        locked"），两个线程同时给同一个新库切 WAL 会随机炸。
        """
        if not self._is_memory and not self._journal_mode_is_wal(conn):
            conn.execute(PRAGMA_JOURNAL_WAL)

    def _prepare_database(
            self,
            conn: sqlite3.Connection,
            resolved: str,
    ) -> bool:
        """一次性准备工作：版本校验（必要时迁移）+ 建表。

        返回 ``True`` 表示**这个库要被删掉重建**（只发生在
        ``rebuild_on_mismatch=True`` 且版本对不上时）；调用方负责关连接、
        删文件、重新连一次。

        版本号每次都读（一次 ``PRAGMA``，很便宜），``_initialized_dbs`` 只决定
        **建表脚本要不要在本进程里再重放一遍**：那是"本进程已经建过表"的记忆，
        不是"这个库现在的版本一定是对的"的证明 —— 库文件可能在运行期间被换掉
        （缓存库被删了重建正是这种情况）。空库按建表脚本初始化，版本对不上的库
        走重建 / 迁移 / 拒绝三条路之一。

        内存库：每实例唯一 URI → 不同实例互不影响
        文件库：解析后的路径 → 同一文件在同进程内只初始化一次。

        ``_initialized_dbs`` 既是性能优化，也是**并发正确性**的保证点：
        ``PRAGMA journal_mode = WAL`` 是写操作、不重试，多个线程同时首次连同一个
        新库时，必须由这把进程级锁串行化，否则第二个线程会随机失败。
        """
        with Connector._init_dbs_lock:
            version = self._user_version(conn)
            if not self._has_tables(conn):
                # 空库（新文件 / 被清空过的文件 / 缓存库被删掉重建）：
                # 按建表脚本初始化并盖章。不看 ``_initialized_dbs`` ——
                # 文件都没表了，说明它是新的，那条记忆已经过期。
                self._initialize_fresh(conn, resolved)
                return False

            if version == self._schema_version:
                # 当前版本的库：只重放幂等的建表脚本（补回被手删的索引 / 触发器），
                # 不动版本号，也不动 ``schema_meta`` 的时间戳 —— 没升级就是没升级。
                if resolved not in Connector._initialized_dbs:
                    self._apply_schema_script(conn, resolved)
                return False

            if self._rebuild_on_mismatch:
                self.logger.warning(
                    "数据库 %s 是可重建的库（缓存库），但 schema 版本对不上："
                    "库里是 v%s，本程序需要 v%s —— 整份删掉后按当前 schema 重建"
                    "（丢的只是派生数据，用户数据在主库）。",
                    resolved, version, self._schema_version)
                return True

            if version > self._schema_version:
                raise SchemaVersionError(resolved, version, self._schema_version)

            if not self._migrate:
                raise MigrationPathError(
                    f"数据库 {resolved} 是旧版本 v{version}（本程序需要 "
                    f"v{self._schema_version}），但这个连接器不允许执行迁移脚本"
                    f"（migrate=False）。请删除该库文件重建。"
                )
            self._upgrade(conn, resolved, found=version)
            return False

    def _apply_schema_script(
            self,
            conn: sqlite3.Connection,
            resolved: str,
    ) -> None:
        """重放幂等的建表脚本（并把库切到 WAL），不改版本号与元数据。"""
        self._ensure_wal(conn)
        conn.executescript(self._schema_sql)
        conn.commit()
        Connector._initialized_dbs.add(resolved)

    def _initialize_fresh(
            self,
            conn: sqlite3.Connection,
            resolved: str,
    ) -> None:
        """空库初始化：建表 + 盖章（版本号 + 元数据）。"""
        self._ensure_wal(conn)
        self.logger.info("Initializing database: %s", resolved)
        conn.executescript(self._schema_sql)
        # 版本盖章在建表成功之后：库要是只建了一半就崩，版本还是 0，
        # 下次启动会被当成空库重建，而不是被误判成"当前版本"的半成品。
        conn.execute(f"PRAGMA user_version = {self._schema_version}")
        record_schema_metadata(conn, schema_version=self._schema_version,
                               created=True)
        conn.commit()
        Connector._initialized_dbs.add(resolved)
        self.logger.info("Database ready: %s (schema v%s, app %s)",
                         resolved, self._schema_version, __version__)

    def _upgrade(
            self,
            conn: sqlite3.Connection,
            resolved: str,
            *,
            found: int,
    ) -> None:
        """把旧库按更新脚本一步步升到本连接器需要的版本（``schema_version``）。

        每一步一个事务：脚本跑完 → ``PRAGMA foreign_key_check`` 验收 → 盖版本号
        + 写元数据 + 记历史 → 提交；任何一步失败就整步回滚并抛
        :class:`MigrationError`，库停在失败那一步之前。

        **一旦真的跑了更新脚本就打印 WARNING**（升级前一条、每个脚本一条、
        升级后一条）：库文件被程序改写是用户该知道的事，不能只在 DEBUG 里说。
        """
        target = self._schema_version
        try:
            steps = plan(found, target, self._migrations_dir)
        except MigrationPathError as err:
            # 缺脚本这件事必须点名是**哪个文件**：用户要删的就是它。
            raise MigrationPathError(f"数据库 {resolved}：{err}") from err

        self.logger.warning(
            "数据库 %s 的 schema 是旧版本 v%s，本程序需要 v%s：将依次运行 %d 个"
            "更新脚本（%s）。升级会改写库文件，需要留档的话请先备份。",
            resolved, found, target, len(steps),
            "、".join(step.script for step in steps))

        previous_isolation = conn.isolation_level
        # 事务边界由这里显式管：在隔离级别 None = 自动提交下，脚本里的
        # conn.commit() 是空操作，BEGIN/COMMIT 只有本方法能发，回滚才真的回滚。
        conn.isolation_level = None
        try:
            self._ensure_wal(conn)
            # 表重建（SQLite 做不了 ALTER 的那类变更）必须在关外键的库上做：
            # DROP TABLE 否则会连带触发别的表的外键动作。每一步跑完用
            # PRAGMA foreign_key_check 验收，约束不允许"迁移完再修"。
            conn.execute(PRAGMA_FOREIGN_KEYS_OFF)
            for step in steps:
                self._run_migration_step(conn, step)
        finally:
            conn.execute(PRAGMA_FOREIGN_KEYS_ON)
            conn.isolation_level = previous_isolation

        Connector._initialized_dbs.add(resolved)
        self.logger.warning(
            "数据库 %s 已从 schema v%s 升级到 v%s（%d 个更新脚本全部成功）。",
            resolved, found, target, len(steps))

    def _run_migration_step(
            self,
            conn: sqlite3.Connection,
            step: Migration,
    ) -> None:
        """跑一个迁移脚本并提交：脚本 → 外键验收 → 盖版本 → 写元数据 → 历史。"""
        self.logger.warning("运行更新脚本 %s：schema v%s -> v%s",
                            step.script, step.from_version, step.to_version)
        try:
            upgrade = load(step)
            conn.execute("BEGIN IMMEDIATE")
            try:
                upgrade(conn)
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise MigrationError(
                        f"更新脚本 {step.script} 留下了外键违规："
                        f"{[tuple(row) for row in violations[:5]]}"
                        f"（共 {len(violations)} 条）"
                    )
                conn.execute(f"PRAGMA user_version = {step.to_version}")
                record_schema_metadata(conn, schema_version=step.to_version)
                conn.execute(
                    f"INSERT INTO {MIGRATION_HISTORY_TABLE} "
                    f"(from_version, to_version, script, app_version) "
                    f"VALUES (?, ?, ?, ?)",
                    (step.from_version, step.to_version, step.script, __version__),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except MigrationError as err:
            raise MigrationError(
                f"{err}（库停在 schema v{step.from_version}）"
            ) from err
        except Exception as err:
            raise MigrationError(
                f"更新脚本 {step.script} 执行失败（v{step.from_version} -> "
                f"v{step.to_version}）：{err}。该步已回滚，库停在 "
                f"schema v{step.from_version}。"
            ) from err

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
            # 主库与缓存库是两个 Connector、共用同一个 logger 名：不带 ``db``
            # 的话「哪个库关不掉」根本分不出来。
            self.logger.warning(
                "Close error: thread=%s db=%s error=%s: %s",
                threading.current_thread().name, self.db_path,
                type(e).__name__, e,
            )
        else:
            self.logger.debug("Closed connection for thread %s (db=%s)",
                              threading.current_thread().name, self.db_path)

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
