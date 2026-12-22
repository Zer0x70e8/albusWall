-- =============================================================================
-- AlbusWall 媒体库初始建表脚本（幂等）
-- 创建表、索引、约束、触发器，保证数据完整性和查询性能
--
-- 这是库的**当前形态**：新建的库永远按本脚本一次建成。结构一旦变化，三件事
-- 要一起做，缺一不可：
--
--   1. 改本脚本（它只描述当前形态，不留旧列 / 旧索引的兼容写法）；
--   2. 把 ``infrastructure/database/connector.py`` 的 ``SCHEMA_VERSION`` +1；
--   3. 在 ``infrastructure/database/migrations/`` 下放一个
--      ``v{旧}_to_v{新}.py``，把旧库搬到新形态。
--
-- 旧库由 ``Connector`` 按第 3 步的脚本自动升级（**升级时会打印 WARNING**，
-- 每一次升级记进 ``schema_migrations``）；库比代码新则抛 ``SchemaVersionError``
-- 拒绝启动（不提供降级）。版本号本身落在 ``PRAGMA user_version`` 上，元数据
-- （建库时间 / 最近一次 schema 变更 / 最近一次动它的程序版本）落在
-- ``schema_meta``，见文件末尾第 10 节。
--
-- 全局约定：
--   - 所有时间字段均为 TEXT，ISO-8601 格式（UTC），由 SQLite 默认值生成
--   - 所有布尔字段均为 INTEGER，取值 0/1，并用 CHECK 约束兜底
--   - 所有 JSON 字段均为 TEXT，存储序列化后的 JSON 字符串
--   - 除 created_at / modified_at 外，业务可写字段均由应用层维护
--
-- 路径语义：
--   - ingest_source.source_path：源目录的绝对路径；id=0 的特殊源为空串
--   - ingest_source.device    ：设备源的**设备标识**；非设备源为 NULL。
--       推荐写 UUID=（设备名会变，UUID 不会）；也接受 /dev/sda1、LABEL=…、
--       PARTUUID=…、Windows 盘符 Z:、SMB 共享 //server/share
--   - ingest_source.mount_point：设备源在本机的**挂载点**（Linux/macOS 为绝对
--       目录，Windows 为盘符）；非设备源为 NULL。设备挂载到 mount_point 之后，
--       source_path 通常位于 mount_point 之下。
--   - assets.file_path         ：相对路径
--       · source_id = 0：POSIX 相对 '/'，如 "home/user/a.jpg"
--                        Windows 带盘符，如 "C:/Users/a.jpg"
--       · 其他 source_id：相对 ingest_source.source_path
--   - assets.thumb_path        ：缩略图主目录的**绝对路径**（服务层落盘时拼出的 thumb_root/uuid/version）
--   - assets.thumb_*_path      ：**相对 thumb_path** 的 spec 文件名/子路径
--       完整路径 = thumb_path.rstrip('/') + '/' + thumb_<spec>_path
--
-- 标签语义：
--   - 标签是一等实体，拥有稳定的 uuid；资产绑定标签 uuid，而不是路径
--   - tags 表维护规范标签树；parent_id 为 NULL 表示根节点
--   - tag_aliases 只用于路径解析（软链接/别名），不参与资产绑定；
--     解析路径时若命中 alias，则跳到 target_tag_uuid 指向的规范标签
--   - asset_tags.tag_uuid 必须指向 tags.uuid（规范标签），不能写 alias
--   - 「叶子」是动态状态（当前无子节点），不是标签类型；
--     所有规范标签都可以绑定资产，不限于叶子
-- =============================================================================

-- 启用 WAL 模式（持久化，仅需执行一次；重复执行无害）
PRAGMA journal_mode = WAL;

