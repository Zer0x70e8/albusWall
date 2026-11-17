# configue 多实例装配（ConfigSlot / register_all / setup_all / close_all）

## 谁在用

应用启动时（boot 的 `main._assemble_config`）为「主配置 + cache 配置」各声明
一个 `ConfigSlot`：cache 目录先由 `infrastructure.cache.ensure_cache_files()`
从随包模板 `resources/cache/cache_mate.ini` 补齐（只补缺失、不覆盖），随后
`register_all` 登记、`setup_all(container, slots, bind="main")` 组装。cache 的
元信息文件（`cache_mate.ini`，偏移量式头部）目前是**空文件**，字段声明与读写
随 cache 功能落地；现有行为由 `tests/test_albuswall1_cache_bootstrap.py` 覆盖。

## 四条约束（都是设计决策，不是 bug）

1. **`bind` 默认 `"main"`**：`setup_all(container, slots)` 默认只绑 main；slots 里
   没有 main 时须显式传 `bind=None`（否则抛 `ValueError`）。两个实例同时 bind
   会互相遮蔽——`Configue.close()` docstring 的「多实例顺序」段说明了为什么
   `_current` 只有一个槽位时必须反序 close。
2. **`close_all` 逆序**：T5 的 `_current` 错值问题要求反序 close；`close_all`
   保证「按传入顺序逆序关闭」，调用方只负责「传入顺序 = `setup_all` 的 slots
   顺序」。
3. **cache 必须 `fork()`**：`register_all` 拒绝 ≥2 个 slot 同时落到
   `default_registry()`（共享表会互相覆盖 `FileInfo`）；主配置走 default 是唯一
   合法用法（`config.registry` 自省命令读容器键 `config_registry`，即默认表）。
4. **`main_file` 查重按声明表分组**：不同 `fork()` 表之间同名 `main_file` 合法
   （`NodeKey` 空间按实例隔离）；同一张表里重名报错（`FileInfo` 覆盖）。

## 接入 check list（cache 功能落地时）

- [x] cache slot 传 `default_registry().fork()`
- [x] cache 文件缺失时由 `ensure_cache_files()` 从随包模板补齐；播种后 cache
      slot 用 `optional=False`（缺文件即真错误）
- [x] `setup_all(container, slots)` 默认绑 main，`_current` 不被 cache 抢
- [ ] cache 元信息字段声明（`@configclass(..., file="cache")`，import 期登记）
      与读写 / `flush()` 落盘
- [ ] `close_all` 在应用退出时调用（boot 目前没有 teardown 阶段；接进
      `Runtime` / `on_exit` 之后再传 `setup_all` 的 slots 顺序）
- [x] config 两阶段先于 `registry_log`（log 的 `@configclass` 要在 config 快照后落表）
