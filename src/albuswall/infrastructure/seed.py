#
"""默认配置文件的播种：把随包默认配置补进配置目录，**从不覆盖已存在的文件**。

目录由 :mod:`albuswall.utils.platform_path` 负责（``setup(create=True)`` 会建好
全部 8 个），本模块只管**文件**，规则三条：

1. **标识文件**（:data:`RESOURCE_MARKER`，文件名固定）里写的是**配置资源的版本**
   （``albuswall.__about__.__config_resource_version__``），不是项目主版本——模板
   换了才 +1，回答「这份默认配置来自哪一版资源」。
2. 标识文件不存在 = 第一次见到这个目录：逐份补齐随包默认配置，最后落下标识文件。
3. 标识文件存在、但里面的版本比随包的那一版**旧** = 目录是上一版资源播种的：再
   **补一次缺失的文件**（新增的模板，例如 ``[ui]`` 拆出去之后才有的 ``ui.ini``），
   然后把标识文件刷成当前版本。版本已经相同 = 一个文件都不碰。

两种情况下都**只补缺失**：同名文件一律跳过——用户 / 旧版本写过的内容绝不覆盖，
连"用户故意删掉的那个文件"也不会被偷偷放回来。

于是 ``configue.bootstrap`` 可以先播种、后加载：``config.ini`` 一定存在（要么本来
就有，要么刚补上），用户的改动永远不会被这次启动吃掉。

模板映射见 :data:`SHIPPED_CONFIG_FILES`；落盘文件名以 ``albuswall.__about__``
的那几个常量为准（装配注册的、``log.bootstrap`` 默认用的，都是同一个字符串）：
主配置 ``config.ini``、界面偏好 ``ui.ini``、日志结构 ``log_config.ini``。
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
    __ui_config_file_name__,
)

from .platform import paths

__all__ = ["RESOURCE_MARKER", "SHIPPED_CONFIG_FILES", "ensure_config_files"]

_logger = logging.getLogger(__package__)

#: 配置目录的标识文件名：**固定**，内容只有一行——配置资源的版本。
RESOURCE_MARKER: Final[str] = "resource.version"

#: 随包默认配置文件，``(resources 别名, 落盘文件名)``。
SHIPPED_CONFIG_FILES: Final[tuple[tuple[str, str], ...]] = (
    ("default_config", __config_file_name__),
    ("default_ui_config", __ui_config_file_name__),
    ("default_log_config", __log_config_file_name__),
)


def ensure_config_files(
        config_dir: str | Path | None = None,
        *,
        version: str = __config_resource_version__,
) -> Path:
    """把随包的默认配置补进配置目录（只补缺失的）；返回目录路径。

    Args:
        config_dir: 配置目录（默认 ``paths.CONFIG``）。可以是任意目录——
            测试 / 便携模式 / ``[path] config`` 覆盖都自己指。
        version: 随包资源的版本，写进标识文件的那个值（默认
            :data:`albuswall.__about__.__config_resource_version__`；只有测试
            需要指别的版本）。

    Returns:
        解析后的配置目录（``Path``）。

    行为：

    * 目录不存在就建出来（父目录一并建）；
    * 标识文件不存在 → 逐份补缺失的默认配置（已存在的跳过），最后写入标识文件；
    * 标识文件存在、版本与 ``version`` 相同 → 直接返回，**不读也不写**任何配置；
    * 标识文件存在、版本比 ``version`` 旧 → 再补一次缺失的文件（新版本的模板，
      例如拆分之后才有的 ``ui.ini``），然后把标识文件刷成 ``version``。已有文件
      一个都不动，所以用户的改动照旧保留。

    「旧版本」是按**字符串不等**判定的：标识文件里读不出东西（``"?"``）也算旧，
    那条路径仍然只补缺失文件，破坏不了任何东西。
    """
    target = Path(paths.CONFIG if config_dir is None else config_dir)
    target.mkdir(parents=True, exist_ok=True)

    marker = target / RESOURCE_MARKER
    if not marker.exists():
        copied = _copy_templates(target)
        marker.write_text(f"{version}\n", encoding="utf-8")
        _logger.debug(
            "config dir seeded from resource version %s (%d files): %s",
            version, len(copied), target,
        )
        return target

    seeded = _marker_version(marker)
    if seeded == version:
        _logger.debug(
            "config dir already seeded (marker %s = %s); nothing copied",
            marker, seeded,
        )
        return target

    copied = _copy_templates(target)
    marker.write_text(f"{version}\n", encoding="utf-8")
    if copied:
        # 真的补了文件才值得说一声：升级过后目录里多了东西。
        _logger.info(
            "config dir upgraded from resource version %s to %s: added %s (%s); "
            "existing files were left alone",
            seeded, version, ", ".join(copied), target,
        )
    else:
        _logger.debug(
            "config dir already complete (marker %s = %s, resources %s); nothing copied",
            marker, seeded, version,
        )
    return target


def _copy_templates(target: Path) -> list[str]:
    """补齐目录里缺失的随包默认配置；返回真正复制过去的文件名。

    同名文件跳过，所以这个函数可以随便重跑：它只往目录里**加**文件。
    """
    copied: list[str] = []
    for alias, name in SHIPPED_CONFIG_FILES:
        destination = target / name
        if destination.exists():
            _logger.debug("config template skipped (exists): %s", destination)
            continue
        template = resources.get(alias, as_folder=False)
        shutil.copyfile(template, destination)
        copied.append(name)
        _logger.debug("config template copied: %s -> %s", template, destination)
    return copied


def _marker_version(marker: Path) -> str:
    """标识文件里记的资源版本（读不出来就是 ``"?"``，不当错误处理）。"""
    try:
        return marker.read_text(encoding="utf-8").strip() or "?"
    except OSError:                                  # pragma: no cover - 少见
        return "?"
