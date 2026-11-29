# -*- coding: utf-8 -*-
"""平台相关探测与提示。"""

from .display import has_desktop
from .tty import is_interactive
from .notify import notify_already_running
from . import paths
from .paths import get_cache_dir, get_temp_dir, get_user_config_dir, get_user_data_dir

__all__ = [
    "has_desktop",
    "is_interactive",
    "notify_already_running",
    "paths",
    "get_cache_dir",
    "get_temp_dir",
    "get_user_config_dir",
    "get_user_data_dir",
]
