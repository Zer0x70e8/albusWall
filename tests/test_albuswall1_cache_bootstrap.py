#
"""cache 目录播种 + boot 双实例装配的验收。

钉死的语义（改实现前先看这里）：

* ``resources/cache/cache_mate.ini`` 是**随包空模板**：cache 里的元信息文件
  （偏移量式头部）由缓存功能落地后写入，装配层只负责把它补齐；
* 播种**只补缺失**：已存在的一律跳过，内容绝不覆盖（用户 / 缓存模块写过的
  数据不能丢）；
* boot 里的 ``_assemble_config`` 先播种、再 ``register_all`` / ``setup_all``：
  main 走默认声明表、cache 走 ``fork()``，只有 main 抢当前作用域；
* cache slot 的 ``optional=False`` 建立在「文件一定存在」上——这是播种之后
  才成立的约定，不是凭空收紧。
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from albuswall1 import main as app_main
from albuswall1 import resources
from albuswall1.configue import Configue, current_config, default_registry
from albuswall1.core import Application, Container
from albuswall1.infrastructure import cache as cache_mod
from albuswall1.log import bootstrap as log_bootstrap


# ---------------------------------------------------------------------------
# 随包模板
# ---------------------------------------------------------------------------

def test_cache_template_ships_in_resources() -> None:
    """模板存在、是空文件、名字与 ``CACHE_FILE_NAME`` 一致。"""
    template = resources.get("cache_mate", as_folder=False)
    assert template.is_file()
    assert template.name == cache_mod.CACHE_FILE_NAME == "cache_mate.ini"
    assert template.read_bytes() == b""
    assert template.parent == resources.get("cache", as_folder=True)


# ---------------------------------------------------------------------------
# 播种
# ---------------------------------------------------------------------------

def test_ensure_cache_files_copies_missing_template(tmp_path: Path) -> None:
    """目录 / 文件都缺：建目录 + 复制模板（逐字节）。"""
    target = tmp_path / "cache"
    assert not target.exists()

    result = cache_mod.ensure_cache_files(target)

    assert result == target
    mate = target / cache_mod.CACHE_FILE_NAME
    assert mate.is_file()
    assert mate.read_bytes() == resources.get("cache_mate").read_bytes()


def test_ensure_cache_files_never_overwrites(tmp_path: Path) -> None:
    """已有内容不动（缓存模块写过的偏移量不能被模板覆盖）。"""
    target = tmp_path / "cache"
    target.mkdir()
    mate = target / cache_mod.CACHE_FILE_NAME
    mate.write_text("[cache]\noffset = 128\n", encoding="utf-8")

    cache_mod.ensure_cache_files(target)

    assert mate.read_text(encoding="utf-8") == "[cache]\noffset = 128\n"


def test_ensure_cache_files_is_idempotent(tmp_path: Path) -> None:
    """重复调用不报错、不改内容。"""
    target = tmp_path / "cache"
    cache_mod.ensure_cache_files(target)
    first = (target / cache_mod.CACHE_FILE_NAME).read_bytes()

    cache_mod.ensure_cache_files(target)

    assert (target / cache_mod.CACHE_FILE_NAME).read_bytes() == first


# ---------------------------------------------------------------------------
# 配置装配（boot 的 phase 1 核心）
# ---------------------------------------------------------------------------

def test_assemble_config_assembles_main_and_cache(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main + cache 两个实例：key 各自一组、只有 main 绑、cache 文件已就位。"""
    config_dir = tmp_path / "config"
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(app_main, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(app_main, "CACHE_DIR", cache_dir)

    container = Container()
    try:
        app_main._assemble_config(container)  # noqa: SLF001

        config = container.require("config")
        cache = container.require("cache")
        assert isinstance(config, Configue)
        assert isinstance(cache, Configue)
        assert config is not cache
        assert container.require("configue") is config
        assert container.require("cache_configue") is cache

        # 只有 main 抢当前作用域
        assert current_config() is config
        assert cache._bind_token is None                    # noqa: SLF001

        # 播种先于装配：cache 文件存在，optional=False 才成立
        assert (cache_dir / cache_mod.CACHE_FILE_NAME).is_file()
        (cache_file,) = cache.files()
        assert cache_file.name == "cache"
        assert cache_file.loaded
        assert cache_file.optional is False
        assert config.files()[0].optional is True

        # 声明表隔离：main 走默认表，cache 走 fork
        assert container.require("config_registry") is default_registry()
        assert container.require("cache_registry") is not default_registry()
        assert container.require("cache_spec").optional is False
    finally:
        for name in ("cache", "config"):
            instance = container.get(name)
            if isinstance(instance, Configue):
                instance.close()


def test_boot_wires_both_instances(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全量 ``_boot``：Application 容器里两个实例都在，且 cache 未占 _current。

    全量 boot 会碰进程级单例（Application / 根 logger / IPC 环境的缓存目录），
    所以这里把 logger 状态与容器实例在结束时还原，避免影响同目录其它用例。
    """
    root = logging.getLogger()
    app_logger = logging.getLogger(log_bootstrap.LOGGER_NAME)
    root_state = (root.level, list(root.handlers))
    app_state = (app_logger.level, list(app_logger.handlers))

    monkeypatch.setattr(app_main, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(app_main, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", "")

    app = Application()
    container = app.container()
    instances: list[Configue] = []
    try:
        app_main._boot(app)  # noqa: SLF001

        config = container.require("config")
        cache = container.require("cache")
        instances.extend((config, cache))
        assert isinstance(config, Configue) and isinstance(cache, Configue)
        assert current_config() is config
        assert cache._bind_token is None                    # noqa: SLF001
        assert (tmp_path / "cache" / cache_mod.CACHE_FILE_NAME).is_file()
        # ``app.resolve_slot("config")`` 拿到的就是 main 实例
        assert app.resolve_slot("config") is config
    finally:
        for config in reversed(instances):
            config.close()
        log_bootstrap._reset_module_state()  # noqa: SLF001
        root.setLevel(root_state[0])
        root.handlers[:] = root_state[1]
        app_logger.setLevel(app_state[0])
        app_logger.handlers[:] = app_state[1]
