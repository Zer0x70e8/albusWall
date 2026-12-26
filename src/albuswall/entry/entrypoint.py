"""入口决策树：``--cli`` / ``--main`` / ``--headless`` / ``--main-loop`` + 自动判断。

=====================  =====================================================
裸调用 / 普通参数       自动判断（见 :func:`should_launch_main`）
``--cli``              强制客户端：不探活、不看终端，直接交给 ``cli.cli``
``--main``             强制主实例：**已有实例就报错退出**，绝不降级、不唤醒
``--headless``         强制主实例 + **不显示主窗口**（界面照常装配）
``--main-loop NAME``   强制主实例 + **主循环就选 NAME**（``[plugin] main_loop``
                       的命令行版，压过配置行）
``--cli --main``       自相矛盾 → 用法错误（退出码 64）
``--cli --headless``   自相矛盾 → 用法错误（退出码 64）
``--cli --main-loop``  自相矛盾 → 用法错误（退出码 64）
=====================  =====================================================

四个开关是给「自动判断猜错」的场景用的：自动那套（有没有实例、是不是交互
终端、有没有桌面）只在**没给开关**时生效。开关本身不参与 CLI 的 argv
（:func:`dispatch_argv` 会摘掉它们），所以 ``python -m albuswall --cli help``
等价于 ``python -m albuswall help``。

``--main`` 的语义是「我就是主实例」：端点已被占用时**报错退出**（退出码 1），
而不是像自动分支那样降级成客户端或静默退出——那是用户明确否决的行为。

``--headless`` 是 ``--main`` 的**修饰符**：它蕴含「我就是主实例」（可以省略
``--main``，两个一起写也合法），额外要求界面装配完成后**不** ``show()`` 主
窗口。它只决定「显不显示窗口」，不决定「装不装配界面」——presenter 树、
服务接线、快捷键照旧起齐，所以 ``--headless`` 的进程仍然是一个完整的主实例
（IPC 照常应答），只是看不到窗口。界面侧的实现见
:mod:`albuswall.plugins.builtin_ui`（读 :data:`HEADLESS_KEY`）。

注意 ``--headless`` 不改变 Qt 平台：``Application`` 仍然会创建
``QApplication``，无显示服务器时请配 ``QT_QPA_PLATFORM=offscreen``；
**完全不要 Qt** 的场景应该禁用 ``builtin_ui`` 插件（主循环回落 headless）。

``--main-loop NAME`` 是同一族的第三个开关：**直接点名主循环用哪个选项**
（``builtin`` / ``web`` / ``headless`` / 任何插件登记的选项名）。它是
``[plugin] main_loop`` 那一行的命令行版，并且**压过配置行** —— 换界面或一次性跑
无界面都不必改配置文件。它同样蕴含「主实例」（写它就说明这一进程是主实例）。
读值见 :func:`main_loop_choice`，写进容器的落点见
:mod:`albuswall.plugin.conf`（:data:`MAIN_LOOP_CHOICE_KEY`），选项名不认识时由
选项注册表记 WARNING 并回落到默认选项。

目录与配置文件
==============

主实例的「配置在哪」由 :mod:`albuswall.entry.argv` 的开关决定：``--config <file>``
（主配置文件）、``--config-name <name>``（配目录形式用）、``--path <name>=<dir>``
（任意一个平台目录）。它们和 ``--main`` / ``--headless`` 一样由
:func:`dispatch_argv` 摘掉，所以客户端永远看不到它们；与 ``--main`` /
``--headless`` 不同的是：没有那两个开关时它们**完全不生效**（``--path`` 可能是
某条客户端命令的 kwargs）。拼错的路径在这里就报用法错误，不会先探活再失败。
``--main-loop`` 也在同一批开关里（值一起摘掉，客户端看不到），但它不碰位置：
词本身是不是一个已登记的选项名由选项注册表判定，点错了只会记 WARNING 并回落到
默认选项，不会让进程起不来。

环境版开关
==========

:func:`headless_from_env` 是**运行环境**侧的同一个决定，给「命令不好加参数」
的场合：``ALBUSWALL_HEADLESS=1`` 等价于 ``--headless``；pytest 在每个用例期间
设置的 ``PYTEST_CURRENT_TEST`` 也自动算作「不显示」。它不写
:data:`HEADLESS_KEY`（那个键记录的是命令行事实），由界面侧在显示的那一刻把
两者一起看。
"""

