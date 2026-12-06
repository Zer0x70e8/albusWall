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
