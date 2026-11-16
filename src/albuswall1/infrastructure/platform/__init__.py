# -*- coding: utf-8 -*-
"""平台层：系统判定、运行时端点、私有资源、会话/终端/通知 + 配置目录。

**约定：本项目其它任何地方都不许再直接读 ``sys.platform`` / ``os.name``，
也不许自己拼 ``%APPDATA%`` / ``XDG_*`` / ``~/Library`` / ``\\\\.\\pipe``。**
需要平台分支就用 :func:`is_windows` / :func:`is_macos` / :func:`is_posix`；
需要端点或运行时目录就用 :mod:`~.endpoints`；需要建目录、收紧权限、放密钥
就用 :mod:`~.secure`。

模块分工
--------

:mod:`~.system`
    平台判定（``sys.platform`` / ``os.name`` 的唯一读者）。
:mod:`~.app`
    应用身份（:data:`APP`）：目录名与端点名的唯一来源。
:mod:`~.endpoints`
    :class:`~.endpoints.RuntimeLayout` —— 运行时目录与 IPC 端点
    （POSIX 套接字 vs Windows 命名管道），带 ``AF_UNIX`` 路径长度检查。
:mod:`~.secure`
    私有资源：0700 目录、0600 密钥文件、端点清理（POSIX 权限语义与
    Windows 的差异都收在这里）。
:mod:`~.display` / :mod:`~.tty` / :mod:`~.notify`
    有没有桌面、是不是交互终端、已有实例时怎么提示。

关于 :mod:`~.paths`
-------------------

那个模块是**配置器**（``configue/utils/platform_dir.py``）那一份实现的拷贝，
管的是配置 / 数据 / 缓存 / 临时目录，本包原样保留、不做改动。配置器那侧还
没改好，等它统一之后，这几条路径才能真正和这里的运行时约定合并——在那之前
两边各管各的：配置目录走 :func:`get_user_config_dir`，运行时端点走
:func:`runtime_dir`。

跨平台验证
----------

:class:`~.endpoints.RuntimeLayout` 的 ``platform`` / ``environ`` / ``home``
都可注入，所以 Windows / macOS 的分支在 Linux 上也能真的执行到::

    from albuswall1.infrastructure.platform import Platform, layout

    layout(platform=Platform.WINDOWS,
           environ={"LOCALAPPDATA": r"C:\\Users\\me\\AppData\\Local",
                    "USERNAME": "me"},
           home=Path(r"C:\\Users\\me")).endpoint()

命令行：``python -m albuswall1.infrastructure.platform``（``current`` /
``simulate`` / ``check``）。
"""

from __future__ import annotations

from . import endpoints, paths, secure, system
from .app import APP, AppIdentity
from .display import has_desktop
from .endpoints import (
    Endpoint,
    EndpointKind,
    PathLayoutError,
    RuntimeLayout,
    classify_endpoint,
    default_layout,
    endpoint,
    layout,
    runtime_dir,
    socket_path,
    socket_path_limit,
)
from .notify import notify_already_running
from .paths import (
    CACHE,
    CONFIG,
    DATA,
    TEMP,
    get_cache_dir,
    get_temp_dir,
    get_user_config_dir,
    get_user_data_dir,
)
from .secure import (
    PrivateResourceError,
    chmod_private,
    create_secret,
    ensure_private_dir,
    read_secret,
    remove_file,
)
from .system import Platform, current, is_linux, is_macos, is_posix, is_windows
from .tty import is_interactive

__all__ = [
    # 模块
    "endpoints",
    "paths",
    "secure",
    "system",
    # 平台判定
    "Platform",
    "current",
    "is_windows",
    "is_macos",
    "is_linux",
    "is_posix",
    # 应用身份
    "APP",
    "AppIdentity",
    # 运行时目录 / 端点
    "Endpoint",
    "EndpointKind",
    "PathLayoutError",
    "RuntimeLayout",
    "classify_endpoint",
    "default_layout",
    "endpoint",
    "layout",
    "runtime_dir",
    "socket_path",
    "socket_path_limit",
    # 配置目录（配置器那份拷贝，原样转发）+ 其快照常量
    "CONFIG",
    "DATA",
    "CACHE",
    "TEMP",
    "get_cache_dir",
    "get_temp_dir",
    "get_user_config_dir",
    "get_user_data_dir",
    # 私有资源
    "PrivateResourceError",
    "chmod_private",
    "create_secret",
    "ensure_private_dir",
    "read_secret",
    "remove_file",
    # 会话 / 终端 / 提示
    "has_desktop",
    "is_interactive",
    "notify_already_running",
]
