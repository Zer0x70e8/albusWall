#
# test_query: 一行查询文本 → 一次集合求值（搜索 = 集合定义的即时求值）。

"""这个模块钉住 ``docs/SEARCH_SYNTAX.md`` 的完整契约。

1. **语法层**（``dto/query_expr.py``）：词法 / 优先级 / ``:`` vs ``=`` / 括号 /
   ``OR`` ``NOT`` ``-`` / 引号 / 正则 / ``sort:`` 链，以及"解析不出来就明确报错、
   认不出的前缀当裸词"这两条口径；
2. **消歧层**（``service/query/service.py``）：标签（名称 / 路径 / 后缀 /
   ``tag.uuid:``）、相册（名字 / uuid）、``hidden:true`` / ``deleted:true`` 的
   上下文与正向条件、``untagged``（隐藏标签不算标签）；
3. **编译层**（``repositories/utils/query_expr.py``）：白名单 / 转义 / 恒假条件；
4. **排序与分页**：排序链（``sort:``）与旧 ``order:`` 共用一份 ORDER BY / seek
   实现；cursor 分页与邻居定位同源；``sort:random`` 强制 offset；
5. **schema v2**（本轮唯一的一步，压在 ``migrations/v1_to_v2.py`` 里）：
   ``stem`` / ``ext`` / ``duration`` 生成列（与 ``os.path.splitext`` 同口径）、
   收藏 0..5、``tag_aliases.display_name``、组的两张表
   （``groups`` / ``group_assets``，只建表、无人使用）。
"""

from __future__ import annotations

import os
import sqlite3
from uuid import UUID, uuid4

import pytest

from albuswall.common.constants.albums import VIRTUAL_ALBUM_ALL_UUID
from albuswall.common.constants.tags import (
    DUPLICATE_TAG_UUID,
    HIDDEN_TAG_UUID,
    KEEP_TAG_UUID,
)
from albuswall.dto.asset_set import (
    GROUPS_EXPAND,
    GROUPS_FLAT,
    ORDER_KEY_ID_ASC,
    ORDER_KEY_ID_DESC,
    ORDER_KEY_TAKEN_AT,
    ORDER_KEY_TAKEN_AT_ASC,
    AssetSet,
    SortSpec,
    SortTerm,
)
from albuswall.dto.query_ast import (
    TEXT,
    WORD,
    And,
    Atom,
    Leaf,
    Not,
    Or,
)
from albuswall.dto.query_expr import (
    ParsedQuery,
    format_query,
    parse_query,
)
from albuswall.dto.album.command import AlbumCreate
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    SCHEMA_VERSION,
    Connector,
)
from albuswall.repositories.album import AlbumRepository
from albuswall.repositories.source import IngestSourceRepository
from albuswall.repositories.tag import TagRepository
from albuswall.repositories.view import ViewRepository
from albuswall.service.album.service import AlbumService
from albuswall.service.query import QueryService
from albuswall.service.tag import AliasService, TagService
from albuswall.service.view.service import ViewService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# =========================================================================== #
# 一、语法层（纯计算，不碰库）
# =========================================================================== #
def test_parse_reads_every_term_kind():
    parsed = parse_query(
        'in:00000000-0000-0000-0000-000000000001 '
        'tag:旅行/日本 -tag:__system__/duplicate '
        'name:"my photo.jpg" mime:image/ fav:true '
        'after:2024-01-01 京都 order:taken_at_asc')
    assert parsed.album_scope == "00000000-0000-0000-0000-000000000001"
    terms = [
        (atom.key, atom.op, atom.value)
        for atom in _atoms(parsed.root)
    ]
    assert ("tag", ":", "旅行/日本") in terms
    assert ("name", ":", "my photo.jpg") in terms          # 旧键，解析成 glob
    assert ("mime", ":", "image/") in terms
    assert ("favorite", ":", "true") in terms
    assert ("after", ":", "2024-01-01") in terms
    assert ("word", "", "京都") in terms
    assert isinstance(parsed.root, And)
    assert any(isinstance(child, Not) for child in parsed.root.children)
    assert parsed.order_key == ORDER_KEY_TAKEN_AT_ASC


def test_format_round_trips_through_parse():
    texts = [
        'in:00000000-0000-0000-0000-000000000001 tag:旅行 '
        '-tag:__system__/duplicate name:"my photo.jpg" fav:true '
        'include-hidden:true 京都 order:id_asc',
        "tag:风景 -(tag:湖泊 -tag:湖泊/西湖)",
        "(tag:风景 OR tag:夜景) -tag:人物 sort:-favorite sort:file",
        "file:/file_\\w+ \\(\\d+\\)\\.cpoy/ ext:png -file:*_raw",
        "hidden:true tag:私密 favorite:>=4 deleted:false",
        "tag=/风景 tag:*/旅行 tag.uuid:f1e2 album:*旅* uuid:a1b2c3",
    ]
    for text in texts:
        parsed = parse_query(text)
        assert parse_query(format_query(parsed)) == parsed, text


def test_include_hidden_parses_and_negates():
    """``include-hidden:`` 只改可见性口径，不进条件树；``-`` 翻转布尔值。"""
    parsed = parse_query("mime:video/ include-hidden:true")
    assert parsed.include_hidden is True
    assert _atoms(parsed.root) == (Atom("mime", ":", "video/"),)
    assert parse_query("-include-hidden:true").include_hidden is False
    assert parse_query("include-hidden:false").include_hidden is False
    with pytest.raises(ValueError):
        parse_query("include-hidden:maybe")


def test_hidden_is_the_only_sugar_and_cannot_be_negated():
    """隐藏是系统作用域：只接受 ``hidden:true``。"""
    assert _atoms(parse_query("hidden:true").root) == (
        Atom("hidden", ":", "true"),)
    for bad in ("hidden:false", "-hidden:true", "hidden= true", "hidden:maybe"):
        with pytest.raises(ValueError):
            parse_query(bad)


def test_an_unknown_prefix_is_just_a_word():
    """用户敲 ``http://x`` 或 ``a:b`` 不该炸 —— 认不出的前缀当裸词。"""
    parsed = parse_query("color:red 京都")
    assert _atoms(parsed.root) == (
        Atom("word", "", "color:red"), Atom("word", "", "京都"))


def test_boolean_precedence_parens_and_implicit_and():
    """() > NOT/- > AND > OR；空格 = 隐式 AND。"""
    parsed = parse_query("tag:a tag:b OR tag:c")
    assert isinstance(parsed.root, Or)
    assert isinstance(parsed.root.children[0], And)

    grouped = parse_query("(tag:a OR tag:b) tag:c")
    assert isinstance(grouped.root, And)
    assert isinstance(grouped.root.children[0], Or)

    negated = parse_query("-tag:a")
    assert isinstance(negated.root, Not)

    explicit = parse_query("tag:a AND tag:b")
    assert parse_query("tag:a tag:b").root == explicit.root


def test_eq_vs_colon_and_colon_inside_values():
    assert _atoms(parse_query("tag=风景").root) == (Atom("tag", "=", "风景"),)
    assert _atoms(parse_query("tag:a:b").root) == (Atom("tag", ":", "a:b"),)
    # 第一个 ``:`` / ``=`` 才是分隔符：``tag=a:b`` 是 ``=`` + 值 ``a:b``
    assert _atoms(parse_query("tag=a:b").root) == (Atom("tag", "=", "a:b"),)
    assert _atoms(parse_query('file:"a b.jpg"').root) == (
        Atom("file", ":", "a b.jpg"),)


