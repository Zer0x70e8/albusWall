#
"""外面来的设备凭**访问令牌**进来。

规则（一句话）
==============

* **回环地址**（``127.0.0.1`` / ``::1``）默认免令牌（``[web] trust_loopback``）——
  同一个桌面会话里的浏览器和 Qt 界面本来就是同一个人；
* **其余地址**（局域网里的手机、另一台电脑）**永远**要令牌。**没有「关掉认证」
  的开关**：``[web]`` 段里也没有这样一行，因为一旦对外，「谁都能进」不是可接受的
  默认值。改 ``[web] host = 0.0.0.0`` 只是把门打开，门口仍然站着令牌这一关；
* ``/api/health`` 与 ``/api/auth/*`` 公开（探活 / 换 cookie 本身就得先够得着）；
  页面壳（``/``）与静态资源（``/static/*``）也公开 —— 它们不含任何数据，登录页
  就是从它们来的。**其余 ``/api/*`` 全部要令牌。**

令牌从哪来
==========

按这个顺序问：

1. ``[web] token``（用户钉死的值）—— 换机 / 重装后设备不用重新配对；
2. 没有配置器（单测 / 无配置宿主）→ 每次启动一个**临时令牌**，只活在内存里；
3. 否则 ``<state>/web_token``：没有就生成（0600，``O_EXCL``），有就读回来 ——
   **重启不变**，配对一次就一直有效;

令牌是 ``secrets.token_urlsafe(32)``（43 个字符，可直接放进 URL）。

令牌怎么带
==========

1. 首屏 URL 带 ``?token=<…>``（启动日志里就打印了这台机器上可用的几条，见
   :func:`connect_urls`）→ 前端拿它换一个 **cookie**（``HttpOnly`` /
   ``SameSite=Lax``）；之后所有请求自动带上它 —— 包括 ``<img>`` / ``<video>``
   这类**不能自定请求头**的请求，这就是为什么主通道是 cookie 而不是请求头；
2. 脚本 / ``curl`` 可以带 ``X-AlbusWall-Token: <token>`` 头，或 ``?token=`` 查询参数；
3. 换 cookie 的入口是 ``POST /api/auth/session``（公开）。

比较用 :func:`secrets.compare_digest`（定长比较，不给计时侧信道）。
"""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl

from albuswall.__about__ import __config_file_name__
from albuswall.configue import MISSING, get_value
from albuswall.configue.bootstrap import CONFIGUE_KEY
from albuswall.infrastructure.platform import secure
from albuswall.log import getLogger

from .access_log import AUTH_NOTE_KEY, client_host
from .conf import configured_token, configured_trust_loopback

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查器
    from albuswall.core.container import Container

__all__ = [
    "CACHE_KEY",
    "COOKIE_NAME",
    "HEADER_NAME",
    "QUERY_NAME",
    "TOKEN_FILE_NAME",
    "AccessMiddleware",
    "AccessToken",
    "connect_urls",
    "is_loopback",
    "local_addresses",
    "token_file_path",
]

_logger = getLogger(__name__)

#: cookie 里的令牌名（浏览器自动带上）。
COOKIE_NAME = "albuswall_token"
#: 请求头里的令牌名（给脚本 / curl）。
HEADER_NAME = "x-albuswall-token"
#: 查询参数里的令牌名（首屏 URL 与一次性 curl）。
QUERY_NAME = "token"
#: 自动生成的令牌落在 state 目录里的哪个文件。
TOKEN_FILE_NAME = "web_token"
#: 容器键：这一进程解析出来的令牌（:class:`AccessToken`），避免每个请求重读文件。
CACHE_KEY = "web_access_token"

#: 令牌的随机字节数（``token_urlsafe`` 之后是 43 个字符）。
_TOKEN_BYTES = 32
#: cookie 有效期：30 天（令牌本身是持久的，浏览器那边别太早过期）。
_COOKIE_MAX_AGE = 60 * 60 * 24 * 30

#: 不需要令牌的 ``/api/`` 路径（其余 ``/api/*`` 一律要）。
_PUBLIC_API_PATHS: frozenset[str] = frozenset({
    "/api/health",
    "/api/auth/status",
    "/api/auth/session",
    "/api/auth/logout",
})


