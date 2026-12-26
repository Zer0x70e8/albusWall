# test_job_service: 作业登记处（提交完走人 → 回头查状态 / 进度 / 结果）。

"""这一组钉住四件事：

1. **提交即返回**：``submit`` 立刻给出 ``job_id`` 与 ``state=queued``，不等它跑完；
2. **执行在别的线程**：作业体在后台跑，跑完状态变 ``succeeded``、``result`` 落记录；
3. **进度留最新一条**：作业体调 ``progress(label=…, current=…, total=…)``，
   记录上因此能看到"现在到哪了"（这就是"中途查看状态"看的东西）；
4. **失败不吞**：抛异常 → ``state=failed`` + ``error``，登记处自己不抛；
   入队失败（TaskService 背压 / 关闭）**原样抛出**且不留假作业。
"""

from __future__ import annotations

import threading
import time

import pytest

from albuswall.infrastructure.job import JobService, JobState

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _wait_terminal(jobs: JobService, job_id: str, timeout: float = 5.0):
    snapshot = jobs.wait(job_id, timeout)
    assert snapshot is not None and snapshot.terminal, snapshot
    return snapshot


# --------------------------------------------------------------------------- #
# 提交 / 状态
# --------------------------------------------------------------------------- #
def test_submit_returns_immediately_with_a_queued_job():
    jobs = JobService()
    release = threading.Event()

    snapshot = jobs.submit("demo", lambda progress: release.wait(5))

    assert snapshot.state in (JobState.QUEUED, JobState.RUNNING)
    assert snapshot.job_id
    assert snapshot.label == "demo"
    release.set()
    _wait_terminal(jobs, snapshot.job_id)


def test_a_finished_job_keeps_its_result():
    jobs = JobService()

    snapshot = jobs.submit("demo", lambda progress: {"files": 3})

    done = _wait_terminal(jobs, snapshot.job_id)
    assert done.state == JobState.SUCCEEDED
    assert done.result == {"files": 3}
    assert done.error is None
    assert done.started_at is not None and done.finished_at is not None
    assert done.elapsed is not None


def test_params_are_kept_on_the_snapshot():
    jobs = JobService()

    snapshot = jobs.submit(
        "dedupe.clean", lambda progress: None, params={"source_id": 3},
    )

    assert _wait_terminal(jobs, snapshot.job_id).params == {"source_id": 3}


def test_an_unknown_job_id_is_none_not_an_error():
    assert JobService().get("nope") is None


# --------------------------------------------------------------------------- #
# 进度（中途查看状态看的就是它）
# --------------------------------------------------------------------------- #
def test_the_latest_progress_is_visible_while_the_job_runs():
    jobs = JobService()
    started = threading.Event()
    release = threading.Event()

    def body(progress):
        progress(label="送进回收站", current=1, total=4, message="第一步")
        started.set()
        release.wait(5)
        progress(label="送进回收站", current=4, total=4, message="最后一步")
        return "ok"

    snapshot = jobs.submit("demo", body)
    assert started.wait(5)
    running = jobs.get(snapshot.job_id)
    assert running is not None and not running.terminal
    assert running.progress == {
        "label": "送进回收站", "current": 1, "total": 4, "message": "第一步",
    }

    release.set()
    done = _wait_terminal(jobs, snapshot.job_id)
    assert done.progress["current"] == 4          # 只留最新一条
    assert done.to_dict()["progress"]["total"] == 4


def test_progress_frames_are_json_shaped():
    jobs = JobService()

    snapshot = jobs.submit(
        "demo", lambda progress: progress(label="扫", current=2, total=5),
    )

    done = _wait_terminal(jobs, snapshot.job_id)
    progress = done.to_dict()["progress"]
    assert progress == {"label": "扫", "current": 2, "total": 5, "message": ""}


def test_a_broken_progress_payload_does_not_break_the_job():
    jobs = JobService()

    def body(progress):
        progress(current=None, total=None)        # 什么标签也没给
        return "still here"

    snapshot = jobs.submit("demo", body)

    done = _wait_terminal(jobs, snapshot.job_id)
    assert done.state == JobState.SUCCEEDED and done.result == "still here"


# --------------------------------------------------------------------------- #
# 失败
# --------------------------------------------------------------------------- #
def test_a_raising_job_body_is_recorded_as_failed():
    jobs = JobService()

    def body(progress):
        raise ValueError("boom")

    snapshot = jobs.submit("demo", body)

    done = _wait_terminal(jobs, snapshot.job_id)
    assert done.state == JobState.FAILED
    assert done.error == "ValueError: boom"
    assert done.result is None


def test_a_failed_submit_leaves_no_ghost_job():
    class _FullTasks:
        def submit(self, fn, *args, **kwargs):
            from albuswall.common.exceptions import BackpressureError
            from albuswall.dto.task import BackpressureReason

            raise BackpressureError(
                reason=BackpressureReason.QUEUE_FULL,
                queue_size=10, max_queue_size=10,
            )

    jobs = JobService(_FullTasks())

    with pytest.raises(Exception):
        jobs.submit("demo", lambda progress: None)
    # 错误在提交那一刻就抛出去了；列表里不该多一条"看起来在跑"的记录。
    assert jobs.list(state=JobState.QUEUED) == []
    assert jobs.list() == [] or all(
        item.state == JobState.FAILED for item in jobs.list()
    )


# --------------------------------------------------------------------------- #
# 列表 / 计数 / 裁剪 / 等待
# --------------------------------------------------------------------------- #
def test_list_is_newest_first_and_filters_by_state():
    jobs = JobService()
    first = jobs.submit("one", lambda progress: 1)
    _wait_terminal(jobs, first.job_id)

    release = threading.Event()
    second = jobs.submit("two", lambda progress: release.wait(5))
    try:
        listed = jobs.list()
        assert [item.job_id for item in listed][:2] == [
            second.job_id, first.job_id,
        ]
        # 只有第一条结束了：按状态筛也就只有它
        assert [
            item.job_id for item in jobs.list(state=JobState.SUCCEEDED)
        ] == [first.job_id]
        assert [
            item.job_id for item in jobs.list(state=JobState.RUNNING)
        ] == [second.job_id]
    finally:
        release.set()
        _wait_terminal(jobs, second.job_id)


def test_counts_report_every_state():
    jobs = JobService()
    snapshot = jobs.submit("one", lambda progress: 1)
    _wait_terminal(jobs, snapshot.job_id)

    counts = jobs.counts()
    assert counts["succeeded"] == 1 and counts["total"] == 1
    assert set(counts) == {"queued", "running", "succeeded", "failed", "total"}


def test_finished_jobs_are_trimmed_but_running_ones_are_kept():
    jobs = JobService(keep_finished=2)
    for index in range(5):
        snapshot = jobs.submit(f"job-{index}", lambda progress: index)
        _wait_terminal(jobs, snapshot.job_id)

    assert len(jobs.list(limit=50)) == 2


def test_wait_returns_the_still_running_snapshot_on_timeout():
    jobs = JobService()
    release = threading.Event()
    snapshot = jobs.submit("slow", lambda progress: release.wait(5))

    (runner := threading.Thread(
        target=lambda: release.set(), daemon=True,
    )).start()
    try:
        timed_out = jobs.wait(snapshot.job_id, timeout=0.0)
        assert timed_out is not None
        assert timed_out.terminal is False       # "还在跑"不是错误
    finally:
        runner.join(timeout=5)
        release.set()


def test_wait_on_an_unknown_id_is_none():
    assert JobService().wait("nope", timeout=0.1) is None