def test_sort_chain_parses_and_is_a_modifier():
    """``sort:`` 不进条件树；多级成链；``-x:asc`` 是方向冲突。"""
    parsed = parse_query("tag:风景 sort:-created sort:file")
    assert parsed.sort == SortSpec((SortTerm("created", True), SortTerm("file", False)))
    assert _atoms(parsed.root) == (Atom("tag", ":", "风景"),)
    assert parse_query("sort:file:desc").sort == SortSpec(
        (SortTerm("file", True),))
    assert parse_query("sort:-file:desc").sort == SortSpec(
        (SortTerm("file", True),))
    with pytest.raises(ValueError):
        parse_query("sort:-file:asc")
    with pytest.raises(ValueError):
        parse_query("sort:by_the_vibes")


def test_groups_is_a_modifier_orthogonal_to_the_sort():
    """``groups:`` 只管折叠、不改方向：它不是第五档排序，而是与排序并列的修饰符。

    两种写法都收（``expand`` / ``flat`` 是术语，``true`` / ``false`` 是直觉），
    回写只写术语那一份；重复出现时后写的赢（与 ``order:`` 同一套规则）。
    """
    assert parse_query("groups:expand").groups == GROUPS_EXPAND
    assert parse_query("groups:FLAT").groups == GROUPS_FLAT
    assert parse_query("groups:true").groups == GROUPS_EXPAND
    assert parse_query("groups:off").groups == GROUPS_FLAT
    assert parse_query("groups:flat groups:expand").groups == GROUPS_EXPAND
    # 没写就是"用相册自己的口径"（不是 flat，也不等于 expand）
    assert parse_query("tag:x").groups is None
    # 与四档排序并排出现：排序决定方向，groups 只决定折叠
    parsed = parse_query("in:00000000-0000-0000-0000-000000000005 "
                         "order:id_desc groups:expand")
    assert (parsed.order_key, parsed.groups) == ("id_desc", GROUPS_EXPAND)
    # 它不进条件树（不会变成"筛选 grouped:true"）
    assert _atoms(parsed.root) == ()
    # 回写是术语那一份，且再解析回来不变
    assert format_query(parsed).endswith("order:id_desc groups:expand")
    assert parse_query(format_query(parsed)) == parsed
    with pytest.raises(ValueError):
        parse_query("-groups:expand")          # 没有否定这一说


@pytest.mark.parametrize("text", [
    "order:by_the_vibes",                 # 不认识的排序键
    "groups:maybe",                       # groups: 只认 expand / flat（或 true / false）
    "groups:",                            # 已知修饰符没给值
    "in:not-a-uuid",                      # in: 不是 uuid
    "in:00000000-0000-0000-0000-000000000001 "
    "in:00000000-0000-0000-0000-000000000002",   # 两个 in:
    "-in:00000000-0000-0000-0000-000000000001",  # 否定 in:
    "tag:",                               # 已知键值为空
    "tag:x OR",                           # 悬空的 OR
    "(tag:x",                             # 括号不配对
    "tag:x)",                             # 多出来的 )
    'file:"unterminated',                 # 引号未闭合
    "file:/unterminated",                 # 正则未闭合
])
def test_bad_expressions_raise(text):
    with pytest.raises(ValueError):
        parse_query(text)


def test_empty_expression_is_the_empty_query():
    assert parse_query("   ") == ParsedQuery()
    assert format_query(ParsedQuery()) == ""


def _atoms(node):
    """把 AST 里的原子按出现顺序摊平（测试断言用）。"""
    from albuswall.dto.query_ast import Not

    if node is None:
        return ()
    if isinstance(node, Atom):
        return (node,)
    if isinstance(node, Not):
        return _atoms(node.child)
    return tuple(atom for child in node.children for atom in _atoms(child))


# =========================================================================== #
# 二、集合：一个真库
# =========================================================================== #
@pytest.fixture()
def db(tmp_path):
    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield connector
    finally:
        connector.close()


@pytest.fixture()
def world(db):
    """三张资产 + 一棵标签子树（旅行 → 旅行/日本）+ 一个物理相册。"""
    conn = db.connect()
    source = IngestSourceRepository(db).create(
        IngestSourceCreate(title="lib", source_path="/tmp/lib"))

    def add(name: str, taken: str, *, mime: str = "image/jpeg",
            fav: int = 0, city: str | None = None) -> str:
        uuid = str(uuid4())
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash, taken_at, is_favorite, city) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid, f"d/{name}", source, name, mime, uuid, taken, fav, city))
        conn.commit()
        return uuid

    # 三个不同的拍摄时间，按"旧 → 新"：a1 < a3 < a2
    a1 = add("alpha.jpg", "2024-01-01T00:00:00", fav=1, city="京都")
    a2 = add("beta.png", "2024-06-01T00:00:00", mime="image/png")
    a3 = add("gamma.jpg", "2024-03-01T00:00:00")

    tags = TagService(TagRepository(db))
    travel = tags.ensure_path("旅行")
    japan = tags.ensure_path("旅行/日本")
    kyoto = tags.ensure_path("旅行/日本/京都")
    for asset, tag in ((a1, kyoto), (a2, travel)):
        conn.execute(
            "INSERT INTO asset_tags (asset_id, tag_uuid) "
            "SELECT id, ? FROM assets WHERE uuid = ?", (str(tag), asset))
    conn.commit()
    _ = japan

    view_service = ViewService(ViewRepository(db))
    album_service = AlbumService(AlbumRepository(db), ViewRepository(db))
    album = album_service.create(AlbumCreate(title="Trip"))
    album_id = conn.execute("SELECT id FROM albums WHERE uuid = ?",
                            (str(album.uuid),)).fetchone()["id"]
    for asset in (a1, a2, a3):
        conn.execute(
            "INSERT INTO album_assets (album_id, asset_id) "
            "SELECT ?, id FROM assets WHERE uuid = ?", (album_id, asset))
    conn.commit()

    return {
        "db": db, "conn": conn,
        "a1": a1, "a2": a2, "a3": a3,
        "album": album,
        "tags": tags,
        "view": view_service,
        "query": QueryService(view_service, tags),
        "repo": ViewRepository(db),
    }


def _names(page) -> list[str]:
    return [asset.original_name for asset in page.items]


# =========================================================================== #
# 三、排序键是集合的一部分（旧 order: 与 sort: 共用一份实现）
# =========================================================================== #
@pytest.mark.parametrize("order, expected", [
    (ORDER_KEY_TAKEN_AT, ["beta.png", "gamma.jpg", "alpha.jpg"]),
    (ORDER_KEY_TAKEN_AT_ASC, ["alpha.jpg", "gamma.jpg", "beta.png"]),
    (ORDER_KEY_ID_ASC, ["alpha.jpg", "beta.png", "gamma.jpg"]),
    (ORDER_KEY_ID_DESC, ["gamma.jpg", "beta.png", "alpha.jpg"]),
])
def test_every_order_key_gives_its_own_sequence(world, order, expected):
    page = world["query"].run(f"order:{order}")
    assert page.order_key == order
    assert _names(page) == expected
    assert page.total == 3


