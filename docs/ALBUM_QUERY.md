# 相册统一为「集合定义」：内置虚拟相册 · 用户查询型相册 · 物理相册

> 状态：设计已定稿，尚未实现。本文是后续实现的唯一口径来源。
> 相关文档：`docs/TAG_STRUCTURE.md`（标签模型与子树语义）、
> `docs/REFACTOR_NOTES.md`（清理判据：零调用点 / 零第二实现 / 一个概念一个实现）。

一句话：**「相册」和「虚拟相册」不再是两个概念**。所有相册都是「一个集合定义」，
区别只剩一条 —— 成员是**用户写出来的**（`album_assets`）还是**由规则算出来的**（谓词）。
由此，物理相册的成员关系也只是谓词的一段，搜索是同一个谓词的即时求值，
「把常用搜索存成虚拟相册」是两者的自然交集。

---

## 1. 要解决的问题

| 现状 | 位置 | 问题 |
| --- | --- | --- |
| 内置虚拟相册 = 5 个硬编码哨兵 uuid + `_VIRTUAL` 常量表 | `service/view/service.py:176` | 用户不能建自己的虚拟相册 |
| 规则只有 4 种隐藏原因 | `common/enums/visibility.py:37` | 表达力封死，字段过滤无从下手 |
| 虚拟相册 / 物理相册两族并行方法各 4 个 | `repositories/view.py:152/165/178/651` vs `:470/498/314/340/668` | 加任何读能力都要写两遍 |
| scope 名 → 排序键散落两处 dict | `view.py:87` `_SCOPE_KEY_COL`、`asset_order.py:38` | 排序键是 spec 的属性，不该按名字索引 |
| `deleted` 走极性翻转，其余走切片 | `view.py:119` `_scope_where` | 同一件事两种机制（`deleted_where` 全仓只有一个调用点） |
| 「隐藏」是 `assets.is_hidden` 列 | `schema.sql:202` | 与「重复」用的成员标签机制不统一 |
| 没有资产搜索 | 只有标签建议 `repositories/tag.py:165` | 搜索和相册是两套语义 |

已经被验证过的接缝（本设计只复用，不新造）：

* `AssetVisibility`（`dto/visibility.py:58`）= 规则的**数据形态**，SQL 单点在
  `repositories/utils/visibility.py`；
* `_neighbours`（`view.py:689`）已经把 `from_clause / where_clause / params /
  id_col / uuid_col / key_col` 参数化 —— 「两族合成一条实现」这条路走通过；
* `member_tag_uuids`（`dto/visibility.py:85`）= 「成员切片」，duplicate 视图就是它；
* 虚拟根 `MANUAL_SOURCE_ID = 0`（`schema.sql:104-111`）= 「焊死在 db 的一行」的先例；
* 标签子树递归 CTE（`repositories/tag.py:214`，深度上限 64）+ `include_descendants`
  （`docs/TAG_STRUCTURE.md §2.2`）。

---

## 2. 目标模型

### 2.1 一张表装全部相册

```
albums
  uuid / title / description / cover_asset_id / sort_order / is_deleted   ← 全部相册共用
  album_type   INTEGER NOT NULL DEFAULT 0      ← 唯一的判别位
  query_spec   TEXT NOT NULL DEFAULT ''        ← 仅 album_type = 1 有内容
album_assets                                     ← 仅 album_type = 0 有内容
```

| album_type | 名字 | 成员来源 | 用户可选 | 成员可写 | 可改名/排序 | 可删 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | 普通（原「物理相册」） | `album_assets` | ✅ | ✅ | ✅ | ✅ |
| 1 | 查询型 | `query_spec` | ✅ | ❌ | ✅ | ✅ |
| 2 | 内置 `All`（`…0001`） | 预置 spec | ❌ | ❌ | ✅ | ❌ |
| 3 | 内置 `Trash`（`…0002`） | 预置 spec | ❌ | ❌ | ✅ | ❌ |
| 4 | 内置 `Offline`（`…0003`） | 预置 spec | ❌ | ❌ | ✅ | ❌ |
| 5 | 内置 `Hidden`（`…0004`） | 预置 spec | ❌ | ❌ | ✅ | ❌ |
| 6 | 内置 `Duplicates`（`…0005`） | 预置 spec | ❌ | ❌ | ✅ | ❌ |

编号与 `common/constants/albums.py` 的哨兵 uuid 尾号对齐，便于对照。
`--album-type` 的取值从 `minimum=0`（`cli/commands/album.py:214`）改成**白名单** `{0, 1}`。

**内置相册的规则留在代码里，db 行只承载展示面。** 即 `_VIRTUAL` 仍然是规则的唯一来源，
`albums` 里的种子行存 title / description / sort_order / cover —— 因此「内置规则不可编辑」
是结构保证的，不需要额外的守卫去拦（表里根本没有那个字段值）。

**身份判定继续走 uuid 常量。** `is_system_album` / `is_trash_album`（`view.py:388`）
保持纯内存判定（比 `VIRTUAL_ALBUM_UUIDS` 常量，**不查库**）：`ensure_mutable_album`
（`service/shared.py`）在写路径上靠它，顺序「先回收站 → 再系统 → 最后存在性」也是
刻意固定的。焊行**不把判定搬进库**。

### 2.2 成员来源：一个谓词的组成

读路径统一成「集合定义 → SQL 谓词」，段按固定顺序拼（参数顺序 = `?` 出现顺序，
这是 `utils/visibility.py` 头部写明的唯一需要小心的地方）：

| 段 | 内容 | 来源 |
| --- | --- | --- |
| 0 | 切片（`only`：只看因这些原因隐藏的） | `AssetVisibility.only` |
| 0.5 | 成员切片（`member_tag_uuids` / **`member_album_ids`**） | 视图 spec / 物理相册 |
| 1 | 资产软删 | 极性（见 §5.4） |
| 2 | 源软删 | `AssetVisibility.allow` |
| 3 | 用户隐藏 → **隐藏标签闭包**（见 §4） | 常量 + 递归 CTE |
| 4 | 源此刻离线 | 运行时快照（`offline_sources`） |
| 5 | 标签过滤（`any_of` / `all_of` / `none_of`） | `query_spec` |
| 6 | 字段过滤 | `query_spec` |

物理相册 = 段 0.5 的 `member_album_ids`：

```sql
-- 与 member_tag_uuids 的形状完全对称
assets.id IN (SELECT aa.asset_id FROM album_assets aa WHERE aa.album_id = ?)
```

于是三类相册的读路径只有**一个**分派点，`*_by_scope` 与 `*_by_album` 两族并行方法
（4 对）收敛成一族；`get_neighbours` 继续复用已经参数化的 `_neighbours`。

**写路径不统一**（这是唯一的硬边界）。成员表是用户维护的状态，查询谓词是派生的：

