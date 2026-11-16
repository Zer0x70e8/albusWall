#
"""Step 2 验收：contextvars 路由替换 ``_CONFIG_PROVIDER``。

钉死的语义（改实现前先看这里）：

* ``_current.get()`` 是**唯一**的「当前 Resolver」来源，返回 ``None`` 时描述符
  抛 ``ConfigMissingError``——**不回落**到 ``Configue._instance`` 或任何默认实例；
* ``use_config`` 的嵌套是「退出恢复外层」，不是「清空」；
* asyncio 任务之间天然隔离（contextvars 每个 task 一份 context）；
* 两个 ``Configue`` 并存时，描述符读的是 ``_current`` 里那个，不是最后装配那个；
* ``Configue.__init__`` 仍然没有全局副作用：构造完不绑定任何上下文。
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest

from albuswall1.configue import (
    ConfigFile,
    Configue,
    DeclarationRegistry,
    current_config,
    use_config,
)
from albuswall1.configue.errors import ConfigMissingError
from albuswall1.configue.ports import BackendRegistry
from albuswall1.configue.registry import _current

from ._fakes import FakeBackend, FakeSerializer, MissingTextStore


@contextmanager
def _build(registry: DeclarationRegistry) -> Iterator[Configue]:
    """把 registry 装配成一个 ``Configue``（不绑定任何上下文）。"""
    backends = BackendRegistry()
    backends.register(FakeBackend())
    config = Configue(
        registry.snapshot(),
        base_dir=Path("/tmp/configue1-step2"),
        backends=backends,
        serializer=FakeSerializer(),
        textstore=MissingTextStore(),
    )
    config.load()
    try:
        yield config
    finally:
        config.close()


def _make_conf(registry: DeclarationRegistry, *, file: str = "main") -> type:
    """登记一个 ``[core] port / debug`` 的声明类并返回它。"""
    registry.reg(ConfigFile.INI, f"{file}.ini", name=file, optional=True)

    class Conf:
        port: int = 8000
        debug: bool = False

    return registry.configclass(("core",), file)(Conf)


# ---------------------------------------------------------------------------
# 单实例
# ---------------------------------------------------------------------------

def test_use_config_binds_for_the_scope_only() -> None:
    registry = DeclarationRegistry()
    Conf = _make_conf(registry)

    with _build(registry) as config:
        with use_config(config):
            assert Conf().port == 8000
            Conf().port = 9000
            assert Conf().port == 9000
            assert config.get(("main", "core", "port")) == 9000
        # 退出作用域 → 没有 Resolver
        with pytest.raises(ConfigMissingError):
            _ = Conf().port
        with pytest.raises(ConfigMissingError):
            Conf().port = 1


def test_no_resolver_does_not_fall_back_to_a_default_instance() -> None:
    registry = DeclarationRegistry()
    Conf = _make_conf(registry)

    with _build(registry) as config:
        config.bind()               # 常驻绑定（装配层做的事）
        assert current_config() is config
        config.close()

    # 即使 _instance 这个遗留观测点曾经指向某个实例，也不参与路由
    Configue._instance = object()  # type: ignore[assignment]
    try:
        with pytest.raises(ConfigMissingError):
            _ = Conf().port
    finally:
        Configue._instance = None


def test_construction_has_no_global_side_effect() -> None:
    registry = DeclarationRegistry()
    _make_conf(registry)

    with _build(registry) as config:
        assert current_config() is None
        assert config is not None


# ---------------------------------------------------------------------------
# 嵌套 / 恢复
# ---------------------------------------------------------------------------

def test_nested_scopes_route_to_the_inner_then_restore_the_outer() -> None:
    outer_registry = DeclarationRegistry()
    inner_registry = DeclarationRegistry()
    OuterConf = _make_conf(outer_registry, file="main")

    class InnerConf:
        port: int = 1

    inner_registry.reg(ConfigFile.INI, "inner.ini", name="inner", optional=True)
    inner_registry.configclass(("core",), "inner")(InnerConf)

    with _build(outer_registry) as outer, _build(inner_registry) as inner:
        with use_config(outer):
            assert OuterConf().port == 8000
            assert current_config() is outer

            with use_config(inner):
                assert current_config() is inner
                assert InnerConf().port == 1

            # 内层退出 → 外层恢复（不是清空）
            assert current_config() is outer
            assert OuterConf().port == 8000


def test_close_restores_the_previous_resolver() -> None:
    """装第二个 → 关第二个，应退回第一个（token 语义，不是「清空」）。"""
    first_registry = DeclarationRegistry()
    second_registry = DeclarationRegistry()
    FirstConf = _make_conf(first_registry, file="main")

    class SecondConf:
        port: int = 2

    second_registry.reg(ConfigFile.INI, "second.ini", name="second", optional=True)
    second_registry.configclass(("core",), "second")(SecondConf)

    with _build(first_registry) as first, _build(second_registry) as second:
        first.bind()
        second.bind()
        assert current_config() is second

        second.close()
        assert current_config() is first
        assert FirstConf().port == 8000


# ---------------------------------------------------------------------------
# 多实例
# ---------------------------------------------------------------------------

def test_two_configues_coexist_and_route_by_context() -> None:
    left_registry = DeclarationRegistry()
    right_registry = DeclarationRegistry()
    LeftConf = _make_conf(left_registry, file="main")

    class RightConf:
        port: int = 1

    right_registry.reg(ConfigFile.INI, "right.ini", name="right", optional=True)
    right_registry.configclass(("core",), "right")(RightConf)

    with _build(left_registry) as left, _build(right_registry) as right:
        # 同一个类名/字段名，但两份快照各自的默认值不同
        with use_config(left):
            assert LeftConf().port == 8000
        with use_config(right):
            assert RightConf().port == 1
            # 左实例的节点在右 Resolver 里根本不存在
            with pytest.raises(ConfigMissingError):
                _ = LeftConf().port


# ---------------------------------------------------------------------------
# asyncio 隔离
# ---------------------------------------------------------------------------

def test_asyncio_tasks_are_isolated() -> None:
    first_registry = DeclarationRegistry()
    second_registry = DeclarationRegistry()
    FirstConf = _make_conf(first_registry, file="main")

    class SecondConf:
        port: int = 2

    second_registry.reg(ConfigFile.INI, "second.ini", name="second", optional=True)
    second_registry.configclass(("core",), "second")(SecondConf)

    async def reader(config: Configue, conf: type, expected: int) -> tuple[int, Any]:
        with use_config(config):
            await asyncio.sleep(0)          # 让另一个任务插进来
            seen = current_config()
            await asyncio.sleep(0)
            return conf().port, seen

    async def main(first: Configue, second: Configue) -> list[Any]:
        return await asyncio.gather(
            reader(first, FirstConf, 8000),
            reader(second, SecondConf, 2),
        )

    with _build(first_registry) as first, _build(second_registry) as second:
        (port_a, seen_a), (port_b, seen_b) = asyncio.run(main(first, second))

    assert (port_a, port_b) == (8000, 2)
    assert seen_a is first
    assert seen_b is second


# ---------------------------------------------------------------------------
# 兼容 shim
# ---------------------------------------------------------------------------

def test_set_config_provider_shim_still_feeds_the_descriptor() -> None:
    """旧的注入调用方式仍然让描述符可用（只是它现在是「立刻求值」）。"""
    from albuswall1.configue.registry import set_config_provider

    registry = DeclarationRegistry()
    Conf = _make_conf(registry)

    with _build(registry) as config:
        set_config_provider(lambda: config)
        try:
            assert Conf().port == 8000
        finally:
            set_config_provider(None)

    with pytest.raises(ConfigMissingError):
        _ = Conf().port
    assert _current.get() is None


def test_close_from_another_context_leaves_current_untouched() -> None:
    """跨上下文关实例：只清 ``_instance``，**不碰** ``_current``。

    场景：A 上下文 ``bind()``，B 上下文 ``close()``。``reset(token)`` 必然失败
    （token 属于 A），此时 B 里该生效哪个 Resolver 只有 B 知道——若在这里
    ``set(None)``，B 里另一个 Configue 的绑定会被误伤。
    """
    first_registry = DeclarationRegistry()
    second_registry = DeclarationRegistry()
    FirstConf = _make_conf(first_registry, file="main")

    class SecondConf:
        port: int = 2

    second_registry.reg(ConfigFile.INI, "second.ini", name="second", optional=True)
    second_registry.configclass(("core",), "second")(SecondConf)

    with _build(first_registry) as first, _build(second_registry) as second:
        first.bind()                       # A 上下文（主线程）
        assert current_config() is first

        seen: dict[str, Any] = {}

        def worker() -> None:
            with use_config(second):
                first.close()              # 跨上下文：reset 失败
                seen["after_close"] = current_config()
            seen["after_scope"] = current_config()

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()

        # B 上下文里：自己的绑定还在（没被 close 抹成 None）
        assert seen["after_close"] is second
        assert seen["after_scope"] is None
        # 全局观测点已清
        assert Configue._instance is None
        # A 上下文里：这个实例还挂着（事实如此，要撤得在 A 里关）
        assert current_config() is first
        assert FirstConf().port == 8000

        # 测试自己的清理：close() 无权改写 A 的 _current，这里手动收尾
        _current.set(None)
