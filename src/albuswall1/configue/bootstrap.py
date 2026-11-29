# -*- coding:utf-8 -*-
"""配置装配（bootstrap）：配置子域的**流程级编排入口**。

对进程入口（``main.py``）只暴露 :func:`assemble`：

    assemble(container)                       # 默认环境 + 严格读
    assemble(container, strictness=...)       # 组合根显式选策略

入口只表达「用哪套环境 / 哪种严格度」；slot 结构、cache 目录播种、
registry fork 策略、bind 语义全部由本模块负责。原语见 ``stages``，
多实例收口见 ``multi``。

环境覆盖
========

``config_dir`` / ``cache_dir`` 可覆盖默认路径（测试 / 多环境）；省略时从
``infrastructure.platform.paths`` 读。``strictness`` 可覆盖读方向严格度
（默认 ``STRICT``：读不出的值当场抛，而不是悄悄变 ``None``）。

cache 目录前置条件
==================

``cache`` slot 用 ``optional=False``——文件缺失是真错误；因此装配前先
``ensure_cache_files(cache_dir)``，缺什么补什么（不覆盖已有文件）。这个
顺序契约收在本模块里，调用方不需要知道。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from .multi import ConfigSlot, register_all, setup_all
from .registry import default_registry
from .stages import DEFAULT_FILE_NAME
from .strictness import Strictness

if TYPE_CHECKING:
    from albuswall1.core import Container

    from .configue import Configue

__all__ = ["assemble"]

_logger = logging.getLogger(__name__)


def _default_paths() -> tuple[Path, Path]:
    """默认 config / cache 目录（延迟 import：让 configue 导入期不依赖 infrastructure）。"""
    from albuswall1.infrastructure.platform.paths import CACHE, CONFIG

    return Path(CONFIG), Path(CACHE)


def _cache_file_name() -> str:
    from albuswall1.infrastructure.cache import CACHE_FILE_NAME

    return CACHE_FILE_NAME


def _ensure_cache_dir_ready(cache_dir: Path) -> None:
    """cache 目录前置：先补齐缺失模板（不覆盖），再让 cache slot 走 strict。"""
    from albuswall1.infrastructure.cache import ensure_cache_files

    ensure_cache_files(cache_dir)


def assemble(
        container: "Container",
        *,
        config_dir: str | Path | None = None,
        cache_dir: str | Path | None = None,
        config_file_name: str = DEFAULT_FILE_NAME,
        cache_file_name: str | None = None,
        strictness: Strictness = Strictness.STRICT,
        bind: str | None = "main",
) -> dict[str, "Configue"]:
    """装配 main + cache 两个配置实例（配置子域的流程级入口）。

    顺序即依赖顺序：

    1. 解析路径（覆盖值优先，否则读默认）；
    2. cache 目录前置：``ensure_cache_files`` 补齐缺失模板；
    3. 声明两个 slot：``main``（默认表，bind 目标）+ ``cache``（fork 表，
       ``optional=False``——文件必须存在）；
    4. ``register_all``（阶段 1 原语的多实例版）；
    5. ``setup_all``（阶段 2 原语的多实例版）：只有 ``bind`` 指向的实例
       （默认 ``main``）抢当前作用域，其余只进容器。

    Args:
        container: 依赖容器。
        config_dir: 主配置目录；``None`` → ``infrastructure.platform.paths.CONFIG``。
        cache_dir: cache 配置目录；``None`` → ``infrastructure.platform.paths.CACHE``。
        config_file_name: 主配置文件名（默认 ``config.ini``）。
        cache_file_name: cache 配置文件名；``None`` → ``infrastructure.cache.CACHE_FILE_NAME``。
        strictness: 两个 slot 共用的读方向严格度（默认 ``STRICT``）。
        bind: 抢当前作用域的 slot 名；默认 ``"main"``。``None`` = 一个都不绑。

    Returns:
        ``{name: Configue}``，保持 ``main`` / ``cache`` 顺序（可用于 ``close_all``）。

    Raises:
        ValueError: ``bind`` 不在 slot 名字里（透传 ``setup_all``）。
        MissingDependencyError: 极不可能——本函数自己先调了 ``register_all``。
    """
    default_config_dir, default_cache_dir = _default_paths()
    main_dir = Path(config_dir) if config_dir is not None else default_config_dir
    cache_path = Path(cache_dir) if cache_dir is not None else default_cache_dir
    resolved_cache_file = (
        cache_file_name if cache_file_name is not None else _cache_file_name()
    )

    # 1) cache 目录前置：后续 cache slot 的 optional=False 依赖它
    _ensure_cache_dir_ready(cache_path)

    # 2) slot 结构：main 用默认表（config.registry 自省依赖它），
    #    cache 用 fork 表（多实例不共享默认表）；只有 main 抢当前作用域。
    slots = (
        ConfigSlot(
            "main",
            main_dir,
            config_file_name,
            strictness=strictness,
        ),
        ConfigSlot(
            "cache",
            cache_path,
            resolved_cache_file,
            registry=default_registry().fork(),
            strictness=strictness,
            optional=False,
        ),
    )

    # 3) 两阶段原语
    register_all(container, slots)
    configs = setup_all(container, slots, bind=bind)

    _logger.debug(
        "config bootstrap assembled: slots=%r bind=%r",
        [slot.name for slot in slots], bind,
    )
    return configs