from __future__ import annotations

import os
import sys

from albuswall.core import ExitCode
from albuswall.log import getLogger

from .argv import (
    MAIN_LOOP_FLAG,
    Startup,
    StartupError,
    present,
)
from .argv import parse as parse_startup

_logger = getLogger(__name__)

#: 强制客户端的开关。
MODE_CLI: str = "--cli"

#: 强制主实例的开关。
MODE_MAIN: str = "--main"

#: 「主实例但不显示主窗口」的开关（``--main`` 的修饰符，蕴含 ``--main``）。
MODE_HEADLESS: str = "--headless"

#: 环境变量：``--headless`` 的环境版。非空即「不显示主窗口」；否定写法
#: （``0`` / ``false`` / ``no`` / ``off``）显式表示「照常显示」，也覆盖下面
#: 的 pytest 自动判断。
HEADLESS_ENV: str = "ALBUSWALL_HEADLESS"

#: pytest 在每个用例期间把它设成 ``<文件>::<用例> (<阶段>)``。它出现就等于
#: 「现在跑的是测试」，于是界面**自动不 show** —— 测试里没有桌面要看窗口，
#: 也就不必给每条命令都配环境变量。
PYTEST_ENV: str = "PYTEST_CURRENT_TEST"

#: :data:`HEADLESS_ENV` 的否定写法：显式要求「照常显示」。
_FALSE_WORDS: frozenset[str] = frozenset({"0", "false", "no", "off"})

#: 互斥的**强制模式**开关：``--cli`` 与 ``--main`` 只能出现一个。
_FORCED_MODES: frozenset[str] = frozenset({MODE_CLI, MODE_MAIN})

#: 入口开关（从 CLI 的 argv 里摘掉的就是它们）。
#:
#: ``--main-loop`` 不在这里：它带一个值，摘除（连同那个值）由
#: :mod:`albuswall.entry.argv` 的解析器一起做，
#: 见 :data:`albuswall.entry.argv.FLAGS`。
MODE_FLAGS: frozenset[str] = frozenset(
    {MODE_CLI, MODE_MAIN, MODE_HEADLESS})

#: 容器键：本次启动是否要求「装配界面但不显示窗口」。
#:
#: ``entry.main._boot`` 在装配早期写进容器（布尔），界面侧（
#: ``albuswall.plugins.builtin_ui``）在 ``loop`` hook 里据此跳过 ``show_ui``。
#: 只放事实，不参与任何决策：没有 Qt / 禁用 ``builtin_ui`` 时它只是一个没人
#: 读的键。
HEADLESS_KEY: str = "headless"

#: 自动判断时算作「客户端请求」的 flag（``--cli`` 由 :data:`MODE_FLAGS` 处理）。
_CLIENT_FLAGS = frozenset({"-h", "--help"})


