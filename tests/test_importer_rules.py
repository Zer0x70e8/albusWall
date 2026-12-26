# test_importer_rules: 源规则（``ingest_source.import_rules``）→ 入库前处理。

"""这一轮的契约有两条主线，用例按主线分组：

**一、规则本身**（纯计算，不需要 DB）
    * ``AssetAddress`` 把 ``file_path`` / ``original_name`` 拆成"父目录 /
      逻辑名 / 尾缀"三样，复合尾缀（``.tar.gz``）两种写法都能匹配；
    * 条件组之间 AND、组内 OR；父目录按**任一祖先**匹配（``"walls"`` 覆盖
      子目录）；``set`` 里认不出的列名在解析期就丢掉；
    * 多条规则的 ``set`` 后者覆盖前者，``albums`` / ``tags`` 累加去重；
    * ``set_from`` 的字段值**从路径取**（``{"taken_at": "parent_date"}`` =
      文件夹日期当资产日期）：token / 列名在解析期校验，取不到的列不写，
      同一条规则里 ``set`` 的字面量胜过 ``set_from`` 的派生值。

**二、"启动时加载一次" 与 入库后动作**
    * ``ImportRuleSnapshot`` 无论被问多少次，loader 只被调 **1** 次；
      ``reload()`` 才重读；
    * ``RuleBasedMutator`` 在改写链上改字段 + 排 ``AssetPlan``；
    * ``ImportService._finalize`` 在 ``insert_asset`` **之后**才执行相簿 /
      标签动作（入库前主键还不存在），动作失败不影响资产已入库；
    * 落库往返：``import_rules`` 从 ``IngestSourceCreate`` 写进 DB、再被
      ``get_source_candidates()`` 原样读回来（列加的是一份 JSON 文本）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest

from albuswall.dto.import_ import AssetCandidateCache, AssetCreate
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.dto.source.query import IngestSource
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.album import AlbumRepository
from albuswall.repositories.asset import AssetRepository
from albuswall.repositories.import_ import AssetInsertResult, AssetInsertStatus
from albuswall.repositories.source import IngestSourceRepository
from albuswall.repositories.tag import TagRepository
from albuswall.repositories.view import ViewRepository
from albuswall.service.importer import (
    AlbumRef,
    AssetMutationContext,
    AssetPlan,
    ImportRuleSet,
    ImportRuleSnapshot,
    ImportService,
    RepositoryAlbumDirectory,
    RepositoryAssetActions,
    RuleBasedMutator,
    apply_asset_mutators,
)
from albuswall.service.importer.rules import AssetAddress

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 构造工具
# --------------------------------------------------------------------------- #
def _asset(**overrides) -> AssetCreate:
    fields: dict[str, Any] = {
        "uuid": uuid4(),
        "file_path": "walls/a.png",
        "original_name": "a.png",
        "mime_type": "image/png",
        "file_hash": "h1",
        "source_id": 3,
    }
    fields.update(overrides)
    return AssetCreate(**fields)


def _candidate(**overrides) -> AssetCandidateCache:
    fields: dict[str, Any] = {
        "id": 11,
        "uuid": uuid4(),
        "path": "walls/a.png",
        "source_id": 3,
        "mime_type": "image/png",
    }
    fields.update(overrides)
    return AssetCandidateCache(**fields)


def _address(file_path: str, source_id: int = 3) -> AssetAddress:
    return AssetAddress.from_asset(
        _asset(file_path=file_path, original_name=file_path.split("/")[-1]),
        source_id=source_id,
    )


def _totals() -> dict:
    return {"ok": 0, "failed": 0, "skipped": 0, "retry": 0, "timeout": 0}


class _FakeSourceRepository:
    """只有 ``get_source_candidates()`` 的源仓储替身（记一下被读了几次）。"""

    def __init__(self, rules_by_source: dict[int, Any]) -> None:
        self._rules = rules_by_source
        self.calls = 0

    def get_source_candidates(self) -> list[IngestSource]:
        self.calls += 1
        return [
            IngestSource(id=source_id, title=f"source-{source_id}",
                         import_rules=list(rules))
            for source_id, rules in self._rules.items()
        ]


def _service(recorder, actions=None, rules=None):
    """造一个只跑 ``_finalize`` 的 ImportService（其余依赖是替身）。"""
    sources = _FakeSourceRepository({3: RULES_JSON} if rules is None else rules)
    service = ImportService(recorder, recorder, None, sources, actions=actions)
    return service, sources


RULES_JSON = [
    {
        "name": "walls",
        "match": {"parent_dirs": ["walls"], "suffixes": ["PNG", ".jpg"]},
        "set": {"city": "Shanghai", "is_favorite": 1},
        "albums": ["Wallpapers"],
        "tags": ["source/wallpapers"],
    },
    {
        "name": "catppuccin",
        "match": {"names": ["catppuccin-*"]},
        "set": {"city": "Kyoto"},
        "albums": ["Wallpapers", "Catppuccin"],
        "tags": ["palette/catppuccin"],
    },
]


# --------------------------------------------------------------------------- #
# 一、文件地址：三个触发条件的原料
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "file_path, parent_dir, stem, suffix, suffixes",
    [
        ("walls/a.png", "walls", "a", ".png", (".png",)),
        ("walls/deep/a.PNG", "walls/deep", "a", ".png", (".png",)),
        ("a.b.png", "", "a.b", ".png", (".b.png", ".png")),
        ("arch/a.tar.gz", "arch", "a.tar", ".gz", (".tar.gz", ".gz")),
        ("walls/noext", "walls", "noext", "", ()),
        ("walls/.hidden", "walls", ".hidden", "", ()),
    ],
)
def test_asset_address_splits_directory_and_name(
        file_path, parent_dir, stem, suffix, suffixes):
    address = _address(file_path)

    assert address.parent_dir == parent_dir
    assert address.stem == stem
    assert address.suffix == suffix
    assert address.suffixes == suffixes


def test_asset_address_lists_ancestor_directories():
    assert _address("a/b/c/x.png").ancestors == ("a/b/c", "a/b", "a", "")


# --------------------------------------------------------------------------- #
# 二、条件匹配
# --------------------------------------------------------------------------- #
def test_parent_dirs_match_any_ancestor():
    rules = ImportRuleSet.from_json(
        [{"match": {"parent_dirs": ["walls"]}, "set": {"city": "X"}}]
    )

    assert rules.match(_address("walls/a.png")).fields == {"city": "X"}
    assert rules.match(_address("walls/deep/a.png")).fields == {"city": "X"}
    assert rules.match(_address("other/a.png")).is_empty()


def test_condition_groups_are_and_within_a_group_or():
    rules = ImportRuleSet.from_json([{
        "match": {"parent_dirs": ["walls"], "suffixes": ["png", "jpg"]},
        "tags": ["t"],
    }])

    # 目录对 + 尾缀对 → 命中
    assert rules.match(_address("walls/a.jpg")).tags == ("t",)
    # 目录对 + 尾缀不对 → 不命中（组间 AND）
    assert rules.match(_address("walls/a.webp")).is_empty()
    # 目录不对 + 尾缀对 → 不命中
    assert rules.match(_address("other/a.png")).is_empty()


def test_suffixes_are_case_insensitive_and_accept_both_spellings():
    rules = ImportRuleSet.from_json(
        [{"match": {"suffixes": [".PNG", "jpg", "*.webp"]}, "tags": ["t"]}]
    )

    for file_path in ("walls/a.png", "walls/a.jpg", "walls/a.webp"):
        assert rules.match(_address(file_path)).tags == ("t",)
    assert rules.match(_address("walls/a.gif")).is_empty()


def test_compounded_suffix_matches_either_spelling():
    rules = ImportRuleSet.from_json(
        [{"match": {"suffixes": [".tar.gz"]}, "tags": ["pack"]},
         {"match": {"suffixes": ["gz"]}, "tags": ["gz"]}]
    )

    outcome = rules.match(_address("arch/a.tar.gz"))
    assert outcome.tags == ("pack", "gz")


def test_names_match_the_logical_name_without_the_suffix():
    rules = ImportRuleSet.from_json(
        [{"match": {"names": ["catppuccin-*"]}, "tags": ["palette"]}]
    )

    assert rules.match(_address("walls/catppuccin-mocha.png")).tags == ("palette",)
    assert rules.match(_address("walls/catppuccin-mocha.png.png")).tags == ("palette",)
    assert rules.match(_address("walls/other.png")).is_empty()


def test_rule_without_match_applies_to_every_asset_of_the_source():
    rules = ImportRuleSet.from_json([{"set": {"is_favorite": 1}}])

    assert rules.match(_address("anything/anywhere.webp")).fields == {"is_favorite": 1}


def test_rules_apply_in_order_and_accumulate_actions():
    rules = ImportRuleSet.from_json(RULES_JSON)

    outcome = rules.match(_address("walls/catppuccin-mocha.png"))

    assert outcome.matched == ("walls", "catppuccin")
    # set：后者覆盖前者
    assert outcome.fields == {"city": "Kyoto", "is_favorite": 1}
    # albums / tags：累加去重
    assert outcome.albums == ("Wallpapers", "Catppuccin")
    assert outcome.tags == ("source/wallpapers", "palette/catppuccin")


def test_unknown_set_field_is_dropped_at_parse_time():
    rules = ImportRuleSet.from_json(
        [{"set": {"city": "X", "no_such_column": 1}}]
    )

    assert rules.match(_address("walls/a.png")).fields == {"city": "X"}


@pytest.mark.parametrize("raw", [None, "", "[]", "{}", "not json", 42])
def test_empty_or_broken_rule_json_degrades_to_no_rules(raw):
    rules = ImportRuleSet.from_json(raw)

    assert rules.is_empty
    assert rules.match(_address("walls/a.png")).is_empty()


def test_broken_rule_items_are_skipped_not_fatal():
    rules = ImportRuleSet.from_json([
        "not-an-object",
        {"match": "not-an-object", "tags": ["dropped"]},
        {"tags": ["kept"]},
    ])

    assert len(rules.rules) == 1
    assert rules.match(_address("walls/a.png")).tags == ("kept",)


# --------------------------------------------------------------------------- #
# 二·五、``set_from``：字段值从路径取（"按文件夹日期归档"）
# --------------------------------------------------------------------------- #
def _one(rule: dict) -> ImportRuleSet:
    return ImportRuleSet.from_json([rule])


def test_set_from_takes_the_taken_at_from_the_day_directory():
    """``{"set_from": {"taken_at": "parent_date"}}`` —— 这就是"文件夹日期当资产日期"。"""
    rules = _one({"set_from": {"taken_at": "parent_date"}})

    outcome = rules.match(_address("2024-02-04/IMG_0001.JPG"))

    assert outcome.fields == {"taken_at": "2024-02-04T00:00:00"}


@pytest.mark.parametrize(("file_path", "expected"), [
    # 最深的一段日期目录胜出（与自动兜底同一口径）
    ("2019-01-01/2022-07-18/a.jpg", "2022-07-18T00:00:00"),
    ("2024-02-04/iphone24.2.4/a.png", "2024-02-04T00:00:00"),
    ("2024_2_4/a.jpg", "2024-02-04T00:00:00"),
    ("2024.2.4/a.jpg", "2024-02-04T00:00:00"),
])
def test_set_from_uses_the_same_day_rules_as_the_fallback(file_path, expected):
    rules = _one({"set_from": {"taken_at": "parent_date"}})

    assert rules.match(_address(file_path)).fields["taken_at"] == expected


@pytest.mark.parametrize("file_path", [
    "plain/a.jpg",            # 没有日期目录
    "a.jpg",                  # 源根下的文件，连目录段都没有
    "2024-13-45/a.jpg",       # 不是真实日期
    "1860-01-01/a.jpg",       # 年份超界
    "2024-02/a.jpg",          # 只有年月：不猜日
])
def test_set_from_leaves_the_column_alone_without_a_day_directory(file_path):
    """取不到日期 → **这一列不写**（不是写空串 / 写 None，那会清掉 Exif 时间）。"""
    rules = _one({"set_from": {"taken_at": "parent_date"}})

    assert rules.match(_address(file_path)).fields == {}


def test_set_from_overrides_the_time_the_file_itself_reports():
    """规则是**显式覆盖**：文件自带时间也照样改（自动兜底只在没有时间时才用）。"""
    rules = _one({"set_from": {"taken_at": "parent_date"}})

    resolved = rules.match(_address("2024-02-04/IMG_0001.JPG")).fields

    assert resolved["taken_at"] == "2024-02-04T00:00:00"


def test_set_from_resolves_other_fields_from_the_path_too():
    rules = _one({"set_from": {
        "city": "parent_name",
        "exif_json": "suffix",
        "original_name": "stem",
    }})

    outcome = rules.match(_address("Kyoto/2024-02-04/a.tar.gz"))

    assert outcome.fields == {
        "city": "2024-02-04",
        "exif_json": ".gz",
        "original_name": "a.tar",
    }


def test_set_from_writes_an_empty_parent_name_at_the_source_root():
    """源根没有父目录名 → ``parent_name`` 是空串（这是真实值，照写）。"""
    rules = _one({"set_from": {"city": "parent_name"}})

    assert rules.match(_address("a.png")).fields == {"city": ""}


def test_a_literal_set_wins_over_set_from_in_the_same_rule():
    rules = _one({
        "set_from": {"taken_at": "parent_date"},
        "set": {"taken_at": "1999-01-01T00:00:00"},
    })

    assert rules.match(_address("2024-02-04/a.jpg")).fields == {
        "taken_at": "1999-01-01T00:00:00",
    }


def test_set_from_obeys_match_like_any_other_action():
    rules = _one({
        "match": {"parent_dirs": ["2024-02-04"], "suffixes": [".jpg"]},
        "set_from": {"taken_at": "parent_date"},
    })

    assert rules.match(_address("2024-02-04/a.jpg")).fields
    assert rules.match(_address("2023-01-01/a.jpg")).fields == {}
    assert rules.match(_address("2024-02-04/a.png")).fields == {}


def test_an_unknown_set_from_token_is_dropped_at_parse_time():
    """拼错的 token 不能溜进资产字段（那会把 taken_at 写成 ``parent_dte``）。"""
    rules = _one({"set_from": {"taken_at": "parent_dte", "city": "parent_name"}})

    assert rules.rules[0].field_sources == {"city": "parent_name"}
    assert rules.match(_address("Kyoto/2024-02-04/a.jpg")).fields == {
        "city": "2024-02-04",
    }


def test_an_unknown_set_from_column_is_dropped_at_parse_time():
    rules = _one({"set_from": {"no_such_column": "parent_date",
                               "city": "parent_name"}})

    assert rules.rules[0].field_sources == {"city": "parent_name"}


@pytest.mark.parametrize("raw", [42, "parent_date", ["parent_date"], None, {}])
def test_a_broken_set_from_block_degrades_to_no_field_sources(raw):
    rules = _one({"set_from": raw, "tags": ["kept"]})

    assert rules.rules[0].field_sources == {}
    assert rules.match(_address("2024-02-04/a.jpg")).tags == ("kept",)


def test_set_from_is_described_with_its_token_not_its_value():
    rules = _one({"set_from": {"taken_at": "parent_date"}})

    assert rules.rules[0].describe_actions() == "set_from taken_at=parent_date"


def test_rule_mutator_writes_the_path_date_onto_the_draft():
    mutator = RuleBasedMutator(ImportRuleSnapshot(
        lambda: {3: [{"set_from": {"taken_at": "parent_date"}}]}
    ))
    asset = _asset(file_path="2024-02-04/shot.png",
                   original_name="shot.png", taken_at=None)
    context = _context()

    result = apply_asset_mutators((mutator,), asset, context)

    assert result.taken_at == "2024-02-04T00:00:00"
    assert context.plan.is_empty()


# --------------------------------------------------------------------------- #
# 三、快照：启动时只加载一次
# --------------------------------------------------------------------------- #
def test_snapshot_loads_the_loader_exactly_once():
    calls: list[int] = []

    def loader():
        calls.append(1)
        return {3: RULES_JSON}

    snapshot = ImportRuleSnapshot(loader)
    snapshot.preload()
    for _ in range(5):
        assert snapshot.rules_for(3).rules
        assert snapshot.rules_for(99).is_empty

    assert calls == [1]
    assert snapshot.loaded

    snapshot.reload()
    assert calls == [1, 1]


def test_snapshot_preload_is_idempotent_and_lazy_without_it():
    calls: list[int] = []
    snapshot = ImportRuleSnapshot(lambda: (calls.append(1), {})[1])

    assert not snapshot.loaded
    assert snapshot.rules_for(1).is_empty        # 未 preload 时首次访问才加载
    assert calls == [1]

    snapshot.preload()                           # 已加载 → 不再读
    assert calls == [1]


def test_snapshot_survives_a_broken_loader():
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise RuntimeError("db is gone")

    snapshot = ImportRuleSnapshot(boom)
    snapshot.preload()
    for _ in range(3):                      # 之后不再重试（坏库不该刷屏）
        assert snapshot.rules_for(3).is_empty

    assert snapshot.loaded
    assert calls["n"] == 1


def test_a_broken_loader_is_reported_once_without_a_traceback(caplog):
    """一个打不开的库只该留**一行** warning（几十份 traceback 会埋掉真正的原因）。

    启动期真正要看的是别处那条 CRITICAL（schema 版本不对 / 库损坏），
    这里再打一份完整堆栈只会把日志淹掉。
    """
    import logging

    def boom():
        raise RuntimeError("schema mismatch")

    snapshot = ImportRuleSnapshot(boom)
    with caplog.at_level(logging.WARNING,
                         logger="albuswall.service.importer.rules"):
        snapshot.preload()
        snapshot.rules_for(3)

    records = [r for r in caplog.records
               if r.name == "albuswall.service.importer.rules"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None          # 不打 traceback
    assert "RuntimeError" in records[0].getMessage()
    assert "schema mismatch" in records[0].getMessage()


def test_snapshot_drops_sources_without_rules():
    snapshot = ImportRuleSnapshot(
        lambda: {1: [], 2: RULES_JSON, 4: "broken"}
    )

    assert snapshot.rules_for(1).is_empty
    assert snapshot.rules_for(2).rules
    assert snapshot.rules_for(4).is_empty
    assert snapshot.describe().startswith("loaded, sources=1")


# --------------------------------------------------------------------------- #
# 四、规则钩子 → 改写草稿 + 入库后计划
# --------------------------------------------------------------------------- #
def _context(source_id: int = 3) -> AssetMutationContext:
    return AssetMutationContext(
        candidate=_candidate(source_id=source_id),
    )


def test_rule_mutator_edits_fields_and_schedules_actions():
    mutator = RuleBasedMutator(ImportRuleSnapshot(lambda: {3: RULES_JSON}))
    asset = _asset(file_path="walls/catppuccin-mocha.png")
    context = _context()

    result = apply_asset_mutators((mutator,), asset, context)

    assert result.city == "Kyoto"
    assert result.is_favorite == 1
    assert context.plan.albums == ["Wallpapers", "Catppuccin"]
    assert context.plan.tags == ["source/wallpapers", "palette/catppuccin"]


def test_rule_mutator_keeps_the_dto_when_nothing_matches():
    mutator = RuleBasedMutator(ImportRuleSnapshot(lambda: {3: RULES_JSON}))
    asset = _asset(file_path="other/a.png", original_name="a.png")
    context = _context()

    result = apply_asset_mutators((mutator,), asset, context)

    # 不命中 = 一个字段都不改：identity 保持（见 apply_asset_mutators 契约）
    assert result is asset
    assert context.plan.is_empty()


def test_plan_collects_albums_tags_and_callbacks():
    plan = AssetPlan()

    plan.add_album("A", "  ", "B")
    plan.add_tags("x/y", "")
    plan.after_insert(lambda _uuid: None)

    assert plan.albums == ["A", "B"]
    assert plan.tags == ["x/y"]
    assert len(plan.callbacks) == 1
    assert not plan.is_empty()


# --------------------------------------------------------------------------- #
# 五、服务侧：入库后才执行动作
# --------------------------------------------------------------------------- #
class _Recorder:
    """记录调用顺序的假实现（既当仓储又当动作出口）。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.inserted: list[AssetCreate] = []
        self.album_uuid = uuid4()

    # --- 假 ImportRepository ---
    def insert_asset(self, dto: AssetCreate) -> AssetInsertResult:
        self.calls.append(("insert", dto.file_path))
        self.inserted.append(dto)
        return AssetInsertResult(AssetInsertStatus.INSERTED, dto.uuid)

    # --- 假 CandidateRepository ---
    def mark_candidate_done(self, candidate_id: int) -> None:
        self.calls.append(("done", candidate_id))

    def mark_candidate_failed(self, candidate_id: int) -> None:
        self.calls.append(("failed", candidate_id))

    def mark_candidate_skipped(self, candidate_id: int) -> None:
        self.calls.append(("skipped", candidate_id))

    # --- 假 AssetActions ---
    def ensure_album(self, title: str) -> Optional[AlbumRef]:
        self.calls.append(("ensure_album", title))
        return AlbumRef(uuid=self.album_uuid, title=title)

    def add_to_album(self, album: AlbumRef, asset_uuid: UUID) -> bool:
        self.calls.append(("add_to_album", album.title, str(asset_uuid)))
        return True

    def add_tags(self, asset_uuid: UUID, tag_paths) -> int:
        self.calls.append(("add_tags", tuple(tag_paths), str(asset_uuid)))
        return len(tag_paths)


