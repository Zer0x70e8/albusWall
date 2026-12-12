# startup: 主实例的「目录 / 配置文件」覆盖项，从一行命令里读出来。

"""``--main`` 这一侧的三条启动开关：配置文件在哪、其余目录在哪。

默认启动不读任何参数：配置目录是平台给的（``albuswall.configue.bootstrap``
按 ``__about__`` 的身份算出来的 8 个目录），主配置文件名由 ``__about__`` 定死。
本模块只回答一个问题——**这一次启动，调用方是否要求换掉这些位置**：

=====================  =====================================================
``--config PATH``      主配置文件的位置。``PATH`` 是目录（存在且是目录，或以
                       ``/`` 结尾）时按目录处理，文件名见 ``--config-name``；
                       否则 ``PATH`` 就是文件本身。文件必须已存在——拼错的路径
                       不该静默退化成「按默认配置启动」。
``--config-name NAME`` 主配置文件名：配合目录形式的 ``--config`` 使用，也可单独
                       给（此时目录仍是 ``--path config`` / 平台配置目录）。
``--path NAME=DIR``    覆盖任意一个平台目录（``config`` / ``data`` / ``cache`` /
                       ``state`` / ``log`` / ``runtime`` / ``temp`` /
                       ``preference``，即 ``[path]`` 段的 8 个名字），可重复。
=====================  =====================================================

三条都是**主实例**的开关，所以只在命令行里出现 ``--main`` / ``--headless`` 时才
认（:data:`MAIN_FLAGS`）。理由不是懒：``--path`` 完全可能是某条客户端命令的
kwargs（``albuswall source add --path <dir>``），不设这道门，客户端参数会被当成
启动开关吃掉。``--main`` 已经写明「本进程是主实例」，此时才没有歧义。

位置在这里一次定死，之后不再动
==============================

相对路径按 :func:`os.getcwd` 解析成**绝对**路径，目录也按同一规则展开（``~``
在这里展开）。后面的装配（``main._boot`` → ``configue.bootstrap.registry_config``）
因此拿到的是绝对位置：进程中途 ``chdir`` 不会把已经决定的位置改掉，写回也就落到
读的那一份文件上。

``--config`` 的目录还会被当成配置目录（``[path] config``），于是它旁边的
``ui.ini`` / ``log_config.ini``（``${path:config}/${files:log}``）/ 主题根
（``${path:preference}`` 的下级）都跟着走——一个自包含的运行目录就是这么来的。
本模块不碰「其余目录」的默认值：没给 ``--path`` 的目录仍然是平台目录。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from albuswall.__about__ import __config_file_name__

__all__ = [
    "CONFIG_FLAG",
    "CONFIG_NAME_FLAG",
    "FLAGS",
    "MAIN_FLAGS",
    "PATH_FLAG",
    "PATH_NAMES",
    "Startup",
    "StartupError",
    "parse",
    "present",
    "strip",
]

#: 主配置文件的开关。
CONFIG_FLAG: str = "--config"

#: 主配置文件名的开关（配合目录形式的 ``--config``）。
CONFIG_NAME_FLAG: str = "--config-name"

#: 单个平台目录的开关：``--path name=dir``，可重复。
PATH_FLAG: str = "--path"

#: 三条开关：本模块要摘掉的就是它们（连同各自的值）。
FLAGS: frozenset[str] = frozenset(
    {CONFIG_FLAG, CONFIG_NAME_FLAG, PATH_FLAG})

#: 「本进程是主实例」的开关：只在它们出现时，上面三条才生效。
#:
#: 值照抄 ``entrypoint.MODE_MAIN`` / ``MODE_HEADLESS``（那边是入口决策的定义点，
#: 这里不 import 它： ``entrypoint`` 会 import 本模块做 argv 摘除，反向 import 成环）。
MAIN_FLAGS: frozenset[str] = frozenset({"--main", "--headless"})

#: 可以覆盖的目录名：与 ``[path]`` 段的 8 个键、``PATH_BUILDERS`` 的表一致。
PATH_NAMES: tuple[str, ...] = (
    "cache",
    "temp",
    "config",
    "data",
    "state",
    "log",
    "runtime",
    "preference",
)


class StartupError(ValueError):
    """启动参数不合法：开关缺值、目录名不认识、指定的配置文件不存在。

    派生自 ``ValueError``：这就是「输入不合法」的标准语义。调用方
    （``entrypoint``）把它翻成 ``SystemExit(USAGE_ERROR)``。
    """


@dataclass(frozen=True, slots=True)
class Startup:
    """一次主实例启动的位置决定，外加摘掉本模块开关后剩下的 argv。

    :config_file: 主配置文件的绝对位置；``None`` → 没指定，按 ``<config 目录>/
        <__about__ 定的名字>`` 读。
    :paths: 被 ``--path`` 覆盖过的目录，``{名字: 绝对目录}``；没被覆盖的目录不在
        里面，装配层因此仍用平台默认。
    :rest: 摘掉 ``--config`` / ``--config-name`` / ``--path``（连同各自的值）之后
        的 argv —— 客户端那套解析看到的应该是命令，不是启动开关。
    """

    config_file: Path | None = None
    paths: Mapping[str, Path] = field(default_factory=dict)
    rest: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        """是否有任何一条开关真的改变了位置（``rest`` 不算）。"""
        return self.config_file is not None or bool(self.paths)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def parse(argv: list[str] | None = None) -> Startup:
    """一整行 argv → :class:`Startup`（位置 + 剩下的 argv）。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``。

    Returns:
        ``Startup``。命令行里没有 ``--main`` / ``--headless`` 时它是**惰性**的：
        ``config_file`` / ``paths`` 为空、``rest`` 原样返回 —— 客户端命令的
        ``--path`` 之类不能被当成启动开关。

    Raises:
        StartupError: 开关缺值、``--path`` 不是 ``name=dir``、名字不在
            :data:`PATH_NAMES` 里、目录为空、``--config`` 指的文件不存在。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not MAIN_FLAGS.intersection(tokens):
        return Startup(rest=tokens)

    raw_config: str | None = None
    raw_name: str | None = None
    overrides: dict[str, Path] = {}
    rest: list[str] = []

    i, n = 0, len(tokens)
    while i < n:
        token = tokens[i]
        name, inline = _split(token)
        if name is None:
            rest.append(token)
            i += 1
            continue

        value, i = _take(name, inline, tokens, i)
        if name == CONFIG_FLAG:
            raw_config = value
        elif name == CONFIG_NAME_FLAG:
            raw_name = value
        else:
            key, directory = _split_override(name, value)
            overrides[key] = directory

    return Startup(
        config_file=_config_file(raw_config, raw_name, overrides),
        paths=overrides,
        rest=rest,
    )


