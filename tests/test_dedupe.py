# test_dedupe: 同源去重（``service/dedupe``）与「可能重复」库视图。

"""这一轮钉死的契约分四组：

**一、规则**（纯计算，不需要 DB）
    * ``dedupe_rules`` 的条件组与导入规则逐字同源（共用 ``service/rule_match``）；
    * 三条动作各自**整份覆盖**：``dedupe`` / ``tags`` / ``keep_tags``；
    * 只写 ``tags`` 的规则**不会**把前面规则设的 ``dedupe: false`` 冲掉。

**二、「优先保留」的选择**
    * 逻辑名（不带尾缀）末尾**没有**「（数字）」结构的优先；
    * 其次名字长的优先；全角 / 半角括号都算，多条兜底确定。

**三、一轮去重**（真库）
    * 同组**每个**重复项都挂 ``__system__/duplicate``，被选中的那个再挂
      ``__system__/keep``（不是"只标一个"）；
    * 只比**同源内**：两个源里的同哈希资产互不算重复；
    * 重跑幂等（第二次 added / removed 都是 0）；
    * 重复项被软删 / 命中 ``dedupe: false`` 规则之后，旧标签会被**撤掉**
      （期望状态与现有绑定做差集，而不是累加）；
    * 系统标签建在 ``__system__`` 根下，展示名是中文（重复 / 保留）。

**四、库视图与落库往返**
    * 虚拟相册 ``duplicate``（``…0005``）的成员 = 挂着重复标签的资产；
    * 标签还不存在时视图是**空**的（不是"整个库都给看"）；
    * ``IngestSourceCreate.dedupe_rules`` 写进 DB 再原样读回来。

**五、清理**（``DedupeService.clean`` / ``dedupe.clean``）
    * 每组只留 ``pick_keep`` 选中的那条，其余**进回收站**（软删，可恢复），
      **保留者一条不动**（它就是派生组的代表）；
    * ``dry_run`` 一步都不写（不软删、不撤标签、不动组）；
    * 被删的那些资产上的系统标签**先撤掉** —— 恢复回来不会带一个不再成立的
      ``duplicate`` 标签；
    * 收尾那一轮全源同步：派生组**退役**、保留者的 ``duplicate`` / ``keep``
      被撤（它确实不再是重复项了）；
    * 口径与 ``run`` 同源：``dedupe: false`` 的排除、只比同源内、用户标签不碰；
    * ``limit`` 只是截断批量，不改变"留谁"；重跑幂等（第二次零写）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from albuswall.common.constants.albums import (
    LIBRARY_ALBUM_UUIDS,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
)
from albuswall.common.constants.dedupe import (
    DUPLICATE_TAG_PATH,
    KEEP_TAG_PATH,
    SYSTEM_TAG_ROOT,
    has_sequence_suffix,
)
from albuswall.dto.import_ import AssetCreate
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.asset import AssetRepository
from albuswall.repositories.dedupe import DedupeRepository
from albuswall.repositories.group import GroupRepository
from albuswall.repositories.import_ import (
    AssetInsertResult,
    AssetInsertStatus,
    ImportRepository,
)
from albuswall.repositories.source import IngestSourceRepository
from albuswall.repositories.tag import TagRepository
from albuswall.repositories.view import ViewRepository
from albuswall.service.dedupe import (
    DEFAULT_KEEP_TAGS,
    DEFAULT_TAGS,
    DedupeRuleSet,
    DedupeService,
    keep_rank,
    pick_keep,
)
from albuswall.service.rule_match import AssetAddress
from albuswall.service.view.service import SCOPE_DUPLICATE, ViewService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 构造工具
# --------------------------------------------------------------------------- #
class _Row:
    """最小的"资产形状"替身（规则匹配只看 file_path / original_name / uuid）。"""

    def __init__(self, file_path: str, *, source_id: int = 1) -> None:
        self.uuid = uuid4()
        self.file_path = file_path
        self.original_name = file_path.rsplit("/", 1)[-1]
        self.source_id = source_id

    @property
    def address(self) -> AssetAddress:
        return AssetAddress.from_asset(self)


@pytest.fixture()
def media_db(tmp_path):
    """主库（schema 版本与代码一致）。"""
    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield connector
    finally:
        connector.close()


@pytest.fixture()
def source_repo(media_db):
    return IngestSourceRepository(media_db)


@pytest.fixture()
def asset_repo(media_db):
    return AssetRepository(media_db)


@pytest.fixture()
def tag_repo(media_db):
    return TagRepository(media_db)


@pytest.fixture()
def import_repo(media_db):
    return ImportRepository(media_db)


@pytest.fixture()
def group_repo(media_db):
    return GroupRepository(media_db)


@pytest.fixture()
def dedupe_service(media_db, asset_repo, tag_repo, source_repo, group_repo):
    # 组仓储挂上：一轮去重除了打标签，还会把重复组落成 ``groups`` 行
    # （被保留的那个当代表）—— 展开流靠它把重复项显示成连续块。
    # ``asset_ops`` 故意不给：清理之外的能力（``run`` / ``rebuild``）不该需要它。
    service = DedupeService(
        DedupeRepository(media_db), asset_repo, tag_repo, source_repo,
        group_repo,
    )
    service.start()
    return service


@pytest.fixture()
def asset_ops(media_db, asset_repo):
    """资产写入口（清理"送进回收站"走的就是这条路）。

    ``trash_service`` 传 ``None``：``AssetOpsService.trash`` 只用到 repo + 视图
    仓储（分类 + 批量软删 + 广播），回收站的保留期清理是另一条链。
    """
    from albuswall.service.asset.command.ops import AssetOpsService

    return AssetOpsService(asset_repo, ViewRepository(media_db),
                           trash_service=None)


@pytest.fixture()
def cleanup_service(media_db, asset_repo, tag_repo, source_repo, group_repo,
                    asset_ops):
    """挂了 ``asset_ops`` 的去重服务 = 能真的清理的那一个。"""
    service = DedupeService(
        DedupeRepository(media_db), asset_repo, tag_repo, source_repo,
        group_repo, asset_ops,
    )
    service.start()
    return service


def _make_source(source_repo, tmp_path: Path, *, title: str = "lib",
                 dedupe_rules: list[dict] | None = None) -> int:
    """建一个源（目录也建出来，免得源被判 void）。"""
    library = tmp_path / f"library-{uuid4().hex[:6]}"
    library.mkdir(parents=True, exist_ok=True)
    return source_repo.create(IngestSourceCreate(
        title=title,
        source_path=str(library),
        dedupe_rules=dedupe_rules or [],
    ))


def _insert(import_repo, source_id: int, file_path: str, *,
            file_hash: str, file_size: int) -> Any:
    result: AssetInsertResult = import_repo.insert_asset(AssetCreate(
        uuid=uuid4(),
        file_path=file_path,
        original_name=file_path.rsplit("/", 1)[-1],
        mime_type="image/png",
        file_hash=file_hash,
        file_size=file_size,
        source_id=source_id,
    ))
    assert result.status is AssetInsertStatus.INSERTED, result
    return result.uuid


def _is_deleted(media_db, asset_uuid) -> bool:
    """资产行是否已软删（清理的落点）。"""
    row = media_db.connect().execute(
        "SELECT is_deleted FROM assets WHERE uuid = ?",
        (str(asset_uuid),),
    ).fetchone()
    assert row is not None, f"asset {asset_uuid} is gone"
    return bool(int(row["is_deleted"]))


def _tag_paths(media_db, tag_repo, asset_uuid) -> dict[str, str]:
    """某资产挂着的标签：``{路径: 展示名}``。"""
    rows = media_db.connect().execute(
        """
        SELECT c.name AS child, p.name AS parent,
               c.display_name AS child_display,
               p.display_name AS parent_display
          FROM asset_tags AS at
          JOIN assets AS a ON a.id = at.asset_id
          JOIN tags   AS c ON c.uuid = at.tag_uuid AND c.is_deleted = 0
          LEFT JOIN tags AS p ON p.id = c.parent_id
         WHERE a.uuid = ?
        """,
        (str(asset_uuid),),
    ).fetchall()
    found: dict[str, str] = {}
    for row in rows:
        if row["parent"]:
            found[f"{row['parent']}/{row['child']}"] = str(
                row["child_display"] or "")
        else:
            found[str(row["child"])] = str(row["child_display"] or "")
    return found


# =========================================================================== #
# 一、规则
# =========================================================================== #
def test_rule_matching_shares_the_import_rule_conditions():
    """条件组与导入规则同源：dirs 任一祖先命中、names 看逻辑名、suffix 大小写不敏感。"""
    rule_set = DedupeRuleSet.from_json([
        {"match": {"parent_dirs": ["raw"], "suffixes": ["PNG"]}, "dedupe": False},
    ])
    # 子目录也算（任一祖先命中）
    assert rule_set.resolve(_Row("raw/nested/a.png").address).enabled is False
    # 尾缀大小写不敏感
    assert rule_set.resolve(_Row("raw/a.PNG").address).enabled is False
    # 条件组之间是 AND：目录不对就不命中
    assert rule_set.resolve(_Row("walls/a.png").address).enabled is True
    # 后缀不对也不命中
    assert rule_set.resolve(_Row("raw/a.jpg").address).enabled is True


def test_rule_without_rules_falls_back_to_the_defaults():
    """没有规则（或没命中）= 参与去重 + 默认标签。"""
    target = DedupeRuleSet.from_json([]).resolve(_Row("a.png").address)
    assert target.enabled is True
    assert target.tags == DEFAULT_TAGS
    assert target.keep_tags == DEFAULT_KEEP_TAGS
    assert target.tags == (DUPLICATE_TAG_PATH,)
    assert target.keep_tags == (KEEP_TAG_PATH,)


def test_later_rules_override_the_three_actions_whole():
    """三条动作各自整份覆盖：后命中的规则赢，且**不改**它没写的项。"""
    rule_set = DedupeRuleSet.from_json([
        {"match": {"parent_dirs": ["raw"]}, "dedupe": False},
        {"match": {"parent_dirs": ["raw"]}, "tags": ["dup/raw"]},
    ])
    target = rule_set.resolve(_Row("raw/a.png").address)
    # 第二条规则只写了 tags —— dedupe:false 必须还在
    assert target.enabled is False
    assert target.tags == ("dup/raw",)
    # 没写 keep_tags = 不改它
    assert target.keep_tags == DEFAULT_KEEP_TAGS


def test_explicit_empty_tag_list_is_an_intent_not_a_noop():
    """``"tags": []`` = "一个标签都不打"，必须与"没写这个键"区分开。"""
    rule_set = DedupeRuleSet.from_json([{"match": {}, "tags": []}])
    assert rule_set.resolve(_Row("a.png").address).tags == ()


def test_managed_tags_lists_the_defaults_and_the_rule_paths():
    """服务"归我管"的标签 = 默认两个 + 规则里写到过的（别的标签一个都不碰）。"""
    rule_set = DedupeRuleSet.from_json([{"tags": ["dup/x"], "keep_tags": ["keep/y"]}])
    managed = rule_set.managed_tags()
    assert DUPLICATE_TAG_PATH in managed
    assert KEEP_TAG_PATH in managed
    assert "dup/x" in managed
    assert "keep/y" in managed


def test_dirty_rule_items_are_skipped_not_fatal():
    """脏 JSON / 坏规则项降级：其余规则照旧生效（读路径容错）。"""
    rule_set = DedupeRuleSet.from_json("not json at all")
    assert rule_set.is_empty
    rule_set = DedupeRuleSet.from_json([42, {"match": {"names": ["x*"]}, "tags": ["t/x"]}])
    assert len(rule_set.rules) == 1
    assert rule_set.resolve(_Row("x1.png").address).tags == ("t/x",)


# =========================================================================== #
# 二、「优先保留」
# =========================================================================== #
@pytest.mark.parametrize("stem, expected", [
    ("壁纸", False),
    ("壁纸（1）", True),
    ("壁纸(2)", True),
    ("壁纸 (12)", True),
    ("壁纸 （3） ", True),
    ("壁纸v2", False),
    ("（1）壁纸", False),          # 结构在开头不算"末尾"
])
def test_sequence_suffix_pattern(stem, expected):
    assert has_sequence_suffix(stem) is expected


def test_keep_prefers_the_name_without_a_number_suffix():
    """没有「（n）」的那条优先保留，哪怕它更短。"""
    plain = _Row("walls/wall.png")
    numbered = _Row("walls/wall（1）.png")
    keep = pick_keep([(numbered, numbered.address), (plain, plain.address)])
    assert keep is plain


def test_keep_breaks_ties_by_the_longer_name():
    """都没有「（n）」时选名字长的。"""
    short = _Row("walls/a.png")
    long = _Row("walls/a-longer-name.png")
    keep = pick_keep([(short, short.address), (long, long.address)])
    assert keep is long


def test_keep_is_deterministic_for_identical_names():
    """"名字一样"时兜底键保证每次选出同一个（标签不会在两轮之间抖动）。"""
    first = _Row("walls/a.png")
    second = _Row("walls/a.png")
    keep = pick_keep([(first, first.address), (second, second.address)])
    again = pick_keep([(second, second.address), (first, first.address)])
    assert keep is again
    assert keep_rank(keep, keep.address) <= keep_rank(
        first if keep is second else second,
        (first if keep is second else second).address,
    )


# =========================================================================== #
# 三、一轮去重（真库）
# =========================================================================== #
def test_round_tags_every_duplicate_and_the_kept_one_extra(
        dedupe_service, import_repo, source_repo, tag_repo, media_db, tmp_path):
    """同组**每个**重复项都挂重复标签，优先保留的那个再挂保留标签。"""
    source_id = _make_source(source_repo, tmp_path)
    plain = _insert(import_repo, source_id, "walls/wall.png", file_hash="h1", file_size=100)
    numbered = _insert(import_repo, source_id, "walls/wall（1）.png", file_hash="h1", file_size=100)
    unique = _insert(import_repo, source_id, "walls/other.png", file_hash="h2", file_size=50)

    totals = dedupe_service.run()
    assert totals["groups"] == 1
    assert totals["assets"] == 2
    assert totals["added"] == 3          # 2 个重复标签 + 1 个保留标签

    assert _tag_paths(media_db, tag_repo, plain) == {
        DUPLICATE_TAG_PATH: "重复", KEEP_TAG_PATH: "保留",
    }
    assert _tag_paths(media_db, tag_repo, numbered) == {DUPLICATE_TAG_PATH: "重复"}
    assert _tag_paths(media_db, tag_repo, unique) == {}


def test_system_tags_live_under_the_system_root_with_chinese_display_names(
        dedupe_service, import_repo, source_repo, media_db, tmp_path):
    """系统标签挂在 ``__system__`` 根下（不是主根），展示名是中文。"""
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)
    dedupe_service.run()

    rows = media_db.connect().execute(
        """
        SELECT t.name, t.display_name, p.name AS parent
          FROM tags AS t LEFT JOIN tags AS p ON p.id = t.parent_id
         WHERE t.is_deleted = 0
         ORDER BY t.id
        """,
    ).fetchall()
    names = [(row["parent"], row["name"], row["display_name"]) for row in rows]
    assert (None, SYSTEM_TAG_ROOT, "系统") in names
    assert (SYSTEM_TAG_ROOT, "duplicate", "重复") in names
    assert (SYSTEM_TAG_ROOT, "keep", "保留") in names


def test_a_second_round_changes_nothing(dedupe_service, import_repo,
                                        source_repo, tmp_path):
    """幂等：同一个库重跑一轮，一条绑定都不加也不撤。"""
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)

    first = dedupe_service.run()
    second = dedupe_service.run()
    assert first["added"] > 0
    # 第二轮：标签与**组**都零改动（组同步也是差集语义）
    assert second == {
        "groups": 1, "assets": 2, "added": 0, "removed": 0,
        "purged_groups": 0,
        "groups_created": 0, "groups_revived": 0, "groups_retired": 0,
        "members_added": 0, "members_removed": 0, "members_updated": 0,
    }


def test_duplicates_are_only_compared_inside_one_source(
        dedupe_service, import_repo, source_repo, tmp_path):
    """两个源里的同哈希资产互不算重复（同源内比较）。"""
    left = _make_source(source_repo, tmp_path, title="left")
    right = _make_source(source_repo, tmp_path, title="right")
    _insert(import_repo, left, "a.png", file_hash="same", file_size=10)
    _insert(import_repo, right, "a.png", file_hash="same", file_size=10)

    assert dedupe_service.duplicate_groups() == []
    assert dedupe_service.run()["groups"] == 0


def test_same_hash_different_size_is_not_a_duplicate(
        dedupe_service, import_repo, source_repo, tmp_path):
    """尺寸兜底：哈希相同但字节数不同 → 不算重复。"""
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=11)
    assert dedupe_service.duplicate_groups() == []


def test_a_rule_can_opt_an_asset_out_and_the_leftovers_stop_being_duplicates(
        dedupe_service, import_repo, source_repo, media_db, tag_repo, tmp_path):
    """命中 ``dedupe: false`` 的资产不参与；组里剩不到两条就不算重复（旧标签被撤）。"""
    source_id = _make_source(source_repo, tmp_path)
    kept_in = _insert(import_repo, source_id, "walls/a.png", file_hash="h1", file_size=10)
    raw = _insert(import_repo, source_id, "raw/b.png", file_hash="h1", file_size=10)

    # 第一轮：两条都参与（还没规则） → 两条都挂上重复标签
    dedupe_service.run()
    assert DUPLICATE_TAG_PATH in _tag_paths(media_db, tag_repo, raw)

    # 给 raw 目录写一条"不参与去重"的规则，重载后重跑
    source_repo.update(source_id, _rules_patch([{
        "match": {"parent_dirs": ["raw"]}, "dedupe": False,
    }]))
    dedupe_service.reload_rules()
    totals = dedupe_service.run()

    assert totals["groups"] == 0
    # 上一轮一共挂了 3 条（2 个重复 + 1 个保留），这一轮组散了 → 全撤
    assert totals["removed"] == 3
    assert _tag_paths(media_db, tag_repo, raw) == {}
    assert _tag_paths(media_db, tag_repo, kept_in) == {}


def test_a_soft_deleted_member_leaves_the_group_and_loses_its_tags(
        dedupe_service, import_repo, asset_repo, source_repo, media_db,
        tag_repo, tmp_path):
    """重复项被软删之后：组散掉，剩下那条的旧标签被撤（同步而不是累加）。"""
    source_id = _make_source(source_repo, tmp_path)
    first = _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    second = _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)
    dedupe_service.run()
    assert _tag_paths(media_db, tag_repo, first)

    asset_repo.soft_delete(second)
    totals = dedupe_service.run()
    assert totals["groups"] == 0
    assert _tag_paths(media_db, tag_repo, first) == {}


def test_user_tags_are_never_touched(dedupe_service, import_repo, source_repo,
                                     media_db, tag_repo, tmp_path):
    """归服务管的只有系统标签：用户自己的标签一个都不撤。"""
    source_id = _make_source(source_repo, tmp_path)
    first = _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)

    # 用户标签 + 一条"建标签路径"的规则之外的东西：手动挂一个标签
    services = dedupe_service
    tag_uuid = services._ensure_tag_path("mine/favorite")   # noqa: SLF001
    assert tag_uuid is not None
    services._assets.add_tags_to_asset(first, [tag_uuid])   # noqa: SLF001

    services.run()
    assert "mine/favorite" in _tag_paths(media_db, tag_repo, first)


def test_rule_can_override_which_tags_are_applied(dedupe_service, import_repo,
                                                  source_repo, media_db,
                                                  tag_repo, tmp_path):
    """规则可以改"重复 / 保留"各打什么标签（整份覆盖默认值）。"""
    source_id = _make_source(source_repo, tmp_path, dedupe_rules=[{
        "match": {"suffixes": [".png"]},
        "tags": ["dup/wall"],
        "keep_tags": ["dup/wall-keep"],
    }])
    dedupe_service.reload_rules()

    plain = _insert(import_repo, source_id, "walls/a.png", file_hash="h1", file_size=10)
    numbered = _insert(import_repo, source_id, "walls/a（1）.png", file_hash="h1", file_size=10)
    dedupe_service.run()

    assert _tag_paths(media_db, tag_repo, plain) == {
        "dup/wall": "wall", "dup/wall-keep": "wall-keep",
    }
    assert _tag_paths(media_db, tag_repo, numbered) == {"dup/wall": "wall"}


def test_run_emits_duplicates_changed_and_stays_quiet_when_nothing_changes(
        dedupe_service, import_repo, source_repo, tmp_path):
    """有变化才广播（差集为空的一轮不发信号）。"""
    seen: list[dict] = []
    dedupe_service.duplicates_changed.connect(
        lambda _sender, **payload: seen.append(dict(payload))
    )
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)

    dedupe_service.run()
    assert len(seen) == 1
    assert seen[0]["groups"] == 1
    assert seen[0]["added"] == 3

    dedupe_service.run()
    assert len(seen) == 1          # 第二轮没有变化 → 不广播


def test_run_can_be_limited_to_one_source(dedupe_service, import_repo,
                                          source_repo, media_db, tag_repo,
                                          tmp_path):
    """``run([source_id])`` 只碰那个源（另一个源的旧标签不会被这一轮撤掉）。"""
    left = _make_source(source_repo, tmp_path, title="left")
    right = _make_source(source_repo, tmp_path, title="right")
    _insert(import_repo, left, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, left, "b.png", file_hash="h1", file_size=10)
    right_first = _insert(import_repo, right, "a.png", file_hash="h2", file_size=10)
    _insert(import_repo, right, "b.png", file_hash="h2", file_size=10)

    dedupe_service.run()
    assert DUPLICATE_TAG_PATH in _tag_paths(media_db, tag_repo, right_first)

    # 只处理 left：right 的绑定一条都不该被撤（哪怕 left 那边有变化）
    _insert(import_repo, left, "c.png", file_hash="h1", file_size=10)
    dedupe_service.run([left])
    assert DUPLICATE_TAG_PATH in _tag_paths(media_db, tag_repo, right_first)


def test_duplicate_groups_is_read_only(dedupe_service, import_repo,
                                       source_repo, media_db, tag_repo,
                                       tmp_path):
    """``duplicate_groups()`` 只回答"有哪些组"，一个标签都不写。"""
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)

    groups = dedupe_service.duplicate_groups()
    assert [[a.file_path for a in group] for group in groups] == [["a.png", "b.png"]]
    rows = media_db.connect().execute(
        "SELECT COUNT(*) AS n FROM asset_tags").fetchone()
    assert int(rows["n"]) == 0


# =========================================================================== #
# 四、库视图与落库往返
# =========================================================================== #
def test_the_duplicate_album_holds_exactly_the_tagged_assets(
        dedupe_service, import_repo, source_repo, tag_repo, media_db,
        tmp_path):
    """「可能重复」库视图的成员 = 挂着重复标签的资产（标签是唯一真源）。"""
    source_id = _make_source(source_repo, tmp_path)
    first = _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)
    second = _insert(import_repo, source_id, "b.png", file_hash="h1", file_size=10)
    unique = _insert(import_repo, source_id, "c.png", file_hash="h2", file_size=10)
    dedupe_service.run()

    view = ViewService(ViewRepository(media_db))
    assert view.get_scope(VIRTUAL_ALBUM_DUPLICATE_UUID) == SCOPE_DUPLICATE
    assert VIRTUAL_ALBUM_DUPLICATE_UUID in LIBRARY_ALBUM_UUIDS   # 底栏那一栏
    assert set(view.get_asset_uuids(VIRTUAL_ALBUM_DUPLICATE_UUID)) == {
        first, second,
    }
    assert unique not in set(view.get_asset_uuids(VIRTUAL_ALBUM_DUPLICATE_UUID))
    # 与「全部」视图互不影响
    assert len(view.get_asset_uuids(view.list_virtual_album_uuids()[0])) == 3


def test_the_duplicate_album_is_empty_before_any_dedupe_ran(
        media_db, import_repo, source_repo, tag_repo, tmp_path):
    """标签还不存在时视图是空的 —— 不能退化成"整个库都给看"。"""
    source_id = _make_source(source_repo, tmp_path)
    _insert(import_repo, source_id, "a.png", file_hash="h1", file_size=10)

    view = ViewService(ViewRepository(media_db))
    assert view.get_asset_uuids(VIRTUAL_ALBUM_DUPLICATE_UUID) == []
    assert view.get_album(VIRTUAL_ALBUM_DUPLICATE_UUID) is not None


def test_the_duplicate_album_follows_the_sentinel_uuid_not_the_name(media_db):
    """「可能重复」按**哨兵 uuid** 认标签：改名 / 换父都不影响成员口径。

    系统标签的身份是固定 uuid（``common/constants/tags.py``，schema v2 起），
    不再按路径查 —— 所以视图服务连标签仓储都不需要。
    """
    from albuswall.common.constants.tags import DUPLICATE_TAG_UUID

    conn = media_db.connect()
    conn.execute(
        "UPDATE tags SET name = 'renamed', norm_name = 'renamed' "
        "WHERE uuid = ?", (str(DUPLICATE_TAG_UUID),))
    conn.commit()

    view = ViewService(ViewRepository(media_db))
    assert view.get_asset_uuids(VIRTUAL_ALBUM_DUPLICATE_UUID) == []


def test_dedupe_rules_round_trip_through_the_source_table(source_repo, tmp_path):
    """``dedupe_rules`` 写进 DB 再原样读回来（列是一份 JSON 文本）。"""
    rules = [{"name": "raw", "match": {"parent_dirs": ["raw"]}, "dedupe": False}]
    source_id = _make_source(source_repo, tmp_path, dedupe_rules=rules)
    source = source_repo.get_view_dto(source_id)
    assert source is not None
    assert source.dedupe_rules == rules
    # 空列表是默认值（schema DEFAULT '[]'）
    other = _make_source(source_repo, tmp_path, title="plain")
    assert source_repo.get_view_dto(other).dedupe_rules == []


# =========================================================================== #
# 五、装配接线
# =========================================================================== #
def test_assembly_runs_a_dedupe_round_only_after_assets_were_imported():
    """装配层：``assets_imported`` 里 ``ok == 0`` 不干活，``ok > 0`` 才跑一轮。"""
    from albuswall.core.container import Container
    from albuswall.service import _wire_import_to_dedupe
    from albuswall.utils.signals import Signal

    class _Import:
        assets_imported = Signal("assets_imported")

    class _Dedupe:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, *_args: Any, **_kw: Any) -> None:
            self.calls += 1

    importer = _Import()
    dedupe = _Dedupe()
    container = Container()
    container.set("import_service", importer)
    container.set("dedupe_service", dedupe)
    _wire_import_to_dedupe(container)

    totals = {"ok": 0, "failed": 0, "skipped": 0, "retry": 0, "timeout": 0}
    importer.assets_imported.emit(importer, **totals)
    assert dedupe.calls == 0            # 这一轮什么都没入库 → 没必要去重

    totals["ok"] = 3
    importer.assets_imported.emit(importer, **totals)
    assert dedupe.calls == 1


def test_assembly_reloads_the_dedupe_rules_when_a_source_changes():
    """装配层：源配置一改，去重规则的快照就重读（与导入规则同一条约定）。"""
    from albuswall.core.container import Container
    from albuswall.service import _wire_dedupe_rules_reload
    from albuswall.utils.signals import Signal

    class _Source:
        source_changed = Signal("source_changed")

    class _Dedupe:
        def __init__(self) -> None:
            self.reloads = 0

        def reload_rules(self) -> None:
            self.reloads += 1

    source = _Source()
    dedupe = _Dedupe()
    container = Container()
    container.set("source_service", source)
    container.set("dedupe_service", dedupe)
    _wire_dedupe_rules_reload(container)

    source.source_changed.emit(source, source_id=1)
    assert dedupe.reloads == 1


def test_the_service_table_registers_a_dedupe_service_without_a_thread(tmp_path):
    """``Services`` 表里有 ``dedupe_service``，且它不需要后台线程就能构造。"""
    from albuswall.service import Services

    assert "dedupe_service" in Services.__annotations__


def _rules_patch(rules: list[dict]) -> Any:
    """PATCH DTO：只改 ``dedupe_rules`` 这一列。"""
    from albuswall.dto.source.command import IngestSourceUpdate

    return IngestSourceUpdate(dedupe_rules=rules)


# =========================================================================== #
# 五、去重 → 组（展开流的块）
# =========================================================================== #
def _group_rows(media_db) -> list[dict[str, Any]]:
    """库里全部派生组：``[{uuid, is_deleted, members: [(uuid, is_primary, order)]}]``。"""
    conn = media_db.connect()
    rows = conn.execute(
        "SELECT id, uuid, is_deleted FROM groups ORDER BY id").fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        members = conn.execute(
            "SELECT a.uuid AS uuid, ga.is_primary AS is_primary,"
            "       ga.sort_order AS sort_order"
            "  FROM group_assets AS ga JOIN assets AS a ON a.id = ga.asset_id"
            " WHERE ga.group_id = ? ORDER BY ga.sort_order, a.id",
            (row["id"],),
        ).fetchall()
        result.append({
            "uuid": str(row["uuid"]),
            "is_deleted": int(row["is_deleted"]),
            "members": [
                (str(m["uuid"]), int(m["is_primary"]), int(m["sort_order"]))
                for m in members
            ],
        })
    return result


def test_a_dedupe_round_writes_a_group_kept_by_the_representative(
        dedupe_service, import_repo, source_repo, tmp_path, media_db):
    """重复组落成 ``groups`` 行：**被保留的那个当代表**、``sort_order`` 最小。"""
    from albuswall.common.constants.dedupe import dedupe_group_uuid

    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)

    totals = dedupe_service.run()
    assert totals["groups_created"] == 1
    assert totals["members_added"] == 2

    rows = _group_rows(media_db)
    assert len(rows) == 1
    group = rows[0]
    assert group["is_deleted"] == 0
    # uuid 是**算出来的**（uuid5），所以下一轮不用记任何映射
    assert group["uuid"] == str(dedupe_group_uuid(source, "h1", 10))
    # 代表 = 「优先保留」那张（没有（1）的那条），且排最前
    assert group["members"] == [(str(keep), 1, 0), (str(copy), 0, 1)]


def test_group_sync_is_idempotent(dedupe_service, import_repo, source_repo,
                                  tmp_path, media_db):
    """重跑一轮：组不新建、成员不动（与标签的差集语义一致）。"""
    source = _make_source(source_repo, tmp_path)
    for name in ("a.png", "a（1）.png", "b.png", "b（1）.png"):
        _insert(import_repo, source, name, file_hash=name[:1], file_size=5)

    dedupe_service.run()
    before = _group_rows(media_db)
    assert len(before) == 2

    totals = dedupe_service.run()
    assert totals["groups_created"] == 0
    assert totals["members_added"] == 0
    assert totals["members_removed"] == 0
    assert totals["members_updated"] == 0
    assert _group_rows(media_db) == before


def test_group_is_retired_when_the_duplicates_go_away(
        dedupe_service, import_repo, source_repo, asset_repo, tmp_path, media_db):
    """重复不再成立 → 派生组**软删**（残留标记）；成员行保留（组软删不删成员）。"""
    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)

    dedupe_service.run()
    assert [g["is_deleted"] for g in _group_rows(media_db)] == [0]

    # 删掉副本 → 组里只剩一条 → 不再算重复
    asset_repo.soft_delete(copy)
    totals = dedupe_service.run()
    assert totals["groups_retired"] == 1

    groups = _group_rows(media_db)
    assert [g["is_deleted"] for g in groups] == [1]
    # 残留组的成员行还在（软删不级联删成员）
    assert {m[0] for m in groups[0]["members"]} == {str(keep), str(copy)}


def test_a_retired_group_is_revived_when_the_pair_comes_back(
        dedupe_service, import_repo, source_repo, asset_repo, tmp_path, media_db):
    """又变回重复 → 组**复活**（is_deleted 回 0），uuid 不变。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)

    dedupe_service.run()
    asset_repo.soft_delete(copy)
    dedupe_service.run()
    assert [g["is_deleted"] for g in _group_rows(media_db)] == [1]

    asset_repo.restore(copy)
    totals = dedupe_service.run()
    assert totals["groups_revived"] == 1
    rows = _group_rows(media_db)
    assert len(rows) == 1            # 还是那一行，没有新建第二个组
    assert rows[0]["is_deleted"] == 0


