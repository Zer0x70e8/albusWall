#
"""Web 主循环：一个**被动**的 uvicorn 服务器。

它和 :class:`~albuswall.ui.application.Application` 是同一个位置上的另一个实现
——主循环那个容器键（``main_loop``）的又一个候选，由
``albuswall.plugins.builtin_web`` 登记成 ``web`` 选项，
``[plugin] main_loop = web`` 选中它。

「被动」是同一层的意思：本类只回答「事件循环怎么跑」——把 ASGI 应用交给
uvicorn、阻塞直到退出、把退出码带出来、线程安全地把回调排回主循环线程。它
**不**建路由、**不**读配置、**不**注册 hook；Web 界面的装配（读 ``[web]`` →
造 FastAPI 应用 → 放进容器）全在 :mod:`albuswall.web.bootstrap`，由
``builtin_web`` 插件在 ``init`` hook 里调用一次。所以「换主循环」= 换掉这个类，
「只换界面内容」= 不碰它，改容器里的 ``web_app``。

主进程就是后台服务
==================

Web 界面**不**另起一个进程、也不走 IPC：请求处理器拿到的容器是主进程那一个，
服务直接调（见 :mod:`albuswall.web.server`）。因此两条线程约定必须成立：

* **读路径**（仓储查询）在请求线程里直接调 —— 和 IPC 的 worker 线程同一条规矩，
  ``Connector`` 每线程一个连接，随便哪个线程读都安全；
* **写路径**走 ``main_loop_service.call(fn)`` 排队回**主循环线程** —— 也就是本类
  跑 uvicorn 的那个线程（``loop.run()`` 所在线程），``TrackingState`` 的属主线程
  契约与 ``Signal`` 的同步派发才成立。

``call_soon`` 因此必须真的可用：本类在 ``serve`` 一开始就把事件循环记下来，
跨线程投递走 ``loop.call_soon_threadsafe``。**主循环还没起来时**
（``_loop is None``，例如请求处理器在 ``run()`` 之前被调用）抛
``NotImplementedError``，这与 :class:`~albuswall.core.main_loop.MainLoop` 基类
的约定一致：``MainLoopService`` 据此退化为同步执行，而不是卡死等一个永远不会
出现的循环。

``--headless`` 对本实现没有意义
==============================

没有窗口可藏：Web 主循环本身就是服务。所以本类不看
:data:`~albuswall.entry.entrypoint.HEADLESS_KEY`（也不看 ``ALBUSWALL_HEADLESS``）——
写成 ``[plugin] main_loop = web`` 就是要起服务。要「什么都不起」请用
``headless`` 那个主循环。

对外连接（访问令牌）
====================

``uvicorn`` 只绑 ``[web] host`` / ``[web] port`` 指定的地址（默认只回环）。要让
**别的设备**（局域网里的手机 / 另一台电脑）连进来，把 ``[web] host`` 改成
``0.0.0.0``：那时远程请求**一律要带访问令牌**（本机回环默认免令牌）。令牌、cookie、
配对 URL 都在 :mod:`albuswall.web.auth`；这一层（主循环）只负责把应用绑上去，不认识
令牌，也不做任何判断 —— 闸门在 ASGI 应用那一侧（``web/auth.py`` 的中间件）。
"""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Callable
from typing import Any

import uvicorn

from albuswall.core import ExitCode, MainLoop
from albuswall.log import getLogger

__all__ = ["WebApplication"]

logger = getLogger(__package__)

_Soon = Callable[[], None]

#: 需要映射为退出码的进程信号（与其它主循环同一套约定：128 + signum）。
_QUIT_SIGNALS: tuple[tuple[int, int], ...] = (
    (signal.SIGINT, 130),
    (signal.SIGTERM, 143),
)


class _Server(uvicorn.Server):
    """uvicorn ``Server`` 的两处小改动。

    * ``install_signal_handlers`` 不装 —— 信号由 :class:`WebApplication` 自己装，
      退出码才和其它主循环一致（130 / 143）。uvicorn 自己的处理器只置
      ``should_exit``，不记退出码；
    * ``serve`` 一开始就把事件循环交出去 —— ``run()`` 之外拿不到那个循环，而
      ``call_soon`` 要靠它跨线程投递。
    """

    def __init__(
            self,
            config: uvicorn.Config,
            on_loop: Callable[[asyncio.AbstractEventLoop], None] | None = None,
    ) -> None:
        super().__init__(config)
        self._on_loop = on_loop

    def install_signal_handlers(self) -> None:
        """不装 uvicorn 的处理器（见类 docstring）。"""
        return None

    async def serve(self, sockets: list[Any] | None = None) -> None:
        if self._on_loop is not None:
            self._on_loop(asyncio.get_running_loop())
        await super().serve(sockets=sockets)


