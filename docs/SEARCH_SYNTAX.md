# 搜索语法（查询表达式 DSL）

> 状态：**已实现**（Web UI 侧；schema v2）。本文是**唯一规范**：设计决定 + 落地
> 方式 + 与设计稿的偏差都写在这里。
> 相关：`docs/ALBUM_QUERY.md` §7（搜索 = 集合定义的即时求值）、
> `docs/TAG_STRUCTURE.md`（标签名字层 / 别名）。

三层分工（各自单一来源）：

| 层 | 做什么 | 文件 |
| --- | --- | --- |
| 语法 | 文本 → 布尔 AST（纯计算，不查库） | `dto/query_expr.py`、`dto/query_ast.py` |
| 消歧 | 标签引用 / 相册名 / uuid → uuid 集合；`CompileContext` | `service/query/service.py`、`service/tag/resolve.py` |
| 编译 | 语义叶子 → SQL `(clause, params)`，白名单防注入 | `repositories/utils/query_expr.py` |
| 排序 | `sort:` 链 / `order:` 键 → ORDER BY / seek / cursor | `dto/asset_set.py`、`repositories/utils/asset_order.py` |

---

## 1. 词法与语法

```ebnf
Query      := OrExpr SortClause*
OrExpr     := AndExpr ( "OR" AndExpr )*
AndExpr    := NotExpr ( ("AND")? NotExpr )*      # 空格 = 隐式 AND
NotExpr    := ("NOT" | "-")? Primary
Primary    := "(" Query ")" | Atom
Atom       := Key ( ":" | "=" ) Value
SortClause := "sort" ":" ["-"] Field [":" Dir]
Value      := regex | quoted | bare
regex      := "/" pattern "/" flags?
```

* 优先级 `() > NOT/- > AND > OR`；关键字不区分大小写（引号里的 `OR` 不算关键字）。
* **第一个** `:` / `=` 是分隔符；值内可再含 `:`（`tag:a:b` → 值 `a:b`）。
* 值含空格 / 括号 / 以 `-` 开头 → 双引号；引号可嵌在值里（`file:"my photo.jpg"`）。
* `-` 前缀 = `NOT`；`-(a OR b)` 与 `NOT a` 都支持。
* `sort:` 是**修饰符**：不进布尔树，按出现顺序组成排序链（出现在哪儿都算）。
* 不认识的 `key:` 前缀按**裸词**处理（不对用户输入发火）。
* 裸词 = 全文：`original_name` / `file_path` / `city` / 绑定的标签名（`name`、`display_name`）。
* 正则 `/pattern/flags` 只对**值本身是文本**的键有意义：`file:` `stem:` `name:` `city:`；
  默认**区分**大小写，`/…/i` 才忽略。`tag:` 的 `/` 是**路径锚点**，不是正则。
* `=` 永远是"精确"：值当字面量（`stem=/…/` 不是正则，写 `stem:/…/`）。

### 键表

