#
"""作业登记处：把一条长命令交给后台跑，立刻拿 ``job_id``，随时查状态与进度。

为什么要有它（与多段回传的分工）
================================
同一个"看不清进度的长命令"有两种问法，服务端给出两条入口：

======================================  ======================================
**多段回传**（``albuswall dedupe.clean``） 客户端**连着等**，服务端边跑边回中间
                                        帧，终端上画成一行动进度条。命令跑完
                                        这次调用才结束 —— 适合"我就站这儿看它
                                        跑完"。
**作业**（``dedupe.clean-async`` +        客户端**立刻拿到** ``job_id`` 就走人，
``job.status`` / ``job.wait``）          服务端在后台慢慢跑；之后随时问状态、
                                        进度、结果。适合"提交完关掉终端 / 一次
                                        提交多个"。
======================================  ======================================

两条入口共用**同一份**服务层实现：进度形状也一样
（``label`` / ``current`` / ``total`` / ``message``，见
``albuswall.service.shared.notify_progress``），只是出口不同 —— 多段回传把它
写成 IPC 中间帧，作业把它记在这个登记处里等人来问。

线程与生命周期
--------------
* 执行体投给 :class:`~albuswall.infrastructure.task.service.TaskService`
  （共享并发上限 / 优先级 / 背压），所以 20 个作业不会开 20 条野线程；
  ``tasks=None`` 时退化为一条 daemon 线程（单测 / 最小装配可用）；
* 状态**只在内存里**：进程退出即清空（重启后 ``job.status`` 会说"没这个作业"），
  保留最近 :data:`DEFAULT_KEEP_FINISHED` 条**已结束**的作业 —— 问"刚才那次跑完没有"
  的时候够用，不该变成一个偷偷长大的历史表；
* 作业**不可取消**（Python 线程没有安全的取消点）：``cancel`` 这个名字故意没有。
  ``job.status`` 会如实说它在跑 —— 别把一个假的"已取消"返回给用户。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

from albuswall.log import Logger, getLogger

__all__ = [
    "DEFAULT_KEEP_FINISHED",
    "JobService",
    "JobState",
    "JobSnapshot",
    "TERMINAL_STATES",
]

_logger: Logger = getLogger(__name__)

#: 作业状态。字符串（而不是 Enum）是**给 CLI / Web 直接展示**的：它们原样进
#: JSON，不需要再翻译一遍。
class JobState:
    """作业生命周期的一串状态名（命名空间，不实例化）。"""

    #: 已入队，还没轮到它（TaskService 的并发配额满了就会停在这里）。
    QUEUED = "queued"
    #: 正在跑（此刻 ``progress`` 可能一直在动）。
    RUNNING = "running"
    #: 跑完了，``result`` 里有它的返回值。
    SUCCEEDED = "succeeded"
    #: 抛异常了，``error`` 里是 ``类型: 消息``。
    FAILED = "failed"


#: 终态集合（到了就没人再改它了）。
TERMINAL_STATES: frozenset[str] = frozenset(
    {JobState.SUCCEEDED, JobState.FAILED},
)

#: 默认保留多少条**已结束**的作业（在跑的一个都不丢）。
DEFAULT_KEEP_FINISHED = 50


@dataclass
class JobSnapshot:
    """一个作业的对外快照（纯数据，能直接进 JSON）。"""

    job_id: str
    label: str
    state: str
    progress: Optional[Dict[str, Any]] = None
    result: Any = None
    error: Optional[str] = None
    submitted_at: float = 0.0
    started_at: Optional[float] = None
    updated_at: float = 0.0
    finished_at: Optional[float] = None
    params: Dict[str, Any] = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        """这个作业是不是已经结束了（成功 / 失败都算）。"""
        return self.state in TERMINAL_STATES

    @property
    def elapsed(self) -> Optional[float]:
        """已用时（秒）：在跑就是"到现在为止"，跑完就是总耗时；没开始 → ``None``。"""
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    def to_dict(self) -> Dict[str, Any]:
        """JSON 原生的那副形状（``job.status`` / ``job.list`` 直接返回它）。"""
        return {
            "job_id": self.job_id,
            "label": self.label,
            "state": self.state,
            "terminal": self.terminal,
            "progress": dict(self.progress) if self.progress else None,
            "result": self.result,
            "error": self.error,
            "submitted_at": self.submitted_at,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "elapsed": self.elapsed,
            "params": dict(self.params),
        }


class _Record:
    """登记处的内部记录（可变；对外只发 :class:`JobSnapshot`）。"""

    __slots__ = (
        "job_id", "label", "state", "progress", "result", "error",
        "submitted_at", "started_at", "updated_at", "finished_at", "params",
    )

    def __init__(self, job_id: str, label: str, params: Dict[str, Any]) -> None:
        now = time.time()
        self.job_id = job_id
        self.label = label
        self.state = JobState.QUEUED
        self.progress: Optional[Dict[str, Any]] = None
        self.result: Any = None
        self.error: Optional[str] = None
        self.submitted_at = now
        self.started_at: Optional[float] = None
        self.updated_at = now
        self.finished_at: Optional[float] = None
        self.params = dict(params)

    def snapshot(self) -> JobSnapshot:
        return JobSnapshot(
            job_id=self.job_id,
            label=self.label,
            state=self.state,
            progress=dict(self.progress) if self.progress else None,
            result=self.result,
            error=self.error,
            submitted_at=self.submitted_at,
            started_at=self.started_at,
            updated_at=self.updated_at,
            finished_at=self.finished_at,
            params=dict(self.params),
        )


#: 作业体：``job(progress) -> 结果``。``progress`` 吃的关键字与
#: ``albuswall.service.shared.notify_progress`` 完全一致
#: （``label`` / ``current`` / ``total`` / ``message``），服务层的同一个
#: ``progress=`` 钩子因此既能接到多段回传、也能接到这里。
JobBody = Callable[[Callable[..., None]], Any]


class JobService:
    """作业登记处（容器单例；线程安全）。

    用法（命令层）::

        snapshot = jobs.submit("dedupe.clean", lambda progress: svc.clean(progress=progress),
                               params={"source_id": 3})
        snapshot.job_id      # → 立刻给出去
        jobs.get(job_id)     # → 之后随时问（job.status）
        jobs.wait(job_id)    # → 阻塞等它跑完（job.wait）
    """

    def __init__(
            self,
            tasks: Any = None,
            *,
            keep_finished: int = DEFAULT_KEEP_FINISHED,
    ) -> None:
        #: 执行体出口（``TaskService.submit(fn, *args)``）；``None`` = 自己开线程。
        self._tasks = tasks
        self._keep_finished = max(1, int(keep_finished))
        self._lock = threading.RLock()
        #: ``{job_id: _Record}``（插入序 = 提交序）。
        self._jobs: Dict[str, _Record] = {}

    # ------------------------------------------------------------------ #
    # 写：提交
    # ------------------------------------------------------------------ #
    def submit(
            self,
            label: str,
            job: JobBody,
            *,
            params: Optional[Dict[str, Any]] = None,
    ) -> JobSnapshot:
        """提交一个作业，立刻返回它的快照（``state=queued``）。

        Args:
            label: 人类可读的名字（``dedupe.clean`` / ``清空回收站``），
                展示用，不参与逻辑。
            job: ``job(progress) -> 结果``；``progress`` 是那个进度出口。
            params: 这次提交的参数（原样随快照带回，方便"我当时是用什么参数提的"）。

        Raises:
            Exception: 入队失败（服务已关闭 / 队列背压满）时**原样抛出**，并且
                不留下一条假作业 —— 没跑起来的作业不该出现在 ``job.list`` 里。
        """
        job_id = uuid4().hex[:12]
        record = _Record(job_id, str(label), params or {})
        with self._lock:
            self._jobs[job_id] = record
        try:
            if self._tasks is not None:
                self._tasks.submit(self._run, job_id, job)
            else:
                threading.Thread(
                    target=self._run, args=(job_id, job),
                    name=f"job-{job_id}", daemon=True,
                ).start()
        except Exception as e:                 # noqa: BLE001 - 记成失败再原样抛
            with self._lock:
                record.state = JobState.FAILED
                record.error = f"{type(e).__name__}: {e}"
                record.finished_at = time.time()
                record.updated_at = record.finished_at
            raise
        return self.get(job_id) or record.snapshot()

    # ------------------------------------------------------------------ #
    # 读：查询
    # ------------------------------------------------------------------ #
    def get(self, job_id: str) -> Optional[JobSnapshot]:
        """某个作业的快照；没有这个 id → ``None``（不是抛错：调用方要分支）。"""
        with self._lock:
            record = self._jobs.get(str(job_id))
            return None if record is None else record.snapshot()

    def list(
            self,
            limit: int = 20,
            *,
            state: Optional[str] = None,
    ) -> List[JobSnapshot]:
        """最近的作业（**新的在前**）；``state`` 给定时只列那一种状态。"""
        with self._lock:
            snapshots = [record.snapshot() for record in self._jobs.values()]
        if state is not None:
            snapshots = [s for s in snapshots if s.state == state]
        snapshots.reverse()
        return snapshots[: max(1, int(limit))]

    def wait(
            self,
            job_id: str,
            timeout: Optional[float] = None,
            *,
            interval: float = 0.05,
    ) -> Optional[JobSnapshot]:
        """阻塞等到作业结束（或超时）；返回**那一刻**的快照。

        没有这个 id → ``None``。超时 → 返回仍然 ``running`` / ``queued`` 的快照
        （调用方自己看 ``terminal`` 判断），不抛异常 —— "还在跑"不是错误。
        """
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while True:
            snapshot = self.get(job_id)
            if snapshot is None or snapshot.terminal:
                return snapshot
            if deadline is not None and time.monotonic() >= deadline:
                return snapshot
            time.sleep(interval)

    def counts(self) -> Dict[str, int]:
        """``{"queued": n, "running": n, "succeeded": n, "failed": n, "total": n}``。"""
        with self._lock:
            states = [record.state for record in self._jobs.values()]
        result = {
            JobState.QUEUED: 0, JobState.RUNNING: 0,
            JobState.SUCCEEDED: 0, JobState.FAILED: 0,
        }
        for state in states:
            result[state] = result.get(state, 0) + 1
        result["total"] = len(states)
        return result

    # ------------------------------------------------------------------ #
    # 内部：跑
    # ------------------------------------------------------------------ #
    def _run(self, job_id: str, job: JobBody) -> None:
        """作业体的执行壳：置状态 → 装进度出口 → 记账（**从不抛出去**）。"""
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:                # 被裁剪掉 / 登记处没了
                return
            record.state = JobState.RUNNING
            record.started_at = time.time()
            record.updated_at = record.started_at
        try:
            result = job(lambda **payload: self._on_progress(job_id, payload))
        except BaseException as e:            # noqa: BLE001 - 失败要落进记录里
            _logger.exception("Job %s (%s) failed", job_id, record.label)
            with self._lock:
                record.state = JobState.FAILED
                record.error = f"{type(e).__name__}: {e}"
                record.finished_at = time.time()
                record.updated_at = record.finished_at
            self._trim()
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return
        with self._lock:
            record.result = result
            record.state = JobState.SUCCEEDED
            record.finished_at = time.time()
            record.updated_at = record.finished_at
        self._trim()

    def _on_progress(self, job_id: str, payload: Dict[str, Any]) -> None:
        """进度出口：把最新的那一条留在记录上（**只留最新**，不做历史）。"""
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                return
            record.progress = {
                "label": str(payload.get("label") or ""),
                "current": payload.get("current"),
                "total": payload.get("total"),
                "message": str(payload.get("message") or ""),
            }
            record.updated_at = time.time()

    def _trim(self) -> None:
        """丢掉最老的已结束作业，只留 ``keep_finished`` 条（在跑的一个都不动）。"""
        with self._lock:
            done = [
                job_id for job_id, record in self._jobs.items()
                if record.state in TERMINAL_STATES
            ]
            extra = len(done) - self._keep_finished
            for job_id in done[:max(0, extra)]:
                self._jobs.pop(job_id, None)

    # ------------------------------------------------------------------ #
    # 自省
    # ------------------------------------------------------------------ #
    def __repr__(self) -> str:
        counts = self.counts()
        return (
            f"JobService(queued={counts[JobState.QUEUED]},"
            f" running={counts[JobState.RUNNING]},"
            f" done={counts[JobState.SUCCEEDED] + counts[JobState.FAILED]})"
        )
