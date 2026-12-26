# test_declaration_only: a read fills the item table, it never seeds it.
"""``auto_register`` is off, so an entry whose path nobody declared is *skipped*.

What these cases pin:

- a read creates **no** row: the file's unknown keys leave the tables exactly as
  they were, however deep the tree (`auto_register=True` still exists as the
  plugin escape hatch, and keeps its typing contract);
- the skipped paths are reported — one WARNING per file, aggregated, naming the
  entries — because a skipped key is usually a typo or a leftover;
- the read still counts as read: the guard, the file flag and the "applied" count
  all behave as before, only the leaves nobody declared are not written;
- the packaged ``conf.ini`` loses nothing: `declare_config` declares its rows
  (`SHIPPED_ITEMS`) and the template is fully applied, with no escape hatch.

The pipeline cases that deliberately read undeclared files (reader mechanics,
merge fidelity, facade loop) open the hatch on purpose and live in their own
modules: ``test_loader.py`` / ``test_writer.py`` / ``test_configue.py``.
"""

import logging

import pytest

from albuswall import resources
from albuswall.configue import (
    DEFAULT_NAMESPACE_NAME,
    MAIN_FILE,
    MISSING,
    SHIPPED_ITEMS,
    ConfigItem,
    Configue,
    DefaultNamespace,
    declare_config,
    get_item,
    get_value,
    is_file_loaded,
    known_paths,
    load_ini,
    load_json,
    new_namespace,
    register_file,
    register_item,
    reload_ini,
    set_value,
)
from albuswall.configue.bootstrap import (
    DETAIL_KEY_DEFAULTS,
    SHIPPED_UI_ITEMS,
    UI_FILE,
    UI_LEGACY_ITEMS,
    UI_MIRROR_FILE,
    VIEWER_KEY_DEFAULTS,
    is_ui_mirror,
)

# Full suite: only selected under ``-m full`` (see root conftest.py)
pytestmark = pytest.mark.full

#: Sections the app's own modules declare (``albuswall.log.bootstrap`` /
#: ``albuswall.cli.conf`` / ``albuswall.plugin.conf`` / ``albuswall.web.conf``),
#: so ``SHIPPED_ITEMS`` deliberately leaves them out.
APP_DECLARED_SECTIONS = frozenset({"log", "ipc", "cli", "plugin", "web"})


# ===========================================================================
# the default: no row is invented
# ===========================================================================

def test_an_undeclared_ini_entry_creates_no_row(make_ini):
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")

    assert load_ini(DefaultNamespace, path) == 0
    assert DefaultNamespace.config_items == {}
    assert DefaultNamespace.item_states == {}
    assert get_value(DefaultNamespace, str(path), ("db", "host")) is MISSING
    assert get_item(DefaultNamespace, str(path), ("db", "host")) is None


def test_a_declared_entry_is_filled_and_the_rest_is_not(make_ini):
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=str(path), annotation=str, default="d"),
    )

    assert load_ini(DefaultNamespace, path) == 1
    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "localhost"
    assert known_paths(DefaultNamespace, str(path)) == {("db", "host")}


def test_a_skipped_files_is_still_marked_read(make_ini):
    """Nothing applied is not "not read": the guard and the row flag still hold."""
    path = make_ini("[db]\nhost = h\n")

    assert load_ini(DefaultNamespace, path) == 0
    assert is_file_loaded(DefaultNamespace, str(path)) is True
    assert load_ini(DefaultNamespace, path) == 0          # the guard, not a re-read


def test_an_undeclared_json_subtree_creates_no_row(make_json):
    path = make_json({"db": {"host": "h", "extra": {"deep": [1, 2]}}})

    assert load_json(DefaultNamespace, path) == 0
    assert DefaultNamespace.config_items == {}


def test_a_declared_json_leaf_keeps_its_subtree(make_json):
    """A declared leaf is still one value; the boundary rule is untouched."""
    path = make_json({"db": {"host": "h", "port": 5432}})
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(path), annotation=dict),
    )

    assert load_json(DefaultNamespace, path) == 1
    assert get_value(DefaultNamespace, str(path), ("db",)) == {"host": "h", "port": 5432}


def test_reload_is_just_as_strict(make_ini):
    """A key added to the file later does not become a row on a re-read either."""
    path = make_ini("[db]\nhost = h\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=str(path), annotation=str),
    )
    load_ini(DefaultNamespace, path)

    path.write_text("[db]\nhost = h2\nport = 5432\n", encoding="utf-8")

    assert reload_ini(DefaultNamespace, path) == 1
    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "h2"
    assert known_paths(DefaultNamespace, str(path)) == {("db", "host")}


# ===========================================================================
# the skipped entries are reported
# ===========================================================================

