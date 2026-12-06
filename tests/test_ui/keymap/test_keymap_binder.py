# test_keymap_binder: 真实按键 → 槽（Qt 事件层）。

"""``ui/keymap/qt_binder.py`` 是唯一碰 ``QKeyEvent`` 的模块。模块 docstring
里的七条规则，能在离屏 Qt 上验证的是这些：

=====================================  =====================================
规则                                    断言
=====================================  =====================================
1. 只处理自发 ``KeyPress``              自动重复 / 纯修饰键不算按键
4. 导航键永不接管                       Tab / 方向键 / Esc 交给控件
5. 文本输入让渡无修饰键                 焦点在 QLineEdit 时裸 ``G`` 不进绑定
5. ``keymap_passthrough`` 让渡控件键    空格归控件，其余键照常进绑定
6. 只吞能触发的键                       占位绑定不改变键盘行为
7. 和弦：先等超时再退化                 ``G`` 与 ``G, G`` 并存
=====================================  =====================================

用法约定：用例**直接调** ``ShortcutBinder.eventFilter``，而不是
``QApplication.sendEvent``——``sendEvent`` 的返回值是「事件被接受」，不是
「过滤器拦住了」；而「拦住」正是这一层唯一的产出（返回 ``True`` = 这个键不再
向下传给控件）。``allow_synthetic=True`` 是测试专用开关：生产默认只认平台进来
的事件，避免把 ``activation_keys`` 合成出来的空格再触发一遍。

本目录可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QLineEdit, QWidget

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

#: 和弦两键之间的等待：测试里调短，别真等 1.2 秒。
CHORD_TIMEOUT_MS = 100

#: 跑事件循环等超时的时长（比 CHORD_TIMEOUT_MS 宽松，机器慢也不抖）。
TIMEOUT_WAIT_MS = 400

#: 装好 binder 之后先空转一会儿，把「窗口激活 / 应用状态变化」这类噪声事件冲掉。
#:
#: 离屏平台在事件循环**第一次**跑起来时会补发 ``ApplicationStateChange``，而
#: binder 收到它就 ``reset()``（切走窗口时正在按的和弦作废，这是正确行为）。
#: 不先冲掉，用例里「先按下、再等超时」的前缀会被这次噪声清掉，看起来像
#: 「超时没触发」。
SETTLE_MS = 60


def keymap():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui import keymap as module

    return module


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
@pytest.fixture
def hits() -> list[str]:
    """被触发过的命令记录。"""
    return []


def _recorder(hits: list[str], command: str):
    """造一个「记一笔并返回 True」的处理函数。"""

    def handler() -> bool:
        hits.append(command)
        return True

    return handler


@pytest.fixture
def registry(hits):
    """登记几条带哨兵的命令；命中时把命令名记进 ``hits``。"""
    reg = keymap().ShortcutRegistry()
    for command, keys in (
            ("demo.g", ["G"]),
            ("demo.gg", ["G, G"]),
            ("demo.enter", ["Enter"]),
            ("demo.f5", ["F5"]),
            ("demo.ctrl_d", ["Ctrl+D"]),
            ("demo.space", ["Space"]),
    ):
        reg.slot(command, keys=keys)(_recorder(hits, command))
    reg.load(keymap().ShortcutConfig(defaults_path=None, user_path=None))
    yield reg
    reg.clear()


@pytest.fixture
def window(qapp, ensure_visible):
    """获得焦点的顶层窗口（binder 的作用域窗口）。

    ``show()`` 走 ``ensure_visible``：界面层在测试里不自己显示，而这里需要的
    是**真的可见且获得焦点**的窗口（快捷键与命中测试的前提）。
    """
    widget = QWidget()
    ensure_visible(widget)
    widget.activateWindow()
    widget.setFocus()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()


@pytest.fixture
def binder(qapp, registry, window):
    """装在 ``QApplication`` 上的真实 binder（用例结束摘掉）。"""
    instance = keymap().ShortcutBinder(
        registry,
        owner=window,
        chord_timeout_ms=CHORD_TIMEOUT_MS,
        allow_synthetic=True,
    )
    instance.install()
    # 冲掉离屏平台的激活噪声（见 SETTLE_MS 的注释）
    pump(qapp, SETTLE_MS)
    yield instance
    instance.uninstall()


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def dispatch(
        binder,
        target,
        key,
        modifiers=Qt.KeyboardModifier.NoModifier,
        *,
        text: str = "",
        auto_repeat: bool = False,
) -> bool:
    """发一次「按下 + 松开」，返回过滤器**是否消费掉**这次按键。

    ``KeyRelease`` 是必须的：binder 用它清「同一次按下的重复投递」记录
    （``_held``），真实键盘一定会有。
    """
    consumed = binder.eventFilter(
        target,
        QKeyEvent(
            QEvent.Type.KeyPress, int(key), modifiers,
            text, auto_repeat,
        ),
    )
    binder.eventFilter(
        target, QKeyEvent(QEvent.Type.KeyRelease, int(key), modifiers),
    )
    return consumed


def pump(qapp, ms: int) -> None:
    """跑一段事件循环（让 ``QTimer`` 到点 / 冲掉平台噪声事件）。"""
    from PySide6.QtCore import QEventLoop

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    qapp.processEvents()


# ---------------------------------------------------------------------------
# 单键 / 修饰键组合
# ---------------------------------------------------------------------------
def test_single_key_fires_and_is_consumed(binder, window, hits) -> None:
    """命中绑定的键要被消费（否则同一个键还会落到控件上）。"""
    assert dispatch(binder, window, Qt.Key.Key_F5) is True
    assert hits == ["demo.f5"]


def test_modifier_combination_fires(binder, window, hits) -> None:
    assert dispatch(
        binder, window, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier,
    ) is True
    assert hits == ["demo.ctrl_d"]


def test_auto_repeat_is_ignored(binder, window, hits) -> None:
    """按住不放产生的自动重复不算一次次按键。"""
    assert dispatch(binder, window, Qt.Key.Key_F5, auto_repeat=True) is False
    assert hits == []


def test_bare_modifier_press_is_not_a_key(binder, window, hits) -> None:
    """按下 Ctrl 本身不触发任何东西（否则每个组合键都会先打一枪）。"""
    assert dispatch(
        binder, window, Qt.Key.Key_Control,
        Qt.KeyboardModifier.ControlModifier,
    ) is False
    assert hits == []


# ---------------------------------------------------------------------------
# 和弦：先等超时，再退化成短键位
# ---------------------------------------------------------------------------
def test_chord_fires_without_waiting(binder, window, hits) -> None:
    """``G, G`` 两下 G 立刻触发和弦，不用等超时。"""
    assert dispatch(binder, window, Qt.Key.Key_G) is True
    assert hits == []                      # 第一下只是前缀
    assert binder.pending == ("G",)

    assert dispatch(binder, window, Qt.Key.Key_G) is True
    assert hits == ["demo.gg"]
    assert binder.pending == ()


def test_short_key_degrades_after_timeout(qapp, binder, window, hits) -> None:
    """``G`` 既是完整键位又是 ``G, G`` 的前缀：先等，超时才触发短的。"""
    assert dispatch(binder, window, Qt.Key.Key_G) is True
    assert hits == []                      # 不能立刻触发短的
    pump(qapp, TIMEOUT_WAIT_MS)
    assert hits == ["demo.g"]


def test_navigation_key_cancels_pending_chord(binder, window, hits) -> None:
    """和弦进行中按 Esc：放弃前缀，Esc 照常交给控件。"""
    assert dispatch(binder, window, Qt.Key.Key_G) is True
    assert binder.pending == ("G",)

    assert dispatch(binder, window, Qt.Key.Key_Escape) is False
    assert binder.pending == ()
    assert hits == []                      # Esc 没绑定，也不该补触发 G


def test_reset_drops_pending_prefix(qapp, binder, window, hits) -> None:
    """切走窗口 / 显式 ``reset()`` 之后不能把前缀接上。"""
    assert dispatch(binder, window, Qt.Key.Key_G) is True
    binder.reset()
    assert binder.pending == ()
    pump(qapp, TIMEOUT_WAIT_MS)
    assert hits == []


# ---------------------------------------------------------------------------
# 键身份：小键盘回车与主回车落到同一条绑定
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_spellings_hit_the_same_slot(binder, window, hits, key) -> None:
    """主回车与（小键盘）回车是两把不同的键，但算同一个身份。"""
    assert dispatch(binder, window, key) is True
    assert hits == ["demo.enter"]


# ---------------------------------------------------------------------------
# 让渡：导航键 / 文本输入 / keymap_passthrough
# ---------------------------------------------------------------------------
def test_navigation_keys_are_left_to_the_widget(binder, window, hits) -> None:
    """即使绑了 Tab / 方向键，binder 也不接管（焦点链归 Qt）。"""
    binder.registry.bind_command("demo.f5", "Tab")
    binder.registry.bind_command("demo.f5", "Left")

    assert dispatch(binder, window, Qt.Key.Key_Tab) is False
    assert dispatch(binder, window, Qt.Key.Key_Left) is False
    assert hits == []


def test_text_input_keeps_bare_keys(
        qapp, ensure_visible, binder, window, hits) -> None:
    """焦点在文本输入里：无修饰键是打字，修饰键组合照常触发。"""
    edit = QLineEdit(window)
    ensure_visible(edit)
    edit.setFocus()
    qapp.processEvents()

    assert dispatch(binder, edit, Qt.Key.Key_G, text="G") is False
    assert hits == []                      # 打进去的是字母 G，不是快捷键

    # 字符真的落进输入框（说明按键没被吞掉）
    qapp.sendEvent(edit, QKeyEvent(
        QEvent.Type.KeyPress, int(Qt.Key.Key_G),
        Qt.KeyboardModifier.NoModifier, "G",
    ))
    assert edit.text() == "G"

    assert dispatch(
        binder, edit, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier,
    ) is True
    assert hits == ["demo.ctrl_d"]


def test_passthrough_widget_keeps_widget_keys(
        qapp, ensure_visible, binder, window, hits) -> None:
    """声明 ``keymap_passthrough`` 的控件自己吃掉空格（按钮 / 网格预览）。"""
    grid = QWidget(window)
    grid.setProperty("keymap_passthrough", True)
    ensure_visible(grid)
    grid.setFocus()
    qapp.processEvents()

    assert dispatch(binder, grid, Qt.Key.Key_Space) is False
    assert hits == []                      # 空格归控件

    assert dispatch(binder, grid, Qt.Key.Key_F5) is True
    assert hits == ["demo.f5"]             # 其它键照常进绑定表


# ---------------------------------------------------------------------------
# 只吞能触发的键
# ---------------------------------------------------------------------------
def test_placeholder_binding_does_not_swallow_keys(binder, window, hits) -> None:
    """绑到「还没实现的命令」的键必须原样放行，否则界面键盘行为会变。"""
    binder.registry.bind("F2", "not.implemented.yet")
    assert dispatch(binder, window, Qt.Key.Key_F2) is False
    assert hits == []
