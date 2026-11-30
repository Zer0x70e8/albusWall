#
"""跨平台默认目录：配置器那份实现的薄包装。

8 个平台目录只有一处实现，就是 ``albuswall.utils.platform_path``（配置器
``configue.bootstrap`` 用它登记 ``path.*`` 配置项）。本模块只做两件事：

* 把配置器那份 API 换成这里的名字（``get_user_config_dir`` / ``DATA`` / …），
  给「不认识配置器」的调用方留一个稳定入口；
* 用 :data:`~.app.APP` 的身份算 ``CONFIG`` / ``DATA`` / ``CACHE`` / ``TEMP``
  四个快照常量。

不在这里另写一套平台分支：以前这里是配置器那份实现的**拷贝**，两份一旦漂移，
用户就会看到两个不同的配置目录。
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Optional

from albuswall.utils import platform_path

# 只在文件末尾的「快照常量」里用到：应用名 / 发行者取自 platform.app.APP。
from .app import APP

__all__ = [
    "get_user_config_dir",
    "get_user_data_dir",
    "get_cache_dir",
    "get_temp_dir",
    "CONFIG",
    "DATA",
    "CACHE",
    "TEMP",
]


def get_user_config_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回用户配置目录（``platform_path.config_dir``）。"""
    return platform_path.config_dir(app_name, app_author)


def get_user_data_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回用户数据目录（``platform_path.data_dir``）。"""
    return platform_path.data_dir(app_name, app_author)


def get_cache_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回持久化缓存目录（``platform_path.cache_dir``）。"""
    return platform_path.cache_dir(app_name, app_author)


def get_temp_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回临时目录并确保存在（``platform_path.temp_dir`` + ``mkdir``）。

    只有 ``create`` 不同：要「只算路径、不建目录」用 ``TEMP``。
    """
    return platform_path.temp_dir(app_name, app_author, create=True)


# ---------------------------------------------------------------------------
# 快照常量
# ---------------------------------------------------------------------------
# 上面四个函数只依赖「应用名 / 发行者 + 进程启动时的环境」，一个进程里不会变；
# 这里在 import 期算一次存下来，用 ``paths.CONFIG`` 之类的短名字直接取。
#
# ``TEMP`` 与 :func:`get_temp_dir` 的唯一区别：**不建目录**。import 期就往
# ``/tmp`` 里 mkdir 属于不必要的副作用；值完全一样，真要目录存在再调函数。
#
# 注意这是快照：进程启动后再改 ``XDG_CONFIG_HOME`` 之类不会反映到这里（那是
# 测试才做的事，用函数版本）。应用名 / 发行者取自 ``platform.app.APP``，
# 不在这里另拼一份。

_APP_NAME = APP.name
_APP_AUTHOR = APP.author

CONFIG: Final[Path] = get_user_config_dir(_APP_NAME, _APP_AUTHOR)
DATA: Final[Path] = get_user_data_dir(_APP_NAME, _APP_AUTHOR)
CACHE: Final[Path] = get_cache_dir(_APP_NAME, _APP_AUTHOR)
TEMP: Final[Path] = platform_path.temp_dir(_APP_NAME, _APP_AUTHOR)