| | `album_type = 0` | `album_type ≥ 1` |
| --- | --- | --- |
| 成员真值由谁决定 | 写操作 | 资产自己的字段 / 标签 |
| `album_assets.added_at` | 有（封面兜底按它倒序） | 无 |
| `album_assets.sort_order`（相册内手动排序） | 有 | 无 |
| 反向查「这张图在哪些相册」（`list_album_uuids_for_asset`） | 有 | 无 |
| 空集合有意义吗 | 有（用户的空相册） | 无（只是「当前没命中」） |

`ensure_mutable_album` 改为按 `album_type == 0` 拦，而不是按「uuid 在不在常量表里」——
**这一步是必须的**：用户查询型相册的 `get_scope` 返回 `None`，不改就会被判成「可写物理相册」，
于是「移入相册」会往 `album_assets` 写、列表却按 query 算 → **加进去了但看不见**。

### 2.3 排序键进 spec

`view.py:87` 的 `_SCOPE_KEY_COL` 和 `asset_order.py:38` 的 `ASSET_ORDER_SQL` 现在都
**按 scope 名字**索引排序键。统一后排序键是集合定义的属性：

| 集合 | 排序键 |
| --- | --- |
| 普通相册 / All / Offline / Hidden / Duplicates / 查询型 | `taken_at DESC, id DESC` |
| Trash | `deleted_at DESC, id DESC` |

两个 dict 随之退役（`order_by(spec)` 取代 `order_by(scope)`）。

**封面兜底是刻意的例外，不要卷进网格排序**：`_cover_uuid_expr`（`view.py:208`）与
`get_newest_member_asset`（`view.py:340`）按 `album_assets.added_at DESC` 取，
`view.py:14-15` 的头部契约明写了这一点。查询型相册没有 `added_at`，它的封面取
「排序首项」（与 `Offline` / `Hidden` 今天的行为一致）。

---

## 3. `query_spec` 的 JSON 形状

```json
{
  "version": 1,
  "tags": {
    "any_of": [{"uuid": "…", "descendants": true}],
    "all_of": [{"uuid": "…", "descendants": true}],
    "none_of": [{"uuid": "…", "descendants": false}]
  },
  "fields": [
    {"field": "mime_type",  "op": "prefix",  "value": "image/"},
    {"field": "taken_at",   "op": "between", "value": ["2024-01-01", "2024-12-31"]},
    {"field": "is_favorite","op": "eq",      "value": true},
    {"field": "parent_dir", "op": "glob",    "value": "旅行/**"},
    {"field": "suffix",     "op": "in",      "value": [".jpg", ".png"]}
  ]
}
```

约定：

* **组间 AND，组内按 `op` 语义**（`any_of` = OR、`all_of` = AND、`none_of` = NOT ANY）。
  这与 `rule_match.RuleMatchSpec`（`service/rule_match.py:161`）「组间 AND、组内 OR」同构。
* **标签用 uuid 引用，不用路径。** uuid 是标签的身份（`TAG_STRUCTURE.md §1.1`），
  改名 / 移动不会破规则；`__system__/duplicate` 这类按路径查的做法（`service.py:273`）
  正是要摆脱的负担。
* `descendants` 默认 `true`（`TAG_STRUCTURE.md §2.2`：筛标签 = 筛子树）。
* **字段词表与 `rule_match.py` 合流**：路径三组（`parent_dir` / `name` / `suffix`）
  直接复用 `AssetAddress` 的 glob 原语（`service/rule_match.py:52,143,161`），
  新增的 `mime_type` / `taken_at` / `city` / `file_size` / `width` / `height` /
  `is_favorite` / `source_id` 是**列比较算子**（`eq` / `in` / `between` / `prefix` / `glob`）。
  同一张图在导入规则、去重规则、相册过滤器三处必须得出同一结论 —— 词表只有一份。
* `version` 用于将来扩形状时的迁移；读到不认识的 `version` 视为**空集**（fail-closed，
  不要退化成「什么都给看」）。

---

## 4. 隐藏：从字段变成总根下的特殊标签

### 4.1 标签位置与身份

| 标签 | 路径 | 位置 |
| --- | --- | --- |
| 隐藏 | `hidden`（display_name `隐藏`） | **总根**（`parent_id IS NULL`） |
| 系统根 | `__system__`（display_name `系统`） | 总根 |
| 重复 | `__system__/duplicate`（display_name `重复`） | 系统根下 |
| 保留 | `__system__/keep`（display_name `保留`） | 系统根下 |

四者都有**固定哨兵 uuid**（写进 `common/constants/`），并**焊死在 db**：新建库由 schema
脚本插入种子行（照 `MANUAL_SOURCE_ID = 0` 的样子，`schema.sql:104-111`），老库由迁移补齐。

⚠️ 根层唯一约束 `idx_tags_parent_norm_uq ON tags(COALESCE(parent_id, 0), norm_name)
WHERE is_deleted = 0`（`schema.sql:456`）：`hidden` 这个根层名字会被**永久占用**，
用户不能再建同名根标签。这是可接受的代价，但要知道。

焊死 + 按 uuid 判定的附带收益：**改名不再破坏系统识别**。今天 `_duplicate_tag_uuids`
（`service.py:273`）是**按路径**查（`find_by_name(None, SYSTEM_TAG_ROOT)` → `find_by_name(parent, DUPLICATE_TAG_NAME)`），
用户改一下 display_name 或挪一下父节点就断了；改成 uuid 之后就不存在这个问题。

### 4.2 隐藏集合的解析规则（`hidden_tag_set`）

```
seed   = { HIDDEN_TAG_UUID }
S0     = seed ∪ descendants(seed)                          -- tags.parent_id 递归
A      = tag_aliases 里 parent_tag_id ∈ S0 的别名          -- 挂在隐藏子树下的软链
S1     = targets(A) ∪ descendants(targets(A))              -- 软链指向的标签 + 它的全部子标签
hidden = S0 ∪ S1
```

* **别名只展开一跳**：应用层本就要求「别名直接指向规范标签，不要指向别名」
  （`schema.sql:302`、`docs/TAG_STRUCTURE.md §1.3`），且别名**不能承载绑定**
  （`asset_tags.tag_uuid` 必须指向 `tags.uuid`）—— 所以「指向隐藏标签的别名」
  自动被 `S0` 覆盖，真正需要展开的只有「挂在隐藏子树**下**、指向别处的别名」。
* **递归不过滤 `is_deleted`**：隐藏是绑定事实，不是树上的展示。子树里某个标签被软删，
  它上面的绑定仍然算隐藏（恢复后立即一致）。
* 深度上限 64（与 `repositories/tag.py:214` 的现成 CTE 同口径），防数据成环。

### 4.3 SQL

一个 CTE 同时服务两处：段 3 的否定（默认可见）与段 0 的正向切片（「被隐藏」库视图）。

