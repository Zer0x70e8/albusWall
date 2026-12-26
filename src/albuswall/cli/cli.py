#! /usr/bin/python3
"""albuswall 的客户端入口。

与 ``entry/main.py`` 同构：装配顺序按 ``phase N`` 编号写出来，入口函数只按顺序调用，
不在 import 时发生任何事。``__main__`` 段把结果交给 ``SystemExit``。

命令面已经接通：本地命令在本进程执行（``cli.local``），其余命令经
:func:`_execute` 转发给运行中的实例（``cli.remote``），实例那边由
``cli._service`` 分派、``config.*`` 落到 ``service.config_settings``。六个阶段::

    phase 1  参数解析   ``cli.argv.parse_argv``：argv → ``{"cmd", "args",
                        "kwargs"}``，切词与字面量都按 Python 的标准。
                        紧跟着 ``cli.render.output_options`` 把 ``--json`` /
                        ``--format`` 这类**客户端**显示选项解析
                        出来并从请求里摘掉：它们不能被转发给实例，也不该进
                        handler 的参数
    phase 2  配置日志   ``log.cli.setup_cli_logging``：< WARNING 走 stdout，
                        >= WARNING 走 stderr，格式 ``%(message)s``（观感同 print）
    phase 3  本地命令   查 ``cli.local`` 的命令表（``help`` / ``version``）：
                        命中就**立即执行 + 输出 + SystemExit(OK)**，不再往下走；
                        没命中才继续。放在探活**之前**：本地命令不需要实例
    phase 4  探活       ``ipc.probe_instance``：没实例就抛 :class:`NoInstance`
                        （``core.AppError`` 的派生，带 code / exit_code）
    phase 5  远端执行   交给 ``cli.remote.execute``：``config list`` →
                        ``config.list`` → 实例执行 → 拿回 result。长命令走
                        **多段回传**：中间帧经 ``on_progress`` 进来，
                        :class:`_ProgressView` 把进度画在 stderr 一行上
                        （只在 stderr 是终端时画，收尾擦掉）
    phase 6  输出       ``cli.render.render``：默认给人看（对齐的
                        ``key: value`` / 表格），``--json`` 给脚本看（自动美化
                        的 JSON，结果里嵌的 JSON 文本也解出来美化），
                        ``--compact`` 则是不缩进的那一版

输出友好化（旧 ``service/command/handlers/_render.py`` 那套）全在
``cli.render``：CJK 对齐、``✓`` / ``-`` 布尔标记、``--json`` / ``--format``
两种写法归一。命令实现（``cli.commands``）因此只返回结构，不打印。

退出语义（改之前先读）：

* 进程退出**只能**抛 ``SystemExit`` 或其派生类——``__main__`` 与
  ``core.runtime.Runtime`` 都是按 ``SystemExit`` 识别「请求退出」的；
* ``core.exit_codes.ExitCode`` 是退出码枚举，**不是异常**：``raise ExitCode.X``
  会 ``TypeError``，所以一律 ``SystemExit(int(ExitCode.X))``；
* 业务失败抛 ``core.AppError`` 的派生类（见 ``cli.errors``：``NoInstance`` /
  ``RemoteFailed``），由 :func:`main` 统一翻译成 ``SystemExit(int(exit_code))``——
  异常家族只有 core 这一套，远端的退出码也跟着服务端走；
* 参数不合法（:class:`cli.argv.ArgvError`）是**用法**错误，由 :func:`main`
  翻成 ``SystemExit(int(ExitCode.USAGE_ERROR))``。
"""

from __future__ import annotations

import shutil
import sys
import time
from typing import Any

from albuswall.core import AppError, ExitCode
from albuswall.infrastructure.ipc import get_endpoint, probe_instance
from albuswall.log import getLogger, setup_cli_logging

from . import local, remote
from .argv import ArgvError, params, parse_argv
from .errors import NoInstance
from .render import (
    DEFAULT_FORMAT,
    display_width,
    output_options,
    progress_line,
    render,
)

#: 走 ``__package__`` 而不是 ``__name__``：``python -m albuswall.cli.cli`` 下
#: ``__name__`` 是 ``"__main__"``，而 ``__package__`` 仍是 ``"albuswall.cli"``，
#: 正好是 phase 2 配置的那个 logger 名（不用再重绑一次）。
_logger = getLogger(__package__)

#: 探活超时（秒）：客户端不该为了「问一句在不在」等太久。
_PROBE_TIMEOUT = 1.5


