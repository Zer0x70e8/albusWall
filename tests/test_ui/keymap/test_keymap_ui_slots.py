# test_keymap_ui_slots: 界面动作 → 槽登记 → 键位装载（唯一的接线点）。

"""``ui/presenter/shortcuts.py`` 是「界面」与「键位表」之间**唯一**的接线点：
它把 :data:`UI_SLOTS` 里的命令登记成 :class:`~albuswall.ui.keymap.ShortcutSlot`，
然后让 ``shortcuts.ini`` 接管键位。

界面 boot（``ui/bootstrap.py`` 的 phase 5）只有一句
``install_ui_shortcuts(container)``——本模块就押这一句：

1. **全部命令都变成槽**（``len(UI_SLOTS)`` 条，id 与命令路径同形）；
2. **重复调用幂等**（``replace=True``，重复 boot 不会抛 ``DuplicateShortcutSlot``）；
3. **键位来自两份 ini**：配置里写了就以配置为准，没写就用槽的兜底键位；
4. **配置里显式解绑**（``[]``）时槽仍然存在、只是没有键（``unbound_slots``）。

处理函数在**触发时**才从容器取 presenter，所以没有 presenter 树（headless /
单测）时触发是静默 no-op —— 这里也钉住这一点。

本目录可以单独跑：

    pytest tests/test_ui/keymap
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def keymap():
    """延迟 import：不在收集期碰 ``albuswall.ui``（见 ``../conftest.py``）。"""
    from albuswall.ui import keymap as module

    return module


class _Container:
    """最小容器替身：只回答 ``get``（本模块只需要 ``shortcuts``）。"""

    def __init__(self, registry: Any) -> None:
        self._registry = registry

    def get(self, name: str) -> Any:
        if name == "shortcuts":
            return self._registry
        if name == "presenter":
            return None          # 没有界面 → 处理函数静默返回 False
        return None


@pytest.fixture
def shortcuts():
    """给 ``install_ui_shortcuts`` 用的干净注册表。"""
    registry = keymap().ShortcutRegistry()
    yield _Container(registry), registry
    registry.clear()


def test_all_ui_slots_are_registered(shortcuts) -> None:
    """界面 boot 的那一句：全部命令 → 槽。"""
    from albuswall.ui.presenter.shortcuts import UI_SLOTS, install_ui_shortcuts

    container, registry = shortcuts
    install_ui_shortcuts(container, load=False)

    assert len(registry.slots()) == len(UI_SLOTS)
    assert set(registry.slot_ids()) == {spec.command for spec in UI_SLOTS}


def test_installing_twice_is_idempotent(shortcuts) -> None:
    """重复 boot（换 presenter 树 / 测试反复 setup）不该抛重名。"""
    from albuswall.ui.presenter.shortcuts import install_ui_shortcuts

    container, registry = shortcuts
    install_ui_shortcuts(container, load=False)
    install_ui_shortcuts(container, load=False)
    assert len(registry.slots()) > 0


def test_load_takes_slot_defaults_when_config_is_silent(shortcuts) -> None:
    """随包默认表目前是空表（整份注释掉），键位全靠槽声明的兜底值。"""
    from albuswall.ui.presenter.shortcuts import UI_SLOTS, install_ui_shortcuts

    container, registry = shortcuts
    install_ui_shortcuts(container, load=True, strict=False)

    by_command = {spec.command: spec.default_keys for spec in UI_SLOTS}
    assert [str(key) for key in registry.keys_for("app.quit")] == list(
        by_command["app.quit"],
    )
    # 默认解绑的 8 条命令：槽在、键位空
    unbound = set(registry.unbound_slots())
    assert "window.album" in unbound
    assert "content.preview" in unbound


def test_config_overrides_slot_defaults(shortcuts, tmp_path: Path) -> None:
    """配置里出现的命令以配置为准（三层优先级的第二层）。"""
    from albuswall.ui.keymap import ShortcutConfig
    from albuswall.ui.presenter.shortcuts import install_ui_shortcuts

    defaults = tmp_path / "defaults" / "shortcuts.ini"
    defaults.parent.mkdir(parents=True)
    defaults.write_text(
        '[shortcuts]\napp.quit = ["Ctrl+Shift+Q"]\nwindow.album = ["Ctrl+1"]\n',
        encoding="utf-8",
    )
    container, registry = shortcuts
    install_ui_shortcuts(container, load=False)
    registry.load(ShortcutConfig(defaults_path=defaults, user_path=None),
                  strict=False)

    assert [str(key) for key in registry.keys_for("app.quit")] == ["Ctrl+Shift+Q"]
    assert [str(key) for key in registry.keys_for("window.album")] == ["Ctrl+1"]


def test_trigger_without_presenter_is_a_silent_noop(shortcuts) -> None:
    """没有界面（容器里没有 presenter）时触发返回 ``False``，不抛 ``KeyError``。"""
    from albuswall.ui.presenter.shortcuts import install_ui_shortcuts

    container, registry = shortcuts
    install_ui_shortcuts(container, load=True, strict=False)

    assert registry.trigger("Ctrl+Q") == (False,)
    assert registry.trigger("F11") == (False,)


def test_current_asset_commands_avoid_bare_widget_keys(shortcuts) -> None:
    """``asset.*`` 对「当前资产」下手，默认键位不能是空格 / 回车。

    空格在内容网格里是「快速预览」、在按钮上是「点击」——那是控件的键
    （``WIDGET_KEYS``）。所以 ``asset.favorite`` 用 ``Ctrl+D``，``asset.delete``
    用 ``Delete``（会被归一成 ``Del``）。
    """
    from albuswall.ui.presenter.shortcuts import install_ui_shortcuts

    container, registry = shortcuts
    install_ui_shortcuts(container, load=True, strict=False)

    assert [str(key) for key in registry.keys_for("asset.favorite")] == ["Ctrl+D"]
    assert [str(key) for key in registry.keys_for("asset.delete")] == ["Del"]