def test_service_runs_rule_actions_after_the_asset_is_inserted():
    recorder = _Recorder()
    service, sources = _service(recorder, actions=recorder)

    candidate = _candidate(path="walls/catppuccin-mocha.png")
    asset = _asset(file_path="walls/catppuccin-mocha.png")
    totals = _totals()

    service._finalize(candidate, asset, totals)

    written = recorder.inserted[0]
    assert written.city == "Kyoto" and written.is_favorite == 1
    assert totals["ok"] == 1

    # 顺序：先插库、再收口候选、再动作（入库前主键不存在）
    kinds = [call[0] for call in recorder.calls]
    assert kinds[:3] == ["insert", "done", "ensure_album"]
    assert ("ensure_album", "Wallpapers") in recorder.calls
    assert ("ensure_album", "Catppuccin") in recorder.calls
    assert sum(1 for call in recorder.calls if call[0] == "add_to_album") == 2
    assert (
        "add_tags",
        ("source/wallpapers", "palette/catppuccin"),
        str(asset.uuid),
    ) in recorder.calls
    # 源规则只从 DB 读一次（"启动时单次加载"）：后面再有资产也不重读。
    assert sources.calls == 1

    totals.clear()
    totals.update(_totals())
    service._finalize(
        _candidate(id=12, path="walls/catppuccin-latte.png"),
        _asset(file_path="walls/catppuccin-latte.png"),
        totals,
    )
    assert sources.calls == 1


