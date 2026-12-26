# 重构笔记：配置器的包袱史 + 本轮仓储/服务接口收敛

> 面向：下一个接手"清理"的人。
> 上半部分是**方法**（从 git 历史复盘配置器三次重写里，那些被扔掉的东西有
> 什么共同点）；下半部分是**本轮做了什么**（仓储层非必要接口的删除清单、
> 服务层重复代码收敛到 `service/shared.py`）。
>
> 一句话结论：这个仓库的清理从来没有靠"感觉"，靠的是三条可验证的判据 ——
> **零调用点、零第二个消费方、零第二个实现**。凡是能拿 grep 证明的，就不该
> 靠命名品味决定去留。

---

## 一、配置器的三次重写：扔掉了什么，为什么

### 1.1 时间线（`git log --oneline -- src/albuswall/configue`）

| 代 | 代表提交 | 形态 | 结局 |
| --- | --- | --- | --- |
| 0 代 · 旧包 | `f664c69`（删除时） | 单包大模块：`declaration` / `dynamic_declaration` / `setting_schema`(1600 行) / `state` / `typed` / `resolver` | 整包删除，不留兼容层 |
| 1 代 · `configue1` | `95a1931` → `aae9d01`（v3 管道） | `registry` / `resolver` / `backends` / `ports` / `serializer` / `coercion/`(7 模块) / `strictness` / `multi.py` | 被 3 代整体替换 |
| 2 代 · 过渡 | `33ed5b0` `f664c69` | `configue1` 改名回 `configue`，旧包下葬 | — |
| 3 代 · 现在 | `c64b712` | 声明表 + 加载器 + 解析器 + 写回 + 门面；`_reader/` 真 lexer / `_writer/` 保格式 | 持续微调（`5d62cce` `8ecd704` `8b0e7d4` `23b79d5`） |

注意一个容易看错的事实：**3 代不是"更小的代码"，是"更少的形状"**。
`configue1` 是 22 个文件 / 6179 行，现在是 37 个文件 / 8586 行 —— 行数涨了，
但涨的是真东西（INI lexer、保留写回、transform 三段），砍掉的是**抽象层数**。
清理的目标不是行数，是"同一件事只有一个实现"。

### 1.2 逐条：扔掉了什么

**(1) 全仓库零使用的运行时功能 —— 直接删，不迁移。**
旧包有动态配置子树（`@dynamic_state` / `StatefulNamespace` / `StateField` /
`ObservableNamespace`）、TypedDict 视图 `load_typed`、设置结构登记
（`SETTING_SCHEMA` / `SettingGroup` / `SettingItem`）、`StaticConfig` /
`DynamicConfig` 视图、段根 `ConfigField(section)`、`ensure()`。
判据是硬指标：**迁移前全仓库（除旧包自身）零使用**。它们的共同点是"设计时
想象过的能力"，而想象中的能力没有调用点，就只是一份需要维护的形状。

**(2) 单例与隐式身份 —— 删。**
`get_config()` 这种"随便哪都能拿到那个全局配置器"的入口被删掉。理由写在
`c64b712` 里：一个模块要读配置，就通过自己声明的那个命名空间读；
**它不建路径、不自己解析 INI、不猜当前配置器是谁**。同理，
应用身份与平台目录各自收敛到一个定义点（`albuswall.__about__` 与
`platform.app.APP`）—— "两套用户目录同时存在"这种事只会发生在有两个定义点
的仓库里。

**(3) 为"未来可能的多实例"预付的机械 —— 删。**
`multi.py`（多实例装配编排）、`ConfigSpec` / `ConfigAssembler` 能力注册表、
`ports.py` 的 ParserBackend / Serializer 协议、`contextvars` 路由的
`use_config` 作用域、双 strictness 默认值：这一整套在 `c64b712` 里一起被删。
判据是 `2a30b12` 自己写下来的那句话 —— 每修一次都是"跨上下文 close 伤到了
另一个上下文"这类**只有在多实例下才成立的问题**，而产品只有一个配置器。
> 这条最值得记住：**为不存在的场景付出的抽象，会在真实场景里以 bug 的形式收费。**

