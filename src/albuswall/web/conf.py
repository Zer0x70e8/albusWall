#
"""``[web]`` 段的声明：Web 界面监听哪个地址、外面来的设备凭什么进来。

**声明必须在读值之前**：配置器只填充"已声明"的行。和 ``[ui]`` 一样，本包是在
插件阶段（``albuswall.plugins.builtin_web`` 的 ``setup``）才被 import 的，
晚于 ``setup_config`` 的那次 ``load()``，所以 ``web/bootstrap.py::setup_web``
在读值之前会 ``facade.reload()`` 一次，把用户写在段里的值补进来
（同 ``ui/bootstrap.py::_reload_declared_rows``）。

四行，各管一件事
================

===============  ==========================================================
``host``         监听地址。默认 ``127.0.0.1``（只回环）；要对外提供访问就写
                 ``0.0.0.0``（或这台机器在局域网上的那个地址）。
``port``         监听端口，默认 8730。
``token``        访问令牌。**留空 = 自动生成并存在 ``<state>/web_token``（0600，
                 重启后不变）**；填一个固定值就把它钉死（换机 / 重装后设备不用
                 重新配对）。外面来的设备凭它进来，见 :mod:`albuswall.web.auth`。
``trust_loopback`` 回环地址（本机）要不要免令牌，默认 ``true``。同一个桌面会话里
                 的浏览器和 Qt 界面本来就是同一个人，所以本机默认不问；多用户共用
                 一台机器时改成 ``false``，本机也要带令牌。
===============  ==========================================================

★ 有一条**不是配置**的硬规则：**非回环地址永远要令牌**，没有「关掉认证」的开关。
默认只监听回环，就是因为一旦对外，「谁都能进」是不可接受的默认值；现在对外有了
令牌这一关，``host = 0.0.0.0`` 也仍然是一次**有认证**的暴露（见 :mod:`web.auth`
的模块 docstring，那里有完整的规则表）。
"""

from __future__ import annotations

import logging
from typing import Any, Final

from albuswall.__about__ import __config_file_name__
from albuswall.configue import (
    MISSING,
    DefaultNamespace,
    configclass,
    get_value,
)

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEFAULT_TRUST_LOOPBACK",
    "HOST_KEY",
    "PORT_KEY",
    "TOKEN_KEY",
    "TRUST_LOOPBACK_KEY",
    "WEB_SECTION",
    "WebConf",
    "configured_host",
    "configured_port",
    "configured_token",
    "configured_trust_loopback",
]

_logger = logging.getLogger(__name__)

#: 配置段名：``[web]``。
WEB_SECTION: Final[str] = "web"

#: 字段名：监听地址。
HOST_KEY: Final[str] = "host"

#: 字段名：监听端口。
PORT_KEY: Final[str] = "port"

#: 字段名：访问令牌（留空 = 自动生成并持久化到 state 目录，见 :mod:`web.auth`）。
TOKEN_KEY: Final[str] = "token"

#: 字段名：回环地址要不要免令牌（非回环地址永远要，这一行管不着它们）。
TRUST_LOOPBACK_KEY: Final[str] = "trust_loopback"

#: 默认监听地址：**只回环**（见模块 docstring）。
DEFAULT_HOST: Final[str] = "127.0.0.1"

#: 默认监听端口。IPC 端点是 unix socket，不占 TCP 端口，所以这里随便挑一个
#: 不常见的端口就好（8730 = "W" 在键盘上的老式谐音，和 albusWall 同源）。
DEFAULT_PORT: Final[int] = 8730

#: 默认：回环地址免令牌（同一个桌面会话 = 同一个人）。
DEFAULT_TRUST_LOOPBACK: Final[bool] = True

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__