def test_service_skips_actions_when_the_insert_is_a_duplicate():
    class _Duplicate(_Recorder):
        def insert_asset(self, dto: AssetCreate) -> AssetInsertResult:
            self.calls.append(("insert", dto.file_path))
            return AssetInsertResult(AssetInsertStatus.DUPLICATE)

    recorder = _Duplicate()
    service, _sources = _service(recorder, actions=recorder)
    totals = _totals()

    service._finalize(_candidate(), _asset(), totals)

    assert totals["skipped"] == 1
    assert ("ensure_album", "Wallpapers") not in recorder.calls


def test_action_failure_keeps_the_asset_and_closes_the_candidate():
    class _BrokenActions(_Recorder):
        def ensure_album(self, title: str) -> Optional[AlbumRef]:
            raise RuntimeError("albums table is on fire")

    recorder = _BrokenActions()
    service, _sources = _service(recorder, actions=recorder)
    totals = _totals()

    service._finalize(_candidate(), _asset(), totals)

    assert totals["ok"] == 1
    # 字段改写（walls 规则）照常落库；崩掉的是相簿动作，不影响既有结果。
    assert recorder.inserted[0].city == "Shanghai"
    assert ("done", 11) in recorder.calls


def test_without_actions_the_asset_still_lands():
    recorder = _Recorder()
    service, _sources = _service(recorder)                  # 没有 actions
    totals = _totals()

    service._finalize(_candidate(), _asset(), totals)

    assert totals["ok"] == 1
    # 字段改写照常生效（只有相簿 / 标签动作被丢弃 —— 没有出口）
    assert recorder.inserted[0].city == "Shanghai"
    assert [call[0] for call in recorder.calls] == ["insert", "done"]