def test_sort_chain_matches_the_order_key_it_replaces(world):
    """``sort:-taken`` ≡ ``order:taken_at_desc``；链上多一格时按链排。"""
    legacy = world["query"].run(f"order:{ORDER_KEY_TAKEN_AT}")
    chain = world["query"].run("sort:-taken")
    assert _names(chain) == _names(legacy)
    assert chain.sort == ("-taken",)
    assert chain.order_key == ORDER_KEY_TAKEN_AT   # 集合默认键原样回显

    two = world["query"].run("sort:-taken sort:file")
    assert _names(two) == ["beta.png", "gamma.jpg", "alpha.jpg"]


def test_id_order_is_a_real_order_not_a_tie_break(world):
    """``id_asc`` = 入库顺序：三张资产的 uuid 是随机的，id 不是。"""
    repo = world["repo"]
    asc = [str(u) for u in repo.list_asset_uuids(AssetSet(
        order_key=ORDER_KEY_ID_ASC))]
    desc = [str(u) for u in repo.list_asset_uuids(AssetSet(
        order_key=ORDER_KEY_ID_DESC))]
    assert asc == list(reversed(desc))
    assert asc == [world["a1"], world["a2"], world["a3"]]


def test_neighbours_follow_the_direction_of_the_order(world):
    """升序的集合里"上一张"是更旧的那张 —— 否则点开详情会跳到另一个位置。

    三张的时间序：alpha(旧) → gamma → beta(新)。
    """
    repo = world["repo"]
    asc = AssetSet(order_key=ORDER_KEY_TAKEN_AT_ASC)
    desc = AssetSet(order_key=ORDER_KEY_TAKEN_AT)

    prev, nxt, index, total = repo.get_neighbours(asc, world["a3"])
    assert (str(prev), str(nxt), index, total) == (
        world["a1"], world["a2"], 2, 3)

    prev, nxt, index, total = repo.get_neighbours(desc, world["a3"])
    assert (str(prev), str(nxt), index, total) == (
        world["a2"], world["a1"], 2, 3)

    assert repo.get_neighbours(asc, world["a1"])[:2] == (
        None, UUID(world["a3"]))
    assert repo.get_neighbours(asc, world["a2"])[:2] == (
        UUID(world["a3"]), None)


def test_neighbours_follow_a_multi_key_sort_chain(world):
    """邻居定位与排序链同源：链上第二格（文件名字典序）也参与 seek。"""
    query = world["query"]
    expr = "sort:-taken sort:file"
    page = query.run(expr)
    ordered = [str(asset.uuid) for asset in page.items]
    assert ordered == [world["a2"], world["a3"], world["a1"]]

    # 中间那张：前一张 / 后一张与列表顺序一致
    prev, nxt, index, total = query.neighbours(expr, world["a3"])
    assert (str(prev), str(nxt), index, total) == (world["a2"], world["a1"], 2, 3)


def test_ascending_keeps_null_taken_at_last(world):
    """没有拍摄时间的资产不该因为升序就跑到最前头。"""
    conn = world["conn"]
    undated = str(uuid4())
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash, taken_at) VALUES (?, 'd/x.jpg', "
        "(SELECT id FROM ingest_source LIMIT 1), 'x.jpg', 'image/jpeg', ?, NULL)",
        (undated, undated))
    conn.commit()
    names = _names(world["query"].run("order:taken_at_asc"))
    assert names[-1] == "x.jpg"


def test_seek_predicate_handles_nulls_last_in_both_directions(world):
    """NULL 永远排最后：升序 / 降序的"前一张"都按同一份 seek 走。"""
    conn = world["conn"]
    for name in ("x.jpg", "y.jpg"):
        uuid = str(uuid4())
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash, taken_at) VALUES (?, ?, "
            "(SELECT id FROM ingest_source LIMIT 1), ?, 'image/jpeg', ?, NULL)",
            (uuid, f"d/{name}", name, uuid))
    conn.commit()

    repo = world["repo"]
    asc = AssetSet(order_key=ORDER_KEY_TAKEN_AT_ASC)
    ordered = [asset.original_name for asset in repo.list_query(asc)]
    assert ordered[-2:] == ["x.jpg", "y.jpg"]           # NULL 段在最后

    # NULL 段里：前一张在段内（不跳回非空段）、后一张也还在段内
    prev, nxt, index, total = repo.get_neighbours(asc, _uuid_of(world, "y.jpg"))
    assert prev == _uuid_of(world, "x.jpg")
    assert nxt is None
    assert (index, total) == (5, 5)

    # 降序同理：NULL 仍排最后（tie-break 跟着降序 → y 在 x 前面）
    desc = AssetSet(order_key=ORDER_KEY_TAKEN_AT)
    ordered = [asset.original_name for asset in repo.list_query(desc)]
    assert ordered[-2:] == ["y.jpg", "x.jpg"]


def _uuid_of(world, name: str) -> UUID:
    row = world["conn"].execute(
        "SELECT uuid FROM assets WHERE original_name = ?", (name,)).fetchone()
    return UUID(row["uuid"])


# =========================================================================== #
# 四、条件（旧字段保持原语义）
# =========================================================================== #
def test_tag_filter_includes_the_whole_subtree(world):
    """``tag:旅行`` 命中它自己和它的全部子孙（日本 / 京都）。"""
    assert _names(world["query"].run("tag:旅行")) == ["beta.png", "alpha.jpg"]
    assert _names(world["query"].run("tag:旅行/日本/京都")) == ["alpha.jpg"]
    assert _names(world["query"].run("-tag:旅行")) == ["gamma.jpg"]


def test_tag_exact_means_the_node_itself(world):
    """``tag=旅行`` = 只有节点自身（不展开子树）。"""
    assert _names(world["query"].run("tag=旅行")) == ["beta.png"]
    assert _names(world["query"].run("tag=旅行/日本/京都")) == ["alpha.jpg"]
    assert world["query"].run("tag=旅行/日本").total == 0   # 节点自身没绑定


def test_a_path_that_does_not_exist_matches_nothing(world):
    """打错路径 = 一个都不命中（不是"不限制"，也不该偷偷建标签）。"""
    page = world["query"].run("tag:旅行/火星")
    assert page.total == 0 and page.items == []
    assert world["query"].run("-tag:旅行/火星").total == 3
    assert world["tags"].resolve_path("旅行/火星") is None


def test_word_matches_name_path_city_and_tag_name(world):
    """全文的词落在四处：文件名 / 路径 / 城市 / 绑定在资产上的标签名。"""
    assert _names(world["query"].run("alpha")) == ["alpha.jpg"]
    assert _names(world["query"].run("京都")) == ["alpha.jpg"]   # city
    assert _names(world["query"].run("旅行")) == ["beta.png"]     # 标签名
    assert _names(world["query"].run("tag:旅行/日本")) == ["alpha.jpg"]


@pytest.mark.parametrize("expr, expected", [
    ("mime:image/png", ["beta.png"]),
    ("name:*.jpg", ["gamma.jpg", "alpha.jpg"]),
    ("fav:true", ["alpha.jpg"]),
    ("fav:false", ["beta.png", "gamma.jpg"]),
    ("favorite:true", ["alpha.jpg"]),
    ("favorite:>=1", ["alpha.jpg"]),
    ("favorite:0..1", ["beta.png", "gamma.jpg", "alpha.jpg"]),
    ("favorite:!=0", ["alpha.jpg"]),
    ("after:2024-02-01", ["beta.png", "gamma.jpg"]),
    ("before:2024-02-01", ["alpha.jpg"]),
    ("untagged:true", ["gamma.jpg"]),
    ("untagged:false", ["beta.png", "alpha.jpg"]),
])
def test_field_filters(world, expr, expected):
    assert _names(world["query"].run(expr)) == expected