def should_launch_main(argv: list[str] | None = None) -> bool:
    """决定当前进程走主程序还是 CLI 客户端。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``。

    Returns
    -------
    bool
        True  → 启动 ``main()``，本进程作为主实例。
        False → 交给 ``albuswall.cli.cli``。

    Raises
    ------
    SystemExit
        * ``--cli`` 与 ``--main`` / ``--headless`` / ``--main-loop`` 同时给：用法
          错误，退出码 ``int(ExitCode.USAGE_ERROR)``；
        * ``--main`` / ``--headless`` / ``--main-loop`` 但已有实例：报错退出，
          退出码 ``int(ExitCode.ERROR)``；
        * 自动分支：已有实例且当前非交互、无桌面：提示/日志后退出（0）。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)

    # 启动覆盖项（--config / --config-name / --path / --main-loop）先校验：主实例
    # 的开关拼错了应该当场报用法错误，而不是先去探活、再在装配到一半时才发现。
    startup(tokens)

    forced = _forced_mode(tokens)
    headless = is_headless(tokens)
    # ``--main-loop NAME``：主循环直接点名，蕴含「我是主实例」（同 ``--headless``）。
    loop_choice = main_loop_choice(tokens)
    if forced == MODE_CLI:
        # 客户端没有配置目录可换：这些开关在这里只会变成没人认识的 kwargs。
        misfits = present(tokens)
        if misfits:
            _logger.error(
                "conflicting entry flags: %s; these are main-instance options "
                "(they say where an instance reads its config and which main "
                "loop it runs), so they cannot be combined with %s",
                " ".join(misfits), MODE_CLI,
            )
            raise SystemExit(int(ExitCode.USAGE_ERROR))
    if forced == MODE_CLI and headless:
        _logger.error(
            "conflicting entry flags: %s and %s; --headless implies a "
            "main instance, so it cannot be combined with --cli",
            MODE_CLI, MODE_HEADLESS,
        )
        raise SystemExit(int(ExitCode.USAGE_ERROR))
    if forced == MODE_CLI:
        return False
    if forced == MODE_MAIN or headless or loop_choice:
        # 报错文案里点名「是哪一条开关要求起主实例的」：--headless / --main 优先，
        # 只剩 --main-loop 时点它（用户写的大概就是那一个）。
        if headless:
            reason = MODE_HEADLESS
        elif forced == MODE_MAIN:
            reason = MODE_MAIN
        else:
            reason = MAIN_LOOP_FLAG
        _require_no_running_instance(reason)
        return True

    rest = dispatch_argv(tokens)
    if _is_client_request(rest):
        return False

    from albuswall.infrastructure.ipc import (
        InstanceKind,
        classify_instance,
    )

    kind = classify_instance()
    if kind is InstanceKind.NONE:
        # 交给 main 内部 bind 端点做第二道竞争保护
        return True

    # ALIVE / STALLED 都视为已有实例
    if kind is InstanceKind.STALLED:
        _logger.warning("IPC 端点在手但业务无响应，保守判定为已有实例。")

    from albuswall.infrastructure.platform import (
        has_desktop,
        is_interactive,
        notify_already_running,
    )

    if is_interactive():
        # 有终端：降级为客户端，让用户拿得到应答而不是静默失败。
        return False

    # 既没交互终端、也没桌面：没有地方能展示客户端的输出，提示一句就退出。
    if has_desktop():
        notify_already_running()
    else:
        _logger.warning("已有实例在运行，且当前无交互环境，静默退出。")
    raise SystemExit(0)


def dispatch_argv(argv: list[str]) -> list[str]:
    """摘掉入口开关与启动覆盖项，剩下的才是要交给命令行的参数。

    ``--cli`` / ``--main`` / ``--headless`` 是给 :func:`should_launch_main` 看
    的，不是命令：``python -m albuswall --cli help`` 的客户端拿到的是
    ``["help"]``。主实例的 ``--config`` / ``--config-name`` / ``--path`` /
    ``--main-loop`` 同理（见 :func:`startup`）——它们连同各自的值一起摘掉，
    客户端不会把开关当成命令参数。
    """
    return [token for token in startup(argv).rest if token not in MODE_FLAGS]


def startup(argv: list[str] | None = None) -> Startup:
    """主实例的启动覆盖项（:mod:`albuswall.entry.argv`），坏参数即用法错误。

    ``--config`` / ``--config-name`` / ``--path`` / ``--main-loop`` 只在
    ``--main`` / ``--headless`` / ``--main-loop`` 出现时生效（见
    :data:`albuswall.entry.argv.MAIN_FLAGS`）；没有那些开关时它返回惰性结果，调用方
    拿到的 ``config_file`` 是 ``None``、``paths`` 是空的、``main_loop`` 是 ``None``。

    Raises:
        SystemExit: 参数不合法（开关缺值、目录名不认识、指定的配置文件不存在、
            ``--main-loop`` 给了空词），退出码 ``int(ExitCode.USAGE_ERROR)``。
    """
    try:
        return parse_startup(argv)
    except StartupError as e:
        _logger.error("bad startup arguments: %s", e)
        raise SystemExit(int(ExitCode.USAGE_ERROR)) from e


def main_loop_choice(argv: list[str] | None = None) -> str | None:
    """``--main-loop NAME``：本次启动直接点名的主循环选项；没给 → ``None``。

    与 ``[plugin] main_loop`` 是同一个决定的两种说法，**命令行压过配置行**
    （优先级见 :func:`albuswall.plugin.conf.configured_main_loop`）。这里只把词读
    出来：名字是不是一个已登记的选项由选项注册表判定 —— 点了个没登记的，它会记
    一条 WARNING 并回落到默认选项，不会让进程起不来。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``。

    Returns
    -------
    str | None
        选项名（``builtin`` / ``web`` / ``headless`` / 插件登记的任何名字）；
        ``None`` → 命令行没表态，由配置决定。

    Raises:
        SystemExit: ``--main-loop`` 缺值 / 空词（用法错误，退出码 64）。
    """
    return startup(argv).main_loop


def is_headless(argv: list[str] | None = None) -> bool:
    """``--headless`` 是否在本次启动的参数里。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``。

    Returns
    -------
    bool
        True → 界面照常装配，但主窗口不显示。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    return MODE_HEADLESS in tokens


