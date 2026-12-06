# test_presenter_flow_logs: 业务动作的「流水账」（flow: 前缀）。

"""排查「这个键到底改了什么」时，光有按键轨迹不够，还要能顺着看下去：

    按键轨迹  nav[12] hit action=content.tag_input
    页面动作  状态机的迁移 / dump
    业务流水  flow: tag apply text=… → flow: tag bound added=1

本模块钉住最后一段：标签栏把「打标」这条业务流的输入与结果打进 TRACE，
出错走 WARNING（带原因），成功与否都能在日志里对齐。
"""

from __future__ import annotations

import pytest

from albuswall.core.container import Container

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _lines(caplog, name: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == name]


@pytest.fixture
def window(qapp):
    from albuswall.ui.window.window import Window

    widget = Window()
    yield widget
    widget.deleteLater()


class _FakeTagService:
    def ensure_path(self, text: str) -> str:
        return "tag-1"

    def list_tree(self):
        return []


class _FakeAssetTagService:
    class _Result:
        added = 1
        removed = 0

    def add(self, asset_uuid, tag_uuids):
        return self._Result()

    def remove(self, asset_uuid, tag_uuids):
        return self._Result()

    def list_of_asset(self, asset_uuid):
        return []


def test_tagbar_apply_logs_input_and_result(qapp, window, caplog):
    from albuswall.log import TRACE
    from albuswall.ui.presenter.tagbar_presenter import TagBarPresenter

    caplog.set_level(TRACE, logger="albuswall.ui.presenter")
    presenter = TagBarPresenter(Container(), window=window)
    presenter._tag_service = _FakeTagService()
    presenter._asset_tag_service = _FakeAssetTagService()
    presenter._current_asset_uuid = "asset-1"

    presenter._on_apply_requested("cat/white")

    lines = _lines(caplog, "albuswall.ui.presenter")
    assert any(
        "flow: tag apply text='cat/white' asset=asset-1" in line
        for line in lines), lines
    assert any(
        "flow: tag bound tag=tag-1 asset=asset-1 added=1" in line
        for line in lines), lines


def test_tagbar_apply_failure_is_a_warning(qapp, window, caplog):
    import logging
    from albuswall.service.tag import TagError
    from albuswall.ui.presenter.tagbar_presenter import TagBarPresenter

    class _BrokenTagService:
        def ensure_path(self, text: str) -> str:
            raise TagError("bad path")

        def list_tree(self):
            return []

    caplog.set_level(logging.WARNING, logger="albuswall.ui.presenter")
    presenter = TagBarPresenter(Container(), window=window)
    presenter._tag_service = _BrokenTagService()
    presenter._asset_tag_service = _FakeAssetTagService()
    presenter._current_asset_uuid = "asset-1"

    presenter._on_apply_requested("cat/white")

    lines = _lines(caplog, "albuswall.ui.presenter")
    assert any(
        "flow: tag apply failed" in line and "bad path" in line
        for line in lines), lines
