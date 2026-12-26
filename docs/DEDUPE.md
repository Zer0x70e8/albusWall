# 去重：找重复、打系统标签、放进「可能重复」相册

一句话：**同源内**按 `(file_hash, file_size)` 分组，一组里 2 条以上就算"可能重复"；
**每一条**都挂上系统标签 `__system__/duplicate`，再按名称规则选出「优先保留」的那一条
**额外**挂 `__system__/keep`；这些资产同时出现在相册页底栏的「可能重复」视图里。

代码位置：

| 层 | 文件 | 看什么 |
|---|---|---|
| 常量 | `common/constants/dedupe.py` | 标签路径、中文展示名、`（数字）`尾缀模式 |
| 常量 | `common/constants/albums.py` | 虚拟相册 `…0005` 的哨兵 uuid |
| 规则 | `service/dedupe/rules.py` | `dedupe_rules` 的解析与匹配（条件组与导入规则共用） |
| 条件 | `service/rule_match.py` | `AssetAddress` / `RuleMatchSpec`（导入规则与去重规则**同一份**） |
| 服务 | `service/dedupe/service.py` | 分组 → 过规则 → 选保留者 → 差集写标签 → 广播；**清理**（`clean`） |
| 读 | `repositories/dedupe.py` | 重复组扫描、现有绑定（算差集用） |
| 视图 | `service/view/service.py` | `duplicate` 库视图（成员 = 挂着重复标签的资产） |
| 存储 | `resources/sql/media_library_schema.sql`（v2） | `ingest_source.dedupe_rules` + `idx_assets_dedupe_hash` |

---

## 1. 什么时候跑

两条入口，都是**被动**的（没有常驻线程、没有周期任务）：

1. **导入完成后自动**：装配层把 `ImportService.assets_imported` 接到
   `DedupeService.run()`（`service/__init__.py::_wire_import_to_dedupe`）。
   载荷里 `ok == 0`（这一轮什么都没入库）时直接返回。
2. **手动**：`albuswall dedupe.run [--source_id N]`。
3. **清理**（删东西的那一步，**只有手动**）：`albuswall dedupe.clean`，见 §5.1。

一轮去重是**同步语义**（不是累加）：算出"这一轮应有的绑定"→ 与库里现有绑定做差集
→ 缺的补、多的撤。所以：

* 重复项被删 / 被软删 / 命中"不参与去重"的规则后，**旧标签会被撤掉**；
* 同一个库重跑一轮是幂等的（`added` / `removed` 都是 0，也不广播信号）；
* 只动"归服务管"的标签（默认那两个 + 规则里写到过的路径），**用户自己的标签一个都不碰**。

线程：`run()` 通常跑在**导入 worker 线程**上（信号就是在那里发的）。它只写库、只发
`duplicates_changed`（订阅方按跨线程处理），不碰主线程状态 —— 与导入链路在 worker
线程里打标签是同一套做法。

---

## 2. 判「重复」的口径

```
组键 = (source_id, file_hash, file_size)
```

* **同源内比较**：两个源里的同哈希文件互不算重复（跨源比较以后再扩，规则形状不用改）；
* **尺寸兜底**：只比哈希不够稳，`file_size` 一起进组键（哈希被规则改过 / 碰撞都被它拦住）；
* **只算活着的资产**：未软删、源未下线（`lifecycle_asset_where`）。**用户隐藏不影响** ——
  藏起来不等于不是重复的；
* 一组里**至少两条**参与资产才算重复（少于两条 = 这一组散掉，标签会被撤）。

⚠️ 状态里**没有**一个 `is_duplicate` 列：重复这件事的**唯一真源是标签绑定**
（`asset_tags`）。相册视图、`dedupe.groups`、标签筛选读的都是它，不存在"标签说重复、
列说不是"的分叉。

---

## 3. 打什么标签

| 标签路径 | `display_name` | 打给谁 |
|---|---|---|
| `__system__/duplicate` | 重复 | 同组里**每一个**重复项 |
| `__system__/keep` | 保留 | 同组里被选为「优先保留」的那**一个**（额外再挂一个） |

