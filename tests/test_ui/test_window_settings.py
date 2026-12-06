# test_window_settings: the UI's one write path, and what it spells for a row
# that lives at the file's top level.

"""``albuswall.ui.window.settings`` 的写回语义：三种键拼法都认，**无段**的裸键
也认，并且它落盘时用的是「文件顶层那一行」而不是一个 ``[]`` 段。

回归点：``@configclass(file, "")`` 声明的是文件顶层（没有段），而 UI 的写入口
曾经只认两段拼法 —— 一段的键被当成「不认识的拼写」，或者（更早）拼成
``("", key)`` 让 INI 写回器在文件末尾造出一个 ``[]`` 段。段名没有空的，所以
这两种都不是那份文件里该有的东西。
"""

from __future__ import annotations

import pytest

from albuswall.configue import configclass, registry_config, setup_config
from albuswall.configue.bootstrap import CONFIG_FILE_NAME, UI_FILE
from albuswall.core import Container

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def empty_headers(text: str) -> list[int]:
    """行号：写成空段头的那些行（``[]``）。段名没有空的，所以一处都不该有。

    ``[]`` 也出现在注释里（``Write "" or [] to unbind``），所以只认整行。
    """
    return [
        number
        for number, line in enumerate(text.splitlines(), start=1)
        if line.strip() == "[]"
    ]


@pytest.fixture
def ui_path(tmp_path):
    """偏好文件 ``ui.ini`` 的落点（与 ``config`` 夹具同一个配置目录）。"""
    return tmp_path / "config" / UI_FILE


@pytest.fixture
def config(tmp_path):
    """一个装好配置门面的容器（``default`` 命名空间 = ``config.ini`` + ``ui.ini``）。

    ``[ui]`` 声明挂在**偏好文件**上：它才是真值所在（主配置里那条 ``[ui]``
    theme 是插值镜像，见 ``configue.bootstrap.UI_MIRROR_ITEMS``）。
    """
    # 声明必须早于 phase 1 的读盘：配置器只填充已声明的行。
    @configclass(CONFIG_FILE_NAME, "")
    class RootConf:
        debug: bool = False

    @configclass(UI_FILE, ("ui",))
    class UiConf:
        theme: str = "default"

    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    facade = setup_config(container)
    return facade, tmp_path / "config" / CONFIG_FILE_NAME


def test_a_sectionless_name_is_a_one_part_path(config):
    """``"debug"`` → ``("debug",)``；空段名被折掉，空拼法不算一条设置。"""
    from albuswall.ui.window import settings as window_settings

    assert window_settings._split_setting_key("debug") == ("debug",)
    assert window_settings._split_setting_key("ui.theme") == ("ui", "theme")
    assert window_settings._split_setting_key(("ui", "theme")) == ("ui", "theme")
    assert window_settings._split_setting_key("[ui]theme") == ("ui", "theme")
    assert window_settings._split_setting_key("") is None
    assert window_settings._split_setting_key(()) is None
    assert window_settings._split_setting_key(("", "debug")) == ("debug",)
    assert window_settings._split_setting_key("[]debug") == ("debug",)


def test_a_sectionless_node_is_spelled_without_brackets(config):
    """报告文本里无段的行就是 ``debug``，不是 ``[]debug``。"""
    from albuswall.ui.window import settings as window_settings

    assert window_settings._node_text(("debug",)) == "debug"
    assert window_settings._node_text(("ui", "theme")) == "[ui]theme"


def test_writing_a_sectionless_row_goes_to_the_file_top(config):
    """回写落在文件顶层（第一个段之前），不新增一个 ``[]`` 段。"""
    from albuswall.ui.window import settings as window_settings

    facade, path = config
    before = path.read_text(encoding="utf-8")

    report = window_settings.update_settings({"debug": True}, config=facade)

    assert report["ok"] is True, report
    assert report["written"] == ["debug"]

    after = path.read_text(encoding="utf-8")
    assert empty_headers(after) == []
    assert "debug = True" in after
    # 顶层那一行在第一个段头之前。
    assert after.index("debug = True") < after.index("[")

    # 再写一次：同一行被就地替换，而不是又加一行。
    facade.reload()
    assert window_settings.update_settings({"debug": False}, config=facade)["ok"]
    rows = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("debug")
    ]
    assert rows == ["debug = False"]
    assert before != path.read_text(encoding="utf-8")


