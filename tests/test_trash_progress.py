# test_trash_progress: 回收站清理循环的进度上报（多段回传的出站端）。

"""``TrashService`` 的两个长命令（``empty_trash`` / ``cleanup_expired``）共用
``_purge_loop``：每清完一批报一条进度。

这里只钉两件事（其余行为在 ``service/asset/trash`` 的既有测试口径里）：

1. 每批报一条，``total`` 取开跑时的计数快照，``current`` 累计**实际删除**数；
2. 不给进度出口（``progress=None``）时行为完全不变 —— 进度是旁支。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

import albuswall.service.asset.trash.service as trash_service
from albuswall.dto.trash import PurgeCandidate
from albuswall.service.asset.trash.service import TrashService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture(autouse=True)
def small_batches(monkeypatch):
    """把每批配额压到 2：不然 500 条一批，两批的假数据第一轮就被判"到底了"。"""
    monkeypatch.setattr(trash_service, "PURGE_BATCH_SIZE", 2)


def _candidate(index: int) -> PurgeCandidate:
    return PurgeCandidate(
        id=index,
        uuid=uuid4(),
        source_id=1,
        file_path=f"dir/file{index}.png",
        thumb_path=None,
        thumb_small_path=None,
        thumb_medium_path=None,
        thumb_large_path=None,
    )


class _FakeTrashRepo:
    """两批候选：第一批 2 条、第二批 1 条（都不足 ``PURGE_BATCH_SIZE`` 才收尾）。"""

    def __init__(self, batches):
        self._batches = list(batches)
        self.purged: list[int] = []

    def find_any_deleted(self, limit: int):
        return self._batches.pop(0) if self._batches else []

    def find_expired(self, cutoff_iso: str, limit: int):
        return self._batches.pop(0) if self._batches else []

    def purge_batch(self, ids):
        self.purged.extend(ids)
        return list(ids)

    def count_deleted(self) -> int:
        return 3


class _FakeStateRepo:
    """水位线状态：只有 ``get`` / ``update`` 两个方法（``cleanup_expired`` 用到）。"""

    def __init__(self) -> None:
        self._row = SimpleNamespace(
            last_observed_at=datetime.now(timezone.utc).isoformat(),
        )

    def get(self):
        return self._row

    def update(self, **fields):
        self._row = SimpleNamespace(**{**vars(self._row), **fields})


def _service(batches) -> TrashService:
    repo = _FakeTrashRepo(batches)
    service = TrashService(
        repo, _FakeStateRepo(),
        clock=lambda: datetime.now(timezone.utc),
    )
    # 缩略图删除是另一条链（磁盘），这里不测
    service._delete_thumb_files = lambda _cand: None       # noqa: SLF001
    service._notify_purged = lambda _uuids: None           # noqa: SLF001
    return service


def test_empty_trash_reports_one_frame_per_batch_with_a_running_total():
    service = _service([[_candidate(1), _candidate(2)], [_candidate(3)]])
    frames: list = []

    report = service.empty_trash(progress=lambda **kw: frames.append(kw))

    assert len(report.purged) == 3
    assert [f["current"] for f in frames] == [2, 3]
    assert all(f["total"] == 3 for f in frames)
    assert all(f["label"] == "清空回收站" for f in frames)


def test_cleanup_expired_reports_its_own_label():
    """两个入口共用循环，标签按调用方区分（进度条上能看出是谁在跑）。"""
    service = _service([[_candidate(1), _candidate(2)], [_candidate(3)]])
    frames: list = []

    service.cleanup_expired(progress=lambda **kw: frames.append(kw))

    assert [f["label"] for f in frames] == ["清理过期项", "清理过期项"]


def test_without_a_progress_callback_the_loop_is_unchanged():
    service = _service([[_candidate(1), _candidate(2)], [_candidate(3)]])

    report = service.empty_trash()

    assert len(report.purged) == 3
    assert report.completed is True


def test_a_broken_progress_callback_cannot_break_the_purge():
    """出口抛异常：清理照常把三批删完，异常不外泄。"""
    service = _service([[_candidate(1), _candidate(2)], [_candidate(3)]])

    def boom(**_kwargs):
        raise RuntimeError("terminal went away")

    report = service.empty_trash(progress=boom)

    assert len(report.purged) == 3
    assert report.completed is True
