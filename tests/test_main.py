# test_main: 入口模块里那些「只看一个文件」的纯函数。

"""``[plugin_disables]`` 的读取规则，单独钉住。

实现住在 ``albuswall.plugin.bootstrap``（``_read_disables`` 是纯函数实现，
``plugin_disables(container)`` 只吃容器的那层包装），用例钉的是实现那一半。

这份文件曾经用一个 stdlib ``configparser`` 整份读主配置文件。主配置文件允许把
「无段声明」的 key 写在文件最前面（``debug`` 就是这么一个：``@configclass`` 声
明在空段上，写回层也就写到文件顶部、不带段头），``configparser`` 遇到这种合法
写法会整份解析失败，于是禁用列表被静默读空——启动只在日志里留两条 warning。
下面几个用例就是这个场景的回归：主文件里既有根级 key，也有 ``[plugin_disables]``。
"""

from __future__ import annotations

import pytest

from albuswall.plugin.bootstrap import _read_disables

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def test_section_headers_only(make_ini):
    """普通写法：段是声明的，key 就是插件名。"""
    path = make_ini("""\
[path]
theme = x

[plugin_disables]
cli = false
builtin_ui = true
""")

    assert _read_disables(path) == {"cli", "builtin_ui"}


def test_root_key_before_the_first_section(make_ini):
    """回归：根级 key（无段头的 ``debug``）不能把整份文件的禁用列表读空。"""
    path = make_ini("""\
# albuswall configuration file
debug = True

[path]
theme = x

[plugin_disables]
cli = false
""")

    assert _read_disables(path) == {"cli"}


def test_no_section_means_nothing_disabled(make_ini):
    """没有 ``[plugin_disables]`` 段 = 一个都不禁用（包括只有根级 key 的文件）。"""
    assert _read_disables(make_ini("debug = True\n")) == set()
    assert _read_disables(make_ini("[path]\ntheme = x\n")) == set()


def test_commented_out_disables_are_not_disabled(make_ini):
    """注释行不是配置行：整段被注释掉就等于没有这一段。"""
    path = make_ini("""\
[path]
theme = x

# [plugin_disables]
# cli = false
""")

    assert _read_disables(path) == set()


def test_nested_section_is_a_different_section(make_ini):
    """``[plugin_disables.extra]`` 不是 ``[plugin_disables]``：路径首段必须相等。"""
    path = make_ini("""\
[plugin_disables]
cli = false

[plugin_disables.extra]
builtin_ui = false
""")

    # 只有首段就是 plugin_disables 的顶层 key 才算
    assert _read_disables(path) == {"cli"}


def test_dotted_key_inside_the_section_stays_one_name(make_ini):
    """``ini`` 的 key 不按 ``.`` 展开（``key_sep=None``），所以点号是名字的一部分。"""
    path = make_ini("""\
[plugin_disables]
some.plugin = false
""")

    assert _read_disables(path) == {"some.plugin"}


def test_unreadable_file_is_no_disables(make_ini, tmp_path):
    """读不动的文件 = 没有禁用项（只留一条 warning），不炸启动。"""
    assert _read_disables(tmp_path / "missing.ini") == set()
