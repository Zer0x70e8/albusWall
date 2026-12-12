#
"""动态文案的**补充翻译**通道：一张按**纯 key** 索引的 ini。

为什么需要第二条通道
====================

``.qm`` 只能服务 ``lupdate`` 抓得到的东西 —— 字面量 ``tr("...")``。而设置页和
信息面板里有一批文案是**数据**：

* 段的标题（``SECTION_TITLES`` 那张表，``ui.setting.entries``）；
* 右侧状态字（``unsaved`` / ``default``，``ui.setting.rows.meta_of``）；
* 元信息面板的字段标签（``DEFAULT_FIELD_SPECS`` 那张表，
  ``ui.model.metadata_model``；源文是中文）。

这些字符串在源码里是**变量**，``tr(some_table[key])`` 不会被提取，于是它们在
任何语言的 ``.qm`` 里都不存在 —— 界面会一直显示源文。把它们塞进 ``.ts`` 也只能
靠手改，且一改源文就全丢（``.ts`` 的 key 是**源文**本身）。

于是第二条通道：``resources/i18n/keys.ini``，section 是**语言代码**，key 是
**稳定的纯 key**（``section.ui`` / ``meta.unsaved`` / ``metadata.width``），
与源文怎么改写无关。

契约
====

* 文件：``resources/i18n/keys.ini``，用 ``configparser`` 的基本语法
  （``[zh_CN]`` 段 + ``key = 文本`` 行）。文件缺失 / 段缺失 / key 缺失都**不是
  错误**：:func:`translate` 回退调用方给的 ``default``（通常就是源文），界面永远
  有字；
* 当前语言：由 :meth:`albuswall.ui.i18n.TranslationManager.set_language` 通过
  :func:`set_language` 推过来。本模块**不 import Qt**，也不自己问"现在什么
  语言" —— 于是 ``ui/setting/*`` 这类纯数据层用得动它；
* 缓存：按语言代码缓存，一个进程一份（:func:`clear_cache` 供测试热加载）。

key 的命名约定（拿不到就退源文，所以不需要"全覆盖"）：

======================  ====================================================
``section.<段>``         设置页的分组标题（``section.ui``、``section.path``）
``meta.<状态>``          设置页右侧的状态字（``unsaved`` / ``default``）
``setting.<点号名>``     设置页每一行的**名字**（``setting.ui.theme``）
``setting.<点号名>.desc``设置页每一行的**说明**（悬停提示 + 搜索面）
``metadata.<字段>``      信息面板的字段标签（``metadata.file_size`` …）
``library.<scope>``      相册页库视图的标题（``library.deleted`` / …；源文在
                         ``ViewService._VIRTUAL`` 里，是数据不是字面量）
======================  ====================================================

``setting.*`` 两组是"每一条设置叫什么、干什么"的文案：那两样东西不在配置声明里
（声明只有类型 + 默认值），所以由 :data:`albuswall.ui.setting.entries.
SETTING_LABELS` / :data:`~albuswall.ui.setting.entries.SETTING_DESCRIPTIONS`
给出英文源文，译文从这张表取。表里没有的那条设置**不查这张表**（界面直接显示
它的键名），所以这里也不需要覆盖全部设置项。
"""

from __future__ import annotations

import configparser
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Optional

from albuswall import resources

from .languages import normalize_language

__all__ = [
    "KEY_FILE_NAME",
    "LanguageKey",
    "clear_cache",
    "current_language",
    "keys_for",
    "set_language",
    "translate",
]

logger = logging.getLogger(__package__)

#: 补充表：``resources/i18n/`` 下与 ``.qm`` 并列的纯 key ini。
KEY_FILE_NAME = "keys.ini"

#: 一个语言代码 → 它那一整张 ``纯 key -> 译文`` 表。
LanguageKey = Mapping[str, str]

#: 当前界面语言代码（由 :class:`~albuswall.ui.i18n.TranslationManager` 推进来）。
#: 空串 = 还没设置过（:func:`translate` 一律回退 ``default``）。
_language: str = ""

#: 语言代码 → 已解析的表（懒加载；文件缺失时缓存空表，别每次问都读盘）。
_cache: dict[str, dict[str, str]] = {}


def set_language(code: object) -> str:
    """记下当前界面语言，返回规范后的代码（``""`` = 没有/未知语言）。

    只记状态，不发广播、不碰 Qt：界面文案的刷新由
    :class:`~albuswall.ui.i18n.TranslationManager` 的 ``LanguageChange`` 负责，
    本模块只是"当前是哪个语言"这一事实的**唯一**持有者（纯数据层也读得到）。
    """
    global _language
    normalized = normalize_language(code) or ""
    _language = normalized
    return normalized


def current_language() -> str:
    """当前界面语言代码；没设置过（或未知写法）时是空串。"""
    return _language


def _key_file() -> Optional[Path]:
    """``resources/i18n/keys.ini``；资源目录不可用时 ``None``。"""
    try:
        return resources.i18n_dir / KEY_FILE_NAME
    except Exception:  # noqa: BLE001 - 资源缺失不该让界面起不来
        logger.debug("i18n keys: 资源目录不可用，回退源文", exc_info=True)
        return None


def _read(path: Path) -> dict[str, dict[str, str]]:
    """整张 ini → ``语言代码 -> (key -> 译文)``。

    ``interpolation=None``：译文里出现 ``%`` 不能被当成插值占位；
    ``optionxform=str``：key 里的大小写（``MIME`` 之类）原样保留。
    """
    parser = configparser.ConfigParser(
        interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"))
    parser.optionxform = str
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error):
        logger.exception("i18n keys: 读不了 %s，补充译文全部回退源文", path)
        return {}
    return {
        section.strip(): {key.strip(): value for key, value in parser[section].items()}
        for section in parser.sections()
    }


def keys_for(code: object = None) -> LanguageKey:
    """某个语言（默认当前语言）的补充表；没有这个语言就是空表。

    ``code`` 接受 :func:`~albuswall.ui.languages.normalize_language` 认的任意
    写法；未知写法 / 空串 → 空表。表是只读视图，缓存到进程结束。
    """
    target = _language if code is None else (normalize_language(code) or "")
    if not target:
        return {}
    cached = _cache.get(target)
    if cached is not None:
        return cached

    table: dict[str, str] = {}
    path = _key_file()
    if path is not None:
        table = _read(path).get(target, {})
        if not table:
            logger.debug("i18n keys: %s 里没有 [%s] 段，回退源文", path, target)
    _cache[target] = table
    return table


def translate(key: str, default: str = "") -> str:
    """当前语言的补充译文；没有就给 ``default``。

    ``default`` 就是"源文"（调用方手上那句），所以任何一处漏译都只是显示源文，
    不会出现空字符串或 key 本身。

    .. code-block:: python

        translate("section.ui", "Interface")     # zh_CN → "界面"
        translate("metadata.file_size", "文件大小")  # en_US → "File size"
    """
    if not _language:
        return default
    return keys_for(_language).get(key, default)


def clear_cache() -> None:
    """丢掉已解析的表（测试热加载 / 打包后资源换过时才需要）。"""
    _cache.clear()
