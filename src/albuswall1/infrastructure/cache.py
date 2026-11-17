#
"""cache 目录准备：把随包模板补进 cache 目录（**只播种，不含缓存功能**）。

`cache` 实例（``ConfigSlot("cache", ...)``）装配的是 cache 目录下的元信息文件
（``cache_mate.ini``，语义类似 exe 头部的偏移量表：先有空文件，缓存功能落地后
往里写偏移量）。这个文件不是用户手写的配置，而是**运行期资产**——首个进程启动
时从 ``resources/cache/`` 复制一份过去，之后由缓存模块补写。

播种语义（与 ``albuswall`` 旧树的 ``seed_default_config`` 一致）：

* 目录不存在就建出来；
* 同名文件**已存在就跳过**（用户 / 缓存模块写过的内容绝不覆盖）；
* 内容是随包模板的逐字节副本（`:func:`resources.get` 只读源，不解析）。

于是 boot 可以在播种之后把 cache slot 的 ``optional`` 收紧成 ``False``：文件
一定存在（要么本来就有，要么刚补上），缺文件就是真错误。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Final

from albuswall1 import resources
from albuswall1.infrastructure.platform import paths

__all__ = [
    "CACHE_FILE_NAME",
    "ensure_cache_files",
]

_logger = logging.getLogger(__package__)

#: cache 实例的主配置文件名（= ``resources/cache/cache_mate.ini`` 的文件名）。
CACHE_FILE_NAME: Final[str] = "cache_mate.ini"


def ensure_cache_files(config_dir: str | Path | None = None) -> Path:
    """确保 cache 目录存在且模板文件齐全；返回目录路径。

    Args:
        config_dir: cache 目录（默认 ``paths.CACHE``）。可以是任意目录——
            测试 / 便携模式自己指。

    Returns:
        解析后的 cache 目录（``Path``）。

    行为：只补**缺失**的文件，已存在的一律跳过（不覆盖、不改内容）。
    """
    target = Path(paths.CACHE if config_dir is None else config_dir)
    target.mkdir(parents=True, exist_ok=True)

    template_dir = resources.get("cache", as_folder=True)
    for template in sorted(template_dir.iterdir()):
        if not template.is_file():
            continue
        destination = target / template.name
        if destination.exists():
            _logger.debug("cache template skipped (exists): %s", destination)
            continue
        shutil.copyfile(template, destination)
        _logger.debug("cache template copied: %s -> %s", template, destination)

    return target
