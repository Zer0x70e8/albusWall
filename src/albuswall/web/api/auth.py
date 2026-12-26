#
"""``api/auth`` —— 访问令牌：状态 / 换 cookie / 登出 / 配对链接。

四个端点的分工
==============

============================  ==================================================
``GET  /api/auth/status``     **公开**。这个客户端要不要令牌、给没给对。
                              前端据此决定「直接进界面」还是「弹登录框」。
``POST /api/auth/session``    **公开**。带 ``{"token": "…"}`` 换一个 cookie
                              （``HttpOnly`` / ``SameSite=Lax``）。令牌不对是 401。
``POST /api/auth/logout``     **公开**。清 cookie（登出不需要令牌 —— 清自己的
                              cookie 不该被拦住）。
``GET  /api/auth/link``       **要令牌**。这台机器上可用的入口 URL（远程的带
                              ``?token=``），给「连接其他设备」面板用。既然调用方
                              已经带着令牌，把令牌交回去不算多给权限。
============================  ==================================================

规则本身在 :mod:`albuswall.web.auth`（中间件在那里）；这里只是把同一份判断
暴露成 JSON，好让界面知道「现在该不该弹登录框」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from albuswall.log import getLogger

from ..auth import (
    COOKIE_NAME,
    HEADER_NAME,
    QUERY_NAME,
    AccessToken,
    connect_urls,
    cookie_settings,
    is_loopback,
    trust_loopback,
)
from ..conf import configured_host, configured_port

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["TokenBody", "install"]

logger = getLogger(__name__)


class TokenBody(BaseModel):
    """``POST /api/auth/session`` 的请求体。"""

    token: str = ""


def install(app: Any, container: "Container") -> None:
    """把认证域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    # ------------------------------------------------------------------ 公开
    @router.get("/status")
    def auth_status(request: Request) -> dict[str, Any]:
        """这个客户端要不要令牌、现在给没给对。

        ``required`` 是**这个请求**的结论（回环 + ``trust_loopback`` 时是 ``False``），
        不是「服务器有没有开认证」—— 非回环永远要令牌，那条规则不随配置变化。
        """
        token = AccessToken.resolve(container)
        trust = trust_loopback(container)
        client = _client_host(request)
        local = is_loopback(client)
        presented = _presented(request)
        authenticated = (trust and local) or token.matches(presented)
        return {
            "local": local,
            # 服务器**看到**的来源地址：界面上会把它显示在登录页里 —— 排障时
            # 「是不是走隧道（回环）」一眼就能看出来，不用去翻日志。
            "client": client,
            "trust_loopback": trust,
            "required": not (trust and local),
            "authenticated": authenticated,
        }

    @router.post("/session")
    def create_session(body: TokenBody, response: Response,
                       request: Request) -> dict[str, Any]:
        """拿令牌换一个 cookie（前端在登录框 / 首屏 ``?token=`` 时调它）。"""
        token = AccessToken.resolve(container)
        if not token.matches(body.token):
            # 注意：不区分「没给」和「给错了」—— 对暴力猜令牌的人来说是一样的
            raise HTTPException(status_code=401, detail="wrong access token")
        response.set_cookie(value=token.value, **cookie_settings())
        # 「谁配对成功过」比「谁被放行过」更值得记：设备列表里多出来一台，出
        # 处就是这一行（令牌本身当然不记，只记来源地址）。被拒的那一次不进这里，
        # 由访问日志记成 WARNING。
        logger.info(
            "web.auth: %s paired with the access token (%s)",
            _client_host(request) or "unknown client",
            _user_agent(request) or "no user-agent")
        return {"ok": True}

    @router.post("/logout")
    def logout(response: Response) -> dict[str, Any]:
        """登出：把这个浏览器手里的 cookie 清掉。"""
        response.delete_cookie(COOKIE_NAME, path="/")
        return {"ok": True}

    # ------------------------------------------------------------------ 要令牌
    @router.get("/link")
    def connect_link() -> dict[str, Any]:
        """这台机器上可用的入口（给「连接其他设备」面板）。

        ``loopback_only`` 是「只监听回环」的意思：这时外部设备压根连不上，面板
        应该直接说这一句，而不是给一个连不上的 URL。
        """
        token = AccessToken.resolve(container)
        host = configured_host(container)
        port = configured_port(container)
        urls = connect_urls(
            host, port, token.value, trust_loopback=trust_loopback(container))
        return {
            "token": token.value,
            "token_source": token.source,
            "host": host,
            "port": port,
            "loopback_only": len(urls) <= 1,
            "urls": urls,
        }

    app.include_router(router)


def _client_host(request: Request) -> str:
    """请求方地址（``Request.client`` 在直连时才有；反代后面就是反代的地址）。"""
    client = getattr(request, "client", None)
    return str(client.host) if client is not None else ""


def _user_agent(request: Request) -> str:
    """请求方的 User-Agent（谁家的浏览器 / curl）；太长就截断。"""
    text = " ".join((request.headers.get("user-agent") or "").split())
    return text if len(text) <= 120 else text[:119] + "…"


def _presented(request: Request) -> str | None:
    """请求里带的令牌：请求头 → cookie → 查询参数（与中间件同一个顺序）。"""
    header = request.headers.get(HEADER_NAME)
    if header and header.strip():
        return header.strip()
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie and cookie.strip():
        return cookie.strip()
    query = request.query_params.get(QUERY_NAME)
    if query and query.strip():
        return query.strip()
    return None
