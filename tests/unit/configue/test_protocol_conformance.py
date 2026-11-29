#
"""协议结构匹配：codec / 序列化器 / 注册表 / ``DELETE`` 哨兵。

不是「实现继承自哪个基类」，而是**结构**：``isinstance(x, Proto)`` 用
``runtime_checkable`` 协议，签名用 ``inspect.signature`` 断言——两侧（
``configue.ports`` 与 ``infrastructure``）只共享形状，不共享 import。
"""

from __future__ import annotations

import copy
import inspect
import pickle

import pytest

from albuswall.configue.ports import (
    DELETE,
    BackendRegistry,
    DeleteType,
    ParserBackend,
    Serializer,
)
from albuswall.configue.serializer import DefaultSerializer
from albuswall.infrastructure.config import IniBackend, JsonBackend


# ==================== 后端 ====================

def test_ini_backend_matches_parser_protocol():
    assert isinstance(IniBackend(), ParserBackend)


def test_json_backend_matches_parser_protocol():
    assert isinstance(JsonBackend(), ParserBackend)


def test_serializer_matches_serializer_protocol():
    assert isinstance(DefaultSerializer(), Serializer)


def test_backends_expose_registry_names():
    assert IniBackend().name == "ini"
    assert JsonBackend().name == "json"


# ==================== 签名 ====================

def _params(func) -> list[str]:
    return list(inspect.signature(func).parameters)


def test_parser_backend_method_signatures():
    assert _params(IniBackend.parse_text) == ["self", "text"]
    assert _params(JsonBackend.parse_text) == ["self", "text"]
    assert _params(IniBackend.resolve) == ["self", "base"]
    assert _params(JsonBackend.resolve) == ["self", "base"]

    for backend in (IniBackend(), JsonBackend()):
        sig = inspect.signature(backend.render_text)
        assert list(sig.parameters)[0] == "tree"
        # tree 是唯一必需参数；额外参数（INI 的 original）必须可选
        required = [
            name
            for name, param in sig.parameters.items()
            if param.default is inspect.Parameter.empty
        ]
        assert required == ["tree"]


def test_serializer_method_signatures():
    deser = inspect.signature(DefaultSerializer.deserialize).parameters
    assert list(deser) == ["self", "str_tree", "schema", "defaults"]
    assert deser["schema"].kind is inspect.Parameter.KEYWORD_ONLY
    assert deser["defaults"].kind is inspect.Parameter.KEYWORD_ONLY
    assert deser["schema"].default is None
    assert deser["defaults"].default is None

    ser = inspect.signature(DefaultSerializer.serialize).parameters
    assert list(ser) == ["self", "typed_tree", "schema"]
    assert ser["schema"].kind is inspect.Parameter.KEYWORD_ONLY
    assert ser["schema"].default is None


# ==================== DELETE 哨兵 ====================

def test_delete_is_falsy_singleton():
    assert not DELETE
    assert bool(DELETE) is False
    assert repr(DELETE) == "DELETE"


def test_delete_stays_a_singleton_through_copy_and_pickle():
    assert DeleteType() is DELETE
    assert copy.deepcopy(DELETE) is DELETE
    assert pickle.loads(pickle.dumps(DELETE)) is DELETE


def test_delete_is_not_mistaken_for_an_empty_value():
    """``key =``（空值）与「删掉这个键」必须是两回事。"""
    assert DELETE != ""
    assert "" != DELETE
    assert str(DELETE) != ""


# ==================== BackendRegistry ====================

class _FakeBackend:
    def __init__(self, name: str) -> None:
        self.name = name

    def parse_text(self, text):
        return {}

    def render_text(self, tree):
        return ""

    def resolve(self, base):
        return base


def test_registry_register_is_idempotent():
    registry = BackendRegistry()
    registry.register(_FakeBackend("ini"))
    registry.register(_FakeBackend("ini"))

    assert registry.names() == ("ini",)
    assert len(registry) == 1
    assert "ini" in registry


def test_registry_replace_overwrites_same_name():
    registry = BackendRegistry()
    first = _FakeBackend("ini")
    second = _FakeBackend("ini")
    registry.register(first)
    registry.register(second)

    assert registry.get("ini") is second


def test_registry_clear_and_names():
    registry = BackendRegistry()
    registry.register(_FakeBackend("ini"))
    registry.register(_FakeBackend("json"))

    assert registry.names() == ("ini", "json")

    registry.clear()

    assert registry.names() == ()
    assert len(registry) == 0


def test_registry_get_unknown_raises_key_error():
    registry = BackendRegistry()
    with pytest.raises(KeyError) as excinfo:
        registry.get("nope")
    assert "nope" in str(excinfo.value)


def test_registry_rejects_backend_without_name():
    registry = BackendRegistry()
    with pytest.raises(ValueError):
        registry.register(_FakeBackend(""))


# ==================== 装配 ====================

def test_register_config_backends_is_idempotent_and_injectable():
    from albuswall.infrastructure.config import register_config_backends

    registry = BackendRegistry()
    first = register_config_backends(registry=registry)
    second = register_config_backends(registry=registry)

    assert first is registry
    assert second is registry
    assert registry.names() == ("ini", "json")
    assert isinstance(registry.get("ini"), IniBackend)
    assert isinstance(registry.get("json"), JsonBackend)


def test_register_config_backends_does_not_touch_the_old_registry():
    from albuswall.configue.backends import registered_backends
    from albuswall.infrastructure.config import register_config_backends

    before = dict(registered_backends())
    register_config_backends(registry=BackendRegistry())
    after = dict(registered_backends())

    assert before.keys() == after.keys()
    for key, backend in before.items():
        assert after[key] is backend
