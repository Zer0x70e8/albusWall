#
"""Web 界面的 ASGI 应用：**主进程就是后台服务**，这里只包一层 HTTP。

这一层只剩三件事，业务路由全在 :mod:`albuswall.web.api` 的各个域模块里：

1. **造应用**（:func:`create_app`）—— 把容器记在 ``app.state.container``，把各域的
   路由挂上，把静态资源挂到 ``/static``，再套上**访问令牌**那层闸门
   （:class:`~albuswall.web.auth.AccessMiddleware`）和它外面的**访问日志**
   （:class:`~albuswall.web.access_log.AccessLogMiddleware`，记「谁连过来了」）；
2. **首页**（``/``）—— 一份壳 HTML（``static/index.html``），界面内容全在
   ``static/`` 下的 CSS / JS 里（没有前端构建步骤：浏览器原生的 ES module）；
3. **探活**（``/api/health``）—— 不碰任何服务，能回就说明主进程还在。

两层的顺序是**先闸门、后日志** —— ``add_middleware`` 后加的在外面：被 401 拒掉
的请求也要留下一条 WARNING，挂在里层就看不见那个响应了。

闸门（对外连接）
================

外面来的设备（局域网里的手机 / 另一台电脑）凭**访问令牌**进来：除了
``/api/health`` 与 ``/api/auth/*``，``/api/*`` 全部要带令牌 —— cookie（首屏
``?token=`` 换来的）、``X-AlbusWall-Token`` 头，或 ``?token=`` 查询参数。本机回环
默认免令牌（``[web] trust_loopback``）。规则的全文与令牌的来处在
:mod:`albuswall.web.auth`；页面壳与静态资源公开（不含数据，登录页就是它们）。

线程边界（唯一的硬约定）
========================

请求处理器跑在 FastAPI 的线程池里（同步 ``def`` 端点被扔进 worker 线程），而服务的
**写入口**必须在主循环线程执行（见 ``albuswall.service.main_loop_service`` 的模块
docstring）。所以：

* **读** —— 服务在请求线程里直接调（:func:`albuswall.web.api.read`），和 IPC 的
  worker 线程同一条规矩（``Connector`` 每线程一个连接）；
* **写** —— 一律 :func:`albuswall.web.api.write`：排队回主循环线程，也就是 Web 主
  循环跑 uvicorn 的那个线程。

这两条不在路由里各写一遍：域模块只写「读写什么」，取服务与排队在
:mod:`albuswall.web.api` 里统一。

容器键
======

服务一律在**请求时**才从容器取（懒构造的工厂第一次取用时才建连接 / 起线程）：请求
进来的时候主进程早就装配完了，取不到就是装配错了 —— 让 :func:`albuswall.web.api.read`
回 503 比默默返回空数据诚实。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from albuswall.__about__ import __title__, __version__
from albuswall.log import getLogger

from .access_log import AccessLogMiddleware
from .api import albums, assets, query as query_api, settings, sources, tags
from .api import app as app_api
from .api import auth as auth_api
from .auth import AccessMiddleware, AccessToken, trust_loopback

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["INDEX_FILE", "STATIC_DIR", "create_app"]

logger = getLogger(__name__)

#: 界面资源目录（随包分发，和本模块同一个目录下的 ``static/``）。
STATIC_DIR = Path(__file__).resolve().parent / "static"
#: 首页：一份壳 HTML，界面内容全在 ``static/`` 下的 CSS / JS 里。
INDEX_FILE = STATIC_DIR / "index.html"


class _FreshStaticFiles(StaticFiles):
    """静态资源带 ``Cache-Control: no-cache``：每次回源验证，没变就 304。

    不加这个头时浏览器会按 ``Last-Modified`` 做**启发式缓存**：改了界面、刷新还是
    旧的那份 —— 「我刚改的怎么没生效」最容易踩的坑。回环上验证一次的开销可以忽略，
    换来的是「刷新一次一定是最新的」（同样的道理也写在 Qt 那边：主题改了立刻生效）。
    """

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(container: Container) -> FastAPI:
    """造 Web 界面的 FastAPI 应用（路由 + 那一份容器引用）。

    Args:
        container: 主进程的依赖容器。服务在**请求时**才从这里取，所以这个函数
            本身不触碰任何服务（``init`` 阶段调用时不会有副作用）。

    Returns:
        配置好的 :class:`fastapi.FastAPI` 实例；交给
        :class:`~albuswall.web.application.WebApplication` 去 serve。
    """
    app = FastAPI(
        title=f"{__title__} web UI",
        version=__version__,
        summary="the running main process is the backend: one domain per module",
    )
    # 别的插件 / 将来的模块要往这上面挂东西时从这里拿容器，不必再到处传。
    app.state.container = container

    # 对外连接那一关：令牌解析一次，中间件挂在**所有路由之前**。
    app.add_middleware(
        AccessMiddleware,
        token=AccessToken.resolve(container),
        trust_loopback=trust_loopback(container),
    )
    # 访问日志（谁连过来了）挂在闸门**外面**：后加的那一层在最外层，被 401 拒掉
    # 的请求也要留下一条 WARNING。两层的分工见 albuswall.web.access_log。
    app.add_middleware(AccessLogMiddleware)

    # ------------------------------------------------------------------ 页面
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        """首页壳（静态 HTML；界面由 ``static/js`` 挂上去）。"""
        if not INDEX_FILE.is_file():
            raise HTTPException(status_code=404, detail="index.html is missing")
        return FileResponse(
            INDEX_FILE,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    if STATIC_DIR.is_dir():
        # CSS / JS / 图标：浏览器直接取，不经 Python。
        app.mount("/static", _FreshStaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------ 探活
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        """探活：能回就是主进程还在、服务还答得上来。"""
        return {"status": "ok", "ui": "web", "version": __version__}

    # ------------------------------------------------------------------ 域
    # 一个域一个模块 + 一行登记：加一个域 = 加一个文件 + 这里一行。
    auth_api.install(app, container)
    albums.install(app, container)
    assets.install(app, container)
    query_api.install(app, container)
    tags.install(app, container)
    sources.install(app, container)
    settings.install(app, container)
    app_api.install(app, container)

    logger.debug("web.server: FastAPI app created (%d routes)", len(app.routes))
    return app
