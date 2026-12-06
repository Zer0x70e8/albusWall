#
"""导航调度器：把按键按「焦点 → 上下文」落到 :mod:`~albuswall.ui.keymap.navigation`
声明的动作表上。

它是 ``QApplication`` 上的事件过滤器（和 :class:`~albuswall.ui.keymap.qt_binder.
ShortcutBinder` 同一层），但只做一件事：**导航键 / 页面键的分发**。

解析顺序（从内到外）
====================

::

    焦点控件 → 祖先链上最近的 navigation_context（页面 / 面板 / 弹层）
             → 继续向上（页面 → 窗口根）
             → 全局快捷键表（交给 ShortcutBinder）
             → Qt 焦点链 / 控件自己

规则（每条都对应一个真实踩过的坑）：

1. **只处理自发按键**：``activation_keys`` 会把回车改写成合成空格，那种
   事件不能再触发一遍（测试用 ``allow_synthetic`` 开关放行）；
2. **只在焦点控件那一遍处理**：Qt 会把没被消费的按键向父控件冒泡，同一次
   按键会以「接收者 ≠ 焦点控件」的形态再来一次；
3. **文本 / 编辑控件只让渡「无修饰」键**：``QLineEdit`` /
   ``QPlainTextEdit`` / ``QTextEdit`` / ``QAbstractSpinBox`` / ``QComboBox``
   拿到焦点时，无 Ctrl / Alt / Meta 的按键（打字、Esc 阶梯、Tab）归控件
   自己 —— 这就是 vim 的插入模式语义，上下文自己的 Esc 处理由控件把键冒泡
   给页面完成（例如标签输入框的「先出插入模式」）；**带 Ctrl / Alt / Meta
   的组合照常分发**（保存、切页这类命令不该因为光标在输入框里就失效）；
4. **导航键必须显式认领**：方向键 / Tab / Esc / Home / End / PgUp / PgDn
   只有动作声明了 ``claim_navigation=True`` 才分发（否则焦点链 / 控件优先）；
5. **模态上下文吸收**：``NavContext.absorb=True``（信息面板 / 相册选择
   浮层）命中的上下文如果没绑这个键，不再往外交代 —— 弹层盖住画面时，
   底层页面的键不该穿透；
6. **焦点为空时兜底到当前浮层页**：焦点被 Esc 取消 / 刚换页还没落到控件
   时，按键按「当前浮层页」的上下文解析（正好替掉窗口里那个把键补投给
   当前页的 hack）；
7. **只吞能触发的键**：动作找不到 / 处理函数返回假值 = 不消费，按键照旧
   往下走（控件、焦点链、全局快捷键都还有机会）；
8. **去重**：同一次按下的重复投递（QTest / 输入法 / 合成回放）在 KeyRelease
   之前只认第一遍。

作用域：只认 ``owner`` 顶层窗口里的按键；``Qt.Popup`` 窗口（QComboBox 下拉、
QMenu）与对话框是独立窗口，不进这条链 —— 它们有自己的键盘世界。

用法
====

界面 boot（``ui/bootstrap.py`` 的 phase 5）在装完 ``ShortcutBinder`` 之后调
:func:`install_navigation_dispatcher`；重复调用幂等（同一个 ``QApplication``
只有一个 dispatcher，owner 就地更新）。后装先跑：调度器排在 binder 前面，
它没消费的键才轮到全局快捷键表。
"""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from albuswall.log import TRACE, getLogger

from .keys import is_navigation_step
from .sequence import InvalidKeySequence, KeySequence

if TYPE_CHECKING:
    from .navigation import NavContext

__all__ = [
    "NavigationDispatcher",
    "install_navigation_dispatcher",
    "uninstall_navigation_dispatcher",
]

#: 调度器日志：默认不出声；``[log] level = TRACE`` 打开后每个按键都会留下
#: 「落到哪个上下文 / 哪个动作 / 谁消费了」的完整轨迹。
logger = getLogger(__name__)

