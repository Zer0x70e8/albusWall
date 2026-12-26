#
"""选项注册表：多个工厂选项，按配置选一个，作为容器里那一项的替换目标。

要解决的问题
============

插件想换掉主循环（或任何「容器里那一个」），只能 ``container.register(...)``
直接改容器。容器是 **last-wins**（后注册覆盖先注册），于是：

* **没有仲裁**：两个插件都注册 ``main_loop``，谁后 setup 谁赢，与用户配置无关；
* **没有记录**：宿主事后无法回答「现在用的到底是哪一个实现」；
* **不能按配置选**：用户想留 headless 又不想卸掉界面插件，没有办法表达。

本模块给的不是「又一个容器」，是**容器之上的一层选择**：

====================  ==========================================================
容器                   拿到**一个**工厂；后注册的把先注册的挤掉
本注册表               拿到**一组**选项，按配置选其中一个；再交给容器
====================  ==========================================================

所以插件只 **登记选项**（:meth:`OptionRegistry.register`，带上来源 ``source``，
回滚和排障都靠它），宿主按配置 **选一个**（:meth:`OptionRegistry.resolve`），
再把选中的东西放进容器对应的键——「谁碰容器」这件事因此只发生在宿主一侧。

契约
====

* **key**：容器里那一项的键名（``"main_loop"`` / ``"config"`` / …）。本模块不
  假设容器是什么类型，也不 import ``albuswall.core``：工厂收到的容器是调用方
  透传进来的对象，原样交给选项工厂。
* **默认选项**（``define(..., default=...)``）：配置没说要选谁、或者要的那个
  没被登记时，用它兜底。**默认选项必须是某个总能提供它的主体登记的**（例如
  core 登记 headless 主循环），否则 :meth:`resolve` 抛 :class:`OptionError`。
* **选择器**（``define(..., select=...)``）：``select(container) -> str | None``，
  返回想要的那个**选项名**；``None`` / 空串 = 没有意见 → 用默认选项。选择器是
  **读时求值**的：同一个 key 可以被反复问，答案随配置变。
* **配置点名了一个没登记的选项**（插件被禁用、PySide6 没装、用户在配置里写错
  了名字）：**记一条 WARNING 并回落到默认选项**，不是崩溃。原因写在日志里：
  点了哪个名字、现在有哪几个、回落到了谁——「默认值不许掩盖错误」，但启动路径
  上也不能因为一个可选实现缺席就整机起不来。
* **显式覆盖**（:meth:`set_explicit`）：宿主直接给值，跳过选择器。它先于默认
  选项、也先于一切配置，但**不冻结**选项表——插件随后登记的候选照样合法，只是
  不会被选中。
* **resolve 之后冻结**：已经交给容器的那一份不能被悄悄换掉，所以再
  ``register`` 抛 :class:`OptionFrozenError`、``unregister`` 返回 ``False``。
  ``mark_started`` 之后连 ``set_explicit`` 也拒绝。

用法
====

.. code-block:: python

    from albuswall.utils.options import OptionRegistry

    registry = OptionRegistry()
    registry.define("main_loop", default="headless", select=read_choice)

    @registry.register("main_loop", "headless", source="core")
    def make_headless(container):
        return HeadlessMainLoop()

    @registry.register("main_loop", "qt", source="plugin:ui")
    def make_qt(container):
        return QtLoop()

    loop = registry.resolve("main_loop", container)   # 按配置选一个并构造
    container.set("main_loop", loop)                  # 宿主把它交给容器

``registry.resolved("main_loop")`` / ``registry.chosen("main_loop")`` 回答「现在
用的是哪个」，``registry.names("main_loop")`` 回答「有哪些候选」（配置项候选值
就是它）。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pprint import pformat
from typing import Any

__all__ = [
    "Option",
    "OptionRegistry",
    "OptionError",
    "OptionFrozenError",
    "UNSET",
    "UnknownOptionKeyError",
]

logger = logging.getLogger(__package__)

#: 工厂：永远收容器，返回「容器里那一项」的值。
Factory = Callable[[Any], Any]

#: 选择器：收容器，回答要选哪个**选项名**（``None`` / 空 = 没意见）。
Selector = Callable[[Any], "str | None"]

#: 「调用方没给这个值」的哨兵。判的是身份，不是相等：值可能是 ``None``。
#:
#: 两个用处，同一个对象：key 上的值与显式覆盖「还没有」（``_Key`` 内部），以及
#: ``register(key, name)`` **没给工厂**（那就是装饰器形态）。后一种情形会被上层
#: 转发（``CoreApplication.provide_option`` / ``PluginContext.provide_option``），
#: 所以它必须只有**一个**身份 —— 否则转发过去的就不是同一个哨兵了。
UNSET: Any = object()


# ===========================================================================
# 异常
# ===========================================================================

class OptionError(RuntimeError):
    """选项注册表操作错误基类。"""


class UnknownOptionKeyError(OptionError, KeyError):
    """用了一个没有 ``define`` 过的 key。

    同时是 ``KeyError``（键就是这个 key），方便调用方按 dict 语义处理。
    """


class OptionFrozenError(OptionError):
    """该 key 已经 resolve / started，不能再改。"""


# ===========================================================================
# 一条选项
# ===========================================================================

@dataclass(frozen=True)
class Option:
    """一个候选：名字 + 工厂 + 来源。

    ``source`` 是排障与回滚用的身份：``"core"`` / ``"host"`` /
    ``"plugin:<插件名>"``。:meth:`OptionRegistry.revoke_source` 按它撤回某个
    插件登记的全部选项（插件 setup 失败时宿主就是这么收拾残局的）。
    """

    name: str
    factory: Factory
    source: str = "host"


class _Key:
    """一个 key 的全部状态（对外不暴露；``OptionRegistry`` 只透出方法）。"""

    __slots__ = ("key", "default", "select", "options", "explicit", "value",
                 "chosen", "started")

    def __init__(self, key: str, default: str, select: Selector | None) -> None:
        self.key = key
        self.default = default
        self.select = select
        self.options: dict[str, Option] = {}
        self.explicit: Any = UNSET
        self.value: Any = UNSET
        self.chosen: str | None = None
        self.started = False

    @property
    def frozen(self) -> bool:
        """已经**构造过**一个值 —— 选项表不再接受改动。

        显式覆盖（``set_explicit``）不算冻结：它只是「宿主已经定了用哪个」，
        插件随后登记的候选照样合法，只是不会被选中（显式覆盖先于选择器）。
        """
        return self.value is not UNSET

    def __repr__(self) -> str:
        names = ", ".join(self.options) or "-"
        return f"<key {self.key!r} default={self.default!r} [{names}]>"


# ===========================================================================
# 注册表
# ===========================================================================

class OptionRegistry:
    """``key -> 多个选项`` 的登记处，按配置选一个出来。

    线程安全（``RLock``）：解析路径会和插件 / 后台线程撞上同一把锁，工厂在锁
    内调用与 :class:`~albuswall.core.container.Container` 的语义一致。
    """

    def __init__(self) -> None:
        self._keys: dict[str, _Key] = {}
        self._lock = threading.RLock()

    # ---------------- 内部 ----------------
    def _key_of(self, key: str) -> _Key:
        """取已定义的 key；没有就抛 :class:`UnknownOptionKeyError`。"""
        try:
            return self._keys[key]
        except KeyError:
            raise UnknownOptionKeyError(
                f"option key {key!r} is not defined; "
                f"the defined keys are {sorted(self._keys) or '[]'}"
            ) from None

    # ---------------- 宿主：定义 ----------------
    def define(
            self,
            key: str,
            *,
            default: str,
            select: Selector | None = None,
    ) -> None:
        """定义一个可替换项。

        Args:
            key: 容器里那一项的键名。
            default: 默认选项名 —— 配置没表态、或点名的选项不存在时用它兜底。
                它**不必**当场就登记好（宿主可以随后 ``register``），但
                :meth:`resolve` 那一刻必须存在，否则抛 :class:`OptionError`。
            select: 选择器，``select(container) -> 选项名 | None``。省略 = 永远
                用默认选项（只能靠 :meth:`set_explicit` 或 ``register`` 后显式
                指定来换）。

        Raises:
            OptionError: 这个 key 已经定义过。
        """
        with self._lock:
            if key in self._keys:
                raise OptionError(f"option key {key!r} is already defined")
            self._keys[key] = _Key(key, default, select)

    def register(
            self,
            key: str,
            name: str,
            factory: Any = UNSET,
            *,
            source: str = "host",
    ) -> Any:
        """登记（或覆盖）一个选项。**省略 ``factory`` 时返回装饰器。**

        两种写法，与 :meth:`~albuswall.core.container.Container.register` 同形：

        .. code-block:: python

            registry.register("main_loop", "qt", make_qt, source="plugin:ui")

            @registry.register("main_loop", "qt", source="plugin:ui")
            def make_qt(container) -> MainLoop:
                ...

        装饰器把原函数**原样返回**（名字还叫 :func:`make_qt`，:func:`repr` 与
        日志里也是它），所以工厂可以有名字、有 docstring —— 排障时看得见是谁。

        同名覆盖是 last-wins，和容器一样——但覆盖会被记一条日志，而且
        ``source`` 让「谁盖了谁」在排障时能一眼看出来。

        Raises:
            UnknownOptionKeyError: 没 ``define`` 过这个 key。
            OptionFrozenError: 该 key 已经 resolve / started。
        """
        if factory is UNSET:
            def decorator(fn: Factory) -> Factory:
                self.register(key, name, fn, source=source)
                return fn

            return decorator
        with self._lock:
            entry = self._key_of(key)
            if entry.started:
                raise OptionFrozenError(
                    f"option key {key!r} is already started; "
                    f"cannot register {name!r}")
            if entry.frozen:
                raise OptionFrozenError(
                    f"option key {key!r} is already resolved; "
                    f"cannot register {name!r}")
            previous = entry.options.get(name)
            if previous is not None:
                logger.debug(
                    "option %r of %r overridden: %s -> %s",
                    name, key, previous.source, source)
            entry.options[name] = Option(name, factory, source)
        return None

    def unregister(self, key: str, name: str) -> bool:
        """撤销一个选项，返回是否真的撤掉了。

        * 默认选项不可撤销（撤掉它，兜底就没了）；
        * 已经 resolve / started 的 key 不可撤销 —— 返回值是 ``False``，不抛错，
          因为这只会在「宿主已经用了它、插件才失败」的收尾路径上被调到；
        * 未登记的 name 同样返回 ``False``（幂等）。
        """
        with self._lock:
            entry = self._key_of(key)
            if entry.started or entry.frozen or name == entry.default:
                return False
            return entry.options.pop(name, None) is not None

    def revoke_source(self, source: str, *, key: str | None = None) -> int:
        """撤销某个来源登记的全部选项，返回撤掉了几个。

        回滚用：插件 setup 失败时，宿主把 ``source="plugin:<插件名>"`` 的那些
        选项一起撤掉，不需要插件自己记一份账。默认选项与已冻结的 key 照旧不撤
        （见 :meth:`unregister`）。

        Args:
            source: 来源标识，例如 ``"plugin:builtin_ui"``。
            key: 只撤这一个 key；``None`` = 所有 key。
        """
        with self._lock:
            targets = [self._keys[key]] if key is not None else list(
                self._keys.values())
            removed = 0
            for entry in targets:
                for name in [
                    name for name, option in entry.options.items()
                    if option.source == source
                ]:
                    if self.unregister(entry.key, name):
                        removed += 1
            if removed:
                logger.debug(
                    "revoked %d option(s) from source %r", removed, source)
            return removed

    # ---------------- 显式覆盖 ----------------
    def set_explicit(self, key: str, value: Any) -> None:
        """显式给值：跳过选择器，也跳过工厂，直接定死。

        可以在 :meth:`resolve` 之后调（会把已经构造出来的那个换掉），但不允许
        在 ``mark_started`` 之后调。

        Raises:
            UnknownOptionKeyError: 没 ``define`` 过这个 key。
            OptionFrozenError: 该 key 已经 started。
        """
        with self._lock:
            entry = self._key_of(key)
            if entry.started:
                raise OptionFrozenError(
                    f"option key {key!r} is already started; "
                    f"cannot set an explicit value")
            entry.explicit = value
            entry.value = UNSET
            entry.chosen = None

    # ---------------- 选择 ----------------
    def choose(self, key: str, container: Any) -> str:
        """只回答「会选哪个选项名」，不构造、不缓存。

        显式覆盖存在时**没有**选项名可答（那是宿主直接给的值），抛
        :class:`OptionError`——想问「现在用的是谁」用 :meth:`chosen`。

        Raises:
            UnknownOptionKeyError: 没 ``define`` 过这个 key。
            OptionError: 没有可用的选项，或该 key 已被显式覆盖。
        """
        with self._lock:
            entry = self._key_of(key)
            if entry.explicit is not UNSET:
                raise OptionError(
                    f"option key {key!r} has an explicit value; "
                    f"no option is chosen from the registry")
            return self._choose(entry, container)

    def _choose(self, entry: _Key, container: Any) -> str:
        """选择器 → 候选表 → 默认选项，逐级回落到一个真的登记过的名字。"""
        wanted = self._wanted(entry, container)
        if wanted is not None:
            if wanted in entry.options:
                entry.chosen = wanted
                return wanted
            logger.warning(
                "option %r of %r is not registered (available: %s); "
                "falling back to %r",
                wanted, entry.key, ", ".join(entry.options) or "-",
                entry.default,
            )
        if entry.default not in entry.options:
            raise OptionError(
                f"option key {entry.key!r}: no option to fall back to; "
                f"the default option {entry.default!r} is not registered "
                f"(registered: {', '.join(entry.options) or '-'})")
        entry.chosen = entry.default
        return entry.default

    @staticmethod
    def _wanted(entry: _Key, container: Any) -> str | None:
        """问一次选择器，把答案归一成「选项名或 None」（空白 = 没意见）。"""
        if entry.select is None:
            return None
        wanted = entry.select(container)
        if wanted is None:
            return None
        text = str(wanted).strip()
        return text or None

    def resolve(self, key: str, container: Any) -> Any:
        """选一个选项并构造出来（同一个 key 只构造一次）。

        顺序：显式覆盖 → 已构造的那一个 → 按配置选。

        Raises:
            UnknownOptionKeyError: 没 ``define`` 过这个 key。
            OptionError: 没有任何可用的选项（默认选项也没人登记）。
        """
        with self._lock:
            entry = self._key_of(key)
            if entry.explicit is not UNSET:
                return entry.explicit
            if entry.value is not UNSET:
                return entry.value
            name = self._choose(entry, container)
            option = entry.options[name]
            logger.debug(
                "option key %r resolved to %r (%s)",
                key, name, option.source)
            value = option.factory(container)
            entry.value = value
            return value

    # ---------------- 状态 ----------------
    def resolved(self, key: str) -> Any:
        """已经构造出来的值（或显式给的值）；没有就返回 ``None``。"""
        with self._lock:
            entry = self._key_of(key)
            if entry.explicit is not UNSET:
                return entry.explicit
            return None if entry.value is UNSET else entry.value

    def chosen(self, key: str) -> str | None:
        """上一次选中的选项名；显式覆盖或还没选过 → ``None``。"""
        with self._lock:
            return self._key_of(key).chosen

    def names(self, key: str) -> tuple[str, ...]:
        """已登记的选项名（按登记顺序）。配置项的候选值就是它。"""
        with self._lock:
            return tuple(self._key_of(key).options)

    def default_of(self, key: str) -> str:
        """该 key 的默认选项名。"""
        with self._lock:
            return self._key_of(key).default

    def mark_started(self, key: str) -> None:
        """冻结整个生命周期（run 阶段不可替换）。"""
        with self._lock:
            self._key_of(key).started = True

    def started(self, key: str) -> bool:
        """是否已经 ``mark_started``。"""
        with self._lock:
            return self._key_of(key).started

    def is_defined(self, key: object) -> bool:
        """这个 key 是否被 ``define`` 过（不抛错的那一问）。"""
        with self._lock:
            return key in self._keys

    # ---------------- dict 形状 ----------------
    def keys(self) -> list[str]:
        with self._lock:
            return list(self._keys)

    def __contains__(self, key: object) -> bool:
        return self.is_defined(key)

    def __iter__(self) -> Iterator[str]:
        with self._lock:
            return iter(list(self._keys))

    def __len__(self) -> int:
        with self._lock:
            return len(self._keys)

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()

    # ---------------- 调试 ----------------
    def __repr__(self) -> str:
        with self._lock:
            parts = ", ".join(
                f"{key}:{'|'.join(entry.options) or '-'}"
                for key, entry in self._keys.items())
        return f"<OptionRegistry [{parts}]>"

    def __str__(self) -> str:
        """详细视图：每个 key 的默认选项、候选（含来源）与当前选中的是谁。"""
        with self._lock:
            view = {
                key: {
                    "default": entry.default,
                    "select": (
                        None if entry.select is None
                        else getattr(entry.select, "__qualname__", repr(entry.select))
                    ),
                    "options": {
                        name: option.source
                        for name, option in entry.options.items()
                    },
                    "chosen": entry.chosen,
                    "explicit": entry.explicit is not UNSET,
                    "resolved": entry.value is not UNSET,
                    "started": entry.started,
                }
                for key, entry in self._keys.items()
            }
        return pformat(view)