**(4) 抄两遍的转换/决策 —— 合并成一处。**
`aa85b80` 把 1200 行的 `coercion.py` 拆成 7 层时顺手发现
`_CONTAINER_ORIGINS` / `_OBJECT_REPR_RE` **各定义了两遍**，并把"重复定义"直接
当作"上一轮重构没做完"的证据写进提交信息。3 代干脆把整个 coercion 层去掉，
只留 `resolver/_annotation.py` + `resolver/_convert.py`。
本轮仓储/服务层的清理用的是同一条判据（见 2.2）。

**(5) 会让错误静默通过的"宽容" —— 删掉默认。**
`23b79d5`：读配置文件时曾经把**每一个读到的键都自动登记成配置项**
（`auto_register=True`）。于是 `[log] levle` 这种拼写错误会安静地变成一个
设置项、出现在 `config list` 里，事后无法和真正的声明区分。
改法不是加校验，而是**把默认反转**：读只填**已声明**的行，未声明的键跳过并
聚合一条 WARNING（前 5 个 + 剩余计数）。宽容不是善良，是把错误推迟到别人那里。

**(6) 兼容别名与"以后会用到"的逃生口 —— 删，符号留在 git 里。**
`253bf94` 给这类删除立了一条可验证的判据：**"grep 必须查不到"**，
锚点是符号名而不是可能移动的文件路径。本轮的删除清单（2.1）逐条过了这个判据。

**(7) 行为契约写进文档，而不是留在提交信息里。**
`253bf94` 的理由值得抄：提交信息是历史，不会跟着代码走；散在 14 个模块注释里
的契约，没有人会从顶上读一遍。所以有了随代码走的系统文档（系统边界 /
不变量 I1–I10 / 行为变更史 / 版本策略 / 迁移路径）。

### 1.3 提炼成六条规则（本轮就是照这个做的）

1. **零调用点 = 死接口。** 用 grep/AST 证明，不靠"我记得没人用"。
2. **一个概念只能有一个实现。** 两份实现里，必有一份是没跟上改动的。
3. **一个概念只能有一个身份口径。** uuid 只有 `UUIDLike` 一种入参形态，
   转换只有 `to_uuid` / `as_uuid_str` 两个点。
4. **抽象要 ≥2 个消费方。** 只有一个消费方的抽象层，应该并回消费方。
5. **默认值不许掩盖错误。** 静默登记、静默截断、静默降级，都是把 bug 转交给下一个人。
6. **删除要能在测试里被验证。** 删接口的同时跑全量套件；契约进 `tests/`，不进提交信息。

---

## 二、本轮改动：仓储层瘦身 + 服务层去重

### 2.1 删掉的仓储接口（29 个公开方法）

全部经过"`src` + `tests` 全仓 grep 零调用点"校验；被服务层转发调用的，
连服务层那份一起删（否则只是把死代码往上挪一层）。

| 仓储 | 删掉的接口 | 为什么 |
| --- | --- | --- |
| `AlbumRepository` | `set_cover` | `AlbumService.set_cover` 走 `update()`，import 这条路零调用点 |
| `AssetRepository` | `soft_delete_many`、`restore_many` | 返回 rowcount 的批量子集；`soft_delete_by_uuids` 才回答"哪几条真的变了"，两个入口只会让调用方选错 |
| `AssetRepository` | `add_tag_to_asset`、`remove_from_tag` | 单条版；批量版是它的超集，没有任何调用点 |
| `AssetRepository` | `add_to_album`、`remove_from_album`（单条） | 同上：服务层主语是"一批资产"，单条是 `n == 1` 的特例 |
| `BaseRepository` | `close_current_thread` | 零调用点（连接归 `Connector` 的线程本地管理） |
| `CandidateRepository` | `claim_next_candidate` | 抢占式队列的入口从未接线；导入侧走 `get_pending_candidates` + 状态机 |
| `IngestSourceRepository` | `get_id_list`、`has_source`（`exists` 的别名）、`list_deleted_dtos` | 零调用点；同名能力已有 `exists` / `list_view_dtos` |
| `TagRepository` | `list_tag_uuids` | 零调用点（`list_tags` 已覆盖，且排序口径相同） |
| `ThumbnailRepository` | **整套 id 面**：`update_paths`、`get_paths`、`get_paths_bulk`、`get_task_input`、`clear_and_snapshot`、`clear_and_snapshot_bulk` | 见 2.1 下方说明：uuid 面是唯一实际调用形态 |
| `ThumbnailRepository` | `bulk_update_paths`、`clear_paths`、`clear_paths_under_base_prefix`、`delete_assets_by_source`、`list_all_with_hashes`、`iter_all_paths` | 零调用点（含"巡检/重建"这类设计过但没接线的能力） |
| `TrashRepository` | `get_deleted_by_uuid` | 批量版 `list_deleted_by_uuids` 是唯一实际入口 |
| `ViewRepository` | `get_album_uuids_of_asset`、`locate_in_scope`、`locate_in_album` | 逐资产 N+1 的"在哪几个相册里"与"第几张"；调用方只用到批量成员判定与邻居接口 |

