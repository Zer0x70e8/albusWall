#
"""导航上下文：**UI 自己声明自己的操作入口**。

为什么需要这一层
================

快捷键层（:mod:`albuswall.ui.keymap.registry` / ``qt_binder``）解决的是
「命令 → 键位」；但界面上还有一大类操作**不属于全局命令**：

* 页面自己的键（详情页的 ``hjkl``、设置页的 ``j/k``、弹层的 ``j/k``）；
* 导航键（方向键 / Tab / Esc / Home / End / PgUp / PgDn）——全局键位表
  **永不接管**它们（见 :data:`albuswall.ui.keymap.keys.NAVIGATION_KEYS`）。

这些操作过去散落在各控件自己的 ``eventFilter`` / ``keyPressEvent`` 里，
每加一个页面就多一份实现。本模块把它们收成**声明式动作表**：

- 每个视图（页面 / 面板 / 弹层 / 搜索栏 / 标题栏）在自己的类里实现
  :meth:`NavigationActionsProvider.navigation_context`，**返回自己的动作表**；
- 动作表的键位、文案、让渡策略都由视图声明，调度器（后续阶段）只做路由，
  不认识任何页面语义；
- 动作 id 用「上下文 + 动作」的全名（``detail.browse.previous``），因此
  同一份动作表可以同时喂给按键调度、菜单 / 按钮、设置页的可绑定动作枚举、
  以及 ``shortcuts.ini`` 的合法键名校验。

页面状态（模式）归页面自己
==========================

一个上下文可以带若干**模式**：基线表（所有模式共用：关页 / 模式开关 /
搜索）加模式覆盖表（该模式独有：编辑态的 ``c/r/a/f/s``）。解析顺序是
**模式覆盖表在前、基线表在后**，同名动作或同键动作由覆盖表赢 —— 这正好
表达「编辑态里 ``a`` 是 adjust，不再是 album」。

上下文与模式都是**页面自己的状态**：``Window`` 只负责叠加层管理，不读任何
页面的模式。模式枚举（``DetailState`` / ``SettingMode``）定义在各自页面。

用法
====

.. code-block:: python

    from albuswall.ui.keymap.navigation import action, context, table

    class MyPage(OverlayPage):
        def navigation_context(self) -> NavContext:
            return context(
                "my_page",
                baseline=table(
                    action("my_page.close", ("Q", "Esc"),
                           handler=self.close_page, claim_navigation=True),
                ),
                modes={
                    "browse": table(
                        action("my_page.browse.next", ("J", "Down"),
                               handler=self.next_item, claim_navigation=True),
                    ),
                },
            )

规则（本模块负责校验）：

1. 动作 id 必须属于它所在的上下文：``<context>.<...>``；
2. 同一张表里动作 id 唯一、键位身份唯一（``Shift+Tab`` 与 ``Backtab`` 是
   同一把键，也算重复）；
3. 键位一律按 Qt PortableText 解析（``parse_sequences``），解析不了直接抛
   :class:`~albuswall.ui.keymap.errors.InvalidKeySequence`；
4. 认领导航键必须显式声明 ``claim_navigation=True`` —— 默认页面不碰方向键 /
   Tab / Esc（焦点链与窗口 Esc 层级优先）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .errors import NavigationError
from .keys import sequence_identity
from .sequence import KeySequence, parse_sequences

__all__ = [
    "NavAction",
    "NavContext",
    "NavTable",
    "NavigationActionsProvider",
    "action",
    "context",
    "table",
]

#: 动作处理函数：无参调用，返回值按**真值**判断「这次操作有没有落到东西」。
#: 返回 ``False`` / ``None`` 表示没处理（例如没有当前项、键位在这种状态下不适用），
#: 调度器据此继续往外交代。
NavHandler = Callable[[], Any]


def _coerce_keys(keys: Any) -> tuple[KeySequence, ...]:
    """把各种入参统一成规范化键位元组（``""`` / ``[]`` = 不绑）。"""
    if keys is None:
        return ()
    if isinstance(keys, KeySequence):
        return (keys,)
    if isinstance(keys, str):
        return tuple(parse_sequences(keys))
    return tuple(parse_sequences(list(keys)))


@dataclass(frozen=True, slots=True)
class NavAction:
    """一条导航动作：``id`` + 默认键位 + 处理函数。

    Attributes:
        id: 动作全名（``detail.browse.previous``），同名动作在合并时后者覆盖。
        handler: 无参处理函数；返回值按真值判断是否认领。
        keys: 默认键位（可被配置覆盖；空元组 = 默认不绑键）。
        description: 人类可读文案（菜单 / tooltip / 设置页枚举都从这里取）。
        claim_navigation: 是否允许认领导航键（方向键 / Tab / Esc / Home / End /
            PgUp / PgDn）。默认 ``False``：这些键先归焦点链与窗口。
        enabled: 可选可用性判定；返回 ``False`` 时该动作对按键不可见
            （例如「建议列表可见时才接过 ``↑/↓``」）。
    """

    id: str
    handler: NavHandler = field(repr=False)
    keys: tuple[KeySequence, ...] = ()
    description: str = ""
    claim_navigation: bool = False
    enabled: Callable[[], bool] | None = field(repr=False, default=None)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise NavigationError(f"action id must be a non-empty string: {self.id!r}")
        if not callable(self.handler):
            raise NavigationError(f"action {self.id!r}: handler must be callable")
        # 直接构造时也接受字符串 / 列表写法（与 builder 同一套解析）。
        coerce_keys = not isinstance(self.keys, tuple) or any(
            not isinstance(key, KeySequence) for key in self.keys)
        if coerce_keys:
            object.__setattr__(self, "keys", _coerce_keys(self.keys))
        else:
            object.__setattr__(
                self, "keys", tuple(self.keys))
        if self.enabled is not None and not callable(self.enabled):
            raise NavigationError(
                f"action {self.id!r}: enabled must be callable or None")

    def key_identities(self) -> tuple[Any, ...]:
        """每个绑定键位的身份（``Shift+Tab`` 与 ``Backtab`` 相等）。"""
        return tuple(sequence_identity(sequence) for sequence in self.keys)

    def is_enabled(self) -> bool:
        """``enabled`` 判定的结果（没有判定时恒可用）。"""
        return True if self.enabled is None else bool(self.enabled())

    def __repr__(self) -> str:  # pragma: no cover - 调试友好
        return f"NavAction({self.id!r}, keys={[str(k) for k in self.keys]})"


def action(
        action_id: str,
        keys: Any = (),
        *,
        handler: NavHandler,
        description: str = "",
        claim_navigation: bool = False,
        enabled: Callable[[], bool] | None = None,
) -> NavAction:
    """构造一条动作（``handler`` 关键字必填，避免位置实参写反）。"""
    return NavAction(
        id=action_id,
        handler=handler,
        keys=_coerce_keys(keys),
        description=description,
        claim_navigation=claim_navigation,
        enabled=enabled,
    )


class NavTable:
    """一组动作：id 唯一、键位身份唯一。

    查找只按**键位身份**（:func:`~albuswall.ui.keymap.keys.sequence_identity`），
    因此配置里写 ``Shift+Tab``、用户按出来是 ``Shift+Backtab`` 也能命中。
    """

    def __init__(self, actions: Iterable[NavAction] = ()) -> None:
        ordered: list[NavAction] = list(actions)
        by_id: dict[str, NavAction] = {}
        by_key: dict[Any, NavAction] = {}
        for item in ordered:
            if not isinstance(item, NavAction):
                raise NavigationError(
                    f"NavTable accepts NavAction only, got {type(item).__name__}")
            if item.id in by_id:
                raise NavigationError(f"duplicate action id {item.id!r}")
            by_id[item.id] = item
            for identity in item.key_identities():
                if identity in by_key:
                    raise NavigationError(
                        f"action {item.id!r} and {by_key[identity].id!r} "
                        f"bind the same key {[str(k) for k in item.keys]}")
                by_key[identity] = item
        self._actions = tuple(ordered)
        self._by_id = by_id
        self._by_key = by_key

    # ------------------------------------------------------------------ #
    # 容器语义
    # ------------------------------------------------------------------ #
    def __iter__(self):
        return iter(self._actions)

    def __len__(self) -> int:
        return len(self._actions)

    def __bool__(self) -> bool:
        return bool(self._actions)

    def __repr__(self) -> str:  # pragma: no cover - 调试友好
        return f"NavTable({[a.id for a in self._actions]})"

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    @property
    def actions(self) -> tuple[NavAction, ...]:
        """按声明顺序的动作元组。"""
        return self._actions

    def by_id(self, action_id: str) -> NavAction | None:
        """按动作全名取动作；没有时 ``None``。"""
        return self._by_id.get(action_id)

    def lookup(self, sequence: KeySequence) -> NavAction | None:
        """按键位身份查动作；不可用的动作视为没绑。"""
        found = self._by_key.get(sequence_identity(sequence))
        if found is not None and not found.is_enabled():
            return None
        return found

    def keys_for(self, action_id: str) -> tuple[KeySequence, ...]:
        """某个动作声明的默认键位。"""
        found = self._by_id.get(action_id)
        return () if found is None else found.keys


def table(*actions: NavAction) -> NavTable:
    """``table(*actions)`` 的便捷构造（顺序即声明顺序）。"""
    return NavTable(actions)


@dataclass(frozen=True, slots=True)
class NavContext:
    """一个 UI 组件的完整操作入口：名字 + 基线表 + 若干模式覆盖表。

    Attributes:
        name: 上下文名（``detail`` / ``window`` / ``settings``…）。动作 id 必须
            以它开头，例如 ``detail.close``。
        baseline: 所有模式共用的动作（关页 / 模式开关 / 搜索 …）。
        modes: 模式名 → 覆盖表（只写与基线不同的动作）。
        absorb: ``True`` = **模态上下文**：焦点在这一层时，没命中的键不再
            往外交代（面板 / 弹层 / 浮层这类「盖住画面」的组件用）。默认
            ``False``：没命中的键继续沿祖先链向上的上下文找（标签树这种
            页面内的子面板用）。
    """

    name: str
    baseline: NavTable = field(default_factory=NavTable)
    modes: Mapping[str, NavTable] = field(default_factory=dict)
    absorb: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise NavigationError(
                f"context name must be a non-empty string: {self.name!r}")
        object.__setattr__(self, "absorb", bool(self.absorb))
        prefix = f"{self.name}."
        for item in self.baseline.actions:
            if not item.id.startswith(prefix):
                raise NavigationError(
                    f"action {item.id!r} does not belong to context "
                    f"{self.name!r} (expected prefix {prefix!r})")
        modes: dict[str, NavTable] = {}
        for mode_name, mode_table in (self.modes or {}).items():
            if not isinstance(mode_name, str) or not mode_name.strip():
                raise NavigationError(
                    f"context {self.name!r}: invalid mode name {mode_name!r}")
            for item in mode_table.actions:
                if not item.id.startswith(prefix):
                    raise NavigationError(
                        f"action {item.id!r} does not belong to context "
                        f"{self.name!r} (expected prefix {prefix!r})")
            modes[mode_name] = mode_table
        object.__setattr__(self, "modes", modes)

    # ------------------------------------------------------------------ #
    # 模式
    # ------------------------------------------------------------------ #
    def mode_names(self) -> tuple[str, ...]:
        """全部模式名（声明顺序）。"""
        return tuple(self.modes)

    def table(self, mode: str | None = None) -> NavTable:
        """``mode`` 生效的表：覆盖表在前、基线表在后。

        覆盖表与基线表**同名动作**或**同一把键**的条目不再重复出现（覆盖赢）。
        ``mode=None`` 或未知模式时返回基线表（未知模式按「没有额外覆盖」处理，
        调度器调用方负责决定是否告警）。
        """
        overlay = self.modes.get(mode) if mode is not None else None
        if not overlay:
            return self.baseline
        overlay_ids = {item.id for item in overlay.actions}
        overlay_keys = {
            identity
            for item in overlay.actions
            for identity in item.key_identities()
        }
        merged: list[NavAction] = list(overlay.actions)
        for item in self.baseline.actions:
            if item.id in overlay_ids:
                continue
            if any(identity in overlay_keys
                   for identity in item.key_identities()):
                continue
            merged.append(item)
        return NavTable(merged)

    def lookup(self, mode: str | None, sequence: KeySequence) -> NavAction | None:
        """在 ``mode`` 生效的表里按键位查动作。"""
        return self.table(mode).lookup(sequence)

    def find(self, action_id: str) -> NavAction | None:
        """按动作全名查找（先基线、再各模式覆盖表）。"""
        found = self.baseline.by_id(action_id)
        if found is not None:
            return found
        for mode_table in self.modes.values():
            found = mode_table.by_id(action_id)
            if found is not None:
                return found
        return None


def context(
        name: str,
        *,
        baseline: NavTable | Iterable[NavAction] | None = None,
        modes: Mapping[str, NavTable | Iterable[NavAction]] | None = None,
        absorb: bool = False,
) -> NavContext:
    """构造一个导航上下文；列表实参会自动包成 :class:`NavTable`。"""
    base = baseline if isinstance(baseline, NavTable) or baseline is None \
        else NavTable(baseline)
    wrapped: dict[str, NavTable] = {}
    for mode_name, mode_table in (modes or {}).items():
        wrapped[mode_name] = (
            mode_table if isinstance(mode_table, NavTable)
            else NavTable(mode_table))
    return NavContext(
        name=name,
        baseline=base if base is not None else NavTable(),
        modes=wrapped,
        absorb=absorb,
    )


@runtime_checkable
class NavigationActionsProvider(Protocol):
    """实现这个协议的对象可以在调度时被识别为「有自己的操作入口」。

    唯一方法 :meth:`navigation_context` 返回**当前状态**下的上下文：模式不同
    时返回的覆盖表可以不同（页面自己维护模式，调度器只读）。
    """

    def navigation_context(self) -> NavContext | None:
        """当前可用的操作入口；``None`` 表示这层暂时没有（例如空页）。"""
