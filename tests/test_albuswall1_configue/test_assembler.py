#
"""Step 3 验收：``ConfigSpec`` + ``ConfigAssembler``。

钉死的语义（改实现前先看这里）：

* 两阶段不合并：``registry_config`` 只登记 + 出 spec，``setup_config`` 才装配；
* ``registry_config(container, dir, file)`` 的老调用点（含 6 个注入 kwarg）
  仍然工作，且等价于往 ``spec.overrides`` 里塞显式覆盖；
* 显式覆盖优先于默认工厂：``textstore=MemoryTextStore()`` 之后落盘就写进内存；
* 加能力是 O(1)：``register(...)`` 一行 + spec 字段，**不改 bootstrap 函数体**；
  若加了 ``Configue`` 不认识的能力，组装当场报出「需要配对 kwarg」而不是静默丢弃；
* 未注册的 override / format 立刻报错（不猜、不回落）；
* ``formats`` 决定「装配哪些格式」，不是把全部内置格式一股脑塞进去。

隔离规则（本包所有用例共用）
============================

``registry_config(..., registry=None)`` 会往**进程级** ``default_registry()``
里写一条 ``FileInfo``（阶段 1 把 ``None`` 换成默认表）。本目录的
``conftest.py`` 用 autouse fixture ``clean_registry`` 在**每个用例前后各**
``default_registry().clear()`` 一次，所以这类写入不会泄漏到别的用例——但用例
自身**不能假设**进入时默认表是空的，也不要在同一个用例里依赖「上一条用例的
登记」。

需要真隔离（两个实例并存、同名 ``main_file`` 各写各的）时，显式用
``default_registry().fork()``；需要验证旧签名的默认表行为（例如
``test_legacy_signature_keeps_container_keys_unchanged`` 断言
``spec.registry is default_registry()``）时，直接依赖上面那条 autouse 清理，
**不要**在用例里自己 ``clear()``。若将来把用例移到没有该 fixture 的目录，
必须自带 ``try/finally: default_registry().clear()``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from albuswall1.configue import (
    CONFIG_SPEC_KEY,
    ConfigAssembler,
    ConfigFile,
    ConfigSpec,
    Configue,
    DeclarationRegistry,
    default_assembler,
    default_registry,
    registry_config,
    setup_config,
)
from albuswall1.configue.bootstrap import CONFIG_REGISTRY_KEY, DEFAULT_FILE_ORDER
from albuswall1.configue.registry import _current, current_config
from albuswall1.core import Container
from albuswall1.core.errors import MissingDependencyError
from albuswall1.configue.ports import BackendRegistry

from ._fakes import FakeBackend, FakeSerializer, MissingTextStore, StaticTextStore


class MemoryTextStore:
    """内存文件系统：``overrides`` 的典型用途（也让落盘断言不碰真磁盘）。"""

    def __init__(self) -> None:
        self.files: dict[Path, str] = {}

    def exists(self, path: Path) -> bool:
        return path in self.files

    def read_text(self, path: Path) -> str:
        return self.files.get(path, "")

    def write_text(self, path: Path, text: str) -> None:
        self.files[path] = text

    def __repr__(self) -> str:
        return f"MemoryTextStore(files={list(self.files)})"


def _declared_registry() -> tuple[DeclarationRegistry, type]:
    """登记一个 optional 的 ``config.ini`` + 一个 ``[core] port`` 声明类。"""
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "config.ini", name="main", optional=True)

    class Conf:
        port: int = 8000

    return registry, registry.configclass(("core",), "main")(Conf)


# ---------------------------------------------------------------------------
# 两阶段仍是两阶段
# ---------------------------------------------------------------------------

def test_legacy_two_stage_call_still_works(tmp_path: Path) -> None:
    container = Container()

    registry_config(container, tmp_path, "config.ini")  # 老签名，3 个位置参数
    assert container.get("config") is None              # 阶段 1 不造实例
    assert container.get(CONFIG_REGISTRY_KEY) is not None
    spec = container.get(CONFIG_SPEC_KEY)
    assert isinstance(spec, ConfigSpec)
    assert spec.file_name == "config.ini"
    assert spec.main_file == "main"

    config = setup_config(container)
    assert isinstance(config, Configue)
    assert container.get("config") is config
    assert container.get("configue") is config
    assert config.base_dir == tmp_path.resolve()


def test_setup_without_registry_config_fails_loudly() -> None:
    with pytest.raises(MissingDependencyError):
        setup_config(Container())


def test_explicit_overrides_reach_the_runtime(tmp_path: Path) -> None:
    registry, Conf = _declared_registry()
    store = MemoryTextStore()
    container = Container()

    registry_config(
        container, tmp_path, "config.ini",
        registry=registry,
        textstore=store,
        serializer=FakeSerializer(),
    )
    config = setup_config(container)

    assert Conf().port == 8000            # 默认值经 FakeSerializer 注入
    config.set(("main", "core", "port"), 9000)
    config.flush()

    written = store.files[tmp_path.resolve() / "config.ini"]
    assert "9000" in written              # 落盘走进注入的 textstore
    assert not (tmp_path / "config.ini").exists()


# ---------------------------------------------------------------------------
# 装配器：能力注册是 O(1)
# ---------------------------------------------------------------------------

def test_new_capability_needs_no_bootstrap_change(tmp_path: Path) -> None:
    """三个 register 一行一个：能力表 + 工厂，函数体一个字不改。"""
    registry, Conf = _declared_registry()
    built: list[tuple[str, ...]] = []

    assembler = ConfigAssembler()
    assembler.register("registry", lambda spec, deps: registry.snapshot())
    assembler.register("backends", lambda spec, deps: _record(built, spec, BackendRegistry()))
    assembler.register("serializer", lambda spec, deps: FakeSerializer())
    assembler.register("textstore", lambda spec, deps: MissingTextStore())
    assembler.register_format("ini", backend=FakeBackend)
    assembler.register_format("json", backend=FakeBackend)

    spec = ConfigSpec(config_dir=tmp_path, registry=registry, formats=("ini", "json"))
    config = assembler.assemble(spec)

    assert isinstance(config, Configue)
    assert built == [("ini", "json")]     # formats 原样传给工厂（工厂自己决定用哪些）
    assert config.load() == ("main",)


def _record(
        sink: list[tuple[str, ...]],
        spec: ConfigSpec,
        backends: BackendRegistry,
) -> BackendRegistry:
    sink.append(tuple(spec.formats))
    backends.register(FakeBackend())
    return backends


def test_new_format_is_one_registration(tmp_path: Path) -> None:
    """把 ``ini`` 换成替身后端：格式登记是「一行 + spec 的 formats」。"""
    registry, Conf = _declared_registry()

    class LoudBackend(FakeBackend):
        def parse_text(self, text: str) -> dict[str, Any]:
            return {"core": {"port": "1234"}}

    assembler = ConfigAssembler()
    assembler.register("registry", lambda spec, deps: registry.snapshot())
    assembler.register("serializer", lambda spec, deps: FakeSerializer())
    assembler.register("textstore", lambda spec, deps: StaticTextStore("[core]\nport = 1\n"))
    assembler.register(
        "backends",
        lambda spec, deps: _backends_of(spec, assembler),
    )
    assembler.register_format("ini", backend=LoudBackend)

    config = assembler.assemble(ConfigSpec(config_dir=tmp_path, formats=("ini",)))
    config.load()

    # 主文件走的是 LoudBackend 的解析结果（不是默认的 IniBackend）
    assert config.get(("main", "core", "port")) == "1234"


def _backends_of(spec: ConfigSpec, assembler: ConfigAssembler) -> BackendRegistry:
    backends = BackendRegistry()
    for name in spec.formats:
        backends.register(assembler.backend_for(name))
    return backends


def test_unknown_capability_override_is_rejected(tmp_path: Path) -> None:
    assembler = ConfigAssembler()
    assembler.register("textstore", lambda spec, deps: MissingTextStore())

    spec = ConfigSpec(config_dir=tmp_path, overrides={"txstore": MissingTextStore()})
    with pytest.raises(ValueError, match="unknown capabilities"):
        assembler.assemble(spec)


def test_unknown_format_is_rejected(tmp_path: Path) -> None:
    assembler = ConfigAssembler()
    spec = ConfigSpec(config_dir=tmp_path, formats=("toml",))
    with pytest.raises(ValueError, match="unknown formats"):
        assembler.assemble(spec)


def test_capability_unknown_to_configue_is_reported(tmp_path: Path) -> None:
    """新能力必须在 ``Configue.__init__`` 有配对 kwarg——不静默丢弃。"""
    registry, _Conf = _declared_registry()
    assembler = ConfigAssembler()
    assembler.register("registry", lambda spec, deps: registry.snapshot())
    assembler.register("backends", lambda spec, deps: BackendRegistry())
    assembler.register("serializer", lambda spec, deps: FakeSerializer())
    assembler.register("textstore", lambda spec, deps: MissingTextStore())
    assembler.register("remote_source", lambda spec, deps: object())  # 没有配对 kwarg
    assembler.register_format("ini", backend=FakeBackend)

    with pytest.raises(ValueError, match="needs a matching Configue keyword"):
        assembler.assemble(ConfigSpec(config_dir=tmp_path, formats=("ini",)))


def test_assemble_requires_a_spec(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="expects a ConfigSpec"):
        default_assembler().assemble(tmp_path)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 默认装配器
# ---------------------------------------------------------------------------

def test_default_assembler_registers_capabilities_and_formats() -> None:
    assembler = default_assembler()
    assert assembler is default_assembler()      # 模块级一次
    assert assembler.names() == (
        "registry", "codec", "backends", "serializer", "serializers",
        "textstore", "strictness",
    )
    assert assembler.formats() == ("ini", "json")
    # 内部件不外露（codec 只喂给 serializer）
    assert assembler._expose["codec"] is False    # noqa: SLF001


# ---------------------------------------------------------------------------
# 多实例：同一容器里跑两个 Configue（容器键参数化）
# ---------------------------------------------------------------------------

def test_two_instances_coexist_on_one_container(tmp_path: Path) -> None:
    """两组容器键 → 两个实例并存，谁也盖不掉谁（默认键不受影响）。

    **声明表来源**：两个实例各用一份 ``default_registry().fork()``（真隔离的
    新表），而不是共享同一份 fork。这样两个实例的 ``main_file`` 可以都叫
    ``"main"``——并存不靠 ``main_file`` 区分，隔离完全来自容器键与各自独立的
    声明表；共享一份 fork 的形态由 ``test_main_file_names_do_not_collide`` 覆盖。
    """
    container = Container()
    main_registry = default_registry().fork()
    cache_registry = default_registry().fork()

    registry_config(
        container, tmp_path, "config.ini",
        registry=main_registry,
        spec_key="main_spec", dir_key="main_dir",
        file_name_key="main_file_name", registry_key="main_registry",
    )
    main = setup_config(
        container,
        spec_key="main_spec", config_key="main_config",
        configue_key="main_configue",
    )

    registry_config(
        container, tmp_path, "cache.ini",
        registry=cache_registry,
        spec_key="cache_spec", dir_key="cache_dir",
        file_name_key="cache_file_name", registry_key="cache_registry",
    )
    cache = setup_config(
        container,
        spec_key="cache_spec", config_key="cache_config",
        configue_key="cache_configue",
    )

    assert isinstance(main, Configue)
    assert isinstance(cache, Configue)
    assert main is not cache
    assert container.get("main_config") is main
    assert container.get("main_configue") is main
    assert container.get("cache_config") is cache
    assert container.get("cache_configue") is cache
    # 默认键没被这组参数化调用写到
    assert container.get("config") is None
    assert container.get("config_spec") is None

    # 两份声明快照互不包含对方的声明（同名的 FileInfo 是两个不同条目）
    main_info = main.registry.file("main")
    cache_info = cache.registry.file("main")
    assert main_info is not None and cache_info is not None
    assert main_info is not cache_info
    assert main_info.file_path == "config.ini"
    assert cache_info.file_path == "cache.ini"
    assert main.registry.file_names == frozenset({"main"})
    assert cache.registry.file_names == frozenset({"main"})
    # 各自 fork：两个快照是不同对象（隔离是对象级的，不是内容级）
    assert main.registry is not cache.registry
    assert main.registry.files is not cache.registry.files

    # 对一个实例 set() 不串另一个的脏标记（两个方向都验）
    main.set(("main", "probe"), 1)
    assert main.dirty == ("main",)
    assert cache.dirty == ()
    cache.set(("main", "probe"), 2)
    assert cache.dirty == ("main",)
    assert main.dirty == ("main",)

    # 第二个实例的装配没有把第一个实例 close() 掉：两个绑定都还在
    assert main._bind_token is not None            # noqa: SLF001
    assert cache._bind_token is not None           # noqa: SLF001

    # 探测 ``_current`` 支持 reset，同时**不消耗** main 的 ``_bind_token``：
    # token 是一次性的（reset 过就作废，main.close() 会静默撤销不了绑定），
    # 所以用独立的 probe token 探测，而不是拿 main 的 token 去 reset。
    # 故意访问私有 _current / _bind_token：本项断言的对象就是绑定语义本身。
    probe = _current.set(main)
    _current.reset(probe)
    assert _current.get() is cache                 # 探测没有改变当前 Resolver
    assert main._bind_token is not None            # noqa: SLF001

    # 反序关闭第二个实例（正常用法）；第一个实例不在这里 close——它的 token
    # 仍然有效，退出后由本目录 conftest 的 clean_registry 负责关闭。
    cache.close()
    assert main.dirty == ("main",)                 # 脏标记没被别人的 close 清掉


def test_main_file_names_do_not_collide(tmp_path: Path) -> None:
    """共享一份声明表时，不同 ``main_file`` 的 ``FileInfo`` 互不覆盖。

    两份文件都是 ``*.ini``（``config.ini`` / ``cache.ini``）：本测试只验证
    ``name`` / ``file_path`` 的隔离与登记参数默认值，**不**验证「后缀参与格式
    推断」——两个文件的后缀相同，格式推断的差异在这里看不出来。
    """
    shared = default_registry().fork()
    container = Container()

    registry_config(
        container, tmp_path, "config.ini",
        registry=shared, main_file="main",
        spec_key="main_spec", dir_key="main_dir",
        file_name_key="main_file_name", registry_key="main_registry",
    )
    main = setup_config(
        container,
        spec_key="main_spec", config_key="main_config",
        configue_key="main_configue",
    )

    registry_config(
        container, tmp_path, "cache.ini",
        registry=shared, main_file="cache",
        spec_key="cache_spec", dir_key="cache_dir",
        file_name_key="cache_file_name", registry_key="cache_registry",
    )
    cache = setup_config(
        container,
        spec_key="cache_spec", config_key="cache_config",
        configue_key="cache_configue",
    )

    main_info = main.registry.file("main")
    cache_info = cache.registry.file("cache")
    files = {f.name: f for f in shared.registered_files()}
    assert set(files) == {"main", "cache"}
    assert main_info is not None and main_info.file_path == "config.ini"
    assert cache_info is not None and cache_info.file_path == "cache.ini"
    # 两份 FileInfo 是不同条目：同名注册会覆盖，异名注册不会
    assert main_info is not cache_info
    assert main_info.name == "main"
    assert cache_info.name == "cache"
    # 名字不同之外，落点（file_path）也不同——只断言 name 等于没测隔离
    assert main_info.file_path != cache_info.file_path
    assert main_info.file_path.endswith("config.ini")
    assert cache_info.file_path.endswith("cache.ini")
    # 两个实例都没传 file_order：默认值没被参数化改动
    assert files["main"].order == files["cache"].order == DEFAULT_FILE_ORDER
    # optional 两边都是默认 True：默认值未变，故两边相同，不作独立断言。
    # 先装配的实例快照里没有后来声明的文件
    assert main.registry.file("cache") is None
    assert cache.registry.file("main") is not None   # 共享表：它包含先登记的那条
    assert cache.registry.file("main").file_path == "config.ini"


def test_bind_false_does_not_steal_the_current_resolver(tmp_path: Path) -> None:
    """``bind=False``：不写 ``_current``、不写 ``Configue._instance``。"""
    container = Container()
    current_before = current_config()
    instance_before = Configue._instance  # noqa: SLF001

    registry_config(
        container, tmp_path, "cache.ini",
        spec_key="cache_spec", dir_key="cache_dir",
        file_name_key="cache_file_name", registry_key="cache_registry",
    )
    cache = setup_config(
        container, spec_key="cache_spec", bind=False,
        config_key="cache_config", configue_key="cache_configue",
    )

    assert cache._bind_token is None                       # noqa: SLF001
    assert current_config() is current_before              # 没抢路由
    assert Configue._instance is instance_before           # noqa: SLF001
    # 实例照样进容器
    assert container.get("cache_config") is cache
    assert container.get("config") is None


def test_close_previous_false_keeps_the_overwritten_instance_alive(
        tmp_path: Path,
) -> None:
    """``close_previous=False``：旧实例的绑定与脏标记都不动。"""
    container = Container()

    registry_config(
        container, tmp_path, "config.ini", registry=default_registry().fork(),
    )
    first = setup_config(container)
    first.set(("main", "probe"), 1)
    token = first._bind_token                              # noqa: SLF001
    assert token is not None
    assert first.dirty == ("main",)

    registry_config(
        container, tmp_path, "config.ini", registry=default_registry().fork(),
    )
    second = setup_config(container, close_previous=False)

    assert second is not first
    assert container.get("config") is second
    assert first._bind_token is token                      # noqa: SLF001
    assert first.dirty == ("main",)                        # 脏标记没被清


def test_legacy_signature_keeps_container_keys_unchanged(tmp_path: Path) -> None:
    """不带任何新参数：六个容器键 / bind / close_previous 与改动前一致。"""
    container = Container()
    registry_config(container, tmp_path, "config.ini")   # 老签名

    # 阶段 1 写四个键：spec / dir / file_name / registry
    spec = container.get("config_spec")
    assert isinstance(spec, ConfigSpec)
    assert spec.main_file == "main"
    # 旧签名不传 registry：spec 拿到的就是模块级默认表本身（不是 fork）
    assert spec.registry is default_registry()

    config_dir = container.get("config_dir")
    assert isinstance(config_dir, Path)
    assert config_dir == tmp_path.resolve()
    assert isinstance(container.get("config_file_name"), str)
    assert container.get("config_file_name") == "config.ini"
    assert container.get(CONFIG_REGISTRY_KEY) is default_registry()
    # 阶段 1 不造实例
    assert container.get("config") is None
    assert container.get("configue") is None

    config = setup_config(container)                     # 老签名

    # 阶段 2 写两个键：config / configue（同一个实例）
    assert container.get("config") is config
    assert container.get("configue") is config
    assert container.get("config") is container.get("configue")
    assert current_config() is config                    # bind 默认照旧
    assert config._bind_token is not None                # noqa: SLF001

    # 同键再装配一次：默认 close_previous=True 仍然把旧实例关掉
    config.set(("main", "probe"), 1)
    assert config.dirty == ("main",)

    registry_config(
        container, tmp_path, "config.ini", registry=default_registry().fork(),
    )
    second = setup_config(container)

    assert second is not config
    assert container.get("config") is second
    assert config._bind_token is None                    # noqa: SLF001
    assert config.dirty == ()


def _assembled(tmp_path: Path, tag: str) -> Configue:
    """独立容器 + 独立 fork 表，装配一个实例（``bind`` 默认 True）。"""
    container = Container()
    registry_config(
        container, tmp_path, f"{tag}.ini", registry=default_registry().fork(),
    )
    return setup_config(container)


def test_nested_bind_requires_reverse_close_order(tmp_path: Path) -> None:
    """同一上下文内多次 ``bind()`` 时，``close()`` 必须按 bind 的反序。

    钉住 ``Configue.close()`` 文档「多实例顺序」段的已知约束：反序关闭不抛，
    但 ``_current`` 会被还原到错误的层级，最终指向一个已关闭的实例。
    故意访问私有 ``_current``：本测试的对象就是绑定栈语义本身。
    """
    before = _current.get()
    try:
        a = _assembled(tmp_path, "a")
        b = _assembled(tmp_path, "b")
        assert _current.get() is b                    # a bind → b bind

        # 反例：先关非栈顶的 a。不抛，但 _current 被还原成 a bind 之前的旧值
        # （不是 b）；接着关 b，_current 又变成已关闭的 a。
        a.close()
        assert _current.get() is not b
        assert _current.get() is before               # 相对断言：不假设外层是 None

        b.close()
        assert _current.get() is a                    # 已关闭的实例留在路由位上

        # 正例：先把上一步的错值清掉，再用新的一对演示正确用法
        _current.set(before)
        c = _assembled(tmp_path, "c")
        d = _assembled(tmp_path, "d")
        assert _current.get() is d
        d.close()                                     # 后 bind 的先 close
        assert _current.get() is c
        c.close()
        assert _current.get() is before
    finally:
        # 兜底：断言中途失败也不把局部状态留在 ContextVar 里。
        _current.set(before)