-- 启用外键约束，代码会二次调用开启，虽然这是幂等的
PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- 1. 导入源配置表（素材摄取任务）
--    注意：此表需在 assets 之前创建，因为 assets 引用其主键
--    特殊源：
--      id=0 为「手动导入 / 虚拟根」，禁止删除；其 source_path 为空串
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ingest_source (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    title                   TEXT    NOT NULL,                    -- 显示名称
    description             TEXT,                                -- 备注说明，可空
    source_path  TEXT,                                           -- 扫描起始目录的绝对路径；设备源的路径位于 mount_point 之下
    device                  TEXT,                                -- 设备源：设备标识（UUID=… / /dev/sda1 / Z: / //server/share）；非设备源 NULL
    mount_point             TEXT,                                -- 设备源：本机挂载点（Linux/macOS 绝对目录，Windows 盘符）；非设备源 NULL
    fs_type                 TEXT,                                -- 设备源：挂载文件系统类型（ntfs / ext4 / …）；NULL = 由系统探测
    mount_options           TEXT,                                -- 设备源：附加挂载参数（如 uid=1000,gid=1000,utf8）；NULL = 平台默认
    auto_mount              INTEGER NOT NULL DEFAULT 0,          -- 0/1 布尔：设备接入时是否自动挂载
    file_type_check         TEXT    NOT NULL DEFAULT 'suffix',   -- 'suffix' 按扩展名 / 'magic' 按文件头 / 'off' 不校验 / 'magic_lax' 宽松魔数
    file_types              TEXT    NOT NULL DEFAULT '[]',       -- JSON 数组字符串，如 '["jpg","png"]'
    tags                    TEXT    NOT NULL DEFAULT '[]',       -- JSON 数组字符串，用户标签
    subfolder_recursion     INTEGER NOT NULL DEFAULT 0,          -- 0/1 布尔：是否递归子目录
    subfolder_recursion_depth INTEGER,                           -- 递归深度；NULL 表示不限
    trigger_config          TEXT,                                -- JSON 对象，见下方结构示例
    import_rules            TEXT    NOT NULL DEFAULT '[]',       -- JSON 数组：导入规则（触发条件 + 入库前处理），见下方结构示例
    disabled                INTEGER NOT NULL DEFAULT 0,          -- 0/1 布尔：用户显式禁用（不参与调度）
    is_deleted              INTEGER NOT NULL DEFAULT 0,          -- 软删除标记，标记了代表需要删除数据，但不删除源文件
    deleted_at              TEXT,
    created_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at             TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    -- 值域变更 = 改这里 + 升 SCHEMA_VERSION + 一个 v{旧}_to_v{新}.py 迁移脚本
    -- （CHECK 约束 ALTER 不了，迁移脚本得重建 ingest_source 表）。
    CONSTRAINT chk_file_type_check CHECK (file_type_check IN ('suffix', 'magic', 'off', 'magic_lax')),
    CONSTRAINT chk_auto_mount_bool CHECK (auto_mount IN (0,1)),
    CONSTRAINT chk_subfolder_recursion_bool CHECK (subfolder_recursion IN (0,1)),
    CONSTRAINT chk_ingest_source_disabled_bool CHECK (disabled IN (0,1)),
    CONSTRAINT chk_ingest_source_deleted_bool CHECK (is_deleted IN (0,1))
);

-- 特殊源：id = 0，虚拟根 / 手动导入入口
-- 使用 INSERT OR IGNORE 保证幂等；重复执行不会覆盖已有数据
INSERT OR IGNORE INTO ingest_source (
    id, title, description, source_path, device, mount_point,
    fs_type, mount_options,
    auto_mount, file_type_check, file_types, tags,
    subfolder_recursion, subfolder_recursion_depth, trigger_config,
    disabled, is_deleted, deleted_at
) VALUES (
    0,
    '__manual__',
    'Manual import / virtual root; the meaning of file_path is defined at the application layer.',
    '',
    NULL, NULL, NULL, NULL,
    0, 'suffix', '[]', '[]', 0, NULL,
    '{"update_mode":"manual"}',
    0,        -- disabled
    0,        -- is_deleted
    NULL      -- deleted_at
);