def test_skipped_paths_are_reported_in_one_warning(make_ini, caplog):
    path = make_ini("[ui]\ntheme = dark\nlevle = debug\nlang = en\n")

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.loader"):
        assert load_ini(DefaultNamespace, path) == 0

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1                            # one line per file
    message = warnings[0]
    assert str(path) in message
    assert "3 entries not declared" in message
    assert "ui.theme" in message          # the paths are named, not just counted
    assert "ui.levle" in message
    assert "ui.lang" in message


def test_a_clean_read_says_nothing(make_ini, caplog):
    path = make_ini("[db]\nhost = h\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=str(path), annotation=str),
    )

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.loader"):
        assert load_ini(DefaultNamespace, path) == 1

    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []


def test_the_report_names_five_paths_and_counts_the_rest(make_ini, caplog):
    keys = "".join(f"k{i} = {i}\n" for i in range(8))
    path = make_ini(f"[s]\n{keys}")

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.loader"):
        load_ini(DefaultNamespace, path)

    message = caplog.records[0].getMessage()
    assert "8 entries not declared" in message
    assert "s.k4" in message
    assert "s.k5" not in message                          # beyond the shown five
    assert "(and 3 more)" in message


# ===========================================================================
# the facade default
# ===========================================================================

def test_the_facade_read_is_declaration_only(make_ini):
    cfg = Configue()
    register_file(DefaultNamespace, str(make_ini("[s]\na = 1\n")))

    assert cfg.load() == {DEFAULT_NAMESPACE_NAME: 0}
    assert DefaultNamespace.config_items == {}


# ===========================================================================
# the escape hatch: still there, still typed
# ===========================================================================

def test_auto_register_true_still_creates_the_rows(make_ini):
    path = make_ini("[db]\nhost = h\n")

    assert load_ini(DefaultNamespace, path, auto_register=True) == 1

    item = get_item(DefaultNamespace, str(path), ("db", "host"))
    assert item is not None
    assert item.annotation is str                         # the INI spec's annotation
    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "h"


def test_auto_register_true_takes_the_callers_annotation_and_default(make_ini):
    path = make_ini("[db]\nport = 5432\n")

    load_ini(DefaultNamespace, path, auto_register=True, annotation=int, default=0)

    item = get_item(DefaultNamespace, str(path), ("db", "port"))
    assert item.annotation is int
    assert item.default == 0
    assert get_value(DefaultNamespace, str(path), ("db", "port")) == 5432


# ===========================================================================
# the packaged template loses nothing
# ===========================================================================

@pytest.fixture
def shipped_ini():
    """Path of the config template the app ships (``resources/config/conf.ini``)."""
    return resources.get("default_config")


def test_declare_config_declares_the_shipped_rows(tmp_path):
    ns = new_namespace()

    declare_config(ns, base=tmp_path)

    for path, default in SHIPPED_ITEMS:
        item = get_item(ns, MAIN_FILE, path)
        assert item is not None, path
        assert item.annotation is str                     # the reader writes text
        assert item.default == default


def test_the_shipped_template_is_applied_whole(shipped_ini, tmp_path):
    """Reading the template writes every row it declares: nothing is dropped."""
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    before = known_paths(ns, MAIN_FILE)

    # ``[viewer]`` / ``[detail]`` 的行也是 ``declare_config`` 声明的（而且必须在
    # ``load`` 之前，否则用户写进文件里的键位会被当成「未声明」跳过），一并计入。
    expected = (
        len(SHIPPED_ITEMS) + len(VIEWER_KEY_DEFAULTS) + len(DETAIL_KEY_DEFAULTS)
    )
    assert load_ini(ns, str(shipped_ini), file=MAIN_FILE) == expected
    assert known_paths(ns, MAIN_FILE) == before           # no row was invented


def test_the_shipped_template_reads_back_its_own_values(shipped_ini, tmp_path):
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    load_ini(ns, str(shipped_ini), file=MAIN_FILE)

    # plain text, and a template expanded on read (the ${...} of the default)
    assert get_value(ns, MAIN_FILE, ("ui", "theme")) == "default"
    icons = get_value(ns, MAIN_FILE, ("path", "icons"))
    assert icons.endswith("/theme/default/icons")
    assert get_value(ns, MAIN_FILE, ("files", "log")) == "log_config.ini"


def test_a_missing_entry_falls_back_to_the_shipped_default(tmp_path, make_ini):
    """The declaration carries the default, so the file only has to override."""
    make_ini("[ui]\ntheme = nord\n", name=UI_FILE)
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    load_ini(ns, UI_FILE)

    assert get_value(ns, UI_FILE, ("ui", "theme")) == "nord"
    assert get_value(ns, UI_FILE, ("ui", "ui")) == "builtin"       # not in the file
    # 主配置那条同名行是插值镜像，不跟着偏好文件走（值由界面层同步）
    assert get_value(ns, UI_FILE, ("ui", "theme")) != \
        get_value(ns, MAIN_FILE, ("ui", "theme"))


# ===========================================================================
# the preferences file (``ui.ini``) and its interpolation mirror
# ===========================================================================

