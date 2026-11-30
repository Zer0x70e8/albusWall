#
"""``python -m albuswall1.infrastructure.platform`` —— 平台路径自诊断。

只读：不建目录、不写文件（套接字长度检查是纯字符串运算），也不改任何状态。

子命令：

``current``（默认）
    当前平台判定 + 应用身份 + 配置目录（配置器那份）+ 运行时目录 + 端点。

``simulate [--platform windows|macos|linux|other]``
    用注入的环境把目标平台的**运行时端点**分支真的跑一遍（家目录、
    ``%LOCALAPPDATA%`` / ``%USERNAME`` / ``XDG_*`` 都是编出来的典型值）。
    这是「分支写完从没被执行过」的反面：跨平台逻辑在 Linux 上也能验。

``check``
    校验当前端点是否可用：运行时目录在不在、可不可写、套接字路径有没有超出
    ``AF_UNIX`` 上限、authkey 在不在。退出码 0 = 全部可用。

用法::

    python -m albuswall1.infrastructure.platform
    python -m albuswall1.infrastructure.platform simulate --platform windows
    python -m albuswall1.infrastructure.platform check
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import endpoints, paths, secure, system
from .app import APP
from .endpoints import RuntimeLayout
from .system import Platform

#: 模拟用：Windows 用户的典型家目录
_WIN_HOME = r"C:\Users\example"
#: 模拟用：macOS 用户的典型家目录
_MAC_HOME = "/Users/example"
#: 模拟用：Linux 用户的典型家目录
_LINUX_HOME = "/home/example"


def _report_runtime(dirs: RuntimeLayout, title: str) -> None:
    """打印一套运行时布局。"""
    endpoint = dirs.endpoint()
    print(f"[{title}]")
    print(f"  platform   = {dirs.platform}")
    print(f"  app        = {dirs.name} (author={dirs.author})")
    print(f"  runtime    = {dirs.runtime_dir()}")
    print(f"  endpoint   = {endpoint.address}  [{endpoint.kind}]")
    print(f"  fs endpoint= {endpoint.is_filesystem}")
    if endpoint.is_filesystem:
        used = len(os.fsencode(endpoint.address))
        print(f"  socket len = {used} / {endpoints.socket_path_limit(dirs.platform)} bytes")
    print()


def _current() -> int:
    current = system.current()
    print(f"platform = {current}")
    print(f"app      = {APP.name} (author={APP.author}, title={APP.title})")
    print()
    print("[用户目录（配置器的 8 个平台路径；这里是其中 4 个）]")
    print(f"  config   = {paths.CONFIG}")
    print(f"  data     = {paths.DATA}")
    print(f"  cache    = {paths.CACHE}")
    print(f"  temp     = {paths.TEMP}  (未创建)")
    print()
    _report_runtime(endpoints.default_layout(), "运行时目录与端点")
    return 0


def _simulate(target: Platform) -> int:
    """用编造的环境把目标平台的运行时分支跑一遍。"""
    if target is Platform.WINDOWS:
        environ = {
            "LOCALAPPDATA": _WIN_HOME + r"\AppData\Local",
            "USERNAME": "example",
        }
        home = Path(_WIN_HOME)
    elif target is Platform.MACOS:
        environ = {"HOME": _MAC_HOME}
        home = Path(_MAC_HOME)
    else:
        environ = {"XDG_CACHE_HOME": _LINUX_HOME + "/.cache"}
        home = Path(_LINUX_HOME)

    for author in (APP.author, None):
        _report_runtime(
            RuntimeLayout(APP.name, author, platform=target,
                          environ=environ, home=home),
            f"simulated {target} ({'with' if author else 'without'} author)",
        )
    return 0


def _check() -> int:
    """校验当前配置出来的端点真的能用。"""
    dirs = endpoints.default_layout()
    endpoint = dirs.endpoint()
    runtime = dirs.runtime_dir()
    problems: list[str] = []

    print(f"platform = {system.current()}")
    print(f"endpoint = {endpoint.address} [{endpoint.kind}]")

    if endpoint.is_filesystem:
        limit = endpoints.socket_path_limit(dirs.platform)
        used = len(os.fsencode(endpoint.address))
        print(f"socket   = {used}/{limit} bytes")
        if used > limit:
            problems.append(
                f"socket path is {used} bytes, over the {limit}-byte AF_UNIX limit"
            )

    if not runtime.exists():
        problems.append(f"runtime dir does not exist yet: {runtime}")
    elif not os.access(runtime, os.W_OK | os.X_OK):
        problems.append(f"runtime dir is not writable: {runtime}")
    else:
        print(f"runtime  = {runtime} (mode {oct(runtime.stat().st_mode & 0o777)})")

    key = secure.read_secret(runtime / "authkey")
    print(f"authkey  = {'present' if key else 'absent'}")

    for problem in problems:
        print(f"! {problem}")
    return 1 if problems else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m albuswall1.infrastructure.platform",
        description="平台路径自诊断（只读，不建目录、不改状态）。",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("current", help="当前平台、配置目录、运行时端点（默认）")

    sim = sub.add_parser("simulate", help="用编造的环境跑目标平台的端点分支")
    sim.add_argument(
        "--platform", default=Platform.WINDOWS.value,
        choices=[p.value for p in Platform],
        help="要模拟的平台，默认 windows",
    )

    sub.add_parser("check", help="校验当前端点是否可用")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cmd = args.cmd or "current"
    if cmd == "current":
        return _current()
    if cmd == "simulate":
        return _simulate(Platform(args.platform))
    if cmd == "check":
        return _check()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
