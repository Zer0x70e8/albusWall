# test_source_rules: 源命令的 ``--import_rules`` / ``import.reload-rules``。

"""两条口径，分开钉：

* **入参**：``--import_rules``（内联 JSON）与 ``--import_rules_file``（文件）
  都收；内联 JSON **两种形态**都收（文本 = 直接调 handler / IPC 给的，
  已解析的对象 = 命令行给的，见 ``cli/argv.py`` 的 ``ast.literal_eval``）；
  "两个都给"与"坏 JSON"必须报 ``BadRequest``（CLI 的错用出口），绝不静默丢
  规则；PATCH 语义是"给了才写，``[]`` = 清空"。
* **生效**：规则只在导入 worker 启动时读一次，所以命令行改完要能显式
  ``import.reload-rules`` 让快照重读（装配层另把 ``source_changed`` 接到
  同一个方法上）。

handler 直接调 ``Command.func``（注册期的解析 / 输出属于 ``cli.cli`` 的阶段
职责，这里只验命令面）。
"""

from __future__ import annotations

import json

import pytest

from albuswall.cli.command import CommandRegistry
from albuswall.cli.command.exceptions import BadRequest
from albuswall.dto.sentinel import UNSET
from albuswall.dto.source.command import IngestSourceCreate, IngestSourceUpdate

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

RULES = [{
    "name": "walls",
    "match": {"parent_dirs": ["walls"], "suffixes": [".png"]},
    "set": {"city": "Shanghai"},
    "albums": ["Wallpapers"],
    "tags": ["source/walls"],
}]


class _Container:
    """只回答源命令真正要的那几个 key（其余一律当没装配）。"""

    def __init__(self, **services: object) -> None:
        self._services = services

    def require(self, key: str) -> object:
        # 与本域无关的 key（``import.trigger`` 的 import_service 等）给个空对象：
        # 这里验的是注册与入参，不是"容器装全了没有"。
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


class _ImportService:
    def __init__(self) -> None:
        self.reloaded = 0

        class _Snapshot:
            @staticmethod
            def describe() -> str:
                return "loaded, sources=2, rules=3"

        self.import_rules = _Snapshot()

    def reload_import_rules(self) -> None:
        self.reloaded += 1


def _registry(**services: object):
    registry = CommandRegistry()
    container = _Container(**services)
    from albuswall.cli.commands import import_ as import_commands
    from albuswall.cli.commands import source as source_commands

    source_commands.setup(registry, container)
    import_commands.setup(registry, container)
    return registry


def _call(registry, path: str, **kwargs: object):
    command = registry.get(path)
    assert command is not None and command.func is not None, path
    return command.func(**kwargs)


