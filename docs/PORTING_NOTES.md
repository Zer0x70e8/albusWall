# 业务逻辑回迁说明（repository / service / ui）

本轮把 `main` 分支（`backup/pre-english-messages` 与之同源）上的业务逻辑搬回
`wip/configue1-refactor` 的新框架上，并按「新框架为准」逐处适配。冲突部分
**没有**硬塞进来，而是在这里逐条列出（第 3 节），其余部分都可导入、可启动、
可跑通。

## 1. 搬回来了什么

| 包 | 来源 | 说明 |
| --- | --- | --- |
| `albuswall/repositories/` | `main` | 原样搬入（`db` 容器键 + 9 个仓库），`registry_repository(container)` 由 `entry.main._boot` 调用 |
| `albuswall/service/` | `main` + 现有 `config_settings.py` | 原 `service/__init__.py` 的装配层（15 个服务 + 信号拓扑）并入；命令面不在这里（见 2.2） |
| `albuswall/ui/` | `main` | 原样搬入（127 个模块）；`ui.bootstrap.setup_ui` 补了一次晚声明重读（见 2.4） |
| `albuswall/common/`、`albuswall/dto/` | `main` | 数据/枚举/常量层，业务代码的公共上游 |
| `albuswall/cli/command/` | `main` 的 `albuswall/command/` | 命令机制（注册表 + 模型 + 异常 + 分派器），并入 `cli` 子包 |
| `albuswall/plugins/` | `main` | 第一方插件：`builtin_ui`（界面）+ `cli`（命令面：端点、`CliService`、命令注册表）。旧的 `command` 插件由 `cli` 取代 |
| `albuswall/utils/` 缺的部分 | `main` | `registry` / `signals` / `image` / `path` / `serialize` / `sql_log` / `time` / `validate` / `xdg_thumbnail` / `session_marker` / `lazy` / `decode_json` |
| `albuswall/infrastructure/` 缺的部分 | `main` | `database/`（SQLite 连接器）、`task/`（统一任务服务）、`trigger/`（APScheduler 外观）、`reconcile/`（对账器）、`lru_cache`、`bootstrap` |

`entry.main._boot` 的启动顺序（顺序在 `src/albuswall/entry/main.py`，每一块的
实现在它自己的 bootstrap 里）：

```
0 argv（入口事实进容器）        entry.bootstrap.setup_argv（--config/--path/--main-loop/--headless）
1 config（两阶段装配）           registry_config → setup_config → registry_log
2 plugins                        plugin.bootstrap.setup_plugins（load_builtin → setup_all(disabled=…)）
3 log                            setup_log
4 main_loop                      plugin.bootstrap.setup_main_loop（按 [plugin] main_loop 选一个候选）
5 gc                             entry.bootstrap.setup_gc（collect + freeze）
6 infrastructure + repositories  db/task/trigger/reconcile → repos
7 services                       register_service（信号拓扑 + on_boot/on_exit）
                                 收尾：entry.bootstrap.setup_debug_note / setup_lifecycle
```

进程壳（`Runtime` + 启动期日志缓冲 + `"Program start."`）在
`entry.bootstrap.run_entry`，`entry.main.main()` 只剩一行；根级 `debug` 的
`@configclass` 声明在 `entry/bootstrap.py` 里（声明就放在用它的人旁边）。

命令面不在上面的 7 相里：它由插件 ``plugins.cli`` 装载——``setup`` 期
``registry_cli``（端点 + ``CliService``，``on_init`` 绑端点），``start`` 期登记
``on_loop``（装配命令注册表 + 挂 handler，排在 ``main_loop_service.start()``
之后）。所以 ``[plugin_disables] cli`` 能整块关掉；``entry.main._boot`` 只 import
``cli.conf`` 里的 ``[cli]`` 段声明（配置器只填充已声明的行）。

## 2. 为了适配新框架做的修改

### 2.1 configue：旧 → 新 API

* `@configclass("section", "main")` → `@configclass(CONFIG_FILE_NAME, ("section",))`
  （9 个声明模块：db / task / import / source_trash / thumbnail / thumbnail cleaner
  / ui / window）。