```sql
WITH RECURSIVE
  s0(uuid, depth) AS (
      SELECT ?, 0
      UNION ALL
      SELECT t.uuid, s0.depth + 1
        FROM tags t JOIN tags p ON t.parent_id = p.id
        JOIN s0 ON s0.uuid = p.uuid
       WHERE s0.depth < 64
  ),
  s1(uuid, depth) AS (
      SELECT ta.target_tag_uuid, 0
        FROM tag_aliases ta
        JOIN tags p ON p.id = ta.parent_tag_id
        JOIN s0 ON s0.uuid = p.uuid
      UNION ALL
      SELECT c.uuid, s1.depth + 1
        FROM tags c JOIN tags p ON c.parent_id = p.id
        JOIN s1 ON s1.uuid = p.uuid
       WHERE s1.depth < 64
  ),
  hidden(uuid) AS (SELECT uuid FROM s0 UNION SELECT uuid FROM s1)
```

* 段 3（默认可见）用否定形式：`{p}id NOT IN (SELECT at.asset_id FROM asset_tags at
  WHERE at.tag_uuid IN (SELECT uuid FROM hidden))`。种子是**常量**，所以
  **不需要任何注入** —— `visible_where` 的 14 个调用点（含 `thumbnail.py:248,342`
  这些不经过 `ViewService` 的）零改动，默认继续 **fail-closed**。
* 段 0（`Hidden` 库视图）用同一集合的正向 `IN`。
* **NULL 安全性**：`asset_tags.asset_id` 是 `NOT NULL`（`schema.sql:330`）、
  `target_tag_uuid` 是 `NOT NULL` → `NOT IN` 没有三值逻辑陷阱。
* **空集语义**：种子标签不存在（未迁移的老库）→ 子查询空集 →
  `NOT IN (空)` 恒真 → **没人被隐藏**，与今天 `is_hidden = 0` 的默认完全一致。
* 两次递归都在**顶层 FROM**里引用自身（SQLite 要求递归表在顶层 FROM 恰好出现一次，
  不能嵌在子查询里）—— 所以写的是 `JOIN tags p ON … JOIN s0 ON s0.uuid = p.uuid`，
  不是 `t.parent_id = (SELECT id FROM tags WHERE uuid = s0.uuid)`。
* 命中索引：`idx_asset_tags_tag(tag_uuid, asset_id)`（`schema.sql:484`）+ `idx_tags_parent`（`:461`）。
* **必须实测**：2 万行的 `EXPLAIN QUERY PLAN`。子查询无外部引用，SQLite 应能每查询
  物化一次；若实测不行，退路是把 `hidden(uuid)` 落成一张由触发器维护的闭包表
  （schema 里已有 `trg_*_modified_at` 的触发器先例，`:495+`），谓词不变。

### 4.4 `HiddenReason.USER_HIDDEN` 退役

`user_hidden` 离开 `HiddenReason`（`common/enums/visibility.py:37`）—— 那一族的语义是
「为什么被隐藏」（列 / 源 / 运行时），而隐藏标签是**成员**，与 duplicate 同族。连带：

| 位置 | 改法 |
| --- | --- |
| `utils/visibility.py:94` `_user_hidden_clause` | 换成 §4.3 的闭包谓词 |
| `utils/visibility.py:133` `_only_clause` 的 `USER_HIDDEN` 分支 | 删（改为成员切片） |
| `dto/visibility.py:220` `HIDDEN_VIEW` | `AssetVisibility(member_tag_uuids=…)`，与 duplicate 同机制 |
| `dto/visibility.py:248` `visibility_for(hidden=True)` | 同上（member 切片） |
| `repositories/asset.py:193,216` `set_hidden` / `set_hidden_by_uuids` | 改 INSERT / DELETE `asset_tags`；「真的变了」的集合先 SELECT 现绑定再写 |
| `repositories/view.py:622` `classify_by_uuids` 的 lifecycle 口径 | 不再需要放行 `USER_HIDDEN` |
| `dto/album/query.py:110` `is_hidden` 字段、`web/static/js/views/detail.js:31` | 删，或改成「是否挂着隐藏标签」 |
| `service/asset/command/ops.py:249` `set_hidden` | 签名不变，内部 ensure 标签行 |

隐藏时间戳用 `asset_tags.created_at`（`schema.sql:332`），不需要新列。

### 4.5 系统标签保护

守卫放在 `TagService`，错误类型仿 `SourceVirtualRoot`（`service/source/errors.py:78`）：

* **禁止硬删**（`ON DELETE CASCADE` 会清掉绑定 → 被隐藏的资产全部重现），
  也禁止软删（隐藏标签被软删后绑定仍在，但语义会变模糊）；
* **禁止移动**（`move` 拒绝）—— 移出总根会让「总根下的隐藏」这个约定失效；
* **允许改名**（身份按 uuid，改名纯展示；见 §4.1 的附带收益）。

保护范围 = 4 个哨兵 uuid：`hidden`、`__system__`、`__system__/duplicate`、`__system__/keep`
（用户答：「只保护那个特殊根，还有那个用于标记重复的标签，那个根和必要的子保护」）。

---

## 5. 迁移（并入 `v1_to_v2.py`）

本节设计的这四件事与去重 / 查询 / 组那边的结构变更**同属一轮**，而 v1 是眼下
唯一落到过磁盘的版本（用户库含云端那份全停在 v1），所以不单独占一个版本号：
它们一起放进 `infrastructure/database/migrations/v1_to_v2.py`，
`SCHEMA_VERSION` 从 1 直接到 2（`infrastructure/database/connector.py`）。
同一步、同一个事务：

1. **种子行**：`tags` 插 4 行（`hidden` 在总根、`__system__` 在总根、`duplicate` / `keep`
   在 `__system__` 下），uuid = 哨兵常量，`name` 用 ASCII、`display_name` 用中文。
   老库若已存在同路径标签（去重服务按路径自建过）→ **沿用该行并改写 uuid**：
   同一事务里 `UPDATE tags SET uuid = <常量> WHERE id = …` **并** `UPDATE asset_tags
   SET tag_uuid = <常量> WHERE tag_uuid = <旧>`（`asset_tags.tag_uuid` 的外键没有
   `ON UPDATE CASCADE`，`schema.sql:335`，所以必须手动改绑定，且迁移期间关闭外键检查）。
2. **隐藏数据搬家**：`INSERT INTO asset_tags(asset_id, tag_uuid, created_at)
   SELECT id, <HIDDEN_TAG_UUID>, COALESCE(hidden_at, modified_at) FROM assets
   WHERE is_hidden = 1;` → 删 `is_hidden` / `hidden_at`。
   ⚠️ **必须整表重建**（不是 `DROP COLUMN`）：这两列被表级
   `CHECK (is_hidden IN (0,1))` 引用着，SQLite 拒绝 `DROP COLUMN`。重建期间外键
   由连接器关着，跑完 `PRAGMA foreign_key_check` 验收；重建后要把 `assets` 的
   8 个索引 + `trg_assets_modified_at` 原样补回，并把 `AUTOINCREMENT` 计数带过去
   （`id` 原样搬，`sqlite_sequence` 随 RENAME 走）。