# --------------------------------------------------------------------------- #
# 六、落库往返：JSON 列 + 真实的相簿 / 标签写
# --------------------------------------------------------------------------- #
@dataclass
class _Databases:
    connector: Connector
    source: IngestSourceRepository
    albums: AlbumRepository
    view: ViewRepository
    tags: TagRepository
    assets: AssetRepository

    def import_repo(self):
        from albuswall.repositories.import_ import ImportRepository

        return ImportRepository(self.connector)


@pytest.fixture
def databases(tmp_path: Path):
    db_file = tmp_path / "data" / "db.db"
    connector = Connector(db_file, schema_file=DEFAULT_SCHEMA_FILE)
    connector.connect()                       # 建表
    yield _Databases(
        connector=connector,
        source=IngestSourceRepository(connector),
        albums=AlbumRepository(connector),
        view=ViewRepository(connector),
        tags=TagRepository(connector),
        assets=AssetRepository(connector),
    )
    connector.close()


def test_import_rules_round_trip_through_the_database(databases):
    source_id = databases.source.create(IngestSourceCreate(
        title="Walls",
        source_path="/media/walls",
        import_rules=RULES_JSON,
    ))

    reloaded = databases.source.get_sync_candidate(source_id)

    assert reloaded is not None
    assert reloaded.import_rules == json.loads(json.dumps(RULES_JSON))