#: 文本 / 编辑控件：拿到焦点时调度器让渡一切（见模块文档第 3 条）。
#: ``QComboBox`` 的弹出列表是 ``Qt.Popup`` 独立窗口，根本进不到这条链。
_EDITING_TYPES: tuple[type[QWidget], ...] = (
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QAbstractSpinBox,
    QComboBox,
)

#: 纯修饰键 / 锁定键：按下它们不算一次按键。
_MODIFIER_KEYS: frozenset[int] = frozenset({
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_Meta),
    int(Qt.Key.Key_AltGr),
    int(Qt.Key.Key_CapsLock),
    int(Qt.Key.Key_NumLock),
    int(Qt.Key.Key_ScrollLock),
    int(Qt.Key.Key_Super_L),
    int(Qt.Key.Key_Super_R),
    int(Qt.Key.Key_Hyper_L),
    int(Qt.Key.Key_Hyper_R),
})

#: ``id(app)`` 不安全，用弱引用表记住「这个应用已经装过 dispatcher」。
_INSTALLED: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _is_editing(widget: QWidget | None) -> bool:
    """``widget`` 是不是文本 / 编辑控件（打字期间页面键让渡）。"""
    return isinstance(widget, _EDITING_TYPES)


#: 命令类修饰键：带它们的组合不参与「编辑控件让渡」（保存 / 切页照常分发）。
_COMMAND_MODIFIERS = (
        Qt.KeyboardModifier.ControlModifier
        | Qt.KeyboardModifier.AltModifier
        | Qt.KeyboardModifier.MetaModifier
)


def _has_command_modifiers(event: QKeyEvent) -> bool:
    """这次按键是否带 Ctrl / Alt / Meta（Shift 不算：那是打字的一部分）。"""
    return bool(event.modifiers() & _COMMAND_MODIFIERS)


