# test_job_commands: 作业入口（``*``-async 提交 + ``job.*`` 查询）的 CLI 面。

"""这一组钉住"提交完走人"这条入口：

1. ``dedupe.clean-async`` / ``trash.empty-async`` **立刻**返回作业快照
   （``job_id`` / ``state``），不占着连接等活干完；
2. ``job.status`` 查一个具体的作业；不认识的 id 是 ``bad_request``；
3. ``job.list`` 带 ``counts`` 与状态过滤；
4. ``job.wait`` 阻塞等它结束，并且**把作业自己的进度转成进度帧**（不然这条
   连接会静默到客户端超时）——两条入口在这里合流；
5. 没有 ``job_service`` 的装配：async 入口报一条清楚的错，sync 入口照常。
"""

from __future__ import annotations

import threading

import pytest

from albuswall.cli.command import CommandRegistry
from albuswall.cli.command.dispatcher import Dispatcher
from albuswall.cli.commands import dedupe as dedupe_commands
from albuswall.cli.commands import job as job_commands
from albuswall.cli.commands import trash as trash_commands
from albuswall.cli.progress import Reporter, use as use_progress
from albuswall.core import Container
from albuswall.infrastructure.job import JobService, JobState

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 工具：假服务 + 一张注册表
# --------------------------------------------------------------------------- #
class _FakeDedupe:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def clean(self, source_ids=None, *, dry_run=False, limit=None,
              progress=None):
        self.calls.append({"sources": source_ids, "limit": limit})
        if progress is not None:
            progress(label="送进回收站", current=1, total=1)
        return {"trashed": 1}


class _FakeTrash:
    def __init__(self) -> None:
        self.emptied = 0

    def empty_trash(self, *, progress=None):
        self.emptied += 1
        if progress is not None:
            progress(label="清空回收站", current=1, total=1)
        return {"purged": ()}


def _registry(*, with_jobs: bool = True):
    container = Container()
    dedupe_service = _FakeDedupe()
    trash_service = _FakeTrash()
    jobs = JobService() if with_jobs else None
    container.set("dedupe_service", dedupe_service)
    container.set("trash_service", trash_service)
    container.set("trash_cleanup_scheduler", object())
    container.set("asset_ops_service", object())
    if with_jobs:
        container.set("job_service", jobs)

    registry = CommandRegistry()
    dedupe_commands.setup(registry, container)
    trash_commands.setup(registry, container)
    if with_jobs:
        job_commands.setup(registry, container)
    registry.freeze()
    return registry, jobs, dedupe_service, trash_service


def _call(registry, name, args=None, kwargs=None):
    return Dispatcher(registry).dispatch(name, args or [], kwargs or {})


def _wait(registry, job_id, timeout=5.0):
    """``job status <id>``（``job_id`` 是位置参数，不是选项）。"""
    snapshot = _call(registry, "job.status", args=[job_id])
    assert snapshot["job_id"] == job_id
    return snapshot


# --------------------------------------------------------------------------- #
# 提交：立刻拿到 job_id
# --------------------------------------------------------------------------- #
def test_clean_async_returns_a_job_snapshot_immediately():
    registry, _jobs, dedupe_service, _trash = _registry()

    snapshot = _call(
        registry, "dedupe.clean-async", kwargs={"source_id": 3, "limit": 50},
    )

    assert snapshot["job_id"]
    assert snapshot["label"] == "dedupe.clean"
    # 假服务跑得极快，可能已经结束了 —— 这条只要求"立刻给了句柄"
    assert snapshot["state"] in (
        JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED,
    )
    assert snapshot["params"] == {"source_id": 3, "limit": 50}


def test_clean_async_runs_the_same_clean_as_the_sync_entry():
    registry, jobs, dedupe_service, _trash = _registry()

    snapshot = _call(
        registry, "dedupe.clean-async", kwargs={"source_id": 3, "limit": 50},
    )
    jobs.wait(snapshot["job_id"], timeout=5)

    done = _wait(registry, snapshot["job_id"])
    assert done["state"] == JobState.SUCCEEDED
    assert done["result"] == {"trashed": 1}
    assert dedupe_service.calls == [{"sources": [3], "limit": 50}]
    # 作业里的进度也记下来了（"中途查看状态"看到的就是它）
    assert done["progress"]["label"] == "送进回收站"


def test_empty_trash_async_submits_a_job():
    registry, jobs, _dedupe, trash_service = _registry()

    snapshot = _call(registry, "trash.empty-async")
    jobs.wait(snapshot["job_id"], timeout=5)

    done = _wait(registry, snapshot["job_id"])
    assert done["state"] == JobState.SUCCEEDED
    assert done["label"] == "trash.empty"
    assert trash_service.emptied == 1