# --------------------------------------------------------------------------- #
# source.create
# --------------------------------------------------------------------------- #
def test_create_accepts_inline_rules_json():
    service = _SourceService()
    registry = _registry(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    result = _call(
        registry, "source.create",
        title="Walls", source_path="/media/walls",
        import_rules=json.dumps(RULES),
    )

    assert result == {"id": 42}
    assert service.created[0].import_rules == RULES


def test_inline_rules_are_also_accepted_already_parsed():
    """命令行给的是**对象**：``'[{"tags": ["x"]}]'`` 过完 ``ast.literal_eval``
    到 handler 手里已经是 list（``cli/argv.py``）。按文本校验的老实现在这里
    只会得到 "expected JSON text, got list" —— 内联 JSON 与 ``[]`` 都用不了。
    """
    service = _SourceService()
    registry = _registry(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    _call(
        registry, "source.create",
        title="Walls", source_path="/media/walls",
        import_rules=json.loads(json.dumps(RULES)),
    )

    assert service.created[0].import_rules == RULES


@pytest.mark.parametrize("cleared", ["[]", []])
def test_clearing_the_rules_works_in_both_forms(cleared):
    """``--import_rules '[]'`` 从命令行来的时候是 ``[]``（不是文本）。"""
    service = _SourceService()

    _update(service, import_rules=cleared)

    assert service.updated[0][1].import_rules == []


def test_a_parsed_dict_is_still_rejected_as_not_an_array():
    """对象形态的"不是数组"同样要报 BadRequest，而不是悄悄写进去。"""
    with pytest.raises(BadRequest) as excinfo:
        _update(_SourceService(), import_rules={"a": 1})

    assert "must be a list" in str(excinfo.value)


def test_create_accepts_a_rules_file(tmp_path):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(RULES), encoding="utf-8")
    service = _SourceService()
    registry = _registry(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    _call(
        registry, "source.create",
        title="Walls", source_path="/media/walls",
        import_rules_file=str(rules_file),
    )

    assert service.created[0].import_rules == RULES


def test_create_without_rules_defaults_to_empty():
    service = _SourceService()
    registry = _registry(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    _call(registry, "source.create", title="Walls", source_path="/x")

    assert service.created[0].import_rules == []


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"import_rules": "{not json"}, "坏 JSON"),
    ({"import_rules": '{"a": 1}'}, "不是数组"),
    ({"import_rules": '["not-an-object"]'}, "元素不是对象"),
    ({"import_rules_file": "/no/such/file.json"}, "文件不存在"),
    ({"import_rules": "[]", "import_rules_file": "rules.json"}, "两个都给"),
])
def test_create_rejects_bad_rules(kwargs, reason):
    registry = _registry(
        source_service=_SourceService(),
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    with pytest.raises(BadRequest):
        _call(
            registry, "source.create",
            title="Walls", source_path="/x", **kwargs,
        )


# --------------------------------------------------------------------------- #
# source.update（PATCH 语义）
# --------------------------------------------------------------------------- #
def _update(service: _SourceService, **kwargs: object):
    registry = _registry(
        source_service=service,
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )
    return _call(registry, "source.update", source_id=7, **kwargs)


def test_update_replaces_rules_and_reports_the_field():
    service = _SourceService()

    result = _update(service, import_rules=json.dumps(RULES))

    source_id, patch = service.updated[0]
    assert source_id == 7
    assert patch.import_rules == RULES
    assert "import_rules" in result["changed"]


def test_update_with_empty_array_clears_the_rules():
    service = _SourceService()

    _update(service, import_rules="[]")

    assert service.updated[0][1].import_rules == []


def test_update_leaves_rules_alone_when_not_given():
    service = _SourceService()

    _update(service, title="Renamed")

    patch = service.updated[0][1]
    assert patch.title == "Renamed"
    assert patch.import_rules is UNSET


def test_update_rejects_bad_rules():
    with pytest.raises(BadRequest):
        _update(_SourceService(), import_rules="{not json")


# --------------------------------------------------------------------------- #
# import.reload-rules
# --------------------------------------------------------------------------- #
def test_reload_rules_command_rereads_the_snapshot():
    import_service = _ImportService()
    registry = _registry(import_service=import_service)

    result = _call(registry, "import.reload-rules")

    assert import_service.reloaded == 1
    assert result["reloaded"] is True
    assert result["summary"].startswith("loaded")


# --------------------------------------------------------------------------- #
# source.rules-help / source.rules：字段参考与"现在生效的规则"
# --------------------------------------------------------------------------- #
class _ReadService(_SourceService):
    """``source.rules`` 需要的读侧（`get_source`）。"""

    def __init__(self, rules) -> None:
        super().__init__()
        self._rules = list(rules)

    def get_source(self, source_id: int):
        from albuswall.dto.source.query import IngestSource

        return IngestSource(
            id=source_id, title="Walls", source_path="/media/walls",
            import_rules=self._rules,
        )

    def list_sources(self):
        return [self.get_source(1)]


def _read_registry(rules):
    return _registry(
        source_service=_ReadService(rules),
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )


def test_rules_help_documents_every_settable_asset_column():
    from albuswall.dto.import_ import AssetCreate

    reference = _call(_read_registry([]), "source.rules-help")

    assert set(reference["rule"]) >= {"name", "match", "set", "albums", "tags"}
    # ``set`` 的合法键直接来自 DTO —— DTO 加列时这份帮助自动跟上
    assert set(reference["rule"]["set"]["keys"]) == set(AssetCreate.COLUMNS)
    # 每个键都说明了类型（能查到"放什么格式的值"）
    for name, detail in reference["rule"]["set"]["keys"].items():
        assert detail["type"], name
    for from_dto_only in ("is_deleted", "exif_json", "taken_at"):
        assert "format" in reference["rule"]["set"]["keys"][from_dto_only]
    # match 三个触发条件都要有格式说明与示例
    for key in ("parent_dirs", "names", "suffixes"):
        detail = reference["rule"]["match"]["keys"][key]
        assert detail["format"] and detail["example"]
    assert reference["examples"]                      # 带示例


def test_rules_help_can_zoom_into_one_field():
    registry = _read_registry([])

    detail = _call(registry, "source.rules-help", field="match.parent_dirs")
    assert detail["field"] == "match.parent_dirs"
    assert "glob" in detail["detail"]["format"]

    detail = _call(registry, "source.rules-help", field="set.city")
    assert "str" in detail["detail"]["type"]

    detail = _call(registry, "source.rules-help", field="tags")
    assert detail["detail"]["type"] == "list[str]"

    with pytest.raises(BadRequest):
        _call(registry, "source.rules-help", field="no.such.field")


def test_rules_command_returns_rules_with_a_human_summary():
    registry = _read_registry(RULES)

    result = _call(registry, "source.rules", source_id=7)

    assert result["source_id"] == 7
    assert result["count"] == 1
    assert result["rules"] == RULES
    (summary,) = result["description"]
    assert summary["name"] == "walls"
    assert summary["conditions"] == "dirs: walls · suffix: .png"
    assert summary["actions"] == (
        "set city=Shanghai · album Wallpapers · tags source/walls")


def test_rules_command_reports_a_missing_source():
    from albuswall.service.source.errors import SourceNotFound

    class _Empty(_SourceService):
        def get_source(self, source_id: int):
            return None

    registry = _registry(
        source_service=_Empty(),
        source_state_service=object(),
        source_runtime=object(),
        source_trash_service=object(),
        availability_service=None,
    )

    with pytest.raises(SourceNotFound):
        _call(registry, "source.rules", source_id=99)


# --------------------------------------------------------------------------- #
# source.list 不把整份规则拍进表格（source.get 仍然是完整的）
# --------------------------------------------------------------------------- #
def test_the_list_command_summarizes_rules_while_get_keeps_them():
    registry = _read_registry(RULES)

    listed = _call(registry, "source.list")
    fetched = _call(registry, "source.get", source_id=1)

    assert listed[0]["import_rules"] == len(RULES)      # 列表只看条数
    assert fetched["import_rules"] == RULES             # 详情给整份