-- trigger_config JSON 结构示例
-- {
--   "update_mode": "scheduled_time",   // 单值字符串，不是数组
--   // 可选值：
--   //   scheduled_time —— 每天定时触发，使用 scheduled.time
--   //   interval_time  —— 按固定间隔触发，使用 scheduled.interval
--   //   device_trigger —— 设备接入时触发；具体设备取 ingest_source.device
--   //   manual         —— 仅手动触发，忽略其他字段
--   "device_trigger": {
--     "enabled": true
--     // "target" 只作为**运行时**缓存：读路径会用 ingest_source.device
--     // 回填它，存储形态以 device 列为准（不要在这里写死设备名）。
--   },
--   "scheduled": {
--     "enabled": false,
--     "time": null,        // 当 update_mode=scheduled_time 时非空，如 "02:30"
--     "interval": null     // 当 update_mode=interval_time 时非空，如 "12h"
--   }
-- }

-- import_rules JSON 结构示例（数组；空数组 = 该源不做任何导入期处理）
-- [
--   {
--     "name": "hyprland-wallpapers",        // 可选：只用于日志 / 排错
--     "match": {                            // 可选：缺省 = 命中该源的**所有**资产
--       "parent_dirs": ["walls", "hyprland/*"],  // 文件所在目录（相对 source_path），glob；
--                                                // 任一祖先目录命中即可（所以 "walls" 覆盖 walls/ 及其子目录）
--       "names": ["catppuccin-*"],               // 文件逻辑名（去尾缀），glob
--       "suffixes": [".png", "jpg"]              // 尾缀，带不带点都行；多段尾缀（.tar.gz）也能写
--     },
--     "set": {"city": "Shanghai", "is_favorite": 1},  // 可选：入库前改写 assets 列（AssetCreate 的列名）
--     "albums": ["Wallpapers"],                       // 可选：入库后加入相簿（按标题，不存在就建）
--     "tags": ["wallpaper", "source/hyprland"]        // 可选：入库后打标签（按 parent/child 路径，不存在就建）
--   }
-- ]
-- 多个规则按数组顺序依次应用：命中的规则全部生效，set 后者覆盖前者，
-- albums / tags 累加去重。语义实现见 service/importer/rules.py。

-- -----------------------------------------------------------------------------
-- 2. 资产主表
--    file_path 语义见文件头「路径语义」小节
--    软删除约定：
--      - is_deleted=1 表示逻辑删除，deleted_at 记录删除时间
--      - 唯一索引均带 WHERE is_deleted=0，允许同一 hash 在删除后重新导入
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS assets (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid             TEXT    NOT NULL UNIQUE,          -- 全局唯一标识，跨库同步用
    file_path        TEXT    NOT NULL,                 -- 相对路径，语义见文件头
    source_id        INTEGER NOT NULL DEFAULT 0,       -- 关联导入源；0 为特殊源，见 ingest_source

    -- 缩略图：base 为绝对主目录，spec 为相对 base 的子路径
    thumb_path        TEXT,                            -- 缩略图主目录，绝对路径
    thumb_small_path  TEXT,                            -- 相对 thumb_path
    thumb_medium_path TEXT,                            -- 相对 thumb_path
    thumb_large_path  TEXT,                            -- 相对 thumb_path

    original_name    TEXT    NOT NULL,                 -- 原始文件名（含扩展名）
    mime_type        TEXT    NOT NULL,                 -- MIME 类型，如 image/jpeg
    file_hash        TEXT    NOT NULL,                 -- 内容哈希，用于去重
    file_size        INTEGER NOT NULL DEFAULT 0,       -- 字节数
    width            INTEGER NOT NULL DEFAULT 0,       -- 图像宽度（像素）
    height           INTEGER NOT NULL DEFAULT 0,       -- 图像高度（像素）
    taken_at         TEXT,                             -- 拍摄时间，来自 EXIF；可空
    city             TEXT,                             -- 拍摄城市，来自 EXIF/地理信息；可空
    exif_json        TEXT,                             -- 完整 EXIF JSON 字符串
    is_favorite      INTEGER NOT NULL DEFAULT 0,       -- 0/1 布尔：收藏
    is_hidden        INTEGER NOT NULL DEFAULT 0,       -- 0/1 布尔：用户主动隐藏（不删，只是默认看不见）
    hidden_at        TEXT,                             -- 隐藏时间；is_hidden=0 时为 NULL
    is_deleted       INTEGER NOT NULL DEFAULT 0,       -- 0/1 布尔：软删除
    deleted_at       TEXT,                             -- 软删除时间；is_deleted=0 时为 NULL
    created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),

    CONSTRAINT chk_assets_favorite_bool CHECK (is_favorite IN (0,1)),
    CONSTRAINT chk_assets_hidden_bool   CHECK (is_hidden   IN (0,1)),
    CONSTRAINT chk_assets_deleted_bool  CHECK (is_deleted  IN (0,1)),
    FOREIGN KEY (source_id) REFERENCES ingest_source(id) ON DELETE RESTRICT
);