* **挂在 `__system__` 根下**，不是主根：一眼能看出"这是程序加的"，也方便
  `tag.list` 时整支折叠。根与两个子标签建的时候会写中文 `display_name`
  （`__system__` → 系统、`duplicate` → 重复、`keep` → 保留）—— 路径是 ASCII（稳定、
  能写进规则），界面看到的是中文（见 `docs/TAG_STRUCTURE.md` §2.1）。
* 「两个或多个相同就都打标签」：**不是**只标一个。保留标签只是"再多标一个"，
  用来把主本筛出来（`tag.assets <保留标签>` 就是一份"可以留下的清单"）。
* 筛选口径是**子树**：`__system__` 这个父标签一筛就是整支（见 `TAG_STRUCTURE.md` §2.2），
  所以也能"看所有被系统标的图"。

### 「优先保留」怎么选

`service/dedupe/service.py::keep_rank`（升序，第一条中选）：

1. 逻辑名（**去尾缀**的 stem）末尾**没有**「（数字）」结构的排前面 ——
   `壁纸.png` 胜过 `壁纸（1）.png`；全角 `（）` 与半角 `()` 都算，括号内可有空白
   （模式见 `common/constants/dedupe.py::SEQUENCE_SUFFIX_RE`）；
2. 名字**长**的排前面（`-len(stem)`）；
3. 兜底（与偏好无关，只为确定性）：父目录字典序 → `uuid`。

第 3 条保证"同一份内容每次选出的保留者是同一个"——否则跑两轮标签就会抖。

---

## 4. 按源配置规则（`ingest_source.dedupe_rules`）

形状与导入规则同源（`ingest_source.import_rules`）：**一个 JSON 数组，一个元素一条规则**，
条件是同一套 `match`，动作为去重自己的三样。

```json
[
  {
    "name": "raw-no-dedupe",
    "match": { "parent_dirs": ["raw"], "suffixes": [".png"] },
    "dedupe": false
  },
  {
    "match": { "names": ["wall-*"] },
    "tags": ["__system__/duplicate"],
    "keep_tags": ["__system__/keep"]
  }
]
```

* `match` —— 与导入规则**逐字同一套**（`parent_dirs` / `names` / `suffixes`，组间 AND、
  组内 OR，`parent_dirs` 任一祖先命中即可）。缺省 = 命中该源的**全部**资产；
  实现在 `service/rule_match.py`，两个规则模块共用（同一个 JSON 只有一种判定）。
* `dedupe` —— 命中后是否**参与**去重（默认 `true`）。写 `false` 就是"这个目录 / 这类文件
  别去重"；
* `tags` —— 重复项打的标签（默认 `["__system__/duplicate"]`）；
* `keep_tags` —— 保留者额外打的标签（默认 `["__system__/keep"]`）。

覆盖语义：命中规则**全部**生效、**后命中的覆盖先命中的**，三样**各自整份覆盖**。
只有显式写了某个键（或显式写 `[]`）才会改那一项 —— 一条只配 `tags` 的规则不会把前面
规则设的 `dedupe: false` 冲掉。

没有规则 / 什么都没有命中 = 默认口径（参与 + 默认两个标签）。

### 怎么改

```bash
# 整份替换（[] = 清空回默认口径）
albuswall source.update 3 --dedupe_rules '[{"match":{"parent_dirs":["raw"]},"dedupe":false}]'
albuswall source.update 3 --dedupe_rules_file ./dedupe.json

# 看生效的规则 + 人话摘要
albuswall dedupe.rules 3
albuswall dedupe.rules-help --field match.parent_dirs

# 立刻重算（改完规则、或改完库之后）
albuswall dedupe.run            # 全部源
albuswall dedupe.run --source_id 3
albuswall dedupe.groups         # 只读：现在有哪些重复组、每组保留谁
albuswall dedupe.status         # 组数 / 重复资产数 / 规则快照状态
albuswall dedupe.reload-rules   # 重读快照（正常改配置不用手动调）

# 真的把多余的那份收走（run 永远不删东西；这条才删）
albuswall dedupe.clean --dry_run           # 先看：会删谁、保留谁、能回收多少
albuswall dedupe.clean --source_id 3      # 只清理这个源
albuswall dedupe.clean --limit 100        # 分批删（剩下的下一轮再说）
```

