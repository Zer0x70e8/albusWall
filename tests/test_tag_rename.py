# test_tag_rename: 改名要真的改掉「看到的那个名字」。

"""这个模块钉住 ``TagService.rename`` 的一条语义。

标签有两个名字字段：

* ``name``         —— 规范名（同层唯一键 ``norm_name`` 由它算出来）；
* ``display_name`` —— **界面上显示的那个**（标签树 / chip / 搜索建议都取它，
  取不到才退回 ``name``，见 ``ui/model/tag_model.py`` 的 ``display_name`` 优先）。

:meth:`TagService.create` 把 ``display_name`` 设成建标签时的名字，于是「改名只改
``name``」的结果是：库里改了，**界面上一个字都没变**（Qt 的标签树和 Web 的标签页
都按 display_name 显示）。2026-12-23 那次 Web 标签整理的端到端冒烟就是这么撞出来
的：``PATCH /api/tags/{uuid}`` 回 200，树里的标签名还是旧的。

所以 ``rename`` 的规矩是：

* 显示名还在「跟着原名」（等于被改掉的那个 name）→ 一起改；
* 显示名是用户自己设过的（与 name 不同）→ 保留，不许被改名冲掉；
* 本来就没有显示名（NULL）→ 补上新的名字（否则界面回落到 name，等于没改）。
"""

from __future__ import annotations

import pytest

from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.tag import TagRepository
from albuswall.service.tag import TagService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture()
def tags(tmp_path):
    """一个真库 + 真的 ``TagService``（没有替身：这条规矩就在 service 里）。"""
    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield TagService(TagRepository(connector))
    finally:
        connector.close()


def test_rename_also_moves_the_display_name(tags):
    """建标签时显示名 = 名字；改名之后两边一起走，界面才看得见。"""
    uuid = tags.create("travel")
    assert tags.get(uuid).display_name == "travel"

    tags.rename(uuid, "journeys")

    tag = tags.get(uuid)
    assert tag.name == "journeys"
    assert tag.display_name == "journeys"
    # 树里显示的就是它（path_label 取 display_name）
    assert tags.path_label(uuid) == "journeys"


def test_rename_keeps_a_custom_display_name(tags):
    """自己起的显示名（与名字不同）不该被改名冲掉。"""
    uuid = tags.create("travel", display_name="Trips")
    assert tags.get(uuid).display_name == "Trips"

    tags.rename(uuid, "journeys")

    tag = tags.get(uuid)
    assert tag.name == "journeys"
    assert tag.display_name == "Trips"
    assert tags.path_label(uuid) == "Trips"


def test_rename_fills_in_a_missing_display_name(tags):
    """显示名是 NULL 的标签：改名后补上，否则界面还是回落到 name（等于没改）。"""
    uuid = tags.create("travel")
    tags.update(uuid, display_name=None)
    assert tags.get(uuid).display_name is None

    tags.rename(uuid, "journeys")

    assert tags.get(uuid).display_name == "journeys"


def test_rename_still_refuses_a_sibling_with_the_same_name(tags):
    """改名之外的规矩不动：同层重名照旧是 ``TagNameConflict``。"""
    from albuswall.service.tag.errors import TagNameConflict

    tags.create("travel")
    other = tags.create("food")

    with pytest.raises(TagNameConflict):
        tags.rename(other, "travel")