* `from albuswall.configue.errors import ConfigError`（旧包已不存在）→
  `from albuswall.configue.exceptions import ConfigueError as ConfigError`。
* `configue.field(label=…, description=…)`：新 `field()` **没有**展示元数据，
  label/description 参数从声明处移除（原来那个只记录、不透传的 `ui/config_i18n.py`
  也一并删掉了）。
* 「声明期默认值兜底」的实现从 `getattr(Cls, name).default`（新装饰器会把字段从
  类上摘掉，拿到的是 `None`）改为读声明元数据
  `Cls.__config_specs__[name].default`：`service/importer/config.py`、
  `service/source/trash/config.py`、`service/thumbnail/{config,cleaner}.py`。
* 基础设施里两个「import 期实例化 + 属性读」的配置视图
  （`infrastructure/database/bootstrap.py`、`infrastructure/task/bootstrap.py`）
  改成类级 `Cls.current(name, default)` 读取，缺值退回本地默认表：
  这样测试里 `DefaultNamespace.clear()` 之后仍然可用。
* 新增 `configue.bootstrap.Files` / `Paths` / `UiSelection`：旧代码
  （`Paths().data / Files().db`、`Paths().theme` …）依赖这三个类视图。
  它们现在是**薄读取器**（`_SectionView` + `require_value`），不是
  `@configclass` 声明——行本来就由 `declare_config` 声明并带平台目录默认值，
  再声明一次只会变成「重复声明、默认值冲突」。`theme` / `icons` 两行是
  `${…}` 组合串，读回来是 `str`（要目录就 `Path(Paths().theme)`）。

### 2.2 命令面只有一层：`albuswall.cli`

旧 `service/command`（`CommandService` / `IpcRequestService` / `handlers/`）与
`albuswall/command`（注册表 + 模型）已整体并入 `albuswall.cli`，`entry/main.py` 不再
有 `bridge_command_surface` 这条 fallback：

| 原来 | 现在 |
| --- | --- |
| `command/`（模型 + 注册表 + 异常） | `cli/command/`（多了 `Dispatcher`） |
| `service/command/dispatcher.py` | `cli/command/dispatcher.py` |
| `service/command/handlers/<域>.py` | `cli/commands/<域>.py`（`setup` 契约不变） |
| `service/command/handlers/_present.py` | ~~`ui/presenter/setting_present.py`~~（已删：设置页改为读 `service.config_settings`，不再需要 dump 的展示层加工） |
| `service/command/dispatch_errors.py` | `cli/dispatch_errors.py` |
| `plugins/command.py` 的 `on_loop` 装配 | `plugins/cli.py`（`setup` 登记端点与服务、`start` 登记 loop 钩子 → `cli._service.CliService.mount`） |

`CliService` 现在是**唯一**入口：方法表只有 `help` / `version`，其余全部交给
`cli.command.Dispatcher`（业务命令 + `<域>` 命名空间入口）。`config.*` 也已经是
普通业务域（`cli/commands/config.py`，`Param` schema + `config` 命名空间入口），
不再有"方法表 / 注册表"两套写法。
两棵异常树仍并存，所以协议码保留前缀区分：方法表那侧是 `bad_request` /
`unknown_command`，注册表那侧是 `command_bad_request` / `command_unknown_command`
（`AppError` 的码表是进程全局的，同名会冲突）。

### 2.3 会话内新声明要补读一次

新加载器只**填充已声明**的行（未声明的键跳过并 WARNING）。而 `ui` 包是插件
阶段才 import 的，`[ui]` / `[window]` 的 `@configclass` 声明晚于
`setup_config` 的那次 `load()`，用户写在文件里的界面偏好会被跳过。
`ui.bootstrap.setup_ui` 因此在建窗口之前调一次 `facade.reload()`
（init 阶段、还没有任何脏行，覆盖是安全的）。

已验证：窗口几何 / 最大化 / `[ui] language` 等都能从各自的文件（`[window]` 在
`config.ini`、`[ui]` 在 `ui.ini`）读回，并在退出时写回（`ui.window.settings.update_settings` 已改用新配置器的
`convert` / `set_value` / `flush`，两遍校验语义不变）。

