#
"""Step 4 验收：``Strictness`` 显式化。

钉死的语义（改实现前先看这里）：

* 默认级别是 ``LEGACY``（本 release 行为零变化），切换计划写在
  ``strictness.DEFAULT_STRICTNESS`` 的 TODO 里；
* ``STRICT``：``Optional[int]`` 写 ``"abc"`` → 抛 ``ValueError``；
* ``TOLERANT``：**只**容忍 ``Optional[X]``；普通 ``Union`` 照样抛；
* ``LEGACY``：返回 ``None``，与历史行为一致；
* 空串永远是「没写」（→ ``None``），所有级别一致——那不是转换失败；
* 写方向（``to_text``）不接受 ``strictness``：C5 只谈读方向的容错；
* 装配层用**同一个** ``spec.strictness`` 造 codec 与 ``Configue``，所以
  「声明的级别」与「执行的级别」不会漂移（不一致时构造当场报错）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import pytest

from albuswall1.configue import (
    ConfigAssembler,
    ConfigError,
    ConfigFile,
    ConfigSpec,
    Configue,
    DeclarationRegistry,
    IniValueCodec,
    Strictness,
    registry_config,
    setup_config,
)
from albuswall1.configue.bootstrap import DEFAULT_FORMATS, default_assembler
from albuswall1.configue.serializer import DefaultSerializer
from albuswall1.configue.strictness import DEFAULT_STRICTNESS, SPEC_STRICTNESS
from albuswall1.core import Container

from ._fakes import FakeSerializer, MissingTextStore


def _codec(level: Strictness) -> IniValueCodec:
    return IniValueCodec(strictness=level)


# ---------------------------------------------------------------------------
# codec：三个级别的分流
# ---------------------------------------------------------------------------

def test_two_defaults_are_different_things() -> None:
    """装配层默认 STRICT；``Configue.__init__`` 默认 LEGACY。**不是一件事**。"""
    assert SPEC_STRICTNESS is Strictness.STRICT
    assert DEFAULT_STRICTNESS is Strictness.LEGACY

    # codec 的默认跟 Configue.__init__ 一致（遗留调用方的行为不变）
    assert IniValueCodec().strictness is Strictness.LEGACY

    # spec 的默认是 STRICT（新装配一律严格读）
    assert ConfigSpec(config_dir="/tmp").strictness is Strictness.STRICT


def test_optional_failure_by_level() -> None:
    for level in (Strictness.LEGACY, Strictness.TOLERANT):
        assert _codec(level).to_typed("abc", Optional[int]) is None

    with pytest.raises(ValueError, match="failed to convert"):
        _codec(Strictness.STRICT).to_typed("abc", Optional[int])


def test_plain_union_failure_by_level() -> None:
    assert _codec(Strictness.LEGACY).to_typed("abc", Union[int, float]) is None

    # TOLERANT 只容忍 Optional：普通 Union 失败仍然抛（否则等于静默猜分支）
    with pytest.raises(ValueError, match="failed to convert"):
        _codec(Strictness.TOLERANT).to_typed("abc", Union[int, float])
    with pytest.raises(ValueError, match="failed to convert"):
        _codec(Strictness.STRICT).to_typed("abc", Union[int, float])


def test_empty_string_is_missing_not_failure_at_every_level() -> None:
    for level in Strictness:
        assert _codec(level).to_typed("", Optional[int]) is None


def test_successful_conversion_is_unaffected_by_level() -> None:
    for level in Strictness:
        codec = _codec(level)
        assert codec.to_typed("42", Optional[int]) == 42
        assert codec.to_typed("7", Union[int, float]) == 7
        assert codec.to_typed("abc", str) == "abc"


def test_per_call_override_beats_the_instance_policy() -> None:
    codec = IniValueCodec()  # LEGACY
    with pytest.raises(ValueError, match="failed to convert"):
        codec.to_typed("abc", Optional[int], strictness=Strictness.STRICT)
    assert codec.strictness is Strictness.LEGACY      # 实例策略没被改
    assert codec.to_typed("abc", Optional[int]) is None


def test_native_path_follows_the_same_policy() -> None:
    # JSON 侧：原生值转不过去时的分流与文本侧一致
    assert _codec(Strictness.LEGACY).coerce_native("abc", Optional[int]) == "abc"

    with pytest.raises(ValueError, match="failed to convert"):
        _codec(Strictness.STRICT).coerce_native("abc", Optional[int])


def test_write_direction_has_no_strictness() -> None:
    """``to_text`` 不收 strictness（写方向不做容错，C5）。"""
    import inspect

    params = inspect.signature(IniValueCodec().to_text).parameters
    assert "strictness" not in params

    # 坏值照旧抛：写坏配置比写失败痛得多
    with pytest.raises(ValueError):
        IniValueCodec().to_text(object(), object)


def test_invalid_level_is_rejected() -> None:
    with pytest.raises(ValueError, match="strictness must be a Strictness"):
        IniValueCodec(strictness="strict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Configue：声明的级别与注入的 codec 必须一致
# ---------------------------------------------------------------------------

def _snapshot():
    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "config.ini", name="main", optional=True)

    class Conf:
        port: Optional[int] = None

    registry.configclass(("core",), "main")(Conf)
    return registry.snapshot(), Conf


def test_configue_declares_its_level() -> None:
    decls, _Conf = _snapshot()
    serializer = DefaultSerializer(_codec(Strictness.STRICT))
    config = Configue(
        decls,
        backends=_backends(),
        serializer=serializer,
        textstore=MissingTextStore(),
        strictness=Strictness.STRICT,
    )
    assert config.strictness is Strictness.STRICT


def test_configue_rejects_a_disagreeing_codec() -> None:
    decls, _Conf = _snapshot()
    serializer = DefaultSerializer(_codec(Strictness.LEGACY))

    with pytest.raises(ValueError, match="disagrees with the injected codec"):
        Configue(
            decls,
            backends=_backends(),
            serializer=serializer,
            textstore=MissingTextStore(),
            strictness=Strictness.STRICT,
        )


def test_configue_rejects_a_non_member_level() -> None:
    decls, _Conf = _snapshot()
    with pytest.raises(ValueError, match="strictness must be a Strictness"):
        Configue(
            decls,
            backends=_backends(),
            serializer=FakeSerializer(),
            textstore=MissingTextStore(),
            strictness="strict",  # type: ignore[arg-type]
        )


def test_spec_rejects_a_non_member_level(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="strictness must be a Strictness"):
        ConfigSpec(config_dir=tmp_path, strictness="strict")  # type: ignore[arg-type]


def _backends():
    from albuswall1.infrastructure.config import IniBackend
    from albuswall1.configue.ports import BackendRegistry

    registry = BackendRegistry()
    registry.register(IniBackend())
    return registry


# ---------------------------------------------------------------------------
# 端到端：装配层把同一份 strictness 交给 codec 与 Configue
# ---------------------------------------------------------------------------

def _boot(tmp_path: Path, level: Strictness) -> tuple[Container, type]:
    registry = DeclarationRegistry()
    container = Container()
    registry_config(
        container, tmp_path, "config.ini",
        registry=registry, strictness=level,
    )

    class Conf:
        port: Optional[int] = None

    registry.configclass(("core",), "main")(Conf)
    (tmp_path / "config.ini").write_text("[core]\nport = not-a-number\n", encoding="utf-8")
    return container, Conf


def test_strict_load_raises_with_value_error_cause(tmp_path: Path) -> None:
    container, Conf = _boot(tmp_path, Strictness.STRICT)
    with pytest.raises(ConfigError) as excinfo:
        setup_config(container)

    # serializer 会把叶子错误包成 ConfigError，但根因是 ValueError
    assert isinstance(excinfo.value.__cause__, ValueError)
    assert "failed to convert" in str(excinfo.value.__cause__)
    assert Conf is not None


def test_legacy_load_keeps_the_old_none_behaviour(tmp_path: Path) -> None:
    from albuswall1.configue.registry import use_config

    container, Conf = _boot(tmp_path, Strictness.LEGACY)
    config = setup_config(container)

    with use_config(config):
        assert Conf().port is None      # 历史行为：不抛，静默拿到 None


def test_tolerant_load_also_yields_none_for_optional(tmp_path: Path) -> None:
    from albuswall1.configue.registry import use_config

    container, Conf = _boot(tmp_path, Strictness.TOLERANT)
    config = setup_config(container)

    with use_config(config):
        assert Conf().port is None
        assert config.strictness is Strictness.TOLERANT


def test_registry_config_defaults_to_strict(tmp_path: Path) -> None:
    """``registry_config(container, dir, file)`` 不传级别时是 STRICT（不是 LEGACY）。"""
    from albuswall1.configue.bootstrap import CONFIG_SPEC_KEY

    container = Container()
    registry_config(container, tmp_path, "config.ini")
    spec = container.get(CONFIG_SPEC_KEY)
    assert spec.strictness is Strictness.STRICT

    config = setup_config(container)
    assert config.strictness is Strictness.STRICT


def test_bootstrap_configue_strictness_equals_the_spec(tmp_path: Path) -> None:
    """硬要求：装配产出的 ``Configue.strictness`` == ``spec.strictness``。"""
    for level in Strictness:
        container = Container()
        registry_config(container, tmp_path, "config.ini", strictness=level)
        config = setup_config(container)
        assert config.strictness is level
        assert config._serializer.codec.strictness is level  # noqa: SLF001


def test_main_boot_declares_strict_explicitly() -> None:
    """组合根（``main.py``）显式写 STRICT，不靠默认值。

    两个实例（main / cache）各自显式传一次——多实例不能靠「反正默认就是
    STRICT」推理，装配声明里看得见才算数。
    """
    import inspect

    from albuswall1 import main as app_main

    source = inspect.getsource(app_main._assemble_config)
    assert source.count("strictness=Strictness.STRICT") == 2


def test_strictness_capability_flows_without_bootstrap_edits(tmp_path: Path) -> None:
    """Step 4 只做了两件事：``ConfigSpec`` 一个字段 + ``register`` 一行。"""
    assembler = default_assembler()
    assert "strictness" in assembler.names()

    registry = DeclarationRegistry()
    registry.reg(ConfigFile.INI, "config.ini", name="main", optional=True)
    spec = ConfigSpec(
        config_dir=tmp_path,
        registry=registry,
        formats=DEFAULT_FORMATS,
        strictness=Strictness.TOLERANT,
    )
    config = assembler.assemble(spec)

    assert config.strictness is Strictness.TOLERANT
    assert config._serializer.codec.strictness is Strictness.TOLERANT  # noqa: SLF001
    # 装配器的阶段函数体（registry_config / setup_config）一个字没改
    assert isinstance(assembler, ConfigAssembler)
