#
"""当前请求的身份：给日志用的 ``METHOD path``（contextvar）。

**为什么需要它**：``web.api`` 里的错误是被 :func:`~albuswall.web.api.domain_errors`
翻译成 HTTP 状态码的 —— 翻译完就只剩一条 ``HTTPException``。要在服务端日志里说清
「哪条请求」出了什么事，就得在**处理请求的那一刻**把身份留住。

放 contextvar 而不是 ``request.state``：``domain_errors()`` 是各端点里的
``with`` 块，手上没有 ``Request`` 对象；contextvar 由中间件在进入时设置，
同一个任务（ASGI 请求）里的任何一层都能读到。

**谁写它**：:class:`albuswall.web.access_log.AccessLogMiddleware` —— 那条每请求行
用的就是同一个 scope，所以「访问日志里的那行」与「api 报的那条错」天然对得上。

**谁读它**：:func:`current_request_line`（``web.api`` 的 400 / 404 / 503 / 500
日志）。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

__all__ = ["current_request_line", "request_scope"]

#: 当前请求的 ``(method, path)``；不在请求里（单测直接调、启动期）→ ``None``。
_CURRENT: ContextVar[tuple[str, str] | None] = ContextVar(
    "albuswall_web_request", default=None,
)


@contextmanager
def request_scope(scope: Any) -> Iterator[None]:
    """把 ASGI ``scope`` 的 ``METHOD path`` 记成「当前请求」，退出即还原。

    Args:
        scope: ASGI scope（或任何有 ``method`` / ``path`` 的映射）。
    """
    token = _CURRENT.set(_line_of(scope))
    try:
        yield
    finally:
        _CURRENT.reset(token)


def current_request_line() -> str:
    """当前请求的 ``METHOD path``；没有上下文 → ``"-"``（日志里别打 ``None``）。"""
    line = _CURRENT.get()
    return line if line else "-"


def _line_of(scope: Any) -> tuple[str, str] | None:
    """scope → ``(method, path)``；拿不到就 ``None``（非 http 的 scope 是常态）。"""
    try:
        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
    except Exception:                       # noqa: BLE001 - 打日志用，不该抛
        return None
    if not method and not path:
        return None
    return (method, path)
