# -*- coding: utf-8 -*-
"""私有资源：目录/文件权限、小密钥文件、端点清理。

这些操作的**平台差异**全在权限上，所以集中在这里：

* POSIX：``chmod`` 有真权限位——运行时目录 0700、authkey 0600、套接字 0600；
* Windows：没有 POSIX 权限位（``os.chmod`` 只动「只读」标志），隔离靠
  用户 profile 的 ACL —— 这里只能「不做」，而不是假装做了。

改之前这段逻辑散在 ``ipc/_endpoints.py``（手写 ``os.open(..., 0o600)`` +
``O_EXCL``）和 ``ipc/_service.py``（对套接字 ``chmod`` / ``unlink``，靠
``sys.platform != "win32"`` 兜住）里，且运行时目录是按 umask 默认权限
（通常 0755）建的——同机器上别的用户能列出目录、甚至抢先放一个自己的
``authkey``。现在建目录一律 0700，文件一律 0600。
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from . import system

__all__ = [
    "PrivateResourceError",
    "chmod_private",
    "create_secret",
    "ensure_private_dir",
    "read_secret",
    "remove_file",
]

#: 私钥 / authkey 类文件的权限
PRIVATE_FILE_MODE = 0o600
#: 运行时目录（放套接字与 authkey）的权限
PRIVATE_DIR_MODE = 0o700

#: ``create_secret`` 撞上并发建文件时的重试次数
_CREATE_ATTEMPTS = 3


class PrivateResourceError(OSError):
    """无法得到私有资源（权限不够、文件损坏且无法重建等）。"""


def ensure_private_dir(
        path: str | Path,
        *,
        mode: int = PRIVATE_DIR_MODE,
        chmod_existing: bool = False,
) -> Path:
    """确保目录存在，并尽可能收紧成 ``mode``（默认 0700）。

    Args:
        path: 目标目录（含父目录会被一并创建）。
        mode: 权限位；Windows 上忽略。
        chmod_existing: 对**已经存在**的目录是否也 ``chmod``。默认 ``False``
            ——这是一个危险的开关：如果调用方给的父目录不是本应用自己的
            （例如把端点指到 ``/tmp/x.sock``），收紧它会顺手把 ``/tmp`` 也
            改成 0700。只有「确定这个目录归本应用所有」时才传 ``True``
            （运行时目录就是这么用的）。

    Returns:
        目录路径。
    """
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True, mode=mode)
    if chmod_existing:
        chmod_private(target, mode=mode)
    return target


def chmod_private(path: str | Path, *, mode: int = PRIVATE_FILE_MODE) -> bool:
    """把 ``path`` 的权限收紧成 ``mode``。

    Returns:
        ``True`` 表示确实设置过；Windows（无 POSIX 权限位）与失败都返回
        ``False``——权限收紧永远是 best-effort，调用方不该因为它失败而拒绝
        启动（那是「能跑但不够严」，比直接崩掉好）。
    """
    if not system.is_posix():
        return False
    try:
        os.chmod(path, mode)
    except OSError:
        return False
    return True


def remove_file(path: str | Path) -> bool:
    """删除一个文件；不存在不算错（幂等清理）。

    套接字文件与 authkey 都用它清。除「不存在」以外的 ``OSError`` 会照常
    抛出：清理失败通常意味着权限/文件系统真的出了问题，不该被静默吞掉。

    Returns:
        ``True`` 表示这次真的删掉了东西。
    """
    try:
        os.unlink(path)
    except FileNotFoundError:
        return False
    except IsADirectoryError:
        return False
    return True


def read_secret(path: str | Path) -> bytes | None:
    """读一个密钥文件：**逐字节原样返回**，不做任何裁剪。

    密钥是 32 字节随机数，任何字节（包括 ``\n`` / ``\t`` / ``\x0b`` 这些「空白」）
    都可能出现在末尾——而 authkey 必须两端**完全一致**才能握手。所以这里不能
    ``strip()`` 也不能 ``rstrip()``：一旦吃掉尾部字节，客户端读到的密钥就比端点
    生成的短一截，症状是随机的 ``digest sent was rejected`` / 探活偶发失败。

    唯一被当成「没有密钥」的是空文件与纯空白文件（它们不可能是合法随机密钥，
    出现即说明文件损坏，交由 :func:`create_secret` 重建）。

    Returns:
        密钥字节；文件不存在 / 读不了 / 内容为空或纯空白时返回 ``None``。
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return data if data.strip() else None


def create_secret(
        path: str | Path,
        *,
        size: int = 32,
        mode: int = PRIVATE_FILE_MODE,
) -> bytes:
    """确保 ``path`` 处存在一个随机密钥并返回它。

    语义与改前的 ``get_authkey(create=True)`` 一致（幂等、并发安全），但多
    做了两件它漏掉的事：

    * 目录按 0700 建（原来按 umask，通常是 0755）；
    * 已存在但**内容为空/损坏**的文件会被重建（原实现会一路返回 ``None``，
      把这条路径永久钉死在「authkey unavailable」上）。

    ``O_EXCL`` + 私有权限保证「要么是我建的、权限一定对」，不会覆盖别人
    已经放好的密钥。

    Raises:
        PrivateResourceError: 反复与并发创建相撞、或写入失败。
    """
    target = Path(path)
    ensure_private_dir(target.parent, chmod_existing=False)

    for _ in range(_CREATE_ATTEMPTS):
        existing = read_secret(target)
        if existing is not None:
            # 已经有人建好了（可能权限不对）→ 收紧后直接用，绝不覆盖内容
            chmod_private(target, mode=mode)
            return existing

        # 走到这里：文件不存在，或者存在但为空/不可读 —— 后者当损坏处理
        remove_file(target)

        data = secrets.token_bytes(size)
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:
            continue  # 对端刚建好，下一轮读出来
        except OSError as exc:
            raise PrivateResourceError(
                f"cannot create secret file {target}: {exc}"
            ) from exc

        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except OSError as exc:
            remove_file(target)
            raise PrivateResourceError(
                f"cannot write secret file {target}: {exc}"
            ) from exc

        chmod_private(target, mode=mode)
        return data

    raise PrivateResourceError(
        f"cannot create secret file {target}: "
        f"still contended after {_CREATE_ATTEMPTS} attempts"
    )