def test_a_sectionless_value_already_in_the_file_is_patched_in_place(config):
    """文件里本来就有这一行（无段），改它不搬位置、不改段结构。"""
    from albuswall.ui.window import settings as window_settings

    facade, path = config
    text = path.read_text(encoding="utf-8")
    path.write_text(f"debug = false\n{text}", encoding="utf-8")
    facade.reload()

    report = window_settings.update_settings({"debug": True}, config=facade)

    assert report["ok"] is True, report
    written = path.read_text(encoding="utf-8")
    assert written.startswith("debug = True\n")
    assert empty_headers(written) == []


# ---------------------------------------------------------------------------
# 注解写成文本（``from __future__ import annotations``）：写回照样通
# ---------------------------------------------------------------------------
# 现实里声明都在带 future import 的模块里，于是注解以文本到达配置器
# （``'int | None'`` / ``'Dict[str, int]'``）。设置页填一格就是一条 ``convert``，
# 所以"文本写法"必须和对象写法走同一条路 —— 否则页面上的格子是通的、值却写不
# 回去（这正是 P1 的六项）。

@pytest.fixture
def optional_config(tmp_path):
    """声明了**文本**复合注解的一行设置（本地声明，注解因为 future import 是文本）。"""
    from typing import Dict

    @configclass(CONFIG_FILE_NAME, ("task",))
    class TaskConf:
        max_concurrency: int | None = None
        specs: Dict[str, int] = {}

    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    facade = setup_config(container)
    return facade, tmp_path / "config" / CONFIG_FILE_NAME


def test_an_optional_number_annotation_as_text_is_writable(optional_config):
    from albuswall.ui.window import settings as window_settings

    facade, path = optional_config

    report = window_settings.update_settings(
        {"task.max_concurrency": "8"}, config=facade,
    )

    assert report["ok"] is True, report
    assert "max_concurrency = 8" in path.read_text(encoding="utf-8")


def test_a_container_annotation_as_text_is_writable(optional_config):
    """容器格子在页面上只读，但**写入口**照样收 JSON —— 命令行改得动。"""
    from albuswall.ui.window import settings as window_settings

    facade, _ = optional_config

    report = window_settings.update_settings(
        {"task.specs": '{"small": 96}'}, config=facade,
    )

    assert report["ok"] is True, report


# ===========================================================================
# 设置为默认 / 重设：同一入口的另外两种写法
# ===========================================================================

def section_rows(text: str, section: str) -> dict[str, str]:
    """某个段里的 ``键 -> 值``（注释行不算；段开头的顶层不算）。"""
    rows: dict[str, str] = {}
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1]
            continue
        if current != section or not stripped or stripped[0] in "#;":
            continue
        key, _, value = stripped.partition("=")
        rows[key.strip()] = value.strip()
    return rows


def test_set_as_default_deletes_the_line_from_the_file(config, ui_path):
    """``defaults=[键]``：文件里那一行删掉 —— "没有配置就是取默认"。

    ``[ui]`` 住在偏好文件 ``ui.ini`` 里（主配置那条同名行是插值镜像，不落盘）。
    """
    from albuswall.ui.window import settings as window_settings

    facade, path = config
    assert window_settings.update_settings({"ui.theme": "dark"}, config=facade)["ok"]
    assert section_rows(ui_path.read_text(encoding="utf-8"), "ui")["theme"] == "dark"

    report = window_settings.update_settings(
        {}, defaults=["ui.theme"], config=facade)

    assert report["ok"] is True, report
    assert report["applied"] == ["[ui]theme"]
    assert report["changes"][0]["mode"] == "default"
    after = ui_path.read_text(encoding="utf-8")
    assert "theme" not in section_rows(after, "ui")           # 键和行一起没了
    assert empty_headers(after) == []
    # 主配置里别的段不受影响（``[path] theme`` 是另一条设置，仍在主配置里）。
    main_after = path.read_text(encoding="utf-8")
    assert section_rows(main_after, "path")["theme"]
    assert facade.get_namespace("default").config_items      # 声明本身还在


def test_reset_writes_the_declared_default_as_a_value(config, ui_path):
    """``resets=[键]``：默认值当成当前值写进去 —— 那一行还在，值是默认值。"""
    from albuswall.ui.window import settings as window_settings

    facade, _path = config
    window_settings.update_settings({"ui.theme": "dark"}, config=facade)

    report = window_settings.update_settings({}, resets=["ui.theme"], config=facade)

    assert report["ok"] is True, report
    assert report["changes"][0]["mode"] == "reset"
    rows = section_rows(ui_path.read_text(encoding="utf-8"), "ui")
    assert rows["theme"] == "default"                 # 声明默认值，不是 dark