3. **albums**：插入 5 行内置相册种子行（uuid = `VIRTUAL_ALBUM_*_UUID`，`album_type`
   2..6）；既有行保持 `album_type = 0`。`query_spec` 那一列**还没落库**（查询型相册
   是期 2，见 `common/constants/albums.py` 里 `ALBUM_TYPE_QUERY` 的注），所以这一步
   只加种子行。
4. **新增索引**：`asset_tags` 上现有 `idx_asset_tags_tag` 已够；`albums` 上按
   `album_type` 建 partial index（`WHERE album_type >= 1`，相册列表要按来源分类）。
5. 迁移后盖 `PRAGMA user_version = 2` + `schema_meta`（由 connector 统一做，不要脚本自己做）。

`scripts/rebuild_test_dir_db.py` 会按 `SCHEMA_VERSION` 盖版本章，需要跟着验一遍。

---

## 6. 读 / 写路径的分派（实现清单）

| 位置 | 改法 |
| --- | --- |
| `service/view/service.py:322` `_spec` | 从「常量表命中？」扩成「内置常量 / 落库行」两个来源，返回同一种集合定义 |
| `service/view/service.py:366` `list_album_uuids` | 不再「常量 + 表行」两段拼；改为按 `album_type` 从 `albums` 读 |
| `repositories/view.py:152/165/178/651` 与 `:470/498/314/340/668` | 两族合成一族（按 §2.2 的谓词），排序走 `order_by(spec)` |
| `repositories/view.py:119` `_scope_where` | 删掉极性翻转分支；Trash 改写成 `AssetVisibility(allow={SOURCE_DELETED}, only={DELETED})`（与今天语义**逐字等价**） |
| `utils/visibility.py:280` `deleted_where` | 随之退役（全仓唯一调用点就是上面那个分支） |
| `service/shared.py` `ensure_mutable_album` | 按 `album_type == 0` 拦 |
| `service/album` / `repositories/album.py` | `query_spec` 的读写 + `album_type` 白名单校验 |
| `cli/commands/album.py:187` `--album-type` | `minimum=0` → 白名单 `{0,1}` |
| `ui/presenter/source_form.py:315` 等「哪些相册可加入」 | 判定从 `list_virtual_album_uuids()` 改成 `album_type == 0` |

---

## 7. 搜索

搜索 = 同一个集合定义的**即时求值**（不落库）：

```
搜索(spec) → 同一个谓词编译器 → 同一个 ORDER BY 契约 → 同一套分页 / 邻居定位
```

**必须同源的三样**：可见性口径、排序契约、`get_asset_neighbours` 的集合。
否则就会出现仓库里反复警告的那种错位 ——「搜出来的能点开，点开后翻下一张却翻到别处」
（`view.py` 头部契约、`service/view/service.py:509-514`）。

「保存搜索为相册」= 把同一个 spec 写进 `albums.query_spec` 并把 `album_type` 设为 1 ——
不新增任何机制。

### 7.1 文本 DSL（已落地；完整规范见 `docs/SEARCH_SYNTAX.md`）

规范的**存储**形态是 §3 的 JSON（期 2 落库），**编辑**形态是搜索框里那一行字
（`dto/query_expr.py`）。**完整语法、键表、语义与偏差都在 `docs/SEARCH_SYNTAX.md`**，
这里只列要点：

```
(tag:风景 OR tag:夜景) -tag:人物 hidden:true sort:-created sort:file
tag.uuid:f1e2  album:旅行 file:/^IMG_\d+/ mime:video/ subtitle  ext:png
favorite:>=4 deleted:false untagged:true  uuid:a1b2c3  京都
```

* **布尔**：`()` > `NOT` / `-` > `AND`（空格）> `OR`；关键字不分大小写；
* **`: ` vs `=`**：`: ` 集合语义（标签子树 / MIME 前缀 / 文本前缀），`=` 精确（节点自身 / 精确值）；
* **标签**：值含 `/` 是路径（`/` 根锚定、否则后缀路径），不含 `/` 是名称模式
  （actual ∪ display ∪ 别名入口）；`*/name` 只比 actual；`tag.uuid:` uuid 前缀；
* **隐藏**：唯一糖 `hidden:true`（放行 + 正向条件）；`hidden:false` / `-hidden:true` 报错；
* **排序**：`sort:[-]field[:dir]` 成链（白名单在 `dto/asset_set.py::SORT_FIELDS`）；
* **分页**：`cursor`（默认，稳定排序）/ `offset`（`sort:random` 强制）；
* **旧写法仍然合法**（Web 搜索栏与已存表达式还在用）：`in:<相册 uuid>`（集合口径）、
  `order:<键>`（默认排序键）、`name:` `city:` `fav:` `after:` `before:`
  `include-hidden:true` 与裸词（全文：文件名 / 路径 / 城市 / 标签名）；
* 不认识的 `key:` 前缀当**裸词**（不对用户的输入发火）；
* 表达式非法（语法 / 未闭合引号与正则 / `hidden:false` / `sort:` 字段不认识 …）→
  `ValueError`（→ 400）；
* TODO 未做：`tag:*/a/b` 这类"通配段名"只支持首段 `*`（= 只比 actual_name）。

### 7.2 排序（已落地）

排序键带方向，方向写在名字里：`taken_at_asc`（最旧在前，**页面默认**）/
`taken_at_desc` / `deleted_at_desc`（回收站的集合口径）/ `id_asc` / `id_desc`
（`assets.id`，只用于排序、不暴露给接口）。

* `AssetSet.order_key` 是默认档；`sort:` 语法（`docs/SEARCH_SYNTAX.md` §6）给出
  **排序链**（`SortSpec`），覆盖默认档。两档都在 `AssetSet.terms` 归一成同一条
  `SortTerm` 链 —— ORDER BY / cursor / 邻居 seek 读同一份（`repositories/utils/asset_order.py`）；
* **NULL 永远排最后**；链尾自动补 `assets.id` 作 tie-break（方向跟最后一格一致，
  保持历史契约 `taken_at DESC, id DESC`）；
* **邻居定位跟着方向走**（`seek_predicate` 把"行在排序空间里的位置"参数化：
  方向 / NULL / 多级链都由参数决定）—— 升序的集合里「上一张」是更旧的那张；
* **分页**：`cursor`（默认，稳定排序）或 `offset`（`sort:random` 强制）——
  `POST /api/query/assets` 收 `cursor`、回 `pagination` / `next_cursor`；
