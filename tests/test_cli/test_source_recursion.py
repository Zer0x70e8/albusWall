# test_source_recursion: ``--subfolder_recursion`` / ``--subfolder_recursion_depth``。

"""为什么要有这组

这两列在 ``ingest_source`` 里一直存在，命令面却**没有开关**：CLI 建的源永远
是默认值，也只有库里的行能改。命令面的两条边一起钉住：

* ``source.create --subfolder_recursion [--subfolder_recursion_depth N]``
  → 落到 ``IngestSourceCreate`` 上（没给就是关 + 不限）；
* ``source.update --subfolder_recursion … --subfolder_recursion_depth …``
  → PATCH 语义：给了才写；深度空串 = 不限（置 NULL）；不是数字 = ``BadRequest``。
"""

from __future__ import annotations

import pytest

from albuswall.cli.command import CommandRegistry
from albuswall.cli.command.exceptions import BadRequest
from albuswall.dto.sentinel import UNSET
from albuswall.dto.source.command import IngestSourceCreate, IngestSourceUpdate

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


class _Container:
    def __init__(self, **services: object) -> None:
        self._services = services

    def require(self, key: str) -> object:
        return self._services.setdefault(key, object())

    def get(self, key: str, default: object = None) -> object:
        return self._services.get(key, default)


class _SourceService:
    def __init__(self) -> None:
        self.created: list[IngestSourceCreate] = []
        self.updated: list[tuple[int, IngestSourceUpdate]] = []

    def create(self, dto: IngestSourceCreate) -> int:
        self.created.append(dto)
        return 42

    def update(self, source_id: int, patch: IngestSourceUpdate) -> None:
        self.updated.append((source_id, patch))


def _registry(service: _SourceService):
    registry = CommandRegistry()
    container = _Container(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )
    from albuswall.cli.commands import source as source_commands

    source_commands.setup(registry, container)
    return registry


def _call(registry, path: str, **kwargs: object):
    command = registry.get(path)
    assert command is not None and command.func is not None, path
    return command.func(**kwargs)


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #
def test_create_defaults_to_no_recursion():
    service = _SourceService()

    _call(_registry(service), "source.create",
          title="Walls", source_path="/x")

    dto = service.created[0]
    assert dto.subfolder_recursion is False
    assert dto.subfolder_recursion_depth is None


def test_create_forwards_recursion_and_depth():
    service = _SourceService()

    _call(_registry(service), "source.create",
          title="Albums", source_path="/media/albums",
          subfolder_recursion=True, subfolder_recursion_depth=2)

    dto = service.created[0]
    assert dto.subfolder_recursion is True
    assert dto.subfolder_recursion_depth == 2


def test_create_rejects_a_negative_depth():
    with pytest.raises(BadRequest):
        _call(_registry(_SourceService()), "source.create",
              title="Albums", source_path="/x",
              subfolder_recursion=True, subfolder_recursion_depth=-1)


# --------------------------------------------------------------------------- #
# update（PATCH 语义）
# --------------------------------------------------------------------------- #
def _update(service: _SourceService, **kwargs: object):
    return _call(_registry(service), "source.update", source_id=7, **kwargs)


def test_update_enables_recursion():
    service = _SourceService()

    result = _update(service, subfolder_recursion="true")

    patch = service.updated[0][1]
    assert patch.subfolder_recursion is True
    assert patch.subfolder_recursion_depth is UNSET
    assert "subfolder_recursion" in result["changed"]


def test_update_clears_the_depth_with_an_empty_string():
    service = _SourceService()

    _update(service, subfolder_recursion_depth="")

    assert service.updated[0][1].subfolder_recursion_depth is None


def test_update_takes_a_depth():
    service = _SourceService()

    _update(service, subfolder_recursion_depth=3)

    assert service.updated[0][1].subfolder_recursion_depth == 3


def test_update_leaves_recursion_alone_when_not_given():
    service = _SourceService()

    _update(service, title="Renamed")

    patch = service.updated[0][1]
    assert patch.subfolder_recursion is UNSET
    assert patch.subfolder_recursion_depth is UNSET


def test_update_rejects_a_non_numeric_depth():
    with pytest.raises(BadRequest):
        _update(_SourceService(), subfolder_recursion_depth="deep")
