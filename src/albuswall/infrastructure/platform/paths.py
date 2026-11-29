#
"""跨平台默认目录。

源自 ``configue/utils/platform_dir.py``，改动只有两处（逻辑不变）：

* 修正 docstring 笔误：Linux 的配置目录是 ``~/.config/<app>``，不是
  ``~/._config/<app>``；
* 合并 Windows 分支的重复逻辑——``get_user_config_dir`` 与
  ``get_user_data_dir`` 在 Windows / macOS 上本来就是同一个目录
  （``%APPDATA%\\[<author>\\]<app>`` / ``~/Library/Application Support/<app>``），
  抽成 ``_shared_dir`` 之后两处不再各写一遍。

``get_cache_dir`` 优先用 ``platformdirs``，没装就走自带回退——与原件一致。
"""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional, Final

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


def _shared_dir(app_name: str, app_author: Optional[str] = None) -> Optional[Path]:
    """Windows / macOS 上「配置目录 == 数据目录」，写一份给两个 API 共用。

    Linux 上两者不同（``XDG_CONFIG_HOME`` vs ``XDG_DATA_HOME``），返回 ``None``
    让调用方走 XDG 分支。
    """
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return Path(base) / app_author / app_name if app_author else Path(base) / app_name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / app_name
    return None


def get_user_config_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回用户配置目录。

    按平台约定：

    - Windows: ``%APPDATA%\\[<author>\\]<app>``
    - macOS:   ``~/Library/Application Support/<app>``
    - Linux:   ``$XDG_CONFIG_HOME/<app>``（默认 ``~/.config/<app>``）
    """
    shared = _shared_dir(app_name, app_author)
    if shared is not None:
        return shared
    xdg_config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(xdg_config) / app_name


def get_user_data_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回用户数据目录。

    - Windows: ``%APPDATA%\\[<author>\\]<app>``（与配置目录同一个）
    - macOS:   ``~/Library/Application Support/<app>``（与配置目录同一个）
    - Linux:   ``$XDG_DATA_HOME/<app>``（默认 ``~/.local/share/<app>``）
    """
    shared = _shared_dir(app_name, app_author)
    if shared is not None:
        return shared
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(xdg_data) / app_name


def get_cache_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """返回持久化缓存目录（优先 ``platformdirs``，否则按平台约定回退）。"""
    try:
        mod = importlib.import_module("platformdirs")
    except ImportError:
        return _fallback_cache_dir(app_name, app_author)
    return Path(mod.user_cache_dir(app_name, app_author))


def get_temp_dir(app_name: str) -> Path:
    """返回临时目录（系统 tmp 下的 app 子目录，确保存在）。"""
    temporary = Path(tempfile.gettempdir()) / app_name
    temporary.mkdir(parents=True, exist_ok=True)
    return temporary


def _fallback_cache_dir(app_name: str, app_author: Optional[str] = None) -> Path:
    """``platformdirs`` 缺席时的回退实现。"""
    home = Path.home()

    if sys.platform == "win32":
        # Windows: %LOCALAPPDATA%\<author>\<app>\Cache
        base = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        if app_author:
            return Path(base) / app_author / app_name / "Cache"
        return Path(base) / app_name / "Cache"

    if sys.platform == "darwin":
        # macOS: ~/Library/Caches/<app>
        return home / "Library" / "Caches" / app_name

    # Linux: 跟随 XDG_CACHE_HOME，默认 ~/.cache
    base = os.environ.get("XDG_CACHE_HOME") or str(home / ".cache")
    return Path(base) / app_name


# ---------------------------------------------------------------------------
# 快照常量
# ---------------------------------------------------------------------------
# 上面四个函数的计算只依赖「应用名 / 发行者 + 进程启动时的环境」，一个进程里
# 不会变；每次调用都重算一遍 `~` 展开、`platformdirs` 导入、`tempfile` 缓存，
# 调用点多起来就是白花钱。这里在 import 期算一次存下来，用 ``paths.CONFIG``
# 之类的短名字直接取——``paths`` 这个模块名已经把「这是路径」说清楚了，常量
# 名不必再带 ``_DIR`` 后缀。
#
# ``TEMP`` 与 :func:`get_temp_dir` 的唯一区别：**不建目录**。import 期就往
# ``/tmp`` 里 mkdir 属于不必要的副作用；值完全一样，真要目录存在再调函数。
#
# 注意这是快照：进程启动后再改 ``XDG_CONFIG_HOME`` 之类不会反映到这里（那是
# 测试才做的事，用函数版本）。应用名 / 发行者取自
# ``platform.app.APP``，不在这里另拼一份。

_APP_NAME = APP.name
_APP_AUTHOR = APP.author

CONFIG: Final[Path] = get_user_config_dir(_APP_NAME, _APP_AUTHOR)
DATA: Final[Path] = get_user_data_dir(_APP_NAME, _APP_AUTHOR)
CACHE: Final[Path] = get_cache_dir(_APP_NAME, _APP_AUTHOR)
TEMP: Final[Path] = Path(tempfile.gettempdir()) / _APP_NAME
