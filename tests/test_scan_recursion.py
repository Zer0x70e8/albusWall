# test_scan_recursion: ``subfolder_recursion`` / ``subfolder_recursion_depth`` 真的生效。

"""背景

两列从建表就在 ``ingest_source`` 里，DTO / GUI / schema 注释也都写着"是否递归
子目录 / 递归深度"，但扫描链路**从来没有读过它们** ——
``SourceExecutor._collect_candidate_paths`` 恒调
``iter_files_depth_first(source_path, include_dirs=False)``（``max_depth=None``），
于是"关掉递归"的源照样把整棵子树扫进来，深度也形同虚设。

这一组押两件事：

1. :meth:`SourceExecutor.scan_max_depth` 的三档映射
   （关 → 0，开+不限 → None，开+N → N）；
2. 深度真的传到了目录遍历上：0 只看源目录下的文件，N 只往下 N 层。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from albuswall.service.source.runtime.executor import SourceExecutor

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _executor(col: bool, depth: int | None, source_id: int = 7):
    """只带 ``source`` 的执行器：``scan_max_depth`` 不碰其它依赖。"""
    executor = SourceExecutor.__new__(SourceExecutor)
    executor.source = SimpleNamespace(
        id=source_id,
        subfolder_recursion=col,
        subfolder_recursion_depth=depth,
    )
    return executor


def _tree(root: Path) -> Path:
    (root / "a.jpg").write_bytes(b"x")
    (root / "sub").mkdir()
    (root / "sub" / "b.jpg").write_bytes(b"x")
    (root / "sub" / "deep").mkdir()
    (root / "sub" / "deep" / "c.jpg").write_bytes(b"x")
    return root


# --------------------------------------------------------------------------- #
# 1. 三档映射
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("enabled", "depth", "expected"), [
    (False, None, 0),      # 关：只看源目录下的文件
    (False, 3, 0),         # 关掉时深度不起作用
    (True, None, None),    # 开 + 不限
    (True, 0, 0),          # 开但深度 0 == 不往里走
    (True, 2, 2),
    (True, "3", 3),        # 读路径容错：字符串也行
])
def test_scan_max_depth_maps_the_two_columns(
        enabled: bool, depth, expected):
    assert _executor(enabled, depth).scan_max_depth() == expected


def test_a_garbage_depth_falls_back_to_unlimited():
    """脏数据不该让扫描失败（读路径容错）。"""
    assert _executor(True, "abc").scan_max_depth() is None
    assert _executor(True, -5).scan_max_depth() == 0


# --------------------------------------------------------------------------- #
# 2. 深度真的用在遍历上
# --------------------------------------------------------------------------- #
def test_depth_zero_sees_only_the_top_level(tmp_path: Path):
    root = _tree(tmp_path)

    found = SourceExecutor._collect_candidate_paths(
        root, ["*.jpg"], max_depth=0)

    assert found == ["a.jpg"]


def test_depth_one_descends_exactly_one_level(tmp_path: Path):
    root = _tree(tmp_path)

    found = SourceExecutor._collect_candidate_paths(
        root, ["*.jpg"], max_depth=1)

    assert sorted(found) == ["a.jpg", "sub/b.jpg"]


def test_depth_two_reaches_the_second_level(tmp_path: Path):
    root = _tree(tmp_path)

    found = SourceExecutor._collect_candidate_paths(
        root, ["*.jpg"], max_depth=2)

    assert sorted(found) == ["a.jpg", "sub/b.jpg", "sub/deep/c.jpg"]


def test_unlimited_depth_walks_the_whole_tree(tmp_path: Path):
    root = _tree(tmp_path)

    found = SourceExecutor._collect_candidate_paths(
        root, ["*.jpg"], max_depth=None)

    assert sorted(found) == ["a.jpg", "sub/b.jpg", "sub/deep/c.jpg"]


def test_empty_globs_still_match_nothing(tmp_path: Path):
    """显式空规则 = 不导入任何文件（与深度无关）。"""
    root = _tree(tmp_path)

    assert SourceExecutor._collect_candidate_paths(
        root, [], max_depth=None) == []