def test_the_async_commands_need_the_job_service():
    """最小装配（没有 job_service）：async 入口报清楚，sync 入口照常。"""
    from albuswall.cli.command.exceptions import BadRequest

    registry, _jobs, _dedupe, _trash = _registry(with_jobs=False)

    with pytest.raises(BadRequest) as caught:
        _call(registry, "dedupe.clean-async")
    assert "job_service" in str(caught.value)

    with pytest.raises(BadRequest):
        _call(registry, "trash.empty-async")


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def test_job_list_reports_counts_and_items():
    registry, jobs, _dedupe, _trash = _registry()
    snapshot = _call(registry, "dedupe.clean-async")
    jobs.wait(snapshot["job_id"], timeout=5)

    payload = _call(registry, "job.list")

    assert payload["counts"]["total"] == 1
    assert payload["counts"]["succeeded"] == 1
    assert [item["job_id"] for item in payload["items"]] == [snapshot["job_id"]]
    # 列表给"有哪些作业、跑到哪了"，完整结果留给 job status（否则一张表被撑爆）
    row = payload["items"][0]
    assert "result" not in row and "params" not in row
    assert row["state"] == JobState.SUCCEEDED


def test_job_list_filters_by_state_and_validates_it():
    from albuswall.cli.command.exceptions import ArgumentBindingError

    registry, jobs, _dedupe, _trash = _registry()
    snapshot = _call(registry, "dedupe.clean-async")
    jobs.wait(snapshot["job_id"], timeout=5)

    running = _call(registry, "job.list", kwargs={"state": "running"})
    assert running["items"] == []

    # 写错的状态名是**用法错误**（Param.choices 在绑定层就拦住，exit 64）
    with pytest.raises(ArgumentBindingError):
        _call(registry, "job.list", kwargs={"state": "nope"})


def test_job_status_of_an_unknown_id_is_a_bad_request():
    from albuswall.cli.command.exceptions import BadRequest

    registry, _jobs, _dedupe, _trash = _registry()

    with pytest.raises(BadRequest) as caught:
        _call(registry, "job.status", args=["nope"])
    assert "no job" in str(caught.value)


# --------------------------------------------------------------------------- #
# 等待（阻塞 + 转播进度）
# --------------------------------------------------------------------------- #
def test_job_wait_returns_the_finished_snapshot():
    registry, jobs, _dedupe, _trash = _registry()
    snapshot = _call(registry, "dedupe.clean-async")
    jobs.wait(snapshot["job_id"], timeout=5)

    done = _call(registry, "job.wait", args=[snapshot["job_id"]])

    assert done["state"] == JobState.SUCCEEDED
    assert done["result"] == {"trashed": 1}
    assert "timed_out" not in done


def test_job_wait_rebroadcasts_the_job_progress_as_progress_frames():
    """阻塞等待期间把作业的进度转出去（否则连接会静默到客户端超时）。"""
    registry, jobs, _dedupe, _trash = _registry()
    release = threading.Event()
    started = threading.Event()

    def body(progress):
        progress(label="同步组与标签", current=2, total=9, message="组 2/9")
        started.set()
        release.wait(5)
        return {"ok": True}

    snapshot = jobs.submit("demo", body)
    assert started.wait(5)

    frames: list = []
    releaser = threading.Thread(
        target=lambda: (release.wait(5), None)[1], daemon=True,
    )
    releaser.start()
    # 让它晚一点才结束：等的过程里应该有进度帧出去
    threading.Timer(0.3, release.set).start()
    with use_progress(Reporter(frames.append)):
        done = _call(
            registry, "job.wait",
            args=[snapshot.job_id], kwargs={"timeout": 5},
        )

    assert done["state"] == JobState.SUCCEEDED
    assert frames, "job.wait 必须把进度帧转出去（否则客户端 5 秒就超时）"
    assert all(f["label"] == "同步组与标签" for f in frames)
    # 首帧是"换阶段"那条（current=0），之后才是带计数的进度帧
    assert any(f["current"] == 2 and f["total"] == 9 for f in frames)


def test_job_wait_times_out_without_raising():
    registry, jobs, _dedupe, _trash = _registry()
    release = threading.Event()

    snapshot = jobs.submit("slow", lambda progress: release.wait(5))
    try:
        with use_progress(Reporter(None)):
            payload = _call(
                registry, "job.wait",
                args=[snapshot.job_id], kwargs={"timeout": 0.1},
            )
            assert payload["terminal"] is False       # "还在跑"不是错误
        assert payload["timed_out"] is True
    finally:
        release.set()
        jobs.wait(snapshot.job_id, timeout=5)


# --------------------------------------------------------------------------- #
# 注册面
# --------------------------------------------------------------------------- #
def test_the_job_domain_exposes_its_three_commands():
    registry, _jobs, _dedupe, _trash = _registry()
    names = set(registry.names(include_hidden=True, subject=frozenset({"admin"})))

    assert {"job", "job.list", "job.status", "job.wait"} <= names
    assert {"dedupe.clean-async", "trash.empty-async"} <= names