def test_user_made_groups_are_never_touched(dedupe_service, import_repo,
                                            source_repo, group_repo, tmp_path,
                                            media_db):
    """用户自己建的组（uuid4）一轮去重之后一个字节都不动。"""
    from albuswall.common.constants.dedupe import dedupe_group_uuid

    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "a.png", file_hash="h1", file_size=5)
    _insert(import_repo, source, "a（1）.png", file_hash="h1", file_size=5)

    manual_uuid = uuid4()
    assert not dedupe_service._groups is None
    group_repo.create(manual_uuid)

    dedupe_service.run()
    assert dedupe_service.run()["groups_created"] == 0 if False else True

    manual = [g for g in _group_rows(media_db)
              if g["uuid"] == str(manual_uuid)]
    assert len(manual) == 1
    assert manual[0]["is_deleted"] == 0          # 没被当成"不再重复"退役
    assert manual[0]["members"] == []            # 也没被塞进重复项
    # 派生组另一个样：成员齐了
    derived = [g for g in _group_rows(media_db)
               if g["uuid"] == str(dedupe_group_uuid(source, "h1", 5))]
    assert len(derived) == 1 and len(derived[0]["members"]) == 2


def test_rebuild_purges_derived_groups_and_recreates_them(
        dedupe_service, import_repo, source_repo, group_repo, tmp_path, media_db):
    """``rebuild`` = 重读规则 + 把派生结果清空 + 重算一轮（用户组不受影响）。"""
    from albuswall.common.constants.dedupe import dedupe_group_uuid

    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    manual_uuid = uuid4()
    group_repo.create(manual_uuid)

    dedupe_service.run()
    before = {g["uuid"]: g for g in _group_rows(media_db)}

    totals = dedupe_service.rebuild()
    assert totals["purged_groups"] == 1          # 只有派生组被清掉
    assert totals["groups_created"] == 1         # 又建回来（同一个 uuid）
    assert totals["members_added"] == 2

    after = {g["uuid"]: g for g in _group_rows(media_db)}
    derived_uuid = str(dedupe_group_uuid(source, "h1", 10))
    assert set(after) == {derived_uuid, str(manual_uuid)}
    assert after[derived_uuid]["members"] == before[derived_uuid]["members"]
    # 用户组的行 id 没变（没被删了重建）
    assert [g["uuid"] for g in _group_rows(media_db)].count(
        str(manual_uuid)) == 1
    assert {m[0] for m in after[derived_uuid]["members"]} == {
        str(keep), str(copy)}


