# 标签结构：现在是什么样，怎么给自己设计一套

写给"想定一套自己的标签方案"的人。三部分：

1. **模型**——库里到底存了什么（真值在 `resources/sql/media_library_schema.sql` 第 6~8 节）；
2. **语义**——各种操作在结构上意味着什么（`service/tag/service.py`、`service/tag/aliases.py`）；
3. **怎么设计**——实际约束与建议（最后三节）。

读代码时最该看的三处：`resources/sql/media_library_schema.sql`（表）、
`service/tag/service.py`（标签自身的生命周期）、
`service/asset/command/tagging.py`（资产怎么挂上去）。

---

## 1. 模型：三张表，各管一件事

```
tags            规范标签树：一个标签 = 一行，稳定 uuid + parent_id
tag_aliases     路径解析的"软链接"：名字 → 某个规范标签
asset_tags      多对多：asset_id × tag_uuid（uuid 指向 tags.uuid）
```

### 1.1 `tags`（规范标签）

| 列 | 意义 | 备注 |
|---|---|---|
| `id` | 内部自增主键 | 不出接口，只做 JOIN / 排序 tie-break |
| `uuid` | 对外唯一标识 | **资产绑定认它**，所以改名 / 换父都不会掉标签 |
| `parent_id` | 父标签；`NULL` = 根 | `REFERENCES tags(id) ON DELETE RESTRICT` |
| `name` | 路径段名（如 `京都`） | 建/改时 `strip()`，空名被拒 |
| `norm_name` | 归一化名 = `NFKC` + `strip()` + `lower()` | 只用于同层去重与搜索，派生值 |
| `display_name` | 展示名 | 建标签时**默认 = name**；界面（树 / chip / 搜索建议）优先取它，取了为空才退回 `name` |
| `description` | 备注 | 可空，纯文本，UI 目前基本不展示 |
| `sort_order` | 排序权重，越小越靠前 | 同层 `sort_order ASC, id ASC`（id 即建得早的在前） |
| `is_deleted` / `deleted_at` | 软删标记 / 时间 | 软删行不参与树、搜索、统计；绑定**保留**，恢复后自动重现 |
| `created_at` / `modified_at` | 时间戳 | `ISO` 本地时间字符串 |

唯一的硬约束：

- **同层同 `norm_name` 唯一**（`idx_tags_parent_norm_uq`，`WHERE is_deleted = 0`）：
  `Wallpaper` 和 `wallpaper` 在同一个父下冲突；不同父下各自独立，可以重名。
  根层用 `COALESCE(parent_id, 0)` 兜住 `NULL` 的语义，所以根层也参与唯一性。
- 结构上没有"标签类型"、没有颜色 / 图标 / 封面 / 权限这类元数据。
- 深度没有硬限制（搜索用的递归 CTE 以 `depth < 64` 为止）。

### 1.2 `asset_tags`（资产 × 标签）

- 主键 `(asset_id, tag_uuid)`，天然幂等，一个资产可挂任意多个标签。
- `tag_uuid` **必须指向 `tags.uuid`**——别名不能用来绑资产。
- 资产被删、标签被**硬删**时级联清除；标签**软删**时绑定行保留（查询被 `t.is_deleted = 0` 过滤）。
- 绑定是**直接**的，没有"继承"：把资产挂到 `旅行/日本` 不会自动挂上 `旅行`。
  但你**筛 `旅行` 时会自动包含整棵子树**（见 §2.2），所以要靠"少挂父标签"来控制精确度。

### 1.3 `tag_aliases`（别名，路径解析旁路）

| 列 | 意义 |
|---|---|
| `uuid` | 别名自己的 uuid |
| `parent_tag_id` | 挂在哪个标签层下；`NULL` = 根层 |
| `name` / `norm_name` | 别名的**路径段名**，约定以 `.link` 结尾（如 `旅行.link`） |
| `target_tag_uuid` | 指向的**规范标签** uuid（`JOIN tags` 保证目标在 `tags` 里） |

别名做的事只有一件：**把路径里的某一段解析到某个规范标签**。它不承载资产绑定，
也不建议有子节点（结构上子节点只能挂规范标签，所以这条天然成立）。
两条被代码强制的规则（`service/tag/aliases.py`）：

- 目标不能是别名（所以 `A → B → A` 这类环建不出来）；
- 拒绝"向上短路"：目标不能是自己所在层或它的祖先（要合并子树请直接改 `parent_id`）。

---

## 2. 语义：结构上的几件事

### 2.1 路径与标签名