规则是**配置**：只在启动时读一次（`DedupeService.start()`），所以改完要重读快照 ——
装配层已经把 `source_changed` 接到 `reload_rules()` 上了，UI / CLI / Web 的写路径都会
发那个信号；**直接改库**才需要 `dedupe.reload-rules`。

Web 侧同一个字段：`POST/PATCH /api/sources` 的 `dedupe_rules`（数组或 JSON 文本）。
Qt 源详情页的规则编辑器目前**只编辑 `import_rules`**：那里的写路径不会碰
`dedupe_rules`（不写这个字段 = PATCH 不改它），所以用界面改名 / 改路径不会把去重规则
抹掉。

---

## 5. 「可能重复」相册

和回收站同一个位置（相册页底栏那一栏 = **库视图**），同样不落 `albums` 表：

| | |
|---|---|
| 哨兵 uuid | `00000000-0000-0000-0000-000000000005`（`VIRTUAL_ALBUM_DUPLICATE_UUID`） |
| scope | `duplicate`（`ViewService.SCOPE_DUPLICATE`） |
| 成员 | 挂着 `__system__/duplicate` 标签的资产 |
| 排法 | 与「全部」同键（`taken_at`，见 `repositories/utils/asset_order.py`） |
| 标题 / 图标 | `library.<scope>` 纯 key（`keys.ini`）+ `library_duplicate.svg` |

成员**由标签派生**（不是另存一份成员表）：去重服务只写标签，相册视图立刻跟着变，
不会出现"标签说重复、相册里没有"。

技术上它比其它库视图多走一步：`deleted` / `offline` / `hidden` 的成员是"某个隐藏原因"
（`AssetVisibility.only`），而 `duplicate` 的成员是"挂着某个标签"。所以
`AssetVisibility` 多了一个**成员切片** `member_tag_uuids`：

```
member_tag_uuids=None        # 不限制（默认）
member_tag_uuids=()          # 这一类一个都不要（标签还没建出来 → 视图是空的）
member_tag_uuids=("uuid",)   # 只保留绑定了这些标签之一的资产
```

标签 uuid 由 `ViewService._virtual_visibility` 现查（按路径问标签仓储），SQL 侧是
`assets.id IN (SELECT … FROM asset_tags)`。**`None`（不限制）绝不会在这里出现** ——
解析失败只会让视图空着，不会退化成"整个库都给看"。

---

## 5.1 清理（`dedupe.clean`）—— 唯一会改资产集合的动作

`run` 只打标签、只建组，**一条资产都不删**。"把多余的那份收走"是单独一条手动命令：

```bash
albuswall dedupe.clean                 # 全部源：每组的非保留项 → 回收站
albuswall dedupe.clean --source_id 3   # 只清理一个源（去重本来就是按源分组）
albuswall dedupe.clean --dry_run        # 只出计划：会删谁 / 留谁 / 能回收多少字节
albuswall dedupe.clean --limit 50      # 本轮最多删 50 条（分批，剩下的下一轮）

# 同一个清理的**作业入口**：提交完就走，回头再问跑到哪了
albuswall dedupe.clean-async --source_id 3   # → job_id
albuswall job status <job_id>                # 状态 / 进度（分组→撤标签→送回收站→同步）/ 结果
albuswall job wait   <job_id>                # 阻塞等它跑完（期间照样有进度条）
albuswall job list                           # 最近提交过什么
```

`dedupe.clean` 与 `dedupe.clean-async` 是同一个 `DedupeService.clean`，只是入口不同：
前者连着等（进度走多段回传，终端上画进度条），后者交给后台作业（进度记在作业记录上，
随时用 `job status` 看）。判"谁是重复、保留谁"的口径两处完全一致。

口径与 `run` **完全同源**（同一份分组扫描 + 同一套 `dedupe_rules` + 同一个
`pick_keep`），所以不会出现"标签说保留 A、清理却删了 A"。