def headless_from_env() -> bool:
    """环境是否要求「装配界面但不显示窗口」。

    两个来源，按优先级：

    1. :data:`HEADLESS_ENV` —— 显式开关，``--headless`` 的环境版。非空即抑制；
       否定写法（``0`` / ``false`` / ``no`` / ``off``）显式要求**照常显示**，
       于是它也是「测试里我要真窗口」的开关；
    2. :data:`PYTEST_ENV` —— pytest 在每个用例期间设置，出现即视为「正在跑
       测试」，界面自动不 ``show``。不读它的话，任何调起真 boot 的用例都会在
       用户桌面上弹一个窗口。

    与 :func:`is_headless` 的分工：那个问的是**用户**在命令行上说了什么（
    ``entry.main._boot`` 据此写 :data:`HEADLESS_KEY`），这个问的是**运行环境**说了
    什么；界面侧（``albuswall.plugins.builtin_ui``）把两者都是「不 show」。

    Returns
    -------
    bool
        True → 不显示主窗口（界面照旧装配）。
    """
    flag = os.environ.get(HEADLESS_ENV, "").strip().lower()
    if flag:
        return flag not in _FALSE_WORDS
    return PYTEST_ENV in os.environ


def force_mode(argv: list[str] | None = None) -> str | None:
    """``--cli`` / ``--main`` 里给了哪个（都没给 → ``None``）。

    ``--headless`` 不在这里返回：它是 ``--main`` 的修饰符，用
    :func:`is_headless` 单独问。

    Raises:
        SystemExit: 两个都给（自相矛盾，用法错误，退出码 64）。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    return _forced_mode(tokens)


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------

def _forced_mode(argv: list[str]) -> str | None:
    """扫描 argv 找强制模式开关；``--cli`` 与 ``--main`` 同时给就报用法错误。"""
    modes = {token for token in argv if token in _FORCED_MODES}
    if len(modes) > 1:
        _logger.error(
            "conflicting entry flags: %s; give at most one of --cli / --main",
            " ".join(sorted(modes)),
        )
        raise SystemExit(int(ExitCode.USAGE_ERROR))
    return next(iter(modes), None)


def _require_no_running_instance(flag: str = MODE_MAIN) -> None:
    """``--main`` / ``--headless`` 的前置条件：端点必须没人占，否则报错退出。"""
    from albuswall.infrastructure.ipc import probe_instance

    info = probe_instance()
    if info is None:
        return

    if info.get("stalled"):
        _logger.error(
            "instance already holds the endpoint but does not answer "
            "(endpoint=%s); %s refuses to start a second one",
            info.get("endpoint"), flag,
        )
    else:
        _logger.error(
            "instance already running (pid=%s, endpoint=%s); "
            "%s refuses to start a second one",
            info.get("pid"), info.get("endpoint"), flag,
        )
    raise SystemExit(int(ExitCode.ERROR))


def _is_client_request(argv: list[str]) -> bool:
    """最小实现的判定：**任何**参数都算客户端请求。

    主程序用「已知子命令 + 客户端 flag」白名单来判断，是因为它还有一整套
    主实例启动参数要解析。本包没有启动参数，所以 ``python -m albuswall``
    裸调用 = 启动主实例，带任何参数 = 发一次 IPC 请求。这样
    ``python -m albuswall nope`` 也会得到远端的 ``unknown_command``，
    而不是在本地悄悄起一个服务。

    传入的是 :func:`dispatch_argv` 摘掉强制开关之后的参数。
    """
    return bool(argv) or any(tok in _CLIENT_FLAGS for tok in argv)