def test_untagged_ignores_a_tag_that_was_soft_deleted(world):
    """软删的标签在详情页上已经看不见 —— ``untagged:`` 与它同一口径。"""
    tag_uuid = world["tags"].resolve_path("旅行")
    world["conn"].execute(
        "UPDATE tags SET is_deleted = 1 WHERE uuid = ?", (str(tag_uuid),))
    world["conn"].commit()
    assert _names(world["query"].run("untagged:true")) == [
        "beta.png", "gamma.jpg"]
    assert _names(world["query"].run("-untagged:true")) == ["alpha.jpg"]


def test_untagged_ignores_system_tags(world):
    """系统标签是**服务**写的 —— 只挂着它们的资产仍然是"没手动打过标签"。

    去重服务会给几万条资产打 ``__system__/duplicate`` / ``keep``；如果这些
    算"有标签"，开一次去重就会让「只看无标签」凭空少掉几千条从未被人标过的
    资产。
    """
    conn = world["conn"]
    for uuid in (DUPLICATE_TAG_UUID, KEEP_TAG_UUID):
        conn.execute(
            "INSERT INTO asset_tags (asset_id, tag_uuid) "
            "SELECT id, ? FROM assets WHERE uuid = ?",
            (str(uuid), world["a1"]))
        conn.execute(
            "INSERT INTO asset_tags (asset_id, tag_uuid) "
            "SELECT id, ? FROM assets WHERE uuid = ?",
            (str(uuid), world["a2"]))
    conn.commit()
    # a1 / a2 手上还有真实标签 → untagged:false；a3 一个都没有 → untagged:true
    assert _names(world["query"].run("untagged:true")) == ["gamma.jpg"]
    assert _names(world["query"].run("-untagged:true")) == [
        "beta.png", "alpha.jpg"]          # 默认 taken_at DESC


def test_system_tag_closure_reaches_below_the_system_root(world):
    """判据是**闭包**不是白名单：``__system__`` 子树下新长的标签也算系统标签。

    服务以后在系统根下加新标签（今天的 duplicate / keep 是第一批），不该再
    回来改一次 ``untagged:``。
    """
    conn = world["conn"]
    tag = world["tags"].ensure_path("__system__/duplicate/再看一眼")
    conn.execute(
        "INSERT INTO asset_tags (asset_id, tag_uuid) "
        "SELECT id, ? FROM assets WHERE uuid = ?", (str(tag), world["a3"]))
    conn.commit()
    assert _names(world["query"].run("untagged:true")) == ["gamma.jpg"]


def test_untagged_ignores_hidden_tag_too(world):
    """只挂着「隐藏」的资产仍然是未标签 —— 隐藏是系统作用域，不是用户标签。

    这一条曾经静默失效：排除段拿 ``tag_uuid NOT IN (<asset id>)``（文本比
    整数）→ 恒成立 → 隐藏标签被算成了用户标签。
    """
    _hide(world, world["a3"])
    assert _names(world["query"].run("include-hidden:true untagged:true")) == [
        "gamma.jpg"]
    assert _names(world["query"].run("include-hidden:true -untagged:true")) == [
        "beta.png", "alpha.jpg"]


def _hide(world, asset_uuid) -> None:
    """给一张资产挂上系统「隐藏」标签（等价于点界面上的隐藏）。"""
    world["conn"].execute(
        "INSERT INTO asset_tags (asset_id, tag_uuid) "
        "SELECT id, ? FROM assets WHERE uuid = ?",
        (str(HIDDEN_TAG_UUID), asset_uuid))
    world["conn"].commit()


def test_include_hidden_reaches_user_hidden_but_not_deleted(world):
    """默认口径排除隐藏；``include-hidden:true`` 放行隐藏，但软删仍排除。"""
    _hide(world, world["a3"])            # gamma 被隐藏
    assert _names(world["query"].run("")) == ["beta.png", "alpha.jpg"]
    assert _names(world["query"].run("include-hidden:true")) == [
        "beta.png", "gamma.jpg", "alpha.jpg"]
    assert _names(world["query"].run(
        "mime:image/jpeg include-hidden:true")) == [
        "gamma.jpg", "alpha.jpg"]
    world["conn"].execute(
        "UPDATE assets SET is_deleted = 1 WHERE uuid = ?", (world["a1"],))
    world["conn"].commit()
    assert _names(world["query"].run("include-hidden:true")) == [
        "beta.png", "gamma.jpg"]


def test_hidden_true_means_only_hidden(world):
    """``hidden:true`` = 撤销默认排除 + 正向命中隐藏集（只看隐藏）。"""
    _hide(world, world["a3"])
    assert _names(world["query"].run("hidden:true")) == ["gamma.jpg"]
    # 与别的条件 AND：只在隐藏的那批里筛
    assert _names(world["query"].run("hidden:true mime:image/jpeg")) == [
        "gamma.jpg"]
    # 相册口径照样叠得上
    assert _names(world["query"].run(
        f"in:{world['album'].uuid} hidden:true")) == ["gamma.jpg"]


def test_deleted_true_shows_deleted_only_and_false_is_the_default(world):
    world["conn"].execute(
        "UPDATE assets SET is_deleted = 1, deleted_at = ? WHERE uuid = ?",
        ("2024-07-01T00:00:00", world["a1"]))
    world["conn"].commit()
    assert _names(world["query"].run("deleted:true")) == ["alpha.jpg"]
    assert _names(world["query"].run("deleted:false")) == [
        "beta.png", "gamma.jpg"]
    assert _names(world["query"].run("")) == ["beta.png", "gamma.jpg"]


def test_or_and_not_are_real_boolean_structure(world):
    """括号 / OR / NOT 是布尔树，不是"扁平 AND 的特例"。"""
    query = world["query"]
    assert _names(query.run("tag:旅行/日本 OR mime:image/png")) == [
        "beta.png", "alpha.jpg"]
    # 排除湖泊但保留西湖：子树否定里再取反一个子树
    assert _names(query.run("tag:旅行 -(tag:旅行/日本 -tag:旅行/日本/京都)")) == [
        "beta.png", "alpha.jpg"]
    assert _names(query.run("NOT (tag:旅行)")) == ["gamma.jpg"]


def test_include_hidden_merges_with_the_album_scope(world):
    """Web 的视图总是 ``in:<相册>``：放行隐藏要能叠在物理相册 / All 上。"""
    _hide(world, world["a3"])
    album_uuid = world["album"].uuid
    assert _names(world["query"].run(f"in:{album_uuid}")) == [
        "beta.png", "alpha.jpg"]
    assert _names(world["query"].run(
        f"in:{album_uuid} include-hidden:true")) == [
        "beta.png", "gamma.jpg", "alpha.jpg"]
    assert _names(world["query"].run(
        f"in:{VIRTUAL_ALBUM_ALL_UUID} include-hidden:true")) == [
        "beta.png", "gamma.jpg", "alpha.jpg"]


def test_tagging_a_hidden_asset_is_allowed(world):
    """隐藏资产也能打标签（写路径不被可见性挡住）；软删的仍然算"不存在"。"""
    from albuswall.repositories.asset import AssetRepository
    from albuswall.service.asset.command.tagging import AssetTagService
    from albuswall.service.errors import AssetNotFound

    tagging = AssetTagService(
        AssetRepository(world["db"]), TagRepository(world["db"]),
        ViewRepository(world["db"]))
    tag_uuid = world["tags"].resolve_path("旅行")
    _hide(world, world["a3"])

    result = tagging.add(world["a3"], [tag_uuid])
    assert result.added == 1
    assert str(tag_uuid) in {
        str(t.uuid) for t in tagging.list_of_asset(world["a3"])}

    world["conn"].execute(
        "UPDATE assets SET is_deleted = 1 WHERE uuid = ?", (world["a1"],))
    world["conn"].commit()
    with pytest.raises(AssetNotFound):
        tagging.add(world["a1"], [tag_uuid])


