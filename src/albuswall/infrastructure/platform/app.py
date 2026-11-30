# -*- coding: utf-8 -*-
"""应用身份：目录名与 IPC 资源名的**唯一**来源。

名字只有一处定义：``albuswall.__about__``。本对象把它整理成「目录名 /
发行者 / 展示名」三个字段，其余代码（配置器的 8 个平台路径、IPC 端点、通知
标题）一律读 :data:`APP`，不各拼一份。
"""

from __future__ import annotations

from dataclasses import dataclass

from albuswall.__about__ import __author__, __title__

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


#: 本项目自己的身份。
#:
#: ``name`` / ``author`` 取 ``albuswall.__about__`` 的 ``__title__`` / ``__author__``：
#: 配置器（``configue.bootstrap``）用同一对值算 8 个 ``path.*``，IPC 端点与其它
#: 平台路径也读这里——一个进程里只能有一个应用身份，否则会同时存在两套用户目录。
APP = AppIdentity(
    name=__title__,
    author=__author__,
    title=__title__,
)