* 详情页翻页走**同一个表达式**：`GET /api/assets/{uuid}?expr=<那一行>` →
  `navigation` 按这个集合算（搜索结果的第 3 张点开是「3 / 12」）。

### 7.3 Web 端（已落地）

* 搜索栏两种模式（栏首那颗按钮切）：**simple** = 在当前视图里搜（词接在相册口径
  后面，一次 update）；**command** = 直接编辑那一整行，**改了就不再属于任何相册**
  （`currentAlbum = null`，"Query" 视图）；
* 排序 `<select>`：时间 ↑ / 时间 ↓ / ID ↑ / ID ↓ —— 写进那一行的 `order:`；
* 「只看无标签」开关（栏里的 `∅`）：两种模式下都往当前条件里加 / 去掉
  `untagged:true`，开的时候按钮点亮；也可以直接在输入框里敲 `untagged:true`；
* 网格的 `state.assets` 下标**就是集合顺序**。旧的「显示序 = 服务序的倒序」那层
  换算（`displayIndex`）跟着一起退役 —— 默认 `taken_at_asc` 本来就是"旧在上"；
* 首屏用 `POST /api/query/assets {tail: true}` 取**末尾那一页**（默认落点在最后一
  格），一次请求到位，不用"先问 total 再要尾页"；
* 入口：`POST /api/query/assets`（`web/api/query.py`）、`QueryService`
  （`service/query/`，只做"这行字是什么意思"：解析 + 标签路径 → uuid）、
  `ViewService.query_assets/query_neighbours/album_set`。

---

## 8. 分期

| 期 | 内容 | schema 变更 |
| --- | --- | --- |
| 0 | 集合定义抽象：成员段（`member_album_ids`）+ 标签过滤段 + 字段过滤段；排序键进 spec；`_SCOPE_KEY_COL` / `ASSET_ORDER_SQL` 退役；Trash 切片化（删极性翻转 + `deleted_where`） | ❌ |
| 1 | 隐藏 列 → 标签（§4）+ 内置相册种子行 + `album_type` 语义位 + 物理相册走成员段 + 系统标签保护 | ✅ v2→v3 |
| 2 | 用户查询型相册：`query_spec` 读写 + `album_type` 白名单 + 写路径守卫收紧 | ✅（并入期 1 的迁移或单独 v3→v4） |
| 3 | 搜索端点 / UI = spec 即时求值；保存搜索 = 期 2 + 期 3 | ❌ |

期的顺序有依赖：期 1 的迁移只有在期 0 把集合定义的形状定下来之后才有意义，
否则种子行会绑一个还会变的 spec 形状。

**验证**：`tests/test_visibility.py`（`…0005` 等哨兵 uuid、`deleted_where` 在
`tests/test_visibility.py:161` 的断言）、`tests/test_view*.py`（虚拟相册分页/列表）、
`tests/test_web/dom_smoke/run.mjs:36-38` 的相册 fixture；隐藏改动另有
`set_hidden` 的往返测试需要改写。

---

## 9. 风险与判据

| 风险 | 判据 / 退路 |
| --- | --- |
| 隐藏闭包谓词在大库上变慢 | 先跑 2 万行的 `EXPLAIN QUERY PLAN`；不行就改成触发器维护的闭包表，谓词形状不变 |
| 隐藏失效 = **泄露**（不是少显示几张） | 段 3 是全局默认，不接受「注入式」方案（漏一个调用点就 fail-open）；种子常量 + SQL 内展开 |
| 用户查询型相册被当成可写相册 | `ensure_mutable_album` 按 `album_type` 判；这是本设计里**唯一会静默出错**的点 |
| 递归成环 | 深度上限 64，与现成 CTE 同口径 |
| 隐藏标签占掉根层 `hidden` 名字 | 已知代价，写进文档；用户不能建同名根标签 |
| 老库按路径自建的 `__system__/duplicate` | 迁移沿用旧行 + 改写 uuid + 同步改 `asset_tags.tag_uuid` |
| `query_spec` 的 `version` 不认识 | 视为空集（fail-closed），不退化成「全给看」 |
| 把默认从「藏」翻成「不藏」 | **禁止**。默认必须继续 fail-closed（`REFACTOR_NOTES.md` 规则 5） |

---

## 10. 已定决策（本轮确认，实现时不再讨论）

1. 内置相册**不做限制**：允许改名、允许调排序；身份仍按 uuid 常量判。
2. `album_type` 是语义位，**只开放 `{0, 1}` 给用户**；内置的（2..6）不给动。
3. 字段过滤词表**与 `rule_match.py` 合流**（同一份原语、同一套字段命名）。
4. 「被隐藏」从 `assets.is_hidden` 字段变成**标签**（总根下的 `hidden`）。
5. 隐藏的成员集合 = 隐藏标签子树 ∪ 子树下别名所指向标签及其子树（**别名只展开一跳**）。
6. 需要保护的只有：`hidden`、`__system__` 根、`__system__/duplicate`、`__system__/keep`，
   全部**焊死在 db**（种子行 + 哨兵 uuid + 服务层守卫）。
7. 隐藏谓词用**方案 S**：SQL 内递归展开（种子是常量，不需要注入，保持 fail-closed）。

---

## 11. 实施记录

### 11.1 期 0（已完成）

落地的东西：

| 文件 | 内容 |
| --- | --- |
| `dto/asset_set.py`（新） | `AssetSet` 值对象 = `visibility` + `order_key`；`ORDER_KEY_TAKEN_AT` / `ORDER_KEY_DELETED_AT`；`TRASH_SET` = 回收站集合的**唯一定义** |
| `dto/visibility.py` | 新增 `member_album_uuids`（段 0.6，与 `member_tag_uuids` 同构）、`with_member_albums()`、`TRASH_VIEW`（`allow={SOURCE_DELETED}, only={DELETED}`）；`merge` / `with_offline` / `describe` 带上新字段（`albums=N`） |
| `repositories/utils/visibility.py` | 新增 `_member_album_clause`；**删掉** `deleted_where` 与 `_build(..., deleted=)` 的极性翻转参数（回收站就是切片）；`_deleted_clause` 只剩 `= 0` 一种写法 |
| `repositories/utils/asset_order.py` | 键从 **scope 名字** 换成 **排序键（列名）**：`ORDER_TEMPLATES[taken_at|deleted_at]` |
| `repositories/view.py` | 两族方法**合成一族**：`list_assets(asset_set, offset, limit)` / `list_asset_uuids(asset_set)` / `get_cover_asset(asset_set)` / `get_neighbours(asset_set, current)`。删掉 `_SCOPE_KEY_COL`、`_scope_where`、`_PHYSICAL_ALBUM_FROM`、6 个 `*_by_scope` / `*_by_album` 方法，以及零调用点的 `count_assets`（§11.4） |
| `repositories/tag.py` | `order_by` 改收排序键；标签搜索作用域的 `scope → (where, 排序键)` 收在一张表里 |
| `service/view/service.py` | `_VirtualAlbumSpec` 携带 `asset_set`、**删掉死字段 `sentinel_id`**；新增 `_album_set()` —— 虚拟 / 物理的**唯一分派点**；`list_assets` 不再在内存里切片（分页交给 SQL） |
| `tests/test_visibility.py` | 改到新 API；`deleted_where` 那条断言换成 `TRASH_VIEW` 的切片断言 |

