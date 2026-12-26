# test_thumbnail_request: 「缩略图文件没了要能重建」—— `request_bulk` 的"已齐"判据。

"""背景（真机踩到的）

把 ``~/.cache/thumbnails`` 清掉之后，整个库的缩略图再也出不来：

* 库里 12,608 条资产的 ``thumb_*_path`` 列还指着老路径（DB 里"齐了"）；
* ``request_bulk`` 的 ``_paths_complete`` 只看 DB 路径非空 → 判定"不用排任务"
  → ``continue``；
* 于是任务永远不排，``_all_valid``（那个会看磁盘的）根本走不到；
* Web 每次 ``GET /api/assets/{uuid}/thumbnail`` 都 404，前端退避重试的每一次
  还是 404（日志里那种几千条 404 就是这个）。

这一组押两件事：

1. 路径齐了但**文件不在盘上** → 必须排任务（重建）；
2. 路径齐了且**文件在盘上** → 不排任务（不白干活）。
"""

from __future__ import annotations

from concurrent.futures import Future

import pytest

from albuswall.common.enums import ThumbSpec
from albuswall.dto.thumbnail.paths import ThumbnailPaths
from albuswall.service.thumbnail.service import ThumbnailService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


class _Task:
    """只记下被提交了几次（``submit_by_uuid`` 只要一个带 ``add_done_callback`` 的 future）。"""

    def __init__(self) -> None:
        self.submitted: list[str] = []

    def submit(self, fn, asset_uuid, visibility=None, **kwargs):
        self.submitted.append(str(asset_uuid))
        future: Future = Future()
        future.set_result(None)
        return future


class _Repo:
    def __init__(self, paths: ThumbnailPaths) -> None:
        self._paths = paths

    def get_paths(self, _asset_uuid):
        return self._paths

    def get_paths_bulk(self, uuids):
        return {str(u): self._paths for u in uuids}


def _paths(base: str, rel: str) -> ThumbnailPaths:
    return ThumbnailPaths(
        base=base, small=f"normal/{rel}", medium=f"x-large/{rel}",
        large=f"xx-large/{rel}",
    )


def _service(accounted: ThumbnailPaths) -> tuple[ThumbnailService, _Task]:
    task = _Task()
    return ThumbnailService(task, _Repo(accounted), None), task


def test_a_missing_thumbnail_file_gets_a_new_task(tmp_path):
    """DB 里路径齐全、但盘上没有文件 → 必须重建（这就是清缓存后的症状）。"""
    paths = _paths(str(tmp_path), "a.png")
    service, task = _service(paths)

    assert service.request_bulk(["a1"]) == 1
    assert task.submitted == ["a1"]


def test_a_thumbnail_that_really_is_on_disk_is_not_rebuilt(tmp_path):
    """三档文件都在盘上 → 不排任务。"""
    paths = _paths(str(tmp_path), "a.png")
    for rel in (paths.small, paths.medium, paths.large):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"x")
    service, task = _service(paths)

    assert service.request_bulk(["a1"]) == 0
    assert task.submitted == []


def test_only_the_missing_spec_rebuilds_the_asset(tmp_path):
    """缺一档也算缺（三档要一起重出，别只盯着 small）。"""
    paths = _paths(str(tmp_path), "a.png")
    for rel in (paths.small, paths.medium):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"x")
    service, task = _service(paths)

    assert service.request_bulk(["a1"]) == 1
    assert task.submitted == ["a1"]


def test_the_web_path_uses_request_not_the_whole_batch(tmp_path):
    """Web 的 404 分支走 ``request(uuid, limit=1)``：一张 404 只排它自己。"""
    paths = _paths(str(tmp_path), "a.png")
    service, task = _service(paths)

    assert service.request("a1") is True
    assert task.submitted == ["a1"]