def strip(argv: list[str] | None = None) -> list[str]:
    """:func:`parse` 之后剩下的 argv（本模块的开关连同值都摘掉）。"""
    return parse(argv).rest


def present(argv: list[str] | None = None) -> list[str]:
    """argv 里出现了哪几条本模块的开关（按出现顺序，值不算）。

    给「这些开关与某个模式自相矛盾」的判定用：``--cli`` 是客户端，客户端没有
    配置目录可换，于是 ``--cli --config x`` 应该报用法错误，而不是让
    ``--config`` 变成一条谁都不认识的 kwargs。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    found: list[str] = []
    for token in tokens:
        name, _ = _split(token)
        if name is not None and name not in found:
            found.append(name)
    return found


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------

def _split(token: str) -> tuple[str | None, str | None]:
    """一个词 → ``(本模块的开关名, 内联值)``；不是本模块的开关就 ``(None, None)``。"""
    body = token[2:] if token.startswith("--") else None
    if body is None:
        return None, None
    name, sep, inline = body.partition("=")
    flag = f"--{name}"
    if flag not in FLAGS:
        return None, None
    return flag, (inline if sep else None)


def _take(
        name: str,
        inline: str | None,
        tokens: list[str],
        i: int,
) -> tuple[str, int]:
    """读出 ``tokens[i]`` 这个开关的值；返回 ``(值, 下一个下标)``。"""
    if inline is not None:
        if not inline.strip():
            raise StartupError(f"{name} needs a value")
        return inline, i + 1
    if i + 1 >= len(tokens):
        raise StartupError(f"{name} needs a value")
    value = tokens[i + 1]
    if value in FLAGS:
        raise StartupError(f"{name} needs a value, got {value}")
    return value, i + 2


def _split_override(name: str, value: str) -> tuple[str, Path]:
    """``--path`` 的值 ``name=dir`` → ``(目录名, 绝对目录)``。"""
    key, sep, text = value.partition("=")
    key = key.strip().lower()
    if not sep or not key or not text.strip():
        raise StartupError(
            f"{name} wants NAME=DIR, got {value!r}; "
            f"the names are {', '.join(PATH_NAMES)}"
        )
    if key not in PATH_NAMES:
        raise StartupError(
            f"no such platform directory: {key!r}; "
            f"the names are {', '.join(PATH_NAMES)}"
        )
    return key, _absolute(text)


def _config_file(
        raw_config: str | None,
        raw_name: str | None,
        overrides: Mapping[str, Path],
) -> Path | None:
    """三条开关 → 主配置文件的绝对位置（没指定就 ``None``）。

    目录形式的 ``--config`` 与 ``--path config`` 是同一个事实的两个写法：后者是
    「配置目录」的直接说法，前者是「配置文件在这儿」的间接说法，两者的目录合成
    一份，文件 = 那个目录 / 文件名。
    """
    name = (raw_name or "").strip() or None
    if raw_config is None:
        if name is None:
            return None
        directory = overrides.get("config")
        if directory is None:
            raise StartupError(
                f"{CONFIG_NAME_FLAG} needs {CONFIG_FLAG} <dir> (or "
                f"{PATH_FLAG} config=<dir>) to say which directory it names"
            )
        return _existing(directory / name)

    path = _absolute(raw_config)
    if name is None and not _is_directory(path, raw_config):
        return _existing(path)                       # PATH 就是文件本身
    directory = path if _is_directory(path, raw_config) else path.parent
    return _existing(directory / (name or __config_file_name__))


def _is_directory(path: Path, raw: str) -> bool:
    """``--config`` 的这个词是不是「一个目录」：已存在，或以分隔符结尾。"""
    return path.is_dir() or raw.endswith(("/", os.sep))


def _existing(path: Path) -> Path:
    """确认配置文件真的在；不在就是用法错误，而不是「按默认配置启动」。"""
    if not path.exists():
        raise StartupError(
            f"no such config file: {path} (create or copy it first)"
        )
    if not path.is_file():
        raise StartupError(f"not a config file: {path}")
    return path


def _absolute(value: str | os.PathLike[str]) -> Path:
    """相对路径按 cwd 展开成绝对路径；``~`` 也在这里展开。"""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve(strict=False)