顺带修掉的两个既有问题（都是原 docstring 自己承认的）：

* 虚拟相册的 `list_assets_by_scope` **没有 LIMIT/OFFSET**，服务层在内存里切片
  （两万行全量物化后再切）—— 现在两边都在 SQL 里分页；
* `_VirtualAlbumSpec.sentinel_id`（-1..-5）是死字段（全仓零读取），删掉。

### 11.2 与设计的两处偏差（已确认）

1. **段 5 / 段 6（标签过滤、字段过滤）没有在期 0 实现。** 它们在期 2 才有消费方
   （用户查询型相册）—— 期 0 就写出来是零调用点的死代码，违反
   `REFACTOR_NOTES.md` 规则 1（"零调用点 = 死接口"）。等期 2 有调用方时再落。
2. 排序键校验放在 `AssetSet.__post_init__` 里（进 SQL 前就死在类型边界），
   所以 `order_by` 的 `ValueError` 只是兜底。

### 11.3 物理相册改走成员切片的代价（已实测）

2 万行 `assets`、相册成员 50 / 100 / 20000 三种规模，旧 JOIN 与新 `IN` 子查询对比
（同机、同库、`LIMIT 100 OFFSET 0`，各 20 次取均值）：

| 相册规模 | 旧 JOIN | 新 `IN` 子查询 |
| --- | --- | --- |
| 50 张 | 0.10 ms | 0.10 ms |
| 100 张 | 0.20 ms | 0.21 ms |
| 20000 张 | 3.77 ms | 5.06 ms |

`EXPLAIN QUERY PLAN`：新形状 `SEARCH assets USING INTEGER PRIMARY KEY` + `LIST SUBQUERY`，
即先物化相册成员、再按 rowid 取行，最后统一 `USE TEMP B-TREE FOR ORDER BY` —— 与旧形状
的差别只在"从哪一侧出发"，小相册无差别，满库相册慢 ~34%（两者都已经是"载入全部再排序"）。
结论：可以接受，换来的是两族方法合成一族。

### 11.4 顺带清理

* **删掉 `ViewRepository.count_assets(asset_set)`**：生产代码零调用点（只有测试在用），
  按规则 1 是死接口；"集合里有多少张"用 `len(list_asset_uuids(set))` 问就有
  （邻居定位的 `total` 也是这么来的）。对应测试改成断言「列表与邻居同口径」。
* **`tests/test_configue/test_declaration_only.py` 之前是红的**：原因是
  `APP_DECLARED_SECTIONS`（"应用自己的模块声明的段"清单）没跟上新的 `[web]` 段 ——
  `albuswall/web/conf.py` 用 `@configclass` 声明它，与 `log` / `ipc` / `cli` /
  `plugin` 同一类。清单里补上 `web` 即可，1 行。
* `tests/test_device_mount.py` 在本机红（依赖真实挂载点 `/media/data`）—— 与本次无关，跳过。


### 11.5 期 1（已完成）

| 文件 | 内容 |
| --- | --- |
| `common/constants/tags.py`（新） | 四个系统标签的**哨兵 uuid**（`hidden` 总根下、`__system__` 根、`duplicate`、`keep`）+ `PROTECTED_TAG_UUIDS` |
| `common/constants/albums.py` | `album_type` 语义位：`ALBUM_TYPE_NORMAL`(0) / `ALBUM_TYPE_QUERY`(1) / `BUILTIN_ALBUM_TYPES`(2..6) / `USER_ALBUM_TYPES` |
| `resources/sql/media_library_schema.sql` | 删 `assets.is_hidden` / `hidden_at` / 它们的 CHECK；加 `idx_albums_type`；新增 §13 **种子数据**（4 个系统标签 + 5 个内置相册行，`INSERT OR IGNORE`，重放幂等） |
| `infrastructure/database/` | `SCHEMA_VERSION = 2` + `migrations/v1_to_v2.py`（种子行 / 老 uuid 认领 / 隐藏搬家 / **整表重建 assets** / 相册种子） |
| `repositories/utils/visibility.py` | 第 3 段 `_user_hidden_clause` → `_hidden_closure_sql()`（**种子是常量**，不注入）；第 0 段的 `USER_HIDDEN` 切片用同一个闭包 |
| `repositories/asset.py` | `set_hidden_by_uuids` → 打/摘 `asset_tags` 绑定（删掉单条 `set_hidden`，零调用点） |
| `dto/album/query.py` / `web/.../detail.js` | `Asset` DTO 的 `is_hidden` / `hidden_at` 字段与详情页那一行一起删 |
| `service/view/service.py` | duplicate 视图改用哨兵 uuid（**不再按路径查库**，`ViewService` 因此连 `tag_repo` 都不用）；内置相册的 title / description / sort_order 读库里的种子行（spec 里那两份只做兜底） |
| `service/album/service.py` | 内置相册**可改名 / 调排序**（`update` 只拒 `album_type` 变更）；`delete` 照旧拒 |
| `dto/album/command.py` + `repositories/album.py` | `album_type` 白名单（`derived_album_type`），DTO 层直接 `ValueError` |
| `service/tag/service.py` + `errors.py` + `cli/dispatch_errors.py` | `TagProtected`：系统标签**禁删 / 禁移动**（改名允许），命令层给 `tag_protected` 码 |

#### 与设计的三处偏差（都已确认理由）

1. **`HiddenReason.USER_HIDDEN` 保留**（设计说退役）。它是"为什么被隐藏"的**名字**，
   存储从列换成标签绑定；保留它，`HIDDEN_VIEW = only_of(USER_HIDDEN)`、
   `visibility_for(hidden=True)`、CLI `--hidden`、`classify_by_uuids` 的
   "隐藏不算死"全都零改动 — 删掉它反而要在四处补新概念。
2. **`USER_ALBUM_TYPES` 暂时只有 `{0}`**（设计写 `{0, 1}`）。查询型（1）必须先有
   `query_spec` 才有意义 —— 那是期 2 的事；现在放开只会造出"永远空着"的相册。
3. **「被隐藏」闭包的递归在 SQL 里做**（设计 §4.3 的 `WITH RECURSIVE` 嵌在
   `IN (...)` 子查询里）：已实测（2 万行）计划是 `LIST SUBQUERY` + `MATERIALIZE`
   —— 每查询物化一次，不是每行重算；`EXPLAIN` 里也能看到 `s0` / `s1` 各一次。
   空集语义也验过：种子标签不存在 → `NOT IN (空)` 恒真（没人被隐藏）、
   `IN (空)` 恒假（「被隐藏」视图空着）。