- **展示路径** = 从根到自己的 `display_name or name` 用 `/` 拼起来
  （`旅行/日本/京都`），由 `TagService.path_label()` 现算，库里**不存**路径。
- **`ensure_path("a/b/c")`** 是"打标入口"用的：逐段按「同层同名」查，
  命中就复用、没命中才建，最后返回最深那段的 uuid。
  输入里的 `\` 会被当 `/`，空段被丢掉。所以**同一个路径重复输入不会重名，也不会长出重复子树**。
- ⚠️ 因为 `/` 是路径分隔符，**标签名里别写 `/`（或 `\`）**：`create` 层只做 strip，
  不会拦你，但那个名字之后既搜不到路径也容易撞车。同理别起首尾空格。
- `display_name` 与 `name` 的关系有一个小机关（`TagService.rename`）：
  改名会**连带**改 `display_name`，但只在你没自定义过展示名的时候；
  自己设过不同的 `display_name` 就会被保留。

### 2.2 筛标签 = 筛子树

`TagService.asset_uuids(tag, include_descendants=True)`（默认）会把整棵子树的绑定并起来。
含义很实际：

- 点父标签，看到的是整条分支的图，不会"父标签空着"；
- 想让父标签只当"分类"，不必给它挂资产；
- 反过来，如果你想要**精确命中**，就得用 `--no-descendants`（CLI）或干脆别用层级表达"程度"。

### 2.3 统计

- `list_with_stats(include_subtree=)` 一次 `count_assets_bulk` 拿全量计数，无 N+1。
- 计数只算 `tags.is_deleted = 0` **且**资产可见（未软删、源可见）的绑定。
- CLI：`tag.stats [--subtree]`。

### 2.4 搜索

- 匹配看两样：`t.norm_name LIKE %kw%` **或** 完整路径 LIKE（`旅行` 能命中 `旅行/日本`），
  大小写 / 全半角由 `normalize_tag_name` 抹平，`%` `_` 会被转义。
- 结果**只含作用域内至少有一张资产的标签**，按资产数降序、`sort_order` 升序。
  作用域二选一：`album_uuid`（物理相册成员）或 `scope`（虚拟相册 `active` / `deleted`）。
- 所以没有资产的标签在"搜索建议"里是看不见的（树里能看见）。

### 2.5 生命周期与不变量

| 动作 | 结构上的结果 | 谁拒绝什么 |
|---|---|---|
| `create(name, parent)` | 新行 | 空名；父不存在/软删；同层重名 `TagNameConflict` |
| `ensure_path("a/b/c")` | 缺的段补建 | 空路径 `TagError` |
| `rename(uuid, name)` | 改 `name` + 重算 `norm_name`（+ 跟随的 `display_name`） | 空名；同层重名 |
| `update(uuid, display_name/description/sort_order)` | PATCH 非名字字段 | 空 patch 报 `BadRequest`（CLI） |
| `move(uuid, parent)` | 改 `parent_id` | 自环；跨层环（沿新父向上追溯）；目标不存在；目标层重名 |
| `delete(uuid, cascade=False)` | 软删一行 | 有子标签且未 `--cascade` → `TagHasChildren` |
| `delete(uuid, cascade=True)` | 递归软删整棵子树（自底向上） | 必须递归，否则孙节点变孤儿 |
| `restore(uuid)` | `is_deleted=0` | 父链不要求可见，但会返回 `parent_visible=False`；同层重名 → `TagRestoreConflict`；已可见 → 幂等 |
| `alias-create(name, target, parent)` | 新别名行 | 目标不存在/是别名；向上短路（`AliasCycle`）；同层重名 |
| `alias-delete(uuid)` | **硬删** | 别名没有软删语义 |

**孤儿**：父标签被软删（或父链上任意一段软删）后，子标签结构上仍指向它。
`list_tree(orphan_policy=...)` 决定怎么展示：

- `hide`（默认）——整棵子树不返回；
- `promote` ——上提到根显示；
- 要单独修，用 `tag.orphans` / `list_orphans()` 找出这些标签。

**删除是软删**：`asset_tags` 行保留，`tag.restore` 一恢复，绑定原样回来——
所以"删掉重来"会带着旧绑定复活，真要彻底断掉先 `asset.tags-set <uuid> []`。

---

## 3. 创建入口：在哪建、建出来是什么

| 入口 | 实际调用 | 建出来是什么 |
|---|---|---|
| CLI：`albuswall tag create 京都 --parent=<uuid>` | `TagService.create` | 单个标签；重名会**报错**（不自动复用） |
| CLI：`albuswall tag ensure-path 旅行/日本/京都` | `TagService.ensure_path` | 缺的段**全部补建**；返回最深的 uuid |
| Web `/api/tags`（`path` 字段） | 同上 `ensure_path` | 详情页标签栏打字 + "Create …" |
| Web `/api/tags`（`name` + `parent` 字段） | `TagService.create` | 标签页的 `+`（新建根 / 新建子），重名 400 |
| Qt 标签页 / `TagEditDialog` / `TagEditorPresenter` | `create` / `rename` / `delete` | 新建根 / 新建子 / 改名 / 删（有子先确认级联） |
| 详情页标签栏 | `ensure_path` | 打标时顺手建路径 |
| 导入规则的 `tags`（`source.tags` / 规则 `tags`） | 入库后 `ensure_path` 逐条 | 按 `parent/child` 路径自动补建再绑定 |
| 去重服务（`service/dedupe`） | 内部 `_ensure_tag_path`（同 `ensure_path` 语义，只写表） | 系统标签挂在 `__system__` 根下：`__system__/duplicate`（重复）、`__system__/keep`（保留）；见 `docs/DEDUPE.md` |
| CLI：`albuswall asset tag-add <asset> <tag_uuids>` | `AssetTagService.add` | **只接受 tag uuid**，不存在的被静默跳过并列在 `skipped_uuids` |

CLI 侧要点：

- 除 `help` / `version` 外，所有 `tag.*` 命令都要**运行中的实例**（走 IPC）。
- 只有 CLI 能做、两个 UI 都没有的两件事：`tag move`（换父）和 `tag restore`（恢复软删）。
- 两种写法等价：`albuswall tag.list` 与 `albuswall tag list`；`albuswall help tag.list` 打印参数。

相关命令清单（`cli/commands/tag.py`，18 条）：

```
读   tag.list --flat|--orphan hide|promote   tag.stats --subtree   tag.get <uuid>
     tag.search <kw> [--album] [--scope] [--limit] [--offset]
     tag.assets <uuid> [--scope] [--no-descendants]   tag.orphans   tag.count <uuid>...
