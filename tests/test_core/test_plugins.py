# test_plugins: 插件系统与配置器类型表的交界（PluginContext 的回滚账本）。

"""为什么这里测的是「回滚」，而不是「注册」：

- 配置器的格式表是**模块级全局状态**，插件直接往 ``loader.READERS`` 里写一行，
  ``PluginContext._rollback`` 原本够不着它——setup 失败后那一行会留在进程里，
  后缀索引还指着它。
- 现在 ``ctx.provide_format`` / ``provide_converter`` / ``provide_factory`` 把注
  册记进本对象的账本，``_rollback`` 才撤得掉；而且撤销是**复原**：注册前该名字
  已有行（比如另一个插件装的格式，或内置的 ``int`` 转换器），撤销时那一行被放回
  去，而不是被删掉。
- 不经过 ctx 的注册仍然不记（「不做权限围墙」的同一条边界），这里也钉住这一点：
  直接 ``register_format`` 的格式在 setup 失败后**仍然在**。
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    ROOT,
    Format,
    Origin,
    Raw,
    convert,
    iter_lines,
    new_namespace,
    register_format,
    registered_formats,
    unregister_format,
)
from albuswall.core.application import CoreApplication
from albuswall.core.plugins import PluginContext, PluginManager

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ===========================================================================
# 用的东西：一个最小格式、一个会失败的插件
# ===========================================================================

def read_kv(source, *, root=ROOT):
    for line in iter_lines(source):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            key, _, value = stripped.partition("=")
            yield Raw((*root, key.strip()), value.strip(), Origin("<kv>"))


def write_kv(entries, *, base=""):
    return "\n".join(f"{'.'.join(e.path)} = {e.value}" for e in entries) + "\n"


def kv_format(name: str = "plugkv", suffix: str = ".plugkv") -> Format:
    return Format(
        name=name, reader=read_kv, suffixes=(suffix,), annotation=str, writer=write_kv,
    )


class FailingPlugin:
    """setup 里注册东西，然后失败——回滚必须把注册撤干净。"""

    name = "failing"
    version = "0.0.0"
    requires: tuple[str, ...] = ()

    def __init__(self, *, fmt: Format | None = None, converter: bool = False,
                 factory: bool = False) -> None:
        self._fmt = fmt
        self._converter = converter
        self._factory = factory

    def setup(self, ctx: PluginContext) -> None:
        if self._fmt is not None:
            ctx.provide_format(self._fmt)
        if self._converter:
            ctx.provide_converter(ctx.container.get("ns"), int, lambda value: 42)
        if self._factory:
            ctx.provide_factory(ctx.container.get("ns"), "token", lambda: "t")
        raise RuntimeError("setup failed on purpose")

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class QuietPlugin(FailingPlugin):
    """注册同样东西，但 setup 成功——成功路径不该撤任何东西。"""

    name = "quiet"

    def setup(self, ctx: PluginContext) -> None:
        if self._fmt is not None:
            ctx.provide_format(self._fmt)
        if self._converter:
            ctx.provide_converter(ctx.container.get("ns"), int, lambda value: 42)
        if self._factory:
            ctx.provide_factory(ctx.container.get("ns"), "token", lambda: "t")


@pytest.fixture
def restore_formats():
    """``READERS`` / ``SUFFIXES`` / ``WRITERS`` 是模块级：每个用例前后各清一次。"""
    from albuswall.configue import loader as loader_module
    from albuswall.configue import writer as writer_module

    readers = dict(loader_module.READERS)
    suffixes = dict(loader_module.SUFFIXES)
    writers = dict(writer_module.WRITERS)
    yield
    loader_module.READERS.clear()
    loader_module.READERS.update(readers)
    loader_module.SUFFIXES.clear()
    loader_module.SUFFIXES.update(suffixes)
    writer_module.WRITERS.clear()
    writer_module.WRITERS.update(writers)


def make_app(namespace=None):
    """A CoreApplication whose container carries a namespace under ``"ns"``."""
    app = CoreApplication()
    if namespace is not None:
        app.container.set("ns", namespace)
    return app


# ===========================================================================
# setup 失败：注册随回滚一起消失
# ===========================================================================

def test_a_failed_setup_withdraws_its_format(restore_formats):
    app = make_app()
    manager = PluginManager(app)
    manager.add(FailingPlugin(fmt=kv_format()))

    with pytest.raises(RuntimeError, match="on purpose"):
        manager.setup_all()

    assert "plugkv" not in registered_formats()


def test_a_rollback_restores_the_format_it_shadowed(restore_formats):
    """撤销是复原：被顶掉的同名格式回来，不是被删掉。

    走 ``PluginContext`` 而不是 ``setup_all``，是为了能看见「顶掉」那一刻——setup
    里注册紧接着就抛，中间态没有观察窗口。
    """
    original = register_format(kv_format(name="plugkv", suffix=".orig"))
    app = make_app()
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    ctx.provide_format(kv_format(name="plugkv", suffix=".plugkv"))
    assert registered_formats()["plugkv"].suffixes == (".plugkv",)   # 被顶掉了

    ctx._rollback()

    row = registered_formats()["plugkv"]
    assert row.reader is original.reader
    assert row.writer is original.writer
    assert row.suffixes == (".orig",)          # 后缀索引回到原主人手里


def test_a_failed_setup_restores_the_builtin_converter(restore_formats):
    namespace = new_namespace()
    app = make_app(namespace)
    manager = PluginManager(app)
    manager.add(FailingPlugin(converter=True))

    with pytest.raises(RuntimeError):
        manager.setup_all()

    assert convert(namespace, "5", int) == 5    # 内置转换器原样回来


def test_a_failed_setup_withdraws_its_factory(restore_formats):
    namespace = new_namespace()
    app = make_app(namespace)
    manager = PluginManager(app)
    manager.add(FailingPlugin(factory=True))

    with pytest.raises(RuntimeError):
        manager.setup_all()

    assert "token" not in namespace.factories


# ===========================================================================
# setup 成功：不撤（回滚只在失败路径上跑）
# ===========================================================================

def test_a_successful_setup_keeps_what_it_registered(restore_formats):
    namespace = new_namespace()
    app = make_app(namespace)
    manager = PluginManager(app)
    manager.add(QuietPlugin(fmt=kv_format(), converter=True, factory=True))

    manager.setup_all()

    assert registered_formats()["plugkv"].writer is write_kv
    assert convert(namespace, "5", int) == 42
    assert namespace.factories["token"]() == "t"


# ===========================================================================
# 不走 ctx 的注册仍然不记：这条边界没被改动
# ===========================================================================

def test_a_direct_registration_is_outside_the_ledger(restore_formats):
    class Rogue(FailingPlugin):
        name = "rogue"

        def setup(self, ctx: PluginContext) -> None:
            register_format(kv_format(name="rogue", suffix=".rogue"))
            raise RuntimeError("boom")

    app = make_app()
    manager = PluginManager(app)
    manager.add(Rogue())

    with pytest.raises(RuntimeError):
        manager.setup_all()

    assert "rogue" in registered_formats()      # 直接注册：回滚不认账
    unregister_format("rogue")                  # 收尾：全局表还给别的用例


# ===========================================================================
# 账本是幂等的：撤过一次就不会再撤
# ===========================================================================

def test_rollback_is_idempotent(restore_formats):
    register_format(kv_format(name="plugkv"))
    ctx = PluginContext(name="ctx", container=make_app().container, app=make_app())
    ctx.provide_format(kv_format(name="second", suffix=".second"))

    ctx._rollback()
    ctx._rollback()                             # 第二次什么都不做，也不报错

    assert "second" not in registered_formats()
    assert "plugkv" in registered_formats()     # 别人的行不动


# ===========================================================================
# ``@plugin`` 工厂收到的就是上下文（不是容器）
# ===========================================================================

def test_a_plugin_factory_receives_the_context(hooks_snapshot):
    """工厂拿到的对象是 ``PluginContext``，写什么都记在同一本账上。"""
    from albuswall.core.plugins import plugin

    seen: dict[str, object] = {}

    def probe(ctx: PluginContext) -> None:
        seen["ctx"] = ctx
        ctx.set("probe_service", object())
        ctx.on("init", first=True)(lambda: None)    # 记账里的一项：hook 也走 ctx

    plugin("ctx_probe")(probe)

    app = make_app()
    manager = PluginManager(app)
    manager.load_pending()                       # 收编并清空 ``_pending``

    manager.setup_all()

    assert isinstance(seen["ctx"], PluginContext)
    assert seen["ctx"].name == "ctx_probe"
    assert "probe_service" in app.container     # ctx.set 写进容器了
    assert app.container.get("probe_service") is not None


# ===========================================================================
# ctx.set：写常量值，失败时按账撤掉
# ===========================================================================

def test_a_failed_setup_withdraws_the_value_it_set():
    class Valuer(FailingPlugin):
        name = "valuer"

        def setup(self, ctx: PluginContext) -> None:
            ctx.set("valuer_service", object())
            assert "valuer_service" in ctx.container      # 当场就写进去了
            raise RuntimeError("setup failed on purpose")

    app = make_app()
    manager = PluginManager(app)
    manager.add(Valuer())

    with pytest.raises(RuntimeError, match="on purpose"):
        manager.setup_all()

    assert "valuer_service" not in app.container


def test_set_restores_the_value_it_overwrote():
    """``ctx.set`` 覆盖已有键：回滚把**写前那个值**放回去，不是删掉。"""
    app = make_app()
    app.container.set("host_fact", "host")
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    ctx.set("host_fact", "overwritten")
    ctx.set("mine", "mine")

    assert app.container.get("host_fact") == "overwritten"

    ctx._rollback()

    assert app.container.get("host_fact") == "host"   # 放回旧值
    assert "host_fact" in app.container               # 键还在（不是被删掉）
    assert "mine" not in app.container                # 自己新增的那个才删掉


def test_set_only_remembers_the_state_from_before_the_first_write():
    """同一键写多次：还原目标是「本插件动手之前」，不是中间某一步。"""
    app = make_app()
    app.container.set("counter", 0)
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    ctx.set("counter", 1)
    ctx.set("counter", 2)
    ctx.set("counter", 3)

    assert app.container.get("counter") == 3

    ctx._rollback()

    assert app.container.get("counter") == 0


def test_set_over_an_unconstructed_factory_cannot_restore(caplog):
    """键上是个还没构造的工厂：拿不到旧值 → 记 warning，插件写的值留着。

    不去构造它取旧值有理由：setup 阶段那个工厂依赖的东西可能还没就位。
    """
    app = make_app()
    calls: list[str] = []

    def factory(_container):
        calls.append("built")
        return "from-factory"

    app.container.register("lazy", factory, singleton=True)   # 注册了但没人取用
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    with caplog.at_level("WARNING"):
        ctx.set("lazy", "mine")
        ctx._rollback()

    assert app.container.get("lazy") == "mine"      # 回不到旧值，只能留着
    assert calls == []                              # 没为了取旧值去构造它
    assert "cannot be restored" in caplog.text


def test_set_rolls_back_through_two_plugins_in_reverse_order():
    """两个插件写同一个键：逆序回滚时逐层还原（这是 ``_rollback_setup`` 的顺序）。"""
    app = make_app()
    app.container.set("shared", "host")
    first = PluginContext(name="first", container=app.container, app=app)
    second = PluginContext(name="second", container=app.container, app=app)

    first.set("shared", "from-first")
    second.set("shared", "from-second")

    second._rollback()                              # 后 setup 的先回滚
    assert app.container.get("shared") == "from-first"

    first._rollback()
    assert app.container.get("shared") == "host"


def test_set_notes_that_it_is_not_a_global_stack():
    """局限写在 docstring 里（乱序回滚会给陈旧值），这里钉住那条说明没被删。"""
    doc = PluginContext.set.__doc__ or ""

    assert "不做全局栈" in doc
    assert "provide_option" in doc


# ===========================================================================
# ctx.on / ctx.register 的插队：写在账上，撤得掉
# ===========================================================================

@pytest.fixture
def hooks_snapshot():
    """``hooks_map`` 是进程级全局表：用例跑完原样放回去。"""
    from albuswall.core.registry import hooks_map

    names = ("boot", "init", "loop", "exit")
    saved = {name: list(hooks_map[name]) for name in names}
    yield hooks_map
    for name, hooks in saved.items():
        hooks_map[name][:] = hooks


def test_on_first_inserts_at_the_head(hooks_snapshot):
    hooks_map = hooks_snapshot
    app = make_app()
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    def existing() -> None:
        """表里本来就有的那条。"""

    hooks_map["init"].append(existing)

    @ctx.on("init", first=True)
    def mine() -> None:
        """插队的那条。"""

    assert hooks_map["init"][0] is mine             # 插到了表头
    assert hooks_map["init"][1] is existing         # 原有的退到后面

    ctx._rollback()

    assert mine not in hooks_map["init"]            # 按本体摘，不看位置
    assert existing in hooks_map["init"]            # 别人的 hook 不动


def test_register_first_wraps_nothing_and_still_rolls_back(hooks_snapshot):
    """``ctx.register`` 收的是 hook 的最终形态：插队 / 撤销与 ``ctx.on`` 一套。"""
    hooks_map = hooks_snapshot
    app = make_app()
    ctx = PluginContext(name="ctx", container=app.container, app=app)

    def loop_hook(_app: object) -> None:
        """已经是 ``hook(app)`` 的形态。"""

    ctx.register("loop", loop_hook, first=True)

    assert hooks_map["loop"][0] is loop_hook

    ctx._rollback()

    assert loop_hook not in hooks_map["loop"]


def test_a_plugin_hook_registered_through_the_context_rolls_back_on_failure(
        hooks_snapshot):
    """走 ctx 登记的 hook 在 setup 失败时一起撤（直挂 ``hooks_map`` 的不撤）。"""
    from albuswall.core.plugins import plugin

    app = make_app()
    before = list(hooks_snapshot["init"])

    def failing(ctx: PluginContext) -> None:
        ctx.on("init", first=True)(lambda: None)
        assert hooks_snapshot["init"][0] not in before   # 已经插进表头了
        raise RuntimeError("setup failed on purpose")

    plugin("failing_hooks")(failing)

    manager = PluginManager(app)
    manager.load_pending()                       # 收编并清空 ``_pending``

    with pytest.raises(RuntimeError, match="on purpose"):
        manager.setup_all()

    assert hooks_snapshot["init"] == before      # 账本上的那条已经撤掉，顺序也回来
