#
"""端点定位与 authkey 管理。

**这里不再有任何平台判断**：端点在哪、authkey 放哪、权限怎么收，全部来自
``albuswall1.infrastructure.platform``（:class:`~.platform.endpoints.RuntimeLayout`
与 :mod:`~.platform.secure`）。

改之前本模块自己干这些事：``sys.platform == "win32"`` 分支、拼
``%LOCALAPPDATA%``、拼 ``XDG_RUNTIME_DIR``、``~/.cache/<app>/run-<uid>``、
手工清洗用户名、手写 ``os.open(..., 0o600)`` + ``O_EXCL`` 建 authkey。现在
只剩「取端点 / 取密钥」两个薄包装，改平台约定只需改
``platform/endpoints.py``。

端点形态（由 :meth:`RuntimeLayout.endpoint` 决定）：

- POSIX:   ``$XDG_RUNTIME_DIR/albuswall1/ipc.sock``
           （无可用 ``XDG_RUNTIME_DIR`` 时 ``<XDG 缓存>/albuswall1/run-<uid>/ipc.sock``；
           路径超出 ``AF_UNIX`` 上限时自动退到系统临时目录下的短路径）
- Windows: ``\\\\.\\pipe\\albuswall1-ipc-<user>``

authkey:    运行时目录下的 ``authkey`` 文件，0600。
"""
from __future__ import annotations

from pathlib import Path

from albuswall1.infrastructure.platform import endpoints, secure

__all__ = ["AUTHKEY_NAME", "authkey_path", "get_authkey", "get_endpoint", "runtime_dir"]

#: authkey 文件名（位于 :func:`runtime_dir` 下）
AUTHKEY_NAME = "authkey"


def runtime_dir() -> Path:
    """本应用运行时目录（放套接字与 authkey）。"""
    return endpoints.runtime_dir()


def endpoint_info() -> endpoints.Endpoint:
    """端点对象：带 ``kind``（套接字 / 管道）与 ``address``。"""
    return endpoints.endpoint()


def get_endpoint() -> str:
    """端点地址：套接字路径或 Windows 管道名。

    返回 ``str``（而不是 :class:`~.platform.endpoints.Endpoint`）是为了让调用
    方能原样递给 ``multiprocessing.connection.Listener`` / ``Client``。
    """
    return endpoint_info().address


def authkey_path() -> Path:
    """authkey 文件路径（``<runtime>/authkey``）。"""
    return runtime_dir() / AUTHKEY_NAME


def get_authkey(create: bool = False) -> bytes | None:
    """读 authkey；``create=True`` 时确保存在。

    Args:
        create: ``False``（客户端 / 探活用）缺失时返回 ``None``；``True``
            （服务端）缺失时生成 32 字节随机密钥并以 0600 落盘，并发安全
            （``O_EXCL``，撞车就复用对端刚建好的那一份）。

    Returns:
        密钥字节；``create=False`` 且不存在（或内容损坏）时 ``None``。
    """
    path = authkey_path()
    if not create:
        return secure.read_secret(path)
    return secure.create_secret(path)
