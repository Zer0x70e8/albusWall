#
"""``infrastructure.fs.atomic_write`` 的扩展参数与**零回归**。

新参数（``mode`` / ``fsync`` / ``follow_symlink`` / ``tmp_suffix``）全部有默认
值，默认值等于改前的行为——所以第一组用例专门盯「旧签名调用不改变语义」，
后面几组才逐个验证新参数。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from albuswall.infrastructure import fs
from albuswall.infrastructure.fs import atomic_write, atomic_write_bytes


def _write_text(p: Path, text: str) -> None:
    with p.open("w", encoding="utf-8") as handle:
        handle.write(text)


# ==================== 旧签名零回归 ====================

def test_old_signature_still_works(tmp_path):
    target = tmp_path / "a.txt"

    atomic_write(target, lambda p: _write_text(p, "hello"))

    assert target.read_text(encoding="utf-8") == "hello"


def test_old_signature_overwrites_existing_file(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")

    atomic_write(target, lambda p: _write_text(p, "new"))

    assert target.read_text(encoding="utf-8") == "new"


def test_old_signature_creates_parent_directory(tmp_path):
    target = tmp_path / "deep" / "dir" / "a.txt"

    atomic_write(target, lambda p: _write_text(p, "x"))

    assert target.read_text(encoding="utf-8") == "x"


def test_atomic_write_bytes_unchanged(tmp_path):
    target = tmp_path / "a.bin"

    atomic_write_bytes(target, b"\x00\x01")

    assert target.read_bytes() == b"\x00\x01"


def test_thumbnail_style_call_is_unaffected(tmp_path):
    """``service/thumbnail/storage.py`` 的调用形态：只传 dest + writer。"""
    target = tmp_path / "thumb.png"
    payload = b"PNG"

    def _save(path: Path) -> None:  # 模拟 prepared.save(path, format="PNG")
        path.write_bytes(payload)

    atomic_write(target, _save)

    assert target.read_bytes() == payload


def test_no_leftover_temp_files_on_success(tmp_path):
    target = tmp_path / "a.txt"
    atomic_write(target, lambda p: _write_text(p, "x"))

    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


# ==================== writer 失败 ====================

def test_writer_exception_leaves_no_residue(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("keep", encoding="utf-8")

    def _boom(p: Path) -> None:
        _write_text(p, "half")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        atomic_write(target, _boom)

    assert target.read_text(encoding="utf-8") == "keep"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


# ==================== mode ====================

def test_mode_is_applied_before_replace(tmp_path):
    target = tmp_path / "secret.txt"

    atomic_write(target, lambda p: _write_text(p, "s"), mode=0o600)

    assert target.stat().st_mode & 0o7777 == 0o600


def test_mode_none_keeps_default_permissions(tmp_path):
    target = tmp_path / "a.txt"

    atomic_write(target, lambda p: _write_text(p, "s"))

    assert target.stat().st_mode & 0o7777 != 0o600


# ==================== fsync ====================

def test_fsync_syncs_file_and_directory(tmp_path, monkeypatch):
    target = tmp_path / "a.txt"
    calls: list[int] = []
    real_fsync = os.fsync

    def _spy(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy)

    atomic_write(target, lambda p: _write_text(p, "x"), fsync=True)

    assert len(calls) >= 2  # 临时文件 + 父目录


def test_fsync_disabled_by_default(tmp_path, monkeypatch):
    target = tmp_path / "a.txt"
    calls: list[int] = []

    monkeypatch.setattr(os, "fsync", lambda fd: calls.append(fd))

    atomic_write(target, lambda p: _write_text(p, "x"))

    assert calls == []


# ==================== follow_symlink ====================

def test_follow_symlink_default_writes_through_the_link(tmp_path):
    real = tmp_path / "real.txt"
    real.write_text("old", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    atomic_write(link, lambda p: _write_text(p, "new"))

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "new"
    assert os.readlink(link) == str(real)


def test_follow_symlink_false_writes_the_given_path(tmp_path):
    """``follow_symlink=False`` 时不解析：传给它的路径是什么就写什么。

    （调用方负责先 ``resolve()``；``textstore`` 就是这么用的，所以链接不会
    断。这里故意传链接本身，验证「不解析」这个语义。）
    """
    real = tmp_path / "real.txt"
    real.write_text("old", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    atomic_write(link, lambda p: _write_text(p, "new"), follow_symlink=False)

    assert not link.is_symlink()
    assert link.read_text(encoding="utf-8") == "new"
    assert real.read_text(encoding="utf-8") == "old"


def test_follow_symlink_false_with_resolved_target_keeps_link(tmp_path):
    real = tmp_path / "real.txt"
    real.write_text("old", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    atomic_write(real.resolve(), lambda p: _write_text(p, "new"), follow_symlink=False)

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "new"


# ==================== 临时文件名 ====================

def test_temp_name_is_unique_per_thread(tmp_path):
    target = tmp_path / "a.txt"
    seen: list[str] = []
    lock = threading.Lock()

    def _writer(p: Path) -> None:
        with lock:
            seen.append(p.name)
        _write_text(p, "x")

    threads = [
        threading.Thread(target=atomic_write, args=(target, _writer))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(seen) == 2
    assert seen[0] != seen[1]


def test_tmp_suffix_is_appended(tmp_path):
    target = tmp_path / "a.txt"
    seen: list[str] = []

    atomic_write(
        target,
        lambda p: (seen.append(p.name), _write_text(p, "x"))[1],
        tmp_suffix=".probe",
    )

    assert seen[0].endswith(".probe")
    assert target.read_text(encoding="utf-8") == "x"


def test_temp_name_stays_in_same_directory(tmp_path):
    target = tmp_path / "sub" / "a.txt"
    seen: list[Path] = []

    atomic_write(target, lambda p: (seen.append(p), _write_text(p, "x"))[1])

    assert seen[0].parent == target.parent


# ==================== 目录 fsync 的 best-effort ====================

def test_directory_fsync_failure_is_swallowed(tmp_path, monkeypatch):
    """父目录 fsync 失败不能把已经成功的写入变成异常。"""
    target = tmp_path / "a.txt"
    real_fsync = os.fsync
    state = {"calls": 0}

    def _flaky(fd: int) -> None:
        state["calls"] += 1
        if state["calls"] > 1:  # 第 1 次是临时文件，第 2 次是父目录
            raise OSError("no dir fsync here")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _flaky)

    atomic_write(target, lambda p: _write_text(p, "x"), fsync=True)

    assert state["calls"] >= 2
    assert target.read_text(encoding="utf-8") == "x"


def test_fsync_dir_on_unopenable_directory_is_swallowed(tmp_path):
    """目录根本打不开（Windows / 网络盘）时也只是 best-effort。"""
    fs._fsync_dir(tmp_path / "does-not-exist")


def test_fs_module_exposes_only_one_atomic_write():
    """不再新建 ``_atomic.py``：原子写只有这一份实现。"""
    assert callable(fs.atomic_write)
    assert not (Path(fs.__file__).parent / "_atomic.py").exists()