# ===========================================================================
# 地址
# ===========================================================================

def is_loopback(address: str | None) -> bool:
    """这个地址是不是回环（``127.0.0.0/8`` / ``::1`` / IPv4-mapped 的 ``::ffff:127.x``）。

    非 IP（``localhost`` / 空串 / 看不懂的东西）只认 ``localhost`` 这一个字面量：
    其余一律当**不可信**（宁可多要一次令牌）。
    """
    if not address:
        return False
    text = str(address).strip().strip("[]")
    if not text:
        return False
    if text.lower() == "localhost":
        return True
    try:
        parsed = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return parsed.is_loopback


def local_addresses() -> tuple[str, ...]:
    """这台机器上**非回环**的 IPv4 地址（给「在手机上打开」那几条 URL 用）。

    两条来源都尽力而为：先问路由（UDP ``connect`` 不发包，只让内核选源地址），
    再问主机名解析；都拿不到就返回空 —— 那就只剩回环 URL 可给。
    """
    found: set[str] = set()
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            found.add(probe.getsockname()[0])
    except OSError:
        pass
    try:
        import socket

        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(str(info[4][0]))
    except OSError:
        pass
    return tuple(sorted(a for a in found if not is_loopback(a)))


# ===========================================================================
# 令牌
# ===========================================================================

class AccessToken:
    """这一进程的访问令牌：值 + 它从哪来（``config`` / ``token-file`` / ``ephemeral``）。

    ``source`` 不进任何响应，只用于日志：用户看到「令牌是配置里钉死的」还是
    「文件里那个」会决定他该去哪儿改它。
    """

    def __init__(self, value: str, source: str) -> None:
        self.value = value
        self.source = source

    def matches(self, candidate: str | None) -> bool:
        """``candidate`` 是不是这个令牌（定长比较）。"""
        if not self.value or not candidate:
            return False
        return secrets.compare_digest(str(candidate).strip(), self.value)

    def __repr__(self) -> str:  # 绝不把令牌本身打出去
        return f"<AccessToken source={self.source} len={len(self.value)}>"

    __str__ = __repr__

    # ------------------------------------------------------------------ 解析
    @classmethod
    def resolve(cls, container: "Container | None" = None) -> "AccessToken":
        """取这一进程的令牌（一次解析，缓存在容器上）。

        顺序与失败兜底都写在模块 docstring 里。写文件失败（只读目录 / 权限）**不**
        拦启动：退回一个临时令牌并记 WARNING —— 回环仍然能用，只是这次的令牌
        活不过重启（日志里会打印这一次的）。
        """
        cached = _cached(container)
        if cached is not None:
            return cached

        pinned = configured_token(container)
        if pinned:
            token = cls(pinned, "config")
        else:
            path = token_file_path(container)
            if path is None:
                token = cls(secrets.token_urlsafe(_TOKEN_BYTES), "ephemeral")
            else:
                try:
                    token = cls(_read_or_create(path), "token-file")
                except OSError:
                    _logger.warning(
                        "web.auth: cannot use the token file %s; "
                        "falling back to a per-run token", path, exc_info=True)
                    token = cls(secrets.token_urlsafe(_TOKEN_BYTES), "ephemeral")

        _remember(container, token)
        return token


def token_file_path(container: Any = None) -> Path | None:
    """自动生成的令牌放哪：``<state>/web_token``；没有配置器时 ``None``。

    为什么读 ``("path", "state")`` 这一行而不是自己算平台目录：``--path state=…``
    （隔离实例 / 沙箱测试）改的正是这一行，跟着配置走才不会把令牌写到真用户目录里去。
    """
    if _configue(container) is None:
        return None
    value = get_value(
        _namespace(container), __config_file_name__, ("path", "state"))
    if value is MISSING or value is None or not str(value).strip():
        return None
    return Path(str(value)) / TOKEN_FILE_NAME


