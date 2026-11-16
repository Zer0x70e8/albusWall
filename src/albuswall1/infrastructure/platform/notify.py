# -*- coding: utf-8 -*-
"""已有实例提示：尽量非阻塞。

标题 / 正文的默认值来自 :data:`platform.app.APP`（应用身份的唯一来源），
平台分支统一走 :mod:`platform.system`。
"""

from __future__ import annotations

import shutil
import subprocess

from . import system
from .app import APP
from .system import Platform

_TITLE = APP.display_name
_MESSAGE = f"{APP.display_name} 已在运行中。"

#: 通知显示时长（毫秒）
_TIMEOUT_MS = 3000


def notify_already_running(
        title: str = _TITLE,
        message: str = _MESSAGE,
) -> None:
    """非阻塞提示已有实例，失败时静默。

    调用方已保证「另一个实例确实在跑」；这里只负责让用户知道，绝不因为
    提示失败而影响退出流程。
    """
    try:
        platform = system.current()
        if platform is Platform.WINDOWS:
            _notify_win32(title, message)
        elif platform is Platform.MACOS:
            _notify_macos(title, message)
        else:
            _notify_posix(title, message)
    except Exception:
        pass


def _notify_win32(title: str, message: str) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    flags = 0x40 | 0x10000 | 0x40000  # INFO | SETFOREGROUND | TOPMOST

    fn = getattr(user32, "MessageBoxTimeoutW", None)
    if fn is None:
        # 老系统（XP 之前的符号不存在）→ 退化成会一直挂着的对话框
        user32.MessageBoxW(None, message, title, flags)
        return

    fn.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.UINT, wintypes.WORD, wintypes.DWORD,
    ]
    fn.restype = ctypes.c_int
    fn(None, message, title, flags, 0, _TIMEOUT_MS)


def _notify_macos(title: str, message: str) -> None:
    script = f'display notification "{message}" with title "{title}"'
    subprocess.Popen(
        ["osascript", "-e", script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def _notify_posix(title: str, message: str) -> None:
    """Linux / BSD：有 ``notify-send`` 就发桌面通知，没有就什么都不做。"""
    if not shutil.which("notify-send"):
        return
    subprocess.Popen(
        ["notify-send", "-t", str(_TIMEOUT_MS), title, message],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
