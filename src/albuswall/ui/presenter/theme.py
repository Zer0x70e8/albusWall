#
"""窗口主题：``[ui]`` 的声明 + QSS / 图标路径的**配置组合**。

只描述「主题是什么、文件从哪儿来」，**不碰 Qt** —— 应用样式表是
:class:`~albuswall.ui.presenter.main.MainPresenter` 的事，这样本模块在无
Qt 的单元测试里也能直接用。

路径全部来自配置器的 ``${...}`` 插值
====================================

本模块**不**自己拼文件名 / 目录名，而是读 ``[ui]`` 里组合好的键；随包模板是
同一份默认值的文档 —— ``[path]`` / ``[files]`` 在 ``conf.ini``，``[ui]`` 在
``ui.ini``（界面偏好单独一份文件）::

    # conf.ini
    [path]
    theme = ${path:preference}/theme             # 用户主题根目录
    icons = ${path:theme}/${ui:theme}/icons      # 当前主题的图标目录

    [files]
    main_window_qss = main_window.qss
    album_button    = album_button.svg           # + 其余图标文件名

    # ui.ini
    [ui]
    theme        = default
    style_sheet  = ${path:theme}/${ui:theme}/${files:main_window_qss}
    album_button = ${path:icons}/${files:album_button}
    …

``[path] icons`` 在主配置里却要展开 ``[ui] theme``，而 ``${name}`` 跨不了文件：
主配置因此留一条 ``[ui] theme`` 的**镜像行**，由 :func:`mirror_ui_theme` 在启动
与切主题时从偏好文件抄过去（内存里，不落盘）。

于是「切主题」只写一个键：``[ui] theme``。``${ui:theme}`` 的展开缓存会随之
失效（:mod:`albuswall.configue.resolver` 记录 ``${...}`` 依赖），所有派生路径
自动指向新主题，UI 侧不需要任何重新拼路径的逻辑。

解析顺序（优先级从高到低）
==========================

1. ``[ui] style_sheet`` —— 展开后的绝对路径；文件存在就直接用（``source
   = "config"``）。它默认指向用户主题目录，用户想覆盖内置主题时把文件放到
   ``${path:theme}/<name>/`` 下即可，不必改配置；
2. 随包主题 ``resources/themes/<name>/``（``source = "bundled"``）；
3. 随包 ``default`` 主题 —— 请求的名字不存在时回退（**记 WARNING**，
   回退不静默）；
4. 空样式表 —— 连内置主题都读不到（打包事故 / 资源缺失）时仍然启动，
   只是窗口不套皮。

图标同理，三级：``[ui] <icon key>`` 组合出的文件（用户主题目录，存在才算）→
当前主题的 ``icons/`` 目录（``[path] icons`` / ``<themes root>/<name>/icons/``）→
随包 ``default`` 主题的 ``icons/``（用户主题只换了几张图时其余图标仍有默认外观）。
三处都没有时 :meth:`Theme.icon` 返回 ``None``，调用方回退到纯文字。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from albuswall.common.constants.ui import (
    DEFAULT_THEME,
    ICON_DIR_NAME,
    ICON_KEYS,
    ICON_SUFFIX,
    THEME_QSS_NAME,
)
from albuswall.configue import (
    DefaultNamespace,
    Namespace,
    clear_dirty,
    configclass,
    field as config_field,
    get_value,
    set_value,
)
from albuswall.configue.bootstrap import UI_FILE, UI_MIRROR_FILE, UI_MIRROR_ITEMS
from albuswall.configue.exceptions import ConfigueError as ConfigError

__all__ = [
    "DEFAULT_THEME",
    "ICON_DIR_NAME",
    "ICON_KEYS",
    "PLACEHOLDER_ICON_KEY",
    "PLACEHOLDER_TEXT_EXPR",
    "THEME_QSS_NAME",
    "Theme",
    "ThemeConfig",
    "ThemeLayout",
    "available_themes",
    "configured_style_sheet",
    "configured_theme",
    "configured_theme_qss",
    "mirror_ui_theme",
    "resolve_theme",
    "theme_choices",
    "themes_root",
    "user_themes",
]

logger = logging.getLogger(__package__)

# ⚠️ 两个 ``field`` 同名：``dataclasses.field``（给 ThemeLayout / Theme 的
# default_factory）和 :func:`albuswall.configue.field`（给 ``@configclass`` 的
# 声明式字段）。配置库那个在上面 import 成 ``config_field`` —— 别改回来：
# 一旦它盖住 dataclasses 的 ``field``，本模块的 dataclass 默认值会变成一个
# ``FieldSpec`` 对象，只在"配置不可用、走声明式兜底"的路径上才会炸。

#: QSS 的来源标记。
ThemeSource = Literal["config", "bundled", "empty"]

#: ``[ui]`` 里与主题相关的默认组合式。
#:
#: 与随包 ``conf.ini`` **逐字一致**：用户配置文件没写这几个键时，声明期的
#: 默认值就是这一份，展开后与文件里写的组合式完全等价。
STYLE_SHEET_EXPR = "${path:theme}/${ui:theme}/${files:main_window_qss}"
ICON_EXPR = "${path:icons}/${files:%s}"

#: "没有预览"占位的文案模板（``[ui] unsupported_media_text`` 的默认值）。
#:
#: ``{kind}`` 会被替换成资产大类（``image`` / ``video`` / ``audio`` /
#: ``document`` / ``unknown``）。留空 = 不画文案（只剩图标）；模板写坏了
#: （未知的大括号占位）也退回 ``{kind}``，不会把报错甩到绘制路径上。
PLACEHOLDER_TEXT_EXPR = "{kind}"

#: 占位图标的逻辑名（``[files]`` / ``[ui]`` / :data:`ICON_KEYS` 三处同名）。
PLACEHOLDER_ICON_KEY = "unsupported_media_icon"


def user_themes(layout: ThemeLayout | None = None) -> tuple[str, ...]:
    """**用户**主题目录里的主题名（``${path:theme}/<name>/<入口样式表>``）。

    判据与 :func:`_available_themes` 一致（目录里有 ``[files] main_window_qss``
    那个文件才算一个主题），只是根目录换成 ``[path] theme``。目录不存在 / 没权限
    → 空元组：用户一个主题都没做就是常态，不是错误。
    """
    layout = _layout() if layout is None else layout
    root = layout.theme_root
    if root is None:
        return ()
    try:
        entries = sorted(root.iterdir())
    except OSError as exc:                    # 目录没了 / 读不了
        logger.debug("theme: user theme dir unavailable (%s)", exc)
        return ()
    return tuple(
        entry.name for entry in entries
        if (entry / layout.qss_name).is_file()
    )


def theme_choices(layout: ThemeLayout | None = None) -> tuple[str, ...]:
    """``[ui] theme`` 的候选：**随包主题 + 用户主题**，随包在前。

    这是 :class:`ThemeConfig` 的 ``config_field(choices=...)`` 用的**提供者** —— 每次问
    每次算，所以用户把一套主题扔进 ``${path:theme}/<name>/`` 之后，设置页下一次
    刷新就能选到它（与 :mod:`albuswall.configue.choices` 同一条约定：候选是提示，
    不是校验）。

    顺序有意义：随包主题（:func:`available_themes`）先，用户主题后，各自按名字
    排序；同一名字只出现一次（用户覆盖同名的随包主题时仍是那个名字）。

    ``layout`` 只是给测试 / 调试用的：不传就按 ``[ui]`` / ``[path]`` / ``[files]``
    现读（提供者形态必须是零参，声明处就是这么用的）。
    """
    layout = _layout() if layout is None else layout
    names: dict[str, None] = {}
    for name in _available_themes(layout):
        names.setdefault(name, None)
    for name in user_themes(layout):
        names.setdefault(name, None)
    names.setdefault(DEFAULT_THEME, None)     # 随包默认主题：兜底也得能选回来
    return tuple(names)


# noinspection bad-assignment
@configclass(UI_FILE, ("ui",))
class ThemeConfig:
    """``[ui]`` 段里与主题相关的键（住在偏好文件 ``ui.ini``）。

    ``albuswall.ui`` 在插件 setup 阶段（``setup_config`` + ``load()`` 之后）才被
    import，``configclass`` 对已构造的 ``Configue`` 会在装饰当下立即注入类型与
    默认值（``inject_raw(overwrite=False)``），所以这里可以直接写默认值；
    文件里写了的值照样赢。

    ``theme`` 与 :class:`albuswall.configue.bootstrap.UiSelection` 是同一个节点的
    两份声明（类型与默认值必须一致）：后者保证 ``load()`` 期间
    ``${ui:theme}`` 就能展开，前者跟着 UI 的其余键一起声明。两份都落在
    :data:`albuswall.configue.bootstrap.UI_FILE` 上 —— 主配置里那一条同名行是
    插值镜像（:data:`~albuswall.configue.bootstrap.UI_MIRROR_ITEMS`），值由
    :func:`mirror_ui_theme` 从本文件抄过去。

    其余字段都是**组合式**而不是路径字面量：``${...}`` 由配置器在读取时展开，
    因此改 ``[path]`` / ``[files]`` / ``[ui] theme`` 任意一处，这里的结果都会跟着
    变（含运行期 ``MainPresenter.set_theme`` 的回写）。

    ``theme`` 声明了**候选**（:func:`theme_choices`：随包主题 + 用户主题目录），
    所以设置页能直接挑，而不用背主题名。候选是**动态**的（用户往
    ``${path:theme}/<name>/`` 里放一套主题，下次读就有它），且只是提示 ——
    配置器照样读得进、写得回不在候选里的名字（那样 ``resolve_theme`` 会回退到
    ``default`` 并记一条 warning）。
    """

    theme: str = config_field(default=DEFAULT_THEME, choices=theme_choices)
    style_sheet: str = STYLE_SHEET_EXPR
    app_icon: str = ICON_EXPR % "app_icon"
    album_button: str = ICON_EXPR % "album_button"
    search_button: str = ICON_EXPR % "search_button"
    more_button: str = ICON_EXPR % "more_button"
    favorite_icon: str = ICON_EXPR % "favorite_icon"
    # 相册页底栏的库视图图标（回收站 / 未挂载 / 被隐藏）：单行列表的行首图标。
    library_deleted: str = ICON_EXPR % "library_deleted"
    library_offline: str = ICON_EXPR % "library_offline"
    library_hidden: str = ICON_EXPR % "library_hidden"
    # 无预览占位（视频 / 音频 / 文档 / 解不开的图片格式）：图标 + 文案模板。
    #
    # 这里只是**外观**；"能不能预览"由格式决定
    # （:mod:`albuswall.service.media`），不可配置 —— 把两条都留空表示
    # "什么都别画"，不是"让它去试试能不能预览"。
    unsupported_media_icon: str = ICON_EXPR % PLACEHOLDER_ICON_KEY
    unsupported_media_text: str = PLACEHOLDER_TEXT_EXPR


def mirror_ui_theme(
        namespace: Namespace | object | None = None,
        *,
        theme: str | object | None = None,
) -> str:
    """把 ``[ui] theme`` 抄进主配置文件那条**镜像行**（只为插值，不落盘）。

    为什么需要这一步：``[path] icons`` 住在主配置里，值是
    ``${path:theme}/${ui:theme}/icons``；而 ``${name}`` 只能看到"值所在文件 +
    main_file"，跨不了文件。``[ui] theme`` 搬进偏好文件之后，主配置里那条同名行
    就必须由界面层补上值 —— 它只服务插值，永远不写回磁盘
    （:func:`clear_dirty` 当场把脏标记摘掉，见
    :data:`albuswall.configue.bootstrap.UI_MIRROR_ITEMS`）。

    调用时机只有两处，都是"主题名变了"：界面 boot（读完偏好之后、套主题之前）
    与 ``MainPresenter`` 的运行期分发里。

    Args:
        namespace: 配置器门面 / 命名空间；``None`` → 进程级的
            :data:`~albuswall.configue.registry.DefaultNamespace`。
        theme: 要镜像的主题名；``None`` → 从 ``[ui]`` 读当前值。

    Returns:
        镜像进去的主题名（读不到时是空串，此时**不动**镜像行）。
    """
    ns = DefaultNamespace if namespace is None else namespace
    text = str(theme).strip() if theme is not None else ""
    if not text:
        try:
            text = str(get_value(ns, UI_FILE, ("ui", "theme")) or "").strip()
        except Exception as exc:              # noqa: BLE001 - 读不到就是没有主题
            logger.debug("theme: cannot read [ui] theme for the mirror (%s)", exc)
            return ""
    if not text:
        return ""
    try:
        for path in UI_MIRROR_ITEMS:
            set_value(ns, UI_MIRROR_FILE, path, text)
            # 镜像不是用户改动：值只活在内存里，落盘一次都不该发生。
            clear_dirty(ns, UI_MIRROR_FILE, paths=[path])
    except Exception as exc:                  # noqa: BLE001 - 镜像失败只是插值退默认
        logger.warning("theme: cannot mirror [ui] theme into %s (%s)",
                       UI_MIRROR_FILE, exc)
        return ""
    logger.debug("theme: mirrored %r into %s [ui] theme", text, UI_MIRROR_FILE)
    return text


@dataclass(frozen=True)
class ThemeLayout:
    """一次读出的「主题布局」：``[ui]`` + ``[path]`` + ``[files]`` 的合并视图。

    配置系统不可用（单测单独 import UI / 没构造 ``Configue``）时，所有字段退回
    公共常量（:mod:`albuswall.common.constants.ui`），调用方无需判断。

    Attributes:
        theme: ``[ui] theme``：生效主题名。
        style_sheet: ``[ui] style_sheet`` 展开后的用户主题 QSS 路径；空白 /
            缺值 / 未展开的模板为 ``None``。
        icons: ``[ui] <icon key>`` 展开后的候选路径（**未校验存在性**）。
        theme_root: ``[path] theme``：用户主题根目录（``<root>/<name>/…``）。
        icons_dir: ``[path] icons``：**配置里那个主题**的图标目录
            （默认 ``<theme root>/<name>/icons``，含 ``${ui:theme}``）。
        qss_name: ``[files] main_window_qss``：随包主题里的入口样式表文件名。
    """

    theme: str = DEFAULT_THEME
    style_sheet: Path | None = None
    icons: Mapping[str, Path] = field(default_factory=dict)
    theme_root: Path | None = None
    icons_dir: Path | None = None
    qss_name: str = THEME_QSS_NAME

    def user_qss(self, name: str) -> Path | None:
        """用户主题目录里 ``name`` 的入口样式表（目录未知时 ``None``）。"""
        if self.theme_root is None or not name:
            return None
        return self.theme_root / name / self.qss_name

    def user_icons(self, name: str) -> Path | None:
        """用户主题目录里 ``name`` 的图标目录（与 :meth:`user_qss` 同一布局）。"""
        root = self.user_qss(name)
        return None if root is None else root.parent / ICON_DIR_NAME


@dataclass(frozen=True)
class Theme:
    """一份已解析的主题。

    ``name`` 是**实际生效**的主题名（可能因为回退而不同于请求的名字）；
    ``source`` 说明 QSS 从哪儿来：

    * ``"config"`` —— ``[ui] style_sheet``（用户主题目录）里的文件；
    * ``"bundled"`` —— ``resources/themes/<name>/`` 里的内置样式表；
    * ``"empty"`` —— 没找到任何样式表，``style_sheet`` 为空串。

    ``icons`` 是 ``[ui]`` 组合出来且**确实存在**的图标文件（逻辑名 → 路径）；
    ``icons_dir`` / ``fallback_icons_dir`` 是目录级兜底：前者是用户主题（或随包
    主题）的 ``icons/``，后者是随包主题的 ``icons/``——用户主题只放了两三个图标
    时，其余图标仍落到随包主题上，而不是整片按钮退回文字。三处都没有时
    :meth:`icon` 返回 ``None``，调用方回退文字。
    """

    name: str
    source: ThemeSource
    qss_path: Path | None = None
    style_sheet: str = ""
    icons: Mapping[str, Path] = field(default_factory=dict)
    icons_dir: Path | None = None
    fallback_icons_dir: Path | None = None

    @property
    def is_empty(self) -> bool:
        """是否没有可用样式表（空串 / 纯空白都算空）。"""
        return not self.style_sheet.strip()

    @property
    def root(self) -> Path | None:
        """主题目录（入口样式表所在目录）；没有样式表文件时为 ``None``。"""
        return None if self.qss_path is None else self.qss_path.parent

    def icon(self, name: str) -> Path | None:
        """取主题图标路径。

        先查 ``[ui]`` 里为该逻辑名组合出的文件（用户主题目录 / 配置显式指定的
        路径），再在 ``icons_dir`` / ``fallback_icons_dir`` 里按名字找：

        :param name: 图标逻辑名，即 ``[ui]`` / ``[files]`` 的键名
            （``"album_button"``），也接受带扩展名的文件名
            （``"album_button.svg"``）。
        :return: 存在的图标文件路径；没有这张图时返回 ``None``，调用方据此回退
            到纯文字按钮。
        """
        configured = self.icons.get(name)
        if configured is not None:
            return configured
        if not name:
            return None
        candidates = (
            (name,) if Path(name).suffix
            else (f"{name}{ICON_SUFFIX}", name)
        )
        for directory in (self.icons_dir, self.fallback_icons_dir):
            if directory is None:
                continue
            for candidate in candidates:
                path = directory / candidate
                if path.is_file():
                    return path
        return None


# ===========================================================================
# 配置读取（``${...}`` 在这里展开）
# ===========================================================================

def _to_path(raw: object) -> Path | None:
    """配置值 → ``Path``；空白 / 含未展开 ``${...}`` 的值视为「没配置」。

    ``${...}`` 残留意味着配置骨架缺了 ``[path]`` / ``[files]`` 的某个节点
    （例如只 register 了 ``ThemeConfig`` 却没有 ``setup_config``）：这时把它当
    路径用只会得到一个永远不存在的文件名，不如直接当作未配置。
    """
    text = str(raw or "").strip()
    if not text or "${" in text:
        return None
    return Path(text).expanduser()


def _layout() -> ThemeLayout:
    """读 ``[ui]`` / ``[path]`` / ``[files]``；配置不可用时返回常量兜底。

    只兜 ``ConfigError`` / ``AttributeError``（``ConfigMissingError`` 同时是
    两者）与插值时缺节点抛的 ``KeyError``；编程错误照常往上抛。
    """
    try:
        config = ThemeConfig()
        theme = str(config.theme or "").strip() or DEFAULT_THEME
        style_sheet = _to_path(config.style_sheet)
        icons = {}
        for key in ICON_KEYS:
            path = _to_path(getattr(config, key, ""))
            if path is not None:
                icons[key] = path
    except (ConfigError, AttributeError, KeyError) as exc:
        logger.debug(
            "theme: config unavailable (%s: %s); using declared defaults",
            type(exc).__name__, exc,
        )
        return ThemeLayout()

    qss_name = THEME_QSS_NAME
    theme_root: Path | None = None
    icons_dir: Path | None = None
    try:
        from albuswall.configue.bootstrap import Files, Paths

        theme_root = _to_path(Paths().theme)
        icons_dir = _to_path(Paths().icons)
        qss_name = str(Files().main_window_qss or "").strip() or THEME_QSS_NAME
    except (ConfigError, AttributeError, KeyError) as exc:
        logger.debug(
            "theme: [path]/[files] unavailable (%s: %s); "
            "bundled lookup uses the declared layout",
            type(exc).__name__, exc,
        )

    return ThemeLayout(
        theme=theme,
        style_sheet=style_sheet,
        icons=icons,
        theme_root=theme_root,
        icons_dir=icons_dir,
        qss_name=qss_name,
    )


def configured_theme() -> str:
    """``[ui] theme``（空白 / 缺值 → :data:`DEFAULT_THEME`）。"""
    return _layout().theme


def configured_style_sheet() -> str:
    """``[ui] style_sheet``（展开后的字符串；缺值 → 空串）。"""
    path = _layout().style_sheet
    return "" if path is None else str(path)


def configured_theme_qss(name: str | None = None) -> Path | None:
    """用户主题目录里 ``name``（默认取 ``[ui] theme``）的入口样式表路径。

    只是**推算**：文件不一定存在。给设置页 / 调试用。
    """
    layout = _layout()
    return layout.user_qss(layout.theme if name is None else name)


# ===========================================================================
# 内置主题目录
# ===========================================================================

def themes_root() -> Path | None:
    """内置主题根目录 ``resources/themes/``；资源缺失时返回 ``None``。"""
    try:
        from albuswall import resources

        root = resources.theme.parent
    except (FileNotFoundError, KeyError, ValueError) as exc:
        logger.debug("theme: bundled theme dir unavailable (%s)", exc)
        return None
    return root if root.is_dir() else None


def _available_themes(layout: ThemeLayout) -> tuple[str, ...]:
    """内置主题名（有入口样式表的目录），按名字排序。"""
    root = themes_root()
    if root is None:
        return ()
    return tuple(sorted(
        entry.name
        for entry in root.iterdir()
        if (entry / layout.qss_name).is_file()
    ))


def available_themes() -> tuple[str, ...]:
    """内置主题名（``[files] main_window_qss`` 命中的目录），按名字排序。

    只是"随包里有哪些"：设置页的候选是 :func:`theme_choices`（这一份 +
    :func:`user_themes`），因为用户主题同样可选。
    """
    return _available_themes(_layout())


# ===========================================================================
# 解析
# ===========================================================================

def resolve_theme(name: str | None = None) -> Theme:
    """解析主题：``name`` 为空时按 ``[ui]`` 配置。

    Args:
        name: 显式主题名；显式给名字时按**同一套目录布局**推算用户主题路径
            （``${path:theme}/<name>/${files:main_window_qss}``），不再看
            ``[ui] style_sheet`` —— 那里存的是配置里那个主题的组合式。
            ``None`` / 空白 → 用 ``[ui] style_sheet``，再回退随包主题。

    Returns:
        解析结果。``Theme.name`` 是实际生效的名字：请求了不存在的主题时，
        这里回退到 ``default`` 并记 WARNING，调用方据此决定要不要回写配置。
    """
    layout = _layout()
    explicit = name is not None and str(name).strip() != ""
    requested = str(name).strip() if explicit else layout.theme

    configured = None if explicit else layout.style_sheet
    candidate = configured if configured is not None else layout.user_qss(requested)
    theme = _read_qss(requested, candidate, "config") if candidate is not None else None
    if theme is not None:
        return _with_icons(theme, layout)

    if configured is not None:
        # 用户主题目录默认是空的（随包主题才是常态），所以只有「用户把
        # style_sheet 指到了别处」才值得 WARNING；组合式本身没命中只记 DEBUG。
        expected = layout.user_qss(requested)
        if expected is None or configured != expected:
            logger.warning(
                "theme: [ui] style_sheet %s is not readable; "
                "falling back to theme %r", configured, requested)
        else:
            logger.debug(
                "theme: user theme %r not present (%s); using the bundled one",
                requested, configured)

    theme = _bundled(requested, layout)
    if theme is not None:
        return _with_icons(theme, layout)

    if requested != DEFAULT_THEME:
        logger.warning(
            "theme: %r has no bundled %s (available: %s); "
            "falling back to %r",
            requested, layout.qss_name,
            ", ".join(_available_themes(layout)) or "none", DEFAULT_THEME,
        )
        theme = _bundled(DEFAULT_THEME, layout)
        if theme is not None:
            return _with_icons(theme, layout)

    logger.warning(
        "theme: no stylesheet found for %r; window stays unstyled", requested)
    return Theme(name=requested, source="empty")


def _bundled(name: str, layout: ThemeLayout) -> Theme | None:
    root = themes_root()
    if root is None:
        return None
    return _read_qss(name, root / name / layout.qss_name, "bundled")


def _with_icons(theme: Theme, layout: ThemeLayout) -> Theme:
    """把 ``[ui]`` 组合出的图标 + 目录兜底装到已解析的主题上。"""
    icons = _configured_icons(theme, layout)
    primary = _icons_dir(theme.name, layout)
    bundled = _bundled_icons_dir(theme.name)
    if primary is None:
        primary = bundled
    fallback = bundled if primary is not None and primary != bundled else None
    if not icons and primary is None:
        return theme
    return replace(
        theme, icons=icons, icons_dir=primary, fallback_icons_dir=fallback,
    )


def _configured_icons(theme: Theme, layout: ThemeLayout) -> dict[str, Path]:
    """``[ui]`` 里为该主题组合出且确实存在的图标文件。

    组合式里带着 ``${ui:theme}``，所以只有「生效主题名 == 配置里的主题名」时
    这些路径才属于它；显式解析成别的主题时只走目录兜底。
    """
    if not layout.icons or theme.name != layout.theme:
        return {}
    return {
        key: path for key, path in layout.icons.items() if path.is_file()
    }


def _icons_dir(name: str, layout: ThemeLayout) -> Path | None:
    """**用户主题**的图标目录（不存在则 ``None``）。

    两个候选都按「同一主题名」取：``[path] icons`` 是配置里那个主题的目录（带
    ``${ui:theme}``，所以只有名字对得上时才可用），``user_icons`` 是按布局推算
    的同名目录（显式解析成别的主题时也只有它可能命中）。
    """
    candidates = [
        layout.icons_dir if name == layout.theme else None,
        layout.user_icons(name),
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_dir():
            return candidate
    return None


def _bundled_icons_dir(name: str) -> Path | None:
    """随包主题的图标目录 ``resources/themes/<name>/icons/``。

    同名主题不存在时退到随包 ``default``：用户自建的主题通常只换样式表和一两
    张图，其余图标仍该有默认外观（与 QSS 的「未知主题回退 default」同一策略）。
    """
    root = themes_root()
    if root is None or not name:
        return None
    for candidate in (name, DEFAULT_THEME):
        directory = root / candidate / ICON_DIR_NAME
        if directory.is_dir():
            return directory
    return None


def _read_qss(name: str, path: Path, source: ThemeSource) -> Theme | None:
    """读一个 QSS 文件；不存在 / 读失败返回 ``None``（由调用方回退）。"""
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("theme: cannot read %s: %s", path, exc)
        return None
    return Theme(name=name, source=source, qss_path=path, style_sheet=text)