def test_visibility_for_follows_the_album_scope_in_the_expression(world):
    """``in:<相册>`` 的 scope 与 ``include-hidden`` 在同一个入口合成。"""
    from albuswall.common.constants.albums import (
        VIRTUAL_ALBUM_HIDDEN_UUID,
        VIRTUAL_ALBUM_TRASH_UUID,
    )
    from albuswall.common.enums.visibility import HiddenReason

    trash = world["query"].visibility_for(f"in:{VIRTUAL_ALBUM_TRASH_UUID}")
    assert trash.allows(HiddenReason.DELETED)
    hidden = world["query"].visibility_for(f"in:{VIRTUAL_ALBUM_HIDDEN_UUID}")
    assert hidden.allows(HiddenReason.USER_HIDDEN)
    assert hidden.only == frozenset({HiddenReason.USER_HIDDEN})
    both = world["query"].visibility_for(
        f"in:{VIRTUAL_ALBUM_TRASH_UUID} include-hidden:true")
    assert both.allows(HiddenReason.DELETED)
    assert both.allows(HiddenReason.USER_HIDDEN)


def test_visibility_for_reads_the_scope_terms(world):
    """详情页读单张资产前先问这一句：表达式放行了哪些隐藏原因。"""
    from albuswall.common.enums.visibility import HiddenReason

    plain = world["query"].visibility_for("tag:旅行")
    assert not plain.allows(HiddenReason.USER_HIDDEN)
    assert not plain.allows(HiddenReason.DELETED)

    visibility = world["query"].visibility_for("include-hidden:true")
    assert HiddenReason.USER_HIDDEN in visibility.allow
    assert HiddenReason.DELETED not in visibility.allow

    both = world["query"].visibility_for("hidden:true deleted:true")
    assert HiddenReason.USER_HIDDEN in both.allow
    assert HiddenReason.DELETED in both.allow

    with pytest.raises(ValueError):
        world["query"].visibility_for("order:by_the_vibes")


def test_filters_are_anded_together(world):
    assert _names(world["query"].run("tag:旅行 name:*.jpg")) == ["alpha.jpg"]


def test_in_album_is_the_same_set_as_the_album_view(world):
    album_uuid = world["album"].uuid
    in_album = _names(world["query"].run(f"in:{album_uuid}"))
    via_view = [asset.original_name for asset in
                world["view"].list_assets(album_uuid)]
    assert in_album == via_view

    all_by_in = _names(world["query"].run(f"in:{VIRTUAL_ALBUM_ALL_UUID}"))
    all_by_view = [asset.original_name for asset in
                   world["view"].list_assets(VIRTUAL_ALBUM_ALL_UUID)]
    assert all_by_in == all_by_view


def test_query_inside_an_album_narrows_that_album(world):
    album_uuid = world["album"].uuid
    page = world["query"].run(f"in:{album_uuid} tag:旅行")
    assert _names(page) == ["beta.png", "alpha.jpg"]
    assert page.total == 2


def test_an_unknown_album_uuid_is_empty_not_everything(world):
    page = world["query"].run(f"in:{uuid4()}")
    assert page.total == 0


def test_query_page_echoes_the_normalised_expression(world):
    page = world["query"].run("  tag:旅行   京都  ")
    assert page.expr == "tag:旅行 京都"
    assert isinstance(page.order_key, str)


def test_the_expression_is_the_only_place_the_set_is_defined(world):
    """``sort:`` 只改顺序，不改内容（可见性 / 成员切片原样带着）。"""
    repo = world["repo"]
    album_uuid = world["album"].uuid
    base = world["view"].album_set(album_uuid)
    flipped = base.with_sort(SortSpec((SortTerm("file", False),)))
    assert flipped.visibility is base.visibility
    assert {str(u) for u in repo.list_asset_uuids(flipped)} == {
        str(u) for u in repo.list_asset_uuids(base)}
    assert flipped.terms == (SortTerm("file", False),)


# =========================================================================== #
# 五、新语法的语义（标签名称 / 别名 / 文件名 / 相册 / uuid）
# =========================================================================== #
@pytest.fixture()
def rich(db):
    """一张"什么都有"的库：标签双维度（name/display/alias）+ 文件名字段。"""
    conn = db.connect()
    source = IngestSourceRepository(db).create(
        IngestSourceCreate(title="lib", source_path="/tmp/lib"))
    tags = TagService(TagRepository(db))
    aliases = AliasService(TagRepository(db))

    # --- 标签 ---
    scene = tags.ensure_path("风景")                     # 根
    lake = tags.ensure_path("风景/湖泊")
    west = tags.ensure_path("风景/湖泊/西湖")
    person = tags.ensure_path("人物")
    nature = tags.ensure_path("自然")                    # 被别名指向
    mountain = tags.ensure_path("自然/山")
    travel = tags.ensure_path("travel")                  # display_name = 风景
    conn.execute("UPDATE tags SET display_name = '风景' WHERE uuid = ?",
                 (str(travel),))
    conn.commit()
    # 别名：风景 下的「山景」→ 自然（子树跟着进来）；根下的「旅行别名」→ 人物
    scene_alias = aliases.create("山景", nature, parent_uuid=scene)
    person_alias = aliases.create("旅行别名", person)
    conn.commit()

    # --- 资产 ---
    def add(name: str, *, mime: str = "image/jpeg", taken: str | None = None,
            fav: int = 0, size: int = 100, exif: str | None = None) -> str:
        uuid = str(uuid4())
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash, file_size, taken_at, is_favorite, exif_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid, f"d/{name}", source, name, mime, uuid, size, taken, fav, exif))
        conn.commit()
        return uuid

    a_img = add("IMG_2024_001.JPG", taken="2024-01-01T00:00:00", fav=1, size=400)
    a_cpoy = add("file_abcd （1）.cpoy.png", taken="2024-02-01T00:00:00",
                 mime="image/png", size=200)
    a_noext = add("noext", taken="2024-03-01T00:00:00",
                  mime="application/octet-stream", size=100)
    a_video = add("video.mp4", taken="2024-04-01T00:00:00", mime="video/mp4",
                  size=900, exif='{"duration": "12.5"}')
    a_sky = add("sky.PNG", taken="2024-05-01T00:00:00", mime="image/png",
                size=300)

    def bind(asset: str, *tag_uuids) -> None:
        for tag_uuid in tag_uuids:
            conn.execute(
                "INSERT INTO asset_tags (asset_id, tag_uuid) "
                "SELECT id, ? FROM assets WHERE uuid = ?",
                (str(tag_uuid), asset))
        conn.commit()

    bind(a_img, west)            # 风景/湖泊/西湖
    bind(a_cpoy, travel)         # display_name = 风景 的那个节点
    bind(a_video, mountain)      # 自然/山（被 风景 下的别名指向）
    bind(a_sky, person)          # 人物

    album = AlbumService(AlbumRepository(db), ViewRepository(db)).create(
        AlbumCreate(title="旅行"))
    album_id = conn.execute("SELECT id FROM albums WHERE uuid = ?",
                            (str(album.uuid),)).fetchone()["id"]
    for asset in (a_img, a_cpoy, a_sky):
        conn.execute(
            "INSERT INTO album_assets (album_id, asset_id) "
            "SELECT ?, id FROM assets WHERE uuid = ?", (album_id, asset))
    conn.commit()

    view = ViewService(ViewRepository(db))
    _ = (lake, scene_alias, person_alias)
    return {
        "db": db, "conn": conn, "tags": tags, "view": view,
        "query": QueryService(view, tags),
        "scene": scene, "lake": lake, "west": west,
        "person": person, "nature": nature, "mountain": mountain,
        "travel": travel,
        "a_img": a_img, "a_cpoy": a_cpoy, "a_noext": a_noext,
        "a_video": a_video, "a_sky": a_sky,
        "album": album,
    }


