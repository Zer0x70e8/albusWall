#
"""文件系统原语。

与领域无关：不认识的「缩略图」「图片」等概念，只处理路径与字节。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable

from albuswall1.infrastructure.platform import system
from albuswall1.log import getLogger

_logger = getLogger(__name__)


def atomic_write(
        dest: str | Path,
        writer: Callable[[Path], None],
        *,
        mode: int | None = None,
        fsync: bool = False,
        follow_symlink: bool = True,
        tmp_suffix: str | None = None,
) -> None:
    """原子写入：writer 写临时文件，成功后 os.replace 到 dest。

    契约：
      - 自动创建 dest 的父目录
      - 临时文件与 dest 同目录，保证 os.replace 不跨文件系统
      - writer 抛异常、或 os.replace 失败时，尽力清理临时文件
      - 成功返回后 dest 一定是完整内容，绝不会出现半截文件

    Args:
        dest: 目标路径
        writer: 接收临时路径、负责写入内容的回调。
                抛出的任何异常都会传播给调用方。
        mode: 非 ``None`` 时把临时文件 ``chmod`` 成这个权限再 ``replace``。
            ``replace`` 只搬 inode，不会改权限，所以「保留 0600」只能在这一步
            做（``mkstemp`` 的 0600 也不会被自动沿用）。
        fsync: ``True`` 时对落盘内容与父目录各做一次 ``os.fsync``。
            ``writer`` 自己持有文件句柄，本函数拿不到，因此是**重新打开**临时
            文件做 sync（只读句柄即可，Linux 上 fsync 不要求写权限）；父目录的
            sync 是 best-effort——有的文件系统 / 平台根本不支持。
        follow_symlink: ``True``（默认，与改前一致）时，若 ``dest`` 本身是符号
            链接则**顺着链接写到真实目标**，链接本身保留；``False`` 时不解析
            ``dest``，直接写到 ``dest`` 这个路径（调用方保证它已经是真实目标，
            例如 ``textstore`` 在读过盘之后自己 ``resolve()`` 过一次）。
        tmp_suffix: 追加到临时文件名末尾的后缀（测试 / 调试时用来确认「同一个
            dest 的临时名可区分」）。``None`` 时保持原命名。
    """

    dest = Path(dest)

    # 链接：默认顺着链接写真实目标（否则 os.replace 会把链接本身替换成普通
    # 文件——用户配好的软链就断了）。follow_symlink=False 时完全信任调用方。
    if follow_symlink and dest.is_symlink():
        dest = dest.resolve()

    dest.parent.mkdir(parents=True, exist_ok=True)

    # 同目录 + pid + tid 后缀，避免并发写同一 dest 时互相覆盖临时文件
    stem = f".{dest.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp = dest.with_name(stem + (tmp_suffix or ""))

    committed = False
    try:
        writer(tmp)
        if mode is not None:
            os.chmod(tmp, mode)
        if fsync:
            _fsync_file(tmp)
        os.replace(tmp, dest)
        committed = True
        if fsync:
            _fsync_dir(dest.parent)
    finally:
        if not committed and tmp.exists():
            try:
                tmp.unlink()
            except OSError as exc:
                _logger.warning("failed to remove temp file %s: %s", tmp, exc)


def _fsync_file(path: Path) -> None:
    """把临时文件的内容刷到盘上（``writer`` 已关闭句柄，这里重新打开）。"""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    """把目录项刷到盘上，best-effort：不支持就当作成功。

    Windows 上目录根本打不开（``os.open`` 对目录报 ``EACCES``），所以先按
    平台判定直接跳过——不去制造一个「打开失败再吞掉」的异常。判定统一走
    ``infrastructure.platform.system``，不在这里另写一份 ``sys.platform``。
    """
    if not system.is_posix():
        _logger.debug("skip directory fsync for %s: unsupported on %s",
                      path, system.current())
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:  # 权限 / 不支持 O_DIRECTORY 的旧内核
        _logger.debug("skip directory fsync for %s: %s", path, exc)
        return
    try:
        os.fsync(fd)
    except OSError as exc:  # 某些文件系统（网络盘）不支持
        _logger.debug("directory fsync failed for %s: %s", path, exc)
    finally:
        os.close(fd)


def atomic_write_bytes(dest: str | Path, data: bytes) -> None:
    """``atomic_write`` 的 bytes 便利封装。"""

    def _write(p: Path) -> None:
        with open(p, "wb") as f:
            f.write(data)

    atomic_write(dest, _write)
