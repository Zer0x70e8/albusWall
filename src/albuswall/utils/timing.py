#
"""分段计时：给"一次用户操作"里的每一步记耗时，一行汇总。

为什么需要它
------------
「打开详情页慢」这种抱怨只有两种改法：猜，或者量。猜会修错地方（本项目上
一次就修在了 SQL 上，其实还有一整段是全分辨率解码）。这个模块只做量：

::

    sw = Stopwatch("viewer.open")
    with sw.phase("neighbours"):
        ...
    with sw.phase("nav"):
        ...
    sw.log(logger, slow_ms=400)

它记的是**墙钟**（``time.perf_counter``），与 I/O 等待一起算进去 —— 用户感觉到
的就是墙钟。同名阶段可以被调用多次，耗时累加（比如一页里的 N 次解码）。

慢的那一次喊出来
----------------
:meth:`Stopwatch.log` 默认按 ``DEBUG`` 记一行；总耗时超过 ``slow_ms`` 时改按
``WARNING`` 记，并附一句"哪一步最贵"。这样**安静模式（WARNING）的用户也能看见
慢在哪**，不必先把日志开到 TRACE —— 真要细看再开。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator, Optional

__all__ = ["Stopwatch"]

#: 汇总里最多列几个阶段（按耗时倒序取前几个；其余只进总数）。
_TOP_PHASES: int = 6


class Stopwatch:
    """一次操作的**分段计时**（见模块文档）。

    Args:
        name: 这次操作的名字（进日志前缀，例如 ``"viewer.open"``）。
    """

    __slots__ = ("_name", "_started", "_phases", "_order")

    def __init__(self, name: str) -> None:
        self._name = name
        self._started = time.perf_counter()
        self._phases: dict[str, float] = {}
        self._order: list[str] = []

    # ------------------------------------------------------------------ 计时段
    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """给一段代码计时（``with sw.phase("nav"):``）；同名多次则累加。"""
        started = time.perf_counter()
        try:
            yield
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            if name not in self._phases:
                self._phases[name] = 0.0
                self._order.append(name)
            self._phases[name] += elapsed

    def add(self, name: str, elapsed_ms: float) -> None:
        """直接把一个已经量好的耗时记进来（例如别处已经算好的数字）。"""
        if name not in self._phases:
            self._phases[name] = 0.0
            self._order.append(name)
        self._phases[name] += max(0.0, float(elapsed_ms))

    # ------------------------------------------------------------------ 读数
    @property
    def name(self) -> str:
        return self._name

    @property
    def elapsed_ms(self) -> float:
        """从创建到现在（含未包进 ``phase`` 的间隙）。"""
        return (time.perf_counter() - self._started) * 1000.0

    def phase_ms(self, name: str) -> float:
        """某个阶段的累计耗时（毫秒）；没记过就是 ``0.0``。"""
        return self._phases.get(name, 0.0)

    def slowest(self) -> Optional[str]:
        """最贵的那个阶段的名字（什么都没记 → ``None``）。"""
        if not self._phases:
            return None
        return max(self._phases, key=lambda key: self._phases[key])

    def summary(self, *, top: int = _TOP_PHASES) -> str:
        """``a=12.3ms b=4.5ms …`` 的一行（按耗时倒序，只列前 ``top`` 个）。"""
        ordered = sorted(
            self._order, key=lambda key: self._phases[key], reverse=True)
        shown = ordered[:max(1, int(top))]
        parts = [f"{key}={self._phases[key]:.1f}ms" for key in shown]
        hidden = len(ordered) - len(shown)
        if hidden > 0:
            parts.append(f"(+{hidden} more)")
        return " ".join(parts)

    # ------------------------------------------------------------------ 输出
    def log(self, logger, *, slow_ms: Optional[float] = None, **context) -> float:
        """记一行汇总，返回总耗时（毫秒）。

        Args:
            logger: 目标 logger（``albuswall.log.getLogger`` 拿到的那个）。
            slow_ms: 超过它就按 ``WARNING`` 记（里面带上最贵的阶段）；
                ``None`` = 永远只按 ``DEBUG``。
            **context: 附加到那一行的键值（``asset=…`` / ``album=…``）。
        """
        elapsed = self.elapsed_ms
        detail = self.summary()
        extra = " ".join(f"{key}={value}" for key, value in context.items())
        head = f"{self._name}: {elapsed:.1f} ms"
        if extra:
            head = f"{head} ({extra})"
        message = f"{head} | {detail}" if detail else head
        if slow_ms is not None and elapsed >= float(slow_ms):
            logger.warning(
                "%s | 这一段最贵：%s（阈值 %.0f ms）",
                message, self.slowest() or "-", float(slow_ms))
        else:
            logger.debug("%s", message)
        return elapsed
