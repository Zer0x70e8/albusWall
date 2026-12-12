#
"""设置页 presenter：把配置器的行拍平成表单行，交给被动视图。

链路只有两条::

    读  configue 门面 ─▶ ConfigSettingsService.list() ─▶ [Setting] ─▶ [SettingEntry]
                                                                         │
                                                 SettingView.set_entries() ◀┘

    写  SettingView.value_edited(点号名, 新值)
             └─▶ SettingsPresenter ─▶ MainPresenter.update_settings（校验 → 写内存
                 → 落盘 → 运行期生效）─▶ 成功则 reload() 重读整表

为什么用 ``service.config_settings``
===================================

它是配置器门面上"软件设置"这一层的**唯一**语义定义（点号名 / 已解析的值 /
声明默认值 / 类型名 / 所属文件 / 脏标记），命令行 ``config.list`` 读的也是
它。设置页再自己遍历 ``iter_all`` 拼一遍，就是同一套规则的第二份实现 ——
这正是这次重构要去掉的东西。

写回为什么只走一个入口
=====================

界面侧**唯一**的写配置入口是 :meth:`albuswall.ui.presenter.main.MainPresenter.
update_settings`（校验 → 写内存 → 统一落盘 → 运行期生效）。本模块只做两件事：
把视图的意图翻成 ``{点号名: 值}``（或 ``defaults=`` / ``resets=`` 这两张名单），
把它的报告翻成一句人话。于是：

* 拼错 / 类型不对的键在**写入之前**就被挡住（``collect_errors=True`` 一次收
  全部错误），文件不会落下一堆读不回的值；
* ``ui.theme`` / ``ui.language`` 这类键的运行期切换由主 presenter 统一处理；
* 写完立刻重读一遍 —— 界面上的值永远来自"上一次读盘"，不做乐观更新（写失败
  时不会假装成功）。

内部段为什么不显示
==================

``window``（每会话界面状态）属于"只在文件里、由程序自己读写"的内部件，不进表单。
标准住在视图侧的 :data:`albuswall.ui.setting.INTERNAL_SECTIONS`，本模块只调用
:func:`~albuswall.ui.setting.is_internal` 做过滤。

``files``（资源文件名）已经不算内部件了：那一段的值是一段原文（``log_config.ini``
这种相对名），用路径格编辑、旁边能浏览文件，比让用户去翻配置文件强。

三套键位都在这一页里可改
========================

界面里的键位有三处来源，本模块把**三处都变成表单行**：

======================  ==========================  ============================
哪一处                  值的形状                    写回
======================  ==========================  ============================
``[shortcuts]``         ``ShortcutConfig`` 的一行    本模块直接动注册表 + ``persist``
``[viewer]``            ``KeyBindings``（可多条）    ``update_settings`` → 配置器
``[detail]``            ``KeyBindings``（可多条）    ``update_settings`` → 配置器
======================  ==========================  ============================

后两处本来就在配置器里（``[viewer]`` / ``[detail]`` 是普通配置段），所以它们早
就出现在表单里了 —— 只是"一个动作挂多个键"退回了 JSON 文本框。多键位的表单行
（:meth:`~albuswall.ui.setting.rows.SettingForm.key_row`）落地之后，"一条键一个
格子"就成了这三处的共同形态，单键 / 快捷键 / 和弦三种写法都能直接录。

``[shortcuts]`` 是**另一份文件**（``shortcuts.ini``，键是运行期才登记的命令路径，
见 :mod:`albuswall.ui.keymap.config`），不归配置器管。所以本模块把它的行**合成**
成 :class:`SettingEntry`（段名 ``shortcuts``、点号名 ``shortcuts.<命令>``），写回
走 :meth:`SettingsPresenter._write_shortcut`：改内存绑定 → ``persist()`` 只把与
默认表不同的条目写进用户表 → 热生效（``ShortcutBinder`` 每次按键都查注册表）。
没有运行期注册表时（单测 / headless）这一组**不出现**：读不到"生效键位"的表，
改完也不会生效，不如不给。

``[viewer]`` / ``[detail]`` 写完还要叫一次详情页的 ``reload_shortcuts()``：配置器
没有变更广播，那两套 ``QShortcut`` / 页面键层要由调用方显式重读（见
:meth:`SettingsPresenter._apply_key_changes`）。

右键菜单：设置为默认 / 重设 / 清空键位 / 撤销这一行
===================================================

普通的一行右键给出两个动作（:meth:`SettingsPresenter.build_entry_menu`）：

* **设置为默认**（:meth:`SettingsPresenter.set_as_default`）—— 文件里那一行删掉，
  这一行回落成声明的默认值，行右侧注释标上 ``default``（"没有配置就是取默认"）；
* **重设**（:meth:`SettingsPresenter.reset_to_default`）—— 把声明默认值的原文当成
  当前值重新写一遍：值一样，但这一行仍是**普通配置**（不标 ``default``，声明以后
  改默认值它也不跟着变）。

两者都只发意图，走 ``update_settings`` 的同一条校验 → 落盘 → 运行期生效链路；
写失败照旧变成一条 toast，页面保持原样。

键位行（一组键位）多一项「清空全部键位」（:meth:`SettingsPresenter.clear_keys`）：
键位格只能"录一个新键盖掉旧的"（``QKeySequenceEdit`` 连 Delete / Backspace 都当成
要录的键），所以想去掉某个键，办法是清空整行再重录想要的那几条。

**撤销这一行**（:meth:`SettingsPresenter.undo_row`）只在"这一行的改动正是栈顶"
时才可点 —— 从中间抽一条重放会让它之后那些改动的前提（旧值）不再是事实，
那不是撤销，是无声地改掉别的行。空白处右键（:meth:`SettingsPresenter.
build_page_menu`）给的是**全局**的三项：撤销 / 重做 / 重读。

撤销 / 重做
===========

三条写路径（:meth:`write_back` / :meth:`_write_shortcut` / :meth:`_mark`）在
**成功之后**各记一条 :class:`~albuswall.ui.setting.history.SettingEdit`：失败
不进栈（一次被拒的写入什么都没改，它不该占掉一格撤销）。记录里存两步 —— 撤销
一步、重做一步 —— 因为「设置为默认」撤销时要**写回**一个值、重做时要再发一次
同样的**意图**，两个方向走的不是同一条路。

重放一律走**原路径**（不做"内存快路径"）：撤销一次 ``ui.theme`` 与用户手改一次
``ui.theme`` 是同一段代码，于是校验 / 落盘 / 运行期生效 / 写失败变 toast 全都
照旧生效。栈本身在 :mod:`albuswall.ui.setting.history`（纯数据）。

清栈只有一个时机：**用户主动重读**（键位 ``R`` 或页头的 ⟳）。写回之后的那次
自动重读不清栈 —— 否则改一格就把刚记下的那一步忘了。

键盘：``U`` 撤销、``Shift+U`` 重做（声明在 :class:`~albuswall.ui.window.
settings_page.SettingsPage` 的操作入口里）。不用 ``Ctrl+Z``：焦点在行内编辑器
（``QLineEdit`` / ``QKeySequenceEdit``）时那个组合会被控件自己抢走。
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu

from albuswall.service.config_settings import DEFAULT_NAMESPACE
from albuswall.ui.keymap.errors import InvalidKeySequence
from albuswall.ui.keymap.value_types import key_bindings_of
from albuswall.ui.setting import (
    KIND_DEFAULTS,
    KIND_RESETS,
    KIND_VALUE,
    EditStep,
    SettingEdit,
    SettingEntry,
    SettingHistory,
    SettingView,
    current_value,
    is_internal,
)

from . import settings_rows

from .base import Presenter, register_presenter

if TYPE_CHECKING:
    from albuswall.core.container import Container
    from albuswall.ui.window.window import Window

    from .main import MainPresenter

__all__ = ["SettingsPresenter"]

logger = logging.getLogger(__package__)

#: 容器键：快捷键注册表（``registry_shortcut_registry`` 写入）。
SHORTCUTS_KEY = "shortcuts"

#: ``[shortcuts]`` 在表单里的段名（与 ``entries.SECTION_TITLES`` 的那一条同名）。
SHORTCUT_SECTION = "shortcuts"
#: 全局命令行的点号名前缀：``shortcuts.app.quit``。
#:
#: 命令路径本身带点（``app.quit``），所以名字里只有一个"段 + 命令"的分界：
#: 前缀之外的部分原样就是命令（反过来拆不开，命令里也可能有别的点）。
SHORTCUT_PREFIX = SHORTCUT_SECTION + "."
#: 全局键位所属的文件名（表单右端那句注解读它）。
SHORTCUT_FILE = "shortcuts.ini"

#: 写完要**立刻重读键位**的段（详情页的两套 ``QShortcut`` / 页面键层）。
KEY_SECTIONS: tuple[str, ...] = ("viewer", "detail")


class SettingsPresenter(Presenter):
    """设置页的数据适配器：读配置 → 装成表单行 → 交给视图。"""

    name = "settings"

    #: 面向用户的错误（主 presenter 统一转成窗口 toast）。
    error = Signal(str)

    def __init__(
            self,
            container: Container,
            *,
            window: Window,
            parent: MainPresenter | None = None,
    ) -> None:
        super().__init__(container, parent=parent)
        self._window = window
        self._view: SettingView = window.settings_page.view
        # 本页的"单条设置例外"（见 settings_rows）：视图只认数据，认识主题与
        # 动作的是这一层，所以由这里把表交过去。
        self._view.set_row_overrides(settings_rows.default_overrides())
        #: 撤销 / 重做栈（纯数据；怎么重放是本类的事，见模块文档）。
        self._history = SettingHistory()
        #: 上一次读盘的行快照（``点号名 -> SettingEntry``）：撤销要"改之前是什么"，
        #: 而那个值只在上一次读盘的结果里。
        self._snapshot: dict[str, SettingEntry] = {}

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        self._view.reload_requested.connect(self.reload_and_clear_history)
        self._view.value_edited.connect(self.write_back)
        self._view.context_menu_requested.connect(self.show_entry_menu)
        self._view.summary_changed.connect(self._on_summary_changed)
        # 撤销 / 重做的键盘入口在页面那一层（``settings.undo`` / ``settings.redo``
        # 两个动作）→ 页面的 ``request_undo`` 把意图转到视图这个信号上；历史在
        # presenter 手里，视图不认识它。
        self._view.undo_requested.connect(self.undo)
        self._view.redo_requested.connect(self.redo)

        self._bind_backend()

    # ------------------------------------------------------------------ #
    # 服务信号（UI 状态同步）
    # ------------------------------------------------------------------ #
    def _bind_backend(self) -> None:
        """订阅 ``ConfigSettingsService.settings_changed``（缺服务时静默降级）。

        本页自己的写走 ``MainPresenter.update_settings``（配置器门面），而命令行 /
        IPC 的 ``config.set`` 走 :class:`ConfigSettingsService` —— 同一份配置的
        两条写路径。不订阅这条信号，页面就会停在旧值上：用户看着"已保存的日志
        级别"，其实命令行刚改成了别的。
        """
        self.subscribe(
            self.service("config_settings_service"), "settings_changed",
            self._on_backend_settings_changed, queued=True)

    def _on_backend_settings_changed(self, **kwargs: Any) -> None:
        """别处改了配置：页面开着就重读（外部改动让撤销栈失去连续性）。"""
        if not self.is_open():
            return
        logger.debug(
            "settings: configuration changed elsewhere (namespace=%s, %s) "
            "-> reload", kwargs.get("namespace"), kwargs.get("names"))
        self.reload_and_clear_history()

    def on_stop(self) -> None:
        for signal, slot in (
            (self._view.reload_requested, self.reload_and_clear_history),
            (self._view.value_edited, self.write_back),
            (self._view.context_menu_requested, self.show_entry_menu),
            (self._view.summary_changed, self._on_summary_changed),
            (self._view.undo_requested, self.undo),
            (self._view.redo_requested, self.redo),
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                signal.disconnect(slot)

    def retranslate(self) -> None:
        """语言切换：页面开着就重读一遍（段标题随语言重新解析）。"""
        if self.is_open():
            QTimer.singleShot(0, self.reload)

    # ------------------------------------------------------------------ #
    # 对外入口
    # ------------------------------------------------------------------ #
    def is_open(self) -> bool:
        """设置页是否是浮层当前页。"""
        try:
            return self._window.overlay.currentWidget() is self._window.settings_page
        except (AttributeError, RuntimeError):
            return False

    def open(self) -> None:
        """菜单 / ``app.settings``：读一遍设置并把页面推进浮层。"""
        if not self.reload():
            return
        self._window.show_settings()
        self.apply_chrome()

    def reload(self) -> bool:
        """重新读配置并刷新表单；成功返回 ``True``。

        重读之后留一份**行快照**（``点号名 -> SettingEntry``）：撤销要的是"改之前
        那一条是什么值"，而那个值只在这里。快照与页面显示的内容同源，于是"撤销的
        起点"就是用户刚才看到的那一屏。
        """
        entries = self._collect_entries()
        if entries is None:
            return False
        self._view.set_entries(entries)
        self._snapshot = {entry.name: entry for entry in entries}
        logger.debug("settings: %d settings loaded", len(entries))
        return True

    def reload_and_clear_history(self) -> bool:
        """用户主动重读（键位 ``R`` / 页头的 ⟳）：**顺手清空撤销栈**。

        "从哪里拿的、就还回哪里去"是这个动作的语义：文件是唯一事实来源，重读之后
        手上这份历史和屏幕上的值不再有连续关系 —— 留着它，按一次撤销就会把一段
        被外部文件改过的旧值写回去。写回之后的那次自动重读**不**走这里（见
        :meth:`write_back`），否则改一格就把刚记下的那一步忘了。
        """
        self._history.clear()
        return self.reload()

    # ------------------------------------------------------------------ #
    # 标题栏
    # ------------------------------------------------------------------ #
    def apply_chrome(self) -> None:
        """把页名与概览写进标题栏（与相册页同一条约定，见 ``AlbumPresenter``）。

        设置页**没有自己的页头**：四个浮层页里，相册页的标题在标题栏、详情页根本
        没有页名 —— 设置页照同一条走，页面里省下的一行高度给表单。计数随搜索实时
        变，所以概览是视图算好、经 :attr:`SettingView.summary_changed` 送来的。

        关掉设置页时由主 presenter 把相册那一套写回去（见
        ``MainPresenter._on_overlay_changed``）。
        """
        title_bar = getattr(self._window, "title_bar", None)
        if title_bar is None:
            return
        title_bar.set_title(self.tr("Settings"))
        title_bar.set_description(self._view.summary_text)

    def _on_summary_changed(self, summary: str) -> None:
        """概览变了：只更新副标题（标题是固定的，重复设一次没有副作用）。"""
        title_bar = getattr(self._window, "title_bar", None)
        if title_bar is None:
            return
        title_bar.set_description(summary)

    # ------------------------------------------------------------------ #
    # 写
    # ------------------------------------------------------------------ #
    def write_back(self, name: str, value: object) -> bool:
        """一格被改成了 ``value``：交给主 presenter 写盘，成功则重读；否则报错。

        只发一条 ``{点号名: 值}``：配置器的行级动词自己拆段 / 键
        （``_split_setting_key`` 认 ``ui.theme`` / ``("ui", "theme")``，以及无段
        的裸键 ``debug`` —— 文件顶层那一行），本模块不拼路径、不碰 ``set_value``。

        两种例外都只按**名字**分派，不猜：

        * ``shortcuts.<命令>`` —— 全局键位，走 :meth:`_write_shortcut`（注册表 +
          ``shortcuts.ini`` 的用户表，不归配置器管）；
        * ``[viewer]`` / ``[detail]`` —— 还是配置器那条路，但成功之后要叫一次
          详情页重读键位（:meth:`_apply_key_changes`），否则要重启才生效。

        **成功之后**才把这一步记进撤销栈（见 :meth:`_remember`）：失败的那次什么
        都没改，不该占掉一格撤销。

        Returns:
            写成功（或值没变）→ ``True``；校验 / 落盘失败 → ``False``（并且
            页面**保持原样**：值仍显示为上次读盘的那一份）。
        """
        before = self._value_of(name)
        written = self._write_value(name, value)
        if written:
            self._remember(name, before, value)
        return written

    def _write_value(self, name: str, value: object) -> bool:
        """:meth:`write_back` 的**写**那一半（不记历史、不做快照）。

        撤销重放也走这里：一次撤销与用户手改一次走的是同一段代码，于是校验 /
        落盘 / 运行期生效 / 写失败变 toast 全都照旧，不存在"撤销专用"的第二条路。
        """
        if self._shortcut_command(name) is not None:
            return self._write_shortcut(name, value)

        update = self._update_settings()
        if update is None:
            self.error.emit(self.tr("Cannot save %s: no main presenter") % name)
            return False
        try:
            report = update({name: value}, collect_errors=True)
        except Exception as exc:  # noqa: BLE001 - 写配置失败要变成 toast，不能炸
            logger.exception("settings: cannot write %r", name)
            self.error.emit(self.tr("Cannot save %s: %s") % (name, exc))
            return False

        if not report.get("ok"):
            logger.warning("settings: rejected %r -> %r", name, value)
            self.error.emit(self._write_error_text(name, report))
            return False

        logger.debug("settings: wrote %r", name)
        self._apply_key_changes(name)
        self.reload()
        return True

    # ------------------------------------------------------------------ #
    # 全局键位：写注册表（不经过配置器）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _shortcut_command(name: object) -> str | None:
        """``shortcuts.<命令>`` → 命令；不是全局键位的行 → ``None``。"""
        text = str(name or "")
        if not text.startswith(SHORTCUT_PREFIX):
            return None
        return text[len(SHORTCUT_PREFIX):].strip() or None

    def _write_shortcut(self, name: str, value: object) -> bool:
        """把一条全局命令的键位改成 ``value``（一组键位文本）并落进用户表。

        三步，与 ``update_settings`` 的「校验 → 写内存 → 落盘」同语义：

        1. **校验**：值交给 ``key_bindings_of``（与 ``[viewer]`` / ``[detail]``
           同一套解析，单键 / 快捷键 / 和弦都认）；
        2. **写内存**：``bind_command(..., replace=True)`` 换掉这条命令的全部键位
           （空组 = 解绑，这是 ``[]`` 的既有语义）；
        3. **落盘**：``persist()`` 只把"与默认表不同"的条目写进用户表 ——
           改回默认值的那一条会被**删掉**，用户表永远只存差异。

        落盘失败时按配置文件重建一次绑定表：内存里不能留着一条写不回去的键位，
        否则界面说"改好了"、重启之后却没有。
        """
        registry = self.service(SHORTCUTS_KEY)
        command = self._shortcut_command(name)
        if registry is None or command is None:
            self.error.emit(self.tr("Cannot save %s: no shortcut registry") % name)
            return False
        try:
            keys = key_bindings_of(value).texts
        except (InvalidKeySequence, TypeError, ValueError) as exc:
            logger.warning("settings: %r is not a usable key list: %s", name, exc)
            self.error.emit(self.tr("Cannot save %s: %s") % (name, exc))
            return False

        try:
            registry.bind_command(command, list(keys))
            registry.persist()
        except Exception as exc:  # noqa: BLE001 - 写键位失败要变成 toast，不能炸
            logger.exception("settings: cannot write shortcut %r", command)
            with contextlib.suppress(Exception):
                registry.rebuild()          # 退回配置文件里那一份
            self.error.emit(self.tr("Cannot save %s: %s") % (name, exc))
            return False

        logger.debug("settings: bound %r -> %r", command, list(keys))
        self.reload()
        return True

    def _shortcut_defaults(self, command: str) -> tuple[str, ...] | None:
        """一条全局命令的**默认**键位；查不到（没有注册表）→ ``None``。"""
        registry = self.service(SHORTCUTS_KEY)
        if registry is None:
            return None
        try:
            from albuswall.ui.window.settings import shortcut_config_info

            info = shortcut_config_info(registry)
        except Exception:  # noqa: BLE001 - 读不出来就当没有默认值
            logger.exception("settings: cannot read the global shortcut table")
            return None
        for item in info.get("commands") or ():
            if str(item.get("command") or "") == command:
                return tuple(
                    str(key) for key in (item.get("default_keys") or ()))
        return None

    def _set_shortcut_default(self, name: str) -> bool:
        """「恢复默认键位」：把这一条命令换回默认表 / 槽兜底的那组键。

        与配置行的「设置为默认」是同一件事的另一种实现：那边是"删掉文件里的一行"，
        这边是"把键位改回默认值再落盘" —— ``persist()`` 看到"和默认一样"就会把
        用户表里那一条删掉，于是用户表里不留一条与默认相同的记录。
        """
        command = self._shortcut_command(name)
        registry = self.service(SHORTCUTS_KEY)
        if registry is None or command is None:
            self.error.emit(self.tr("Cannot save %s: no shortcut registry") % name)
            return False
        defaults = self._shortcut_defaults(command)
        if defaults is None:
            self.error.emit(self.tr("Cannot save %s: no such shortcut") % name)
            return False
        try:
            registry.bind_command(command, list(defaults))
            registry.persist()
        except Exception as exc:  # noqa: BLE001
            logger.exception("settings: cannot restore %r", command)
            with contextlib.suppress(Exception):
                registry.rebuild()
            self.error.emit(self.tr("Cannot save %s: %s") % (name, exc))
            return False
        logger.debug("settings: %r restored to %r", command, list(defaults))
        self.reload()
        return True

    def _apply_key_changes(self, name: str) -> None:
        """写完 ``[viewer]`` / ``[detail]`` 立刻让详情页重读键位。

        配置器没有变更广播（``docs/PORTING_NOTES.md`` 第 2.4 节）：两套键
        （窗口级 ``QShortcut`` 与页面内键层）都要由调用方显式重读一次，否则
        改完要重启才生效。重读失败只记日志 —— 值已经写进文件了，重启照样生效。
        """
        section = str(name or "").split(".", 1)[0]
        if section not in KEY_SECTIONS:
            return
        child = getattr(self.parent, "child", None)
        viewer = child("viewer") if callable(child) else None
        reload_shortcuts = getattr(viewer, "reload_shortcuts", None)
        if not callable(reload_shortcuts):
            return
        try:
            reload_shortcuts()
        except Exception:  # noqa: BLE001 - 下次启动照旧生效
            logger.exception("settings: cannot apply the new [%s] keys", section)

    # ------------------------------------------------------------------ #
    # 右键：设置为默认 / 重设 / 撤销这一行；空白处：全局撤销 / 重做 / 重读
    # ------------------------------------------------------------------ #
    def show_entry_menu(self, entry: SettingEntry | None) -> None:
        """一行被右键：在鼠标处弹出 :meth:`build_entry_menu` 建好的菜单。

        空白处（``entry is None``）弹的是 :meth:`build_page_menu` —— 那三项
        （撤销 / 重做 / 重读）**不针对任何一行**，所以只能挂在空白处。右键一块
        空白不会顺手改掉任何一条设置：那三项自己只动历史，不改当前行。
        """
        menu = self.build_page_menu() if entry is None \
            else self.build_entry_menu(entry)
        menu.exec(QCursor.pos())

    def build_page_menu(self) -> QMenu:
        """空白处的菜单：撤销 / 重做 / 重读（不针对任何一行，不 exec）。

        三个动作的可用性都由历史状态决定：没有可撤销的就灰着 —— 灰着比"点了没
        反应"诚实。重读是清栈那个动作（见 :meth:`reload_and_clear_history`），
        所以它和页头的 ⟳ 是同一件事。
        """
        menu = QMenu(self._view.list_view)
        menu.setObjectName("SettingPageContextMenu")

        undo = menu.addAction(self.tr("Undo"))
        undo.setObjectName("SettingMenuUndo")
        undo.setEnabled(self._history.can_undo)
        undo.setToolTip(self.tr("Step back one change"))
        undo.triggered.connect(lambda _checked=False: self.undo())

        redo = menu.addAction(self.tr("Redo"))
        redo.setObjectName("SettingMenuRedo")
        redo.setEnabled(self._history.can_redo)
        redo.setToolTip(self.tr("Step forward one change again"))
        redo.triggered.connect(lambda _checked=False: self.redo())

        menu.addSeparator()
        reload_action = menu.addAction(self.tr("Reload"))
        reload_action.setObjectName("SettingMenuReload")
        reload_action.setToolTip(self.tr("Read the settings again"))
        reload_action.triggered.connect(
            lambda _checked=False: self.reload_and_clear_history())
        return menu

    def build_entry_menu(self, entry: SettingEntry) -> QMenu:
        """为一条设置构建右键菜单（不 exec，方便测试直接触发动作）。

        两个动作都要"声明了默认值"才有意义（没有默认值就无从"取默认"），所以在
        没有默认值的行里它们只是灰的，并附一句说明 —— 用 disabled 的提示项，和
        素材网格的右键菜单同一个写法。

        全局键位那一组只有**一个**动作（「恢复默认键位」）：那边没有"几行配置"
        可写，只有一张绑定表，"设置为默认"和"重设"在那里是同一件事。

        键位行（一组键）多一个「清空全部键位」：键位格只能"录一个新键盖掉旧的"
        （Qt 的 ``QKeySequenceEdit`` 连 Delete / Backspace 都当成要录的键，没有
        "清空"这个动作），所以去掉某个键的办法是**清空整行再重录想要的那几个**。

        最上面是「撤销这一行」：只有"这一行的改动正是栈顶"时才可点（见
        :meth:`undo_row`），别的时候灰着 —— 从中间抽一条重放会无声地改掉别的行。
        """
        menu = QMenu(self._view.list_view)
        menu.setObjectName("SettingContextMenu")

        undo = menu.addAction(self.tr("Undo this row"))
        undo.setObjectName("SettingMenuUndoRow")
        undo.setEnabled(self._history.has_undo_for(entry.name))
        undo.setToolTip(
            self.tr("Take back the most recent change to this setting"))
        undo.triggered.connect(
            lambda _checked=False: self.undo_row(entry.name))
        menu.addSeparator()

        has_default = bool(entry.has_default)
        if not has_default:
            hint = menu.addAction(
                self.tr("This setting declares no default"))
            hint.setEnabled(False)
            menu.addSeparator()

        clears = self._can_clear_keys(entry)
        if entry.section == SHORTCUT_SECTION:
            restore = menu.addAction(self.tr("Restore the default keys"))
            restore.setObjectName("SettingMenuSetDefault")
            restore.setEnabled(has_default)
            restore.setToolTip(
                self.tr("Drop this command's user override: the default table "
                        "or the slot's own keys take over again"))
            restore.triggered.connect(
                lambda _checked=False: self.set_as_default(entry.name))
            if clears:
                self._add_clear_action(menu, entry)
            return menu

        default_action = menu.addAction(self.tr("Set as default"))
        default_action.setObjectName("SettingMenuSetDefault")
        default_action.setEnabled(has_default)
        default_action.setToolTip(
            self.tr("Remove the line from the file: no configuration means "
                    "the declared default"))
        default_action.triggered.connect(
            lambda _checked=False: self.set_as_default(entry.name))

        reset_action = menu.addAction(self.tr("Reset to the default value"))
        reset_action.setObjectName("SettingMenuReset")
        reset_action.setEnabled(has_default)
        reset_action.setToolTip(
            self.tr("Write the declared default as this row's value "
                    "(the row stays an ordinary setting)"))
        reset_action.triggered.connect(
            lambda _checked=False: self.reset_to_default(entry.name))

        if clears:
            self._add_clear_action(menu, entry)
        return menu

    @staticmethod
    def _can_clear_keys(entry: SettingEntry) -> bool:
        """这一行是不是"一组键位"（只有那类行能清空：单键位行清空写不回去）。"""
        from albuswall.ui.setting.kinds import is_key_collection, kind_for
        from albuswall.ui.widgets.delegate import KIND_KEYSEQ

        if kind_for(entry.type_name, entry.annotation, entry.choices) \
                != KIND_KEYSEQ:
            return False
        return is_key_collection(entry.annotation, entry.type_name)

    def _add_clear_action(self, menu: QMenu, entry: SettingEntry) -> None:
        """给键位行补一项「清空全部键位」（写回 ``[]``，即显式解绑）。"""
        clear = menu.addAction(self.tr("Clear all keys"))
        clear.setObjectName("SettingMenuClearKeys")
        clear.setToolTip(
            self.tr("Unbind this row (write [] ): the key cells can only "
                    "record a new key over an old one"))
        clear.triggered.connect(
            lambda _checked=False: self.clear_keys(entry.name))

    def clear_keys(self, name: str) -> bool:
        """清空一行的全部键位（``[]`` = 显式解绑）。

        全局键位与配置行分开走：前者是绑定表（``bind_command`` + ``persist``），
        后者是配置值（``update_settings`` ∓ 各段自己的 ``KeyBindings`` 转换器）。
        """
        if self._shortcut_command(name) is not None:
            return self._write_shortcut(name, "[]")
        return self.write_back(name, "[]")

    def set_as_default(self, name: str) -> bool:
        """设置为默认：文件里那一行删掉，这一行回落成声明的默认值。"""
        return self._mark(name, KIND_DEFAULTS)

    def reset_to_default(self, name: str) -> bool:
        """重设：把声明默认值的原文当成当前值重新写一遍（行仍是普通配置）。"""
        return self._mark(name, KIND_RESETS)

    def _mark(self, name: str, kind: str) -> bool:
        """``defaults`` / ``resets`` 两条名单的**记录版**出口：成功才入栈。

        撤销一次「设置为默认」要**写回**一个值（那一行曾经是什么），而重做它要再
        发一次**同样的意图** —— 两个方向不是同一条路，所以记录里那两步各自带
        ``kind``（见 :class:`~albuswall.ui.setting.history.EditStep`）。
        """
        before = self._value_of(name)
        marked = self._mark_now(name, kind)
        if marked:
            self._remember(name, before, None, redo_kind=kind)
        return marked

    def _mark_now(self, name: str, kind: str) -> bool:
        """``defaults`` / ``resets`` 两条名单的公共写出口（不记历史）。

        与 :meth:`_write_value` 同一条链路（``update_settings`` 的校验 → 落盘 →
        运行期生效），差别只在"这一格要变成什么"：这里不是给一个值，而是给一个
        意图（删掉那一行 / 取声明的默认值）。

        全局键位的行没有"文件里的一行"可删（它在 ``shortcuts.ini`` 的用户表里，
        由注册表自己维护），所以两种意图都落到 :meth:`_set_shortcut_default`。
        """
        if self._shortcut_command(name) is not None:
            return self._set_shortcut_default(name)

        update = self._update_settings()
        if update is None:
            self.error.emit(self.tr("Cannot save %s: no main presenter") % name)
            return False
        try:
            report = update({}, collect_errors=True, **{kind: [name]})
        except Exception as exc:  # noqa: BLE001 - 写配置失败要变成 toast，不能炸
            logger.exception("settings: cannot %s %r", kind, name)
            self.error.emit(self.tr("Cannot save %s: %s") % (name, exc))
            return False

        if not report.get("ok"):
            logger.warning("settings: rejected %s %r", kind, name)
            self.error.emit(self._write_error_text(name, report))
            return False

        logger.debug("settings: %s committed for %r", kind, name)
        self.reload()
        return True

    # ------------------------------------------------------------------ #
    # 撤销 / 重做
    # ------------------------------------------------------------------ #
    @property
    def history(self) -> SettingHistory:
        """撤销 / 重做栈（菜单 / 状态行 / 用例读它问"能不能撤"）。"""
        return self._history

    def _value_of(self, name: str) -> object | None:
        """这一次改动**之前**那一行的值（重放得回去的形态）；查不到 → ``None``。

        取自上一次读盘的行快照，形态由 :func:`~albuswall.ui.setting.rows.
        current_value` 决定 —— 也就是"用户再改一次会提交回来的那个形态"，所以撤销
        与手改走同一条写路径。``None`` = 这一行没有可重放的值（值不是合法键位之类），
        调用方据此**不入栈**：宁可没有撤销，也不要一条按下去会失败的撤销。
        """
        entry = self._snapshot.get(str(name or ""))
        if entry is None:
            return None
        return current_value(entry)

    def _remember(
            self,
            name: str,
            before: object,
            after: object,
            *,
            redo_kind: str = KIND_VALUE,
    ) -> None:
        """把一次**已经成功**的写入记进栈（``before is None`` 时跳过）。

        为什么"先写、后入栈"：失败的那次什么都没改，它不该占掉一格撤销 —— 否则
        按一次撤销会把更早的一次真实改动撤掉，而用户看到的是"撤销什么都没发生"。
        """
        if before is None:
            logger.debug("settings: %r has no replayable value, not pushing", name)
            return
        self._history.push(SettingEdit(
            name=name,
            undo=EditStep(KIND_VALUE, name, before),
            redo=EditStep(redo_kind, name, after),
        ))

    def _apply_step(self, step: EditStep) -> bool:
        """重放一步（撤销 / 重做共用）：按它自己那条写路径走。"""
        if step.kind == KIND_VALUE:
            return self._write_value(step.name, step.value)
        return self._mark_now(step.name, step.kind)

    def undo(self) -> bool:
        """撤销上一次改动；没有可撤销的 → ``False``（什么都不做）。

        顺序是"**先重放、成功了才移位**"：一次失败的重放不能把栈顶悄悄吞掉，否则
        用户按一次撤销、看见一条报错，然后再也撤不回来了。
        """
        edit = self._history.peek_undo()
        if edit is None:
            logger.debug("settings: nothing to undo")
            return False
        if not self._apply_step(edit.undo):
            return False
        self._history.commit_undo()
        logger.debug("settings: undo %r", edit.name)
        return True

    def redo(self) -> bool:
        """重做上一次被撤销的改动；没有可重做的 → ``False``。"""
        edit = self._history.peek_redo()
        if edit is None:
            logger.debug("settings: nothing to redo")
            return False
        if not self._apply_step(edit.redo):
            return False
        self._history.commit_redo()
        logger.debug("settings: redo %r", edit.name)
        return True

    def undo_row(self, name: str) -> bool:
        """撤销**这一行**最近的那次改动。

        只在"这一行的改动正是栈顶"时才成立：从中间抽一条重放，会让它之后那些改动
        记着的旧值不再是事实 —— 那不是撤销，是无声地改掉别的行。所以行菜单里这一
        项在别的时候是灰的（用一句提示说清为什么）。
        """
        if not self._history.has_undo_for(name):
            return False
        return self.undo()

    def _write_error_text(self, name: str, report: dict[str, Any]) -> str:
        """把 ``update_settings`` 的报告翻成一句人话（校验错误优先）。"""
        details = [
            str(item.get("error") or item.get("node") or "")
            for item in (report.get("validation_errors") or ())
            if isinstance(item, dict)
        ]
        reason = "; ".join(part for part in details if part)
        if not reason:
            reason = str(report.get("error") or "").strip()
        return (self.tr("Cannot save %s: %s") % (name, reason)) if reason \
            else self.tr("Cannot save %s") % name

    def _update_settings(self) -> Any | None:
        """主 presenter 的写配置入口（``MainPresenter.update_settings``）。

        取 ``self.parent`` 而不是新建一条依赖：写配置的语义（校验 / 落盘 /
        运行期生效）只住在那里一份。父节点不是主 presenter（单测里挂了个空壳）
        时返回 ``None`` —— 调用方把它翻成一句 toast。
        """
        update = getattr(self.parent, "update_settings", None)
        return update if callable(update) else None

    # ------------------------------------------------------------------ #
    # 读
    # ------------------------------------------------------------------ #
    def _collect_entries(self) -> list[SettingEntry] | None:
        """配置器的行 → 表单行（内部段在这里被挡掉），再补上全局键位那一组。"""
        try:
            settings = self._settings_service()
            # ⟳ 的语义是"重新读一遍"：外面改过的文件也要看得见。重读失败只记
            # 日志、继续用手里的值 —— 页面不会因为一个坏文件变空。
            self._reload_files()
            rows = settings.list(namespace=DEFAULT_NAMESPACE)
        except Exception as exc:  # noqa: BLE001 - 读配置失败要变成 toast，不能炸
            logger.exception("settings: cannot read the configuration")
            self.error.emit(self.tr("Cannot read the settings: %s") % exc)
            return None
        entries = [
            entry for entry in (_to_entry(row) for row in rows)
            if not is_internal(entry.section)
        ]
        entries.extend(self._shortcut_entries())
        return entries

    # ------------------------------------------------------------------ #
    # 全局键位（``[shortcuts]`` → 表单行）
    # ------------------------------------------------------------------ #
    def _shortcut_entries(self) -> list[SettingEntry]:
        """``[shortcuts]`` 的每条命令 → 一行（没有运行期注册表时为空）。

        数据来自 :func:`albuswall.ui.window.settings.shortcut_config_info`：它已经
        把「默认表 / 用户覆盖 / 生效键位 / 冲突」摊平好了，本模块不再自己读两份
        ini。这里只挑组装一行要的东西：

        * ``value`` 用**生效键位**（注册表里此刻真正绑着的那些），所以打开页面看到
          的就是"现在按什么键管用"；
        * ``default`` 用默认表的键位（没有默认表时就是槽声明的兜底键位），
          「恢复默认」和右键菜单据此判断有没有东西可恢复；
        * ``loaded`` 表示用户表里有没有这一条 —— 注解里那句 ``default`` 说的就是
          "这一行现在用的是默认键位"。

        读失败（注册表坏了 / 资源缺失）只记日志并返回空表：一张表单不该因为键位
        读不出来而整页空掉。
        """
        registry = self.service(SHORTCUTS_KEY)
        if registry is None:
            return []
        try:
            from albuswall.ui.window.settings import shortcut_config_info

            info = shortcut_config_info(registry)
        except Exception:  # noqa: BLE001 - 键位读不出来不该让页面空掉
            logger.exception("settings: cannot read the global shortcut table")
            return []

        entries: list[SettingEntry] = []
        for command in info.get("commands") or ():
            name = str(command.get("command") or "").strip()
            if not name:
                continue
            keys = tuple(str(key) for key in (command.get("effective_keys") or ()))
            defaults = tuple(str(key) for key in (command.get("default_keys") or ()))
            entries.append(SettingEntry(
                # 点号名：段 + 命令。写回时前缀之外的部分就是命令（见 write_back）。
                name=SHORTCUT_PREFIX + name,
                section=SHORTCUT_SECTION,
                key=name,
                # 值是一**组**键位文本：与 ``[viewer]`` / ``[detail]`` 同一种形状，
                # 于是它们共用同一条多键位表单行（一条键一个格子）。
                value=keys,
                # 原文不另存：这一行的"文本形态"就是那组键位（``raw_text`` 只服务
                # 路径格编辑原文那种行）。
                default=defaults,
                has_default=bool(defaults),
                type_name="KeyBindings",
                # 注解写名字而不是类型：这一组行的"形状"由 KeyBindings 决定
                # （kinds 认这两个名字），不必为了表单去实例化类型对象。
                annotation="KeyBindings",
                file=SHORTCUT_FILE,
                loaded=bool(command.get("overridden")),
            ))
        return entries

    def _reload_files(self) -> None:
        """让门面重新读盘（本进程外的改动也能进表单）。

        重读之后**再同步一次镜像行**：``[ui] theme`` 的真值在偏好文件里，而主
        配置那条同名行只为插值存在（:data:`albuswall.configue.bootstrap.
        UI_MIRROR_ITEMS`）—— 要是主配置里残留了一行旧值，重读会把它填回镜像，
        ``${ui:theme}`` 就跟着旧值走了。重同步一次，两者永远一致。
        """
        facade = self.service("configue")
        reload_files = getattr(facade, "reload", None)
        if not callable(reload_files):
            return
        try:
            reload_files()
        except Exception:  # noqa: BLE001 - 坏文件不该让页面变空
            logger.exception("settings: reloading the configuration files failed")
            return
        self._mirror_theme()

    def _mirror_theme(self) -> None:
        """重读之后把 ``[ui] theme`` 抄回主配置的镜像行（读不到就跳过）。"""
        facade = self.service("configue")
        if facade is None:
            return
        try:
            from albuswall.ui.presenter.theme import mirror_ui_theme

            mirror_ui_theme(facade.get_namespace(DEFAULT_NAMESPACE))
        except Exception as exc:  # noqa: BLE001 - 镜像失败不该让页面读不出来
            logger.debug("settings: cannot mirror [ui] theme (%s)", exc)

    def _settings_service(self) -> Any:
        """``ConfigSettingsService``（门面来自容器；没有就报一句人话）。"""
        facade = self.service("configue")
        if facade is None:
            raise RuntimeError(
                "configuration is unavailable: nothing called setup_config() yet")
        from albuswall.service.config_settings import ConfigSettingsService

        return ConfigSettingsService(facade)

    # ------------------------------------------------------------------ #
    # 观测
    # ------------------------------------------------------------------ #
    @property
    def view(self) -> SettingView:
        """页面视图（测试 / 调试用）。"""
        return self._view


def _to_entry(row: Any) -> SettingEntry:
    """一条 :class:`~albuswall.service.config_settings.Setting` → 表单行。

    只有"点号名 → 段 + 键"这一处拆分：两段以上取首段，单段（``[DEFAULT]``
    风格的裸键）整名当键。
    """
    path = tuple(str(part) for part in (getattr(row, "path", ()) or ()))
    if len(path) > 1:
        section, key = path[0], ".".join(path[1:])
    elif path:
        section, key = "", path[0]
    else:
        section, key = "", str(getattr(row, "name", ""))
    # 候选在这一层就落成文本：``Setting.choices`` 是**值**（可能是 int / Path），
    # 而选择器的候选一向是文本（写回去时由配置器按注解转换）。两种"没有候选"
    # —— ``None``（没人声明）与 ``()``（声明了但此刻为空）—— 在表单上是同一件事：
    # 不拦输入，照常给文本框。
    choices = tuple(str(choice) for choice in (getattr(row, "choices", None) or ()))
    return SettingEntry(
        name=str(getattr(row, "name", key)),
        section=section,
        key=key,
        choices=choices,
        value=getattr(row, "value", None),
        raw=getattr(row, "raw", None),
        default=getattr(row, "default", None),
        has_default=bool(getattr(row, "has_default", False)),
        type_name=str(getattr(row, "type_name", "") or ""),
        annotation=getattr(row, "annotation", None),
        file=str(getattr(row, "file", "") or ""),
        loaded=bool(getattr(row, "loaded", False)),
        dirty=bool(getattr(row, "dirty", False)),
        deleted=bool(getattr(row, "deleted", False)),
    )


# --------------------------------------------------------------------------- #
# 登记
# --------------------------------------------------------------------------- #

@register_presenter
def _build_settings_presenter(
        container: Container,
        main: MainPresenter,
) -> Presenter | None:
    window = getattr(main, "window", None)
    if window is None:
        logger.warning("settings presenter skipped: no window bound")
        return None
    if getattr(window, "settings_page", None) is None:
        logger.warning("settings presenter skipped: window has no settings page")
        return None
    return SettingsPresenter(container, window=window, parent=main)
