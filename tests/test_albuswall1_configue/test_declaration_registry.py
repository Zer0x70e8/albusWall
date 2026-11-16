#
"""Step 1 验收：``DeclarationRegistry`` + ``Declarations`` 快照。

钉死的语义（改实现前先看这里）：

* ``fork()`` **真隔离**：两条登记表各自 ``reg()`` / ``@configclass`` 互不可见；
* ``snapshot()`` 是**冻结**的：之后再登记也不会回灌到已有快照；
* ``Configue`` 只读构造时收口的快照：两个实例吃两份 fork 出来的快照，
  ``files()`` / ``classes()`` / 键空间互不干扰；
* ``Declarations`` 满足 ``ports.DeclarationSource``，所以容器里的
  ``config_registry`` 换成快照后自省命令照常工作；
* 描述符自带 ``file`` / ``owner`` 快照（不再查全局表），借用的描述符仍报
  ``ConfigClassNotRegistered``；
* ``ConfigDeclarationConflict`` 的检测逻辑随表迁移，fork 上也生效。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from albuswall1.configue import (
    ConfigDeclarationConflict,
    ConfigFile,
    Configue,
    DeclarationRegistry,
    Declarations,
    classes_in,
    configclass,
    declarations,
    default_registry,
    field,
    fork_registry,
    reg,
    registered_files,
)
from albuswall1.configue.errors import ConfigClassNotRegistered
from albuswall1.configue.ports import BackendRegistry, DeclarationSource
from albuswall1.configue.registry import _ConfigSlot

from ._fakes import FakeBackend, FakeSerializer, MissingTextStore


def _config(declarations_source: Any, *, base_dir: Path | None = None) -> Configue:
    """用假依赖装配一个 ``Configue``（Step 1 只关心声明源是否被快照）。"""
    backends = BackendRegistry()
    backends.register(FakeBackend())
    return Configue(
        declarations_source,
        base_dir=base_dir or Path("/tmp/configue1-step1"),
        backends=backends,
        serializer=FakeSerializer(),
        textstore=MissingTextStore(),
    )


# ---------------------------------------------------------------------------
# 快照 / fork
# ---------------------------------------------------------------------------

def test_snapshot_is_a_frozen_copy() -> None:
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)
    snapshot = registry.snapshot()

    # 之后继续登记：快照不变，新快照才有
    registry.reg(ConfigFile.INI, "extra.ini", name="extra", optional=True)

    assert [f.name for f in snapshot.files] == ["main"]
    assert [f.name for f in registry.snapshot().files] == ["main", "extra"]
    assert isinstance(snapshot.files, tuple) and isinstance(snapshot.classes, tuple)


def test_snapshot_is_immutable() -> None:
    snapshot = Declarations()
    with pytest.raises(Exception):
        snapshot.files = ()  # type: ignore[misc]  frozen dataclass


def test_fork_is_really_isolated() -> None:
    left = DeclarationRegistry()
    left.reg(ConfigFile.INI, "a.ini", name="main", optional=True)

    right = left.fork()
    right.reg(ConfigFile.INI, "b.ini", name="extra", optional=True)

    class RightConf:
        debug: bool = False

    right.configclass(("core",), "extra")(RightConf)

    assert [f.name for f in left.registered_files()] == ["main"]
    assert [f.name for f in right.registered_files()] == ["main", "extra"]
    assert left.declarations() == ()
    assert [info.cls for info in right.declarations()] == [RightConf]
    assert left.snapshot().classes == ()


def test_fork_shares_entries_but_not_tables() -> None:
    base = DeclarationRegistry()
    base.reg(ConfigFile.INI, "a.ini", name="main", optional=True)
    clone = base.fork()

    # 条目（FileInfo）是 frozen 的，共享安全；表是新的
    assert clone.registered_files() == base.registered_files()
    clone.clear()
    assert base.registered_files() != ()


def test_default_registry_is_not_the_only_instance() -> None:
    assert fork_registry() is not default_registry()
    assert fork_registry().snapshot() == Declarations()


# ---------------------------------------------------------------------------
# 两个 Configue 吃两份快照
# ---------------------------------------------------------------------------

def test_two_configues_from_forked_snapshots_do_not_interfere() -> None:
    left = DeclarationRegistry()
    left.reg(ConfigFile.INI, "left.ini", name="main", optional=True)

    class LeftConf:
        port: int = 8000

    left.configclass(("core",), "main")(LeftConf)

    right = left.fork()
    right.reg(ConfigFile.INI, "right.ini", name="extra", optional=True)

    class RightConf:
        theme: str = "dark"

    right.configclass(("ui",), "extra")(RightConf)

    left_config = _config(left.snapshot())
    right_config = _config(right.snapshot())
    left_config.load()
    right_config.load()

    assert [f.name for f in left_config.files()] == ["main"]
    assert [f.name for f in right_config.files()] == ["main", "extra"]
    assert [info.cls for info in left_config.classes()] == [LeftConf]
    assert [info.cls for info in right_config.classes()] == [LeftConf, RightConf]

    # 键空间也隔离：右边多出 ui.theme
    assert "main.core.port" in left_config.keys()
    assert "extra.ui.theme" not in left_config.keys()
    assert "extra.ui.theme" in right_config.keys()

    # 各自的 registry property 就是自己的快照
    assert left_config.registry is not right_config.registry


def test_configue_takes_a_snapshot_at_construction() -> None:
    """构造之后再往同一张表里 reg，已装配实例的行为不跟着变。"""
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)
    config = _config(registry)
    config.load()

    registry.reg(ConfigFile.INI, "late.ini", name="late", optional=True)

    assert [f.name for f in config.files()] == ["main"]
    assert config.load() == ()  # 幂等：快照里没有 late


def test_module_level_registration_still_works() -> None:
    reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    @configclass(("core",), "main")
    class ModuleConf:
        debug: bool = field(default=False, label="调试")

    assert [f.name for f in registered_files()] == ["main"]
    assert [info.cls for info in declarations()] == [ModuleConf]
    assert classes_in("main") == (ModuleConf,)
    assert default_registry().snapshot().classes[0].cls is ModuleConf


def test_declarations_satisfies_declaration_source() -> None:
    reg(ConfigFile.INI, "main.ini", name="main", optional=True)
    snapshot = default_registry().snapshot()

    assert isinstance(snapshot, DeclarationSource)
    assert [f.name for f in snapshot.registered_files()] == ["main"]
    assert snapshot.declarations() == ()


# ---------------------------------------------------------------------------
# 描述符自给自足
# ---------------------------------------------------------------------------

def test_configue_registry_property_is_a_read_only_snapshot() -> None:
    """``Configue.registry`` 的语义收窄：从「活表」变成「冻结快照」。

    改造前它返回模块 / 登记表对象（可 ``reg()``）；现在返回 ``Declarations``。
    收窄是显式的：写操作抛 ``TypeError`` 并指路，而不是 ``AttributeError``。

    消费方证据（本仓全部读者，见报告）：``config.registry`` 命令读的是**容器**
    的 ``config_registry`` 键（活登记表，只调 ``registered_files()`` /
    ``declarations()``）；没有任何代码读 ``Configue.registry``。
    """
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    class Conf:
        port: int = 8000

    registry.configclass(("core",), "main")(Conf)
    config = _config(registry.snapshot())
    snapshot = config.registry

    assert isinstance(snapshot, Declarations)
    # 只读面照常
    assert [f.name for f in snapshot.registered_files()] == ["main"]
    assert [info.cls for info in snapshot.declarations()] == [Conf]
    # 写面显式拒绝，并说明该改用什么
    with pytest.raises(TypeError, match="frozen snapshot"):
        snapshot.reg(ConfigFile.INI, "x.ini", name="x", optional=True)
    with pytest.raises(TypeError, match="frozen snapshot"):
        snapshot.configclass(("core",), "main")(Conf)

    # 活表仍可写（容器 config_registry 那条路没被收窄）
    registry.reg(ConfigFile.INI, "later.ini", name="later", optional=True)
    assert [f.name for f in registry.registered_files()] == ["main", "later"]
    assert [f.name for f in snapshot.registered_files()] == ["main"]


def test_slot_carries_file_and_owner() -> None:
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    class Conf:
        port: int = 8000

    registry.configclass(("core",), "main")(Conf)

    slot = Conf.__dict__["port"]
    assert isinstance(slot, _ConfigSlot)
    assert slot.file == "main"
    assert slot.owner is Conf
    assert slot.path == ("core", "port")


def test_inherited_slot_semantics_are_pinned() -> None:
    """**语义收窄**（改造前这里能读到值，改造后会报错）：继承字段必须重声明。

    改造前：``_ConfigSlot.__get__`` 查 ``_CLASSES[type(instance)]``——子类一旦
    装饰过，就读**子类登记的文件**（可能与声明字段的父类文件不同），于是
    ``Sub().x`` 会静默路由到另一个节点。

    改造后：描述符只认 ``self.file`` + ``self.owner``（声明它的那个类）。判定
    规则与 ``@configclass`` 的既有契约一致——「只读取自身注解，不收集父类
    字段」——所以：

    * 子类**没**装饰：报 ``ConfigClassNotRegistered``（与改造前一致）；
    * 子类**装饰了**但没重声明该字段：报 ``ConfigClassNotRegistered``（收窄：
      不再静默读父类文件的节点）；
    * 子类在自己文件里**重声明**该字段：正常工作（自己的声明自己的 slot）。
    """
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)
    registry.reg(ConfigFile.INI, "sub.ini", name="sub", optional=True)

    class Base:
        port: int = 8000

    registry.configclass(("core",), "main")(Base)

    class Undecorated(Base):
        pass

    with pytest.raises(ConfigClassNotRegistered):
        _ = Undecorated().port          # 与改造前一致

    class Decorated(Base):
        extra: str = "x"

    registry.configclass(("core",), "sub")(Decorated)

    with pytest.raises(ConfigClassNotRegistered, match="is not the owner"):
        _ = Decorated().port            # 收窄：不静默读 main 里的节点
    assert Decorated.__dict__["extra"].file == "sub"

    class Redeclared(Base):
        port: int = 8000
        extra: str = "x"

    registry.configclass(("core",), "sub")(Redeclared)
    assert Redeclared.__dict__["port"].owner is Redeclared
    assert Redeclared.__dict__["port"].file == "sub"


def test_borrowed_slot_still_reports_unregistered() -> None:
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    class Conf:
        port: int = 8000

    registry.configclass(("core",), "main")(Conf)

    class Stranger:
        port = Conf.__dict__["port"]  # noqa: SIM115  故意借用别人的描述符

    with pytest.raises(ConfigClassNotRegistered):
        _ = Stranger().port


# ---------------------------------------------------------------------------
# 冲突检测随表迁移
# ---------------------------------------------------------------------------

def test_conflict_detection_runs_on_a_forked_table() -> None:
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    class First:
        port: int = 8000

    registry.configclass(("core",), "main")(First)

    class Second:
        port: str = "8000"  # 同一个 NodeKey，类型不同 → 冲突

    with pytest.raises(ConfigDeclarationConflict):
        registry.configclass(("core",), "main")(Second)

    # 冲突抛错时登记表保持原样（不留半登记状态）
    assert [info.cls for info in registry.declarations()] == [First]


def test_equivalent_declarations_share_a_node() -> None:
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "main.ini", name="main", optional=True)

    class First:
        port: int = 8000

    class Second:
        port: int = field(default=8000, label="端口", group=("core", "常用"))

    registry.configclass(("core",), "main")(First)
    registry.configclass(("core",), "main")(Second)  # 展示信息不同不算冲突

    assert [info.cls for info in registry.declarations()] == [First, Second]
    # 展示元数据不进存储层：两处声明的 NodeKey 完全一致
    first, second = registry.declarations()[0].fields[0], registry.declarations()[1].fields[0]
    assert first.path == second.path == ("core", "port")