#### 迁移的三处细节

* **老 uuid 认领**：老库的 `__system__/duplicate` 是去重服务按路径自建的随机
  uuid。迁移**沿用那一行**、把 uuid 改成哨兵值，并在同一事务里
  `UPDATE asset_tags SET tag_uuid = <哨兵> WHERE tag_uuid = <旧>` —— 那条外键
  只有 `ON DELETE CASCADE`、没有 `ON UPDATE CASCADE`，漏了绑定就全断。
* **根层重名不认领**：万一用户已经有一个叫 `hidden` 的根标签，迁移**不**认领它
  （认领 = 让它下面的资产一夜之间全变隐藏），而是给系统标签换一个段名
  （`hidden_`、`hidden__`…）+ 记一条 WARNING；身份仍按 uuid。
* **重建 `assets` 的副作用已验**：索引与触发器补齐、`foreign_key_check` 干净、
  `AUTOINCREMENT` 计数器没被重置（新资产 id 仍递增）。

#### 测试

`tests/test_system_tags.py`（新，29 条）钉住"焊死"契约：系统标签禁删 / 禁移动 /
可改名、内置相册是行且可改名不可删不可改类型、`album_type` 白名单、隐藏写路径；
`tests/test_infrastructure/test_database_version.py` 增一条端到端 **v2→v3 出货
脚本**测试（隐藏搬家 + 老 uuid 认领 + 种子行 + 结构验收）。

### 11.6 Web 搜索栏 / 排序 / 新建相册（已完成）

**后端**

| 文件 | 内容 |
| --- | --- |
| `dto/asset_set.py` | 排序键带方向：`taken_at_desc`(默认) / `taken_at_asc` / `deleted_at_desc` / `id_asc` / `id_desc`；`order_column` / `descending` / `with_order` |
| `repositories/utils/asset_order.py` | 模板按**排序键**取（5 档；升序那档 NULL 仍在最后） |
| `repositories/view.py` | `_neighbours` 按方向参数化（`prev_cmp/prev_order`）；新增 `list_query` / `count_query`（`_query_where` = 可见性段 + 查询条件段）；`get_neighbours` 收 `filters` |
| `dto/query_expr.py`（新） | 文本 DSL 的解析 / 回写（`ParsedQuery` / `QueryFilters`） |
| `repositories/utils/query_expr.py`（新） | 条件 → SQL（标签子树 / 全文 / 字段；白名单 + LIKE 转义） |
| `service/view/service.py` | `album_set`（公开）、`query_assets`、`query_neighbours` |
| `service/query/`（新） | `QueryService`：解析 + 标签路径 → uuid（`TagService.resolve_path` 新，**按 name 或 display_name**）+ `subtree_uuids`；`run` / `neighbours` |
| `service/tag/service.py` | 新增 `resolve_path`（只读，不建标签）与 `subtree_uuids` |
| `web/api/query.py`（新） | `POST /api/query/assets`（`expr` / `offset` / `limit` / `tail`） |
| `web/api/assets.py` | `GET /api/assets/{uuid}?expr=` —— 详情页翻页跟着**查询集合** |

**前端**

| 文件 | 内容 |
| --- | --- |
| `views/search.js` | 两种模式（简单 / 规则）+ 排序选择；简单模式建议仍走标签建议 |
| `app.js` | 视图规则 `currentExpr()`（`in:<相册>` + 搜索词 + `order:`）；命令模式改规则 → `currentAlbum = null`；网格下标 = 集合顺序（**删掉 `displayIndex` 那层倒序折算**）；首屏 `tail: true`；新建相册 = 两字段表单 + 重名校验 + 建完直接进 |
| `state.js` | `viewOrder` / `searchExtra` / `viewExpr` 取代 `tagFilter` |
| `api.js` | `queryAssets()`；`getAsset(uuid, {album, expr})` |
| `views/detail.js` | 翻页窗口按 `navigation.scope`（那行表达式）取；`displayNavigation` 的翻转退役；打开详情带上当前表达式 |
| `ui.js` | 新增 `askForm`（多字段对话框 + 校验提示） |
| `index.html` / `app.css` | 搜索栏加模式按钮与排序选择；**布局修好**（`align-items: stretch` + 输入框高度不再写死 40px；宽度 `min(520px, 92vw)`）；对话框多字段区 |

**测试**：`tests/test_query.py`（新，33 条：解析/回写、四档排序、方向相关邻居、
标签子树、全文、字段、`in:` 相册同源、白名单与转义）；`tests/test_web` 增 4 条
（查询端点把表达式原样交给服务 / `tail` 一次取尾页 / 分页参数校验）；
`tests/test_web/dom_smoke/run.mjs` 跟着新模型改了断言并新增模式切换与排序的用例。

---

## 12. 组与展开流（schema v2，已落地）

「组」是比相册**更轻**的有序容器：`groups` + `group_assets` 两张表。组**不进**
相册体系 —— 不进相册列表、不生成虚拟相册种子行、没有 title/description（用户只看
资产平铺流，组以"连续块"体现，没有组列表 / 组详情 / 折叠层级）。

### 12.1 一个开关：`AssetSet.groups`

| 取值 | 含义 | 谁在用 |
| --- | --- | --- |
| `"flat"`（**默认**） | 不看组，`assets` 表直查 | 带条件的查询（搜索）、回收站（`TRASH_SET`）、CLI、物理相册 |
| `"expand"` | 组展开成流里的连续块（item 源） | scope 型虚拟相册：`All` / `Duplicates` / `Offline` / `Hidden` |

默认 flat 是**隔离手段**，不只是省一次 join：三个裸构造点（`QueryService._prepare`
的兜底、`_VIRTUAL` 的 spec、`TRASH_SET`）都吃默认值，回收站与 CLI 完全不受组影响。

`ViewService.list_assets` / `get_asset_uuids` / `count_assets` /
`list_items` / `get_asset_neighbours` 都收一个 `groups=` 覆盖参数 —— CLI 用它
把同一个相册按 flat 列出来（命令行不做块渲染）。

### 12.1.1 查询路径（Web 相册页）也吃这个开关

**曾经的坑**：Web 相册页不是"读集合"，是读一行表达式（`in:<相册> order:…`）→
`QueryService` → `list_query`，而 `list_query` 原先**永远** flat（条件只落在外层
WHERE 上）—— 于是 `Duplicates` 相册在 Web 里是一串按时间打散的重复项，后端明明
有展开流，前端从来不吃。现在：