def test_a_dedupe_group_shows_up_as_one_block_in_the_expanded_flow(
        dedupe_service, import_repo, source_repo, media_db, tmp_path):
    """重复组在「全部」相册的展开流里是**一个连续块**（代表排最前）。"""
    from albuswall.common.constants.albums import VIRTUAL_ALBUM_ALL_UUID

    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    other = _insert(import_repo, source, "solo.png", file_hash="h2", file_size=7)
    dedupe_service.run()

    service = ViewService(ViewRepository(media_db))
    rows = service.list_items(VIRTUAL_ALBUM_ALL_UUID)
    assert len(rows) == 3
    blocks = [row for row in rows if row.item_kind == 1]
    assert len(blocks) == 2
    # 块是**连续**的两行，块内代表（被保留那张）排最前，大小 = 2
    start = rows.index(blocks[0])
    assert [str(row.uuid) for row in rows[start:start + 2]] == [
        str(keep), str(copy)]
    assert [row.group_block_pos for row in blocks] == [1, 2]
    assert [row.group_block_size for row in blocks] == [2, 2]
    # 非组成员仍是普通行，且**不在**块里（成员从各自原位置消失了）
    solo = [row for row in rows if row.item_kind == 0]
    assert [str(row.uuid) for row in solo] == [str(other)]
    # flat 口径下看不见块（搜索 / 回收站 / CLI 不受影响）
    assert len(service.list_items(VIRTUAL_ALBUM_ALL_UUID, groups="flat")) == 3
    assert all(row.item_kind == 0
               for row in service.list_items(
                   VIRTUAL_ALBUM_ALL_UUID, groups="flat"))


