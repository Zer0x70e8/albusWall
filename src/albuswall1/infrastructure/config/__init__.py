#
"""新配置管道的基础设施层：codec（``ini`` / ``json_``）+ 文本落盘（``textstore``）。

这一层只认**文本与结构树**，不认类型语义（那是 ``configue.serializer`` 的
事）；也因此它不知道「schema」「默认值」这些概念，可以脱离整个应用单独测。

装配点
    :func:`register_config_backends` 把内置 codec 注册到一张表里，幂等、可
    清空、可注入。旧 ``configue/backends`` 的全局注册表**不碰**——并存期两套
    codec 各走各的，旧调用方不会因为新管道上线而看到别的后端。

分层
    本包**不 import** ``configue``。代价是注册表的「默认实例」只能是一个协议
    兼容的最小实现：真正的类型 ``configue.ports.BackendRegistry`` 在**上层**，
    装配点（``infrastructure/bootstrap.py`` 之类，两侧都能看见的地方）想用就
    注入。两边的契约是结构化的：``register`` / ``get`` / ``clear`` / ``names``。

    **本最小实现**没有配置器后端层（``configue.ports`` 未随包分发），所以
    类型标注处只留一个同契约的本地 ``Protocol`` 占位，运行期零依赖。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import ini as ini
from . import json_ as json_
from . import resolve as resolve
from . import textstore as textstore
from .ini import IniBackend, parse_text as parse_ini_text, render_text as render_ini_text
from .json_ import JsonBackend, parse_text as parse_json_text, render_text as render_json_text
from .resolve import (
    AmbiguousConfigFile,
    ConfigFileNotFound,
    ConfigResolutionError,
    resolve_candidates,
)
from .textstore import (
    ConfigDocumentError,
    ConfigEncodingError,
    Document,
    StaleDocumentError,
    TextFileStore,
    fingerprint_of,
    read_document,
    write_document,
)

if TYPE_CHECKING:  # 仅类型检查：运行期**不** import 上层（分层约束）
    from typing import Protocol

    class BackendRegistry(Protocol):
        """``configue.ports.BackendRegistry`` 的类型占位。

        四个方法与合同名同义（``register`` / ``get`` / ``clear`` / ``names``）；
        本最小实现没有配置器后端层，所以这里只按契约声明一次。
        """

        def register(self, backend: Any) -> None: ...

        def get(self, name: str) -> Any: ...

        def clear(self) -> None: ...

        def names(self) -> tuple[str, ...]: ...

__all__ = [
    "AmbiguousConfigFile",
    "ConfigDocumentError",
    "ConfigEncodingError",
    "ConfigFileNotFound",
    "ConfigResolutionError",
    "Document",
    "IniBackend",
    "JsonBackend",
    "StaleDocumentError",
    "TextFileStore",
    "clear_config_backends",
    "default_config_backends",
    "fingerprint_of",
    "ini",
    "json_",
    "parse_ini_text",
    "parse_json_text",
    "read_document",
    "register_config_backends",
    "render_ini_text",
    "render_json_text",
    "resolve",
    "resolve_candidates",
    "textstore",
    "write_document",
]


class _FallbackRegistry:
    """``ports.BackendRegistry`` 的**协议兼容**最小实现。

    只在本层拿不到注入时兜底用（见模块 docstring 的「分层」一段）。四个方法
    与契约同名同义：``register``（同名覆盖）/ ``get`` / ``clear`` / ``names``。
    """

    __slots__ = ("_backends",)

    def __init__(self) -> None:
        self._backends: dict[str, Any] = {}

    def register(self, backend: Any) -> None:
        name = getattr(backend, "name", None)
        if not isinstance(name, str) or not name:
            raise ValueError(
                f"backend must expose a non-empty str 'name', got {name!r} "
                f"({type(backend).__name__})"
            )
        self._backends[name] = backend

    def get(self, name: str) -> Any:
        try:
            return self._backends[name]
        except KeyError:
            raise KeyError(
                f"no parser backend registered as {name!r}; "
                f"registered: {sorted(self._backends)}"
            ) from None

    def clear(self) -> None:
        self._backends.clear()

    def names(self) -> tuple[str, ...]:
        return tuple(self._backends)

    def __contains__(self, name: object) -> bool:
        return name in self._backends

    def __len__(self) -> int:
        return len(self._backends)

    def __repr__(self) -> str:
        return f"_FallbackRegistry({', '.join(self._backends) or 'empty'})"


#: 模块级默认注册表（惰性创建；``clear_config_backends`` 只清内容不换对象，
#: 这样别处如果已经拿到了引用，清空之后仍然有效）
_DEFAULT: BackendRegistry | _FallbackRegistry | None = None


def default_config_backends() -> BackendRegistry | _FallbackRegistry:
    """取模块级默认注册表（不存在就建一个空的）。"""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = _FallbackRegistry()
    # 注意别写成 ``assert _DEFAULT``：空注册表 ``len() == 0`` 会被判为假，
    # 于是「刚建好、还没 register」这一唯一合法的空状态反而会炸。
    assert _DEFAULT is not None
    return _DEFAULT


def register_config_backends(
        *,
        registry: BackendRegistry | None = None,
) -> BackendRegistry:
    """注册内置 codec（``ini`` / ``json``），返回注册表。

    * **幂等**：重复调用只会用「新的后端实例」覆盖同名项，``names()`` 不变；
    * **可清空**：``registry.clear()`` / :func:`clear_config_backends`；
    * **可注入**：传 ``registry=...`` 就用它，不碰模块级默认实例——测试与
      「另一个容器」互不干扰。

    返回的就是入参（或默认实例）本身，方便装配点接着往里加自定义 codec。
    """
    target = registry if registry is not None else default_config_backends()
    target.register(IniBackend())
    target.register(JsonBackend())
    return target  # type: ignore[return-value]


def clear_config_backends() -> None:
    """清空模块级默认注册表（不动对象本身，已有引用继续有效）。"""
    if _DEFAULT is not None:
        _DEFAULT.clear()
