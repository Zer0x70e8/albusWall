#
"""设置页的**数据形状**：一行配置 = 一个 :class:`SettingEntry`。

这一层刻意是"哑"的纯数据（不碰 Qt、不认识配置器）：presenter 负责把
``configue`` 的行读出来、装成 :class:`SettingEntry` 交给视图；视图只负责把
它们排成一张表单。于是"怎么读配置"和"怎么画"之间只有这一个结构和一条边。

字段来源只有一处：``albuswall.service.config_settings.Setting``（点号名 +
已解析的值 + 声明默认值 + 类型名 + 所属文件 + 是否落盘）。本模块只做三件
展示用的事：

1. **值 → 文本**（:func:`format_value`）：``None`` / 空串 / 布尔各有一套写法，
   免得列表里出现 "None" 和 "" 这两种看不出区别的东西；
2. **段 → 标题/顺序**（:data:`SECTION_TITLES` / :data:`SECTION_ORDER`）：标题
   是给用户看的短名，顺序是"界面相关在前、底层管道在后"；
3. **段 → 是否展示**（:data:`INTERNAL_SECTIONS`）：纯运行期的内部件不进表单
   （见下）；
4. **段 × 文件 → 分组**（:func:`group_entries`）：分组键是 ``(段, 所属文件)``
   而不是只有段名。同一个 ``[ui]`` 可以分散在几份文件里（见 :func:`section_files`），
   一段标题只能说明"这些行属于同一段"，说明不了"它们来自同一份文件" —— 于是
   一份文件一组、段标题重复出现，由调用方（:mod:`albuswall.ui.setting.model`）
   在标题上补一句文件名；
5. **键 → 段内的先后**（:data:`KEY_ORDER`）：段里的键原来按字母排，于是
   ``[ui] language`` 排在 ``[ui] theme`` 前面只是因为 ``l < t`` —— 那是文件名的
   顺序，不是"改它之前先看哪一条"的顺序。这张表把**重要的、常改的**排在前面，
   没列出来的键照旧按名字跟在后面（见 :func:`sort_key`）。

"这条设置叫什么、是干什么的"也在这层（:data:`SETTING_LABELS` /
:data:`SETTING_DESCRIPTIONS` + :attr:`SettingEntry.label` / ``.description``）
==========================================================================

配置器声明里只有**类型 + 默认值**（见 :class:`albuswall.service.config_settings.
Setting`），没有"给人看的名字"和"一句话说明"。于是这两样东西在这里补：一张
``点号名 → 英文源文`` 的表，配上 :mod:`albuswall.ui.i18n_keys` 的纯 key 通道
（``setting.<点号名>`` / ``setting.<点号名>.desc``）做多语言 —— 那条通道不 import
Qt，所以纯数据层用得动，也不必为几个词去动 ``.ts``。

缺省行为必须是"**没有名字就显示键名**"：一张表不可能覆盖所有设置项（插件还会
往配置里加行），而没有名字的行仍然要能读、能搜、能改 —— 于是
:attr:`SettingEntry.label` 在表里查不到时退回 :attr:`SettingEntry.key`（段内
键名），而 :attr:`SettingEntry.name`（点号全名）永远是**身份**：``row_key`` /
写回 / 撤销全按它来，显示名改了不影响任何一条。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..i18n_keys import translate as translate_key

__all__ = [
    "INTERNAL_SECTIONS",
    "KEY_ORDER",
    "SECTION_ORDER",
    "SECTION_TITLES",
    "SETTING_DESCRIPTIONS",
    "SETTING_LABELS",
    "SettingEntry",
    "filter_entries",
    "format_value",
    "group_entries",
    "is_internal",
    "key_rank",
    "section_files",
    "section_title",
    "sort_key",
]

#: 不参与「设置操作」的内部段（只在文件里、由程序自己读写）：
#:
#: * ``window`` —— 每会话的界面状态（几何 / 上次的相册 / 网格列数），
#:   主窗口退出时自己写，用户去手改它没有意义。
#:
#: ``files`` 曾经也在这里，现在放出来了：那一段是**资源文件名**
#: （``log_config.ini`` / ``db.db`` / 图标名），改它们确实会让程序找不到文件，
#: 但它们和其它路径设置一样是「往文件里写一段原文」，用路径格编辑（原文 + 浏览）
#: 比让用户去翻配置文件强 —— 写错了下一次启动就看得出来，而不是先莫名失败。
#:
#: 想换个标准只改这一个元组；不在表里的段一律照常显示。
INTERNAL_SECTIONS: tuple[str, ...] = ("window",)

#: 段 → 表单里的标题（英文源文；视图侧再包一层 ``tr()`` 交给 i18n）。
SECTION_TITLES: dict[str, str] = {
    "ui": "Interface",
    "viewer": "Viewer keys",
    "detail": "Detail page keys",
    "shortcuts": "Global shortcut keys",
    "log": "Logging",
    "import": "Import",
    "thumbnail": "Thumbnails",
    "source_trash": "Source trash",
    "task": "Task pool",
    "db": "Database",
    "ipc": "IPC endpoint",
    "cli": "Command line",
    "path": "Directories",
    "files": "File names",
}

#: 段的展示顺序；没列出来的段排在后面（按段名排序）。
SECTION_ORDER: tuple[str, ...] = (
    "ui",
    "viewer",
    "detail",
    "shortcuts",
    "log",
    "import",
    "thumbnail",
    "source_trash",
    "task",
    "db",
    "ipc",
    "cli",
    "path",
    "files",
)

_ORDER_INDEX: dict[str, int] = {
    section: index for index, section in enumerate(SECTION_ORDER)
}

#: 段 → 段内键的先后（**人工排序**，不交给用户，也不读配置文件的书写顺序）。
#:
#: 为什么要有它：段里的键原来按名字排，于是 ``[ui] language`` 只因 ``l < t``
#: 就排在 ``[ui] theme`` 前面。可实际去改的时候，顺序应该是"先看界面语言、再看
#: 主题"，``[log] level`` 该在 ``[log] config`` 前面（级别是天天改的，配置文件
#: 是一次性设的），``[path]`` 里平台目录一串之后才是这个应用自己的两条。
#:
#: 表里没列出来的键**不丢**：它们照名字排在已列出的那些之后（见 :func:`key_rank`）。
#: 于是这张表可以只写"顺序有讲究的那几条"，新加的键（插件声明的也算）自动落在
#: 后面，不需要谁记得来登记一次。
#:
#: 换顺序只改这里一处；``sort_key`` 是唯一消费者，段 / 文件的先后不受影响。
KEY_ORDER: dict[str, tuple[str, ...]] = {
    "ui": ("language", "theme", "ui"),
    "viewer": (
        "next_asset", "previous_asset", "first_asset", "last_asset",
        "zoom_in", "zoom_out", "reset_zoom",
    ),
    "detail": (
        "previous", "next", "first", "last",
        "zoom_in", "zoom_out", "zoom_fit",
        "favorite", "organize", "edit", "information", "trash", "tag_input",
        "album", "close",
    ),
    "log": ("level", "config"),
    "import": ("batch_size", "process_timeout", "initial_backoff", "max_backoff"),
    "thumbnail": (
        "quality", "image_format", "batch_size", "thumb_root", "xdg_enabled",
        "failure_cooldown_sec", "write_max_retries", "write_retry_backoff_sec",
        "specs", "xdg_spec_map",
    ),
    "source_trash": (
        "xdg_compat", "orphan_min_age_seconds", "session_marker_path",
        "auto_cleanup_on_dirty", "reconciler_name", "priority", "debounce",
    ),
    "task": (
        "initial_max_concurrency", "min_concurrency", "max_concurrency",
        "process_workers",
        "cpu_high_threshold", "cpu_low_threshold",
        "mem_high_threshold", "mem_low_threshold",
        "check_interval", "scheduler_threads", "max_queue_size",
        "submit_timeout", "low_load_streak", "wait_warn_threshold",
    ),
    "db": ("must_exist",),
    "ipc": ("enabled",),
    "cli": ("enabled",),
    "path": (
        "config", "preference", "data", "cache", "state", "log", "runtime",
        "temp", "theme", "icons",
    ),
    "files": (
        "log", "db", "cache_db", "main_window_qss",
        "app_icon", "album_button", "search_button", "more_button",
        "favorite_icon", "library_deleted", "library_offline",
        "library_hidden",
    ),
}

#: ``段 → (键 → 名次)``：``KEY_ORDER`` 的反向索引（每条设置查一次，别现场数）。
_KEY_RANK: dict[str, dict[str, int]] = {
    section: {key: index for index, key in enumerate(keys)}
    for section, keys in KEY_ORDER.items()
}

#: 设置项 → **给人看的名字**（英文源文；多语言走 ``keys.ini`` 的
#: ``setting.<点号名>``，见 :mod:`albuswall.ui.i18n_keys`）。
#:
#: 只写"键名读不出来是什么"的那些（``[log] level`` / ``[ui] theme`` / 一串平台
#: 目录）。键名本身就够用的（``viewer.zoom_in`` / ``detail.previous`` ——
#: 一段键位，名字就是它的意思）不写，界面退回键名，读起来也不差。
SETTING_LABELS: dict[str, str] = {
    "ui.language": "Language",
    "ui.theme": "Theme",
    "ui.ui": "Interface implementation",
    "ui.unsupported_media_icon": "No-preview placeholder icon",
    "ui.unsupported_media_text": "No-preview placeholder text",
    "log.level": "Log level",
    "log.config": "Log config file",
    "path.config": "Config directory",
    "path.preference": "Preference directory",
    "path.data": "Data directory",
    "path.cache": "Cache directory",
    "path.state": "State directory",
    "path.log": "Log directory",
    "path.runtime": "Runtime directory",
    "path.temp": "Temp directory",
    "path.theme": "Theme directory",
    "path.icons": "Icon directory",
    "files.log": "Log config file name",
    "files.db": "Database file name",
    "files.cache_db": "Cache database file name",
    "files.main_window_qss": "Theme stylesheet name",
    "files.unsupported_media_icon": "Placeholder icon file name",
    "ipc.enabled": "IPC endpoint",
    "cli.enabled": "Command line",
    "db.must_exist": "Require an existing database",
    "thumbnail.quality": "Thumbnail quality",
    "thumbnail.image_format": "Thumbnail image format",
    "thumbnail.batch_size": "Thumbnails per batch",
    "import.batch_size": "Items per import batch",
}

#: 设置项 → 一句**说明**（英文源文；多语言走 ``setting.<点号名>.desc``）。
#:
#: 与 :data:`SETTING_LABELS` 分开两张表：有名字没说明的行照样显示名字，说明只是
#: tooltip 里的第二行 —— 表单里没有"第二行"这个位置（行高是按一条文字定的），
#: 说明只能挂在悬停提示上。
SETTING_DESCRIPTIONS: dict[str, str] = {
    "ui.language": "Interface language. Switching takes effect immediately.",
    "ui.theme": "Name of the active theme: a folder under the theme directory.",
    "ui.ui": "Which UI implementation draws the window.",
    "ui.unsupported_media_icon": "Icon drawn where a picture would be when the "
                                 "asset has no preview (video, audio, document, "
                                 "an undecodable image). Empty = no icon.",
    "ui.unsupported_media_text": "Caption drawn with that icon. {kind} becomes "
                                 "the media kind (image, video, audio, "
                                 "document, unknown). Empty = no caption; "
                                 "leaving both empty draws nothing.",
    "log.level": "Overrides the level from the log config file. "
                 "Empty leaves that file in charge.",
    "log.config": "Log configuration file to load (logging.config format).",
    "path.config": "Folder holding the configuration files.",
    "path.preference": "User-owned resources that survive a reinstall "
                       "(themes and the like).",
    "path.data": "Folder holding user data such as the database.",
    "path.cache": "Folder holding derived files that can be rebuilt.",
    "path.state": "Folder holding per-run state (window geometry and so on).",
    "path.log": "Folder holding the log files.",
    "path.runtime": "Folder holding the single-instance lock and the IPC socket.",
    "path.temp": "Folder for throwaway files.",
    "path.theme": "Where user themes live: <this folder>/<theme name>/.",
    "path.icons": "Icon directory of the active theme.",
    "files.log": "File name of the log config, inside the config directory.",
    "files.db": "File name of the database, inside the data directory.",
    "files.cache_db": "File name of the cache database, inside the cache "
                      "directory. It can be deleted at any time: it only "
                      "holds import candidates.",
    "files.main_window_qss": "Stylesheet file name inside a theme directory.",
    "files.unsupported_media_icon": "File name of the no-preview placeholder "
                                    "icon, inside a theme's icons directory.",
    "ipc.enabled": "Bind the local endpoint the command line talks over. "
                   "The CLI needs it.",
    "cli.enabled": "Let the command line drive this instance.",
    "db.must_exist": "Refuse to start when the database file is missing "
                     "instead of creating it.",
    "thumbnail.quality": "Quality used when encoding a thumbnail (1-100).",
    "thumbnail.image_format": "Image format of thumbnails. Kept for "
                              "compatibility: PNG is written.",
    "thumbnail.batch_size": "How many thumbnails one batch writes.",
    "import.batch_size": "How many items one import batch takes in.",
}


def key_rank(section: str, key: str) -> int:
    """``(段, 键)`` → 段内的名次；没登记 → 已登记条数之后（照名字排）。

    "没登记"用一个统一的名次（``len(表)``）而不是很大的常数：已登记的那些永远
    在前，未登记的彼此之间才按名字比 —— 这正是 ``sort_key`` 需要的。
    """
    order = _KEY_RANK.get(section)
    if not order:
        return 0
    return order.get(key, len(order))


def format_value(value: Any) -> str:
    """配置值 → 单行展示文本。

    ``None`` → ``null``；空串 → ``""``（引号本身是内容，区别于"没有值"）；
    ``bool`` → ``true`` / ``false``；容器按 JSON 的写法展开（元素里的字符串
    带引号，于是 ``["F11"]`` 与 ``[F11]`` 不会看混）；其余 ``str()``，
    多行压成一行。
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set, frozenset)):
        return "[" + ", ".join(_format_item(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(
            f"{_format_item(key)}: {_format_item(item)}"
            for key, item in value.items()
        ) + "}"
    return _one_line(str(value)) or '""'


def _format_item(value: Any) -> str:
    """容器里的一个元素：字符串带引号，其余同 :func:`format_value`。"""
    if isinstance(value, str):
        return '"' + _one_line(value) + '"'
    return format_value(value)


def _one_line(text: str) -> str:
    """多行文本压成一行（折叠连续空白，去掉首尾）。"""
    return " ".join(text.split())


@dataclass(frozen=True, slots=True)
class SettingEntry:
    """一行配置的只读快照（视图 / 表单唯一吃的数据）。

    :name: 用户可见的点号名（``ui.theme``）；
    :section: 所属段（``ui``）；没有段时为空串；
    :key: 段内的键（``theme``）；
    :value: **已解析**的当前值（插值 + 类型转换之后）；
    :raw: **原文**：文件里这一行写的那段文本（未插值、未转换；文件里没有这一行时
        是声明的默认值）。路径格编辑的是它，不是 ``value``；
    :default: 声明的默认值；``has_default`` 为假时无意义；
    :type_name: 声明的类型名（``str`` / ``bool`` / ``Path`` …），**给用户看的**；
    :annotation: 声明本身（类型对象 / ``typing`` 构造 / 名字字符串）——
        :mod:`albuswall.ui.setting.kinds` 靠它决定"用哪个组件、能不能改"，
        ``type_name`` 只是它的展示形态（``str(annotation)`` 的化名）；
    :file: 值所属的文件键（``config.ini``）；
    :loaded: 文件里真有这一行；``False`` = 当前值是声明默认值；
    :dirty: 内存里有改动还没写回文件；
    :deleted: 这一行被**设为了默认值**（``deleted`` 来自 ``Setting`` 的同名字段）：
        意思是"文件里不该有它"，写回时那一行会被删掉 —— 界面据此在右侧注解里标
        ``default``，这也是它与「重设」（把默认值写成当前值、行仍是一行普通配置）
        唯一的区别。
    :choices: 声明的**候选值**，已是一组**文本**（``str(候选)``），因为下拉框 /
        勾选框的候选就是文本，写回去时再由配置器按注解转换。空元组 = 没有可用
        候选（没人声明，或声明了但动态来源此刻一个也没给）—— 两种都是"不拦输入"，
        于是这一格照常按注解的类型给文本框，而不是给一个空下拉。**候选不是校验**：
        值不在候选里时由 :meth:`~albuswall.ui.setting.rows.SettingForm.plan_of`
        决定降级成只读，那是"值 ⇄ 候选对不上"的展示策略，不是拒绝写回。

    .. note::

       :attr:`label` / :attr:`description` / :attr:`tooltip` 三个属性是**派生**的
       （查 :data:`SETTING_LABELS` / :data:`SETTING_DESCRIPTIONS` + 纯 key 译文
       表），不是字段：它们跟着语言走，重建一次就换一套文案，而 :attr:`name` 才是
       身份。将来"说明"挪进配置声明（``field(description=...)``）时，改的也只是
       这三个属性的取值来源，视图侧一个字都不用动。
    """

    name: str
    section: str
    key: str
    value: Any = None
    raw: Any = None
    default: Any = None
    has_default: bool = False
    type_name: str = ""
    file: str = ""
    loaded: bool = False
    dirty: bool = False
    deleted: bool = False
    annotation: Any = None
    choices: tuple[str, ...] = ()

    # -- 派生文本 -------------------------------------------------------
    @property
    def label(self) -> str:
        """名字槽显示什么：表里的名字 → 段内键名 → 点号全名。

        三级回退保证**永远有字**：插件新加的设置项还没登记名字时看到的是它的
        键（``log.level`` 那行的名字槽是 ``level``，段标题已经说明"这是日志"），
        连键都没有时退回全名。译文优先问 ``keys.ini`` 的 ``setting.<点号名>``，
        没有就显示英文源文。
        """
        source = SETTING_LABELS.get(self.name, "")
        if not source:
            return self.key or self.name
        return translate_key(f"setting.{self.name}", source)

    @property
    def description(self) -> str:
        """这一行是干什么的一句话（没有登记 → 空串）。

        表单里没有第二行（行高是按一条文字定的），所以它只出现在悬停提示里
        （见 :attr:`tooltip`）与**搜索面**（见 :attr:`haystack`）—— 用户记得住
        "那个跟缩略图质量有关的"就能搜出来，哪怕键名叫 ``quality``。
        """
        source = SETTING_DESCRIPTIONS.get(self.name, "")
        if not source:
            return ""
        return translate_key(f"setting.{self.name}.desc", source)

    @property
    def tooltip(self) -> str:
        """悬停提示：``点号全名`` + 说明 + ``类型 · 文件``。

        名字槽只显示段内键名（段的归属由标题说了），所以"这一点号下到底是哪一条"
        必须还能看到 —— 全名放第一行，紧跟着是那句说明，最后一行是它落在哪个文件、
        是什么类型（与右侧注解同一套写法）。
        """
        lines = [self.name]
        if self.description:
            lines.append(self.description)
        meta = " · ".join(
            part for part in (self.type_name, self.file) if part)
        if meta:
            lines.append(meta)
        return "\n".join(lines)

    @property
    def value_text(self) -> str:
        """当前值的一行文本。"""
        return format_value(self.value)

    @property
    def raw_text(self) -> str:
        """原文的**可直接编辑**文本（``None`` → 空串；非 ``str`` 用 ``str()``）。

        与 :attr:`value_text` 的差别就是"没加工"：``${path:cache}/thumbs`` 还是
        那个模板，``log_config.ini`` 还是那个相对名，路径格里改的就是这段。
        """
        if self.raw is None:
            return ""
        return self.raw if isinstance(self.raw, str) else str(self.raw)

    @property
    def default_text(self) -> str:
        """默认值的一行文本（没有声明默认值 → 空串）。"""
        return format_value(self.default) if self.has_default else ""

    @property
    def haystack(self) -> str:
        """搜索用的匹配面（名字 / 显示名 / 说明 / 值 / 类型，已 casefold）。

        显示名与说明一起进这里，于是"缩略图质量"能搜到 ``thumbnail.quality``，
        哪怕它的键名是 ``quality``、段标题只写了 ``Thumbnails`` —— 搜索是这一页
        唯一的跨段入口，能少记一个英文缩写就少记一个。
        """
        return " ".join(
            part for part in (
                self.name, self.label, self.description,
                self.section, self.type_name,
                self.value_text, self.default_text,
            ) if part
        ).casefold()


def section_title(section: str) -> str:
    """段 → 展示标题；不认识的段直接用段名。"""
    if not section:
        return ""
    return SECTION_TITLES.get(section, section)


def is_internal(section: str) -> bool:
    """该段是否属于「不参与设置操作」的内部段。"""
    return section in INTERNAL_SECTIONS


def sort_key(entry: SettingEntry) -> tuple[int, str, str, int, str]:
    """段的展示顺序 → 段名 → 所属文件 → **段内名次** → 键名（稳定、可预期）。

    文件排在键前面：同一个段可能被拆到几份文件里（``[ui]`` 一半在
    ``config.ini``、一半在 ``ui.ini``），先按文件收拢才能让 :func:`group_entries`
    把"一份文件一段"排在相邻的位置 —— 否则两份文件的同段行会按 key 交错，一个
    段标题下面混着两种归属。

    文件按名字排序（不按注册顺序）：分组结果是纯函数，不该依赖门面的登记次序。

    键的名次来自 :data:`KEY_ORDER`（人工排序，见 :func:`key_rank`）：登记过的键
    按表里的先后，没登记的照名字排在它们后面。所以"改它之前先看哪一条"由这张
    表说了算，而新加的键不需要谁来登记一次就能落到该在的位置。
    """
    return (
        _ORDER_INDEX.get(entry.section, len(SECTION_ORDER)),
        entry.section,
        entry.file,
        key_rank(entry.section, entry.key),
        entry.key,
    )


def filter_entries(
        entries: Iterable[SettingEntry],
        query: str = "",
) -> list[SettingEntry]:
    """按关键字筛行 + 排序：空白分隔的每个词都要命中（不区分大小写）。

    空查询 → 只排序，所以"搜索"和"无搜索"是同一条代码路径。

    这里**不**管 :data:`INTERNAL_SECTIONS`：那是"哪些行该进表单"的策略，
    由 presenter 在交给视图之前用 :func:`is_internal` 挡掉 —— 一个策略只有
    一处调用点，模型的计数（``total_count``）也因此与用户看到的行数一致。
    """
    tokens = [token.casefold() for token in str(query).split() if token]
    found = list(entries)
    if tokens:
        found = [
            entry for entry in found
            if all(token in entry.haystack for token in tokens)
        ]
    return sorted(found, key=sort_key)


def group_entries(
        entries: Sequence[SettingEntry],
) -> list[tuple[str, str, list[SettingEntry]]]:
    """按 ``(段, 所属文件)`` 分组（保持 :func:`filter_entries` 给出的顺序）。

    分组键带上文件，是因为**段名只说明"同一段"，说明不了"同一份文件"**：一份
    配置拆成多份文件之后，``[ui]`` 可以一半在 ``config.ini``、一半在 ``ui.ini``。
    只按段分组的话两种归属会挤进同一个段标题下面（按 key 交错），用户看到的是
    "一个 Interface 里混着两份文件的行"，而标题一个字都没提这件事。

    所以一个 ``(段, 文件)`` 一组：段标题会**重复出现**，调用方（
    :mod:`albuswall.ui.setting.model`）据此在标题上补文件名
    （``Interface · ui.ini``），读者一眼就知道这是同一段的另一份文件，而不是
    同一段被画了两遍。

    相邻才能合并，所以顺序由 :func:`sort_key` 保证（文件排在键前面）：本函数只
    负责"连续相同的键合成一组"，不自己排序。

    Returns:
        ``[(段名, 文件名, 该组的行), …]``；``文件名`` 是
        :attr:`SettingEntry.file` 的原样文本（没有段的行也在其中，空串照旧）。
    """
    groups: list[tuple[str, str, list[SettingEntry]]] = []
    for entry in entries:
        if groups and (groups[-1][0], groups[-1][1]) == (entry.section, entry.file):
            groups[-1][2].append(entry)
        else:
            groups.append((entry.section, entry.file, [entry]))
    return groups


def section_files(entries: Iterable[SettingEntry]) -> dict[str, tuple[str, ...]]:
    """段 → 该段出现过的文件（按首次出现的顺序去重）。

    回答的是"这个段被拆到了几份文件"。只有一份时分组标题保持原样；多于一份时
    每一条段标题都要带上文件名 —— 否则同名的两条标题看起来像把同一段画了两次，
    正是拆分之后最容易读错的地方。

    只看传进来的行（视图只传当前可见的行）：搜索把一个文件的行筛光之后，屏幕上
    就只剩一份文件了，这时加不加文件名都不影响判断，也就不加。
    """
    found: dict[str, list[str]] = {}
    for entry in entries:
        files = found.setdefault(entry.section, [])
        if entry.file not in files:
            files.append(entry.file)
    return {section: tuple(files) for section, files in found.items()}

