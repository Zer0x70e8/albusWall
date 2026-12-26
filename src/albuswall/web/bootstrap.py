#
"""Web 界面 boot 层：把被动的 uvicorn 主循环装成一把能用的界面。

对位关系
========

``entry/main.py::_boot`` 编排**宿主**启动的 phase 序列；:mod:`albuswall.ui.bootstrap`
编排 Qt 界面那一半；本模块编排 **Web 界面**那一半。调用方是
``albuswall.plugins.builtin_web``，时机是 ``init`` hook：

=========================  ===================================================
:func:`setup_web`          ``init`` 阶段：``[web]`` 段补读 → 造 FastAPI 应用
                           （路由 + 容器）→ 交给主循环 → ``web_app`` 进容器
=========================  ===================================================

为什么只有 ``init`` 一段
========================

Qt 那边有「装配（``init``）」和「显示（``loop``）」两段，因为窗口得等其它插件
把内容加完再 ``show()``。Web 这边没有窗口要显示：**服务在 ``loop.run()`` 里才
起来**（``WebApplication.run`` 把 ASGI 应用交给 uvicorn），而 ``init`` 之后到
``run()`` 之间还会跑 ``loop`` hook —— 所以「其它插件在 ``on_init`` / ``on_loop``
里往容器里加东西」照样赶得上第一个请求。

容器键（Web 侧唯一的公共契约）
==============================

=============  ============================================================
键             值
=============  ============================================================
``web_loop``   被动 uvicorn 主循环（:class:`~albuswall.web.application.
               WebApplication`）—— 主循环那个选项选出来之后的本体
``web_app``    FastAPI 应用（ASGI app）。其它插件可以 ``container.get(
               "web_app")`` 往它上面挂路由（``@app.get(...)``），只要赶在
               ``loop`` 阶段之前
=============  ============================================================

和 Qt 界面**不冲突也不共存**：一把主循环只能有一个实现。同时要两套界面（Qt
窗口 + Web 页面）不在今天的接线里 —— 那要求 Web 端跑在一个 Qt 进程旁边的从属
线程上，是另一件事。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from albuswall.configue.bootstrap import CONFIGUE_KEY

from .access_log import ensure_access_log_level
from .auth import AccessToken, connect_urls, is_loopback
from .conf import configured_host, configured_port, configured_trust_loopback
from .server import create_app

if TYPE_CHECKING:
    from albuswall.core.container import Container

    from .application import WebApplication

__all__ = ["WEB_APP_KEY", "WEB_LOOP_KEY", "setup_web"]

logger = logging.getLogger(__package__)

#: 容器键：被动 Web 主循环（:class:`~albuswall.web.application.WebApplication`）。
WEB_LOOP_KEY = "web_loop"
#: 容器键：FastAPI 应用（ASGI app）。
WEB_APP_KEY = "web_app"


def setup_web(container: Container, loop: WebApplication) -> Any:
    """Web 界面 boot：补读 ``[web]`` → 造 FastAPI 应用 → 交给主循环。

    由 ``albuswall.plugins.builtin_web`` 在 ``init`` hook 里调用（hook 插在
    ``init`` 列表头部）。这个时机与 Qt 界面对位、也是**必须**的：``entry.main._boot``
    的 phase 6/7 已经把基础设施与服务装进容器，所以此刻造出来的应用里的
    ``container.require("view_service")`` 之类才解析得到；同时早于其它插件的
    ``on_init``，它们可以 ``container.get("web_app")`` 往上挂路由。

    Args:
        container: 依赖容器（与 ``loop`` 同属一次启动）。
        loop: 主循环那个 ``web`` 选项造出来的 uvicorn 主循环；本函数把地址和
            ASGI 应用交给它，它仍是**被动**的（不自己读配置、不自己造路由）。

    Returns:
        建好的 FastAPI 应用（同时登记为 ``container["web_app"]``）。
    """
    # phase 0: ``[web]`` 段是插件阶段才声明的（本包在 builtin_web 的 setup 里
    #   才被 import），晚于 setup_config 的那次 load —— 已声明的行要再读一遍，
    #   用户写在段里的 host / port 才会生效（同 ui/bootstrap 的做法）。
    _reload_declared_rows(container)

    # phase 1: 地址（写坏了退回默认，不拦启动）
    host, port = configured_host(container), configured_port(container)
    loop.set_address(host, port)

    # phase 1.5: 访问日志得看得见（「谁连过来了」）。老配置目录里的
    #   log_config.ini 没有那一节，root 的 WARNING 会把 INFO 全拦掉 ——
    #   这一步只把它抬到 INFO，绝不低于用户已经配的级别。
    ensure_access_log_level()

    # phase 2: 应用（路由 + 容器引用）
    app = create_app(container)
    loop.set_app(app)
    container.set(WEB_APP_KEY, app)

    # 端口在 run() 里才会真的 bind —— 这里只把「打算起在哪」说清楚。
    logger.info("web: FastAPI app attached; will serve http://%s:%s/", host, port)
    _log_endpoints(container, host, port)
    return app


def _log_endpoints(container: Container, host: str, port: int) -> None:
    """把可以打开的那几条 URL 打到日志里（外面来的设备照着输就行）。

    这是**配对的主通道**：令牌是随机生成的，用户得先能看见它。日志只到本机
    （用户自己的 log 目录），与「IPC 的 authkey 落在 0600 的文件里」是同一档信任。

    只监听回环时不给假的远程 URL —— 而是说一句「外部设备连不上，要连就改
    ``[web] host``」。这一句比一条连不上的 URL 有用得多。
    """
    token = AccessToken.resolve(container)
    trust = configured_trust_loopback(container)
    entries = connect_urls(host, port, token.value, trust_loopback=trust)

    if is_loopback(host) or not host.strip() or host.strip() == "localhost":
        logger.info(
            "web: listening on loopback only (%s); other devices cannot connect. "
            "To let them in, set [web] host = 0.0.0.0 (they will need the token).",
            host or "127.0.0.1")
    for entry in entries:
        logger.info("web: open %s", entry["url"])
    logger.info(
        "web: access token (%s) is in the URLs above; paste one in the browser. "
        "Pin [web] token to keep the same token across restarts.",
        token.source)


def _reload_declared_rows(container: Container) -> None:
    """把 Web 层晚声明的行补读一遍（``[web]`` 段）。

    配置器只填充**已声明**的行；本包的 ``@configclass`` 声明发生在
    ``setup_config`` 的 ``load()`` 之后，所以必须再读一次，用户写下的
    ``[web] host`` / ``[web] port`` 才会生效。

    失败只记日志：一个配置重读失败不该拦住 Web 界面（退回默认地址即可）。
    """
    facade = container.get(CONFIGUE_KEY)
    if facade is None:
        return
    try:
        facade.reload()
    except Exception:
        logger.warning("web.bootstrap: config reload failed", exc_info=True)
