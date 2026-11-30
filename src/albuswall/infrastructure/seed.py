#
"""默认配置文件的播种：配置目录里没有标识文件时，把随包默认配置补进去。

目录由 :mod:`albuswall.utils.platform_path` 负责（``setup(create=True)`` 会建好
全部 8 个），本模块只管**文件**，规则两条：

1. **标识文件**（:data:`RESOURCE_MARKER`，文件名固定）存在 = 这个目录已经播种过，
   一个文件都不碰。它里面写的是**配置资源的版本**
   （``albuswall.__about__.__config_resource_version__``），不是项目主版本——模板
   换了才 +1，回答「这份默认配置来自哪一版资源」。
2. 标识文件不存在 = 第一次见到这个目录：逐份补齐随包默认配置，**同名文件一律跳过**
   ——用户 / 旧版本写过的内容绝不覆盖，最后落下标识文件。

于是 ``configue.bootstrap`` 可以先播种、后加载：``config.ini`` 一定存在（要么本来
就有，要么刚补上），用户的改动永远不会被这次启动吃掉。

模板映射见 :data:`SHIPPED_CONFIG_FILES`；落盘文件名以 ``albuswall.__about__``
的两个常量为准（装配注册的、``log.bootstrap`` 默认用的，都是同一个字符串）。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Final

from albuswall import resources
from albuswall.__about__ import (
    __config_file_name__,
    __config_resource_version__,
    __log_config_file_name__,
)

from .platform import paths

__all__ = ["RESOURCE_MARKER", "SHIPPED_CONFIG_FILES", "ensure_config_files"]

_logger = logging.getLogger(__package__)

#: 配置目录的标识文件名：**固定**，内容只有一行——配置资源的版本。
RESOURCE_MARKER: Final[str] = "resource.version"

#: 随包默认配置文件，``(resources 别名, 落盘文件名)``。
SHIPPED_CONFIG_FILES: Final[tuple[tuple[str, str], ...]] = (
    ("default_config", __config_file_name__),
    ("default_log_config", __log_config_file_name__),
)


def ensure_config_files(config_dir: str | Path | None = None) -> Path:
    """配置目录里没有标识文件时播种随包默认配置；返回目录路径。

    Args:
        config_dir: 配置目录（默认 ``paths.CONFIG``）。可以是任意目录——
            测试 / 便携模式 / ``[path] config`` 覆盖都自己指。

    Returns:
        解析后的配置目录（``Path``）。

    行为：

    * 目录不存在就建出来（父目录一并建）；
    * 标识文件已存在 → 直接返回，**不读也不写**任何配置；
    * 标识文件不存在 → 逐份补缺失的默认配置（已存在的跳过），最后写入标识文件。
    """
    target = Path(paths.CONFIG if config_dir is None else config_dir)
    target.mkdir(parents=True, exist_ok=True)

    marker = target / RESOURCE_MARKER
    if marker.exists():
        _logger.debug(
            "config dir already seeded (marker %s = %s); nothing copied",
            marker, _marker_version(marker),
        )
        return target

    for alias, name in SHIPPED_CONFIG_FILES:
        template = resources.get(alias, as_folder=False)
        destination = target / name
        if destination.exists():
            _logger.debug("config template skipped (exists): %s", destination)
            continue
        shutil.copyfile(template, destination)
        _logger.debug("config template copied: %s -> %s", template, destination)

    marker.write_text(f"{__config_resource_version__}\n", encoding="utf-8")
    _logger.debug(
        "config dir seeded from resource version %s: %s",
        __config_resource_version__, target,
    )
    return target


def _marker_version(marker: Path) -> str:
    """标识文件里记的资源版本（读不出来就是 ``"?"``，不当错误处理）。"""
    try:
        return marker.read_text(encoding="utf-8").strip() or "?"
    except OSError:                                  # pragma: no cover - 少见
        return "?"
