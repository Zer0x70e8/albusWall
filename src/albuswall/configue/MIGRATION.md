# configue：契约与迁移路径

本文描述 **configue 这个系统本身**，不是某一次改动做了什么。

- 判断一段改动能不能落地 → 看第 2 节（不变量）与第 3 节（破坏性变更）。
- 加能力 / 加格式 → 直接看第 4 节第三条。
- 接手旧代码 → 看第 5 节。

---

## 1. 系统边界

configue 是「声明期 → 运行期」的配置系统：声明期（`reg()` / `@configclass` / `field()`）
在 import 时执行，只登记事实、不做 IO；运行期（`Configue`）吃注入的四协作者
（声明快照 / 格式 codec 表 / 序列化器 / 文本存储），不自己找依赖。

刻意**不做**的三件事（不是尚未做，是不属于本系统）：

- **不做 schema 内省面**：不生成 JSON Schema、不做字段级文档导出。内省由调用方读
  `Declarations` / `ClassInfo` / `FieldInfo` 自己组装。
- **不做 autosave 调度**：`set()` 只标脏，落盘只发生在显式 `flush()`。`reg(autosave=...)`
  的声明会被记录进 `FileInfo`，但本系统**不读取它做调度**——定时 / 防抖 / 退出落盘归
  调用方（调用方可以读 `FileInfo.autosave` 自己实现）。
- **不做跨文件覆盖链**：键空间是 `NodeKey = (file,) + field_path`，不同文件是不同节点，
  不合并、不校验、不互相覆盖。

---

## 2. 不变量

每条都是「越界即设计回退」，不是风格偏好。

**I1 `configue/ports.py` 只 import stdlib**
是什么：它只描述协议（`ParserBackend` / `Serializer` / `ValueCodec` / `TextStore` /
`DeclarationSource` / `ConfigResolver`），import 行里只有 stdlib。
越界会怎样：它同时被配置层与落盘层依赖，一旦拖起内部包，两侧被同时绑死，端口层失效。

**I2 两阶段装配不合并**
是什么：`registry_config()` 只登记声明并产出 `ConfigSpec`；`setup_config()` 才构造
`Configue`。
越界会怎样：阶段 1 在 import 期被调用，那时 `@configclass` 已执行完；合并成一步就没有
「声明先于装配」的落脚点，import 期声明永远落不到运行期。

**I3 四协作者必填、无实现兜底**
是什么：`Configue.__init__` 的四个协作者——声明源、格式 codec 表、序列化器、文本存储——
缺一个就 `ValueError`。它们没有「没给我就自己造一个」的退路。
另有 `serializers` / `strictness` 两个带语义默认的配置项（空映射 / LEGACY），不属此列：
它们是配置，不是实现选择。
越界会怎样：`if backends is None: backends = Default...` 等于把实现选择偷偷搬回领域层，
装配层的唯一性随之消失。

**I4 构造函数无全局副作用**
是什么：`Configue.__init__` 不写 `_current`、不写 `Configue._instance`；绑定只发生在显式的
`bind()` / `use_config()`，且由装配层调用。
越界会怎样：构造即绑定会让多实例与测试隔离退回单例时代，`_current` 的嵌套与协程语义失效。

**I5 读写严格对称、写方向 fail-fast**
是什么：`_convert` ⇄ `_deconvert`、`_json_object` ⇄ `_dump_dict` 严格配对；写方向不做静默
降级，写出去必然读不回来的值（默认 repr、含换行）直接抛。
越界会怎样：写坏配置比写失败痛得多——现场已经丢了，下次启动才在别处炸。

**I6 展示元数据不进存储层**
是什么：`label` / `description` / `group` / `visibility` / `order` 只影响 presenter 渲染，
不参与 `NodeKey` 构造、不参与声明等价判定。
越界会怎样：「改展示把存储改坏」会重现——同一个字段换个组就换了节点。

**I7 同 NodeKey 声明必须等价**
是什么：同一个 `NodeKey` 可被多个 `@configclass` 声明，但类型 / 默认值 / validators 必须
等价，否则装饰期抛 `ConfigDeclarationConflict`。
越界会怎样：「同一个格子两种解释」变成后写者赢，另一份声明的作者拿到意料之外的值。

**I8 延迟 import，领域层不认识具体实现**
是什么：`configue/configue.py`、`configue/serializer.py`、`configue/registry.py` 不 import
具体实现；具体实现只在 `configue/bootstrap.py` 的函数体内 import（含默认能力注册）。
越界会怎样：配置层与落盘层形成 import 环，`ports.py` 也就不可能只依赖 stdlib（见 I1）。

