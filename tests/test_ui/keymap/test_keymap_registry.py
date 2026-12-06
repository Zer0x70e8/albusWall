# test_keymap_registry: 槽 + 绑定表 + 两份 ini 的读写。

"""``ui/keymap/registry.py`` 是「注册」那一半（``qt_binder`` 是「接管按键」）。

它有三条不变量，本模块逐条押：

1. **两个方向都是一对多**：一个键 → 多个命令，一个命令 → 多个键；
2. **装载三层优先级**：用户表 > 随包默认表 > 槽装饰器声明的兜底键位；
3. **持久化只写差异**：与默认一致的条目从用户表删掉，用户表永远只存
   「和默认不一样的东西」。

配置全部走 :class:`~albuswall.ui.keymap.config.ShortcutConfig` 的显式路径
（``tmp_path`` 里的两份 ini），不碰用户的真实配置目录。

本目录可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 一份只写了三条命令的默认表（第一种写法：扁平数组）。
_DEFAULTS_INI = """\
[shortcuts]
app.quit        = ["Ctrl+Q"]
window.fullscreen = ["F11", "Ctrl+Shift+F"]
album.new       = ["Ctrl+N"]
"""


def keymap():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui import keymap as module

    return module


def write_ini(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def registry():
    """一个干净的注册表（不碰进程级单例）。"""
    reg = keymap().ShortcutRegistry()
    yield reg
    reg.clear()


@pytest.fixture
def config(tmp_path: Path):
    """读 ``tmp_path`` 里两份 ini 的配置对象（默认表存在、用户表可写）。"""
    defaults = write_ini(tmp_path / "defaults" / "shortcuts.ini", _DEFAULTS_INI)
    user = tmp_path / "user" / "shortcuts.ini"
    return keymap().ShortcutConfig(defaults_path=defaults, user_path=user)


# ---------------------------------------------------------------------------
# 一对多
# ---------------------------------------------------------------------------
def test_one_key_many_commands(registry) -> None:
    """一个键挂多个命令（合法能力，冲突报告会提示「大概率是手滑」）。"""
    registry.bind("Ctrl+W", "window.close", "viewer.close")
    assert registry.commands_for("Ctrl+W") == ("window.close", "viewer.close")
    conflicts = registry.conflicts()
    assert len(conflicts) == 1
    (keys, commands), = conflicts.items()
    assert str(keys) == "Ctrl+W"
    assert commands == ("window.close", "viewer.close")


def test_one_command_many_keys(registry) -> None:
    """一个命令挂多个键；``keys_for`` 按绑定表顺序回显。"""
    registry.bind_command("app.quit", ["Ctrl+Q", "Ctrl+Shift+Q"])
    assert [str(key) for key in registry.keys_for("app.quit")] == [
        "Ctrl+Q", "Ctrl+Shift+Q",
    ]


def test_bind_normalizes_keys_and_keeps_fixed_arguments(registry) -> None:
    """绑定记录带固定实参；键位在岸边规范化（``ctrl+,`` → ``Ctrl+,``）。"""
    registry.bind("ctrl+,", "app.settings", args=(1,), kwargs={"mode": "fit"})
    assert registry.args_for("app.settings") == (1,)
    assert registry.kwargs_for("app.settings") == {"mode": "fit"}
    assert str(registry.keys_for("app.settings")[0]) == "Ctrl+,"


def test_invoke_merges_fixed_and_explicit_arguments(registry) -> None:
    """``invoke`` 把配置里的固定实参放在前面，显式实参覆盖同名关键字。"""
    seen: dict[str, object] = {}

    @registry.slot("album.open", args=(3,), kwargs={"mode": "fit"})
    def open_album(index: int, *, mode: str = "fit") -> tuple[int, str]:
        seen["call"] = (index, mode)
        return index, mode

    assert registry.invoke("album.open", mode="fill") == (3, "fill")
    assert seen["call"] == (3, "fill")


def test_trigger_returns_handler_results(registry) -> None:
    """``trigger`` 按绑定表调用槽，返回各处理函数的返回值元组。"""
    registry.slot("demo.a", keys=["Ctrl+A"])(lambda: "a")
    registry.slot("demo.b", keys=["Ctrl+A"])(lambda: "b")
    registry.load(keymap().ShortcutConfig(defaults_path=None, user_path=None))
    assert registry.trigger("Ctrl+A") == ("a", "b")


def test_unregistered_slot_is_skipped_not_raised(registry) -> None:
    """占位绑定（命令还没实现 / 插件没加载）不该炸掉事件循环。"""
    registry.bind("Ctrl+X", "nothing.here")
    registry.load(keymap().ShortcutConfig(defaults_path=None, user_path=None))
    assert registry.trigger("Ctrl+X") == ()


# ---------------------------------------------------------------------------
# 装载：三层优先级 + 坏条目
# ---------------------------------------------------------------------------
def test_load_prefers_user_file_over_defaults(registry, config) -> None:
    """用户表按**命令**整条覆盖默认表（用户写 ``[]`` 就是解绑）。"""
    config.save({"app.quit": "Ctrl+Shift+Q", "album.new": []})
    registry.load(config)
    table = {str(key): commands for key, commands in registry.bindings().items()}

    assert "Ctrl+Q" not in table          # 被用户表整条覆盖掉
    assert table["Ctrl+Shift+Q"] == ("app.quit",)
    assert table["F11"] == ("window.fullscreen",)
    assert "Ctrl+N" not in table          # album.new 被显式解绑


def test_load_falls_back_to_slot_defaults(registry, config) -> None:
    """配置里没出现的命令，用槽声明里的兜底键位补位。"""
    registry.slot("app.help", keys=["F1"])(lambda: True)
    registry.load(config)
    assert [str(key) for key in registry.keys_for("app.help")] == ["F1"]


def test_load_skips_bad_entries_unless_strict(registry, tmp_path: Path) -> None:
    """坏键位：``strict=False`` 只记 warning，``strict=True`` 抛异常。"""
    config = keymap().ShortcutConfig(
        defaults_path=write_ini(
            tmp_path / "d" / "shortcuts.ini",
            '[shortcuts]\napp.quit = ["Ctrl+NotAKey"]\nwindow.close = ["Ctrl+W"]\n',
        ),
        user_path=None,
    )
    registry.load(config, strict=False)
    assert [str(key) for key in registry.keys_for("window.close")] == ["Ctrl+W"]

    with pytest.raises(keymap().ShortcutConfigError):
        registry.load(config, strict=True)


def test_load_is_a_full_reload(registry, config) -> None:
    """``load`` 是整表重载：导入期手写的绑定会被清空。"""
    registry.bind("Ctrl+Alt+9", "stale.command")
    registry.load(config)
    assert "stale.command" not in registry.commands()


def test_unbound_slots_reports_missing_bindings(registry, config) -> None:
    """没被任何键位指过来的槽——诊断「忘了配一行」用。"""
    registry.slot("app.ghost")(lambda: True)
    registry.load(config)
    assert registry.unbound_slots() == ("app.ghost",)


# ---------------------------------------------------------------------------
# 持久化：只写差异
# ---------------------------------------------------------------------------
def test_persist_writes_only_differences(registry, config) -> None:
    """改过一个命令 → 用户表里只有那一条；其余仍走默认。"""
    registry.slot("album.new")(lambda: True)
    registry.slot("app.quit")(lambda: True)
    registry.load(config)
    registry.bind_command("album.new", "Ctrl+M")

    path = registry.persist()
    assert path == config.user_path
    text = path.read_text(encoding="utf-8")
    assert "album.new" in text
    assert "app.quit" not in text      # 与默认一致 → 不写
    assert "Ctrl+M" in text


def test_persist_drops_entries_that_went_back_to_default(registry, config) -> None:
    """改回默认 = 从用户表删掉那一行（用户表永远只存差异）。"""
    config.save({"app.quit": "Ctrl+Shift+Q"})
    registry.slot("app.quit")(lambda: True)
    registry.load(config)
    assert "app.quit" in config.user_path.read_text(encoding="utf-8")

    registry.bind_command("app.quit", "Ctrl+Q")
    registry.persist()
    assert "app.quit" not in config.user_path.read_text(encoding="utf-8")


def test_persist_does_not_unbind_untouched_defaults(registry, config) -> None:
    """没 ``load`` 过的命令不会因为「当前键位为空」被写回去（那会关掉默认表）。"""
    registry.load(config)
    registry.bind_command("album.new", "Ctrl+M")
    registry.persist()

    text = config.user_path.read_text(encoding="utf-8")
    assert "album.new" in text
    assert "window.fullscreen" not in text


# ---------------------------------------------------------------------------
# 清理
# ---------------------------------------------------------------------------
def test_clear_empties_slots_bindings_and_arguments(registry) -> None:
    """``clear()`` 是测试辅助：槽 / 绑定 / 实参一起清。"""
    registry.slot("app.quit", keys=["Ctrl+Q"], args=(1,))(lambda index: index)
    registry.clear()
    assert registry.slots() == ()
    assert registry.bindings() == {}
    assert registry.args_for("app.quit") == ()
    assert len(registry) == 0


def test_duplicate_slot_needs_replace(registry) -> None:
    """两个插件抢同一个命令名：默认报错，``replace=True`` 才覆盖。"""
    module = keymap()
    registry.slot("app.quit")(lambda: None)
    with pytest.raises(module.DuplicateShortcutSlot):
        registry.slot("app.quit")(lambda: None)
    registry.slot("app.quit", replace=True)(lambda: 1)
    assert registry.command_handler("app.quit")() == 1