| 键 | 值 | 语义 |
| --- | --- | --- |
| `tag:` | 名称 / 路径 | 标签命中 → **子树展开**（集合语义） |
| `tag=` | 名称 / 路径 | 标签节点**自身**（不展开） |
| `tag.uuid:` | uuid 前缀 | 标签节点 uuid 锚定 + 子树展开 |
| `tag.uuid=` | uuid 前缀 | 标签节点 uuid 锚定，节点自身 |
| `mime:` | 顶层类型 / 类型前缀 / 末段 | 见 §5 |
| `mime=` | MIME | 精确 |
| `file:` | 字符串 / glob / 正则 | 完整文件名（`original_name`），默认**前缀** |
| `file=` | 字符串 | 完整文件名精确（大小写不敏感） |
| `stem:` / `stem=` | 同上 | 裁切 stem（生成列），默认前缀 / 精确 |
| `ext:` / `ext=` | 字符串 | 语法糖：尾部扩展名（`ext:png` ≡ `file:*.png`，不含 glob/正则） |
| `album:` / `album=` | 名称 / glob / 正则 | 相册名，默认**精确**（唯一非对称） |
| `album.uuid:` | uuid 前缀 | 相册 uuid 前缀 |
| `uuid:` / `uuid=` | uuid 前缀 / 全串 | 资产 uuid 前缀 / 精确 |
| `group:` / `group=` | 组 uuid 前缀 / 全串 | **组成员**（schema v2 的组；组自身软删不算）。`group.uuid:` 是同一个键 |
| `grouped:` | bool | 在（不）在**任意**组里：`grouped:true` / `grouped:false` |
| `size:` / `size=` | 数值（可带单位）/ `a..b` / `>=n` | 文件大小（`file_size`）。不带单位 = 字节，可跟 `kb` / `mb` / `gb` / `tb`（1024 进位）；`filesize:` / `file_size:` 是别名 |
| `width:` `height:` | 数值 / `a..b` / `>=n` | 像素宽 / 高（`w:` / `h:` 是别名） |
| `dim:` / `dim=` | `WxH`（两侧各自可比） | 分辨率：`dim:1920x1080`、`dim:>=1000x>=1000`、`dim:1920x`（只管宽）。分隔符 `x` / `X` / `×` / `*`；`dimension:` / `dimensions:` 是别名 |
| `favorite:` | bool / 数值 / `a..b` / `>=n` | 收藏（`fav:` 是旧别名；`true/false` = 1/0） |
| `deleted:` | bool | 软删（`deleted:true` 同时放行软删、加正向条件） |
| `untagged:` | bool | 无任何**人手打的**标签（软删标签、系统标签都不算，见 §3 末） |
| `hidden:` | 只能 `hidden:true` | 隐藏（唯一语法糖，见 §3） |
| `city:` / `after:` / `before:` / `name:` / `fav:` | — | 旧键，保持原语义（`name:` = `original_name` 的 glob；`city:` 默认包含；`after:`/`before:` = `taken_at` 闭区间上下界） |
| `sort:` | `[-]field[:dir]` | 排序修饰符（§6） |
| `in:` | 相册 uuid | 旧写法：这个视图的**集合口径**（虚拟 / 物理相册），最多一个 |
| `order:` | 旧排序键 | 旧写法：`taken_at_asc` 等一档默认排序键 |
| `groups:` | `expand` / `flat` | 组展开开关（§6.1）。**只管折叠、不管方向** —— 与 `order:` / `sort:` 正交。`true` / `false` 是同义写法，回写只写术语那一份 |
| `include-hidden:` | bool | 旧写法：只**放行**隐藏（不要求"被隐藏"） |

---

## 2. 标签：名字层 × 类型层

名字层（每个节点都有；别名也是节点，有 uuid / name / display_name）：

| 字段 | 性质 | 进路径解析 | 进名称搜索 | i18n |
| --- | --- | --- | --- | --- |
| `tags.name`（= actual_name） | 稳定标识 | ✅（优先） | ✅ | ❌ |
| `tags.display_name` | 展示属性 | 回退（见下） | ✅ | ✅（库里那一列） |
| `tag_aliases.name` / `display_name` | 别名节点的名字 | ✅ 段名 | ✅ 别名入口 | ✅ |

类型层：普通节点（`tags`）／物理别名节点（`tag_aliases.target_tag_uuid`）。
**别名身份只影响"命中后跳哪"**：命中别名一律规范化到 target，再按 `:` / `=` 展开。

**路径 vs 名称的唯一判定：值里有没有 `/`。**

* **路径模式**（含 `/`）：逐段走。`/` 开头 = 根锚定（绝对路径）；否则 = **后缀路径**
  （以这几段结尾的节点）。段名**先比 actual_name**（标签段名 + 别名段名），
  这一趟一个都没配上才回退 `display_name`（界面上的路径由展示名拼成，旧路径仍要能
  解析；actual 命中优先 → 同名展示名不会把路径变歧义）。
  命中别名节点 → 跳到 target 再往下走。
* **名称模式**（不含 `/`）：`actual_name` ∪ `display_name` ∪ 别名入口，命中后规范化到
  target，再按 `:` / `=` 展开。
* `*/name`：只比 `actual_name`（排除显示名 / 别名的"模糊命中"）。

写法速查：

| 写法 | 语义 |
| --- | --- |
| `tag:/aaa` | 根下 aaa 及其子树 |
| `tag=/aaa` | 根下 aaa 节点自身（不展开） |
| `tag:bbb/aaa` | 后缀路径（以 `bbb/aaa` 结尾的节点）→ 子树 |
| `tag=/bbb/aaa` | 后缀路径的节点自身 |
| `tag:aaa` | 名为 aaa 的所有节点各自子树并集（actual ∪ display ∪ 别名入口） |
| `tag=aaa` | 名为 aaa 的节点自身 |
| `tag:*/aaa` | 仅 `actual_name == aaa` 的节点子树 |
| `tag.uuid:f1e2` | uuid 前缀锚定 → 子树 |
| `tag.uuid=f1e2` | uuid 前缀锚定 → 节点自身 |