def test_source_defaults_to_no_rules(databases):
    source_id = databases.source.create(IngestSourceCreate(
        title="Other", source_path="/media/other",
    ))

    reloaded = databases.source.get_sync_candidate(source_id)

    assert reloaded is not None and reloaded.import_rules == []


def test_rules_create_album_and_tags_when_the_asset_lands(databases):
    source_id = databases.source.create(IngestSourceCreate(
        title="Walls",
        source_path="/media/walls",
        import_rules=RULES_JSON,
    ))

    class _Candidates:
        def mark_candidate_done(self, candidate_id: int) -> None:
            self.done = candidate_id

        def mark_candidate_failed(self, candidate_id: int) -> None:
            raise AssertionError("candidate must not fail")

    actions = RepositoryAssetActions(
        databases.assets,
        databases.tags,
        RepositoryAlbumDirectory(databases.albums, databases.view),
    )
    service = ImportService(
        databases.import_repo(), _Candidates(), None, databases.source,
        actions=actions,
    )

    candidate = _candidate(
        path="walls/catppuccin-mocha.png", source_id=source_id,
    )
    asset = _asset(
        uuid=candidate.uuid,
        file_path="walls/catppuccin-mocha.png",
        original_name="catppuccin-mocha.png",
        source_id=source_id,
    )
    totals = _totals()

    service._finalize(candidate, asset, totals)

    assert totals["ok"] == 1
    stored = databases.view.get_asset(candidate.uuid)
    assert stored is not None
    assert (stored.city, stored.is_favorite) == ("Kyoto", True)

    album = databases.view.find_album_by_title("Catppuccin")
    assert album is not None
    assert databases.albums.count_members(album.uuid) == 1

    tag_uuids = databases.tags.get_tag_uuids_of_asset(candidate.uuid)
    assert len(tag_uuids) == 2
    labels = {
        databases.tags.get_tag(uuid).display_name for uuid in tag_uuids
    }
    assert labels == {"wallpapers", "catppuccin"}
    # tag 路径是嵌套的：source/wallpapers、palette/catppuccin
    parents = {
        databases.tags.get_tag(uuid).parent_uuid for uuid in tag_uuids
    }
    assert len(parents) == 2 and None not in parents


