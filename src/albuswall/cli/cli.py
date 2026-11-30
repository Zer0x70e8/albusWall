#! /usr/bin/python3
"""albuswall 的客户端入口。

与 ``main.py`` 同构：装配顺序按 ``phase N`` 编号写出来，入口函数只按顺序调用，
不在 import 时发生任何事。``__main__`` 段把结果交给 ``SystemExit``。

命令面已经接通：本地命令在本进程执行（``cli.local``），其余命令经
:func:`_execute` 转发给运行中的实例（``cli.remote``），实例那边由
``cli._service`` 分派、``config.*`` 落到 ``service.config_settings``。六个阶段::

    phase 1  参数解析   ``cli.argv.parse_argv``：argv → ``{"cmd", "args",
                        "kwargs"}``，切词与字面量都按 Python 的标准
    phase 2  配置日志   ``log.cli.setup_cli_logging``：< WARNING 走 stdout，
                        >= WARNING 走 stderr，格式 ``%(message)s``（观感同 print）
    phase 3  本地命令   查 ``cli.local`` 的命令表（``help`` / ``version``）：
                        命中就**立即执行 + 输出 + SystemExit(OK)**，不再往下走；
                        没命中才继续。放在探活**之前**：本地命令不需要实例
    phase 4  探活       ``ipc.probe_instance``：没实例就抛 :class:`NoInstance`
                        （``core.AppError`` 的派生，带 code / exit_code）
    phase 5  远端执行   交给 ``cli.remote.execute``：``config list`` →
                        ``config.list`` → 实例执行 → 拿回 result
    phase 6  输出       执行结果若是 ``str`` 原样打，是 ``dict`` / ``list`` 就
                        按 JSON 缩进打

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

import json
import sys
from typing import Any

from albuswall.core import AppError, ExitCode
from albuswall.infrastructure.ipc import get_endpoint, probe_instance
from albuswall.log import getLogger, setup_cli_logging

from . import local, remote
from .argv import ArgvError, params, parse_argv
from .errors import NoInstance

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
    return setup_cli_logging(__package__, level="INFO")


# ---------------------------------------------------------------------------
# phase 3：本地命令（cli.local；命中就执行、输出、退出）
# ---------------------------------------------------------------------------

def _run_local(request: dict[str, Any]) -> None:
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
    _emit(result)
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
# phase 6：输出
# ---------------------------------------------------------------------------

def _emit(result: Any) -> None:
    """输出执行结果：``str`` 原样，``dict`` / ``list`` 按 JSON 缩进。"""
    if isinstance(result, (dict, list, tuple)):
        _logger.info("%s", json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _logger.info("%s", result)


# ---------------------------------------------------------------------------
# 装配顺序
# ---------------------------------------------------------------------------

def _run(argv: list[str]) -> ExitCode:
    """按 phase 顺序跑一遍客户端；任何 ``AppError`` 都由 :func:`main` 翻译。"""
    # phase 1: 参数解析（cli.argv：POSIX 切词 + Python 字面量取值）
    request = parse_argv(argv)

    # phase 2: 配置日志（后面的打印都走它）
    _setup_logging()

    # phase 3: 本地命令（cli.local；命中即执行 + 输出 + 退出，不再往下走）
    _run_local(request)

    # phase 4: 探活（失败就抛 NoInstance）——本地命令已在上面收尾，不需要实例
    _probe()

    # phase 5: 远端执行（cli.remote：当前占位，接回命令面时只换它的 forward）
    result = remote.execute(request)

    # phase 6: 输出
    _emit(result)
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
    _logger.debug("client requested: argv=%r", tokens)
    try:
        return _run(tokens)
    except ArgvError as e:
        _logger.error("bad arguments: %s", e)
        raise SystemExit(int(ExitCode.USAGE_ERROR)) from e
    except AppError as e:
        _logger.error("%s", e)
        raise SystemExit(int(e.exit_code)) from e


if __name__ == "__main__":
    raise SystemExit(main())