class NavigationDispatcher(QObject):
    """``QApplication`` 上的导航事件过滤器。

    :param app: 目标应用。
    :param owner: 作用域窗口（只处理它里面的按键）；``None`` = 不设限。
    :param allow_synthetic: 是否处理非自发事件（只给测试用；生产恒为
        ``False``，否则 ``activation_keys`` 改写出来的合成键会被二次触发）。
    """

    def __init__(
            self,
            app: QApplication,
            *,
            owner: QWidget | None = None,
            allow_synthetic: bool = False,
    ) -> None:
        super().__init__(app)
        self._app = app
        self._owner_ref: weakref.ReferenceType[QWidget] | None = (
            weakref.ref(owner) if owner is not None else None)
        self._allow_synthetic = bool(allow_synthetic)
        #: 同一次按下的重复投递去重（KeyRelease 时清空）。
        self._held: int | None = None
        #: 按键序号：一次按键的所有日志行共用 ``nav[n]`` 前缀，便于 grep 串场。
        self._seq = 0

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def install(self) -> "NavigationDispatcher":
        """挂到应用上（重复调用是 no-op）。"""
        self._app.installEventFilter(self)
        return self

    def uninstall(self) -> None:
        """从应用上摘掉（应用已销毁时静默）。"""
        try:
            self._app.removeEventFilter(self)
        except RuntimeError:  # pragma: no cover - 应用已销毁
            pass

    def set_owner(self, owner: QWidget | None) -> None:
        """就地更新作用域窗口（界面替换主窗口 / 测试重装时用）。"""
        self._owner_ref = weakref.ref(owner) if owner is not None else None

    @property
    def owner(self) -> QWidget | None:
        """当前作用域窗口；已被销毁时 ``None``。"""
        if self._owner_ref is None:
            return None
        owner = self._owner_ref()
        if owner is None:
            return None
        try:
            owner.window()  # noqa: B018 - 触发 RuntimeError 探测存活
        except RuntimeError:  # pragma: no cover - 已销毁
            return None
        return owner

    # ------------------------------------------------------------------ #
    # 事件入口
    # ------------------------------------------------------------------ #
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """``KeyPress`` 分发；``KeyRelease`` 清去重记录。"""
        if event.type() == QEvent.Type.KeyPress:
            return self._on_key_press(watched, event)
        if event.type() == QEvent.Type.KeyRelease:
            self._held = None
        return False

    def _on_key_press(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(event, QKeyEvent):
            return False
        key_code = int(event.key())
        if event.isAutoRepeat():
            self._trace_skip("auto-repeat")
            return False
        if not self._allow_synthetic and not event.spontaneous():
            self._trace_skip("synthetic")
            return False
        if key_code in _MODIFIER_KEYS:
            return False

        self._seq += 1
        seq = self._seq
        widget = self._receiver_widget(watched)
        self._trace_key(seq, event, widget)

        focus = QApplication.focusWidget()
        if widget is None:
            # 焦点为空：按「当前浮层页 → 窗口根」的兜底链解析（见文档第 6 条）
            if focus is not None:
                logger.trace(
                    "nav[%d] skip reason=out-of-scope focus=%s",
                    seq, self._describe(focus))
                return False
            return self._handle_key(event, None, key_code=key_code, seq=seq)
        if not self._in_scope(widget):
            logger.trace(
                "nav[%d] skip reason=out-of-scope focus=%s",
                seq, self._describe(widget))
            return False
        # 冒泡副本 / 重复派发：只在焦点控件那一遍处理
        if focus is not None and widget is not focus:
            logger.trace(
                "nav[%d] skip reason=bubbled-copy receiver=%s focus=%s",
                seq, self._describe(widget), self._describe(focus))
            return False
        return self._handle_key(event, widget, key_code=key_code, seq=seq)

    # ------------------------------------------------------------------ #
    # 日志（排查用，全部 TRACE 级）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _describe(node: Any) -> str:
        """``类名#objectName[mode=…]`` 的一行描述（日志里认出「谁」）。"""
        if node is None:
            return "None"
        name = type(node).__name__
        try:
            object_name = node.objectName()
        except Exception:  # noqa: BLE001 - 不是 QObject / 已销毁
            object_name = ""
        label = f"{name}#{object_name}" if object_name else name
        mode = getattr(node, "navigation_mode", None)
        if mode is not None:
            try:
                mode = mode() if callable(mode) else mode
                return f"{label}[mode={mode}]"
            except Exception:  # noqa: BLE001 - 模式取不到就不写
                pass
        return label

    def _trace_skip(self, reason: str) -> None:
        """被前置过滤挡掉的按键（不分配序号，只记原因）。"""
        logger.trace("nav[-] skip reason=%s", reason)

    def _trace_key(self, seq: int, event: QKeyEvent, widget: QWidget | None) -> None:
        """每次按键的入口行：键、修饰、焦点。"""
        if not logger.isEnabledFor(TRACE):
            return
        mods = [
            name for bit, name in (
                (Qt.KeyboardModifier.ControlModifier, "Ctrl"),
                (Qt.KeyboardModifier.AltModifier, "Alt"),
                (Qt.KeyboardModifier.ShiftModifier, "Shift"),
                (Qt.KeyboardModifier.MetaModifier, "Meta"),
            ) if event.modifiers() & bit
        ]
        focus = QApplication.focusWidget()
        # 可打印字符原样显示（区分大小写 / 中文输入法）；Esc / Tab / 退格
        # 这类控制字符换成人读的键名（Esc / Tab / Backspace）。
        raw_text = event.text()
        key_text = raw_text if raw_text and raw_text.isprintable() else (
            QKeySequence(event.keyCombination()).toString(
                QKeySequence.SequenceFormat.PortableText) or "?")
        logger.trace(
            "nav[%d] key=%r code=0x%x mods=%s focus=%s"
            " (receiver=%s, spontaneous=%s)",
            seq, key_text, int(event.key()), mods or "[]",
            self._describe(focus), self._describe(widget),
            event.spontaneous())

    def _handle_key(self, event, widget, *, key_code, seq: int) -> bool:
        """解析键位并分发；``widget=None`` 表示走兜底链。"""
        duplicate = self._held is not None and self._held == int(key_code)
        self._held = None
        if duplicate:
            logger.trace(
                "nav[%d] skip reason=duplicate-press key=0x%x", seq, key_code)
            return True

        if widget is not None and _is_editing(widget) \
                and not _has_command_modifiers(event):
            logger.trace(
                "nav[%d] miss reason=editing-widget focus=%s key=%r",
                seq, self._describe(widget), event.text())
            return False

        sequence = self._sequence_from_event(event)
        if sequence is None:
            logger.trace(
                "nav[%d] miss reason=unparsable key=%r", seq, event.text())
            return False
        consumed = self._dispatch(widget, sequence, seq=seq)
        if consumed:
            self._held = int(key_code)
        return consumed

    # ------------------------------------------------------------------ #
    # 上下文解析
    # ------------------------------------------------------------------ #
    def _dispatch(self, widget: QWidget | None, sequence: KeySequence,
                  *, seq: int) -> bool:
        """沿祖先链找上下文并执行命中的动作；返回是否消费。"""
        providers = list(self._providers(widget))
        if logger.isEnabledFor(TRACE):
            logger.trace(
                "nav[%d] chain=%s",
                seq, [self._describe(provider) for provider in providers] or ["<none>"])
        for provider in providers:
            context = self._context_of(provider)
            if context is None:
                continue
            # 先把「谁 / 用哪个模式命中的」抓成快照：动作执行后模式可能已经
            # 变了（例如 Esc 从整理态退回浏览态），日志要还原**命中当时**的现场。
            provider_label = self._describe(provider)
            mode = self._mode_of(provider)
            item = context.lookup(mode, sequence)
            if item is not None:
                step = sequence.chords[0]
                if is_navigation_step(step) and not item.claim_navigation:
                    logger.trace(
                        "nav[%d] miss reason=nav-key-not-claimed action=%s "
                        "provider=%s mode=%r",
                        seq, item.id, provider_label, mode)
                else:
                    outcome = self._invoke(item)
                    if outcome is None:
                        # 处理函数炸了也吞掉这个键：让它继续冒泡只会
                        # 在下一层再炸一次 / 触发别的动作。
                        logger.trace(
                            "nav[%d] hit action=%s provider=%s mode=%r "
                            "consumed=True (handler-error)",
                            seq, item.id, provider_label, mode)
                        return True
                    if outcome:
                        logger.trace(
                            "nav[%d] hit action=%s provider=%s mode=%r "
                            "consumed=True",
                            seq, item.id, provider_label, mode)
                        return True
                    logger.trace(
                        "nav[%d] miss reason=handler-false action=%s "
                        "provider=%s mode=%r",
                        seq, item.id, provider_label, mode)
            if context.absorb:
                logger.trace(
                    "nav[%d] miss reason=modal-absorbed ctx=%s mode=%r",
                    seq, context.name, mode)
                return False
        logger.trace("nav[%d] miss reason=no-match", seq)
        return False

    def _providers(self, widget: QWidget | None):
        """从 ``widget`` 向上产出「声明了操作入口」的对象。

        ``widget=None``（焦点为空）时只产出兜底链：当前浮层页 → 窗口根。
        """
        if widget is None:
            fallback = self._fallback_provider()
            if fallback is not None:
                yield fallback
                if fallback is not self.owner:
                    owner = self.owner
                    if owner is not None:
                        yield owner
            return
        node = widget
        owner = self.owner
        while node is not None:
            if callable(getattr(node, "navigation_context", None)):
                yield node
            if node is owner:
                break
            node = node.parentWidget()

    def _fallback_provider(self) -> QWidget | None:
        """焦点为空时的兜底：当前浮层页 → 窗口根。"""
        owner = self.owner
        if owner is None:
            return None
        overlay = getattr(owner, "overlay", None)
        if overlay is not None:
            try:
                if not overlay.is_blank():
                    page = overlay.currentWidget()
                    if page is not None:
                        return page
            except (AttributeError, RuntimeError):
                pass
        return owner

    def _context_of(self, provider: Any) -> "NavContext | None":
        """取提供者的上下文；失败只记日志，不打断其它层。"""
        try:
            return provider.navigation_context()
        except Exception:  # noqa: BLE001 - 单层坏了不扩散
            logger.exception(
                "nav: %s.navigation_context() failed",
                type(provider).__name__)
            return None

    @staticmethod
    def _mode_of(provider: Any) -> str | None:
        """提供者当前模式名（``navigation_mode`` 属性或方法）。"""
        mode = getattr(provider, "navigation_mode", None)
        if mode is None:
            return None
        if callable(mode):
            try:
                mode = mode()
            except Exception:  # noqa: BLE001 - 模式取不到 = 没有模式
                logger.exception(
                    "nav: %s.navigation_mode() failed",
                    type(provider).__name__)
                return None
        return str(mode) if mode is not None else None

    @staticmethod
    def _invoke(item: Any) -> bool | None:
        """执行动作；``None`` = 执行本身炸了（按键已消费，不乱冒泡）。"""
        try:
            return bool(item.handler())
        except Exception:  # noqa: BLE001 - 动作坏了不扩散
            logger.exception("nav: action %s handler failed", item.id)
            return None

    # ------------------------------------------------------------------ #
    # 判定
    # ------------------------------------------------------------------ #
    @staticmethod
    def _receiver_widget(watched: QObject) -> QWidget | None:
        """按键真正的接收控件：优先事件目标，其次当前焦点。"""
        if isinstance(watched, QWidget):
            return watched
        return QApplication.focusWidget()

    def _in_scope(self, widget: QWidget) -> bool:
        """按键是否发生在 ``owner`` 顶层窗口内（``owner=None`` 时全部放行）。"""
        owner = self.owner
        if owner is None:
            return True
        try:
            return widget.window() is owner
        except RuntimeError:  # pragma: no cover - 已销毁
            return False

    @staticmethod
    def _sequence_from_event(event: QKeyEvent) -> KeySequence | None:
        """``QKeyEvent`` → 单步 :class:`KeySequence`（和弦 / 纯修饰键返回 ``None``）。"""
        try:
            text = QKeySequence(event.keyCombination()).toString(
                QKeySequence.SequenceFormat.PortableText)
        except (TypeError, ValueError):  # pragma: no cover - Qt 版本差异
            return None
        if not text:
            return None
        try:
            sequence = KeySequence.parse(text)
        except InvalidKeySequence:
            logger.debug("nav: cannot parse key event %r; ignored", text)
            return None
        if len(sequence.chords) != 1:
            # 上下文表里允许声明和弦，但调度器只认单步键（和弦归绑定表）。
            return None
        return sequence


def install_navigation_dispatcher(
        app: QApplication,
        *,
        owner: QWidget | None = None,
        allow_synthetic: bool = False,
) -> NavigationDispatcher:
    """在 ``app`` 上装（或复用）唯一一个导航调度器；重复调用幂等。"""
    dispatcher = _INSTALLED.get(app)
    if dispatcher is None:
        dispatcher = NavigationDispatcher(
            app, owner=owner, allow_synthetic=allow_synthetic)
        dispatcher.install()
        _INSTALLED[app] = dispatcher
        logger.debug("nav: dispatcher installed")
    else:
        dispatcher.set_owner(owner)
    return dispatcher


def uninstall_navigation_dispatcher(app: QApplication) -> None:
    """摘掉调度器（测试用；生产退出时随应用一起销毁）。"""
    dispatcher = _INSTALLED.pop(app, None)
    if dispatcher is not None:
        dispatcher.uninstall()
        dispatcher.deleteLater()