# --------------------------------------------------------------------------- #
# 七、装配：容器里两个槽位都在，schema 版本跟着走
# --------------------------------------------------------------------------- #
def test_schema_has_the_import_rules_column(databases):
    from albuswall.infrastructure.database.connector import SCHEMA_VERSION

    # v1 是「第一个带迁移通道」的版本，编号从它重新起算；``import_rules`` 就在
    # 这个形态里，所以当前版本号至少是 1。
    assert SCHEMA_VERSION >= 1
    columns = {
        row["name"] for row in databases.connector.connect().execute(
            "PRAGMA table_info(ingest_source)").fetchall()
    }
    assert "import_rules" in columns


def test_container_wires_rules_and_actions(tmp_path):
    from albuswall.core import Container
    from albuswall.repositories.candidate import CandidateRepository
    from albuswall.repositories.import_ import ImportRepository
    from albuswall.service import _ARG_MAP, Services, register_service

    # 装配表里两个槽位都在（漏了 import_actions 就等于静默丢掉相簿 / 标签）
    assert "import_actions" in Services.__annotations__
    assert "import_actions" in _ARG_MAP

    main_conn = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    cache_conn = Connector(tmp_path / "cache" / "cache.db")

    class _Task:
        def submit(self, *args, **kwargs):
            raise AssertionError("no submit")

    class _Trigger:
        def start(self, *args, **kwargs):
            pass

        def stop(self, *args, **kwargs):
            pass

    class _Reconciler:
        def register(self, *args, **kwargs):
            pass

        def unregister(self, *args, **kwargs):
            pass

    container = Container()
    container.set("ingest_source_repo", IngestSourceRepository(main_conn))
    container.set("view_repo", ViewRepository(main_conn))
    container.set("album_repo", AlbumRepository(main_conn))
    container.set("asset_repo", AssetRepository(main_conn))
    container.set("tag_repo", TagRepository(main_conn))
    container.set("import_repo", ImportRepository(main_conn))
    container.set("candidate_repo", CandidateRepository(cache_conn))
    container.set("task_service", _Task())
    container.set("trigger_facade", _Trigger())
    container.set("reconciler", _Reconciler())
    container.set("ipc_service", None)
    try:
        register_service(container)

        actions = container.get("import_actions")
        assert isinstance(actions, RepositoryAssetActions)

        service = container.get("import_service")
        # 链首永远是源规则钩子；容器里没有 import_asset_mutators → 只有它。
        assert len(service.mutator_chain) == 1
        assert isinstance(service.mutator_chain[0], RuleBasedMutator)
        assert service._actions is actions
    finally:
        main_conn.close()
        cache_conn.close()