### 2.4 快捷键（`[shortcuts]`）

旧实现把 `[shortcuts]` 接进配置器的加载钩子 / 变更广播 / 树视图。新配置器没有
加载钩子与 `subscribe`，所以键位只走**两份 ini**
（随包默认表 + 用户覆盖表，`ui/keymap/config.ShortcutConfig`），`persist()` 走
文件路径。那一整套「配置器接线」已经**删掉**（不是留着不用）：

* `ShortcutRegistry` 不再有 `bind_config` / `_records_from_configue` /
  `_persist_via_configue` / `save_shortcut`，构造函数也不再收 `config`；
* 热更新只剩 `ShortcutRegistry.rebuild()`（重读那两份 ini）；
* `install_ui_shortcuts(container)` 不再收 `config=` 参数；
* `ui/keymap/config.user_config_path()` 用 `platform.app.APP` 的身份，与
  `config.ini` 落在同一个配置目录（旧写法用包名拼出 `…/Zer0x70e8/albuswall`，
  和主配置目录 `…/Zer0x70e8/AlbusWall` 不一致）。

`ui shortcuts` 命令实测可用（默认表 / 用户表 / 生效键位）。

### 2.5 其他小改

* `PermitKind` 从 `infrastructure/task/protocol.py` 移到共享内核
  `common/enums/task.py`（`dto/task.py` 的注释本来就这么说）：否则
  `dto.task` ↔ `infrastructure.task` 的包级循环 import 会让其中一个永远
  「partially initialized」。
* `infrastructure/task/__main__.py`（演示入口）删除：它 import 的
  `albuswall.demo` 在两个分支里都不存在。
* `infrastructure.registry_infrastructure` 从「空转」恢复为真正登记
  `db` / `task_service` / `trigger_facade` / `reconciler`（不含 IPC 端点，
  端点归 `cli.bootstrap.registry_cli`）。
* `[plugin_disables]` 段用 `configparser` 直读主配置文件：段里的 key 是运行期
  才出现的插件名，声明式条目表写不出来（原实现走旧 `config.tree`）。

## 3. 没加的部分（冲突 / 未移植）

| 部分 | 位置 | 原因与现状 |
| --- | --- | --- |
| ~~设置页的**编辑**能力~~ | `ui/setting/`、`ui/presenter/settings_presenter.py` | **已接上**：页面换成 12 栅格表单（`ui/widgets/delegate/dual_render_delegate` 的 `GridTable`），一格被改 → `SettingListModel.setData` 发 `value_edited` → `SettingsPresenter.write_back` → `MainPresenter.update_settings`（校验 → 写内存 → 落盘 → 运行期生效），成功后整页重读。类型 → 组件的策略在 `ui/setting/kinds.py`（声明 → `ValuePlan`：组件 + **能不能改** + 候选 + 数值约束；容器与配不出转换器的字符串注解一律只读显示（注解写成文本的复合表达式 —— `\"int | None\"` / `\"Dict[str, int]\"` —— 与它的对象写法一样处理）；数值声明 → 数值格，小数位跟着值走；键位声明 → 键位格；固定候选按**数量**选勾选框 / 下拉；路径型设置（`[path]` / `[files]` / `log.config` / `session_marker_path`）→ 共享包的 `raw_path` 格：编辑的是**原文**（`${path:preference}/theme` 这种模板、`log_config.ini` 这种相对名原样保留），浏览按钮按设置本身开目录或文件对话框（`[files]` 只写文件名），「⇄」把同一个输入框切到解析后的绝对路径看一眼），行版位与「值 ⇄ 声明」的几道闸门（候选里没有当前值、浮点表示不了、一组键绑了多条）在 `ui/setting/rows.py`；共享包里没有的两种格子（可禁用数值格 / 两态勾选框）由 `ui/setting/fields.py` 注册进委托的 `components` 表，不改那个包；`window` / `files` 这类内部件仍不进表单 |
| 旧 `setting.*` 命令 | ~~`service/command/handlers/setting.py`~~ | 模块已随旧命令面删除；能力由 `config.list/get/set/reset/status/flush/files` 覆盖 |
| ~~`[shortcuts]` 的配置器集成~~ | `ui/keymap/registry.py` 的 `bind_config` / `_records_from_configue` / `_persist_via_configue` / `save_shortcut` | **已删除**：新配置器没有加载钩子 / 变更广播，方法留着也不会被调用。快捷键只走两份 ini；注册表也不再依赖 `albuswall.cli.command`（`Handler` 改成本包自己的 `Callable[..., Any]` 别名） |
| ~~声明字段的展示文案~~ | ~~`ui/config_i18n.py`~~ | **已删除**：新 `field()` 只有 `default` / `default_factory`，那个模块既不落盘也没有消费者 |
| 隐藏的键位解析洞 | `ui/keymap/sequence.py` 的 `canonical_sequence` | **已修**：`Ctrl+K, Foo` 以前被 Qt 截成 `Ctrl+K,`（少一步、永不匹配的死键位），现在按「末尾是逗号 = 残缺」抛 `InvalidKeySequence` |
| 旧 `cli.py` / `command.run` 客户端 | `main:src/albuswall/cli.py` | 新框架自带 `albuswall.cli`（本地命令 + 远端转发），旧的整份客户端不再需要 |
| 旧配置器测试 | `main:tests/test_configue/` | 测的是被替换掉的旧配置器，新 `tests/test_configue/` 是它自己的测试 |