**id 面 / uuid 面为什么必须收敛成一面（`ThumbnailRepository` 是主战场）**：
原先 `update_paths` / `get_paths` / `get_paths_bulk` / `get_task_input` /
`clear_and_snapshot*` 各有 id 与 uuid 两个版本，uuid 版本内部再委托 id 版本。
实际情况是：**uuid 版本有 10 个调用点，id 版本 0 个**，而 id 版本的存在只是把
"我手上是哪个标识"这个问题重新抛给每个调用方。现在方法名回到中性
（`get_paths` 就是"按资产取路径"），参数只收 `UUIDLike`，`assets.id` 彻底留在
SQL 内部。

### 2.2 删掉的服务接口（12 个）

| 服务 | 删掉的接口 | 说明 |
| --- | --- | --- |
| `AssetOpsService` | `ensure_asset_visible` | 零调用点；可见性判定走 `classify_assets` 的批量形态 |
| `AssetTagService` | `list_assets_of_tag` | 零调用点（标签页取资产走 `ViewService`） |
| `TrashService` | `restore_by_uuid` | `restore_by_uuids([x])` 的糖，零调用点 |
| `SourceService` | `has_source`、`source_path_is_dir` | 零调用点；后者是 `Path(...).is_dir()` 的转发（把 IO 埋进服务层） |
| `TagService` | `breadcrumb` | 零调用点（`ancestors` + `get` 拼一下就有了） |
| `ViewService` | `get_album_uuids_of_asset`、`locate_in_album` | 同上，零调用点，且与仓储层一起删 |
| `TrackingState` | `observe` / `unobserve` / `require_source` / `mark_dirty` / `Observer` / `field` 常量 | **整套观察者机制零订阅方**：状态变化一律走 `utils.signals`，一个永远收不到通知的通知渠道只会让"谁会收到"变成没人能答的问题 |
| `dto/thumbnail` | `ThumbnailHashRow` | 它的唯一生产者 `list_all_with_hashes` 被删掉了，DTO 随之成为孤儿 |

### 2.3 合并掉的重复实现（服务层 -> `service/shared.py`）

新建 `src/albuswall/service/shared.py`，只放"**≥2 个服务复用过同一段样板**"的东西：

| 重复样板 | 原来 | 现在 |
| --- | --- | --- |
| `describe` / `__str__` / `__repr__` / `__format__` 四件套 | 18 个服务各写一遍，其中三件**逐字相同** | `Described` 混入：子类只实现 `_describe_fields(*, verbose)`，产出 `key=value` 片段 |
| `_on_main`（送到主循环线程执行） | 源域 4 个服务逐字各一份 | `MainThreadBound` 混入 |
| "广播信号、失败不打断写" | 9 个服务各自 `try: emit / except: log`，另有 4 个服务裸 `emit`（同一件事两种写法，且不保护） | `emit_quietly(signal, sender, **payload)`：**服务层 16 处广播全部**走它 |
| "相册必须是可写的"守卫 | `AlbumService` 与 `AssetOpsService` 各写一遍（靠注释保证"逐字同源"） | `ensure_mutable_album(view_repo, uuid)`；顺序（回收站 → 系统 → 存在性）只有一处 |
| "restore 冲突原因 → 领域枚举" | `AssetOpsService` 与 `TrashService` 各一份映射表 + 各一个函数 | `to_restore_conflict_reason` / `restore_conflict_uuid` |
| uuid 归一化 / 去重 | 每个服务自己 `dict.fromkeys(to_uuid(...))` | `dedupe_uuids` / `uuid_set` |
| `UUIDLike` 别名 | 8 个模块各自 `_UUIDLike = UUID \| str` | `dto/utils.UUIDLike`，一份定义，服务层再导出 |

