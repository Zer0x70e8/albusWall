#
"""``albuswall.web.access_log`` —— **谁连过来了**：Web 侧的访问日志。

三档，各回答一个问题
====================

======================================  =====================================
``INFO``（新来源第一次出现时一条）      「谁连过来了」的答案：来源地址（+端口）、
                                        User-Agent、有没有经反代（``X-Forwarded-
                                        For``）。回环（本机）不算「新设备」，
                                        只记 ``DEBUG`` —— 免得每次打开浏览器都刷
                                        一条。
``WARNING``（被拒时一条）              非回环、又没带对令牌 → 401：来源、方法、
                                        路径（**不含查询串**）。
``DEBUG``（每个请求一行）               来源、方法、路径、状态码、耗时、鉴权结论
                                        （``loopback`` / ``token:cookie`` /
                                        ``public`` / ``denied``）。
======================================  =====================================

默认级别是 ``INFO``（见 :mod:`albuswall.log.bootstrap`）：**默认就能看见「谁连
过来了」**（新设备 + 被拒），而「每个请求一行」那种噪音留在 ``DEBUG``。

级别由两个入口保证（详见 :func:`ensure_access_log_level`）：随包
``log_config.ini`` 里有一节 ``[logger_albuswall.web.access_log] level=INFO``；
升级上来、手上那份老配置里没有这一节的人，由 Web 启动时那一次
:func:`ensure_access_log_level` 补到 ``INFO``。要看每个请求那一行，把
``log_config.ini`` 里那一节的 ``level`` 改成 ``DEBUG``（那一节有自己的级别，
所以 ``[log] level = DEBUG`` 那条覆盖传不到它）。

为什么不用 uvicorn 的 access log
================================

:class:`~albuswall.web.application.WebApplication` 起 uvicorn 时把
``access_log`` 关掉了（见那里的注释）：uvicorn 那一行只有「地址 + 方法 + 路径 +
状态码」，**没有**鉴权结论——「这个远程请求是带着对的令牌进来的，还是被拒了」正是
这里最想知道的事。所以那一层交给本模块，uvicorn 只管收发字节。

令牌永远不进日志
================

请求路径里的 ``?token=…``、``X-AlbusWall-Token`` 头、``albuswall_token`` cookie
**一律不记**：日志和启动日志一样落在本机的 log 目录，但「谁连过来了」不需要把
钥匙抄下来一份。请求行只取 ``scope["path"]``（**不含查询串**），头只取
``User-Agent`` 与 ``X-Forwarded-For`` 两条。

``X-Forwarded-For`` 只是**线索**，不是判断依据
=============================================

它和 ``scope["client"]`` 一起记下来，好让人看出「这个请求是经反代进来的」。但它
是客户端自己可以伪造的头，**鉴权绝不看它** —— 判断客户端地址的只有
:func:`albuswall.web.auth.is_loopback` 看的那一个 ``scope["client"]``。

顺序（这一层为什么必须是最外层）
================================

本中间件挂在 :class:`~albuswall.web.auth.AccessMiddleware` **外面**
（``server.create_app`` 里登记的顺序决定）：被 401 拒掉的请求也要留下一条
``WARNING``，而那是闸门自己发出的响应 —— 挂在里面就看不见了。鉴权那一层的结论
由闸门写进 ``scope[AUTH_NOTE_KEY]``，这里只读。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from albuswall.log import getLogger

from .context import request_scope

__all__ = [
    "AUTH_NOTE_KEY",
    "AccessLogMiddleware",
    "auth_note",
    "client_endpoint",
    "client_host",
    "describe_client",
    "ensure_access_log_level",
    "forwarded_for",
    "user_agent",
]

#: 本模块的 logger 名（也就是 ``log_config.ini`` 里那一节的 ``qualname``）。
LOGGER_NAME = __name__

#: Web 层自己的 logger（``web/bootstrap.py`` 用 ``getLogger(__package__)``）：
#: 「起在哪、URL 是什么」那几条 INFO 在它上面。
WEB_LOGGER_NAME = __name__.rsplit(".", 1)[0]

logger = getLogger(__name__)

#: ``scope`` 里的键：鉴权那一层的结论（闸门写，本模块读）。
#: 取值：``loopback`` / ``token:header`` / ``token:cookie`` / ``token:query`` /
#: ``public``（公开路径，不过闸门）/ ``denied``。
AUTH_NOTE_KEY = "albuswall.auth_note"

#: 记住多少个来源地址（超了扔最早那个）。来源地址不是身份，忘了就重记一次。
_SEEN_LIMIT = 512


# ===========================================================================
# 级别：让「谁连过来了」默认看得见
# ===========================================================================

def ensure_access_log_level() -> bool:
    """把本 logger 抬到 ``INFO``（只在它还没自己的级别、而且上游更严时）。

    为什么要伸这一手：随包的 ``log_config.ini`` 把 root 设成 ``WARNING``
    （「健康启动应当安静」），而这一节的日志在 ``INFO`` —— 老配置目录里的
    ``log_config.ini`` 是**播种时拷一次、之后绝不覆盖**的（见
    ``albuswall.infrastructure.seed``），升级上来的人手上那份没有这一节，于是
    INFO 全被 root 的 WARNING 拦掉：这个功能对他就等于不存在。

    所以两个入口都留了：
    * 新装：随包 ``log_config.ini`` 里有一节 ``[logger_albuswall.web.access_log]
      level=INFO``（写在那里的那一条，改起来也在那里）；
    * 老配置：本函数在 Web 启动时补一次 —— **只抬到 ``INFO``，绝不低于用户
      配的那个级别**。

    三个不动手的情形：
    * 这个 logger **自己有级别**（新配置的 ``INFO``、或用户自己写的 ``DEBUG`` /
      ``WARNING``）→ 尊重它；
    * 上游已经比 ``INFO`` 更松（``[log] level = DEBUG`` 那条覆盖）→ 本来就看得
      见，不用动；
    * 上游更严（老配置的 root ``WARNING``）→ 抬到 ``INFO``。

    Returns:
        真的改了级别就是 ``True``。
    """
    changed = _lift(LOGGER_NAME, "who connected")
    # ``albuswall.web`` 那一层同病：``web: open <url>`` / 「监听在回环，别的设备
    # 连不上」都在 INFO —— 而 ``conf.ini`` 里写着「URLs … are printed in the log
    # at startup」。老配置目录（root=WARNING、没有这一节）下那句承诺是空的。
    changed = _lift(WEB_LOGGER_NAME, "the URLs to open") or changed
    return changed


def _lift(name: str, why: str) -> bool:
    """把一个 logger 抬到 ``INFO`` —— 只在「它自己没级别、上游又更严」时。

    三不动手：自己有级别（尊重它）、上游已经 <= INFO（本来就看得见）、
    已经是 INFO。
    """
    target = logging.getLogger(name)
    if target.level != logging.NOTSET:
        return False
    if target.getEffectiveLevel() <= logging.INFO:
        return False
    target.setLevel(logging.INFO)
    logger.debug("web.access: raised %s to INFO (silent by default: %s)", name, why)
    return True


# ===========================================================================
# 从 scope 里抠出来的那几样
# ===========================================================================

def client_endpoint(scope: Any) -> tuple[str, int | None]:
    """这个请求的来源 ``(host, port)``；拿不到就是 ``("", None)``。

    ``scope["client"]`` 是 ASGI 服务器填的**对端地址**（直连时就是真对端；经
    反代 / ssh 隧道时是反代或隧道那一端 —— 这正是为什么隧道进来的请求看起来是
    回环）。
    """
    client = scope.get("client")
    if not isinstance(client, (list, tuple)) or not client:
        return "", None
    host = str(client[0])
    if len(client) < 2:
        return host, None
    port = client[1]
    if isinstance(port, int):
        return host, port
    try:
        return host, int(port)
    except (TypeError, ValueError):
        return host, None


def client_host(scope: Any) -> str:
    """来源地址（不带端口）；拿不到就是空串 —— 闸门的 ``is_loopback`` 也用它。"""
    return client_endpoint(scope)[0]


def describe_client(scope: Any) -> str:
    """日志里的「谁」：``192.168.1.20:53124``，没端口就是 ``192.168.1.20``。"""
    host, port = client_endpoint(scope)
    if not host:
        return "unknown"
    return f"{host}:{port}" if port is not None else host


def user_agent(scope: Any) -> str:
    """``User-Agent``（谁家的浏览器 / curl）；没有就是空串。"""
    return _header(scope, "user-agent")


def forwarded_for(scope: Any) -> str:
    """``X-Forwarded-For``（经反代时的线索）；没有就是空串。**不作判断依据**。"""
    return _header(scope, "x-forwarded-for")


def auth_note(scope: Any) -> str:
    """闸门写下的结论；没经过闸门（页面壳 / 静态资源 / 非 HTTP）就是空串。"""
    note = scope.get(AUTH_NOTE_KEY)
    return str(note) if note else ""


def _header(scope: Any, name: str) -> str:
    """取一条请求头（ASGI 的头是 ``list[tuple[bytes, bytes]]``，名字小写）。"""
    for raw_name, raw_value in scope.get("headers") or ():
        try:
            key = raw_name.decode("latin-1").lower()
        except (AttributeError, UnicodeDecodeError):  # pragma: no cover - 非标准头
            continue
        if key == name:
            try:
                return raw_value.decode("latin-1").strip()
            except (AttributeError, UnicodeDecodeError):  # pragma: no cover
                return ""
    return ""


# ===========================================================================
# 中间件
# ===========================================================================

class AccessLogMiddleware:
    """纯 ASGI：每个请求一行 ``DEBUG``、每个新来源一条 ``INFO``、被拒一条 ``WARNING``。

    纯 ASGI 而不是 ``BaseHTTPMiddleware``，理由与 ``AccessMiddleware`` 相同：这里
    只做「看一眼来源、记一行字」，不值得为它给每个请求多套一层
    ``anyio`` 任务切换。

    记「新来源」要一份进程内的记忆（:attr:`_seen`）—— 这是本类唯一的可变状态，
    用一把锁护着：中间件是 async 的（都在事件循环那个线程里跑），但测试 /
    别的主循环实现可能从别的线程调它，锁的成本可以忽略。
    """

    def __init__(self, app: Any, *, seen_limit: int = _SEEN_LIMIT) -> None:
        self.app = app
        self._seen_limit = max(1, int(seen_limit))
        #: 见过的来源地址 → 第一次见到的时刻（``time.monotonic()``）。
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # lifespan / websocket 不在这里记：这个界面的连接全是 HTTP，探活、
        # 静态资源、API 都走这条路径。
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status = 0

        async def _send(message: Any) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = int(message.get("status") or 0)
            await send(message)

        try:
            # 把「哪条请求」留在 contextvar 里：``web.api`` 那些 400 / 500 日志
            # 靠它说得出是谁（见 :mod:`albuswall.web.context`）。
            with request_scope(scope):
                await self.app(scope, receive, _send)
        finally:
            # 无论正常返回还是抛异常都记一条：没发出响应（status == 0）说明
            # 处理过程炸了 —— 那条「没有响应」的日志往往就是唯一的线索。
            self._report(scope, status, started)

    # ------------------------------------------------------------------ 记
    def _report(self, scope: Any, status: int, started: float) -> None:
        """一次请求的三档日志（见模块 docstring）。"""
        # 记录器自己不该把服务器掀了：这里全是日志调用，包一层兜底。
        try:
            note = auth_note(scope)
            elapsed = (time.perf_counter() - started) * 1000.0
            self._new_client(scope, note)
            if status in (401, 403):
                logger.warning(
                    "web.access: refused %s %s %s -> %s (auth=%s)",
                    describe_client(scope), _method(scope), _path(scope),
                    status, note or "n/a")
            elif status >= 500:
                # 5xx 是服务端自己出事：**每请求一行 WARNING** 是这条链路里唯一
                # 能把「uvicorn 那条回溯」和「哪条请求」对齐的东西。原来它只在
                # DEBUG —— 默认级别下 500 只剩 ASGI 回溯，没有方法、没有路径。
                logger.warning(
                    "web.access: %s %s %s -> %s (%.1f ms, auth=%s)",
                    describe_client(scope), _method(scope), _path(scope),
                    status, elapsed, note or "n/a")
            logger.debug(
                "web.access: %s %s %s -> %s (%.1f ms, auth=%s)",
                describe_client(scope), _method(scope), _path(scope),
                status or "no response", elapsed, note or "n/a")
        except Exception:  # noqa: BLE001 - 日志失败不该影响响应
            logger.debug("web.access: cannot write the access log line", exc_info=True)

    def _new_client(self, scope: Any, note: str) -> None:
        """这个来源地址是不是第一次出现？是就记一条（远程 ``INFO``，本机 ``DEBUG``）。"""
        host = client_host(scope)
        if not host or not self._first_time(host):
            return
        extra = _client_details(scope)
        if _loopback(host):
            # 本机（自己的浏览器 / curl）：不算「谁连过来了」，只留在 DEBUG。
            logger.debug("web.access: local client %s%s", describe_client(scope), extra)
            return
        logger.info(
            "web.access: a device connected from %s%s%s",
            describe_client(scope), extra, _how(note))

    def _first_time(self, host: str) -> bool:
        """记下 ``host``；第一次见返回 ``True``（超出上限就忘掉最早那个）。"""
        with self._lock:
            if host in self._seen:
                return False
            if len(self._seen) >= self._seen_limit:
                oldest = min(self._seen.items(), key=lambda item: item[1])[0]
                del self._seen[oldest]
            self._seen[host] = time.monotonic()
            return True


# ===========================================================================
# 小工具
# ===========================================================================

def _method(scope: Any) -> str:
    return str(scope.get("method") or "-").upper()


def _path(scope: Any) -> str:
    """请求路径 —— **只有路径**：查询串里的 ``?token=`` 绝不进日志。"""
    return str(scope.get("path") or "-")


def _client_details(scope: Any) -> str:
    """挡在来源后面的那两条线索：User-Agent 与（可能有的）``X-Forwarded-For``。"""
    parts: list[str] = []
    agent = user_agent(scope)
    if agent:
        parts.append(f"user-agent: {_clip(agent)}")
    forwarded = forwarded_for(scope)
    if forwarded:
        parts.append(f"forwarded-for: {_clip(forwarded)}")
    return f" ({'; '.join(parts)})" if parts else ""


def _how(note: str) -> str:
    """「凭什么进来」的补语：``via token (cookie)`` / ``via loopback`` / 空。"""
    if note == "loopback":
        return " [loopback]"
    if note.startswith("token:"):
        return f" [token via {note.split(':', 1)[1]}]"
    if note == "public":
        return " [public path]"
    return ""


def _clip(text: str, limit: int = 160) -> str:
    """一条特别长的头（ua / forwarded 链）截断，日志行不至于糊成一片。"""
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[:limit - 1] + "…"


def _loopback(host: str) -> bool:
    """来源地址是不是回环（与闸门同一份判断，避免两处口径写歪）。"""
    from .auth import is_loopback

    return is_loopback(host)