@pytest.fixture
def shipped_ui_ini():
    """Path of the preferences template the app ships (``resources/config/ui.ini``)."""
    return resources.get("default_ui_config")


def test_declare_config_declares_the_shipped_ui_rows(tmp_path):
    ns = new_namespace()

    declare_config(ns, base=tmp_path)

    for path, default in SHIPPED_UI_ITEMS:
        item = get_item(ns, UI_FILE, path)
        assert item is not None, path
        assert item.annotation is str
        assert item.default == default


def test_the_ui_template_applies_whole(shipped_ui_ini, tmp_path):
    """Reading the preferences template writes every row it declares."""
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    before = known_paths(ns, UI_FILE)

    assert load_ini(ns, str(shipped_ui_ini), file=UI_FILE) == len(SHIPPED_UI_ITEMS)
    assert known_paths(ns, UI_FILE) == before


def test_the_main_file_keeps_only_the_interpolation_mirror(tmp_path):
    """``[ui]`` rows are declared once; the main file keeps the mirror row alone."""
    ns = new_namespace()

    declare_config(ns, base=tmp_path)

    real = get_item(ns, UI_FILE, ("ui", "theme"))
    mirror = get_item(ns, UI_MIRROR_FILE, ("ui", "theme"))
    assert (real is not None) and (mirror is not None)
    assert real is not mirror
    assert is_ui_mirror(mirror.file, mirror.path)
    assert not is_ui_mirror(real.file, real.path)
    # 真值那一行只有一条；主配置那边是镜像（外加下面那条用例管的遗留行）。
    assert get_item(ns, UI_FILE, ("ui", "theme")) is not None
    assert get_item(ns, UI_FILE, ("ui", "language")) is not None


def test_the_main_file_also_declares_the_rows_that_moved_out(tmp_path):
    """Legacy ``[ui]`` rows: declared on the main file, never a setting.

    拆分之前 ``[ui]`` 整段住在 ``config.ini`` 里，用户的旧文件可能还留着
    ``language`` / ``ui``。声明它们是为了首次读盘不报 "not declared"；它们走镜像
    那条通道（:func:`is_ui_mirror` 为真），所以设置表、按名字查找、写回都看不见。
    """
    ns = new_namespace()

    declare_config(ns, base=tmp_path)

    assert UI_LEGACY_ITEMS, "the legacy list drives this case"
    for path in UI_LEGACY_ITEMS:
        legacy = get_item(ns, MAIN_FILE, path)
        assert legacy is not None, path
        assert get_item(ns, UI_FILE, path) is not None, path
        assert is_ui_mirror(legacy.file, legacy.path, ns)
        assert is_ui_mirror(legacy.file, legacy.path)


def test_the_legacy_rows_are_ordinary_rows_when_both_live_in_one_file(tmp_path):
    """``ui_file == file`` 时没有"两地同名行"，主配置那一条就是普通设置。"""
    ns = new_namespace()

    declare_config(ns, base=tmp_path, ui_file=MAIN_FILE)

    for path in UI_LEGACY_ITEMS:
        item = get_item(ns, MAIN_FILE, path)
        assert item is not None, path
        assert not is_ui_mirror(item.file, item.path, ns)


def test_the_mirror_is_what_makes_the_main_file_expression_expand(
        tmp_path, make_ini,
):
    """``[path] icons`` 在主配置里展开 ``${ui:theme}``，靠的正是那条镜像行。"""
    make_ini("[ui]\ntheme = nord\n", name=UI_FILE)
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    load_ini(ns, UI_FILE)

    # 镜像还没同步（界面层在启动时才做）：主配置那边仍是声明的默认值
    assert get_value(ns, MAIN_FILE, ("path", "icons")).endswith(
        "/theme/default/icons")

    set_value(ns, UI_MIRROR_FILE, ("ui", "theme"), "nord")

    assert get_value(ns, MAIN_FILE, ("path", "icons")).endswith(
        "/theme/nord/icons")


def test_shipped_items_leave_the_app_owned_sections_alone():
    """One owner per row: these sections declare themselves, ``SHIPPED_ITEMS`` keeps out."""
    assert {path[0] for path, _ in SHIPPED_ITEMS} & APP_DECLARED_SECTIONS == set()


def test_the_shipped_template_writes_no_undeclared_key(shipped_ini, tmp_path):
    """The declaration table covers the template: a new line must bring a row.

    The escape hatch is used *here only* to discover what the template writes
    (that is the whole point of the hatch), and the difference must be empty —
    except for the sections the app declares in its own modules, which
    ``SHIPPED_ITEMS`` deliberately leaves to them.
    """
    ns = new_namespace()
    declare_config(ns, base=tmp_path)
    declared = known_paths(ns, MAIN_FILE)

    load_ini(ns, str(shipped_ini), file=MAIN_FILE, auto_register=True)

    undeclared = known_paths(ns, MAIN_FILE) - declared
    assert {p for p in undeclared if p[0] not in APP_DECLARED_SECTIONS} == set()