仓储层的同类收敛：

| 重复样板 | 现在 |
| --- | --- |
| "去重 + SQLite 单条查询变量上限"（`ImportRepository` 一份，`CandidateRepository` 一份） | `sql_helpers.unique_batch(values, *, limit, what)` |
| `AssetRepository._update_many`（两个调用点都随接口删除而消失） | 删掉 |
| `ViewRepository._locate`（两个调用点都随接口删除而消失） | 删掉 |
| `ThumbnailRepository._escape_like`（唯一调用点是被删的 `clear_paths_under_base_prefix`） | 删掉 |
| Presenter 里两个逐字相同的 `_on_album_changed` / `_on_detail_closed` | 合并成 `_sync_tagbar_to_grid()` |

### 2.4 验证方式

```bash
# 1) 全量套件（含 UI / CLI / configue 子包）
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -m full -q
#    -> 1984 passed, 249 skipped

# 2) 默认冒烟（项目级）
.venv/bin/python -m pytest -q
#    -> 46 passed

# 3) 新工具的契约用例（本轮新增）
.venv/bin/python -m pytest tests/test_service_shared.py -q

# 4) 广播出口只有一个
grep -rn "\.emit(" --include='*.py' src/albuswall/service | grep -v emit_quietly
#    -> 只有 service/shared.py 里那一处实现

# 5) 死接口复查：任何被删的名字在全仓都不该再出现（文档除外）
grep -rn --include='*.py' --include='*.md' \
  -e soft_delete_many -e restore_many -e add_tag_to_asset -e claim_next_candidate \
  -e get_album_uuids_of_asset -e locate_in_album -e list_deleted_dtos \
  -e iter_all_paths -e list_all_with_hashes -e observe -e has_source \
  src tests docs README.md
```

`tests/test_service_shared.py` 钉的是 `service/shared.py` 的契约（四件套输出、
广播失败不回滚、uuid 去重顺序、守卫的判定顺序、未知冲突原因降级、
`_on_main` 的两条分支、`unique_batch` 超限抛错）。

---

## 三、还剩下的（下一轮的候选，本轮没动）

1. **`service/config_settings.py`（595 行）** 把"配置门面 + 设置语义 +
   值转换 + UI 条目推导"揉在一个类里，`apply_setting_changes` 的分发表也在这里。
   拆分点很清楚：门面（读/写/落盘）与语义（哪些键需要运行期生效）应当分家。
2. **`service/thumbnail/service.py`（约 760 行）** 同时承担"按需调度 + 落库 +
   文件布局"，`describe` 里的 `mode` 分支说明它其实认识两种存储布局。
3. **`service/__init__.py` 的 `_ARG_MAP`** 是一张手写的构造注入表（15 条）。
   它现在是对的，但每加一个服务就要改它一次 —— 什么时候值得换成声明式的
   "依赖签名即注入"，取决于下一次有人漏改它的时候。
4. **`ui/presenter/*` 里的 `_bind_backend`**（`entry/main.py` 与
   `settings_presenter.py` 逐字相同）可以落到 `Presenter` 基类，但两者的
   handler 语义不同，值得一次专门的重整而不是顺手合并。
5. **`configue/_reader/ini/`** 与 `configue/_writer/ini/` 各自维护一份
   INI 词法认知（读要容忍、写要保格式），目前没有共享的"行模型"。
   若出现第三次重复，就该抽 `_syntax/` 之类的公共层。