## 4. 验证

* 全量框架测试：`pytest -m full` → **730 passed**（含 `test_bootstrap` 的真实启动）。
  `entry.main._boot` 每次启动都会创建 `db` / `task_service` / 仓库 / 服务，说明这条链路是活的。
* 真实启动（`XDG_*` 指向临时目录、`QT_QPA_PLATFORM=offscreen`）：
  `python -m albuswall --main` 起窗、退出时写回 `[window]` 状态，日志无 ERROR。
* 端到端（对运行中的实例发命令）：

  ```
  albuswall --cli config list            # 73 个设置项
  albuswall --cli source create "Thumbs" <dir> --file_types=jpg,png
  albuswall --cli source scan 1          # scanned 5 → 入库 5
  albuswall --cli asset list 00000000-0000-0000-0000-000000000001
  albuswall --cli thumbnail stats        # 5/5 base+large+medium+small（按需生成）
  albuswall --cli asset favorite <uuid> true
  albuswall --cli album create 旅行 --description=test
  albuswall --cli tag create 风景
  albuswall --cli ui shortcuts
  ```

## 5. 还没做的下一轮

* `main:tests/` 下的业务测试（`test_source_services` / `test_asset_ops_service` /
  `test_handlers_*` / `test_ui_*` …）没有一起搬：它们依赖 `main` 那份
  `tests/conftest.py` 的 service stub 与旧配置器 fixture，需要按新容器重写接线。
  本轮的验证是上面第 4 节的手工端到端（真库、真扫描、真缩略图）。
* 设置页的**编辑**那一半已经接上（见第 3 节），但**注解行**还没回来：上一版
  每行第二行的灰字（类型 / 文件 / `default` / `unsaved`）在换栅格时先去掉，
  等行高方案定了再加（`SettingEntry.type_name` / `file` / `dirty` 都还在）。
  `ui/setting/delegate.py` 是那一版的绘制委托，已无人引用，可删。
* 旧快捷键的「配置器热重载」要回来，需要新配置器提供变更广播（`subscribe`）；
  目前热更新只有 `ShortcutRegistry.rebuild()`（重读两份 ini）。
* `resources/config/shortcuts.ini` **整份被注释掉了**，所以「随包默认表」实际
  贡献为零，键位全靠 `presenter/shortcuts.py` 里槽声明的 `default_keys`
  （13 条命令：9 条带键位，4 条默认不绑）。要么把默认表启回来（让用户能写 `= []` 解绑），要么删表并把
  文档改成「默认来自槽声明」——两者得选一个，现在这句注释和代码是矛盾的。