**子树展开**：节点 + 全部子孙 + **子树下别名指向的标签及其子树**（一跳）—— 与隐藏闭包
（`repositories/utils/visibility.py::hidden_closure_sql`）同一口径。

**消歧梯度**：名称 → 后缀路径 → 绝对路径 → uuid 锚定。查询结果的 `Asset` 不带标签路径
（要路径看 `GET /api/tags` 的 `path` / 标签树）。

**系统标签**：`hidden`、`__system__`、`duplicate`、`keep` 的 `name` 稳定（身份按哨兵 uuid），
`display_name` 是库里那一列（当前单语言，不是按 locale 切换的表）。要跨语言稳定 → 用
`tag:sys…` 实际名或 `tag.uuid:`。

---

## 3. 隐藏语义

隐藏 = **标签集合**：`hidden` 标签（哨兵 `HIDDEN_TAG_UUID`）及其子树 + 子树下别名指向的
标签子树。它不在用户语法里直接出现，只有**一个糖**：

```
hidden:true  ≡  CompileContext.allow_hidden = true      # 撤销默认排除（作用域）
              ∧  Leaf(hidden)                            # 正向条件：命中隐藏集（进布尔树）
```

* `hidden:false`、`-hidden:true`、`hidden:` 被否定（如 `-(tag:x OR hidden:true)`）→ **语法错误**。
* 默认排除隐藏由 `visible_where` 第 3 段实现（唯一实现，`hidden_closure_sql`）——
  查询层**不重写**这段 SQL，只通过 `CompileContext` 撤销它。
* 作用域标志与正向条件解耦：否定条件（`-tag:X`）**不触发撤销**。
* 代价："某标签含隐藏"要显式 OR：

```
tag:私密                              # 仅非隐藏的私密
hidden:true tag:私密                  # 仅隐藏里的私密
tag:私密 OR (hidden:true tag:私密)    # 两边都算（作用域由 OR 的那一支决定）
```

`CompileContext`（`service/query/service.py`）只有两个标志：

| 标志 | 由谁置位 | 效果 |
| --- | --- | --- |
| `allow_hidden` | `hidden:true` / 旧 `include-hidden:true` | 放行 `USER_HIDDEN` |
| `allow_deleted` | `deleted:true`（正向出现） | 放行 `DELETED` |

`include-hidden:true` 是旧写法：**只放行、不要求**（`hidden:true` 是"只看隐藏"）。

### 系统标签不算"标签"

`untagged:true` = **没有人手打过标签**。两类绑定不算数：

* **软删的标签**（详情页上已经看不见，同一口径）；
* **系统标签** —— 服务自己写的：`hidden` 与整个 `__system__` 子树
  （`duplicate` / `keep` / 以后服务新增的）。

理由：去重服务会给几万条资产打 `__system__/duplicate`，如果它们算"有标签"，
开一次去重就会让「只看无标签」凭空少掉几千条从未被人标过的资产。

判据是 `repositories/utils/visibility.py::system_tag_uuids_sql()`（
`hidden` ⊎ `__system__` 两棵种子的闭包，与可见性共用同一条 CTE）——**闭包**
不是白名单，服务在 `__system__` 下新长的标签自动被算进来。

---

## 4. 文件名字段

裁切规则与 `os.path.splitext` 一致（按**最后一个** `.` 切；切点前只有点则不切）：

| 文件名 | stem | ext |
| --- | --- | --- |
| `a.b.c.jpeg` | `a.b.c` | `.jpeg` |
| `noext` | `noext` | `""` |
| `.bashrc` | `.bashrc` | `""` |
| `a.` | `a` | `.` |
| `..a.png` | `..a` | `.png` |
| `file_abcd （1）.cpoy.png` | `file_abcd （1）.cpoy` | `.png` |

`assets.stem` / `assets.ext` 是 **schema v2 的 VIRTUAL 生成列**（表达式唯一来源
`utils/filename.py`；测试与 `splitext` 逐例比对）。`ext` **带点**（`.png`）。

匹配模式（`file:` / `stem:` 相同，区别只在列）：