-- -----------------------------------------------------------------------------
-- 3. 相簿表
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS albums (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid           TEXT    NOT NULL UNIQUE,       -- 全局唯一标识
    title          TEXT    NOT NULL,              -- 相簿名称
    album_type     INTEGER NOT NULL DEFAULT 0,    -- 类型：0=普通，可扩展自定义
    cover_asset_id INTEGER,                       -- 封面资产；可空
    description    TEXT    NOT NULL DEFAULT '',   -- 相簿描述
    sort_order     INTEGER NOT NULL DEFAULT 0,    -- 排序权重，越小越靠前
    is_deleted     INTEGER NOT NULL DEFAULT 0,    -- 0/1 布尔：软删除
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    CONSTRAINT chk_albums_deleted_bool CHECK (is_deleted IN (0,1)),
    FOREIGN KEY (cover_asset_id) REFERENCES assets(id) ON DELETE SET NULL
);

-- -----------------------------------------------------------------------------
-- 4. 相簿-资产关联表（多对多）
--    asset_taken_at 冗余存储拍摄时间，避免列表排序时回表 assets
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS album_assets (
    album_id       INTEGER NOT NULL,               -- 所属相簿
    asset_id       INTEGER NOT NULL,               -- 关联资产
    asset_taken_at TEXT,                           -- 冗余：资产拍摄时间
    added_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),  -- 加入时间
    sort_order     INTEGER NOT NULL DEFAULT 0,     -- 相簿内手动排序
    PRIMARY KEY (album_id, asset_id),
    FOREIGN KEY (album_id) REFERENCES albums(id) ON DELETE CASCADE,
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 5. 垃圾箱清理状态表（单例，id 恒为 1）
--    语义：全库唯一的清理水位线，用于缓解系统时钟被篡改的破坏。
--      - last_observed_at       ：见过的最大挂钟时间，只增不减；
--                                 时钟回拨时以它作为"现在"的兜底
--      - last_cleanup_at        ：上次清理完成的挂钟时间（观察用）
--      - last_cleanup_deleted   ：上次清理物理删除的资产数（观察用）
--      - suspicious_clock_jumps ：检测到的可疑时钟跳变累计次数
--    单例约束由 CHECK (id = 1) 保证；行由下面的 INSERT OR IGNORE 初始化。
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trash_state (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    last_observed_at       TEXT    NOT NULL,
    last_cleanup_at        TEXT,
    last_cleanup_deleted   INTEGER NOT NULL DEFAULT 0,
    suspicious_clock_jumps INTEGER NOT NULL DEFAULT 0
);

-- 单例初始化，幂等
INSERT OR IGNORE INTO trash_state (id, last_observed_at)
VALUES (1, strftime('%Y-%m-%dT%H:%M:%f','now'));

-- -----------------------------------------------------------------------------
-- 6. 标签表（规范标签树）
--    语义：
--      - 每个标签拥有稳定的 uuid，资产绑定的是 uuid，而不是路径
--      - parent_id 为 NULL 表示根节点；树形结构由 parent_id 维护
--      - norm_name 为归一化名称（如 lower + unicode normalize），用于同层去重
--      - 「叶子」为动态状态（当前无子节点），不在此表内标记；
--         所有规范标签都可以绑定资产，不限于叶子
--      - 软删除约定：is_deleted=1 表示逻辑删除，deleted_at 记录删除时间
--      - 唯一约束：同一父节点下 norm_name 唯一（仅约束未删除行）
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tags (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid         TEXT    NOT NULL UNIQUE,           -- 全局唯一标识，资产绑定用
    parent_id    INTEGER REFERENCES tags(id) ON DELETE RESTRICT,  -- 父标签；NULL 为根
    name         TEXT    NOT NULL,                  -- 路径段名，如 "鹈鹕"
    norm_name TEXT NOT NULL,                        -- 归一化名，用于同层唯一
    display_name TEXT,                              -- 展示名，可空；为空时应用层回退到 name
    description  TEXT,                              -- 备注，可空
    sort_order   INTEGER NOT NULL DEFAULT 0,        -- 排序权重，越小越靠前
    is_deleted   INTEGER NOT NULL DEFAULT 0,        -- 0/1 布尔：软删除
    deleted_at   TEXT,                              -- 软删除时间；is_deleted=0 时为 NULL
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    CONSTRAINT chk_tags_deleted_bool CHECK (is_deleted IN (0,1))
);

