# test_importer_mutators: 落库前改写链（``service/importer/mutators.py``）的契约。

"""这一层是"候选 → 资产"之间唯一的可插入点，所以这里钉的是**边界**而不是实现：

* **空链恒等**：没注册任何钩子时，``insert_asset`` 收到的就是
  ``process_candidate`` 产出的那个 DTO（同一个对象）—— 这是"不影响现有行为"
  的可执行版本；
* **信息完整**：钩子拿得到候选的全部字段（``AssetCandidateCache`` 全列）、
  该候选的源快照、以及本轮这一批的全部候选；
* **任意字段**：``AssetDraft`` 的写白名单就是 ``AssetCreate.COLUMNS``，19 个
  字段都能改，改完折回不可变 DTO；
* **顺序 / fail-open**：按注册顺序串行，单个钩子抛异常只跳过它自己。

用例都是纯内存的（假仓储 + 直接调 ``_finalize``）：``_finalize`` 是"改写链 +
落库"的交界，正好一个函数就能钉住。
"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest

from albuswall.common.enums import CandidateStatus, FileTypeCheckMode
from albuswall.dto.import_ import AssetCandidateCache, AssetCreate
from albuswall.dto.source.query import IngestSourceSnapshot
from albuswall.repositories.import_ import AssetInsertResult, AssetInsertStatus
from albuswall.service.importer import ImportService
from albuswall.service.importer.mutators import (
    AssetDraft,
    AssetMutationContext,
    apply_asset_mutators,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 构造工具
# --------------------------------------------------------------------------- #
def _asset(**overrides) -> AssetCreate:
    fields = {
        "uuid": uuid4(),
        "file_path": "shots/a.jpg",
        "original_name": "a.jpg",
        "mime_type": "image/jpeg",
        "file_hash": "h1",
        "source_id": 3,
        "file_size": 1024,
        "width": 1920,
        "height": 1080,
    }
    fields.update(overrides)
    return AssetCreate(**fields)


def _candidate(**overrides) -> AssetCandidateCache:
    fields = {
        "id": 7,
        "uuid": uuid4(),
        "path": "shots/a.jpg",
        "source_id": 3,
        "mime_type": "image/jpeg",
        "created_at": "2024-01-01 00:00:00",
        "status": CandidateStatus.PENDING,
        "claimed_by": None,
        "claimed_at": None,
    }
    fields.update(overrides)
    return AssetCandidateCache(**fields)


def _context(candidate=None, source=None, batch=()) -> AssetMutationContext:
    return AssetMutationContext(
        candidate=candidate or _candidate(), source=source, batch=batch,
    )


def _totals() -> dict:
    return {"ok": 0, "failed": 0, "skipped": 0, "retry": 0, "timeout": 0}


class _FakeImportRepository:
    """只记下 ``insert_asset`` 收到了什么，其它一概不管。"""

    def __init__(self) -> None:
        self.inserted: list[AssetCreate] = []

    def insert_asset(self, dto: AssetCreate) -> AssetInsertResult:
        self.inserted.append(dto)
        return AssetInsertResult(AssetInsertStatus.INSERTED, dto.uuid)


class _FakeCandidateRepository:
    def __init__(self) -> None:
        self.done: list[int] = []
        self.failed: list[int] = []
        self.skipped: list[int] = []

    def mark_candidate_done(self, candidate_id: int) -> None:
        self.done.append(candidate_id)

    def mark_candidate_failed(self, candidate_id: int) -> None:
        self.failed.append(candidate_id)

    def mark_candidate_skipped(self, candidate_id: int) -> None:
        self.skipped.append(candidate_id)


def _service(mutators=None):
    repo = _FakeImportRepository()
    candidates = _FakeCandidateRepository()
    # task / source_repo 与本组契约无关：_finalize 不碰它们。
    service = ImportService(repo, candidates, None, None, mutators)
    return service, repo, candidates


# --------------------------------------------------------------------------- #
# 空链 = 恒等（"不影响现有行为"）
# --------------------------------------------------------------------------- #
def test_empty_chain_returns_the_very_same_dto():
    asset = _asset()

    assert apply_asset_mutators((), asset, _context()) is asset


def test_without_mutators_the_repository_receives_the_original_object():
    service, repo, candidates = _service()
    candidate, asset = _candidate(), _asset()
    totals = _totals()

    service._finalize(candidate, asset, totals)

    assert repo.inserted == [asset]
    assert repo.inserted[0] is asset                    # 同一个对象，未被复制
    assert candidates.done == [candidate.id]
    assert totals["ok"] == 1


# --------------------------------------------------------------------------- #
# 钩子看到的"全部候选资产信息"
# --------------------------------------------------------------------------- #
def test_mutator_sees_every_candidate_field_source_and_batch():
    seen = {}

    def spy(draft, context):
        seen["candidate"] = context.candidate
        seen["source"] = context.source
        seen["source_path"] = context.source_path
        seen["batch"] = tuple(context.batch)

    first = _candidate(id=1, path="shots/1.jpg")
    second = _candidate(id=2, path="shots/2.jpg", status=CandidateStatus.PENDING)
    batch = (first, second)
    source = IngestSourceSnapshot(id=3, source_path="/media/photos")

    apply_asset_mutators((spy,), _asset(), _context(second, source, batch))

    # 候选的全列都在（含 DB 生成 / 抢占字段），不是"只有路径 + mime"。
    candidate = seen["candidate"]
    assert candidate is second
    assert (candidate.id, candidate.path, candidate.source_id) == (2, "shots/2.jpg", 3)
    assert candidate.mime_type == "image/jpeg"
    assert candidate.created_at == "2024-01-01 00:00:00"
    assert candidate.status is CandidateStatus.PENDING
    assert candidate.claimed_by is None and candidate.claimed_at is None

    # 源快照与"本轮这一批"也能拿到（跨条决策的信息基础）。
    assert seen["source"] is source
    assert seen["source_path"] == "/media/photos"
    assert seen["batch"] == batch


def test_context_source_is_absent_for_manual_imports():
    seen = {}

    def spy(draft, context):
        seen["source"] = context.source
        seen["source_path"] = context.source_path

    apply_asset_mutators((spy,), _asset(source_id=0), _context())

    assert seen["source"] is None
    assert seen["source_path"] == ""


# --------------------------------------------------------------------------- #
# 任意字段可改
# --------------------------------------------------------------------------- #
def test_mutator_can_rewrite_every_asset_field():
    asset = _asset()
    new_uuid = uuid4()

    def rewrite_everything(draft, context):
        draft.uuid = new_uuid
        draft.file_path = "moved/renamed.png"
        draft.source_id = 0
        draft.thumb_path = "/cache/thumbs"
        draft.thumb_small_path = "s.png"
        draft.thumb_medium_path = "m.png"
        draft.thumb_large_path = "l.png"
        draft.original_name = "renamed.png"
        draft.mime_type = "image/png"
        draft.file_hash = "h2"
        draft.file_size = 42
        draft.width = 640
        draft.height = 480
        draft.taken_at = "2024-05-01T10:00:00"
        draft.city = "Shanghai"
        draft.exif_json = '{"Make": "FUJIFILM"}'
        draft.is_favorite = 4
        draft.is_deleted = True
        draft.deleted_at = "2024-06-01 00:00:00"

    result = apply_asset_mutators((rewrite_everything,), asset, _context())

    assert result.uuid == new_uuid
    assert result.file_path == "moved/renamed.png"
    assert result.source_id == 0
    assert (result.thumb_path, result.thumb_small_path,
            result.thumb_medium_path, result.thumb_large_path) == (
        "/cache/thumbs", "s.png", "m.png", "l.png")
    assert result.original_name == "renamed.png"
    assert (result.mime_type, result.file_hash) == ("image/png", "h2")
    assert (result.file_size, result.width, result.height) == (42, 640, 480)
    assert result.taken_at == "2024-05-01T10:00:00"
    assert result.city == "Shanghai"
    assert result.exif_json == '{"Make": "FUJIFILM"}'
    assert result.is_favorite == 4
    assert result.is_deleted is True
    assert result.deleted_at == "2024-06-01 00:00:00"

    # 入参是 frozen DTO：钩子改的是草稿，原对象一个字段都不许变。
    assert asset.file_path == "shots/a.jpg"
    assert asset.city is None
    assert isinstance(result, AssetCreate)


def test_unknown_field_name_is_rejected_not_swallowed():
    draft = AssetDraft(_asset())

    with pytest.raises(AttributeError):
        # 拼错的字段名要报错（不是静默建一个新属性）。
        setattr(draft, "citty", "typo")  # noqa: B010
    with pytest.raises(AttributeError):
        getattr(draft, "citty")  # noqa: B009 —— 读也一样，报同一个错


# --------------------------------------------------------------------------- #
# 顺序 / 替换 / fail-open
# --------------------------------------------------------------------------- #
def test_chain_runs_in_registration_order_and_sees_previous_edits():
    order = []

    def first(draft, context):
        order.append("first")
        draft.city = "one"

    def second(draft, context):
        order.append("second")
        assert draft.city == "one"                      # 看到上一步的结果
        draft.city += "-two"

    result = apply_asset_mutators((first, second), _asset(), _context())

    assert order == ["first", "second"]
    assert result.city == "one-two"


def test_mutator_may_return_a_replacement_asset_or_draft():
    original = _asset()

    def as_asset(draft, context):
        return replace(original, city="from-dto")

    result = apply_asset_mutators((as_asset,), original, _context())
    assert result.city == "from-dto"

    def as_draft(draft, context):
        return AssetDraft(replace(original, city="from-draft"))

    result = apply_asset_mutators((as_draft,), original, _context())
    assert result.city == "from-draft"


def test_raising_mutator_is_skipped_and_the_rest_still_run():
    def boom(draft, context):
        draft.city = "written-but-then-lost"
        raise RuntimeError("hook bug")

    def afterwards(draft, context):
        draft.exif_json = "{}"

    result = apply_asset_mutators((boom, afterwards), _asset(), _context())

    # boom 的异常被吞（记日志）+ 它的副作用不保留；后面的钩子照常跑。
    assert result.exif_json == "{}"
    assert result.city != "written-but-then-lost"
    assert result.file_path == "shots/a.jpg"


def test_a_broken_chain_never_breaks_the_import():
    asset = _asset()

    def boom(draft, context):
        raise RuntimeError("hook bug")

    only_broken = apply_asset_mutators((boom,), asset, _context())
    assert only_broken == asset


# --------------------------------------------------------------------------- #
# 服务侧接线：注册 / 清空 / 写库前生效
# --------------------------------------------------------------------------- #
def test_finalize_applies_mutators_before_insert_and_closes_the_candidate():
    seen = {}

    def stamp(draft, context):
        seen["candidate"] = context.candidate
        seen["source"] = context.source
        seen["batch"] = tuple(context.batch)
        draft.city = "from-hook"
        draft.is_favorite = 5

    service, repo, candidates = _service([stamp])
    candidate, asset = _candidate(), _asset()
    source = IngestSourceSnapshot(id=3, source_path="/media/photos")
    totals = _totals()

    service._finalize(candidate, asset, totals, {3: source}, (candidate,))

    written = repo.inserted[0]
    assert written.city == "from-hook" and written.is_favorite == 5
    assert written.file_hash == asset.file_hash          # 没被碰的字段原样保留
    assert seen["candidate"] is candidate
    assert seen["source"] is source
    assert seen["batch"] == (candidate,)
    assert candidates.done == [candidate.id]
    assert totals["ok"] == 1


def test_register_and_clear_asset_mutators():
    service, repo, _candidates = _service()
    assert service.asset_mutators == ()

    def hook(draft, context):
        draft.city = "registered"

    service.register_asset_mutator(hook)
    assert service.asset_mutators == (hook,)

    totals = _totals()
    service._finalize(_candidate(), _asset(), totals)
    assert repo.inserted[0].city == "registered"

    service.clear_asset_mutators()
    assert service.asset_mutators == ()

    service._finalize(_candidate(id=8), _asset(file_path="shots/b.jpg"), totals)
    assert repo.inserted[1].city is None                 # 回到恒等变换

    with pytest.raises(TypeError):
        service.register_asset_mutator(object())


def test_mutated_file_path_drives_the_duplicate_judgement():
    """钩子改了 ``file_path``，重复判定跟着**新**路径走（写谁就是谁）。"""

    class _DuplicateRepo:
        def __init__(self) -> None:
            self.seen = ""

        def insert_asset(self, dto: AssetCreate) -> AssetInsertResult:
            self.seen = dto.file_path
            return AssetInsertResult(AssetInsertStatus.DUPLICATE)

    repo = _DuplicateRepo()
    candidates = _FakeCandidateRepository()

    def redirect(draft, context):
        draft.file_path = "elsewhere/a.jpg"

    service = ImportService(repo, candidates, None, None, [redirect])
    totals = _totals()

    service._finalize(_candidate(), _asset(), totals)

    assert repo.seen == "elsewhere/a.jpg"
    assert candidates.skipped == [7]
    assert totals["skipped"] == 1


def test_source_map_lookup_uses_the_candidate_source_id():
    seen = {}

    def spy(draft, context):
        seen["source_id"] = (context.candidate.source_id,
                             context.source.id if context.source else None)

    other = IngestSourceSnapshot(id=9, source_path="/elsewhere")
    mine = IngestSourceSnapshot(
        id=3, source_path="/media/photos",
        file_type_check=FileTypeCheckMode.MAGIC,
    )
    service, _repo, _candidates = _service([spy])

    service._finalize(_candidate(source_id=3), _asset(),
                      _totals(), {9: other, 3: mine}, ())

    assert seen["source_id"] == (3, 3)
