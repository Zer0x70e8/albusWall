#
"""AlbusWall IPC 常量。

``APP_NAME`` 不再是硬编码字符串，而是应用身份
（:data:`albuswall1.infrastructure.platform.app.APP`）里的名字——它同时决定
运行时目录、套接字路径与 Windows 管道名，必须和用户目录里看到的一致。
"""

from __future__ import annotations

from albuswall1.infrastructure.platform.app import APP

from .__about__ import __version__

#: 应用名（端点前缀 / 运行时目录名）；来自应用身份的单一来源
APP_NAME = APP.name
PROTOCOL_VERSION = __version__
MAX_FRAME = 4 * 1024 * 1024  # 4 MiB
