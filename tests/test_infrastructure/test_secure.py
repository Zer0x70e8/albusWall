# test_secure: the private-file helpers (authkey read/write/remove).

"""``secure.read_secret`` / ``create_secret`` 的契约：**逐字节一致**。

曾经在这里踩过一个坑：``read_secret`` 用 ``strip()`` 去「空白」，而 authkey 是
**32 字节随机数**——末尾恰好是空白字节时（``\\x0b`` / ``\\t`` 约 2%，``\\n`` 约
0.4%），客户端读到的密钥比端点生成的短一截，握手报 ``digest sent was rejected``，
表现为「偶发连不上实例」。换成 ``rstrip(b"\\r\\n")`` 只解决了空白字节，末尾是
``\\n`` 的密钥仍会坏——所以最终语义是：**原样返回，只把空/纯空白文件当损坏**。
"""

from __future__ import annotations

import os

import pytest

from albuswall.infrastructure.platform import secure

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.mark.parametrize(
    "key",
    [
        b"A" * 31 + b"\x0b",              # 垂直制表符
        b"A" * 31 + b"\t",                # 制表符
        b"A" * 31 + b"\n",                # 换行
        b"A" * 31 + b"\r",                # 回车
        b"a b\tc",                        # 内部空白
        b"\x00\x01\x02",                  # 任意二进制
    ],
)
def test_round_trip_keeps_every_byte(tmp_path, key: bytes):
    path = tmp_path / "authkey"
    path.write_bytes(key)

    assert secure.read_secret(path) == key


def test_round_trip_with_create_secret(tmp_path):
    path = tmp_path / "authkey"
    key = secure.create_secret(path)

    assert len(key) == 32
    assert secure.read_secret(path) == key
    # 幂等：再建一次拿到的还是同一个密钥
    assert secure.create_secret(path) == key


def test_create_secret_never_returns_a_mangled_key(tmp_path):
    """反复建密钥：落盘的那份必须与返回的那份逐字节相同。"""
    for index in range(200):
        path = tmp_path / f"authkey-{index}"
        key = secure.create_secret(path)
        assert secure.read_secret(path) == key


@pytest.mark.parametrize("content", [b"", b"\n", b"\r\n", b"   "])
def test_empty_or_blank_reads_as_none(tmp_path, content: bytes):
    path = tmp_path / "authkey"
    path.write_bytes(content)

    assert secure.read_secret(path) is None


def test_missing_file_reads_as_none(tmp_path):
    assert secure.read_secret(tmp_path / "nope") is None


def test_create_secret_sets_private_mode(tmp_path):
    path = tmp_path / "authkey"
    secure.create_secret(path)

    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == secure.PRIVATE_FILE_MODE


def test_create_secret_rebuilds_a_corrupt_file(tmp_path):
    path = tmp_path / "authkey"
    path.write_bytes(b"\n")                    # 只有换行 = 损坏

    key = secure.create_secret(path)

    assert len(key) == 32
    assert secure.read_secret(path) == key
