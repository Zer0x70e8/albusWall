#
"""文本文件的读写原语：BOM / EOL / 权限 / 陈旧检测。

codec（``ini.py`` / ``json_.py``）只处理**字符串**，不碰路径与字节；把「这个
文件到底是什么样子」收拢到这一层，好处是三个各格式共享同一套：
UTF-8（含 BOM）、CRLF/LF、0600 权限、符号链接、写入前的陈旧检测。

读：``read_document(path) -> Document``
    * 文件不存在 → 空 ``Document``（``text=""``、``fingerprint=None``），
      不抛异常——「没有配置文件」是最常见的正常情况；
    * 非 UTF-8 → :class:`ConfigEncodingError`（不做 latin-1 兜底：猜错编码会
      把用户的配置写坏）；
    * BOM 剥掉，但记在 ``had_bom`` 里，写回时原样补上；
    * EOL 按「文本里有没有 ``\\r\\n``」判定，写回时统一成同一种；
    * ``path`` 是 ``resolve()`` 后的**真实目标**，``fingerprint`` 是
      ``(st_mtime_ns, st_size)``，用于写入前的陈旧检测。

写：``write_document(doc, text) -> Document``
    * 先做陈旧检测（读完之后文件被别人改过 → :class:`StaleDocumentError`，
      绝不覆盖）；
    * ``atomic_write(fsync=True, mode=doc.mode, follow_symlink=False)``：权限、
      落盘、原子性都在 ``infrastructure.fs`` 里，这里只负责内容与编码；
    * 返回**新的** ``Document``（含新 fingerprint），旧对象不动。
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from albuswall1.infrastructure.fs import atomic_write

__all__ = [
    "BOM",
    "Document",
    "ConfigDocumentError",
    "ConfigEncodingError",
    "StaleDocumentError",
    "TextFileStore",
    "read_document",
    "write_document",
    "fingerprint_of",
]

#: UTF-8 BOM（写回 ``utf-8-sig`` 时由编码器自己补，这里只用于识别）
BOM: Final = codecs.BOM_UTF8

_ENCODING: Final = "utf-8"
_ENCODING_BOM: Final = "utf-8-sig"


class ConfigDocumentError(Exception):
    """配置文件读写的基类错误。"""


class ConfigEncodingError(ConfigDocumentError, ValueError):
    """内容解不开（非 UTF-8 文本 / 格式不合法 / 插值不可解析）。"""


class StaleDocumentError(ConfigDocumentError):
    """文件在读取之后被外部改过，写入会覆盖别人的改动。"""


@dataclass(frozen=True)
class Document:
    """一次读取的完整快照；``write_document`` 消费它、产出新的一份。"""

    #: 真实目标路径（已 ``resolve()``）
    path: Path
    #: 文件内容（不含 BOM）
    text: str
    #: ``"utf-8"`` 或 ``"utf-8-sig"``
    encoding: str
    #: 原文是否带 BOM
    had_bom: bool
    #: ``"\\n"`` 或 ``"\\r\\n"``
    eol: str
    #: 权限位（``st_mode & 0o7777``）；文件不存在 / 平台不报时为 ``None``
    mode: int | None
    #: ``(st_mtime_ns, st_size)``；文件不存在时为 ``None``
    fingerprint: tuple[int, int] | None

    @property
    def exists(self) -> bool:
        """读的时候文件是否存在（= 有没有 fingerprint）。"""
        return self.fingerprint is not None

    def with_text(self, text: str) -> Document:
        """只换内容的副本（不落盘；给「先渲染再比较」这类路径用）。"""
        eol = self.eol or "\n"
        return replace(self, text=text.replace("\r\n", "\n").replace("\n", eol))


def fingerprint_of(path: str | Path) -> tuple[int, int] | None:
    """``(st_mtime_ns, st_size)``；文件不存在 → ``None``。

    只用 stat 不读内容：陈旧检测要便宜。两个字段一起比，命中「改了内容但
    大小没变」的概率极低，同时避免依赖 inode 之类的平台细节。
    """
    try:
        st = Path(path).stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (st.st_mtime_ns, st.st_size)


def read_document(path: str | Path) -> Document:
    """读一个配置文本文件；不存在 → 空 ``Document``。"""
    real = Path(path).resolve()
    try:
        st = real.stat()
    except (FileNotFoundError, NotADirectoryError):
        return Document(
            path=real,
            text="",
            encoding=_ENCODING,
            had_bom=False,
            eol="\n",
            mode=None,
            fingerprint=None,
        )

    try:
        data = real.read_bytes()
    except OSError as exc:
        raise ConfigDocumentError(f"failed to read {real}: {exc}") from exc

    had_bom = data.startswith(BOM)
    encoding = _ENCODING_BOM if had_bom else _ENCODING
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ConfigEncodingError(
            f"{real} is not valid UTF-8 ({exc.reason} at byte {exc.start})"
        ) from exc

    return Document(
        path=real,
        text=text,
        encoding=encoding,
        had_bom=had_bom,
        eol="\r\n" if "\r\n" in text else "\n",
        mode=st.st_mode & 0o7777,
        fingerprint=(st.st_mtime_ns, st.st_size),
    )


def write_document(doc: Document, text: str, *, check_stale: bool = True) -> Document:
    """把 ``text`` 写回 ``doc.path``，返回新的 ``Document``。

    ``text`` 里的换行会统一成 ``doc.eol``；BOM 按 ``doc.had_bom`` 还原。
    ``check_stale=False`` 只给「我知道我在覆盖」的场景用（新建文件、迁移）。
    """
    if check_stale:
        current = fingerprint_of(doc.path)
        if doc.fingerprint is None:
            if current is not None:
                raise StaleDocumentError(
                    f"{doc.path} appeared after it was read; refusing to "
                    f"overwrite it"
                )
        elif current != doc.fingerprint:
            raise StaleDocumentError(
                f"{doc.path} changed since it was read "
                f"(expected {doc.fingerprint}, found {current})"
            )

    eol = doc.eol or "\n"
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", eol)

    def _write(tmp: Path) -> None:
        # newline="" 关闭换行翻译：EOL 已经在上面统一过了
        with tmp.open("w", encoding=doc.encoding, newline="") as handle:
            handle.write(normalized)

    atomic_write(
        doc.path,
        _write,
        mode=doc.mode,
        fsync=True,
        # doc.path 已经是真实目标：不再解析，避免把符号链接当成新文件替换
        follow_symlink=False,
    )

    st = doc.path.stat()
    return replace(
        doc,
        text=normalized,
        mode=st.st_mode & 0o7777,
        fingerprint=(st.st_mtime_ns, st.st_size),
    )


class TextFileStore:
    """``configue.ports.TextStore`` 的默认实现：把本模块的原语包成对象。

    ``Configue`` 只按协议（``exists`` / ``read_text`` / ``write_text``）读写
    配置文件，于是「编码 / BOM / 换行 / 权限 / 原子写 / 陈旧检测」全部留在
    这一层。**协议实现在上层**（``configue.ports``），本类不 import 它——两边
    的契约是结构化的，装配层（``configue.bootstrap``）负责把两者接起来。

    无状态：每次调用都是一次独立的读 / 写，不缓存 ``Document``。
    """

    __slots__ = ()

    def exists(self, path: Path) -> bool:
        """文件是否已经存在（``read_text`` 对缺文件返回空串，两者要能区分）。"""
        try:
            return Path(path).is_file()
        except OSError:  # 权限 / 坏链接：当作不存在，让上层按 optional 处理
            return False

    def read_text(self, path: Path) -> str:
        """读全文（缺文件 → 空串，非 UTF-8 → ``ConfigEncodingError``）。"""
        return read_document(path).text

    def write_text(self, path: Path, text: str) -> None:
        """整篇写回：先读一份快照再做陈旧检测，然后原子写。"""
        write_document(read_document(path), text)

    def __repr__(self) -> str:
        return "TextFileStore()"