-- -----------------------------------------------------------------------------
-- 7. 标签别名 / 软链接表
--    语义：
--      - 别名拥有自己的路径段名（如 "游戏A.link"），仅用于路径解析
--      - 解析路径命中别名时，跳到 target_tag_uuid 指向的规范标签
--      - 别名不参与资产绑定；asset_tags.tag_uuid 必须指向 tags.uuid
--      - 应用层需保证：
--          · 禁止别名循环（A → B → A）
--          · 别名最好直接指向规范标签，不要指向别名
--          · 别名不建议有子节点（若允许，需定义跳转后拼接路径的规则）
--      - 唯一约束：同一父标签下 norm_name 唯一
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tag_aliases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid            TEXT    NOT NULL UNIQUE,           -- 全局唯一标识
    parent_tag_id   INTEGER REFERENCES tags(id) ON DELETE CASCADE,  -- 挂载的父标签；NULL 表示根
    name            TEXT    NOT NULL,                  -- 路径段名，如 "游戏A.link"
    norm_name       TEXT    NOT NULL,                  -- 归一化名，用于同层唯一
    target_tag_uuid TEXT    NOT NULL,                  -- 指向的规范标签 uuid
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    FOREIGN KEY (target_tag_uuid) REFERENCES tags(uuid) ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 8. 资产-标签关联表（多对多）
--    语义：
--      - 资产绑定的 tag_uuid 必须指向 tags.uuid（规范标签），不能写别名
--      - 一个资产可绑定多个标签；一个标签可被多个资产绑定
--      - 删除资产 / 删除标签时，关联行级联清除
--      - 路径解析（含别名跳转）由应用层完成后，再写入规范 tag_uuid
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id   INTEGER NOT NULL,               -- 关联资产
    tag_uuid   TEXT    NOT NULL,               -- 关联规范标签 uuid（tags.uuid）
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),  -- 绑定时间
    PRIMARY KEY (asset_id, tag_uuid),
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_uuid) REFERENCES tags(uuid) ON DELETE CASCADE
);

-- -----------------------------------------------------------------------------
-- 9. 资产候选缓存表**不在这里**：它是派生数据（处理完即可清理），住独立的
--    缓存库 ``cache_schema.sql``，删掉只丢进度。主库只放用户数据。
-- -----------------------------------------------------------------------------

-- -----------------------------------------------------------------------------
-- 10. schema 元数据表
--     版本号本身落在 ``PRAGMA user_version``（和建表/迁移同事务、原子）；
--     这两张表是给人和排查用的"账面记录"，由
--     ``connector.record_schema_metadata`` 在**建库**或**真的迁移过**之后写，
--     重放幂等的建表脚本时不写（否则"刚刚升级过"会被每次启动冲掉）。
--
--     ``schema_meta`` 的键（全部 TEXT 值）：
--       - schema_version      ：与 ``PRAGMA user_version`` 一致，方便直接用 SQL 查
--       - created_at          ：这个库第一次建成的时间（UTC ISO-8601）
--       - schema_updated_at   ：最近一次 schema 变更（建库 / 迁移）的时间
--       - app_version         ：最近一次建库 / 迁移它的**程序**版本（排查用：
--                               「这个库被哪个版本的程序动过」）
--     ``schema_migrations``：每一次升级一行，回答"v几搬到v几、谁搬的、什么时候"。
--       ``script`` 是迁移脚本文件名（``migrations`` 目录下的 ``.py``）。
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_meta (
    key        TEXT PRIMARY KEY,               -- 元数据键，见上方键表
    value      TEXT NOT NULL,                  -- 值（版本号 / 版本串 / ISO-8601 时间）
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))  -- 这一行最后被写的时间
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    from_version INTEGER NOT NULL,             -- 升级前的 schema 版本
    to_version   INTEGER NOT NULL,             -- 升级后的 schema 版本
    script       TEXT    NOT NULL,             -- 执行的迁移脚本文件名
    app_version  TEXT    NOT NULL,             -- 执行升级的程序版本
    applied_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))  -- 升级时间
);