* **没有条件时** `list_query` / `count_query` 与 `list_assets` / `count_items`
  **完全同源**：`_read_source(expand=condition is None)` 决定要不要走 item 源，
  排序链、cursor 键、seek 条件一起换成 item 源那一份（`prefix=ITEM_PREFIX`）；
  `count_query` 就是 `count_items`（flat 资产数 + 跨组冗余），cursor 分页跨块边界
  也稳。
* **表达式里的开关**：`groups:expand` / `groups:flat`（`dto/query_expr.py` 的
  修饰符，见 `docs/SEARCH_SYNTAX.md` §6.1）。它**不决定方向**，只作用于在组里的
  那部分资产，所以与四档 `order:` / `sort:` 正交；没写就用相册自己的口径。
* **带条件时**：相册口径带来的展开自动退回 flat（与旧行为一致）；**写出来**的
  `groups:expand` 与条件同时出现则 `ValueError`（Web 400）—— 不再静默降级成 flat，
  那正是这个坑当初藏了一整个版本的原因。

### 12.2 item 源（`repositories/utils/item_source.py`）

```sql
WITH visible_groups AS (          -- 代表要过**同一份** visible_where
    SELECT g.id, g.uuid, p.asset_id AS rep_asset_id
      FROM groups g
      JOIN group_assets p ON p.group_id = g.id AND p.is_primary = 1
      JOIN assets a ON a.id = p.asset_id
     WHERE g.is_deleted = 0 AND <visible_where(a)>
), block_members AS ( ... ),
items AS (
    SELECT a.*, 0 AS item_kind, NULL AS group_uuid, ..., a.taken_at AS sort_taken_at
      FROM assets a WHERE <visible_where(a)>
       AND a.id NOT IN (SELECT asset_id FROM block_members)
    UNION ALL
    SELECT a.*, 1 AS item_kind, vg.group_uuid, ROW_NUMBER() OVER (...) AS group_block_pos,
           COUNT(*) OVER (...) AS group_block_size, vg.id AS sort_group_id,
           rep.taken_at AS sort_taken_at, rep.id AS sort_id,
           ROW_NUMBER() OVER (...) AS sort_block_pos
      FROM block_members m JOIN visible_groups vg ... JOIN assets rep ... JOIN assets a ...
     WHERE <visible_where(a)>
)
```

三条语义**由 SQL 结构本身**表达，不靠调用方记得：

* **代表不可见 → 散开**：`visible_groups` 里代表过同一份 `visible_where`；代表看不见
  整组就进不去，成员落回普通行各自出现（不是整组消失）；
* **块内不可见成员跳过**：块行分支自己也过 `visible_where`；
* **组软删不删成员行**：`visible_groups` 过滤 `g.is_deleted = 0`。

折叠**不塞进** `visibility.py`：折叠不是可见性，`visible_where` 被统计与写路径共用，
接进去等于让写路径也跟着折叠（`classify_by_uuids` 那条口径尤其不能被继承）。

### 12.3 排序：列名覆盖 + 两格尾键

块内行的排序键取**代表**的值，所以 item 源里每个可排序列都有两份：`a.<列>`（成员
自己，给 DTO）与 `sort_<列>`（排序用）。`asset_order` 只在一个地方换列名：

* `ITEM_PREFIX = "items."` 是白名单里的前缀，同时是"要不要用投影列名"的开关；
* `_COLUMN_OVERRIDES`（`dto/asset_set.py` 的 `SORT_COLUMN_OVERRIDES`）把 `assets`
  列映到投影名。`id → sort_id` 是这里最关键的一条：item 源的 `id` 是**成员自己**的
  id，拿它当 tie-break 会让同一个块里的行互相争位；
* `keys_for(asset_set, prefix)` 在 item 源里多追两格尾键：`sort_group_id`（块兜底，
  即使部分唯一索引被绕过也不交错）+ `sort_block_pos`（块内行号，代表排最前）。
  这两个字段**不在** `SORT_FIELDS` 里，所以用户拼不出 `sort:sort_block_pos`。

`order_by_clause` / `reverse_order_by_clause` / `fetch_keys_clause` / `key_count` /
`seek_predicate` 五个消费点仍然同源 —— 改动集中在 `asset_order` 一个模块。

### 12.4 短路与 total

* **短路**：`has_visible_group_sql` 先问"库里有没有可见组"（复用同一份
  `visible_where`，只看 `g.is_deleted` 会把"组在、代表不可见"误判成有组）。
  没有就走 flat 直查。实测 20k 资产：flat 3.7ms / 展开 60.7ms / 全软删仍 52.9ms。
* **total 拆算**：展开行数 = flat 资产数 **+ 冗余**，其中
  `冗余 = Σ_g |可见组 g 的可见成员| − |这些成员的并集|`（不是"每组减一"：成员在
  flat 里本来就被数过，不是只有代表被数过）。没有跨组重复时冗余恒为 0，total 就
  等于 flat 数。
* `_count_rows` **保持 flat**（一张资产算一行），`count_items` 才是展示行数；
  `count_query` 直接转调 `count_items`（同一个数）；`get_neighbours` 的 `index`
  走展开流行数、`total` 走 flat + 冗余 —— 同一把尺子。

### 12.5 跨组重复与"行身份"

一张资产可以属于多个组，于是它在流里出现多次（**预期行为**）。这带来一条硬要求：
**行的身份不能只有 uuid**。

* `ItemRow.row_key` = `<uuid>#<组 uuid>#<块内行号>`（普通行退化成 `<uuid>`）；
  只带 `uuid#块内行号` 不够 —— 实测同一张资产在两个组里会落在同一个块内行号上；
* `ViewRepository.list_item_rows` / `ViewService.list_items` 是行身份的来源
  （与 `list_asset_uuids` / `list_assets` 同源同序）；
* UI 侧：`ContentPresenter` 的 `_row_keys`（定位键）、`_rows_of` / `_row_of`
  （重复时挑光标附近那一行）、缩略图回调给**每一行**铺图；`ViewerPresenter` 的
  导航条用行键当 `NavigationModel` 的 id（模型要求标识唯一）；
* `get_neighbours(..., group_uuid=, block_pos=)` 用块身份消歧当前行；不给时取
  排序最前那一行（显式 `ORDER BY ... LIMIT 1`，不依赖扫描顺序）。

### 12.6 迁移

组的建表语句在 `migrations/v1_to_v2.py` 里（与这一轮的其余结构变更同一个脚本、
同一个版本号 v2）—— "组"从未作为独立版本落到过任何真实库上，所以它没有自己的
`v?_to_v?`，也没有"删 `groups.title` / `groups.description`"这种补丁式迁移：
建表脚本 v2 起就没有这两列。

### 12.7 测试

`tests/test_groups.py`：块内序、成员离场、跨页切块、代表不可见散开、块内不可见
成员跳过、组软删、跨组重复 + total 拆算、短路探针、块身份消歧、index/total 同量纲、
`uq_group_assets_primary_asset`、`groups` 表无 title/description。