# ---------------------------------------------------------------------------
# 异常：见 ``cli.errors``（core.AppError 的派生，code 走协议、exit_code 走进程）
#
# 这里只收下 ``NoInstance`` 作为公开名字（探活失败），其余按需从 ``cli.errors``
# 取：``RemoteFailed`` 由 ``cli.remote`` 抛，``BadRequest`` / ``UnknownCommand``
# 是服务端那一侧。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# phase 2：配置日志
# ---------------------------------------------------------------------------

def _setup_logging() -> Any:
    """CLI 专用日志：``< WARNING`` → stdout，``>= WARNING`` → stderr。"""
    # 正常导入时 ``__package__`` 就是 ``albuswall.cli``；只有直接运行本文件
    # 才为 ``None``，那时退化成模块全名作兜底。
    return setup_cli_logging(__package__ or __name__, level="INFO")


# ---------------------------------------------------------------------------
# phase 3：本地命令（cli.local；命中就执行、输出、退出）
# ---------------------------------------------------------------------------

def _run_local(
        request: dict[str, Any],
        fmt: str = DEFAULT_FORMAT,
) -> None:
    """phase 3：查 ``cli.local`` 的命令表。

    命中 → 执行 → 输出（:func:`_emit`）→ ``raise SystemExit(OK)``：这条路径
    **到此结束**，不再进 phase 4 探活、phase 5 远端执行与 phase 6 的二次输出；
    退出码就是 ``int(ExitCode.OK)``。

    没命中 → 正常返回，让后面几个阶段去处理远端命令。命令自己失败时抛
    ``core.AppError`` 的派生，由 :func:`main` 统一翻译成 ``SystemExit``。
    """
    handler = local.lookup(request.get("cmd"))
    if handler is None:
        return
    result = handler(params(request))
    _emit(result, fmt)
    raise SystemExit(int(ExitCode.OK))


# ---------------------------------------------------------------------------
# phase 4：探活
# ---------------------------------------------------------------------------

def _probe() -> dict[str, Any]:
    """探活；没有实例就抛 :class:`NoInstance`（不返回 None 让调用方猜）。

    端点拥有者「在但没响应」（``stalled``）不算失败：IPC 的判定是保守存活，
    客户端只警告一句就继续——真正的失败留给真正的请求去暴露。
    """
    info = probe_instance(timeout=_PROBE_TIMEOUT)
    if info is None:
        raise NoInstance(get_endpoint())
    if info.get("stalled"):
        _logger.warning("endpoint is held but the instance is unresponsive: %s",
                        info.get("endpoint"))
    return info


# ---------------------------------------------------------------------------
# phase 6：输出（cli.render 是唯一的渲染层）
# ---------------------------------------------------------------------------

def _emit(result: Any, fmt: str = DEFAULT_FORMAT) -> None:
    """输出执行结果：格式与对齐交给 :func:`cli.render.render`。

    ``fmt`` 是 ``"table"``（默认，给人看）、``"json"``（美化过的 JSON，给脚本看）
    或 ``"compact"``（不缩进的 JSON），由 :func:`cli.render.output_options` 从
    命令行解析出来。
    """
    _logger.info("%s", render(result, fmt))


# ---------------------------------------------------------------------------
# phase 5 的旁支：进度条（多段回传的可视化，只在 stderr 是终端时画）
# ---------------------------------------------------------------------------

class _ProgressView:
    """把中间帧画成 **stderr 上的一行**（``\\r`` 原地刷新，收尾清掉）。

    三条规矩，都是为了不破坏"stdout 是结果"这条契约：

    * 画在 **stderr**：``--json`` 的 stdout 插进管道 / 重定向到文件时不会被进度
      帧污染（用户要看进度就是看终端，看结果才接管道）；
    * **只在终端画**（``stderr.isatty()``）：非终端（管道 / 日志 / CI）一个字节
      都不写 —— 没人会去解析"进度"，留一堆刷屏的 ``\\r`` 只会坏事；
    * 收尾**擦掉**：命令跑完把这一行清空，最终结果才是最后留在屏幕上的东西。
    """

    def __init__(
            self,
            stream: Any = None,
            *,
            fallback_label: str = "",
            enabled: bool | None = None,
    ) -> None:
        self._stream = sys.stderr if stream is None else stream
        self._label = fallback_label
        if enabled is None:
            isatty = getattr(self._stream, "isatty", None)
            enabled = bool(isatty()) if callable(isatty) else False
        self._enabled = bool(enabled)
        self._drawn_width = 0

    @property
    def enabled(self) -> bool:
        """这个视图会不会真的写东西（非终端 → False）。"""
        return self._enabled

    def _columns(self) -> int:
        try:
            columns = shutil.get_terminal_size((80, 24)).columns
        except Exception:                 # noqa: BLE001 - 拿不到就按 80 列
            columns = 80
        return max(20, columns - 1)       # 留一列防行尾自动换行

    def show(self, payload: Any) -> None:
        """收一条进度帧（``cli.remote.execute`` 的 ``on_progress`` 回调）。"""
        if not self._enabled:
            return
        line = progress_line(
            payload if isinstance(payload, dict) else {},
            width=self._columns(), fallback_label=self._label,
        )
        width = display_width(line)
        padding = " " * max(0, self._drawn_width - width)
        self._stream.write("\r" + line + padding)
        self._stream.flush()
        self._drawn_width = max(width, self._drawn_width)

    def clear(self) -> None:
        """擦掉进度行（跑完 / 失败都要调：最后留在屏幕上的只能有结果或错误）。"""
        if not self._enabled or not self._drawn_width:
            return
        self._stream.write("\r" + " " * self._drawn_width + "\r")
        self._stream.flush()
        self._drawn_width = 0


