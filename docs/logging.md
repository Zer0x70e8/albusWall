# 日志配置

日志配置：两份文件、一个顺序。

有两份文件会碰到日志，且**都能改级别**，所以先分清它们各自管什么：

| 文件 | 管什么 | 谁装配 |
|---|---|---|
| `~/.config/albuswall/log_config.ini` | **结构**：有哪些 logger / handler / formatter，以及**各自的 level** | `logging.config.fileConfig` |
| `~/.config/albuswall/config.ini` 的 `[log]` 段 | **应用意图**：日志配置文件在哪、要不要覆盖级别 | `albuswall.log.bootstrap` |

## `[log]` 段

```ini
[log]
# 日志配置文件。相对路径按 [path] config 解析；留空 = <[path] config>/<files.log>
config = ${path:config}/${files:log}
# albuswall 这棵 logger 树的级别覆盖。留空 = 不干预（推荐）
level =
```

`level` 的两种形态：

* **有值**（`TRACE` / `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL`，
  大小写不敏感，也接受数字）→ 覆盖 `albuswall` logger 的级别。**它压过
  `log_config.ini`**，因为它写在后面。
* **空 / 缺省** → 一个字节都不改。级别完全由 `log_config.ini` 决定。

> 随包模板曾经是 `level = WARNING`。那会让
> `log_config.ini` 里把 `[logger_root] level` 调到 `TRACE` 也毫无效果——
> `albuswall.*` 全体继承被钉死的父 logger。现在随包默认留空。
> 如果你的 `config.ini` 是旧版本播种出来的、里面还留着 `level = WARNING`，
> 删掉这一行（或清空值）即可恢复 `log_config.ini` 的控制权。

## 装配顺序

```
摘掉启动期缓冲 handler     # 只影响「要不要重放」
→ fileConfig              # 结构：handler / formatter / 各 logger 的 level
→ 应用 [log] level         # 只做「覆盖」，空值不干预
→ 重放缓冲                 # 只放行最终级别允许的记录
→ container.set("logger", ...)
```

`log_config.ini` 的加载**与缓冲 handler 是否存在无关**：不经 `main()` 的装配
路径（自动化脚本、二次装配、测试）同样会读到它。

## 热更新

运行期改 `[log] level`（设置页 / `config.tree.main.log.level = ...`）会立即
生效：`setup_log` 订阅了 `("log", "level")`，只重放级别，**不重建 handler**。
把值清空或被 `reset` 回默认时，覆盖被撤销（回到 `NOTSET`，即继承 root）。

## 兜底

`log_config.ini` 缺失或解析失败时不会掀掉启动：挂一个 stderr
`StreamHandler`（`%(asctime)s [%(levelname)s] %(name)s:%(lineno)d -
%(message)s`）并打一条 warning 告诉你路径。重复装配不会重复挂。

## 播种只管第一次启动

`seed_default_config()` 不会覆盖已存在的文件，但它的「缺失」是**逐文件**
判断的——只要 `log_config.ini` 不在，每次启动都会把随包模板再复制一遍。
所以触发条件收在**主配置**上：

* `config.ini` 不存在（真正的第一次启动）→ 整套播种（`config.ini` +
  `log_config.ini`）；
* `config.ini` 已存在 → **一个字节都不写**。附属文件缺失时走各自的后退路径
  （日志退回 stderr 并警告）。

也就是说：删掉/挪走 `log_config.ini` 之后它不会再被模板偷偷装回去；想恢复
随包内容就自己从 `src/albuswall/resources/config/log_config.ini` 复制一份。

## `albuswall1` 的日志配置

`albuswall1` 用**同一套**语义（`[log] config` / `[log] level` + `fileConfig` +
兜底 + 覆盖还原），区别只有三点：

| 项 | `albuswall` | `albuswall1` |
|---|---|---|
| 配置目录 | `~/.config/albuswall` | `~/.config/albuswall1` |
| 环境变量 | 无 | **无**（`ALBUSWALL1_LOG_LEVEL` 已移除） |
| 两份来源都没有时 | 继承 root（随包带模板，一般不会发生） | 落到 `INFO`（本包不带资源模板） |

想让 `albuswall1` 直接用 GUI 的那份日志配置，在它的 `config.ini` 里写绝对
路径即可：

```ini
[log]
config = ~/.config/albuswall/log_config.ini
```

## 排查清单

1. 先看 `[log] level`：有值就是它赢，改 `log_config.ini` 当然没反应。
2. 确认改的是 `~/.config/albuswall/log_config.ini`（`albuswall1` 是
   `~/.config/albuswall1/`）。仓库里的 `src/albuswall/resources/config/*.ini`
   只是**首次启动的播种模板**，程序永远不把它当默认值源。
3. 级别被调到 `TRACE` 仍然安静：检查 `[handler_consoleHandler] level`
   与 `[logger_root] level` 两处都要够低，以及有没有更具体的
   `[logger_albuswall.*]` 把某一支压住。