**I9 描述符只按公开面调 Resolver**
是什么：`_ConfigSlot` 只调用 `node in resolver` / `get` / `set` / `converter_of` /
`register_type` / `inject_raw` / `schedule_persist`，不碰 Resolver 内部结构。
越界会怎样：Resolver 不再可替换，任何内部字段改名都会变成跨包的静默破坏。

**I10 每步独立可合并、可回滚**
是什么：结构性改动按「一步一 commit / 一 PR」推进，每步单独可发布、单独可回滚。
越界会怎样：大爆炸之后回归无法定位到具体一步，回滚只能整体撤销。

---

## 3. 行为变更历史

只记**破坏性**变更（上一版能用、这一版不能）。新增能力不进本节，见第 5 节「新 API」列。
倒序。

### 未发布（合并回主分支前确认是否 bump minor）

- **`Configue.registry` 现在是只读快照**
  - **影响面**：直接调 `config.registry.reg(...)` / `config.registry.configclass(...)` 的代码；
    只读面（`registered_files()` / `declarations()`）不受影响
  - 之前：返回活的登记表对象，可 `config.registry.reg(...)`
  - 现在：返回 `Declarations`（frozen），调 `reg()` / `configclass()` 抛 `TypeError`
  - 迁移：写改用 `container.get("config_registry")`（或 `registry.default_registry()` /
    `.fork()`）；只读面（`registered_files()` / `declarations()`）不变

- **子类继承 slot 必须重声明字段**
  - **影响面**：`Sub(Config)` 被 `@configclass` 装饰但没重声明该字段的类
  - 之前：`Sub(Config)` 被 `@configclass` 装饰但没重声明该字段时，`Sub.x` 静默读**子类
    登记文件**里的同名节点
  - 现在：抛 `ConfigClassNotRegistered`（`_ConfigSlot.owner` 不匹配）
  - 迁移：子类要么不装饰（按基类声明读取），要么装饰并在自己文件里重声明该字段

---

## 4. 版本策略

每条写成「触发条件 → 动作」，不绑定日期。

**Strictness 默认值**
- 当前：`DEFAULT_STRICTNESS = LEGACY`（`Configue.__init__` 的默认）、
  `SPEC_STRICTNESS = STRICT`（`ConfigSpec` / `registry_config()` 的默认）——两条路径分开
- 触发：下一个 minor release
- 动作：`DEFAULT_STRICTNESS` 翻成 `STRICT`，并删除 `configue/coercion/unions.py` /
  `configue/coercion/containers.py` 里的 `LEGACY` 分支；变更说明写「`Optional` 字段写了
  转换不了的值，现在会抛而不是变 `None`」

**兼容别名 `_FILES` / `_CLASSES` / `set_config_provider` / `Configue._instance`**
- 当前：保留为 deprecated 观测点，不参与任何路由（见 `configue/registry.py`、
  `configue/configue.py` 的 `TODO(remove …)`）
- 触发：合并回主分支后的第一个 minor release
- 动作：删除这四个名字；同步改 tests 目录下**唯一同时 import `_FILES` / `_CLASSES` /
  `Configue._instance` 的测试文件**（用
  `grep -rl "from .*registry import _FILES, _CLASSES" tests/` 定位）。其余测试不依赖
  这四个名字。
- 判据：删除后 `grep -rE "\b(_FILES|_CLASSES|_instance|set_config_provider)\b" tests/`
  应为空。

**新增能力 / 新增格式**
- 动作：新增能力走 `ConfigAssembler.register(name, factory)`，新增格式走
  `register_format(name, backend=, serializer=)`；两者都不改 `configue/bootstrap.py` 里
  `registry_config()` / `setup_config()` 的函数体
- 判据：如果新能力必须改这两个函数的函数体，说明扩展点没覆盖需求——先补扩展点，再注册

---

## 5. 迁移路径

旧 API → 新 API。除这三组外，其余调用方式未变。

**绑定「当前配置器」**

```
旧: set_config_provider(lambda: container.get("config"))
新: config.bind()                     # 装配层（setup_config 内部）
    with use_config(config): ...      # 业务代码 / 测试 / 后台任务
```

**读「当前配置器」**

```
旧: Configue._instance
新: current_config()                  # from configue.registry import current_config
```

**写声明表**

```
旧: config.registry.reg(...)          # 拿到的是活表
新: container.get("config_registry").reg(...)
    # 隔离场景：fork() 返回一个新的 DeclarationRegistry（写它不污染 default_registry），
    # 快照喂给 Configue 的写法：Configue(forked.snapshot(), backends=..., ...)
```