写   tag.create <name> [--parent] [--display_name] [--description] [--sort_order]
     tag.ensure-path <a/b/c>   tag.rename <uuid> <name>
     tag.update <uuid> [--display_name] [--description] [--sort_order]
     tag.move <uuid> [--parent] | --root
     tag.delete <uuid> [--cascade]   tag.restore <uuid>
别名 tag.alias-list [--parent]   tag.alias-create <name> <target_uuid> [--parent]
     tag.alias-resolve <alias_uuid>   tag.alias-delete <alias_uuid>
资产 asset.tags <asset_uuid>   asset.tag-add <asset_uuid> <tag_uuids>
     asset.tag-remove <asset_uuid> <tag_uuids>   asset.tags-set <asset_uuid> <tag_uuids>
```

---

## 4. 怎么给自己设计一套标签

先把"能用的结构手段"列清楚——一共只有五种：

1. **树**（`parent_id`）：表达"是什么 / 属于哪一类"，能无限深；
2. **多挂**（`asset_tags` 多对多）：表达"同时是好几个维度"；
3. **display_name**：给路径段一个和 `name` 不同的显示写法（比如 `name` 用 ASCII 便于打路径，`display_name` 用中文展示）；
4. **description / sort_order**：备注与同级顺序；
5. **别名**：让旧名字 / 别名指向同一个规范标签——**搬家 / 改名的兼容层**，不是分类维度。

以及几条必须顺着来的事实：

- 没有继承：挂子标签 ≠ 挂父标签（但筛父标签 = 筛子树）；
- 同层唯一、全局不唯一：不同分支可以有同名段（`素材/壁纸` 与 `收藏/壁纸` 互不干扰）；
- 没有颜色 / 类型 / 数值：**"程度""评分""状态"这类带值的东西，标签里表达不了精确值**，只能用层级或干脆用相簿 / 收藏标记；
- 名字里的 `/` 会当路径分隔符，别用；
- 删除是软删且保留绑定，恢复会带回旧绑定。

### 建议的做法

- **按维度分根，而不是按一张大分类树**。常见且好用的根层是：
  `来源/`（哪个源、哪台设备）、`题材/`（内容分类）、`状态/`（待整理、已用、弃用）、
  `风格/`（`深色`、`极简`、`霓虹`）。
  多维在一个根下层层嵌套，很快会变成"这图到底是 题材/壁纸 还是 壁纸/题材"的泥潭。
- **树深控制在 2~3 层**。再深，路径搜索（`旅行` 命中 `旅行/日本`）和"筛父标签包含子树"
  会变成意外命中；三层的写法 `维度/大类/小类` 通常足够。
- **用 `display_name` 保留可读名，用 `name` 保留稳定写法**。改名只会连带改没被自定义的
  `display_name`——想要"界面上好看、路径里好打"，就显式给 `display_name`。
- **同层重名冲突是硬错误**：批量建设方案前，先 `tag.list --flat` 看看现有名字，
  用 `tag.search` 按关键词确认没撞车。
- **批量建一套结构最高效的是 `ensure-path`**：`albuswall tag ensure-path "来源/本地/壁纸"`
  一条命令补全整条链；重复执行是幂等的。
- **自动打标走导入规则 / 来源 tags**：那里的 `tags` 也是 `parent/child` 路径，入库后
  `ensure_path` 后绑定——最适合"这个源来的都是 `来源/XXX`"这种恒定事实。
- **排名靠前三的维度先定死**，剩下的交给 `description` 记着；标签结构改起来是搬家
  （`tag move`）加去重，代价比一开始多想一层高。
- **别名留给"改名 / 合并"**：要换名字，先建 `.link` 别名指向规范标签，让旧路径解析过去，
  再 `tag move` / `tag.rename` 规范标签本身。别把别名当"同义词分类"用（它不参与绑定与统计）。
- **收拾旧数据**：`tag.orphans` 找父链断的标签；`tag.stats --subtree` 看哪些分支是空的
  （空分支要么是有意保留的分类骨架，要么是没挂干净的残留）。

### 一个可落地的起点模板

```
来源/local/壁纸        来源/device/手机        来源/rss/unsplash
题材/anime/角色        题材/风景              题材/建筑
风格/dark              风格/minimal           风格/neon
状态/inbox             状态/used              状态/drop
```

建法（有实例时）：

```bash
albuswall tag ensure-path 来源/local/壁纸
albuswall tag ensure-path 题材/风景
albuswall tag ensure-path 状态/inbox
albuswall tag list                      # 看整棵树长成什么形状
albuswall tag stats --subtree           # 哪些分支还空着
```

然后挂到详情页标签栏 / 导入规则的 `tags` 上；`状态/inbox` 当"待整理"，
用 `tag.assets 状态/inbox的uuid` 拉出待整理的清单。

---

## 5. 常见误解（都已核对代码）

| 以为 | 实际 |
|---|---|
| 挂子标签会顺带挂父标签 | 绑定是直接的；只是**筛**父标签会展开子树 |
| 标签可以有颜色 / 图标 / 类型 | `tags` 只有 name / display_name / description / sort_order |
| 标签名全局唯一 | 只**同层**唯一（按 `NFKC + lower + strip` 归一化比） |
| 删标签会删掉资产上的绑定 | 软删保留绑定，`restore` 后自动回来 |
| 可以用别名来绑资产 | 别名不能进 `asset_tags`，只能解析成规范标签 |
| 没有资产的标签搜索不到也没事 | 搜索建议只返回作用域内**有一张资产**的标签；树里都在 |
| 标签能表达"程度 1~5" | 不能，没有数值字段；用层级或相簿 / 收藏 |
| 父标签"空着"会看着像没东西 | 点父标签会展开整棵子树，不会空 |


---

## 附：查询表达式里的标签引用（`docs/SEARCH_SYNTAX.md` §2）

| 关心点 | 唯一实现 |
| --- | --- |
| 标签名字层 | `tags.name`（actual，稳定，进路径）+ `tags.display_name`（展示，参与名称搜索）；别名节点同样有 `tag_aliases.name` / `display_name`（display 是 schema v2 起的列） |
| 路径解析 | `service/tag/resolve.py::TagResolver`：含 `/` = 路径模式（`/` 锚定根、否则后缀路径；段名先比 actual_name，全部落空才回退 display_name；命中别名 → 跳 target） |
| 名称模式 | 不含 `/`：actual ∪ display ∪ 别名入口 → 规范化到 target |
| 子树展开 | 节点 + 子孙 + **子树下别名指向的标签及其子树**（一跳，与 `hidden_closure_sql` 同口径） |
| `:` vs `=` | `:` = 子树展开；`=` = 节点自身（不展开） |
| `tag.uuid:` / `tag.uuid=` | uuid 前缀锚定（第三层消歧） |
