# -*- coding: utf-8 -*-
"""平台判定：本项目里**唯一**读 ``sys.platform`` / ``os.name`` 的地方。

对外只有两件事：

* :class:`Platform` —— 归一化后的平台枚举；
* :func:`current` 与 :func:`is_windows` / :func:`is_macos` / :func:`is_posix`
  —— 分支判断。

判定约定（比裸比 ``sys.platform == "win32"`` 更严谨）：

* ``os.name == "nt"`` 一律算 Windows。``sys.platform`` 在某些 MSYS / mingw
  构建里不是 ``"win32"``，但 ``os.name`` 一定是 ``"nt"``；
* ``sys.platform == "cygwin"`` 算 POSIX：它提供 Unix 域套接字、``chmod``
  权限位，把它当 Windows 用会做错事（例如去建命名管道）；
* 其余按 ``darwin`` / ``linux`` 归类，剩下的统统是 ``OTHER``（BSD 等）——
  ``OTHER`` 走 POSIX 约定，与 Linux 分支同构。

本模块**没有**缓存：判定只是几次字符串比较，缓存反而会让测试里
monkeypatch ``sys.platform`` 的用例读到陈旧结果。
"""

from __future__ import annotations

import os
import sys
from enum import StrEnum

__all__ = [
    "Platform",
    "current",
    "detect",
    "is_windows",
    "is_macos",
    "is_linux",
    "is_posix",
]


class Platform(StrEnum):
    """归一化后的平台。"""

    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"
    OTHER = "other"

    @property
    def is_windows(self) -> bool:
        return self is Platform.WINDOWS

    @property
    def is_macos(self) -> bool:
        return self is Platform.MACOS

    @property
    def is_linux(self) -> bool:
        return self is Platform.LINUX

    @property
    def is_posix(self) -> bool:
        """是否 POSIX 语义（``chmod`` 权限位、Unix 域套接字、``os.getuid``）。"""
        return self is not Platform.WINDOWS


def detect(
        sys_platform: str | None = None,
        os_name: str | None = None,
) -> Platform:
    """按 ``sys.platform`` / ``os.name`` 判定平台（参数可注入，便于测试）。"""
    sys_platform = sys.platform if sys_platform is None else sys_platform
    os_name = os.name if os_name is None else os_name

    if os_name == "nt" or sys_platform in ("win32", "windows"):
        return Platform.WINDOWS
    if sys_platform == "darwin":
        return Platform.MACOS
    if sys_platform.startswith("linux"):
        return Platform.LINUX
    return Platform.OTHER


def current() -> Platform:
    """当前进程所在的平台。"""
    return detect()


def is_windows() -> bool:
    return current().is_windows


def is_macos() -> bool:
    return current().is_macos


def is_linux() -> bool:
    return current().is_linux


def is_posix() -> bool:
    """Windows 之外的平台一律走 POSIX 约定（含 BSD / Cygwin）。"""
    return current().is_posix
