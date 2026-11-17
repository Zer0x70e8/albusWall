#
"""``configue.multi`` 验收：多实例装配编排。

钉死的语义（改实现前先看这里）：

* ``ConfigSlot`` 的六个容器 key 按 ``name`` 生成：``main`` 与单实例时代的默认值
  逐字相同，其它名字加前缀——不为「一致性」把 main 改叫 ``main_config``；
* ``register_all`` 的一致性检查（名字 / ``main_file`` / 容器 key 不撞车，多个
  实例不能同时落到 ``default_registry()``）在**任何登记之前**完成；
* ``setup_all`` 只 bind ``bind`` 指定的那个实例，其余 ``bind=False``；返回值是
  ``{name: Configue}``，顺序即 slots 顺序（也就是 bind 顺序）；
* ``close_all`` 逆序 ``close()``——T5 的「嵌套 bind 必须反序」在这里是可执行
  断言，而不只是文档。

隔离：本模块的用例**显式**用 ``default_registry().fork()``，不依赖
``conftest.py`` 的 autouse 清理；只有验证 ``default_registry()`` 回退路径的
用例才碰默认表，并且自己 ``try/finally: default_registry().clear()``。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from albuswall1.configue import (
    Configue,
    default_registry,
)
from albuswall1.configue.bootstrap import (
    CONFIG_DIR_KEY,
    CONFIG_FILE_NAME_KEY,
    CONFIG_REGISTRY_KEY,
    CONFIG_SPEC_KEY,
    registry_config,
    setup_config,
)
from albuswall1.configue.multi import (
    ConfigSlot,
    close_all,
    register_all,
    setup_all,
)
from albuswall1.configue.registry import _current, current_config
from albuswall1.core import Container


def _slot(name: str, tmp_path: Path, **kwargs: object) -> ConfigSlot:
    """一实例一目录一 fork 表的 slot（最常用的装配声明）。"""
    kwargs.setdefault("registry", default_registry().fork())
    return ConfigSlot(name, tmp_path / name, **kwargs)


# ---------------------------------------------------------------------------
# 容器 key 生成
# ---------------------------------------------------------------------------

def test_config_slot_generates_main_keys_like_single_instance(
        tmp_path: Path,
) -> None:
    """``name="main"``：六个 key 与单实例 ``registry_config``/``setup_config``
    的默认值逐字相同。"""
    slot = ConfigSlot("main", tmp_path / "main")

    # 阶段 1 的四个 key 直接对上 bootstrap 导出的常量
    assert slot.spec_key == CONFIG_SPEC_KEY == "config_spec"
    assert slot.dir_key == CONFIG_DIR_KEY == "config_dir"
    assert slot.file_name_key == CONFIG_FILE_NAME_KEY == "config_file_name"
    assert slot.registry_key == CONFIG_REGISTRY_KEY == "config_registry"
    # 阶段 2 的两个 key（bootstrap 里的局部字面量）
    assert slot.config_key == "config"
    assert slot.configue_key == "configue"
    # main_file 省略时取 name，与 registry_config 的默认 "main" 一致
    assert slot.main_file == "main"

    # 与「真的走一遍单实例两阶段」写出来的容器键完全重合
    container = Container()
    register_all(container, (slot,))
    config = setup_config(container)
    assert container.get(CONFIG_SPEC_KEY) is not None
    assert container.get(CONFIG_DIR_KEY) == (tmp_path / "main").resolve()
    assert container.get(CONFIG_FILE_NAME_KEY) == "config.ini"
    assert container.get(CONFIG_REGISTRY_KEY) is not None
    assert container.get("config") is config
    assert container.get("configue") is config
    # 多实例编排没有另造一套 main_* key
    assert "main_spec" not in container
    assert "main_config" not in container


def test_config_slot_generates_prefixed_keys_for_non_main(
        tmp_path: Path,
) -> None:
    """``name="cache"``：``cache_spec / cache / cache_configue / cache_dir /
    cache_file_name / cache_registry``。"""
    slot = ConfigSlot("cache", tmp_path / "cache")

    assert slot.spec_key == "cache_spec"
    assert slot.config_key == "cache"
    assert slot.configue_key == "cache_configue"
    assert slot.dir_key == "cache_dir"
    assert slot.file_name_key == "cache_file_name"
    assert slot.registry_key == "cache_registry"
    # 声明名同样按 name 隔离（NodeKey[0]）
    assert slot.main_file == "cache"


# ---------------------------------------------------------------------------
# register_all 的一致性检查
# ---------------------------------------------------------------------------

def test_register_all_rejects_shared_default_registry(tmp_path: Path) -> None:
    """两个 slot 都没传 ``registry`` → 都落到默认表 → ValueError 提到 fork。"""
    container = Container()
    slots = (
        ConfigSlot("main", tmp_path / "main"),
        ConfigSlot("cache", tmp_path / "cache"),
    )
    try:
        with pytest.raises(ValueError, match="fork"):
            register_all(container, slots)
        # 检查失败不留下半登记状态
        assert container.get(CONFIG_SPEC_KEY) is None
        assert "cache_spec" not in container
    finally:
        # 不依赖 conftest：默认表自己清
        default_registry().clear()

    # 单个 slot 走默认表是合法的（main 用默认表、cache 用 fork 是标准用法）
    container = Container()
    slots = (
        ConfigSlot("main", tmp_path / "main"),
        _slot("cache", tmp_path),
    )
    register_all(container, slots)
    assert container.get(CONFIG_SPEC_KEY) is not None
    assert container.get("cache_spec") is not None


def test_register_all_rejects_duplicate_main_file(tmp_path: Path) -> None:
    """**同一张**声明表里两个 slot 的 ``main_file`` 相同 → ``FileInfo`` 覆盖 →
    ValueError（表不同则合法，见下一个用例）。"""
    container = Container()
    shared = default_registry().fork()
    slots = (
        ConfigSlot("main", tmp_path / "main", registry=shared),
        ConfigSlot(
            "cache", tmp_path / "cache", registry=shared, main_file="main",
        ),
    )

    with pytest.raises(ValueError, match="main_file"):
        register_all(container, slots)

    assert container.get(CONFIG_SPEC_KEY) is None


def test_register_all_allows_same_main_file_in_separate_registries(
        tmp_path: Path,
) -> None:
    """两张不同的 fork 表可以都叫 ``main``：``NodeKey`` 空间按实例隔离。"""
    container = Container()
    slots = (
        _slot("main", tmp_path, main_file="main"),
        _slot("cache", tmp_path, main_file="main"),
    )

    register_all(container, slots)
    configs = setup_all(container, slots)

    assert configs["main"].registry.file("main") is not None
    assert configs["cache"].registry.file("main") is not None
    # 两份 FileInfo 分属不同的表，各自的落点也不同
    assert (
        configs["main"].registry.file("main")
        is not configs["cache"].registry.file("main")
    )


def test_register_all_rejects_duplicate_container_keys(tmp_path: Path) -> None:
    """两个 slot 抢同一个容器 key（这里是 ``spec_key``）→ ValueError。"""
    container = Container()
    slots = (
        _slot("main", tmp_path),
        _slot("cache", tmp_path, spec_key="config_spec"),
    )

    with pytest.raises(ValueError, match="container key"):
        register_all(container, slots)

    assert container.get(CONFIG_SPEC_KEY) is None
    assert "cache_spec" not in container


def test_register_all_rejects_unknown_override_keys(tmp_path: Path) -> None:
    """``overrides`` 里的未知能力名不静默丢弃：登记前就报错。"""
    container = Container()
    slots = (
        _slot("main", tmp_path),
        _slot("cache", tmp_path, overrides={"bogus": object()}),
    )

    with pytest.raises(ValueError, match="bogus"):
        register_all(container, slots)

    # 检查在登记之前完成：main 也没被登记
    assert container.get(CONFIG_SPEC_KEY) is None
    assert "cache_spec" not in container


# ---------------------------------------------------------------------------
# setup_all：只 bind 指定的那一个
# ---------------------------------------------------------------------------

def test_setup_all_binds_only_named_slot(tmp_path: Path) -> None:
    """``bind="main"``：``_current`` 是 main，cache 的 ``_bind_token is None``。"""
    container = Container()
    slots = (_slot("main", tmp_path), _slot("cache", tmp_path))
    register_all(container, slots)

    configs = setup_all(container, slots, bind="main")

    assert current_config() is configs["main"]
    assert configs["main"]._bind_token is not None            # noqa: SLF001
    assert configs["cache"]._bind_token is None              # noqa: SLF001
    assert current_config() is not configs["cache"]
    # 两个实例都进了容器，各自一组 key
    assert container.get("config") is configs["main"]
    assert container.get("cache_configue") is configs["cache"]


def test_setup_all_with_bind_none_binds_nothing(tmp_path: Path) -> None:
    """``bind=None``：一个都不绑，``_current`` 保持进入前的值。"""
    before = _current.get()
    container = Container()
    slots = (_slot("main", tmp_path), _slot("cache", tmp_path))
    register_all(container, slots)

    configs = setup_all(container, slots, bind=None)

    assert current_config() is before
    assert configs["main"]._bind_token is None               # noqa: SLF001
    assert configs["cache"]._bind_token is None              # noqa: SLF001
    # 实例照样进容器
    assert container.get("config") is configs["main"]
    assert container.get("cache") is configs["cache"]


def test_setup_all_binds_non_main_slot(tmp_path: Path) -> None:
    """``bind="cache"``：只有 cache 抢 ``_current``，main 不绑。"""
    container = Container()
    slots = (_slot("main", tmp_path), _slot("cache", tmp_path))
    register_all(container, slots)

    configs = setup_all(container, slots, bind="cache")

    assert current_config() is configs["cache"]
    assert configs["cache"]._bind_token is not None          # noqa: SLF001
    assert configs["main"]._bind_token is None               # noqa: SLF001


def test_setup_all_rejects_unknown_bind_name(tmp_path: Path) -> None:
    """``bind`` 不在 slots 里 → ValueError（不猜「想绑哪个」）。"""
    container = Container()
    slots = (_slot("main", tmp_path),)
    register_all(container, slots)

    with pytest.raises(ValueError, match="bind='cache'"):
        setup_all(container, slots, bind="cache")


def test_setup_all_returns_both_instances(tmp_path: Path) -> None:
    """``{name: Configue}`` 两个实例都在、互不相同、声明快照各自独立。"""
    container = Container()
    slots = (_slot("main", tmp_path), _slot("cache", tmp_path))
    register_all(container, slots)

    configs = setup_all(container, slots)

    assert set(configs) == {"main", "cache"}
    assert isinstance(configs["main"], Configue)
    assert isinstance(configs["cache"], Configue)
    assert configs["main"] is not configs["cache"]

    # 每个实例只认得自己登记的文件：main 的 fork 里没有 cache 文件，反之亦然
    assert configs["main"].registry.file("main") is not None
    assert configs["main"].registry.file("cache") is None
    assert configs["cache"].registry.file("cache") is not None
    assert configs["cache"].registry.file("main") is None
    # 两份声明表是不同对象（fork 真隔离，不是共享默认表）
    assert configs["main"].registry is not configs["cache"].registry


# ---------------------------------------------------------------------------
# close_all：逆序关
# ---------------------------------------------------------------------------

def test_close_all_closes_in_reverse_order(tmp_path: Path) -> None:
    """按 bind 顺序逆序 ``close()``：``_current`` 回到 bind 之前的值。

    故意把 cache 也 bind 上去（栈变成 ``[main, cache]``）：正序关闭会让
    ``_current`` 停在已关闭的实例上，逆序才回到 ``before``。
    """
    before = _current.get()
    try:
        container = Container()
        slots = (_slot("main", tmp_path), _slot("cache", tmp_path))
        register_all(container, slots)
        configs = setup_all(container, slots, bind="main")

        configs["cache"].bind()                      # 栈：main → cache
        assert _current.get() is configs["cache"]

        close_all(configs)                           # 逆序：cache → main
        assert _current.get() is before              # 相对断言，不假设初始为 None
        assert configs["main"]._bind_token is None   # noqa: SLF001
        assert configs["cache"]._bind_token is None  # noqa: SLF001
    finally:
        # 断言中途失败也不把局部绑定留在 ContextVar 里
        _current.set(before)
