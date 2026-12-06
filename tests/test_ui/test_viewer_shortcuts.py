# test_viewer_shortcuts: 详情页键位 = [viewer] 配置值，由 presenter 装成 QShortcut。

"""这条线刻意**不走** ``shortcuts.ini`` + ``ShortcutRegistry`` 那套绑定表：

===================================  ======================================
旧的「命令 → 槽」表                  详情页现在这条路
===================================  ======================================
键位写在 ``shortcuts.ini``（文本）    ``config.ini`` 的 ``[viewer]`` 段
解析成 ``KeySequence``               读值即类型（``SingleKey`` / ``Shortcut``
                                     / ``KeyChord``，见 ``value_types``）
全局 binder 派发到槽                  presenter 自己 ``QShortcut`` → 方法
===================================  ======================================

所以这里押四件事：

1. 声明在 presenter 里（``ViewerConf``），键位就是配置值，默认值来自
   ``configue.bootstrap.VIEWER_KEY_DEFAULTS``（与提前声明共享同一份）；
2. ``configured_key_bindings`` 的三条规矩：空值不绑、坏值跳过、同键只留第一个；
3. ``install_key_shortcuts`` 装出来的是**窗口级** ``QShortcut``，激活即调方法；
4. 生命周期：``on_start`` 装、``on_stop`` 拆，重启不叠加。

``DefaultNamespace`` 每个用例前都被清空（``tests/conftest.py``），而
``@configclass`` 只在模块 import 时跑一次，所以用例自己要重新登记行。
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    ConfigItem,
    DefaultNamespace,
    get_item,
    register_file,
    register_item,
)
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    VIEWER_KEY_DEFAULTS,
    VIEWER_SECTION,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


#: 初始焦点在中间那张，翻一页就会动。
ALBUM = ("u-1", "u-2", "u-3")


@pytest.fixture
def viewer_rows() -> None:
    """把 ``[viewer]`` 的行与三种键位类型备好（幂等，两种顺序都成立）。

    ``DefaultNamespace`` 每个用例前都被清空，而 ``@configclass`` 只在模块 import
    时跑一次 —— 但第一次 import 界面包也可能就发生在这一例里（那时声明表是空
    的），所以这里不能假设「行一定不在」：有就留着，没有才登记。
    """
    from albuswall.ui.keymap import register_key_value_types

    register_key_value_types(DefaultNamespace)

    register_file(DefaultNamespace, CONFIG_FILE_NAME, force=True)
    for name, text in VIEWER_KEY_DEFAULTS:
        path = (VIEWER_SECTION, name)
        if get_item(DefaultNamespace, CONFIG_FILE_NAME, path) is not None:
            continue
        register_item(
            DefaultNamespace,
            ConfigItem(
                path=path,
                file=CONFIG_FILE_NAME,
                annotation="KeyBinding",       # 与 declare_config / ViewerConf 一致
                default=text,
            ),
        )


@pytest.fixture
def viewer(viewer_rows, qapp, monkeypatch):
    """接好视图、没有服务的详情页 presenter（与 ``test_viewer_navigation`` 同款）。"""
    from albuswall.core.container import Container
    from albuswall.ui.presenter import viewer_presenter as viewer_module
    from albuswall.ui.presenter.viewer_presenter import (
        ViewerContext,
        ViewerPresenter,
    )
    from albuswall.ui.window.window import Window

    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)

    window = Window()
    window.resize(800, 600)
    window.overlay.setCurrentWidget(window.detail)
    presenter = ViewerPresenter(Container(), window=window)
    presenter.on_start()
    presenter._nav_uuids = list(ALBUM)
    presenter._ctx = ViewerContext(album_uuid="album", current_asset_uuid="u-2")
    window.detail.set_navigation_items(
        [(uuid, None) for uuid in ALBUM], current="u-2"
    )
    yield presenter
    window.overlay.show_blank()
    window.deleteLater()


def configured() -> dict[str, str]:
    """约定键位：``{方法名: 键位文本}``（取自共享的默认表）。"""
    from albuswall.ui.presenter.viewer_presenter import KEY_ACTIONS

    return {method: dict(VIEWER_KEY_DEFAULTS)[field] for field, method in KEY_ACTIONS}


# ===========================================================================
# 声明：presenter 自己的 configclass
# ===========================================================================

def test_the_declaration_reads_typed_values(viewer_rows):
    from albuswall.ui.keymap import Shortcut
    from albuswall.ui.presenter.viewer_presenter import ViewerConf

    conf = ViewerConf()

    assert isinstance(conf.next_asset, Shortcut)         # 读值即类型，不是文本
    assert conf.next_asset.to_text() == "Ctrl+Alt+N"
    assert conf.zoom_in.to_text() == "Ctrl++"


def test_the_presenter_declares_the_same_defaults_as_the_early_one(viewer_rows):
    """两处声明共享 ``VIEWER_KEY_DEFAULTS``：默认值漂移会是 ``RedeclarationError``。"""
    from albuswall.ui.presenter.viewer_presenter import KEY_ACTIONS, ViewerConf

    conf = ViewerConf()
    for field, _method in KEY_ACTIONS:
        assert getattr(conf, field).to_text() == dict(VIEWER_KEY_DEFAULTS)[field]


def test_the_section_is_declared_before_the_first_load(tmp_path):
    """``declare_config`` 就把 ``[viewer]`` 声明好了：用户文件里的键位不会被跳过。"""
    from albuswall.configue import get_item, load, new_namespace
    from albuswall.configue.bootstrap import declare_config

    (tmp_path / "config.ini").write_text(
        "[viewer]\nnext_asset = Alt+Right\n", encoding="utf-8"
    )
    namespace = new_namespace()
    declare_config(namespace, base=tmp_path)

    item = get_item(namespace, CONFIG_FILE_NAME, (VIEWER_SECTION, "next_asset"))
    # 注解是「一组键位」（一对多）：一个动作可以挂多个键
    assert item is not None and item.annotation == "KeyBindings"

    assert load(namespace, "config.ini") == 1            # 不是 0（没有被当成未声明）


# ===========================================================================
# configured_key_bindings：空值 / 坏值 / 重复
# ===========================================================================

class _Conf:
    """最小配置替身：字段名 → 值（值是文本或已解析的键位）。"""

    def __init__(self, **fields) -> None:
        self.__dict__.update(fields)


def test_every_configured_key_maps_to_its_method(viewer_rows):
    from albuswall.ui.presenter.viewer_presenter import configured_key_bindings

    bindings = dict(
        (method, binding.to_text()) for binding, method in configured_key_bindings()
    )

    assert bindings == configured()


def test_a_blank_value_means_unbound():
    from albuswall.ui.presenter.viewer_presenter import configured_key_bindings

    conf = _Conf(zoom_in="", zoom_out="  ")              # 两种空白都算「不绑」
    for field, _method in _fields():
        if field not in ("zoom_in", "zoom_out"):
            setattr(conf, field, "")

    assert configured_key_bindings(conf) == ()


def test_a_bad_value_is_skipped_not_raised(caplog):
    from albuswall.ui.presenter.viewer_presenter import configured_key_bindings

    conf = _Conf(**{field: "" for field, _method in _fields()})
    conf.next_asset = "Ctrl+Banana"                      # Qt 不认
    conf.previous_asset = "Ctrl+Alt+P"

    bindings = configured_key_bindings(conf)

    assert [method for _binding, method in bindings] == ["previous_asset"]
    assert "is not a usable key" in caplog.text


def test_the_same_key_twice_keeps_the_first(caplog):
    from albuswall.ui.presenter.viewer_presenter import configured_key_bindings

    conf = _Conf(**{field: "" for field, _method in _fields()})
    conf.next_asset = "Ctrl+Alt+N"
    conf.previous_asset = "Ctrl+Alt+N"                   # 重复

    bindings = configured_key_bindings(conf)

    assert [method for _binding, method in bindings] == ["next_asset"]
    assert "bound to both" in caplog.text


def _fields():
    from albuswall.ui.presenter.viewer_presenter import KEY_ACTIONS

    return KEY_ACTIONS


# ===========================================================================
# install_key_shortcuts：窗口级 QShortcut
# ===========================================================================

def test_the_installer_builds_window_shortcuts(qapp):
    from PySide6.QtCore import Qt

    from albuswall.ui.keymap import Shortcut
    from albuswall.ui.presenter.viewer_presenter import install_key_shortcuts
    from albuswall.ui.window.window import Window

    fired: list[str] = []
    window = Window()
    shortcuts = install_key_shortcuts(
        window,
        [
            (Shortcut.from_text("Ctrl+Alt+N"), lambda: fired.append("next")),
            (Shortcut.from_text("Ctrl+Alt+P"), lambda: fired.append("prev")),
        ],
    )

    assert [sc.key().toString() for sc in shortcuts] == ["Ctrl+Alt+N", "Ctrl+Alt+P"]
    assert all(
        sc.context() is Qt.ShortcutContext.WindowShortcut for sc in shortcuts
    )

    shortcuts[0].activated.emit()

    assert fired == ["next"]
    window.deleteLater()


# ===========================================================================
# presenter 生命周期：装、触发、拆
# ===========================================================================

def test_the_presenter_installs_one_shortcut_per_configured_key(viewer):
    installed = {sc.key().toString() for sc in viewer._shortcuts}

    assert installed == set(configured().values())
    assert len(viewer._shortcuts) == len(configured())


def test_the_next_key_actually_navigates(viewer):
    text = configured()["next_asset"]
    shortcut = next(sc for sc in viewer._shortcuts if sc.key().toString() == text)

    shortcut.activated.emit()

    assert viewer.current_asset_uuid == "u-3"            # 真的翻页了
    assert viewer.position == (2, 3)


def test_a_key_pressed_while_the_detail_page_is_closed_is_a_no_op(viewer):
    viewer.close()
    shortcut = next(
        sc for sc in viewer._shortcuts
        if sc.key().toString() == configured()["next_asset"]
    )

    shortcut.activated.emit()                            # 守卫在方法里：no-op

    assert viewer.current_asset_uuid is None


def test_stopping_releases_the_shortcuts(viewer):
    viewer.on_stop()

    assert viewer._shortcuts == []


def test_restarting_does_not_stack_shortcuts(viewer):
    before = len(viewer._shortcuts)

    viewer.reload_shortcuts()

    assert len(viewer._shortcuts) == before              # 旧的先拆掉