def test_tag_name_mode_is_actual_plus_display_plus_alias(rich):
    """名称模式 = actual_name ∪ display_name ∪ 别名入口，命中后统一展开子树。"""
    query = rich["query"]
    # 风景：actual 的「风景」子树 + display 叫「风景」的 travel → 三张
    assert _names(query.run("tag:风景")) == [
        "video.mp4", "file_abcd （1）.cpoy.png", "IMG_2024_001.JPG"]
    # 只比 actual_name：travel 不再混进来（但别名 山景 在 风景 子树里照样展开）
    assert _names(query.run("tag:*/风景")) == ["video.mp4", "IMG_2024_001.JPG"]
    # 别名入口（根下的「旅行别名」→ 人物）
    assert _names(query.run("tag:旅行别名")) == ["sky.PNG"]
    # 精确节点自身（= 不展开）：命中「风景」节点自身（没绑定）+ display 同名的
    # travel（挂了 cpoy 那张）—— 名称模式的两个入口都算
    assert _names(query.run("tag=风景")) == ["file_abcd （1）.cpoy.png"]
    assert _names(query.run("tag=travel")) == ["file_abcd （1）.cpoy.png"]
    # 路径模式没有 display 入口：``tag=/风景`` 只落到「风景」节点自身（没绑定）
    assert query.run("tag=/风景").total == 0


def test_tag_path_and_suffix_path_modes(rich):
    """含 ``/`` = 路径模式：``/`` 锚定根；不带 ``/`` 开头 = 后缀路径。"""
    query = rich["query"]
    assert _names(query.run("tag:/风景/湖泊")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("tag=/风景/湖泊")) == []     # 节点自身没绑定
    assert _names(query.run("tag=/风景/湖泊/西湖")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("tag:湖泊/西湖")) == ["IMG_2024_001.JPG"]
    # 路径只认 actual_name：display_name 不能当路径段
    assert query.run("tag:/旅行/travel").total == 0


def test_tag_uuid_prefix_anchors_the_node(rich):
    """``tag.uuid:`` 前缀锚定 → 子树展开；``tag.uuid=`` → 精确节点自身。"""
    query = rich["query"]
    lake = str(rich["lake"])
    assert _names(query.run(f"tag.uuid:{lake[:8]}")) == ["IMG_2024_001.JPG"]
    assert _names(query.run(f"tag.uuid:{lake[:8]} tag=/风景/湖泊/西湖")) == [
        "IMG_2024_001.JPG"]
    # 精确节点：只挑直接挂在该节点上的资产（湖泊 上没有）
    assert query.run(f"tag.uuid={lake[:8]}").total == 0
    # 精确到一个有绑定的节点
    west = str(rich["west"])
    assert _names(query.run(f"tag.uuid={west[:8]}")) == ["IMG_2024_001.JPG"]
    # 前缀不存在 → 空集（不是"不限制"）
    assert query.run("tag.uuid:ffffffff").total == 0