# ---------------------------------------------------------------------------
# 装配顺序
# ---------------------------------------------------------------------------

def _run(argv: list[str]) -> ExitCode:
    """按 phase 顺序跑一遍客户端；任何 ``AppError`` 都由 :func:`main` 翻译。"""
    # phase 1: 参数解析（cli.argv：POSIX 切词 + Python 字面量取值）
    request = parse_argv(argv)

    # phase 2: 配置日志（后面的打印都走它）
    _setup_logging()

    # phase 1b: 输出选项（cli.render：--json / --format 从请求里摘掉，它们只
    # 属于客户端，转发给实例只会变成 handler 的意外参数）。
    # 排在 phase 2 之后：格式写错也要能用配置好的 logger 报出来。
    fmt, request = output_options(request)

    # phase 3: 本地命令（cli.local；命中即执行 + 输出 + 退出，不再往下走）
    _run_local(request, fmt)

    # phase 4: 探活（失败就抛 NoInstance）——本地命令已在上面收尾，不需要实例
    _probe()

    # phase 5: 远端执行（cli.remote）+ 旁支：把服务端回来的进度帧画成
    # stderr 上的进度条（终端才画；非终端自动静默 —— 见 _ProgressView）。
    view = _ProgressView(fallback_label=str(request.get("cmd") or ""))
    try:
        result = remote.execute(request, on_progress=view.show)
    finally:
        # 成功 / 失败都要擦掉进度行：屏幕上最后留下的只能是结果或错误。
        view.clear()

    # phase 6: 输出
    _emit(result, fmt)
    return ExitCode.OK


def main(argv: list[str] | None = None) -> ExitCode:
    """客户端进程入口：``argv``（不含程序名）→ 退出码。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``；
            空列表等价于 ``["help"]``（入口开关 ``--cli`` 摘掉后就是这个形态）。

    Returns:
        :data:`~albuswall.core.ExitCode.OK`——远端调用成功（结果已由 phase 6
        输出）。本地命令走的是 ``SystemExit(OK)``，不经过这里。

    Raises:
        SystemExit: ``AppError`` 的派生（例如探活失败的 :class:`NoInstance`）
            在这里被翻译成 ``SystemExit(int(exit_code))``：进程退出只认
            ``SystemExit`` 这一族。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not tokens:
        # 空调用 = 帮助：``python -m albuswall --cli`` 摘掉开关后就是空 argv，
        # 此时让用户拿到命令表，而不是去连一个可能不在的实例。
        tokens = ["help"]
    # INFO 而不是 DEBUG：客户端 logger 在 phase 2 被设成 INFO（见
    # ``log.cli.setup_cli_logging``），DEBUG 这一条**永远打不出来**。
    # 而「用户到底敲了什么」是排查任何客户端问题的第一句话。
    _logger.info("client requested: argv=%s", " ".join(tokens))
    started = time.monotonic()
    try:
        return _run(tokens)
    except ArgvError as e:
        # 客户端日志的格式是 ``%(message)s``（观感同 print）：一条错误就得说全
        # 「哪条命令、错在哪、退出码」—— 以前只有一句裸文本。
        _logger.error(
            "command failed: argv=%s -> bad arguments: %s (exit=%d)",
            " ".join(tokens), e, int(ExitCode.USAGE_ERROR),
        )
        raise SystemExit(int(ExitCode.USAGE_ERROR)) from e
    except AppError as e:
        _logger.error(
            "command failed: argv=%s -> %s [code=%s exit=%s] in %.1f ms",
            " ".join(tokens), e, getattr(e, "code", "-"),
            getattr(e, "exit_code", "-"), (time.monotonic() - started) * 1000,
        )
        raise SystemExit(int(e.exit_code)) from e


if __name__ == "__main__":
    raise SystemExit(main())