-- =============================================================================
-- 索引 —— 覆盖所有常用查询与排序，确保大数据量下的性能
-- =============================================================================

-- ── 排序契约支撑索引 ────────────────────────────────────────────
-- 排序契约 `repositories/utils/asset_order.py :: ASSET_ORDER_SQL` 是两段式：
--   active : (taken_at IS NULL), taken_at DESC, id DESC
--   deleted: (deleted_at IS NULL), deleted_at DESC, id DESC
-- 单列索引撑不起 “DESC + 复合 tie-break”，必须复合 + DESC 方向。
--
-- SQLite 中 NULL 视为最小值：列 DESC 索引里 NULL 天然聚在末尾，
-- 与 `IS NULL` 排在最后一位的语义完全一致，故无需为 NULL 段单独建索引。

-- 活跃段：覆盖 list_asset_ids_by_scope('active') / list_assets 的 ORDER BY
-- 以及 get_asset_neighbours_by_scope('active') 的 prev/next/index/total 全部查询
CREATE INDEX IF NOT EXISTS idx_assets_active_taken_id
    ON assets(taken_at DESC, id DESC)
    WHERE is_deleted = 0;

-- Trash 段：同上，键换成 deleted_at
CREATE INDEX IF NOT EXISTS idx_assets_deleted_deleted_at_id
    ON assets(deleted_at DESC, id DESC)
    WHERE is_deleted = 1;

-- 同一源内活跃资产路径唯一，防止重复导入同一文件
CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_source_file_path_active
    ON assets(source_id, file_path) WHERE is_deleted = 0;

-- 按导入源查询资产
CREATE INDEX IF NOT EXISTS idx_assets_source_id ON assets(source_id);

-- 收藏过滤（partial：只索引收藏项，体积更小）
CREATE INDEX IF NOT EXISTS idx_assets_favorite
    ON assets(is_favorite) WHERE is_favorite = 1;

-- 已删除过滤（partial）
CREATE INDEX IF NOT EXISTS idx_assets_deleted
    ON assets(is_deleted) WHERE is_deleted = 1;

-- 用户主动隐藏过滤（partial：只索引被隐藏的项，体积更小）。
-- 注意：默认可见查询（is_deleted = 0 AND is_hidden = 0）仍然走
-- idx_assets_active_taken_id —— 它只要求 is_deleted = 0，是更弱的条件，
-- SQLite 可以继续用它，is_hidden 只是一次列检查。

-- 缩略图待生成任务扫描：按 modified_at 排序，只命中缺缩略图的活跃资产
CREATE INDEX IF NOT EXISTS idx_assets_thumb_pending
    ON assets(modified_at)
    WHERE is_deleted = 0
      AND (thumb_path        IS NULL
        OR thumb_small_path  IS NULL
        OR thumb_medium_path IS NULL
        OR thumb_large_path  IS NULL);

-- 相簿封面反查（删除资产时置 NULL 用）
CREATE INDEX IF NOT EXISTS idx_albums_cover_asset_id ON albums(cover_asset_id);

-- 相簿 UUID 快速查找：uuid 已有 UNIQUE 约束，SQLite 会自动建索引，无需显式创建

-- 专辑内资产反查（按资产找相簿）
CREATE INDEX IF NOT EXISTS idx_album_assets_asset ON album_assets(asset_id);