def test_the_two_ways_leave_the_row_in_different_states(config):
    """同一行：``defaults`` 让它"被设为默认"，``resets`` 让它是一行普通配置。"""
    from albuswall.service.config_settings import ConfigSettingsService
    from albuswall.ui.window import settings as window_settings

    facade, _path = config
    service = ConfigSettingsService(facade)

    window_settings.update_settings({"ui.theme": "dark"}, config=facade)
    window_settings.update_settings({}, defaults=["ui.theme"], config=facade)
    facade.reload()
    as_default = service.get("ui.theme")
    assert as_default.deleted is True                # 界面上标 default
    assert as_default.value == "default"             # 回落成声明的默认值

    window_settings.update_settings({}, resets=["ui.theme"], config=facade)
    facade.reload()
    as_value = service.get("ui.theme")
    assert as_value.deleted is False                 # 没有那个标记
    assert as_value.value == "default"
    assert as_value.raw == "default"                 # 文件里那一行就是默认值
    assert as_value.dirty is False


def test_a_row_without_a_declared_default_cannot_be_marked(config):
    """没有默认值就无从"取默认"：整批被拒（一条不对，谁都不写）。"""
    from albuswall.configue import configclass
    from albuswall.ui.window import settings as window_settings

    @configclass(CONFIG_FILE_NAME, ("nodefault",))
    class NoDefaultConf:                             # noqa: F841 - 声明即注册
        value: str

    facade, path = config
    before = path.read_text(encoding="utf-8")

    for kind in ("defaults", "resets"):
        report = window_settings.update_settings(
            {"ui.theme": "dark"}, **{kind: ["nodefault.value"]}, config=facade)

        assert report["ok"] is False
        assert "declares no default" in report["validation_errors"][0]["error"]
        assert path.read_text(encoding="utf-8") == before      # 一起没写


def test_an_unknown_key_is_rejected_for_both_new_ways(config):
    from albuswall.ui.window import settings as window_settings

    facade, _path = config

    for kind in ("defaults", "resets"):
        report = window_settings.update_settings(
            {}, **{kind: ["nope.nothing"]}, config=facade)

        assert report["ok"] is False
        assert "not declared" in report["validation_errors"][0]["error"]


def test_the_new_ways_dry_run_without_touching_anything(config):
    from albuswall.ui.window import settings as window_settings

    facade, path = config
    before = path.read_text(encoding="utf-8")

    report = window_settings.update_settings(
        {}, defaults=["ui.theme"], resets=["debug"],
        dry_run=True, config=facade)

    assert report["ok"] is True
    assert report["dry_run"] is True
    assert [(change["node"], change["mode"]) for change in report["changes"]] == [
        ("[ui]theme", "default"), ("debug", "reset"),
    ]
    assert path.read_text(encoding="utf-8") == before


def test_the_main_presenter_forwards_the_two_new_lists(monkeypatch):
    """主 presenter 只是转发：``defaults`` / ``resets`` 一样走到同一条写入口。"""
    from types import SimpleNamespace

    from albuswall.ui.presenter import main as main_module
    from albuswall.ui.presenter.main import MainPresenter

    seen: list[tuple[dict, dict]] = []

    def fake_update(values, **kwargs):
        seen.append((dict(values), kwargs))
        return {"ok": True, "dry_run": False, "validation_errors": [],
                "applied": ["[ui]theme"]}

    monkeypatch.setattr(main_module.ui_settings, "update_settings", fake_update)
    applied: list[object] = []
    stub = SimpleNamespace(_apply_setting_changes=applied.append)

    report = MainPresenter.update_settings(
        stub, {}, defaults=["ui.theme"], resets=["debug"])

    assert report["ok"] is True
    assert seen == [({}, {
        "defaults": ["ui.theme"], "resets": ["debug"],
        "dry_run": False, "strict": False,
        "collect_errors": False, "flush": True,
    })]
    assert applied == [["[ui]theme"]]      # 运行期生效照旧分发

    MainPresenter.update_settings(
        stub, {}, resets=["debug"], apply=False)
    assert applied == [["[ui]theme"]]      # apply=False：不重复分发