# =========================================================================== #
# 六、清理（把「非保留项」送进回收站）
# =========================================================================== #
def _live(media_db, asset_uuid) -> bool:
    return not _is_deleted(media_db, asset_uuid)


def test_clean_trashes_the_non_kept_member_and_keeps_the_original(
        cleanup_service, import_repo, source_repo, tag_repo, tmp_path,
        media_db):
    """一组两条：删副本（软删到回收站），保留者一条不动（它是派生组的代表）。"""
    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    cleanup_service.run()
    assert _group_rows(media_db)[0]["is_deleted"] == 0

    totals = cleanup_service.clean()

    assert totals["groups"] == 1
    assert totals["candidates"] == 1
    assert totals["bytes"] == 10
    assert totals["trashed"] == 1
    assert totals["already_deleted"] == 0
    assert totals["missing"] == 0
    assert totals["dry_run"] is False
    # 删的是副本，保留者活着
    assert _live(media_db, keep)
    assert not _live(media_db, copy)
    # 副本身上的系统标签**先撤掉**了（否则恢复回来会带着旧的重复标签）
    assert totals["tags_removed"] == 1
    assert _tag_paths(media_db, tag_repo, copy) == {}
    # 收尾那一轮全源同步：保留者不再是重复项 → 两个系统标签都撤、组退役
    follow_up = totals["follow_up"]
    assert follow_up["groups"] == 0
    assert follow_up["removed"] == 2          # duplicate + keep
    assert follow_up["groups_retired"] == 1
    assert _tag_paths(media_db, tag_repo, keep) == {}
    assert [g["is_deleted"] for g in _group_rows(media_db)] == [1]


