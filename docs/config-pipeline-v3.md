# 需求 v3 落地说明（infrastructure 可改，configue 只增不改）

本文件记录**这一次**改动的边界与取舍，方便后续收敛任务接手。结论先说：
`configue/**` 的旧文件一个字符都没改，新管道全部落在
`configue/ports.py` + `configue/serializer.py` 两个新文件与
`infrastructure/` 里；旧 codec（`configue/backends/*`）继续给旧调用方用。

## 1. 文件清单

新增 8 个：

| 文件 | 作用 |
|---|---|
| `src/albuswall/configue/ports.py` | `ParserBackend` / `Serializer` 协议、`DELETE` 哨兵、`BackendRegistry`（只 import stdlib） |
| `src/albuswall/configue/serializer.py` | `DefaultSerializer`：结构树 ⇄ typed 树（默认值合并 + 类型推断） |
| `src/albuswall/infrastructure/config/__init__.py` | `register_config_backends()` 装配点（幂等 / 可清空 / 可注入） |
| `src/albuswall/infrastructure/config/textstore.py` | `Document` + `read_document` / `write_document`（BOM / EOL / 权限 / 符号链接 / 陈旧检测） |
| `src/albuswall/infrastructure/config/ini.py` | INI codec：解析 + 逐行编辑 + 插值 + 点号展开 + 可回读校验 |
| `src/albuswall/infrastructure/config/json_.py` | JSON codec：`parse_text` / `render_text` |
| `src/albuswall/infrastructure/config/resolve.py` | `resolve_candidates`（语义不变） |
| `src/albuswall/infrastructure/platform/paths.py` | 跨平台目录（修 docstring 笔误、合并 Windows 分支） |

修改 3 个（都在 `infrastructure/`）：

* `fs.py`：`atomic_write` 增加 `mode` / `fsync` / `follow_symlink` / `tmp_suffix`，
  默认值等于改前行为；**没有**新建 `_atomic.py`，原子写仍然只有一份实现。
* `stages.py`：`registry_infrastructure()` 里加一行 `register_config_backends()`。
* `platform/__init__.py`：导出 `paths` 及相关目录函数。

## 2. 关键取舍

### `DELETE` 只按**契约**识别，不按身份

`configue/ports.py` 的 `DELETE` 是 falsy 单例，而 `infrastructure/config/**`
按分层约束**不许** import `configue/**`（见 `tests/architecture/test_layering.py`）。
所以两个 codec 用 `is_delete(value)` 按形态判断：不是 `None` / 标量 / 路径 /
容器，且 `bool()` 为假。`DELETE` 的 `__bool__` 返回 `False`、`deepcopy` /
pickle 之后仍是同一个对象，这条契约才有意义——`tests/unit/configue/
test_protocol_conformance.py` 与两个 codec 的测试都钉住了它。

### 默认注册表是协议兼容的兜底实现

`register_config_backends()` 不传 `registry` 时用
`infrastructure/config/_FallbackRegistry`（只有 `register` / `get` / `clear` /
`names`）。真正想用 `configue.ports.BackendRegistry` 的装配点可以注入——
装配层（`infrastructure/bootstrap.py`）两侧都能看见，注入不违反分层。
`config/__init__.py` 里的 `BackendRegistry` 注解写在 `if TYPE_CHECKING:` 里，
运行期不 import 上层。

### 插值默认「宽松」，环状引用永远报错

随包 `conf.ini` 里的 `${path:config}` 由启动期注入，读文件时根本不存在。
所以 `parse_text(..., strict_interpolation=False)` 默认把它原样留着；
`strict_interpolation=True` 才把未定义引用当错误（测试用它）。
环状引用没有合理兜底值，任何模式都报错；所有插值问题一次性收集进同一个
`ConfigEncodingError`。

### `render_text` 的 D1 / D2

* **D1**：值里含换行 / 纯空白 → 报错（INI 单行表达不了，写出去读回来就变了）。
* **D2**：渲染结果重新解析一遍，逐个对比本次写出去的键，不一致就报错。
  文件里我们没碰的键不参与比较；值里的 `${...}` 在两侧都展开之后再比，
  否则 `${ui:theme}` 这种「原文 vs 展开值」会误判。

`render_text(tree, original=...)` 走**逐行编辑**（注释 / 顺序 / 缩进续行原样
保留）；不给 `original` 时按结构树重新排版。

### `DefaultSerializer(native=...)`

写路径的目标形态由 codec 决定（INI 要 `str`，JSON 要原生类型），所以形态
转换要知道目标：`DefaultSerializer()` 出文本叶子，`DefaultSerializer(native=
True)` 保留 `bool` / `None` / 数字 / 容器。没有 `schema` 时**不猜** `bool` /
`None` / 容器的形态——写错就是「下次启动类型悄悄变了」，宁可让调用方把
schema 传进来。

## 3. 测试

| 文件 | 覆盖 |
|---|---|
| `tests/architecture/test_layering.py` | 新目录的 import 方向（按需求 4.1 只扫指定范围） |
| `tests/unit/configue/test_protocol_conformance.py` | 协议 `isinstance`、方法签名、`DELETE` 单例 / falsy、注册表幂等 / 清空 / 注入 |
| `tests/integration/test_config_pipeline.py` | 读 / 写全流程、`defaults` 不被改、INI↔JSON 等价、存量 `resources/config/*.ini` 可读 |
| `tests/infrastructure/test_textstore.py` | UTF-8 / BOM / 非 UTF-8 / CRLF / 无末尾换行 / 0600 / symlink / 陈旧检测 |
| `tests/infrastructure/test_fs_atomic_write.py` | 旧签名零回归、`mode` / `fsync` / `follow_symlink` / `tmp_suffix`、失败无残留 |
| `tests/infrastructure/test_codec_ini.py` | 值域矩阵（恒等或明确报错）、插值环 / 未定义、键名大小写、点号展开、`resolve` |
| `tests/infrastructure/test_codec_json.py` | 类型保真、`DELETE` 删键、结构错误 |

运行：

```bash
QT_QPA_PLATFORM=offscreen python -m pytest tests/architecture tests/unit \
    tests/integration tests/infrastructure -q
```

## 4. 已知的**与本任务无关**的既有问题

* `resources/config/shortcuts.ini` 当前整份被注释掉，于是
  `test_configue/test_shortcuts_*`、`test_handlers_commands`、
  `test_ui_keymap` / `test_ui_shortcuts` 等 24 个用例在**改动前**就红
  （已用 `git stash` 对照验证：前后失败集合完全一致）。
* `tests/test_ui_presenter_flow.py` 在无显示环境下会卡住（需要事件循环），
  同样与本次改动无关；跑全量时忽略它。

## 5. 留给后续任务

1. 把 `configue` 的 `flush()` 换成新管道（`textstore` → `codec.parse_text` →
   `Serializer.deserialize`），并删掉旧的 `backends/*`、`serialization.py`、
   `utils/ini_parser.py` 里的 `_convert` / `_deconvert` 双份。
2. 收敛 `ui/keymap/config.py:353-368` 里那份 `_atomic_write`（本阶段不动）。
3. `register_config_backends()` 的默认注册表换成
   `configue.ports.BackendRegistry`（在装配点注入即可）。
