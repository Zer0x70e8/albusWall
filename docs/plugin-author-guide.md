# 插件作者指南：ctx、工厂签名、写路径与回滚

> 面向：要写一个插件（第一方或第三方）的人，以及排查「这个容器键是谁放的 /
> 为什么我的 setup 失败后东西还在」的人。
>
> 一句话结论：**工厂收 `PluginContext`；写入走 `ctx.set` / `ctx.provide` /
> `ctx.provide_option`；要跟别人抢同一个容器键就走 `provide_option`，不要靠
> 注册顺序。** 代码本体在 `src/albuswall/core/plugins.py`。

---

## 一、最小插件

```python
from albuswall.core.plugins import PluginContext, plugin

@plugin("hello", version="1.0.0")
def hello(ctx: PluginContext):
    ctx.set("hello_service", HelloService())        # 常量值进容器（记在账上）

    @ctx.on("init", first=True)                     # 插到 init 表头
    def on_init() -> None:
        ...

    @ctx.on("loop")                                 # 零参；hook(app) 由 ctx 包装
    def on_loop() -> None:
        ...

    return start, stop                              # 可省：见「三、生命周期」
```

完整的可运行示例在 `src/albuswall/plugins/hello.py.txt`（`.txt` 后缀是为了让
发现层跳过它，改成 `.py` 就是真插件）。

## 二、工厂签名

```python
PluginFactory = (
        Callable[[PluginContext], Any] | Callable[[Container], Any]
)
```

* **新插件一律收 `PluginContext`**：`@plugin` 工厂与 `BasePlugin.setup(ctx)`
  拿到的是**同一个对象**，所以 `ctx.set` / `ctx.provide` / `ctx.on` 都在回滚
  账本上，不必为了「可撤销」改写成 `BasePlugin` 子类。
* 联合里的 `Callable[[Container], Any]` 是**过渡形态**：按容器写的老插件照样
  能加载、能跑（`ctx` 在 `get` / `require` / `set` / `register` 上与容器同形），
  但那种插件自己的写入不在账本上，得自己保证幂等。仓内插件已全部迁到 `ctx`。
* 运行期**不做**「按形参名 / 注解判断该传谁」的 sniffing：永远是 ctx。

## 三、生命周期与时机

`PluginManager` 三阶段（顺序由 `requires` 拓扑排，同层保持声明顺序）：

| 阶段 | 谁调 | 此刻 |
| --- | --- | --- |
| `setup(ctx)` | `setup_all()`（`entry.main._boot` 的 phase 2） | 配置已就绪；基础设施 / 服务**还没**注册 |
| `start()` | `start_all()`（`exec()` 里、`init` 之后） | 全部依赖都在容器里 |
| `stop()` | `stop_all()`（`finally_`，**先于** `exit` 钩子） | 停完再跑 `exit` |

hook 的跑法（`CoreApplication.exec()`）：

```
setup_all → boot → init → (按配置选 main_loop) → start_all → loop → loop.run() → [finally_] stop_all → exit
```

所以「装配」放 `setup` 或 `init`、「上线」放 `start`、「收尾」放 `exit`；
`exit` 钩子里**只用 `ctx.get`**，不要假设自己还 `started`。

工厂返回值归一成 `(start, stop)`：`None` / `(start, stop)` / `(start,)` / 带
`.start` `.stop` 的对象，都接受（见 `_resolve_lifecycle`）。

## 四、PluginContext 一览

| 干什么 | 用哪个 | 备注 |
| --- | --- | --- |
| 读（缺了报错） | `ctx.require(name)` | 未注册抛 `MissingDependencyError` |
| 读（缺了给默认值） | `ctx.get(name, default=None)` | `dict.get` 语义 |
| 写常量值 | `ctx.set(name, value)` | 回滚**还原写前状态**（见第六节） |
| 写工厂 | `ctx.provide(name, factory, singleton=True, returns=...)` | 工厂收容器；回滚只删自己新增的键 |
| 登记可替换项 | `ctx.provide_option(key, name, factory)` | 见「五」 |
| 挂 hook | `ctx.on(event, first=False)` / `ctx.register(event, hook, first=False)` | 见「六」 |
| 登记配置器类型 | `ctx.provide_format` / `provide_converter` / `provide_factory` | 模块级全局表，只有记账才撤得掉 |
| 自己的 logger | `ctx.log` | 命名空间 `albuswall.plugins.<插件名>` |
| 宿主对象 | `ctx.app` / `ctx.container` | **真实对象**，见「七」 |

hook 的签名：`boot` / `init` / `exit` 是零参；`loop` 在注册表里是
`hook(app)`，但 `ctx.on("loop")` 收**零参**回调并替你包装（要 app 用 `ctx.app`）。
用 `ctx.register("loop", fn)` 直挂时，`fn` 必须自己接住那个 `app` 参数。

## 五、写路径分工：三条路怎么选