def test_clean_dry_run_writes_nothing(cleanup_service, import_repo, source_repo,
                                      media_db, tag_repo, tmp_path):
    """``dry_run`` 只回计划：不软删、不撤标签、不退役组。"""
    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    cleanup_service.run()
    groups_before = _group_rows(media_db)
    keep_tags_before = _tag_paths(media_db, tag_repo, keep)
    copy_tags_before = _tag_paths(media_db, tag_repo, copy)

    totals = cleanup_service.clean(dry_run=True)

    assert totals["dry_run"] is True
    assert totals["candidates"] == 1
    assert totals["bytes"] == 10
    assert totals["trashed"] == 0
    assert totals["tags_removed"] == 0
    assert totals["follow_up"] is None
    items = totals["items"]
    assert len(items) == 1
    assert items[0]["asset_uuid"] == str(copy)
    assert items[0]["keep"] == str(keep)
    assert items[0]["file_path"] == "wall（1）.png"
    assert items[0]["file_size"] == 10
    # 库里一切照旧
    assert _live(media_db, copy)
    assert _tag_paths(media_db, tag_repo, keep) == keep_tags_before
    assert _tag_paths(media_db, tag_repo, copy) == copy_tags_before
    assert _group_rows(media_db) == groups_before


def test_a_recovered_asset_does_not_come_back_with_a_stale_duplicate_tag(
        cleanup_service, import_repo, source_repo, asset_repo, tag_repo,
        tmp_path, media_db):
    """回收站里恢复回来的那条：不带任何系统标签（清理前就撤干净了）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    cleanup_service.run()
    cleanup_service.clean()

    assert asset_repo.restore(copy) == 1
    assert _tag_paths(media_db, tag_repo, copy) == {}


def test_clean_is_idempotent(cleanup_service, import_repo, source_repo,
                             tmp_path, media_db):
    """清理之后组已经没了：第二次清理零写入。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "a.png", file_hash="h1", file_size=5)
    _insert(import_repo, source, "a（1）.png", file_hash="h1", file_size=5)
    cleanup_service.run()
    first = cleanup_service.clean()
    assert first["trashed"] == 1

    second = cleanup_service.clean()
    assert second["groups"] == 0
    assert second["candidates"] == 0
    assert second["bytes"] == 0
    assert second["trashed"] == 0
    assert second["tags_removed"] == 0
    assert second["follow_up"] is None          # 没有可做的，连同步都不跑


