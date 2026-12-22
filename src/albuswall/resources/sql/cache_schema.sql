-- =============================================================================
-- AlbusWall **缓存库**建表脚本（幂等）
--
-- 这个库只放「派生数据」：它的内容随时可以整份删掉重建，删了只丢性能与进度，
-- 不会丢用户数据（源配置 / 资产 / 相簿 / 标签都在主库里）。因此：
--
--   * 它不和主库共用文件，也不和主库共用连接（``db`` 与 ``cache_db`` 是两个
--     :class:`albuswall.infrastructure.database.connector.Connector`）；
--   * 它**不**建外键：外键只能指向同一个库里的表，而它要引用的
--     ``ingest_source`` 住在主库。跨库约束在这里表达不出来，改成由应用层保证
--     （扫描前先问源还在不在，见 ``SourceExecutor``）；
--   * 删库重建 = 删掉 ``[path] cache`` 下的 ``[files] cache_db`` 文件，下次启动
--     会按本脚本重新建表。**schema 变化后这是唯一的升级方式**，也是自动发生的
--     方式：本库有自己的版本号 ``connector.CACHE_SCHEMA_VERSION``（存在
--     ``PRAGMA user_version`` 上，与主库的 ``SCHEMA_VERSION`` 各管各的）。
--     版本一致就照常打开；对不上（旧或新）时 ``Connector`` 直接删文件按本脚本
--     重建，并打印 WARNING —— 派生数据不值得写迁移脚本。
--
-- 全局约定（与主库一致）：
--   - 所有时间字段均为 TEXT，ISO-8601 格式（UTC），由 SQLite 默认值生成
--   - 所有布尔字段均为 INTEGER，取值 0/1，并用 CHECK 约束兜底
--   - 所有 JSON 字段均为 TEXT，存储序列化后的 JSON 字符串
--
-- 路径语义：
--   - asset_candidate_cache.path：相对路径，相对 ``ingest_source.source_path``
-- =============================================================================

-- 启用 WAL 模式（持久化，仅需执行一次；重复执行无害）
PRAGMA journal_mode = WAL;

-- 启用外键约束：本库一张外键都没有，但保持与主库相同的连接形态，
-- 免得将来加表时忘了开（代码会二次调用开启，这是幂等的）。
PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- 1. 资产候选缓存表（存放待二次处理的文件，处理完成后可清理）
--    语义：
--      - path  为相对路径，相对于 ingest_source.source_path
--      - uuid  为候选资产的唯一标识，与 assets.uuid 无关联
--      - status 流转：pending → processing → done/failed/skipped
--      - claimed_by / claimed_at 用于多 worker 抢占，避免重复处理
--      - source_id 是主库 ``ingest_source.id`` 的**弱引用**：本库不建外键，
--        源被删掉后这里可能留下孤儿候选，导入时按 "源已不存在" 失败收场
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS asset_candidate_cache (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid        TEXT    NOT NULL UNIQUE,                -- 候选资产唯一标识
    path        TEXT    NOT NULL,                       -- 相对路径，相对 source_path
    source_id   INTEGER NOT NULL,                       -- 所属导入源（主库 id 的弱引用）
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    mime_type   TEXT    NOT NULL DEFAULT 'application/octet-stream',  -- 预判 MIME
    status      TEXT    NOT NULL DEFAULT 'pending',     -- 见上方状态流转
    claimed_by  TEXT,                                   -- 抢占者标识（worker id）
    claimed_at  TEXT,                                   -- 抢占时间
    CONSTRAINT chk_candidate_status CHECK (
        status IN ('pending','processing','done','failed','skipped')
    )
);

-- -----------------------------------------------------------------------------
-- 2. schema 元数据表（与主库同名同形，connector 用同一段代码写）
--    本库也会盖版本号（``PRAGMA user_version`` = ``CACHE_SCHEMA_VERSION``）并写
--    ``schema_meta`` —— 重建之后能查到"这份缓存是哪一版、什么时候、被哪个程序
--    重建的"。``schema_migrations`` 在本库永远是空的：缓存库不迁移，版本对不上
--    就整份重建（见文件头）。
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_meta (
    key        TEXT PRIMARY KEY,               -- schema_version / created_at / schema_updated_at / app_version
    value      TEXT NOT NULL,                  -- 值（版本号 / 版本串 / ISO-8601 时间）
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    from_version INTEGER NOT NULL,
    to_version   INTEGER NOT NULL,
    script       TEXT    NOT NULL,
    app_version  TEXT    NOT NULL,
    applied_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))
);

-- =============================================================================
-- 索引 —— 覆盖常用查询与排序，确保大数据量下的性能
-- =============================================================================

-- asset_candidate_cache：
--   按 source 过滤候选列表
CREATE INDEX IF NOT EXISTS idx_asset_candidate_cache_source
    ON asset_candidate_cache(source_id);

--   worker 抢占待处理任务
CREATE INDEX IF NOT EXISTS idx_candidate_pending
    ON asset_candidate_cache(status, source_id);

--   同一源内路径唯一，防止重复入队
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidate_source_path
    ON asset_candidate_cache(source_id, path);
