#
"""``textstore``：BOM / EOL / 权限 / 符号链接 / 陈旧检测。

这一层是「文件到底是什么样子」的唯一判断点，所以用例也按文件形态来分：
编码、换行、权限、链接、并发。全部在 ``tmp_path`` 里，不碰真实配置目录。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from albuswall.infrastructure.config.textstore import (
    ConfigDocumentError,
    ConfigEncodingError,
    Document,
    StaleDocumentError,
    fingerprint_of,
    read_document,
    write_document,
)


# ==================== 读 ====================

def test_read_plain_utf8(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")

    doc = read_document(target)

    assert doc.text == "[a]\nk = v\n"
    assert doc.encoding == "utf-8"
    assert doc.had_bom is False
    assert doc.eol == "\n"
    assert doc.exists is True
    assert doc.path == target.resolve()
    assert doc.mode == target.stat().st_mode & 0o7777
    assert doc.fingerprint == (target.stat().st_mtime_ns, target.stat().st_size)


def test_read_utf8_with_bom_strips_it_but_remembers(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes(b"\xef\xbb\xbf[a]\nk = v\n")

    doc = read_document(target)

    assert doc.had_bom is True
    assert doc.encoding == "utf-8-sig"
    assert not doc.text.startswith("\ufeff")
    assert doc.text == "[a]\nk = v\n"


def test_read_non_utf8_raises_instead_of_guessing(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes("[a]\nk = v\n".encode("latin-1") + "caf\xe9".encode("latin-1"))

    with pytest.raises(ConfigEncodingError):
        read_document(target)


def test_read_missing_file_returns_empty_document(tmp_path):
    target = tmp_path / "nope.ini"

    doc = read_document(target)

    assert isinstance(doc, Document)
    assert doc.text == ""
    assert doc.exists is False
    assert doc.fingerprint is None
    assert doc.mode is None
    assert doc.path == target.resolve()


def test_read_crlf_file(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes(b"[a]\r\nk = v\r\n")

    doc = read_document(target)

    assert doc.eol == "\r\n"
    assert "\r\n" in doc.text


def test_read_file_without_trailing_newline(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v", encoding="utf-8")

    assert read_document(target).text == "[a]\nk = v"


# ==================== 写 ====================

def test_write_roundtrip_returns_new_document(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")
    doc = read_document(target)

    updated = write_document(doc, "[a]\nk = w\n")

    assert updated.text == "[a]\nk = w\n"
    assert target.read_text(encoding="utf-8") == "[a]\nk = w\n"
    assert updated is not doc
    assert updated.fingerprint != doc.fingerprint
    assert doc.text == "[a]\nk = v\n"  # 旧快照不动


def test_write_keeps_0600_permissions(tmp_path):
    target = tmp_path / "secret.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")
    target.chmod(0o600)
    doc = read_document(target)
    assert doc.mode == 0o600

    write_document(doc, "[a]\nk = w\n")

    assert target.stat().st_mode & 0o7777 == 0o600


def test_write_new_file_uses_umask_default(tmp_path):
    target = tmp_path / "fresh.ini"
    doc = read_document(target)
    assert doc.mode is None

    write_document(doc, "[a]\nk = v\n")

    assert target.read_text(encoding="utf-8") == "[a]\nk = v\n"
    umask = os.umask(0o022)
    os.umask(umask)
    assert target.stat().st_mode & 0o777 == 0o666 & ~umask


def test_write_preserves_bom(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes(b"\xef\xbb\xbf[a]\nk = v\n")
    doc = read_document(target)

    write_document(doc, "[a]\nk = w\n")

    assert target.read_bytes().startswith(b"\xef\xbb\xbf")


def test_write_preserves_crlf(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes(b"[a]\r\nk = v\r\n")
    doc = read_document(target)

    write_document(doc, "[a]\nk = w\n[b]\nx = 1\n")

    assert target.read_bytes() == b"[a]\r\nk = w\r\n[b]\r\nx = 1\r\n"


def test_write_through_symlink_keeps_the_link(tmp_path):
    real = tmp_path / "real.ini"
    real.write_text("[a]\nk = v\n", encoding="utf-8")
    link = tmp_path / "link.ini"
    link.symlink_to(real)

    doc = read_document(link)
    assert doc.path == real.resolve()  # 读的就是真实目标

    write_document(doc, "[a]\nk = w\n")

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "[a]\nk = w\n"


# ==================== 陈旧检测 ====================

def test_external_modification_raises_and_does_not_overwrite(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")
    doc = read_document(target)

    target.write_text("[a]\nk = someone-else\n", encoding="utf-8")

    with pytest.raises(StaleDocumentError):
        write_document(doc, "[a]\nk = mine\n")

    assert target.read_text(encoding="utf-8") == "[a]\nk = someone-else\n"


def test_file_created_after_empty_read_is_stale(tmp_path):
    target = tmp_path / "a.ini"
    doc = read_document(target)          # 不存在 → 空快照
    target.write_text("[a]\nk = v\n", encoding="utf-8")

    with pytest.raises(StaleDocumentError):
        write_document(doc, "[a]\nk = w\n")


def test_check_stale_false_overwrites_on_purpose(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")
    doc = read_document(target)
    target.write_text("[a]\nk = other\n", encoding="utf-8")

    write_document(doc, "[a]\nk = w\n", check_stale=False)

    assert target.read_text(encoding="utf-8") == "[a]\nk = w\n"


def test_two_writes_from_the_same_document_second_is_stale(tmp_path):
    target = tmp_path / "a.ini"
    target.write_text("[a]\nk = v\n", encoding="utf-8")
    doc = read_document(target)

    first = write_document(doc, "[a]\nk = one\n")

    with pytest.raises(StaleDocumentError):
        write_document(doc, "[a]\nk = two\n")

    assert target.read_text(encoding="utf-8") == "[a]\nk = one\n"

    # 用返回的新文档继续写就没问题
    write_document(first, "[a]\nk = two\n")
    assert target.read_text(encoding="utf-8") == "[a]\nk = two\n"


# ==================== 其它 ====================

def test_fingerprint_of_missing_path_is_none(tmp_path):
    assert fingerprint_of(tmp_path / "nope") is None


def test_read_only_file_reports_error_type():
    """``ConfigEncodingError`` / ``StaleDocumentError`` 同属一个基类，便于上层兜。"""
    assert issubclass(ConfigEncodingError, ConfigDocumentError)
    assert issubclass(StaleDocumentError, ConfigDocumentError)


def test_document_with_text_helper_normalizes_eol(tmp_path):
    target = tmp_path / "a.ini"
    target.write_bytes(b"[a]\r\nk = v\r\n")
    doc = read_document(target)

    assert doc.with_text("x\ny") .text == "x\r\ny"


def test_write_creates_missing_parents(tmp_path):
    target = tmp_path / "deep" / "dir" / "a.ini"
    doc = read_document(target)

    write_document(doc, "[a]\nk = v\n")

    assert Path(target).read_text(encoding="utf-8") == "[a]\nk = v\n"
