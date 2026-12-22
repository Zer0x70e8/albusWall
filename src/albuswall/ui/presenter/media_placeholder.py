#
"""把 ``[ui]`` 的两条占位设置 + 主题图标链，拼成 :class:`PlaceholderStyle`。

为什么这一层住在 presenter 而不是视图
=====================================

* **读配置**是 presenter 的事（视图不读配置、不认识服务，见
  ``ui/presenter/base.py`` 的分层表与 ``tests/test_ui/test_layering.py``）；
* **图标要走主题链**（用户主题 → 当前主题的 ``icons/`` → 随包 ``default``
  主题），那条链在 :meth:`albuswall.ui.presenter.theme.Theme.icon` 里 —— 与
  收藏爱心、库视图图标是**同一条**查找路径，所以用户换主题 / 只放两三张图标
  时，占位图也跟着走，不需要各自再实现一遍回退。

配置面（都在 ``ui.ini`` 的 ``[ui]`` 段）
========================================

================================  ======================================
``[ui] unsupported_media_icon``   占位图标。默认 ``${path:icons}/``
                                  ``${files:unsupported_media_icon}``
                                  （随包那张哭脸媒体文件）。
                                  **留空 = 不画图标**。
``[ui] unsupported_media_text``   文案模板，默认 ``{kind}``（换成大类名）。
                                  **留空 = 不画文案**。
================================  ======================================

两条都留空 = 完全关掉占位（那里就是一片空白，与改造前一致）。"能不能预览"
不在这里判 —— 那是 :mod:`albuswall.service.media` 的结论，不可配置。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from albuswall.configue.exceptions import ConfigueError as ConfigError

from ..utils.media_placeholder import (
    DEFAULT_PLACEHOLDER_STYLE,
    PlaceholderStyle,
)

__all__ = [
    "placeholder_icon_path",
    "placeholder_style",
    "placeholder_style_from",
]

#: 占位相关的两个 ``[ui]`` 键（点号名 = 设置页的行名）。
PLACEHOLDER_SETTINGS: tuple[str, ...] = (
    "ui.unsupported_media_icon",
    "ui.unsupported_media_text",
)


def _to_path(raw: object) -> Path | None:
    """配置值 → ``Path``；空白 / 含未展开 ``${...}`` 的值视为「没配置」。

    与 :func:`albuswall.ui.presenter.theme._to_path` 同一套判断：残留的
    ``${...}`` 意味着配置骨架缺了节点，把它当路径用只会得到一个永远不存在的
    文件名。
    """
    text = str(raw or "").strip()
    if not text or "${" in text:
        return None
    return Path(text).expanduser()


def placeholder_icon_path(theme: Any | None = None) -> str:
    """占位图标的绝对路径；**没配图标时返回空串**（= 不画图标）。

    与其它图标的关键差别：``[ui] unsupported_media_icon`` 留空是"不要图标"，
    而 :meth:`Theme.icon` 在"配置为空"时会继续去图标目录里按名字找 —— 那正是
    "清空配置就能关掉占位"会失效的地方。所以这里先看**配置原文**：空就是空，
    非空才交给主题链解析（链里还有用户主题 → 随包主题的兜底）。
    """
    try:
        from .theme import PLACEHOLDER_ICON_KEY, ThemeConfig

        raw = str(getattr(ThemeConfig(), PLACEHOLDER_ICON_KEY, "") or "")
    except (ConfigError, AttributeError, KeyError):
        raw = ""
    if not raw.strip():
        return ""
    lookup = getattr(theme, "icon", None) if theme is not None else None
    if callable(lookup):
        try:
            resolved = lookup(PLACEHOLDER_ICON_KEY)
        except Exception:  # noqa: BLE001 - 主题坏了不该拖垮绘制
            resolved = None
        if resolved is not None:
            return str(resolved)
    path = _to_path(raw)
    return "" if path is None else str(path)


def placeholder_style_from(theme: Any | None = None) -> PlaceholderStyle:
    """按当前配置 + 主题链拼出占位外观（配置不可用时退回默认值）。"""
    try:
        from .theme import PLACEHOLDER_TEXT_EXPR, ThemeConfig

        config = ThemeConfig()
        text = getattr(config, "unsupported_media_text", None)
    except (ConfigError, AttributeError, KeyError):
        text = None
    return PlaceholderStyle(
        icon=placeholder_icon_path(theme),
        # ``None``（读不到）用声明默认值；空串是用户**故意留空** = 不画文案。
        text=PLACEHOLDER_TEXT_EXPR if text is None else str(text),
    )


def placeholder_style(theme: Any | None = None) -> PlaceholderStyle:
    """:func:`placeholder_style_from` 的对外面（异常一律降级，不抛）。"""
    try:
        return placeholder_style_from(theme)
    except Exception:  # noqa: BLE001 - 占位只是装饰，读不到就用默认外观
        return DEFAULT_PLACEHOLDER_STYLE
