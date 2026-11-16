#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""Command line user interface.

Architecture
------------
The command registry lives on the running instance (server side).
The CLI knows nothing about which business commands exist; it only adapts
argv into an IPC request, ships it, and renders the reply.

    argv ──► 硬编码: version / help / -h / --help
         ──► 解析:    method + args + kwargs  ──►  IPC  ──►  echo

参数解析规则**只有一份**，在 :mod:`albuswall1.command.argv`（POSIX sh
切词 + Python 字面量取值）：

    value           -> args.append(literal(value))
    --key=value     -> kwargs[key] = literal(value)
    --key a b c     -> kwargs[key] = 0 个 → True / 1 个 → 该值 / 多个 → 列表
    -x / -xyz       -> 同 --key（不做短选项聚合）
    --no-key        -> kwargs[key] = False
    --              -> 之后全部按位置参数处理
    负数 -1 / -2.5  -> 位置参数（不当选项）

literal() 是 ``ast.literal_eval``：True/False/None/数字/容器都能写，
失败则保留原始字符串。业务命令注册表在服务端，客户端不做 schema 校验。
"""

from __future__ import annotations

import json
import sys

import albuswall1
from albuswall1.command.argv import ArgvError, parse_argv
from albuswall1.core.exit_codes import ExitCode
from albuswall1.infrastructure.ipc import (
    PROTOCOL_VERSION,
    IpcClient,
    IpcError,
    IpcRemoteError,
    IpcTimeout,
    IpcUnavailable,
)
from albuswall1.log import getLogger, setup_cli_logging

_log = getLogger(__name__)

_HELP_FLAGS = ("help", "-h", "--help")
_VERSION_FLAGS = ("version", "-v", "--version")

_HELP_METHOD = "help"

_DEFAULT_TIMEOUT = 3.0


# ---- 参数解析 ----

def parse_cli_args(tokens: list[str]) -> tuple[list, dict]:
    """``argv``（不含命令名）→ ``(args, kwargs)``。

    :func:`albuswall1.command.argv.parse_argv` 的薄包装：命令名占位后再拆出
    ``args/kwargs``，给「只要 params」的调用点用。规则本身不在本文件，
    改标准请改 ``command/argv.py``。
    """
    parsed = parse_argv(["", *tokens])
    return parsed.args, parsed.kwargs


# ---- 入口 ----

def run_cli(argv: list[str]) -> int:
    """入口：version / help 特殊处理，其余 argv 解析后转发。"""
    # 必须在**这里**重新绑定 ``_log``，不能只靠模块级那一次 ``getLogger``：
    #
    # * 走 ``python -m albuswall1.cli`` 时本文件是以 ``__main__`` 执行的，
    #   模块级 ``_log`` 的名字因此是 ``"__main__"``，而 ``setup_cli_logging()``
    #   配置的是 ``"albuswall1.cli"`` —— 不重绑，``_log.info`` 全被 root 的
    #   WARNING 挡掉，CLI 会「退出码 0 但一个字都不打印」。
    # * 走 ``albusctl`` 控制台脚本时名字才对得上，重绑也无害（幂等）。
    global _log
    _log = setup_cli_logging()

    # ``--cli`` 是"强制走客户端"的开关（``entrypoint._CLIENT_FLAGS``）：它只
    # 影响 entrypoint 的分支判断，不该被当成命令名。剥掉它，否则
    # ``albuswall1 --cli task stats`` 会去找一条叫 ``--cli`` 的命令。
    argv = [tok for tok in argv if tok != "--cli"]

    if not argv or argv[0] in _HELP_FLAGS:
        return _run_help(argv[1:])

    if argv[0] in _VERSION_FLAGS:
        _log.info(
            "project_version: %s\n"
            "cli_protocol_version: %s",
            albuswall1.__version__,
            PROTOCOL_VERSION
        )
        return 0

    try:
        parsed = parse_argv(argv)
    except ArgvError as e:
        _log.error("参数解析失败: %s", e)
        return int(ExitCode.USAGE_ERROR)

    assert parsed.cmd is not None  # argv 非空，parse_argv 必然给出 cmd
    return _run_call(parsed.cmd, parsed.args, parsed.kwargs)


# ---- 执行 ----

def _run_help(rest: list[str]) -> int:
    """向主实例要命令列表；拿不到就退回基础用法。"""
    try:
        parsed = parse_argv(["", *rest])  # 命令名占位，只要 params
    except ArgvError as e:
        _log.error("参数解析失败: %s", e)
        return int(ExitCode.USAGE_ERROR)
    params = parsed.params()

    try:
        with IpcClient(timeout=1.5) as c:
            registry = c.call(_HELP_METHOD, params, timeout=1.5)
    except IpcRemoteError as e:
        if e.code == "no_handler":
            _log.info("主实例在线，但业务层尚未就绪；仅 version / ping 可用。")
            return 0
        _log.info("%s", _basic_help())
        return 0
    except IpcUnavailable:
        _log.info("主实例未运行。")
        return 0
    except IpcError:
        _log.info("%s", _basic_help())
        return 0

    _emit_result(registry)
    return 0


def _run_call(method: str, args: list, kwargs: dict) -> int:
    params = {"args": args, "kwargs": kwargs}
    try:
        with IpcClient(timeout=_DEFAULT_TIMEOUT) as c:
            result = c.call(method, params, timeout=_DEFAULT_TIMEOUT)
    except IpcUnavailable as e:
        _log.error("无实例可连接: %s", e)
        return 4
    except IpcTimeout as e:
        _log.error("请求超时: %s", e)
        return 3
    except IpcRemoteError as e:
        # IPC 层语义（不是业务异常）：code 由 _service.py 直接产生，
        # 保留专门映射。
        if e.code == "no_handler":
            _log.error("主程序已启动但业务层尚未就绪，请稍候重试。")
            return 7
        # 业务异常：退出码由**服务端**决定（异常类自己声明，随响应下发到
        # ``IpcRemoteError.exit_code``）。客户端不再维护 code → exit_code
        # 的映射表，也不再 import 服务端的异常模块。
        exit_code = getattr(e, "exit_code", None)
        if exit_code is not None:
            _log.error("命令失败 [%s]: %s", e.code, e)
            return int(exit_code)
        # 服务端没给建议（纯 IPC 层错误 / 未知 code）：保持 5。
        _log.error("远端错误 [%s]: %s", e.code, e)
        return 5
    except IpcError as e:
        _log.error("IPC 错误: %s", e)
        return 6

    _emit_result(result)
    return 0


# ---- 帮助 / 输出 ----

def _basic_help() -> str:
    return "\n".join([
        "用法: albuswall1 <command> [args...] [--key=value ...]",
        "",
        f"  {'version':<10} 协议版本",
        f"  {'ping':<10} 检查连接",
        "  （主实例未运行或未就绪，无法获取命令列表）",
        "",
        f"协议版本: {PROTOCOL_VERSION}",
    ])


def _emit_result(result) -> None:
    if isinstance(result, (dict, list)):
        _log.info("%s", json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _log.info("%s", result)


def main() -> int:
    """``console_scripts`` 入口（``pyproject.toml`` 的 ``albusctl``）。

    setuptools/hatch 生成的包装器是 ``sys.exit(main())`` 形式，所以这里必须
    是**零参**函数；``run_cli`` 自己收 argv，不能用它直接当入口。
    """
    return run_cli(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
