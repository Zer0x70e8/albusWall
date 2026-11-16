# -*- coding: utf-8 -*-
"""应用身份：目录名与 IPC 资源名的**唯一**来源。

以前这些名字散在三处：

* ``main.py`` 用 ``albuswall1.__name__`` + ``albuswall1.__author__`` 拼配置目录；
* ``infrastructure/ipc/_constants.py`` 里硬编码了 ``APP_NAME = "albuswall1"``；
* ``__about__.py`` 里的 ``__title__``（"AlbusWall"）只用于展示。

三处一旦不一致，用户目录、端点名、通知标题就会各说各话。现在只有这一个
对象：改应用名就改这里（外加 ``__about__`` 的元数据），其余代码一律读
:data:`APP`。
"""

from __future__ import annotations

from dataclasses import dataclass

import albuswall1
from albuswall1.__about__ import __author__, __title__

__all__ = ["APP", "AppIdentity"]

#: 目录名里不允许出现的字符（含两个平台的路径分隔符与 NUL）
_FORBIDDEN = ("/", "\\", "\x00")


@dataclass(frozen=True)
class AppIdentity:
    """一个应用在平台目录约定里的身份。

    Attributes:
        name: 磁盘上的应用名（目录最后一段、端点名的一部分）。它出现在
            用户的路径里，**一旦发布就不能改**——改了等于把老用户的配置、
            缓存、IPC 端点全丢在旧目录里。
        author: 发行者。Windows 上作为 ``%APPDATA%\\<author>\\<name>`` 的一级
            目录；其它平台不用（只在缓存目录的回退实现里保留同名习惯）。
        title: 面向人显示的名字（通知标题之类），不参与路径。
    """

    name: str
    author: str | None = None
    title: str | None = None

    def __post_init__(self) -> None:
        _validate_segment("name", self.name)
        if self.author is not None:
            _validate_segment("author", self.author)

    @property
    def display_name(self) -> str:
        """给人看的名字：有 ``title`` 用 ``title``，否则退回 ``name``。"""
        return self.title or self.name


def _validate_segment(field: str, value: str) -> None:
    """目录名 / 端点名的一段必须是干净的：非空、无首尾空白、无分隔符。"""
    if not value or value != value.strip():
        raise ValueError(
            f"AppIdentity.{field} must be a non-empty name without "
            f"leading/trailing whitespace, got {value!r}"
        )
    for bad in _FORBIDDEN:
        if bad in value:
            raise ValueError(
                f"AppIdentity.{field} must not contain {bad!r}, got {value!r}"
            )


#: 本项目自己的身份。``name`` 取包名（与旧 ``APP_NAME`` / ``config_dir()`` 一致）。
APP = AppIdentity(
    name=albuswall1.__name__,
    author=__author__,
    title=__title__,
)