-- 相簿资产查询的各种排序
CREATE INDEX IF NOT EXISTS idx_album_assets_added ON album_assets(album_id, added_at);
CREATE INDEX IF NOT EXISTS idx_album_assets_sort  ON album_assets(album_id, sort_order, asset_id);
CREATE INDEX IF NOT EXISTS idx_album_assets_taken ON album_assets(album_id, asset_taken_at);

-- ingest_source 常用查询
CREATE INDEX IF NOT EXISTS idx_ingest_source_title       ON ingest_source(title);
CREATE INDEX IF NOT EXISTS idx_ingest_source_source_path ON ingest_source(source_path);
CREATE INDEX IF NOT EXISTS idx_ingest_source_deleted
    ON ingest_source(deleted_at DESC, id DESC)
    WHERE is_deleted = 1;

-- tags：
--   同层唯一约束（仅约束未删除行）；SQLite 中 NULL 在 UNIQUE 里互不冲突，
--   用 COALESCE(parent_id, 0) 让根节点（parent_id IS NULL）也参与唯一性
--   （id 从 1 起自增，0 可安全作为哨兵）
CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_parent_norm_uq
    ON tags(COALESCE(parent_id, 0), norm_name)
    WHERE is_deleted = 0;

--   按父节点枚举子节点（树遍历主路径）
CREATE INDEX IF NOT EXISTS idx_tags_parent ON tags(parent_id);

--   按 uuid 反查（uuid 已有 UNIQUE 约束，SQLite 会自动建索引，无需显式创建）

--   软删除过滤
CREATE INDEX IF NOT EXISTS idx_tags_deleted
    ON tags(deleted_at DESC, id DESC)
    WHERE is_deleted = 1;

-- tag_aliases：
--   同层唯一约束（同上，用 COALESCE 兜底 NULL）
CREATE UNIQUE INDEX IF NOT EXISTS idx_tag_aliases_parent_norm_uq
    ON tag_aliases(COALESCE(parent_tag_id, 0), norm_name);

--   按父标签枚举别名
CREATE INDEX IF NOT EXISTS idx_tag_aliases_parent ON tag_aliases(parent_tag_id);

--   按目标规范标签反查（标签合并 / 目标更新时使用）
CREATE INDEX IF NOT EXISTS idx_tag_aliases_target ON tag_aliases(target_tag_uuid);

-- asset_tags：
--   按资产查标签（PRIMARY KEY (asset_id, tag_uuid) 已覆盖）
--   按标签查资产（反向查询，加索引）
CREATE INDEX IF NOT EXISTS idx_asset_tags_tag
    ON asset_tags(tag_uuid, asset_id);

-- 候选缓存的索引在缓存库自己的建表脚本里（``cache_schema.sql``）。

-- =============================================================================
-- modified_at 自动更新触发器
--   仅当应用层未显式修改 modified_at（NEW == OLD）时，才由触发器刷新为当前时间
--   注意：recursive_triggers 默认关闭；应用层若开启需自行评估递归风险
-- =============================================================================

CREATE TRIGGER IF NOT EXISTS trg_ingest_source_modified_at
AFTER UPDATE ON ingest_source FOR EACH ROW
WHEN NEW.modified_at = OLD.modified_at
BEGIN
    UPDATE ingest_source SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now')
    WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS trg_assets_modified_at
AFTER UPDATE ON assets FOR EACH ROW
WHEN NEW.modified_at = OLD.modified_at
BEGIN
    UPDATE assets SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now')
    WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS trg_albums_modified_at
AFTER UPDATE ON albums FOR EACH ROW
WHEN NEW.modified_at = OLD.modified_at
BEGIN
    UPDATE albums SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now')
    WHERE id = NEW.id;
END;

--
CREATE TRIGGER IF NOT EXISTS trg_tags_modified_at
AFTER UPDATE ON tags FOR EACH ROW
WHEN NEW.modified_at = OLD.modified_at
BEGIN
    UPDATE tags SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now')
    WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS trg_tag_aliases_modified_at
AFTER UPDATE ON tag_aliases FOR EACH ROW
WHEN NEW.modified_at = OLD.modified_at
BEGIN
    UPDATE tag_aliases SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now')
    WHERE id = NEW.id;
END;
