#
"""``ports.ValueCodec`` 的默认实现（薄壳）：把四个方向委派给 ``primitives``。

这一层只做三件事：持有容错策略（``strictness``）、按协议签名收口参数、
把「按次覆盖」解析成实际级别。转换语义一律不在这里。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable

from .containers import _convert_dict_item
from .primitives import _convert, _deconvert
from .scalars import _as_dict
from ..strictness import DEFAULT_STRICTNESS, Strictness

__all__ = ["IniValueCodec"]


def _level(
        strictness: Strictness | None,
        codec: "IniValueCodec",
) -> Strictness:
    """按次覆盖优先，否则用 codec 实例的策略。"""
    return codec.strictness if strictness is None else strictness

class IniValueCodec:
    """``ports.ValueCodec`` 的默认实现（文本 ⇄ typed 值）。

    ``INI`` 的落盘形态是文本，所以 ``to_text`` 一律产出 ``str``；
    ``coerce_native`` 负责 JSON 那侧的原生值（``true`` / ``1`` / 列表）。
    实现是**无状态**的：``converters`` / ``serializers`` 这些「外部注册表」
    由调用方按次传入，本类不持有任何全局表。

    唯一持有的状态是**容错策略**（``strictness``，见 :mod:`.strictness`）：
    它是「读方向失败怎么办」的单一决策点。``to_typed`` / ``coerce_native``
    还允许**按次覆盖**（不给就用实例策略），便于单点排错与测试；写方向
    （``to_text``）不接受该参数——它不该有容错档位（C5）。
    """

    #: 注册表键（与后端同名，便于排查「哪个 codec 在处理这个值」）
    name = "ini"

    __slots__ = ("_strictness",)

    def __init__(self, *, strictness: Strictness = DEFAULT_STRICTNESS) -> None:
        if not isinstance(strictness, Strictness):
            raise ValueError(
                f"IniValueCodec: strictness must be a Strictness member, "
                f"got {strictness!r} ({type(strictness).__name__})"
            )
        self._strictness = strictness

    @property
    def strictness(self) -> Strictness:
        """读方向的容错级别（装配层按 ``ConfigSpec.strictness`` 选定）。"""
        return self._strictness

    def __repr__(self) -> str:
        return f"IniValueCodec(strictness={self._strictness.value})"

    def to_typed(
            self,
            raw: str,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            strictness: Strictness | None = None,
    ) -> Any:
        """文本 → 声明类型的值。"""
        return _convert(
            raw, declared, _as_dict(converters), _level(strictness, self),
        )

    def coerce_native(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            strictness: Strictness | None = None,
    ) -> Any:
        """原生值（JSON 已解析）→ 声明类型的值。"""
        return _convert_dict_item(
            value, declared, _as_dict(converters), _level(strictness, self),
        )

    def to_text(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            serializers: Mapping[Any, Callable[[Any], str]] | None = None,
    ) -> str:
        """typed 值 → 文本（与 :meth:`to_typed` 对称）。"""
        return _deconvert(
            value, declared, _as_dict(converters), _as_dict(serializers),
        )