def _read_or_create(path: Path) -> str:
    """读令牌文件；不存在 / 空 / 坏的都当「没有」，生成一个并落盘（0600）。"""
    for _ in range(3):
        existing = secure.read_secret(path)
        if existing is not None:
            text = existing.decode("utf-8", "replace").strip()
            if text:
                return text
        # 空文件 / 纯空白 / 读不了：都当「没有」，删掉再建 —— 留着它会让
        # O_EXCL 永远撞上自己，令牌就永远建不出来。
        secure.remove_file(path)
        secure.ensure_private_dir(path.parent)
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        try:
            handle = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                secure.PRIVATE_FILE_MODE)
        except FileExistsError:
            continue            # 对端刚建好，下一轮读出来
        with os.fdopen(handle, "w", encoding="ascii") as stream:
            stream.write(token + "\n")
        # 有些挂载点（容器里的 9p / FUSE 之类）不认 os.open 的 mode：再 best-effort
        # 收紧一次。权限永远是尽力而为，失败不该拦住启动。
        secure.chmod_private(path, mode=secure.PRIVATE_FILE_MODE)
        return token
    # 撞了三轮都没落成：读最后一次（真的并行竞争才走到这里）
    final = secure.read_secret(path)
    if final is not None and final.strip():
        return final.decode("utf-8", "replace").strip()
    raise OSError(f"cannot create the token file {path}")


def _cached(container: Any) -> AccessToken | None:
    getter = getattr(container, "get", None)
    if getter is None:
        return None
    try:
        value = getter(CACHE_KEY)
    except Exception:  # noqa: BLE001 - 容器查缓存失败不该拦住令牌解析
        return None
    return value if isinstance(value, AccessToken) else None


def _remember(container: Any, token: AccessToken) -> None:
    setter = getattr(container, "set", None)
    if setter is None:
        return
    try:
        setter(CACHE_KEY, token)
    except Exception:  # noqa: BLE001 - 缓存写不进去只是多读一次文件
        _logger.debug("web.auth: cannot cache the token in the container")


def _configue(container: Any) -> Any:
    getter = getattr(container, "get", None)
    if getter is None:
        return None
    try:
        return getter(CONFIGUE_KEY)
    except Exception:  # noqa: BLE001
        return None


def _namespace(container: Any) -> Any:
    from albuswall.plugin.conf import config_namespace

    return config_namespace(container)


# ===========================================================================
# 中间件
# ===========================================================================

class AccessMiddleware:
    """纯 ASGI 中间件：除公开路径外，``/api/*`` 必须过令牌这一关。

    为什么是纯 ASGI 而不是 ``BaseHTTPMiddleware``：后者会把请求体包一层流、
    给每个请求多一次 ``anyio`` 任务切换，而这个判断只是「看请求头 / 看客户端地址」
    一次纯读 —— 没必要为一个 20 行的判断付那笔开销。

    先查谁（顺序即优先级）：回环地址（``trust_loopback``）→ 请求头 → cookie →
    查询参数。命中任何一条就放行；都没有就 401 + 一句人能看懂的 detail。

    放行 / 拒绝的结论写进 ``scope[AUTH_NOTE_KEY]``（``loopback`` /
    ``token:header`` / ``token:cookie`` / ``token:query`` / ``denied``，公开路径
    写 ``public``）：访问日志（:mod:`albuswall.web.access_log`）挂在本中间件
    外面，它读这一个键就知道「凭什么进来的 / 为什么被拒」—— 两份判断逻辑不
    分开写，只有这里算数。
    """

    def __init__(
            self,
            app: Any,
            token: AccessToken,
            *,
            trust_loopback: bool = True,
    ) -> None:
        self.app = app
        self.token = token
        self.trust_loopback = bool(trust_loopback)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if not path.startswith("/api/") or path in _PUBLIC_API_PATHS:
            scope[AUTH_NOTE_KEY] = "public"
            await self.app(scope, receive, send)
            return
        note = self.note(scope)
        scope[AUTH_NOTE_KEY] = note or "denied"
        if note is not None:
            await self.app(scope, receive, send)
            return
        # 被拒的这一次由访问日志那一层记一条 WARNING（它挂在外面，看得见这个
        # 401；两处都记就是同一件事写两遍）。这里只把结论留在 scope 里。
        await _reject(send)

    def allows(self, scope: Any) -> bool:
        """这个请求能不能过（回环 / 带对了令牌）。"""
        return self.note(scope) is not None

    def note(self, scope: Any) -> str | None:
        """凭什么放行：``loopback`` / ``token:header`` / ``token:cookie`` / ``token:query``。

        ``None`` = 不许过。这个值只进日志（见 :data:`AUTH_NOTE_KEY`），**不进任何
        响应**；令牌本身当然更不记。
        """
        if self.trust_loopback and is_loopback(client_host(scope)):
            return "loopback"
        presented, carrier = _presented_token(scope)
        if self.token.matches(presented):
            return f"token:{carrier}"
        return None


