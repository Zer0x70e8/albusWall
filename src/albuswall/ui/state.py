#
"""轻量状态机：**所有「模式」都走这一份实现，并把变化 dump 进日志**。

为什么需要它
============

界面里有不少「同一控件、几种状态」的地方：详情页的浏览 / 编辑 / 整理、
设置页的普通 / 编辑、搜索栏的收起 / 展开、相册选择浮层的开 / 关、
导入源页的列表 / 表单……过去它们各自用布尔量 + ``if`` 维护，状态一多就
难回答「现在到底在哪一态、允许去哪」。

这里给出一份**极薄**的状态机：

- 状态集合与允许的迁移在构造时**声明**（声明错误当场抛 ``ValueError``）；
- :meth:`StateMachine.go` 只做「校验 + 记日志」，非法迁移**记 warning 并
  保持原状**（界面不该因为一次非法状态切换崩掉）；
- :meth:`StateMachine.dump` 输出一行可读文本（当前态 + 允许的下一态），
  每次真实迁移都把它打进 ``TRACE`` 级日志 —— 出问题时打开 trace 就能看到
  「谁在什么时候把哪个状态拨到了哪里」。

日志约定
========

``albuswall.ui`` 默认只到 WARNING；把 ``[log] level`` 调到 ``TRACE`` 后，
每次迁移都会留下这样的行::

    state: detail.mode browse -> edit (allowed: browse|edit|organize)

状态机**不**持有 Qt 对象、不 import 视图层，构造与驾驶都可以在无界面环境
里进行（测试因此很快）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from albuswall.log import getLogger

__all__ = ["StateMachine"]

logger = getLogger(__name__)


class StateMachine:
    """声明式状态机：状态集合 + 允许的迁移 + 当前态。

    :param name: 机器名（日志里用来区分，例如 ``detail.mode``）。
    :param states: 全部状态名（非空、不重复）。
    :param transitions: ``{源状态: 允许去的状态}``；省略时**任意两态互通**
        （只用在「模式自由切换」的页面，例如详情页）。
    :param initial: 初始状态；省略取 ``states`` 的第一个。
    """

    def __init__(
            self,
            name: str,
            states: Iterable[str],
            *,
            transitions: Mapping[str, Iterable[str]] | None = None,
            initial: str | None = None,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"state machine name must be non-empty: {name!r}")
        ordered = tuple(str(state) for state in states)
        if not ordered:
            raise ValueError(f"{name}: states must not be empty")
        if len(set(ordered)) != len(ordered):
            raise ValueError(f"{name}: duplicate states: {ordered!r}")

        if transitions is None:
            allowed: dict[str, frozenset[str]] = {
                state: frozenset(ordered) for state in ordered}
        else:
            unknown_sources = set(transitions) - set(ordered)
            if unknown_sources:
                raise ValueError(
                    f"{name}: transitions for unknown state(s) "
                    f"{sorted(unknown_sources)!r}")
            allowed = {}
            for source, targets in transitions.items():
                target_tuple = tuple(str(target) for target in targets)
                unknown = set(target_tuple) - set(ordered)
                if unknown:
                    raise ValueError(
                        f"{name}: state {source!r} may not go to unknown "
                        f"state(s) {sorted(unknown)!r}")
                allowed[source] = frozenset(target_tuple)

        start = ordered[0] if initial is None else str(initial)
        if start not in ordered:
            raise ValueError(f"{name}: initial state {start!r} not declared")

        self.name = name
        self.states = ordered
        self._allowed = allowed
        self._current = start

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    @property
    def current(self) -> str:
        """当前状态名。"""
        return self._current

    @property
    def allowed(self) -> frozenset[str]:
        """从当前状态允许去的状态。"""
        return self._allowed.get(self._current, frozenset())

    def can(self, target: str) -> bool:
        """``target`` 是否是当前状态的合法下一态。"""
        return str(target) in self.allowed

    # ------------------------------------------------------------------ #
    # 迁移
    # ------------------------------------------------------------------ #
    def go(self, target: str) -> str:
        """迁到 ``target`` 并返回**迁移后**的当前态。

        非法迁移不抛错（界面操作不该炸）：记一条 warning 后保持原状。
        目标是当前态时是 no-op（不重复记日志）。
        """
        target = str(target)
        if target not in self.states:
            logger.warning(
                "state: %s ignored unknown target %r (allowed: %s)",
                self.name, target, self._format_allowed())
            return self._current
        if target == self._current:
            return self._current
        if target not in self.allowed:
            logger.warning(
                "state: %s illegal transition %s -> %s (allowed: %s)",
                self.name, self._current, target, self._format_allowed())
            return self._current
        previous = self._current
        self._current = target
        logger.trace("state: %s %s -> %s", self.name, previous, target)
        return self._current

    def set(self, target: str) -> str:
        """:meth:`go` 的别名（读起来更像「拨到某一态」）。"""
        return self.go(target)

    def reset(self) -> str:
        """回到初始状态并记日志。"""
        start = self.states[0]
        if start != self._current:
            previous, self._current = self._current, start
            logger.trace("state: %s %s -> %s (reset)",
                         self.name, previous, start)
        return self._current

    # ------------------------------------------------------------------ #
    # dump
    # ------------------------------------------------------------------ #
    def _format_allowed(self) -> str:
        return "|".join(sorted(self.allowed))

    def dump(self) -> str:
        """一行可读状态：``detail.mode=browse (allowed: browse|edit|organize)``。"""
        return f"{self.name}={self._current} (allowed: {self._format_allowed()})"

    def __repr__(self) -> str:  # pragma: no cover - 调试友好
        return f"StateMachine({self.name!r}, current={self._current!r})"