#: 声明绑定的命名空间：与 ``[plugin]`` / ``[cli]`` 同为主配置文件的默认命名空间。
_NAMESPACE = DefaultNamespace


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, (WEB_SECTION,), namespace=_NAMESPACE)
class WebConf:
    """``[web]`` 段的声明视图（Web 界面的监听地址）。

    ``host`` / ``port``：Web 主循环（:class:`~albuswall.web.application.
    WebApplication`）把 ASGI 应用绑在哪。缺省 / 写坏了都退回
    :data:`DEFAULT_HOST` / :data:`DEFAULT_PORT`，并且**只记日志、不拦启动**：
    一个端口号写错不该让整个进程起不来。
    """

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    token: str = ""
    trust_loopback: bool = DEFAULT_TRUST_LOOPBACK


def configured_host(container: Any = None) -> str:
    """``[web] host``：要监听的地址；空白 / 缺值 → :data:`DEFAULT_HOST`。"""
    value = get_value(
        _namespace(container), _CONFIG_FILE_NAME, (WEB_SECTION, HOST_KEY))
    text = "" if value is MISSING or value is None else str(value).strip()
    return text or DEFAULT_HOST


def configured_port(container: Any = None) -> int:
    """``[web] port``：要监听的端口；缺值 → :data:`DEFAULT_PORT`。

    非法值（不是整数、越界）**不抛异常**：记一条 WARNING 并退回默认端口。
    """
    value = get_value(
        _namespace(container), _CONFIG_FILE_NAME, (WEB_SECTION, PORT_KEY))
    if value is MISSING or value is None:
        return DEFAULT_PORT
    try:
        port = int(value)
    except (TypeError, ValueError):
        _logger.warning(
            "web: [%s] %s = %r is not an integer, using %d",
            WEB_SECTION, PORT_KEY, value, DEFAULT_PORT)
        return DEFAULT_PORT
    if not 1 <= port <= 65535:
        _logger.warning(
            "web: [%s] %s = %d is out of range 1..65535, using %d",
            WEB_SECTION, PORT_KEY, port, DEFAULT_PORT)
        return DEFAULT_PORT
    return port


def configured_token(container: Any = None) -> str:
    """``[web] token``：用户钉死的访问令牌；留空 → 空串（由 auth 那一层生成）。

    这里**不**生成也不读文件：本模块只管「配置里写了什么」，令牌从哪来（配置 /
    ``<state>/web_token`` / 临时）是 :mod:`albuswall.web.auth` 的决定。
    """
    value = get_value(
        _namespace(container), _CONFIG_FILE_NAME, (WEB_SECTION, TOKEN_KEY))
    if value is MISSING or value is None:
        return ""
    return str(value).strip()


def configured_trust_loopback(container: Any = None) -> bool:
    """``[web] trust_loopback``：回环地址要不要免令牌（默认 ``True``）。

    写坏了（不是布尔）按 ``True`` 处理并记一条 WARNING —— 与 ``host`` / ``port``
    同一套「写坏只记日志、不拦启动」；不过这一行的坏值方向要看得清：认不出就给
    默认的「回环信任」，因为非回环永远要令牌，这一行**永远不是**安全边界。
    """
    value = get_value(
        _namespace(container), _CONFIG_FILE_NAME,
        (WEB_SECTION, TRUST_LOOPBACK_KEY))
    if value is MISSING or value is None:
        return DEFAULT_TRUST_LOOPBACK
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    _logger.warning(
        "web: [%s] %s = %r is not a boolean, trusting loopback (%s)",
        WEB_SECTION, TRUST_LOOPBACK_KEY, value, DEFAULT_TRUST_LOOPBACK)
    return DEFAULT_TRUST_LOOPBACK


def _namespace(container: Any) -> Any:
    """读配置行该用哪个命名空间（与 ``plugin.conf.config_namespace`` 同口径）。

    延迟 import：``albuswall.plugin.conf`` 认 ``configue``，本模块的读值路径
    只在 Web 界面真的要起来时走一次，不必在 import 期就拉上那一层。
    """
    from albuswall.plugin.conf import config_namespace

    return config_namespace(container)