| 写法 | 语义 | SQL |
| --- | --- | --- |
| `file:IMG` | 前缀（默认） | `original_name LIKE 'IMG%' ESCAPE '\'` |
| `file:*abcd*` | 通配（`*` / `?`） | `LIKE '%abcd%' ESCAPE '\'` |
| `file=IMG_001.png` | 精确 | `LIKE 'IMG\_001.png' ESCAPE '\'` |
| `file:/^IMG_\d+$/i` | 正则（`REGEXP`） | `original_name REGEXP '/^IMG_\d+$/i'` |
| `ext:png` | 语法糖 | `ext LIKE '.png' ESCAPE '\'` |

* 前缀 / 通配 / 精确走 `LIKE` → **ASCII 大小写不敏感**（SQLite 默认）。**非 ASCII 的大小写
  不敏感不支持**（要 UDF）；正则走 `REGEXP`（`utils/regexp.py`，连接上注册），默认区分大小写。
* 用户输入里的 `%` `_` `\` 一律转义（字面量）。
* `ext:` 只接受普通字符串；要求 golb / 正则 → `file:` / `stem:`。
* 无尾缀的 `png` 文件：`file:png` ✅、`stem:png` ✅、`ext:png` ❌。
* `ext` 不可信（`.cpoy.png` 实际是 png）→ 要按真实格式筛用 `mime:`。

---

## 5. MIME

| 写法 | 语义 | SQL |
| --- | --- | --- |
| `mime:video` | 所有 `video/*`（顶层类型） | `mime_type = 'video' OR mime_type LIKE 'video/%'` |
| `mime:video/mp4` | `video/mp4` 及更细子类型 | `= 'video/mp4' OR LIKE 'video/mp4/%'` |
| `mime:mp4` | 末段名称模式 | `LIKE '%/mp4' OR = 'mp4'` |
| `mime=video/mp4` | 精确 | `mime_type = 'video/mp4'` |

值不含 `/` 时按**顶层类型表**（`dto/query_ast.py::MIME_TOP_LEVELS`）分流：
`image` / `video` / `audio` / `text` / `application` … → 前缀；其余（`mp4`、`jpeg`）→ 末段。

---

## 6. 排序

```
sort:field            升序
sort:-field           降序
sort:field:desc       显式降序
sort:-field:asc       报错（方向冲突）
```

多级成链：`sort:-created sort:file` → `ORDER BY (created_at IS NULL) ASC, created_at DESC,
(original_name IS NULL) ASC, original_name ASC, (id IS NULL) ASC, id DESC`。

| 字段 | 列 |
| --- | --- |
| `file` / `filename` / `name` | `original_name` |
| `stem` / `ext` | 生成列 `stem` / `ext` |
| `created` / `created_at` | `created_at` |
| `updated` / `modified` / `modified_at` / `updated_at` | `modified_at` |
| `size` | `file_size` |
| `duration` | 生成列 `duration`（`exif_json.duration`，秒） |
| `favorite` / `rating` | `is_favorite` |
| `mime` / `uuid` / `taken` / `deleted` | 同名 / 同义列 |
| `id` | `assets.id`（内部顺序，白名单里的额外一档） |
| `random` / `rand` | `RANDOM()`（无稳定顺序） |

* 白名单映射列名，用户输入不拼 SQL。NULL **永远排最后**（升序降序都一样）。
* 链尾自动补 tie-break：**`assets.id`**，方向跟最后一格一致（历史契约
  `taken_at DESC, id DESC` 保持住；索引与邻居 seek 都按它对齐）。
  > 偏差点：设计稿写 `uuid ASC`。`id` 是唯一且局部单调的，换成随机 `uuid` 会让
  > `idx_assets_active_taken_id` 与"上一张/下一张"的稳定序都失去索引。
* `sort:` 不进布尔树、不触发 `include_hidden`。旧 `order:` 键等价于一格链
  （`order:taken_at_asc` ≡ `sort:taken`）。
* 没有 `sort:` / `order:` 时用集合自己的默认排序（`AssetSet.order_key`）。

### 6.1 折叠（`groups:`）不是第五档排序

组展开（`groups:expand`）**不决定正逆方向**，所以它不是 `sort:` 链里的一格，
而是与排序并列的**修饰符**：

```
in:<相册> order:taken_at_desc groups:expand     ✅ 四档排序随便搭
groups:flat                                     ✅ 显式要求平铺
groups:maybe / groups: / -groups:expand         ❌ 报错
```

* **它只管折叠**：块内顺序恒为 `sort_order, asset_id`（代表排最前），块的**排位**
  由**代表资产**的排序键决定 —— 方向仍然由 `order:` / `sort:` 那一档说了算，两者
  互不覆盖（块内顺序不是方向，是组自己的 `sort_order`）；
* **它只作用于在组里的那部分资产**：不在任何可见组里的资产照旧各占一行、位置不变
  （见 `docs/ALBUM_QUERY.md` §12）；
* **没写这一条 = 用相册自己的口径**：scope 型虚拟相册（All / Duplicates / Offline /
  Hidden）本来就展开，物理相册 / 回收站本来就平铺；写 `groups:flat` 才能把展开的
  相册压平（Web 搜索栏的 `⧉` 开关就是这么写的）；
* **带搜索条件时**：`groups:expand` + 条件（`size:>1mb`、`tag:x`…）**报错** ——
  条件只能落在外层 WHERE 上，item 源没有它的位置。相册口径带来的展开遇上有条件时
  自动退回 flat（与这一版之前一致），不报错；
* 修饰符的重复出现规则与 `order:` 一致：后写的赢。

## 7. 分页

| 分页 | 适用 | 要求 |
| --- | --- | --- |
| `cursor` | 稳定排序（默认） | 链尾有唯一 tie-break（有：`id`） |
| `offset` | `sort:random` 或调用方显式 | 无 |

* cursor = 排序键值（含 tie-break）的 **base64(JSON 数组)**（不透明串）。回传时用
  `seek_predicate` 续读：把"行在排序空间里的位置"参数化（方向 / NULL / 多级链都由参数
  决定），**与"上一张 / 下一张"共用同一份比较逻辑**。
* 响应（`POST /api/query/assets`）：`pagination` = `"cursor"` / `"offset"`；`next_cursor`
  （最后一页 / 随机排序为 `null`）；`total` 始终是**整个集合**的命中数。
* `sort:random` + `cursor` → cursor 被忽略，响应标记 `pagination="offset"`。
* 过滤（子树展开、隐藏排除、否定）先算完，再排序分页。

---

## 8. SQL 编译要点

| 谓词 | SQL 形状 |
| --- | --- |
| 标签（子树 / 节点） | `assets.id IN (SELECT asset_id FROM asset_tags WHERE tag_uuid IN (…))`；空集 = `1 = 0` |
| 相册 | `assets.id IN (SELECT aa.asset_id FROM album_assets aa JOIN albums al … WHERE al.is_deleted = 0)` |
| 隐藏 | `assets.id IN (hidden_closure_sql())` |
| 否定 | `NOT (<子句>)` —— 对子树整体取反，**绝不**退化成 `tag_uuid != X` |
| 软删 | `assets.is_deleted = ?` |
| 未标签 | `assets.id NOT IN (SELECT at.asset_id FROM asset_tags at JOIN tags t … WHERE t.is_deleted = 0 AND at.tag_uuid NOT IN (hidden_closure))` |
| 文件名 | `LIKE ? ESCAPE '\'` / `REGEXP ?`（见 §4） |
| MIME | 见 §5 |

* 参数顺序 = `?` 在 SQL 里的顺序：可见性段（`visible_where`）在前，条件树（`compile_condition`）在后。
* 字段名（列名）、比较方式、模式全部过白名单（`dto/query_ast.py::KIND_TEXT_COLUMNS` /
  `KIND_NUMBER_COLUMNS`、`repositories/utils/query_expr.py`）；**用户输入只作为 `?` 的绑定值**。
* 索引：子树展开目前是一次 `IN (…uuid 列表)`（uuids 由服务层在内存里算，一条查询共用一份
  标签索引）。隐藏闭包是**相关子查询里的递归 CTE**（深度上限 64）。高频标签可再上闭包表
  —— 属优化项，不属于语义。
* 新列索引：`original_name / stem / ext` 各有一份 `COLLATE NOCASE` 索引（前缀 `LIKE` 能命中）；
  `duration` 有普通索引。

---

## 9. 边界与已知偏差

| 场景 | 处理 |
| --- | --- |
| 值含空格 / 括号 / 以 `-` 开头 | 引号 |
| 值含冒号 | 第一个分隔符切分，其余归值 |
| 正则 / 引号未闭合 | 报错（ValueError → Web 400） |
| `sort:-x:asc` | 报错（方向冲突） |
| `sort:random` + cursor | 降级 offset |
| `hidden:false` / `-hidden:true` | 报错 |
| `include-hidden:maybe` | 报错 |
| 括号不配对 / 悬空 `OR` `AND` | 报错 |
| 无尾缀的 `png` | `file:png` ✅ `stem:png` ✅ `ext:png` ❌ |
| 隐藏文件 `.bashrc` | `stem=.bashrc`、`ext=""` |
| 逻辑相册（`query_spec`）循环引用 | **未实现**：`album_type = 1` 还没开放（`docs/ALBUM_QUERY.md` §8 期 2），`album:` 只按**物理相册名**匹配，无需展开 / 无需 visited set |
| `hidden:true` + 隐藏内的标签 | 正常命中 |
| `tag:私密`（私密在隐藏子树内） | 结果为空（不做自动提升） |
| `tag:aaa`（actual / display / 别名都中） | 并集；精确用 `tag=aaa` 或 `tag:*/aaa` |
| 显示名含 `/` | 禁止（`/` 是路径分隔符） |
| 路径段用展示名 | **回退**支持（§2；actual 命中优先）—— 对设计稿"路径只用 actual_name"的偏差 |
| 非 ASCII 大小写 | `LIKE` 只对 ASCII 不区分（SQLite 默认）；不支持 Unicode ci |
| tie-break | `assets.id`（方向跟最后一格）—— 对设计稿 `uuid ASC` 的偏差 |
| `favorite` 取值 | 列为 0..5（v4 放宽 CHECK），UI 目前只写 0/1；`favorite:3` 可查但不会有新数据 |
| `deleted:` | 正条件 + 放行 `DELETED`；**源删除**（`SOURCE_DELETED`）仍隐藏，不进 `deleted:` 口径 |
| 空查询 | 默认可见集（`is_deleted = 0` + 排除隐藏） |
| `size:` 单位 | 1024 进位（`kb` = KiB，与资源管理器显示一致）；`size:10zb` 这类不认识的单位**报错**，不静默当 0 |
| `dim:` 缺分隔符 | 报错（要 `WxH`）；某一侧留空 = 那一侧不设限（`dim:1920x`） |
| `group:` 空值 | 报错（要组 uuid 或它的前缀）；组的 uuid 从 `dedupe.groups` 的 `group_uuid` 拿 |
| 组搜索 vs 展开流 | **搜索永远 flat**：`group:` / `grouped:` 回答"属于哪个组"，不改结果的折叠方式；要折叠就写 `groups:expand`（§6.1），但它**不能**与搜索条件同时出现 —— 报错，不静默降级。折叠本身见 `docs/ALBUM_QUERY.md` §12 |
| `groups:expand` + 搜索条件 | 报错（条件只在外层 WHERE 上求值）；相册口径带来的展开则自动退回 flat |
| `groups:maybe` / `-groups:expand` | 报错（只认 `expand` / `flat`（或 `true` / `false`），没有否定） |

## 10. 实现位置

| 关注点 | 文件 |
| --- | --- |
| AST / 语义叶子 / 排序链类型 | `dto/query_ast.py`、`dto/asset_set.py` |
| 词法 + 递归下降 + 回写 | `dto/query_expr.py` |
| 消歧（标签 / 相册 / 上下文 / cursor 编解码） | `service/query/service.py` |
| 标签索引（名称 / 路径 / 后缀 / uuid 前缀 / 别名 / 子树） | `service/tag/resolve.py`（`TagService.resolver()`） |
| 谓词编译（注册表 + 白名单） | `repositories/utils/query_expr.py` |
| 排序 / seek / cursor 键列 | `repositories/utils/asset_order.py` |
| 可见性（含隐藏闭包） | `repositories/utils/visibility.py` |
| 正则 UDF | `utils/regexp.py` + `infrastructure/database/connector.py` |
| stem / ext 生成列表达式 | `utils/filename.py` + `resources/sql/media_library_schema.sql`（v4） |
| 迁移 | `infrastructure/database/migrations/v1_to_v2.py` |
| HTTP | `web/api/query.py`、`web/api/assets.py`（`expr` 透传） |
| Web UI | `web/static/js/views/search.js`、`web/static/js/api.js`、`web/static/js/app.js` |
| 测试 | `tests/test_query.py` |

Web 侧（`search.js` / `app.js`）仍用旧写法拼表达式（`in:<相册 uuid>` + 搜索词 +
`order:<键>` + `groups:<档>`），它们与新语法是同一套求值（`in:` / `order:` /
`groups:` 都是合法写法）。搜索栏右边的四档排序与 `⧉` 折叠开关**互不覆盖**：前者
写 `order:`（管方向），后者写 `groups:`（管折叠）。
用户可以在简单模式 / 命令模式里直接敲新语法（`(tag:A OR tag:B) -tag:C sort:-created`）。
