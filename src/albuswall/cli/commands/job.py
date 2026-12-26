#
"""作业域命令：``job.*``（提交完走人，回头再看状态）。

一条长命令有两条入口，这里是**第二条**（见
``infrastructure/job/service.py`` 的分工说明）：

* 边跑边看（多段回传）→ ``albuswall dedupe.clean``（连着等，终端上画进度条）；
* 提交完走人（作业）→ ``albuswall dedupe.clean-async`` 拿 ``job_id``，
  之后 ``albuswall job status <id>`` / ``job wait <id>`` / ``job list``。

``job.wait`` 为什么也报进度
---------------------------
它是一次**阻塞**调用：客户端那侧一帧一帧收，服务端这一侧睡在轮询里。要是它
闷头等十分钟，客户端 5 秒的"帧间静默"超时就会先到（命令行看不到任何东西）。
所以它在轮询里把作业自己的进度帧转出去（``albuswall.cli.progress.report``）——
两条入口在这里合流：**作业在后台跑，等待它的那条连接照样有进度条**。

提交命令（``*``-async）在各自域里（``dedupe.clean-async`` / ``trash.empty-async``），
本模块只管"查"。
"""

from __future__ import annotations

import time
from typing import Any, Optional

from albuswall.core import Container

from ..command import CommandRegistry
from ..command.exceptions import BadRequest
from ..progress import report
from ._namespace import register_namespace
from ._params import as_int, as_choice, opt, pos

__all__: list[str] = []

#: ``job.list --state`` 的合法取值（与作业状态一一对应）。
_STATES: tuple[str, ...] = ("queued", "running", "succeeded", "failed")


def _snapshot(jobs: Any, job_id: str) -> Any:
    """按 id 取快照；没有就报 ``bad_request``（而不是回一个空对象）。"""
    snapshot = jobs.get(job_id)
    if snapshot is None:
        raise BadRequest(f"no job with id {job_id!r} (it may have been trimmed)")
    return snapshot


def _row(snapshot: Any) -> dict[str, Any]:
    """列表里的一行：**去掉 ``result`` 与 ``params``**。

    一张表里塞进整个结果字典，列宽会被那一行撑到几百字符（真机现象：表头后面
    拖着一整串 JSON，整张表没法看）。列表回答的是"有哪些作业、跑到哪了"，
    完整结果用 ``job status <id>`` 看。
    """
    payload = snapshot.to_dict()
    payload.pop("result", None)
    payload.pop("params", None)
    return payload


def _waiting_payload(snapshot: Any) -> dict[str, Any]:
    """把作业的进度翻成 ``report`` 吃的形状（``job.wait`` 转播用）；没有 → 空。"""
    progress = snapshot.progress or {}
    payload: dict[str, Any] = {
        "label": progress.get("label") or snapshot.label,
        "message": progress.get("message") or snapshot.state,
    }
    if progress.get("current") is not None:
        payload["current"] = progress["current"]
    if progress.get("total") is not None:
        payload["total"] = progress["total"]
    return payload


def setup(registry: CommandRegistry, container: Container) -> None:
    jobs = container.require("job_service")

    @registry.command(
        "job.list",
        help_="最近的后台作业（新的在前：状态 / 进度 / 结果）",
        params=(
            opt("limit", type=int, default=20, help="最多列多少条"),
            opt("state", default=None, choices=_STATES,
                help="只看这一种状态（queued / running / succeeded / failed）"),
        ),
    )
    def job_list(limit: int = 20, state: Optional[str] = None) -> dict[str, Any]:
        wanted = None if state is None else as_choice(
            state, _STATES, field="state")
        snapshots = jobs.list(
            as_int(limit, field="limit", minimum=1, maximum=200), state=wanted,
        )
        return {
            "counts": jobs.counts(),
            "items": [_row(snapshot) for snapshot in snapshots],
        }

    @registry.command(
        "job.status",
        help_="某个后台作业的状态 / 进度 / 结果",
        params=(pos("job_id", help="作业 id（提交命令返回的那个）"),),
    )
    def job_status(job_id: str) -> dict[str, Any]:
        return _snapshot(jobs, str(job_id)).to_dict()

    @registry.command(
        "job.wait",
        help_="等某个作业跑完（期间按它的进度报进度条）",
        params=(
            pos("job_id", help="作业 id"),
            opt("timeout", type=float, default=None,
                help="最多等多少秒（省略 = 一直等）"),
        ),
    )
    def job_wait(job_id: str, timeout: Optional[float] = None) -> dict[str, Any]:
        """阻塞等它结束；返回那一刻的快照（``terminal`` 说它到底跑完没有）。

        等的过程里把作业自己的进度转成进度帧（见模块 docstring）：不然这条
        连接会静默到客户端超时。
        """
        limit = None if timeout is None else float(timeout)
        deadline = None if limit is None else time.monotonic() + limit
        while True:
            snapshot = _snapshot(jobs, str(job_id))
            report(**_waiting_payload(snapshot))
            if snapshot.terminal:
                return snapshot.to_dict()
            if deadline is not None and time.monotonic() >= deadline:
                payload = snapshot.to_dict()
                payload["timed_out"] = True
                return payload
            time.sleep(0.2)

    register_namespace(
        registry, "job",
        help_="后台作业：查看状态 / 等它跑完（job <sub> ...）",
        hint=(
            "长命令的 async 入口会立刻返回 job_id（如 dedupe clean-async）；"
            "之后用 job status / job wait / job list 看它跑到哪了"
        ),
    )