def test_file_and_stem_and_ext_are_three_different_keys(rich):
    """``file:`` 完整名 / ``stem:`` 逻辑名 / ``ext:`` 语法糖（三键互不歧义）。"""
    query = rich["query"]
    assert _names(query.run("file:IMG")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("file:*abcd*")) == ["file_abcd （1）.cpoy.png"]
    assert _names(query.run("file=IMG_2024_001.JPG")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("file:img")) == ["IMG_2024_001.JPG"]   # 默认不区分大小写
    assert _names(query.run("file:/^IMG_\\d+_001\\.JPG$/")) == ["IMG_2024_001.JPG"]
    assert query.run("file:/^img_/i").total == 1                     # flag i 才忽略
    assert query.run("file:/^img_/").total == 0                      # 正则默认区分
    with pytest.raises(ValueError):                                   # 未闭合的正则报错
        query.run("file:/^img_")

    assert _names(query.run("stem:IMG_2024")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("stem:/^file_.*cpoy$/")) == [
        "file_abcd （1）.cpoy.png"]
    # ``=`` 永远是"精确"（值当字面量，不认正则）—— 正则要写 ``:``
    assert query.run("stem=/^file_.*cpoy$/").total == 0
    assert _names(query.run("stem=noext")) == ["noext"]

    assert _names(query.run("ext:png")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png"]      # 大小写无关
    assert _names(query.run("ext:PNG")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png"]
    assert query.run("ext:jpg").total == 1
    # 无尾缀的 png 文件：file: / stem: 命中，ext: 不命中
    assert _names(query.run("file:noext")) == ["noext"]
    assert query.run("ext:noext").total == 0
    with pytest.raises(ValueError):
        query.run("ext:p*")


def test_mime_prefix_name_and_exact(rich):
    query = rich["query"]
    assert _names(query.run("mime:image")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png", "IMG_2024_001.JPG"]
    assert _names(query.run("mime:image/png")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png"]
    assert _names(query.run("mime:png")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png"]
    assert _names(query.run("mime=video/mp4")) == ["video.mp4"]
    assert _names(query.run("mime:video/mp4")) == ["video.mp4"]
    assert _names(query.run("-mime:image/png")) == [
        "video.mp4", "noext", "IMG_2024_001.JPG"]


def test_album_by_name_and_uuid_and_asset_uuid(rich):
    query = rich["query"]
    assert _names(query.run("album:旅行")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png", "IMG_2024_001.JPG"]
    assert _names(query.run("album:*旅*")) == _names(query.run("album:旅行"))
    assert _names(query.run("album:旅行 file:IMG_*")) == ["IMG_2024_001.JPG"]
    assert query.run("album:不存在").total == 0
    assert _names(query.run(f"album.uuid:{str(rich['album'].uuid)[:8]}")) == [
        "sky.PNG", "file_abcd （1）.cpoy.png", "IMG_2024_001.JPG"]

    assert _names(query.run(f"uuid:{rich['a_img'][:8]}")) == ["IMG_2024_001.JPG"]
    assert _names(query.run(f"uuid={rich['a_img']}")) == ["IMG_2024_001.JPG"]
    assert query.run("uuid:ffffffff").total == 0


def test_favorite_numeric_range_and_comparison(rich):
    query = rich["query"]
    assert _names(query.run("favorite:1")) == ["IMG_2024_001.JPG"]
    assert _names(query.run("favorite:>=1")) == ["IMG_2024_001.JPG"]
    assert query.run("favorite:2..5").total == 0
    with pytest.raises(ValueError):
        query.run("favorite:maybe")
    with pytest.raises(ValueError):
        query.run("favorite:5..2")


def test_sort_by_duration_and_size_and_stem(rich):
    query = rich["query"]
    assert _names(query.run("sort:duration"))[0] == "video.mp4"   # NULL 排最后
    assert _names(query.run("sort:-size")) == [
        "video.mp4", "IMG_2024_001.JPG", "sky.PNG",
        "file_abcd （1）.cpoy.png", "noext"]
    assert _names(query.run("sort:stem")) == [
        "IMG_2024_001.JPG", "file_abcd （1）.cpoy.png", "noext",
        "sky.PNG", "video.mp4"]


def test_cursor_pagination_walks_the_whole_chain(rich):
    """cursor 分页：next_cursor 续读；总数字段不受 cursor 影响。"""
    query = rich["query"]
    seen: list[str] = []
    cursor = None
    while True:
        page = query.run("sort:file", limit=2, cursor=cursor)
        assert page.pagination == "cursor"
        assert page.total == 5
        seen.extend(_names(page))
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [
        "IMG_2024_001.JPG", "file_abcd （1）.cpoy.png", "noext",
        "sky.PNG", "video.mp4"]
    assert len(seen) == len(set(seen))

    # 平铺的 offset 分页给出同一序列
    offset_seen = []
    for offset in (0, 2, 4):
        offset_seen.extend(_names(query.run("sort:file", offset=offset, limit=2)))
    assert offset_seen == seen


def test_cursor_partitions_a_chain_with_ties(rich):
    """等值 ties：cursor 靠 tie-break 也走得不重不漏。"""
    query = rich["query"]
    seen: list[str] = []
    cursor = None
    while True:
        page = query.run("sort:mime", limit=2, cursor=cursor)
        seen.extend(_names(page))
        cursor = page.next_cursor
        if cursor is None:
            break
    assert sorted(seen) == sorted(_names(query.run("sort:mime")))
    assert len(seen) == 5


def test_random_sort_forces_offset_pagination(rich):
    """``sort:random``：没有稳定顺序 → 降级 offset，cursor 被忽略。"""
    query = rich["query"]
    page = query.run("sort:random", limit=2)
    assert page.pagination == "offset"
    assert page.next_cursor is None
    assert len(page.items) == 2 and page.total == 5
    ignored = query.run("sort:random", limit=2, cursor="whatever")
    assert ignored.pagination == "offset"
    assert len(ignored.items) == 2


def test_a_bad_cursor_is_a_value_error(rich):
    with pytest.raises(ValueError):
        rich["query"].run("sort:file", cursor="not-a-cursor")


# =========================================================================== #
# 六、编译层：白名单 / 转义 / 恒假
# =========================================================================== #
def test_compiler_rejects_unknown_alias_and_bad_leaves():
    from albuswall.repositories.utils.query_expr import compile_condition

    with pytest.raises(ValueError):
        compile_condition("evil", Leaf(WORD, ("x",)))
    with pytest.raises(ValueError):        # 白名单外的列名
        compile_condition("", Leaf(TEXT, ("password", "prefix", "x")))
    with pytest.raises(ValueError):        # 白名单外的比较方式
        compile_condition("", Leaf(TEXT, ("original_name", "fuzzy", "x")))
    with pytest.raises(ValueError):        # 不认识的叶子 kind
        compile_condition("", Leaf("nope", ()))


def test_empty_condition_and_empty_tag_set_compile_to_constants():
    from albuswall.repositories.utils.query_expr import compile_condition
    from albuswall.dto.query_ast import TAG

    assert compile_condition("", None) == ("", ())
    assert compile_condition("", And(())) == ("", ())
    assert compile_condition("", Leaf(TAG, ((),))) == ("1 = 0", ())
    assert compile_condition("", Or((Leaf(TAG, ((),)),))) == ("1 = 0", ())
    # 排除一个空集：NOT(1 = 0) 恒真 → 不产出条件
    assert compile_condition("", And((Leaf(TAG, ((),)),)))[0] == "1 = 0"


def test_like_wildcards_in_a_query_word_are_escaped(world):
    """``%`` / ``_`` 是字面量 —— 搜 ``100%`` 不该变成"全部资产"。"""
    page = world["query"].run("100%")
    assert page.total == 0


def test_like_escaping_of_user_input():
    from albuswall.repositories.utils.query_expr import compile_condition
    from albuswall.dto.query_ast import MIME

    clause, params = compile_condition("", Leaf(WORD, ("100%_x",)))
    assert clause and all("100\\%\\_x" in str(param) for param in params)

    # 前缀模式：用户写的 % / _ 是字面量（只有我们要加的尾部 % 是通配）
    clause, params = compile_condition("", Leaf(TEXT, ("original_name", "prefix", "a_b%")))
    assert clause == "assets.original_name LIKE ? ESCAPE '\\'"
    assert params == ("a\\_b\\%%",)

    # MIME 前缀：video → video 或 video/%
    clause, params = compile_condition("", Leaf(MIME, ("prefix", "video")))
    assert "assets.mime_type = ?" in clause and params == ("video", "video/%")


def test_regex_literal_flags_are_validated():
    from albuswall.utils.regexp import compile_regex

    assert compile_regex("/^a/i").search("A")
    assert compile_regex("/^a/").search("A") is None
    with pytest.raises(ValueError):
        compile_regex("/a/x")
    with pytest.raises(ValueError):
        compile_regex("not-a-literal")


# =========================================================================== #
# 七、schema v2：生成列 / 收藏放宽 / 别名展示名 / 迁移
# =========================================================================== #
@pytest.mark.parametrize("name", [
    "IMG_2024_001.JPG", "a.b.c.jpeg", "noext", ".bashrc", "a.", "..a.png",
    "a..b", "...", "", "档案.照片.JPG", "file_abcd （1）.cpoy.png",
])
def test_generated_stem_and_ext_match_splitext(db, name):
    """``stem`` / ``ext`` 生成列与 ``os.path.splitext`` 同口径（同一个表里验）。"""
    conn = db.connect()
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash) VALUES (?, ?, 0, ?, 'image/jpeg', ?)",
        (str(uuid4()), f"d/{name}", name, str(uuid4())))
    row = conn.execute(
        "SELECT stem, ext FROM assets WHERE original_name = ?", (name,)).fetchone()
    assert (row["stem"], row["ext"]) == os.path.splitext(name)


def test_generated_duration_comes_from_exif_json(db):
    conn = db.connect()
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash, exif_json) VALUES (?, 'd/v.mp4', 0, 'v.mp4', "
        "'video/mp4', ?, '{\"duration\": \"12.5\"}')",
        (str(uuid4()), str(uuid4())))
    row = conn.execute(
        "SELECT duration FROM assets WHERE original_name = 'v.mp4'").fetchone()
    assert row["duration"] == pytest.approx(12.5)


def test_favorite_check_is_relaxed_to_a_rating_range(db):
    conn = db.connect()
    uuid = str(uuid4())
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash, is_favorite) VALUES (?, 'd/a.jpg', 0, "
        "'a.jpg', 'image/jpeg', ?, 5)", (uuid, uuid))
    conn.commit()
    row = conn.execute(
        "SELECT is_favorite FROM assets WHERE uuid = ?", (uuid,)).fetchone()
    assert row["is_favorite"] == 5
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE assets SET is_favorite = 6 WHERE uuid = ?", (uuid,))


def test_alias_rows_carry_a_display_name(db):
    conn = db.connect()
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(tag_aliases)")}
    assert "display_name" in columns


def test_schema_version_is_the_v2_shape():
    assert SCHEMA_VERSION == 2


#: v1 的 ``assets`` 形态（整表重建之前的那个历史形状）：没有生成列，有
#: ``is_hidden`` / ``hidden_at``，收藏是布尔 CHECK。测试拿它造一个真正的"v1 库"。
_V1_ASSETS_DDL = """
CREATE TABLE assets__v1 (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid              TEXT    NOT NULL UNIQUE,
    file_path         TEXT    NOT NULL,
    source_id         INTEGER NOT NULL DEFAULT 0,
    thumb_path        TEXT,
    thumb_small_path  TEXT,
    thumb_medium_path TEXT,
    thumb_large_path  TEXT,
    original_name     TEXT    NOT NULL,
    mime_type         TEXT    NOT NULL,
    file_hash         TEXT    NOT NULL,
    file_size         INTEGER NOT NULL DEFAULT 0,
    width             INTEGER NOT NULL DEFAULT 0,
    height            INTEGER NOT NULL DEFAULT 0,
    taken_at          TEXT,
    city              TEXT,
    exif_json         TEXT,
    is_favorite       INTEGER NOT NULL DEFAULT 0,
    is_hidden         INTEGER NOT NULL DEFAULT 0,
    hidden_at         TEXT,
    is_deleted        INTEGER NOT NULL DEFAULT 0,
    deleted_at        TEXT,
    created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    CONSTRAINT chk_assets_favorite_bool CHECK (is_favorite IN (0,1)),
    CONSTRAINT chk_assets_deleted_bool  CHECK (is_deleted  IN (0,1)),
    FOREIGN KEY (source_id) REFERENCES ingest_source(id) ON DELETE RESTRICT
)
"""


def _downgrade_assets_to_v1(db_path) -> None:
    """把 ``assets`` 换回 v1 形态并把版本号退回 1（其余表已是当前形态）。"""
    base_columns = (
        "id", "uuid", "file_path", "source_id",
        "thumb_path", "thumb_small_path", "thumb_medium_path", "thumb_large_path",
        "original_name", "mime_type", "file_hash", "file_size",
        "width", "height", "taken_at", "city", "exif_json",
        "is_favorite", "is_deleted", "deleted_at", "created_at", "modified_at",
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(_V1_ASSETS_DDL)
        cols = ", ".join(base_columns)
        conn.execute(f"INSERT INTO assets__v1 ({cols}) SELECT {cols} FROM assets")
        conn.execute("DROP TABLE assets")
        conn.execute("ALTER TABLE assets__v1 RENAME TO assets")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()


def test_shipped_v1_to_v2_rebuilds_assets_and_keeps_the_rows(tmp_path):
    """出货的 ``v1_to_v2``（真实脚本）：v1 的 assets → 生成列 + 收藏放宽。"""
    from albuswall.infrastructure.database.migrations import v1_to_v2

    db_path = tmp_path / "db.db"
    created = Connector(db_path, schema_file=DEFAULT_SCHEMA_FILE)
    conn = created.connect()
    old_uuid = str(uuid4())
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash, is_favorite) VALUES (?, 'd/a.b.png', 0, "
        "'a.b.png', 'image/png', ?, 1)", (old_uuid, old_uuid))
    conn.commit()
    created.close()
    _downgrade_assets_to_v1(db_path)
    Connector._initialized_dbs.clear()

    upgraded = Connector(db_path, schema_file=DEFAULT_SCHEMA_FILE)
    conn = upgraded.connect()
    try:
        row = conn.execute(
            "SELECT * FROM assets WHERE uuid = ?", (old_uuid,)).fetchone()
        assert (row["stem"], row["ext"]) == ("a.b", ".png")
        assert row["is_favorite"] == 1
        # 隐藏列换成生成列：老列没了，新列在（生成列只有 table_xinfo 看得到）
        columns = {str(r[1]) for r in conn.execute("PRAGMA table_xinfo(assets)")}
        assert "is_hidden" not in columns and "hidden_at" not in columns
        assert {"stem", "ext", "duration"} <= columns
        # 别名也有展示名了
        alias_columns = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(tag_aliases)")}
        assert "display_name" in alias_columns
        # 收藏的 CHECK 放宽成 0..5
        conn.execute("UPDATE assets SET is_favorite = 5 WHERE uuid = ?",
                     (old_uuid,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE assets SET is_favorite = 6 WHERE uuid = ?",
                         (old_uuid,))
        conn.commit()
        # 幂等：已经是当前形态了，再跑一遍脚本不炸、不改数据
        v1_to_v2.upgrade(conn)
        row = conn.execute("SELECT stem, ext FROM assets WHERE uuid = ?",
                           (old_uuid,)).fetchone()
        assert (row["stem"], row["ext"]) == ("a.b", ".png")
    finally:
        upgraded.close()


def test_schema_has_the_group_tables(db):
    """「组」只**建表**：两张表 + 索引 + 触发器都在，且是空的。

    组**没有** title / description（用户只看资产平铺流，不展示组）。
    """
    conn = db.connect()
    tables = {row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"groups", "group_assets"} <= tables
    indexes = {row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"idx_group_assets_asset", "idx_group_assets_order",
            "uq_group_assets_primary", "uq_group_assets_primary_asset",
            "idx_groups_active", "idx_groups_deleted"} <= indexes
    triggers = {row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert "trg_groups_modified_at" in triggers
    # 建库不塞种子行：没有"组"这回事，空表
    assert conn.execute("SELECT count(*) AS n FROM groups").fetchone()["n"] == 0
    assert conn.execute(
        "SELECT count(*) AS n FROM group_assets").fetchone()["n"] == 0
    # 组表没有 title / description（删列要有人守着，否则它会悄悄回来）
    columns = {row[1] for row in conn.execute("PRAGMA table_info(groups)")}
    assert columns == {
        "id", "uuid", "is_deleted", "deleted_at", "created_at", "modified_at",
    }


def test_shipped_v1_to_v2_creates_the_group_tables(tmp_path):
    """出货的 ``v1_to_v2``：v1 库里没有组 → 建表 + 索引 + 触发器，既有数据不动。"""
    from albuswall.infrastructure.database.migrations import v1_to_v2

    db_path = tmp_path / "db.db"
    created = Connector(db_path, schema_file=DEFAULT_SCHEMA_FILE)
    conn = created.connect()
    conn.execute("INSERT INTO albums (uuid, title) VALUES ('u1', 'Albus')")
    conn.commit()
    created.close()
    # 退回 v1：组的两张表还没有，版本号退回 1
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP TABLE IF EXISTS group_assets")
        conn.execute("DROP TABLE IF EXISTS groups")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()
    Connector._initialized_dbs.clear()

    upgraded = Connector(db_path, schema_file=DEFAULT_SCHEMA_FILE)
    conn = upgraded.connect()
    try:
        tables = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"groups", "group_assets"} <= tables
        indexes = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert {"idx_group_assets_asset", "idx_group_assets_order",
                "uq_group_assets_primary", "uq_group_assets_primary_asset",
                "idx_groups_active", "idx_groups_deleted"} <= indexes
        triggers = {row["name"] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        assert "trg_groups_modified_at" in triggers
        # 只建表：既有数据一字未动，新表是空的
        assert conn.execute(
            "SELECT count(*) AS n FROM albums WHERE uuid = 'u1'"
        ).fetchone()["n"] == 1
        assert conn.execute(
            "SELECT count(*) AS n FROM groups").fetchone()["n"] == 0
        # 幂等：再跑一次不炸
        v1_to_v2.upgrade(conn)
    finally:
        upgraded.close()