# --------------------------------------------------------------------------- #
# 八、装配：源配置一变就重读规则（"启动时读一次" + "改完即生效"）
# --------------------------------------------------------------------------- #
def test_source_changed_reloads_the_rules_snapshot():
    from albuswall.service import _wire_source_rules_reload
    from albuswall.utils.signals import Signal

    class _SourceService:
        def __init__(self) -> None:
            self.source_changed = Signal(name="source_changed")
            self.source_created = Signal(name="source_created")

    class _ImportService:
        def __init__(self) -> None:
            self.reloads = 0

        def reload_import_rules(self) -> None:
            self.reloads += 1

    class _Container:
        def __init__(self, services) -> None:
            self._services = services

        def get(self, key: str, default=None):
            return self._services.get(key, default)

    sources, imports = _SourceService(), _ImportService()
    _wire_source_rules_reload(_Container({
        "source_service": sources,
        "import_service": imports,
    }))

    assert imports.reloads == 0
    sources.source_changed.emit(sources, source_id=3)
    assert imports.reloads == 1


def test_source_created_also_reloads_the_rules_snapshot():
    """新建源就要重载 —— 它在同一轮 ``emit`` 里就会排扫描任务。

    不接这条的后果（真机踩过）：带规则的新源一建好就开始导入，快照里却还没有
    这个源的规则，第一批 90 条资产的 ``taken_at`` 全成了 Exif 时间。
    """
    from albuswall.service import _wire_source_rules_reload
    from albuswall.utils.signals import Signal

    class _SourceService:
        def __init__(self) -> None:
            self.source_changed = Signal(name="source_changed")
            self.source_created = Signal(name="source_created")

    class _ImportService:
        def __init__(self) -> None:
            self.reloads = 0

        def reload_import_rules(self) -> None:
            self.reloads += 1

    class _Container:
        def __init__(self, services) -> None:
            self._services = services

        def get(self, key: str, default=None):
            return self._services.get(key, default)

    sources, imports = _SourceService(), _ImportService()
    _wire_source_rules_reload(_Container({
        "source_service": sources,
        "import_service": imports,
    }))

    sources.source_created.emit(sources, source_id=4)
    sources.source_changed.emit(sources, source_id=4)

    assert imports.reloads == 2