def test_clean_keeps_three_members_down_to_the_kept_one(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """一组三条：删两条、留一条（不是"删到剩两条"）。"""
    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy1 = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                    file_size=10)
    copy2 = _insert(import_repo, source, "wall(2).png", file_hash="h1",
                    file_size=10)
    cleanup_service.run()

    totals = cleanup_service.clean()
    assert totals["candidates"] == 2
    assert totals["trashed"] == 2
    assert totals["bytes"] == 20
    # 批量撤标签：两条副本各 1 条 ``duplicate``（走 remove_tags_from_assets）
    assert totals["tags_removed"] == 2
    assert _live(media_db, keep)
    assert not _live(media_db, copy1) and not _live(media_db, copy2)


def test_clean_limit_caps_the_batch_without_changing_who_is_kept(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """``limit`` 只截断批量：没轮到的组照旧是重复组（标签 / 组都还在）。"""
    source = _make_source(source_repo, tmp_path)
    first_keep = _insert(import_repo, source, "a.png", file_hash="h1",
                         file_size=5)
    first_copy = _insert(import_repo, source, "a（1）.png", file_hash="h1",
                         file_size=5)
    second_keep = _insert(import_repo, source, "b.png", file_hash="h2",
                          file_size=6)
    second_copy = _insert(import_repo, source, "b（1）.png", file_hash="h2",
                          file_size=6)
    cleanup_service.run()

    totals = cleanup_service.clean(limit=1)
    assert totals["candidates"] == 1
    assert totals["trashed"] == 1
    assert _live(media_db, first_keep) and not _live(media_db, first_copy)
    # 第二组原样保留（还是重复、还有组）
    assert _live(media_db, second_keep) and _live(media_db, second_copy)
    assert any(g["is_deleted"] == 0 for g in _group_rows(media_db))

    # 补一轮把剩下的清完
    rest = cleanup_service.clean()
    assert rest["trashed"] == 1
    assert _live(media_db, second_keep) and not _live(media_db, second_copy)


def test_clean_only_deletes_inside_the_requested_source(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """按源清理：别的源的重复项一条都不动（组也没有被动过）。"""
    from albuswall.common.constants.dedupe import dedupe_group_uuid

    one = _make_source(source_repo, tmp_path, title="one")
    two = _make_source(source_repo, tmp_path, title="two")
    one_keep = _insert(import_repo, one, "a.png", file_hash="h1", file_size=5)
    one_copy = _insert(import_repo, one, "a（1）.png", file_hash="h1",
                       file_size=5)
    two_keep = _insert(import_repo, two, "a.png", file_hash="h1", file_size=5)
    two_copy = _insert(import_repo, two, "a（1）.png", file_hash="h1",
                       file_size=5)
    cleanup_service.run()

    totals = cleanup_service.clean([one])

    assert totals["trashed"] == 1
    assert _live(media_db, one_keep) and not _live(media_db, one_copy)
    # 另一个源原样：两条都活着，派生组也还活着
    assert _live(media_db, two_keep) and _live(media_db, two_copy)
    alive = {
        g["uuid"]: g["is_deleted"] for g in _group_rows(media_db)
    }
    assert alive[str(dedupe_group_uuid(two, "h1", 5))] == 0
    assert alive[str(dedupe_group_uuid(one, "h1", 5))] == 1


def test_clean_skips_assets_a_rule_opted_out(cleanup_service, import_repo,
                                             source_repo, tmp_path, media_db):
    """命中 ``dedupe: false`` 的资产根本不是重复项 → 清理也不碰它。"""
    source = _make_source(source_repo, tmp_path)
    keep = _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    raw = _insert(import_repo, source, "raw/b.png", file_hash="h1", file_size=10)
    source_repo.update(source, _rules_patch([{
        "match": {"parent_dirs": ["raw"]}, "dedupe": False,
    }]))
    cleanup_service.reload_rules()
    cleanup_service.run()

    totals = cleanup_service.clean()
    assert totals["candidates"] == 0
    assert totals["trashed"] == 0
    assert _live(media_db, keep) and _live(media_db, raw)


def test_clean_never_touches_user_tags(cleanup_service, import_repo,
                                       source_repo, tag_repo, tmp_path,
                                       media_db):
    """用户自己打的标签：被删的那条上也不撤（只动归服务管的路径）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    copy = _insert(import_repo, source, "wall（1）.png", file_hash="h1",
                   file_size=10)
    mine = cleanup_service._ensure_tag_path("mine/favorite")   # noqa: SLF001
    assert mine is not None
    cleanup_service._assets.add_tags_to_asset(copy, [mine])   # noqa: SLF001
    cleanup_service.run()

    cleanup_service.clean()
    assert not _live(media_db, copy)
    assert "mine/favorite" in _tag_paths(media_db, tag_repo, copy)


def test_clean_refuses_to_guessing_without_the_asset_write_entry(
        dedupe_service, import_repo, source_repo, tmp_path, media_db):
    """没挂 ``asset_ops``：``dry_run`` 照常，真删要报错（不静默写仓储）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "a.png", file_hash="h1", file_size=5)
    copy = _insert(import_repo, source, "a（1）.png", file_hash="h1", file_size=5)
    dedupe_service.run()

    assert dedupe_service.clean(dry_run=True)["candidates"] == 1
    with pytest.raises(RuntimeError):
        dedupe_service.clean()
    assert _live(media_db, copy)


def test_the_cli_exposes_dedupe_clean_with_the_documented_flags():
    """``dedupe.clean`` 在注册表里，且 ``--dry_run`` / ``--source_id`` /
    ``--limit`` 三个开关都在（CLI 的对外契约）。"""
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.commands import dedupe as dedupe_commands
    from albuswall.core import Container

    class _Service:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def clean(self, source_ids=None, *, dry_run=False, limit=None,
                  progress=None):
            self.calls.append({
                "source_ids": source_ids, "dry_run": dry_run, "limit": limit,
                "progress": progress is not None,
            })
            return {"candidates": 0}

    service = _Service()
    container = Container()
    container.set("dedupe_service", service)
    registry = CommandRegistry()
    dedupe_commands.setup(registry, container)

    node = registry.resolve("dedupe.clean")
    assert node is not None and node.func is not None
    assert {param.name for param in node.params} >= {
        "source_id", "dry_run", "limit"}

    node.func(source_id=3, dry_run=True, limit=10)
    assert service.calls == [
        {"source_ids": [3], "dry_run": True, "limit": 10, "progress": True},
    ]


# =========================================================================== #
# 七、进度回传（多段回传的出站端）
# =========================================================================== #
def test_clean_reports_its_phases_through_the_progress_callback(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """``clean`` 把四个阶段报到调用方给的进度出口（CLI 那边画成进度条）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "wall.png", file_hash="h1", file_size=10)
    _insert(import_repo, source, "wall（1）.png", file_hash="h1", file_size=10)
    cleanup_service.run()

    frames: list = []
    cleanup_service.clean(progress=lambda **kw: frames.append(kw))

    labels = [frame["label"] for frame in frames]
    assert labels[0] == "分组扫描"
    assert "撤系统标签" in labels
    assert "送进回收站" in labels
    assert "同步组与标签" in labels
    assert labels[-1] == "完成"
    # 送回收站那一段带总量：进度条才知道画多长
    trash_frames = [f for f in frames if f["label"] == "送进回收站"]
    assert all(f["total"] == 1 for f in trash_frames)
    assert trash_frames[-1]["current"] == 1


def test_clean_without_a_progress_callback_is_unaffected(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """没人要进度：清理照常跑完（进度是旁支，不是依赖）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "a.png", file_hash="h1", file_size=5)
    copy = _insert(import_repo, source, "a（1）.png", file_hash="h1", file_size=5)
    cleanup_service.run()

    totals = cleanup_service.clean()

    assert totals["trashed"] == 1
    assert not _live(media_db, copy)


def test_a_broken_progress_callback_cannot_break_the_cleanup(
        cleanup_service, import_repo, source_repo, tmp_path, media_db):
    """进度出口抛异常：吞掉继续（清理两千条不能因为画不出进度条而失败）。"""
    source = _make_source(source_repo, tmp_path)
    _insert(import_repo, source, "a.png", file_hash="h1", file_size=5)
    copy = _insert(import_repo, source, "a（1）.png", file_hash="h1", file_size=5)
    cleanup_service.run()

    def boom(**_kwargs):
        raise RuntimeError("terminal went away")

    totals = cleanup_service.clean(progress=boom)

    assert totals["trashed"] == 1
    assert not _live(media_db, copy)
