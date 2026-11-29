#
"""``Serializer`` 的默认实现：typed 树 ⇄ 结构树。

两条规则来自旧的 ``configue/serialization.py``（``to_ini`` / ``to_json_native``
的「什么该写成什么」），只是从「单值」上升到「一棵树」，并补上反方向的类型
推断——旧管道里那一步散在 ``Resolver`` 里（用 ``_convert`` 逐叶子转换）。

``deserialize``（结构树 → typed 树）
    1. ``deepcopy(defaults)``——**必须**是深拷贝：合并会把 override 的子对象
       直接塞进结果里，浅拷贝会让调用方的默认值跟着变（R2）；
    2. 与 ``str_tree`` 深度合并（override 胜）；
    3. 逐叶子推断类型：``schema`` 命中 > ``defaults`` 同路径值的类型 >
       codec 原生非 ``str`` 透传 > 保持原样。

``serialize``（typed 树 → 可渲染树）
    叶子降成 codec 能落盘的形态，``DELETE`` 原样透传（它表示「删掉这个键」，
    不是「写一个空值」）。没有 ``schema`` 时**不猜** ``bool`` / ``None`` /
    容器的形态：它们在 INI 里既能写成 ``true`` 又能写成 ``True``，写错了下次
    启动就是「悄悄变了个类型」，宁可让调用方把 schema 传进来。

``native`` 开关
    两个 codec 的落盘形态不一样：INI 只认 ``str``，JSON 认原生类型。所以形态
    转换必须知道目标，构造函数里的 ``native`` 就是这件事：

    * ``DefaultSerializer(codec)`` → 文本叶子（INI）；
    * ``DefaultSerializer(codec, native=True)`` → ``bool`` / ``None`` / 数字 /
      容器原样保留（JSON）。

    两条路径共用同一套递归与错误处理，差别只在最后那一步标量转换。

依赖注入
========

``codec``（``ports.ValueCodec``）是**构造参数**：本模块只按协议调用
``to_typed`` / ``coerce_native`` / ``to_text``，不 import 任何具体转换实现
（``configue.coercion`` 只是装配层选的那个默认实现）。测试 / 其它场景可以
注入自己的 codec，序列化器行为随之改变，无需改动本文件。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from .errors import ConfigError

if TYPE_CHECKING:  # 只做注解：codec 是注入进来的
    from .ports import ValueCodec

__all__ = ["DefaultSerializer"]


#: JSON 里可以原样落盘的标量（``native`` 模式的透传白名单）
_JSON_SCALARS = (bool, int, float, str)

#: 叶子容器：没有 schema 时推断不出元素类型，写出去就丢了
_CONTAINERS = (list, tuple, set, frozenset, dict)


class DefaultSerializer:
    """默认的类型 ⇄ 形态转换器（见模块 docstring）。

    ``codec`` 必须由调用方注入（协议 ``ports.ValueCodec``）：本类不选实现、
    不读全局表。装配点见 ``configue.bootstrap.registry_config()``。
    """

    __slots__ = ("_codec", "_native")

    def __init__(self, codec: "ValueCodec", *, native: bool = False) -> None:
        if codec is None:
            raise ValueError(
                "DefaultSerializer requires an injected ValueCodec "
                "(e.g. `DefaultSerializer(IniValueCodec())`); it does not "
                "pick a conversion implementation on its own"
            )
        #: 注入的类型转换实现（``ports.ValueCodec``）
        self._codec = codec
        #: True → 叶子保留 JSON 原生类型；False → 叶子降成文本
        self._native = bool(native)

    @property
    def codec(self) -> "ValueCodec":
        """被注入的类型转换实现（只读访问，便于内省 / 测试）。"""
        return self._codec

    @property
    def native(self) -> bool:
        """叶子是否保留 JSON 原生类型。"""
        return self._native

    def __repr__(self) -> str:
        return (
            f"DefaultSerializer(codec={self._codec!r}, native={self._native})"
        )

    # ------------------------------------------------------------------
    # 读：结构树 → typed 树
    # ------------------------------------------------------------------

    def deserialize(
            self,
            str_tree: Mapping[str, Any],
            *,
            schema: Mapping[tuple[str, ...], type] | None = None,
            defaults: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """合并默认值 + 逐叶子推断，返回**全新**的 typed 树。

        R2：``defaults`` 只读——合并前先深拷贝。
        R3：``defaults=None`` 与 ``{}`` 等价。
        """
        base = deepcopy(dict(defaults)) if defaults else {}
        merged = _merge(base, str_tree or {})
        return _coerce_tree(
            merged, schema, defaults or {}, (), self._codec,
        )

    # ------------------------------------------------------------------
    # 写：typed 树 → codec 可渲染树
    # ------------------------------------------------------------------

    def serialize(
            self,
            typed_tree: Mapping[str, Any],
            *,
            schema: Mapping[tuple[str, ...], type] | None = None,
    ) -> dict[str, Any]:
        """typed 树 → 编辑树（``DELETE`` 透传）。"""
        return _render_tree(
            typed_tree or {}, schema, (), self._native, self._codec,
        )


# ---------------------------------------------------------------------------
# 结构树合并
# ---------------------------------------------------------------------------

def _merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """深度合并，override 胜；结果里的每个 dict 都是新的。

    与 ``configue.utils.deep_merge.deep_merge_dicts`` 的区别只有一个：override
    的子树会**再拷一份**。那个函数把 override 的对象直接挂进结果，于是
    「用默认值树和本次读取树造出新树」之后，新树的一部分仍然和输入共享——
    下游一次就地修改就会把调用方缓存的那棵树改掉（R1）。
    """
    out: dict[str, Any] = dict(base)
    for key, value in override.items():
        current = out.get(key)
        if isinstance(value, Mapping) and isinstance(current, dict):
            out[key] = _merge(current, value)
        else:
            out[key] = _copy_value(value)
    return out


def _copy_value(value: Any) -> Any:
    """拷贝一个叶子 / 子树，但**保留 DELETE 哨兵的身份**。

    ``deepcopy(object())`` 会产生一个新对象，``value is DELETE`` 就没有意义
    了；合并树里出现删除标记时只能原样传下去。
    """
    if is_delete(value):
        return value
    if isinstance(value, Mapping):
        return {k: _copy_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_copy_value(v) for v in value)
    return value


def is_delete(value: Any) -> bool:
    """识别 ``DELETE`` 哨兵。

    契约（``ports.DeleteType``）：它是一个 **falsy 单例**，既不是 ``None``、
    标量、路径，也不是任何容器。这里按形态识别而不是 ``value is DELETE``，
    是为了让纯数据路径（拷贝 / 合并）不必依赖哨兵的导入位置——导入顺序不同
    的模块之间也能互相传删除标记。
    """
    if value is None or isinstance(value, (*_JSON_SCALARS, bytes, Path, Mapping, _CONTAINERS)):
        return False
    return not bool(value)


# ---------------------------------------------------------------------------
# 读路径
# ---------------------------------------------------------------------------

def _coerce_tree(
        tree: Mapping[str, Any],
        schema: Mapping[tuple[str, ...], type] | None,
        defaults: Mapping[str, Any],
        path: tuple[str, ...],
        codec: "ValueCodec",
) -> dict[str, Any]:
    """逐叶子转换；容器递归（每一层都造新 dict）。"""
    out: dict[str, Any] = {}
    for key, value in tree.items():
        name = str(key)
        here = (*path, name)
        if isinstance(value, Mapping):
            nested = defaults.get(key) if isinstance(defaults, Mapping) else None
            out[key] = _coerce_tree(
                value,
                schema,
                nested if isinstance(nested, Mapping) else {},
                here,
                codec,
            )
            continue
        out[key] = _coerce_leaf(
            value, _leaf_type(here, schema, defaults, key), codec,
        )
    return out


def _leaf_type(
        path: tuple[str, ...],
        schema: Mapping[tuple[str, ...], type] | None,
        defaults: Mapping[str, Any],
        key: Any,
) -> type | None:
    """推断一个叶子的声明类型：schema 优先，其次默认值同路径值的类型。"""
    if schema:
        declared = _schema_lookup(schema, path)
        if declared is not None and declared is not Any:
            return declared
    if isinstance(defaults, Mapping) and key in defaults:
        default = defaults[key]
        if default is not None and not is_delete(default) \
                and not isinstance(default, _CONTAINERS):
            return type(default)
    return None


def _schema_lookup(
        schema: Mapping[Any, type],
        path: tuple[str, ...],
) -> type | None:
    """``schema`` 查表：先试 ``(section, key, ...)`` 元组，再试点号拼的 ``str``。"""
    declared = schema.get(path)
    if declared is not None:
        return declared
    return schema.get(".".join(path))


def _coerce_leaf(value: Any, declared: type | None, codec: "ValueCodec") -> Any:
    """按声明类型收敛一个叶子；无声明则「原生非 ``str`` 透传 > 保持原样」。"""
    if value is None or is_delete(value):
        return value
    if declared is None:
        # codec 原生非 str 透传（JSON 的 true / 1 / null 已经是 typed 值），
        # 其余保持原样——推断不出类型时不做有损转换。
        return value
    if not isinstance(value, str):
        # 已经是目标类型 → 透传（避免 int → str → int 的来回折腾）
        if _isinstance_of(value, declared):
            return value
        try:
            return codec.coerce_native(value, declared)
        except Exception:  # noqa: BLE001  转换不了就保持原样，让下游自己报
            return value
    try:
        return codec.to_typed(value, declared)
    except Exception as exc:  # noqa: BLE001  统一成配置层错误，带上叶子位置
        raise ConfigError(
            f"failed to convert {value!r} to {declared!r}: {exc}"
        ) from exc


def _isinstance_of(value: Any, declared: Any) -> bool:
    """``isinstance`` 的宽容版：``declared`` 可能是 ``Optional[int]`` 这类拼装类型。"""
    if declared is bool:
        return isinstance(value, bool)
    if declared is int:
        return isinstance(value, int) and not isinstance(value, bool)
    try:
        return isinstance(value, declared)
    except TypeError:
        return type(value) is declared


# ---------------------------------------------------------------------------
# 写路径
# ---------------------------------------------------------------------------

def _render_tree(
        tree: Mapping[str, Any],
        schema: Mapping[tuple[str, ...], type] | None,
        path: tuple[str, ...],
        native: bool,
        codec: "ValueCodec",
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in tree.items():
        name = str(key)
        here = (*path, name)
        if is_delete(value):
            out[key] = value
            continue
        if isinstance(value, Mapping):
            out[key] = _render_tree(value, schema, here, native, codec)
            continue
        declared = _schema_lookup(schema, here) if schema else None
        out[key] = _render_leaf(value, declared, native, codec)
    return out


def _render_leaf(
        value: Any,
        declared: type | None,
        native: bool,
        codec: "ValueCodec",
) -> Any:
    """typed 叶子 → codec 落盘形态（文本 or JSON 原生）。"""
    if isinstance(value, str) and declared is None:
        return value

    if declared is None:
        # 没有类型信息时不猜形态：bool / None / 容器在两种 codec 里长得完全
        # 不同（true vs True vs ""）；猜错就是「下次启动类型悄悄变了」。
        if value is None or isinstance(value, bool):
            raise ConfigError(
                "cannot serialize "
                f"{value!r} without a schema entry: pass schema so bool/None "
                "get a defined form"
            )
        if isinstance(value, _CONTAINERS):
            raise ConfigError(
                f"cannot serialize a {type(value).__name__} without a schema "
                "entry: element types would be lost"
            )

    if native:
        return _to_native(value, declared, codec)
    return _to_text(value, declared, codec)


def _to_text(value: Any, declared: type | None, codec: "ValueCodec") -> str:
    """typed → INI 文本（与 ``ValueCodec.to_typed`` 对称）。"""
    if value is None:
        return ""
    return codec.to_text(value, declared)


def _to_native(
        value: Any,
        declared: type | None,
        codec: "ValueCodec",
) -> Any:
    """typed → JSON 原生结构（``None`` 是 ``null``，不是空串）。"""
    if value is None:
        return None
    if isinstance(value, _JSON_SCALARS):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return _to_native(value.value, None, codec)
    to_ini = getattr(value, "to_ini", None)
    if callable(to_ini):
        return str(to_ini())
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else list(value)
        args = get_args(declared) if declared is not None else ()
        item_type = args[0] if args else None
        return [_to_native(item, item_type, codec) for item in items]
    if isinstance(value, Mapping):
        args = get_args(declared) if declared is not None else ()
        value_type = args[1] if len(args) == 2 else None
        return {
            str(k): _to_native(v, value_type, codec)
            for k, v in value.items()
        }
    if declared is not None:
        return _to_text(value, declared, codec)
    raise ConfigError(
        f"cannot serialize {type(value).__name__} ({value!r}) to JSON; "
        "register a custom serializer or implement to_ini()"
    )
