#
"""``TrackingState`` —— state 层的运行时数据容器（只存源快照）。

为什么单独成类
--------------
旧实现把"源快照 + 任务表 + 在途 seq"塞进同一个 ``SourceServiceState``，
于是任何一处更新路径都要同时改三块，且"看得到源却看不到任务"这类不一致
没有任何类型层面的约束。拆成四层后：

* 源快照（本类，``sources``）—— 归 state 层；
* 任务表 / 在途 seq / 待回收 seq —— 归 runtime 层内部字段。

本类因此**只有** ``sources`` 一个字段，不再暴露 ``tasks`` / ``submitted``。

与旧 ``ObservableNamespace`` 的关系
-----------------------------------
旧实现的 ``SourceServiceState`` 继承 ``albuswall.configue.state`` 的
``ObservableNamespace``（``StateField`` 声明 + ``_ctx.mark_dirty`` 触发
observe 回调）。那套基类随旧配置层一起被删除，而新的 ``configue`` 是
**声明式配置树**（见 ``configue/tree.py``：无状态视图 + Resolver 落盘），
语义上是"可序列化的配置值"，与"运行时对象容器"根本不是一类东西 ——
把 ``IngestSource`` 快照塞进配置树只会逼着配置层处理不可序列化值。

旧基类的 ``observe`` / ``unobserve`` 回调机制在本项目**没有任何订阅方**
（状态变化一律走 ``utils.signals`` 的信号），因此没有一起搬过来：一个
永远没有订阅者的通知渠道只会让"这里会不会有人被通知"变成一个无人能答的
问题。需要广播变更时，请在发出变更的服务上声明 ``SignalDescriptor``。

线程契约（写路径）
------------------
构造时记录**属主线程**（``threading.get_ident()``），此后
:meth:`upsert_source` / :meth:`remove_source` / :meth:`clear`
只在属主线程可用；**非属主线程调用直接抛 ``RuntimeError``**
（早暴露，而不是记 warning 后静默丢状态）。

这是刻意的取舍：state 的读者（UI / 调度）假定"看到的状态永远自洽"，
静默丢弃一次写入会比一次显式报错更难查（那种 bug 只在回收站 purge 的
工作线程里偶发）。所以宁可在越界的那一刻炸掉。

配套用法：工作线程（``TaskService`` 的 done 回调）不直接写本类 ——
``SourceRuntime`` 只把 seq 记进 ``_settled_seqs``，由主线程的
``reconcile`` / ``rescan`` 末尾统一回收。

外部入口（IPC 命令 / 触发器）不直接碰本类，而是调
``SourceService`` / ``SourceStateService`` 的 public 写方法 —— 那些方法自带
"回主线程"的线程边界（``service/main_loop_service.py``）。本类的属主断言
因此是**兜底防线**：它一旦触发，说明有人绕过了服务边界。
"""

from __future__ import annotations

import threading
from typing import Dict, Iterator, Optional, Set

from albuswall.dto.source.query import IngestSource
from albuswall.service.shared import Described

__all__ = ["TrackingState"]


class TrackingState(Described):
    """被跟踪源的快照集合（``{source_id: IngestSource}``）。

    只做一件事：存快照。不做有效性判断、不读仓储、不建任务 —— 那些是
    :class:`~albuswall.service.source.state.service.SourceStateService`
    的职责。所有写方法只能在**构造该对象的线程**里调用，否则抛
    ``RuntimeError``（见模块 docstring 的线程契约）。
    """

    __slots__ = ("_sources", "_owner_thread", "_owner_name")

    def __init__(
            self,
            sources: Optional[Dict[int, IngestSource]] = None,
    ) -> None:
        self._sources: Dict[int, IngestSource] = dict(sources or {})
        # 属主线程：在此记录，此后所有写路径都必须是同一线程。
        self._owner_thread: int = threading.get_ident()
        self._owner_name: str = threading.current_thread().name

    # ------------------------------------------------------------------ 属主
    @property
    def owner_thread_id(self) -> int:
        """构造本对象时的线程 ident（诊断 / 测试用）。"""
        return self._owner_thread

    @property
    def owner_thread_name(self) -> str:
        return self._owner_name

    def _assert_owner(self, operation: str) -> None:
        """写路径的统一守卫：越界调用抛 ``RuntimeError``（见模块 docstring）。"""
        if threading.get_ident() == self._owner_thread:
            return
        raise RuntimeError(
            f"TrackingState.{operation}() called from "
            f"{threading.current_thread().name!r}, but this state belongs to "
            f"{self._owner_name!r}; runtime state must only be mutated on its "
            f"owner thread (工作线程请先把 seq 交给 runtime 的 "
            f"_settled_seqs，由主线程回收)"
        )

    # ------------------------------------------------------------------ 视图
    @property
    def sources(self) -> Dict[int, IngestSource]:
        """底层 dict（只读视图请用 ``SourceStateService.tracked_sources``）。"""
        return self._sources

    def __len__(self) -> int:
        return len(self._sources)

    def __iter__(self) -> Iterator[int]:
        return iter(self._sources)

    def __contains__(self, source_id: object) -> bool:
        return source_id in self._sources

    @property
    def source_ids(self) -> Set[int]:
        """被跟踪 id 的副本（调用方改它不会影响内部表）。"""
        return set(self._sources)

    def get(self, source_id: int) -> Optional[IngestSource]:
        """读取快照；未跟踪返回 ``None``。"""
        return self._sources.get(source_id)

    # ------------------------------------------------------------------ 变更
    def upsert_source(self, source_id: int, source: IngestSource) -> None:
        """新增 / 覆盖一条源快照。"""
        self._assert_owner("upsert_source")
        self._sources[source_id] = source

    def remove_source(self, source_id: int) -> None:
        """移除一条源快照；本来就不在时是无操作。"""
        self._assert_owner("remove_source")
        self._sources.pop(source_id, None)

    def clear(self) -> None:
        """清空跟踪集。"""
        self._assert_owner("clear")
        self._sources.clear()

    # ------------------------------------------------------------------ 日志
    def _describe_fields(self, *, verbose: bool):
        yield f"sources={len(self._sources)}"
        if verbose:
            details = ", ".join(
                f"{sid}->{s.source_path!r}" for sid, s in self._sources.items()
            )
            yield f"map={{{details}}}"
