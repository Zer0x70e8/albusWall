#
"""``api/app`` —— 进程级动作：退出。

标题栏「更多 → 退出」在 Qt 里是 ``window.request_exit``（关窗口 → 主循环收尾）。
Web 没有窗口可关，等价动作就是**让这个主循环退出**：``WebApplication.quit()``
（置 ``should_exit``，uvicorn 优雅收尾，退出码 0）。

为什么这是一个 HTTP 端点而不是「关掉浏览器标签页」：浏览器标签页和主进程的生命
周期无关 —— 关掉标签页，服务照跑。要真的把服务停掉，得有一条明确的命令。这条
命令的权限边界就是「谁能访问这个回环地址」——本服务没有账号体系（见
``web/application.py`` 的「服务没有认证」），所以和别的写端点同一条边界。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["install"]

#: 主循环的容器键（宿主把选出来的那个 ``MainLoop`` 放在这里）。
MAIN_LOOP_KEY = "main_loop"


def install(app: Any, container: "Container") -> None:
    """把进程级动作挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api/app", tags=["app"])

    @router.post("/quit")
    def quit_app() -> dict[str, Any]:
        """请求主循环退出（等价关闭 Qt 主窗口）。"""
        loop = container.get(MAIN_LOOP_KEY)
        quitter = getattr(loop, "quit", None)
        if not callable(quitter):
            raise HTTPException(
                status_code=503,
                detail="no main loop is registered; nothing to quit",
            )
        quitter(0)
        return {"quitting": True}

    app.include_router(router)