class WebApplication(MainLoop):
    """被动 Web 主循环：uvicorn 跑一个 ASGI 应用，阻塞到退出。

    生命周期只有三段（都在主线程）：

    * ``__init__`` —— 什么也不做，只记下「还没有应用、还没起来」；
    * ``run()``    —— 起 uvicorn，阻塞到 ``quit()`` / 信号；返回退出码；
    * ``quit()``   —— 请求退出（``should_exit``）；``call_soon`` 线程安全地把
      回调排回主循环线程。

    应用与地址由装配层交进来（``set_app`` / ``set_address``），因为它们来自
    配置 —— 本类不读配置，也不 import 配置层。
    """

    def __init__(self, *, host: str = "", port: int = 0) -> None:
        #: 退出码：0 = 正常退出；信号 = 128 + signum（与其它主循环一致）。
        self.code: int = 0
        self._app: Any = None
        self._host = host
        self._port = int(port)
        self._server: _Server | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._signals_installed = False

    # ---------------- 装配（装配层调用，不是主循环协议） ----------------
    def set_app(self, app: Any) -> None:
        """交给本主循环要 serve 的 ASGI 应用（装配层在 ``init`` 阶段调用）。"""
        self._app = app

    @property
    def app(self) -> Any:
        """当前挂着的 ASGI 应用（``None`` = 还没装配）。"""
        return self._app

    def set_address(self, host: str, port: int) -> None:
        """设置监听地址（``[web] host`` / ``[web] port``）。"""
        self._host = host
        self._port = int(port)

    @property
    def address(self) -> tuple[str, int]:
        """当前监听地址 ``(host, port)``。"""
        return self._host, self._port

    # ---------------- MainLoop 协议 ----------------
    def run(self) -> int | ExitCode:
        """把 ASGI 应用交给 uvicorn，阻塞到退出；返回退出码。"""
        if self._app is None:
            # 没有装配过应用：这是装配错误，不是正常运行。不抛异常——启动路径
            # 上抛异常只会变成一条看不懂的回溯，退出码 1 已经足够说明问题。
            logger.error(
                "web: no ASGI app attached (setup_web never ran); "
                "nothing to serve")
            self.code = 1
            return self.code

        config = uvicorn.Config(
            self._app,
            host=self._host,
            port=self._port,
            # 不配置日志：uvicorn 的 logger 走进程里已经装好的那一套
            # （``albuswall.log``），不另起格式 / handler。
            log_config=None,
            # 访问日志由 ``albuswall.web.access_log`` 记（挂在 ASGI 应用上）：
            # uvicorn 那一行只有「地址 + 方法 + 路径 + 状态码」，没有**鉴权结论**
            # ——「这个远程请求是带着对的令牌进来的还是被拒了」正是这里最想知道的
            # 事。两层都记就是同一个请求写两遍，所以这里关掉。
            access_log=False,
        )
        self._server = _Server(config, on_loop=self._bind_loop)
        self._install_signals()
        logger.info("web: serving on http://%s:%s/", self._host, self._port)
        try:
            self._server.run()
        finally:
            self._loop = None
            self._server = None
        logger.debug("web: server stopped (code=%s)", self.code)
        return self.code

    # noinspection PyMethodOverriding
    def quit(self, code: int | ExitCode | None = None) -> None:
        """请求退出：置 ``should_exit`` 让 uvicorn 优雅收尾（线程安全）。"""
        if code is not None:
            self.code = int(code)
        server = self._server
        if server is not None:
            server.should_exit = True

    def call_soon(self, fn: _Soon) -> None:
        """线程安全：把 ``fn`` 排到主循环线程（跑 uvicorn 的那个线程）执行。

        主循环还没起来时抛 ``NotImplementedError``：``MainLoopService`` 据此退化
        为同步执行（见 ``service/main_loop_service.py`` 的分支 2/3），而不是排进
        一个不存在的循环里等到超时。
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            raise NotImplementedError(
                "web main loop is not running; "
                "cross-thread dispatch is unavailable")
        loop.call_soon_threadsafe(self._run_safely, fn)

    # ---------------- 内部 ----------------
    def _bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """记下事件循环（``serve`` 一开始调用，在它自己的线程里）。"""
        self._loop = loop
        logger.debug("web: asyncio loop bound (%s)", type(loop).__name__)

    def _run_safely(self, fn: _Soon) -> None:
        """在主循环线程执行排进来的回调：异常不许把服务器掀了。"""
        try:
            fn()
        except SystemExit as exc:
            # 回调里 raise SystemExit 等价于请求退出（与其它主循环同语义）。
            self.quit(exc.code if isinstance(exc.code, int) else 0)
        except Exception:
            logger.exception("web: scheduled callback failed")

    def _install_signals(self) -> None:
        """装 SIGINT / SIGTERM 处理器：退出码 = 128 + signum。

        只在主线程装（信号处理器只能装在主线程）；``run`` 被重复调用也只装一次。
        """
        if self._signals_installed:
            return
        if threading.current_thread() is not threading.main_thread():
            logger.debug("web: not the main thread, skipping signal handlers")
            return
        self._signals_installed = True
        for sig, code in _QUIT_SIGNALS:
            try:
                signal.signal(sig, self._make_handler(code))
            except (ValueError, OSError):
                logger.debug("web: cannot install handler for %s", sig)

    def _make_handler(self, code: int) -> Callable[[int, Any], None]:
        """造一个绑定到本实例的信号处理器（闭包持有 ``self``）。"""

        def _handler(signum: int, _frame: Any) -> None:
            logger.debug("web: received signal %s", signum)
            self.quit(code)

        return _handler
