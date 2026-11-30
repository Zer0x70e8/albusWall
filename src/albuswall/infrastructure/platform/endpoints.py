#
"""IPC 运行时目录与端点位置。

只回答一个问题：**进程间通信的端点放哪儿**。配置 / 数据 / 缓存 / 临时目录
不归这里定：那 8 个目录由配置器
（:mod:`albuswall.utils.platform_path`，经 ``configue.bootstrap`` 登记成
``path.*`` 配置项）提供，本模块对**当前进程**只取用、不另算一份。

为什么单独拎出来：端点是「重启即可丢的运行时资源」，规则和配置目录不同：

* POSIX 要一个**短且私有**的目录（``$XDG_RUNTIME_DIR``，退路是缓存目录下按
  uid 隔离的子目录），因为 ``AF_UNIX`` 的 ``sun_path`` 只有 104/107 字节，
  深路径会直接 ``bind`` 失败；
* Windows 根本没有套接字文件，只有 ``\\\\.\\pipe\\<name>`` 命名管道，名字里
  要带用户名才能做到「同机不同用户各起各的实例」。

改之前这套逻辑在 ``infrastructure/ipc/_endpoints.py`` 里，与 authkey 落盘、
权限、用户名清洗搅在一起。现在拆成两层：

* 本模块：**纯路径计算**，不建目录、不写文件、没有副作用；
* :mod:`~.secure`：建目录、收紧权限、放密钥；
* ``infrastructure/ipc/_endpoints.py``：把上面两个拼成 ``get_endpoint()`` /
  ``get_authkey()``。

``platform`` / ``environ`` / ``home`` 都可注入，所以 Windows / macOS 的分支
在 Linux 上也能被真的执行到（见 ``python -m albuswall1.infrastructure.platform``）。
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping

from albuswall.utils import platform_path

from . import system
from .app import APP
from .system import Platform

__all__ = [
    "Endpoint",
    "EndpointKind",
    "RuntimeLayout",
    "PathLayoutError",
    "classify_endpoint",
    "default_layout",
    "endpoint",
    "layout",
    "runtime_dir",
    "socket_path",
    "socket_path_limit",
]

#: ``%VAR%``（Windows 环境变量语法）
_WIN_ENV = re.compile(r"%([^%\\]+)%")

#: ``AF_UNIX`` 的 ``sun_path`` 可用长度（含结尾 NUL 的容量减一）。
_SOCKET_LIMIT = {
    Platform.LINUX: 107,
    Platform.MACOS: 104,
}
_DEFAULT_SOCKET_LIMIT = 107


class PathLayoutError(RuntimeError):
    """无法给出一个可用的平台路径（例如套接字路径怎么缩都超限）。"""


class EndpointKind(StrEnum):
    """端点类型：POSIX 上是文件系统里的套接字，Windows 上是命名管道。"""

    SOCKET = "socket"
    PIPE = "pipe"


@dataclass(frozen=True)
class Endpoint:
    """一个 IPC 端点。

    ``address`` 就是交给 ``multiprocessing.connection.Listener`` / ``Client``
    的那个字符串：套接字端点是文件系统路径，管道端点是 ``\\\\.\\pipe\\...``。
    """

    kind: EndpointKind
    address: str

    @property
    def is_filesystem(self) -> bool:
        """端点是否落在文件系统上（只有它才需要 chmod / unlink）。"""
        return self.kind is EndpointKind.SOCKET

    @property
    def path(self) -> Path:
        """套接字端点的路径；管道端点调用即报错（管道没有路径）。"""
        if not self.is_filesystem:
            raise PathLayoutError(
                f"{self.address!r} is a named pipe, not a filesystem endpoint"
            )
        return Path(self.address)

    def __str__(self) -> str:  # 直接 str(endpoint) 递给 Listener 也不会错
        return self.address


def classify_endpoint(address: str | Endpoint) -> Endpoint:
    """把一个端点地址归成 :class:`Endpoint`。

    判定只看形状：Windows 命名管道以 ``\\\\`` 开头（``\\\\.\\pipe\\name``），
    其余都是文件系统路径。调用方显式传 ``Endpoint`` 时原样返回。
    """
    if isinstance(address, Endpoint):
        return address
    text = str(address)
    if text.startswith(r"\\"):
        return Endpoint(EndpointKind.PIPE, text)
    return Endpoint(EndpointKind.SOCKET, text)


def socket_path_limit(platform: Platform | None = None) -> int:
    """该平台上 ``AF_UNIX`` 套接字路径的可用字节数。"""
    platform = system.current() if platform is None else platform
    return _SOCKET_LIMIT.get(platform, _DEFAULT_SOCKET_LIMIT)


@dataclass(frozen=True)
class RuntimeLayout:
    """一个应用的运行时目录与端点。

    Args:
        name: 应用名（运行时目录的最后一段、管道名的一段）。
        author: 发行者；Windows 上 ``%LOCALAPPDATA%\\<author>\\<name>`` 的一级目录。
        platform: 目标平台，默认当前平台。可注入以便验证别的平台分支。
        environ: 读环境变量的来源，默认 ``os.environ``。
        home: 家目录，默认 ``~``。

    只算路径：不建目录、不写文件、不 chmod。
    """

    name: str
    author: str | None = None
    platform: Platform = field(default_factory=system.current)
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    home: Path = field(default_factory=Path.home)

    # ---- 目录 ----

    def runtime_dir(self) -> Path:
        """运行时目录：放套接字与 authkey。

        POSIX 优先 ``$XDG_RUNTIME_DIR``（``/run/user/<uid>``，登录期存在、权限
        0700），但**只有在它真的可写时**才用——容器 / 沙箱里 ``/run`` 经常是
        只读挂载，照用只会让端点建不出来（而且失败看起来像「已有实例」）。
        不可写或缺席时退到 XDG 缓存目录下按 uid 隔离的子目录；服务端与客户端
        走同一个函数，不会各连各的。
        """
        if self._is_live():
            # 配置器给的运行时目录（``$XDG_RUNTIME_DIR/<author>/<app>``）只在真的
            # 能建出来时才用：容器 / 沙箱里 ``/run`` 常是只读挂载，照用只会让端点
            # 建不出来，而失败看起来像「已有实例」。
            preferred = platform_path.runtime_dir(self.name, self.author)
            if _creatable(preferred):
                return preferred
            return platform_path.cache_dir(self.name, self.author) / f"run-{self._uid()}"
        if self.platform is Platform.WINDOWS:
            return self._windows_local() / "run"
        runtime = self._env_path("XDG_RUNTIME_DIR")
        if runtime is not None and _writable(runtime):
            return runtime / self.name
        return self._cache_dir() / f"run-{self._uid()}"

    # ---- 端点 ----

    def endpoint(self, resource: str = "ipc") -> Endpoint:
        """某个资源的端点。

        POSIX → ``<runtime>/<resource>.sock``（超长时退到短路径）；
        Windows → ``\\\\.\\pipe\\<app>-<resource>-<user>``。
        """
        if self.platform is Platform.WINDOWS:
            return Endpoint(EndpointKind.PIPE, self.pipe_address(resource))
        return Endpoint(EndpointKind.SOCKET, str(self.socket_path(resource)))

    def pipe_address(self, resource: str = "ipc") -> str:
        """Windows 命名管道地址（带用户名，做到「同机不同用户互不干扰」）。"""
        return rf"\\.\pipe\{self.name}-{_as_segment(resource)}-{self._pipe_user()}"

    def socket_path(self, resource: str = "ipc") -> Path:
        """POSIX 套接字文件路径（已做 ``AF_UNIX`` 长度检查）。"""
        preferred = self.runtime_dir() / f"{_as_segment(resource)}.sock"
        limit = socket_path_limit(self.platform)
        if _fits(preferred, limit):
            return preferred

        # 路径太深（macOS 的 ~/Library、自定义 HOME）→ 退到系统临时目录。
        # 摘要里带上 name+author：同一应用的客户端与服务端算出同一个路径，
        # 不同应用不会撞在一起。
        digest = hashlib.sha256(
            f"{self.name}\x00{self.author or ''}".encode("utf-8")
        ).hexdigest()[:8]
        fallback = (
            Path(tempfile.gettempdir())
            / f"{self.name}-{digest}"
            / f"{_as_segment(resource)}.sock"
        )
        if _fits(fallback, limit):
            return fallback

        raise PathLayoutError(
            f"no usable socket path for {self.name!r}: {preferred} "
            f"({_path_bytes(preferred)} bytes) and {fallback} "
            f"({_path_bytes(fallback)} bytes) both exceed the {limit}-byte "
            f"AF_UNIX limit on {self.platform}"
        )

    # ---- 内部 ----

    def _windows_local(self) -> Path:
        """``%LOCALAPPDATA%\\[<author>\\]<name>``。"""
        base = self._env_path("LOCALAPPDATA")
        if base is None:
            base = self.home / "AppData" / "Local"
        return base.joinpath(
            *((self.author,) if self.author else ()), self.name,
        )

    def _is_live(self) -> bool:
        """布局描述的就是**当前进程**：真平台、``os.environ``、真实 ``~``。

        只有这时才让配置器那份实现（:mod:`albuswall.utils.platform_path`）算
        目录——它读的是真实的 ``sys.platform`` / ``os.environ``，拿它算模拟平台
        只会算出宿主的值。模拟平台（``layout(platform=...)``）因此继续走下面
        自算的分支，那个分支的唯一用途就是「把别的平台搬到本机验证」。
        """
        return (
            self.platform is system.current()
            and self.environ is os.environ
            and self.home == Path.home()
        )

    def _cache_dir(self) -> Path:
        """缓存目录（``runtime_dir`` 的 POSIX 退路就建在它下面）。

        当前进程用 :func:`albuswall.utils.platform_path.cache_dir`——与配置器
        登记的 ``path.cache`` 是同一个值；模拟平台走下面的自算分支。
        """
        if self._is_live():
            return platform_path.cache_dir(self.name, self.author)
        if self.platform is Platform.MACOS:
            return self.home / "Library" / "Caches" / self.name
        base = self._env_path("XDG_CACHE_HOME")
        if base is None:
            base = self.home / ".cache"
        return base / self.name

    def _env_path(self, var: str) -> Path | None:
        """读一个「目录」环境变量：能用就返回绝对路径，否则 ``None``。

        未设置、空串、相对路径都算「不能用」（XDG 规范明确要求忽略相对路径；
        Windows 的相对 ``%LOCALAPPDATA%`` 同样不可信）。
        """
        raw = self.environ.get(var)
        if raw is None:
            return None
        raw = self._expand(raw)
        if not raw or not self._is_absolute(raw):
            return None
        return Path(raw)

    def _expand(self, raw: str) -> str:
        """按**注入的** ``environ`` / ``home`` 展开 ``~`` 与 ``%VAR%``。"""
        text = raw.strip()
        if self.platform is Platform.WINDOWS:
            text = _WIN_ENV.sub(
                lambda m: self.environ.get(m.group(1), m.group(0)), text,
            )
        if text == "~":
            return str(self.home)
        for prefix in ("~/", "~\\"):
            if text.startswith(prefix):
                return str(self.home) + text[1:]
        return text

    def _is_absolute(self, raw: str) -> bool:
        """按目标平台的路径语法判断绝对性（宿主是 Linux 也要正确判 ``C:\\``）。"""
        flavour = PureWindowsPath if self.platform is Platform.WINDOWS else PurePosixPath
        return flavour(raw).is_absolute()

    def _uid(self) -> str:
        """当前用户 id（POSIX）；拿不到时用 ``"u"`` 占位。"""
        getuid = getattr(os, "getuid", None)
        if getuid is None:
            return "u"
        try:
            return str(getuid())
        except OSError:  # 极少数受限环境会抛
            return "u"

    def _pipe_user(self) -> str:
        """管道名里的用户名：去掉不能出现在 ``\\\\.\\pipe\\`` 名字里的字符。

        先看**注入的**环境（``USERNAME`` / ``USER`` / ``LOGNAME``），再退回
        :func:`getpass.getuser`——这样「模拟另一个用户」只需换 ``environ``。
        """
        for var in ("USERNAME", "USER", "LOGNAME"):
            candidate = self.environ.get(var)
            if candidate:
                return _as_segment(candidate) or "user"
        try:
            from getpass import getuser  # noqa: PLC0415  只在 Windows 分支用到

            user = getuser()
        except Exception:
            return "user"
        return _as_segment(user) or "user"


# ---------------------------------------------------------------------------
# 便利函数（本项目自己的运行时布局）
# ---------------------------------------------------------------------------

def default_layout() -> RuntimeLayout:
    """本项目（:data:`~.app.APP`）的运行时布局，取当前平台与真实环境。"""
    return RuntimeLayout(APP.name, APP.author)


def layout(
        name: str | None = None,
        author: str | None = None,
        *,
        platform: Platform | None = None,
        environ: Mapping[str, str] | None = None,
        home: str | Path | None = None,
) -> RuntimeLayout:
    """构造一个 :class:`RuntimeLayout`；``name`` 缺省用本项目的应用名。

    显式传 ``platform`` / ``environ`` / ``home`` 可以把平台分支「搬到」当前
    机器上验证。
    """
    return RuntimeLayout(
        name if name is not None else APP.name,
        author,
        platform=system.current() if platform is None else platform,
        environ=os.environ if environ is None else environ,
        home=Path.home() if home is None else Path(home),
    )


def runtime_dir() -> Path:
    """本项目的运行时目录。"""
    return default_layout().runtime_dir()


def socket_path(resource: str = "ipc") -> Path:
    """本项目的套接字文件路径（POSIX）。"""
    return default_layout().socket_path(resource)


def endpoint(resource: str = "ipc") -> Endpoint:
    """本项目的 IPC 端点。"""
    return default_layout().endpoint(resource)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _as_segment(value: str) -> str:
    """把任意字符串收敛成「能当文件名 / 管道名一段」的形式。"""
    cleaned = "".join(ch for ch in value if ch.isalnum() or ch in "-_.")
    return cleaned.strip(".") or ""


def _path_bytes(path: Path) -> int:
    """路径的字节长度（``sun_path`` 按字节算，不是按字符）。"""
    return len(os.fsencode(str(path)))


def _fits(path: Path, limit: int) -> bool:
    return _path_bytes(path) <= limit


def _creatable(path: Path) -> bool:
    """``path`` 能不能建出来：最近一个**已存在**的祖先是目录且可写。

    比 ``_writable(path)`` 多走一步「路径本身还不存在」的情况——运行时目录通常
    就是这样，判断标准落在它的祖先上。
    """
    probe = path
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            return False
        probe = parent
    return probe.is_dir() and _writable(probe)


def _writable(path: Path) -> bool:
    """``path``（或它最近的已存在祖先）是否可写——**不创建任何东西**。

    不存在的目录按「父目录可写就算可用」判定：真正的创建留给写文件的那一刻，
    这样算路径仍然是无副作用的纯查询。
    """
    probe = Path(path)
    while True:
        try:
            if probe.exists():
                return probe.is_dir() and os.access(probe, os.W_OK | os.X_OK)
        except OSError:
            return False
        parent = probe.parent
        if parent == probe:  # 走到根
            return False
        probe = parent