def _presented_token(scope: Any) -> tuple[str | None, str]:
    """请求里带的令牌 + 它从哪儿来（``header`` / ``cookie`` / ``query``）。

    顺序：请求头 → cookie → 查询参数，取第一个非空。第二个返回值只用于日志
    （「令牌是随 cookie 来的」说明这台设备已经配对过了）。
    """
    cookies: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers") or ():
        name = raw_name.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if name == HEADER_NAME and value.strip():
            return value.strip(), "header"
        if name == "cookie":
            for part in value.split(";"):
                key, _, cookie_value = part.strip().partition("=")
                if key:
                    cookies.setdefault(key, cookie_value)
    cookie = cookies.get(COOKIE_NAME)
    if cookie and cookie.strip():
        return cookie.strip(), "cookie"
    query = scope.get("query_string") or b""
    if query:
        for key, value in parse_qsl(query.decode("latin-1")):
            if key == QUERY_NAME and value.strip():
                return value.strip(), "query"
    return None, ""


async def _reject(send: Any) -> None:
    """401 + 一句能照着做的话（不透露令牌、不透露它从哪来）。"""
    body = json.dumps({
        "detail": (
            "this device needs the access token: open the URL with ?token=… "
            "(the albusWall log prints it), or send the X-AlbusWall-Token header"
        ),
    }).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


# ===========================================================================
# 配对 URL（启动日志 + 「连接其他设备」面板）
# ===========================================================================

def connect_urls(
        host: str,
        port: int,
        token: str,
        *,
        trust_loopback: bool = True,
) -> list[dict[str, str]]:
    """这台机器上可用的入口，``[{label, url}]``（远程的带令牌，本机的看配置）。

    * 只监听回环 → 只有本机那一条（外部设备压根连不上，面板会把这句说出来）；
    * 监听 ``0.0.0.0`` / 某个局域网地址 → 每条非回环地址一条带 ``?token=`` 的 URL，
      外加本机那一条。
    """
    loopback_only = is_loopback(host) or not host.strip() or host.strip() == "localhost"
    entries: list[dict[str, str]] = []

    if loopback_only:
        candidates: tuple[str, ...] = ()
    elif host.strip() in ("0.0.0.0", "::", "[::]"):
        candidates = local_addresses()
    else:
        candidates = (host.strip(),)

    for address in candidates:
        suffix = "" if (trust_loopback and is_loopback(address)) else f"?token={token}"
        entries.append({
            "label": address,
            "url": f"http://{_with_port(address, port)}/{suffix}",
        })

    local_suffix = "" if trust_loopback else f"?token={token}"
    entries.append({
        "label": "this device",
        "url": f"http://127.0.0.1:{port}/{local_suffix}",
    })
    return entries


def _with_port(address: str, port: int) -> str:
    """``host:port``（IPv6 要加方括号，否则 URL 解析不了）。"""
    text = address.strip()
    if ":" in text and not text.startswith("["):
        return f"[{text}]:{port}"
    return f"{text}:{port}"


def cookie_settings() -> dict[str, Any]:
    """``set_cookie`` 的那几项（登录入口与测试共用同一份，避免两处写歪）。"""
    return {
        "key": COOKIE_NAME,
        "path": "/",
        "httponly": True,
        "samesite": "lax",
        "max_age": _COOKIE_MAX_AGE,
    }


def trust_loopback(container: "Container | None" = None) -> bool:
    """``[web] trust_loopback`` 的薄包装（让调用方只 import 本模块）。"""
    return configured_trust_loopback(container)