| 步骤 | 做什么 |
|---|---|
| ① 计划 | 每组选 `pick_keep`，其余进"要删"名单；保留者**永不**在名单里（它就是派生组的代表，删了组会散开） |
| ② 撤标签 | 被删资产上的**系统标签先撤掉**（`list_tag_bindings` 只看 `is_deleted = 0`，进了回收站就看不见了 —— 不撤的话恢复回来会带着一个不再成立的 `duplicate` 标签） |
| ③ 送回收站 | 走 `AssetOpsService.trash`（服务层写入口 → 广播 `assets_changed`，界面跟着变）。**不是硬删**：文件由回收站保留期清掉（默认 30 天），期间 `trash.restore` 可恢复 |
| ④ 收尾同步 | 自动跑一轮**全源** `run`：组里只剩一条 → 不再算重复 → 派生组**退役**、保留者身上的 `duplicate` / `keep` 一并撤掉（它确实不再是重复项了） |

返回的计数：`groups`（头一轮命中的组数）、`candidates` / `bytes`（计划删除数与总字节）、
`tags_removed`（撤掉的系统标签绑定）、`trashed` / `already_deleted` / `missing`（真的删了
多少 / 已被别处删 / 不见了）、`follow_up`（收尾那一轮全源同步的计数，`None` = 没跑）、
`items`（**只有** `--dry_run` 才带：每条的 `group_uuid` / `keep` / `asset_uuid` /
`file_path` / `file_size`）。

几点要清楚的：

* **幂等**：清理之后再跑一次，重复组已经没了 → `candidates` 为 0、零写（连收尾同步都不跑）；
* `--source_id` 只限制**删除**范围；收尾那一轮同步是全源的（只同步单个源时
  `retire_stale=False`，不会再成立的派生组会一直留着已删的成员行）；
* `--limit` 只是截断批量：没轮到的组照旧是重复组（标签和组都在），下一轮接着删；
* 命中 `dedupe: false` 的资产根本不算重复项 → 清理也不碰；
* 用户标签不碰（只撤"归服务管"的路径）；用户在**自己建的组 / 相册**里放过的资产也会
  被送进回收站 —— 成员行还在，`trash.restore` 恢复后原样回来；
* 保留者身上的 `keep` 标签会被收尾那一轮撤掉：它已经不再是重复项，这条记录不留痕。

---

## 6. 数据与升级

schema v2（`connector.SCHEMA_VERSION = 2`）加了两处，旧库由
`migrations/v1_to_v2.py` 自动补上（升级会打印 WARNING）：

* `ingest_source.dedupe_rules TEXT NOT NULL DEFAULT '[]'`；
* `idx_assets_dedupe_hash ON assets(source_id, file_hash, file_size) WHERE is_deleted = 0`
  —— 同源分组的扫描索引。

一轮去重的开销 = 「一次分组扫描 + 一次绑定扫描 + 差集写」，都与资产总数成线性
（不按重复组数翻倍）。

---

## 7. 常见误解

| 以为 | 实际 |
|---|---|
| 一组只标一个（保留那个不标） | **每个**重复项都挂 `duplicate`，保留者**额外**挂 `keep` |
| 跨源也会被算成重复 | 只比**同源内**（按 `source_id` 分组）；跨源留待以后 |
| 哈希相同就算重复 | 还要 `file_size` 一致（兜底） |
| 用户隐藏的资产不参与去重 | 隐藏只影响"看不看得见"，去重照算 |
| 标签是累加的、旧标签会一直挂着 | 同步语义：组散掉 / 被规则排除 → 旧标签被撤 |
| 去重服务会撤掉我自己打的标签 | 只动"归服务管"的标签（默认两个 + 规则里写到的路径） |
| 系统标签挂在整个标签树的根上 | 挂在 `__system__` 根下（`__system__/duplicate`、`__system__/keep`） |
| 报告成重复的资产已经被删掉了 | `run` 没有删除行为：只打标签 + 进视图；要真删得自己调 `dedupe.clean`（先进回收站） |
| `dedupe.clean` 是硬删、删完找不回来 | 软删进回收站：文件由保留期（默认 30 天）清掉，期间 `trash.restore` 能捞回来 |
| 清理之后保留者还挂着 `keep` 标签 | 收尾那一轮全源同步会把它撤掉 —— 它已经不是重复项了 |
| 被删掉的（已进回收站的）资产，标签也一起没了 | 系统标签在删之前就撤了；**用户标签**保留在行上（恢复后还在） |
| `dedupe.groups` 会顺手把标签打好 | 它是只读的；要写库用 `dedupe.run`，要删资产用 `dedupe.clean` |
