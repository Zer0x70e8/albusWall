# configue 多实例装配（ConfigSlot / register_all / setup_all / close_all）

## 谁在用

应用启动时（boot）为「主配置 + cache 配置」各声明一个 `ConfigSlot`，然后
`register_all` 登记、`setup_all` 组装、退出时 `close_all`。当前 boot **未接入**
（`main.py` 仍是单实例 `registry_config` + `setup_config`），`multi.py` 由
`tests/test_albuswall1_configue/test_multi.py` 的 13 个用例验证；接入待 cache
功能立项。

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

- [ ] cache slot 传 `default_registry().fork()`
- [ ] `optional=False` 之前先保证 cache 文件存在，或由 cache 模块重建
- [ ] `setup_all(container, slots)` 默认绑 main，与现有 `_ConfigSlot` 用法兼容
- [ ] `close_all` 在应用退出时调用，传入顺序 = `setup_all` 的 slots 顺序
- [ ] config 两阶段先于 `registry_log`（log 的 `@configclass` 要在 config 快照后落表）