| 路 | 表在哪 | 谁决定最终值 | 什么时候用 |
| --- | --- | --- | --- |
| `ctx.set` | 容器 | 你（后写的覆盖先写的） | 插件自己的资源（服务对象、句柄） |
| `ctx.provide` | 容器 | 同上，但延迟构造 | 资源需要懒构造 / 需要注入容器 |
| `ctx.provide_option` | **选项注册表** | 配置（宿主按配置选一个再写容器） | 可以被别人替换的项（主循环就是一个） |

**要换掉容器里某一项 → `provide_option`**：

```python
@ctx.provide_option("main_loop", "mine")     # 装饰器形态；省略 factory 时返回装饰器
def make_loop(container) -> MainLoop:
    return MyLoop()
```

* `source` 省略时自动记成 `plugin:<本插件名>` —— 回滚按来源撤，插件不必自己写
  来源字符串；
* `key` 必须是宿主 `define` 过的（当前只有 `main_loop`，见
  `core/options.py`）；没定义过的 key 抛 `UnknownOptionKeyError`；
* 选了哪个由配置决定（`[plugin] main_loop`），写进容器由宿主
  `resolve_option` 负责；点名的候选不存在时宿主记 WARNING 并回落到默认选项。

## 六、hook 撤销

`ctx.on` / `ctx.register` 登记的每条 hook 都记在 `PluginContext._registered_hooks`
上，`setup` 失败时由 `PluginManager` 调 `_rollback` 逐条 `unregister`
（**按 hook 本体摘，不看位置**）。

* **插队用 `first=True`**，别去动 `hooks_map`：

  ```python
  @ctx.on("init", first=True)     # 其它插件的 on_init 跑之前我先跑
  def assemble() -> None: ...
  ```

  典型场景就是界面装配：别人一上来就 `container.get("main_window")`，而我得先
  把窗口造出来。
* `hooks_map`（`core/registry.py`）**不收编**：它是进程级全局表，`register` /
  `unregister` 就是它的写口。插件的写法是 `ctx.on` → `register(..., first=)`，
  自己 `hooks_map["init"].insert(0, fn)` 也能跑，但那条**不在账本上**：
  `setup` 失败后 hook 留在表里，下一个用例 / 下一次启动都会被它 hooked。
* 测试里碰全局表的用例请整表快照 + `finally` 还原（现成做法见
  `tests/test_headless.py` 的 `plugin` 夹具）。

## 七、边界：没有权限围墙

`ctx.container` / `ctx.app` 是**真实对象**，插件可以直接 `container.set` /
`container.register` / 改 `hooks_map`。这是刻意的选择，不是遗漏 —— 代价写在
下面这张表里，而不是用异常挡住你。

### 回滚语义总表（`setup` 失败时 `_rollback` 做什么）

| 你做的 | 回滚动作 | 覆盖别人的东西时 |
| --- | --- | --- |
| `ctx.on` / `ctx.register` | `unregister(event, hook)` | 别人的 hook 不动 |
| `ctx.provide(name, ...)` | `container.unregister(name)` | **不复原**（容器读不回工厂本体） |
| `ctx.set(name, value)` | 按写前状态还原：键本来不存在 → 删掉；有实例 → **放回旧值**；是还没构造的工厂 → 还原不了，记 warning | 同上，实例这一支能复原 |
| `ctx.provide_option(...)` | 按 `source` 撤（`revoke_source`）；已 resolve 的 key 撤不动 | 同源的其他候选会被一起撤 |
| `ctx.provide_format` / `converter` / `factory` | 复原注册前那一行（没有前一行就 unregister） | **复原**，不是删掉 |
| 绕过 ctx 直接写 | 什么也不做 | — |

`ctx.set` **不做全局栈**：还原是「按自己动手那一刻的快照」。两个插件先后写同
一个键时，只有在**逆序回滚**（`_rollback_setup` 就是这个顺序）的前提下才逐层
还原得对；宿主在这期间改了同一个键、或有人乱序手工调 `_rollback`，还原出来的
是陈旧值。要跨插件仲裁就换 `provide_option`，那是「多候选按配置选一个」的通道。

## 八、被禁用 / 被过滤

* `[plugin_disables]` 段里出现的插件名不 `setup`（**存在即算禁用**，值只是
  开关记法；`entry/main.py` 把名单交给 `setup_all(disabled=...)`）。`requires` 里依赖
  它的插件会记一条 WARNING 后照常继续。
* `requires` 指向未注册的插件 → `MissingPluginError`；依赖成环 →
  `PluginCycleError`（都发生在 `setup_all` 的拓扑排序阶段）。
* 第三方入口：`pyproject.toml` 里声明 entry point 组 `albuswall1.plugins`；
  用户目录插件走 `load_directory(path)`。

## 九、写完之后

* 顶层轻量：模块 import 期只做声明（`@plugin` 追加 `_pending`），重依赖
  （Qt / fastapi / 整个子包）留到工厂体里延迟 import；
* setup 超过 `PluginManager.setup_slow_threshold_ms`（默认 200 ms）会记
  WARNING，把重活搬到工厂体或懒构造里；
* 参考测试：`tests/test_core/test_plugins.py`（回滚账本）、
  `tests/test_core/test_options.py`（选项注册表）、
  `tests/test_headless.py`（`builtin_ui` 的 hook 与 headless 门）。
