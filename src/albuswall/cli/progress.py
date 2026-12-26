#
"""进度回传：多段回传的**出站**端（命令 / 服务层 → IPC → CLI）。

一条命令跑得久（清理几千条资产、清空回收站、批量渲染缩略图），用户不该干等
5 秒才知道是不是卡死了。这里给出那个"边跑边说话"的出口：

.. code-block:: python

    from albuswall.cli.progress import report

    report(label="送进回收站", current=500, total=5435, message="3.2 GB")

**没人订阅时它是空操作**，所以命令 / 服务层可以无脑调用——GUI、单测、老客户端
（不发 ``stream`` 的）看到的就只是"没有进度这回事"，一行多余输出都没有。

三层怎么接
----------
1. **传输**：``infrastructure/ipc``。请求带 ``stream: true`` 时端点服务每帧
   ``{"ok": true, "partial": true, "progress": …}`` 发一条中间帧，最后照旧回终帧；
2. **会话**（本模块）：服务端在处理请求时用 :func:`use` 装一个 :class:`Reporter`
   进上下文，命令从 :func:`report` / :func:`current` 取到它；
3. **显示**：``cli.cli`` 把中间帧画成 stderr 上的一行进度条（终端才画）。

为什么用 ``contextvars`` 而不是给 handler 加参数
------------------------------------------------
``cli.commands`` 的 handler 签名是**命令契约**（``Param`` 绑定、AST 契约测试、
插件作者照着写）：多一个形参就是一次破坏性改动，而且绝大多数命令根本不需要
进度。上下文变量让"需要进度的命令"自己取，不需要的照旧是纯函数。

payload 形状（不强制，显示层按自己的需要读）::

    {"label": "送进回收站", "current": 500, "total": 5435, "message": "3.2 GB"}

``total`` 为 ``None`` 表示"总量未知"（显示成计数器 / 不确定进度）；``label``
缺省时显示层用命令名兜底。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Optional

__all__ = ["NO_OP", "Reporter", "current", "report", "use"]

#: 中间帧的最小间隔（秒）。10 帧/秒对"看进度"够用，又不会把 IPC 连接当水管用
#: ——发帧是同步写，太密会反过来拖慢业务命令本身。
MIN_INTERVAL = 0.1


class Reporter:
    """一次请求的进度出口：``emit`` 是服务端给的发帧函数。

    ``emit=None``（没人订阅 / 老客户端 / 直接调服务）时**全部方法都是空操作**，
    不记任何状态、不算数——不想要进度的调用方不该为它付任何代价。
    """

    __slots__ = ("_emit", "_label", "_total", "_last_at", "_last_current")

    def __init__(self, emit: Optional[Any] = None, *, label: str = "") -> None:
        self._emit = emit
        self._label = label
        self._total: Optional[int] = None
        self._last_at = 0.0
        self._last_current: Optional[int] = None

    @property
    def active(self) -> bool:
        """有没有人在听（= 这个 Reporter 会不会真的发帧）。"""
        return self._emit is not None

    def phase(
            self,
            label: str,
            *,
            total: Optional[int] = None,
            message: str = "",
    ) -> None:
        """换一个阶段（``label`` 变了，进度条从该阶段重新计数）。

        阶段切换**总是**发帧（不受节流影响，也不占用下一个节流窗口）：用户需要
        立刻看到"到哪一步了"。

        **同名阶段是空操作**：命令里常见"每报一次都带上当前阶段名"（
        ``report(label="送进回收站", current=i)``），要是每次都当成换阶段，进度条
        就会在每一帧上弹回 0（实测的真机现象：``0/5400 0%`` 与 ``180/5400 3%``
        交替闪）。所以只有**名字真的变了**才算换阶段。
        """
        wanted = str(label)
        if wanted == self._label:
            if total is not None:
                self._total = total          # 总量可以晚知道
            return
        self._label = wanted
        self._total = total
        self._last_current = 0
        self._send(current=0, message=message, force=True)
        # 阶段帧不受节流限制，也不占用下一个节流窗口：紧跟其后的第一条进度
        # 必须能立刻发出去（不然进度条要等 0.1s 才开始动）。
        self._last_at = 0.0

    def update(
            self,
            current: int,
            *,
            total: Optional[int] = None,
            message: str = "",
    ) -> None:
        """报一次进度（按 :data:`MIN_INTERVAL` 节流，相同的值不重复发）。"""
        if total is not None:
            self._total = total
        self._send(current=current, message=message)

    def done(self, message: str = "") -> None:
        """把当前阶段补到 100%（``current == total``），用于收尾那一帧。"""
        if self._total is None:
            return
        self._send(current=self._total, message=message, force=True)

    # ---- 内部 ----

    def _send(
            self,
            *,
            current: int,
            message: str = "",
            force: bool = False,
    ) -> None:
        emit = self._emit
        if emit is None:
            return
        now = time.monotonic()
        if not force:
            if current == self._last_current:
                return
            if now - self._last_at < MIN_INTERVAL:
                return
        self._last_at = now
        self._last_current = current
        try:
            emit({
                "label": self._label,
                "current": int(current),
                "total": self._total,
                "message": str(message or ""),
            })
        except Exception:            # noqa: BLE001 - 进度丢一帧不该掀掉业务命令
            self._emit = None        # 出口坏了就别再试（业务命令继续跑完）


#: 没有订阅者时用的那个 Reporter（空操作）。
NO_OP = Reporter(None)

#: 当前请求的进度出口。没装 → :data:`NO_OP`。
_CURRENT: ContextVar[Optional[Reporter]] = ContextVar(
    "albuswall_cli_progress", default=None,
)


def current() -> Reporter:
    """当前请求的进度出口（没有就是空操作的那个，可无脑调）。"""
    return _CURRENT.get() or NO_OP


def report(
        *,
        label: Optional[str] = None,
        current: Optional[int] = None,
        total: Optional[int] = None,
        message: str = "",
) -> None:
    """报一次进度——**服务层拿到的就是这个函数**（作为 ``progress`` 形参）。

    * 只有 ``label``：换阶段（进度条重新计数，立刻发一帧）；
    * 带 ``current``：报进度（按 :data:`MIN_INTERVAL` 节流）；
    * 两者都给：先换阶段再报第一条进度。

    没人在听（GUI / 单测 / 老客户端）时**什么都不做**。
    """
    reporter = _CURRENT.get() or NO_OP       # 参数里也有个 current，别撞名
    if reporter is NO_OP:
        return
    if label is not None:
        reporter.phase(label, total=total, message=message)
    if current is not None:
        reporter.update(current, total=total, message=message)


@contextmanager
def use(reporter: Optional[Reporter]) -> Iterator[Reporter]:
    """把 ``reporter`` 装成当前上下文（退出时还原）。"""
    active = reporter if reporter is not None else NO_OP
    token = _CURRENT.set(active)
    try:
        yield active
    finally:
        _CURRENT.reset(token)