# --------------------------------------------------------------------------- #
# 九、规则的两段人话（界面列表 / 命令行摘要共用）
# --------------------------------------------------------------------------- #
def test_a_rule_describes_its_conditions_and_actions():
    (rule,) = ImportRuleSet.from_json([{
        "name": "walls",
        "match": {"parent_dirs": ["walls", "hyprland/*"],
                  "suffixes": ["PNG", ".tar.gz"]},
        "set": {"city": "Shanghai", "is_favorite": 1},
        "albums": ["Wallpapers"],
        "tags": ["source/walls"],
    }]).rules

    # 条件按解析后的语义说：尾缀已归一（带点、小写），组内用 ``, `` 分隔
    assert rule.describe_conditions() == (
        "dirs: walls, hyprland/* · suffix: .png, .tar.gz")
    # 处理按执行顺序说：先字段、再相簿、最后标签
    assert rule.describe_actions() == (
        "set city=Shanghai, is_favorite=1 · album Wallpapers · tags source/walls")


def test_an_unconstrained_rule_says_star_and_no_action():
    (empty,) = ImportRuleSet.from_json([{}]).rules

    assert empty.describe_conditions() == "*"          # 全部资产
    assert empty.describe_actions() == ""              # 什么都不做


def test_rule_descriptions_ignore_fields_the_importer_dropped():
    (rule,) = ImportRuleSet.from_json(
        [{"set": {"city": "X", "no_such_column": 1}}]
    ).rules

    # 认不出的列在解析期就丢了 —— 描述里也不该出现
    assert rule.describe_actions() == "set city=X"
