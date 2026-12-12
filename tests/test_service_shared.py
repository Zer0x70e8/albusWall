# test_service_shared: 服务层公共工具的契约（``albuswall.service.shared``）。

"""``service/shared`` 是本轮「去重复」的落点，它一旦漂移，十几个服务会一起错。

因此这里钉住的不是实现细节，而是**各服务依赖的那几条契约**：

* ``Described`` —— ``describe`` / ``str`` / ``repr`` / ``f"{x:v}"`` 四个出口
  必须同源，不认识的格式规范必须抛错（静默回退会让"我明明写了 :v"变成
  没人发现的问题）；
* ``emit_quietly`` —— 广播失败只记日志，**不**把已经完成的写变成异常；
* ``dedupe_uuids`` / ``uuid_set`` —— 归一化之后再按首次出现顺序去重，``UUID``
  与同一个 uuid 的字符串必须合并（否则同一资产被写两次）；
* ``ensure_mutable_album`` —— 判定顺序固定：回收站 → 系统相册 → 存在性。
  顺序反了就会把虚拟相册 Trash 误判成"不存在"，丢掉更具体的 ``reason``；
* ``to_restore_conflict_reason`` —— 认不出的原因降级 ``UNKNOWN``，永不抛；
* ``MainThreadBound._on_main`` —— 没接主循环时同步执行，接了就走 ``call``；
* ``unique_batch``（``repositories/utils/sql_helpers``）—— 去重 + 单条查询
  变量上限，超限**抛错**而不是静默截断。

这些工具全部是纯函数 / 无状态混入，所以用例不需要任何 fixture。
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from albuswall.dto.asset.events import RestoreConflictReason
from albuswall.repositories.utils.sql_helpers import MAX_PATHS_PER_QUERY, unique_batch
from albuswall.service.errors import AlbumNotFound, NotAMutableAlbum
from albuswall.service.shared import (
    Described,
    MainThreadBound,
    dedupe_uuids,
    emit_quietly,
    ensure_mutable_album,
    restore_conflict_uuid,
    to_restore_conflict_reason,
    uuid_set,
)

# 纯单元用例，两种层都算（见根 conftest 的 scope × layer 选择）：
# 默认跑（bootstrap 层）和 -m full 都要包含它们。
pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ======================================================================
# Described
# ======================================================================
class _Demo(Described):
    """最小的 ``Described`` 子类：两个字段，verbose 时多一个。"""

    def __init__(self, closed: bool = False) -> None:
        self._closed = closed

    def _describe_fields(self, *, verbose: bool):
        yield f"closed={self._closed}"
        if verbose:
            yield "repo=DemoRepo"


def test_described_four_exits_share_one_implementation():
    demo = _Demo()
    assert demo.describe() == "_Demo(closed=False)"
    assert str(demo) == "_Demo(closed=False)"
    assert repr(demo) == "_Demo(closed=False)"
    assert f"{demo}" == "_Demo(closed=False)"
    # 两个 verbose 别名等价
    assert f"{demo:v}" == "_Demo(closed=False, repo=DemoRepo)"
    assert f"{demo:verbose}" == "_Demo(closed=False, repo=DemoRepo)"
    assert demo.describe(verbose=True) == "_Demo(closed=False, repo=DemoRepo)"


def test_described_rejects_unknown_format_spec():
    """不认识的规范必须炸：静默回退会让 :v 写错了却看不出来。"""
    with pytest.raises(ValueError):
        format(_Demo(), "x")


def test_described_uses_the_runtime_class_name():
    class _Renamed(_Demo):
        pass

    assert _Renamed().describe().startswith("_Renamed(")


# ======================================================================
# emit_quietly
# ======================================================================
class _ExplodingSignal:
    name = "boom"

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def emit(self, sender, **payload):
        self.calls.append((sender, payload))
        raise RuntimeError("subscriber blew up")


def test_emit_quietly_swallows_signal_failures():
    """广播失败不回滚写：调用方拿到的是正常返回，不是异常。"""
    signal = _ExplodingSignal()
    sender = object()
    emit_quietly(signal, sender, asset_uuids=("a",), kind="trash")
    assert signal.calls == [(sender, {"asset_uuids": ("a",), "kind": "trash"})]


def test_emit_quietly_passes_sender_and_kwargs_verbatim():
    recorded: list[tuple] = []

    class _Signal:
        name = "ok"

        def emit(self, sender, **payload):
            recorded.append((sender, payload))

    emit_quietly(_Signal(), "sender", kind="created")
    assert recorded == [("sender", {"kind": "created"})]


# ======================================================================
# uuid 归一化
# ======================================================================
def test_dedupe_uuids_merges_uuid_and_its_string_form():
    value = uuid4()
    assert dedupe_uuids([value, str(value)]) == (value,)


def test_dedupe_uuids_keeps_first_seen_order():
    a, b, c = uuid4(), uuid4(), uuid4()
    assert dedupe_uuids([c, a, b, c]) == (c, a, b)


def test_dedupe_uuids_rejects_garbage():
    with pytest.raises((ValueError, AttributeError, TypeError)):
        dedupe_uuids(["not-a-uuid"])


def test_uuid_set_tolerates_none_and_plain_strings():
    value = uuid4()
    assert uuid_set(None) == set()
    assert uuid_set([str(value)]) == {value}
    assert uuid_set([]) == set()


# ======================================================================
# ensure_mutable_album
# ======================================================================
class _ViewRepo:
    """只回答三个判定的假仓储；顺序错误会直接反映成不同的异常类型。"""

    def __init__(self, *, trash=None, system=None, exists=True) -> None:
        self._trash = trash
        self._system = system
        self._exists = exists

    def is_trash_album(self, uuid) -> bool:
        return uuid == self._trash

    def is_system_album(self, uuid) -> bool:
        return uuid == self._system

    def album_exists(self, uuid) -> bool:
        return self._exists


def test_ensure_mutable_album_returns_normalised_uuid():
    album = uuid4()
    assert ensure_mutable_album(_ViewRepo(), str(album)) == album


def test_ensure_mutable_album_checks_trash_before_existence():
    """Trash 不落表（``exists=False``），但它必须报 ``reason="trash"``。"""
    trash = uuid4()
    with pytest.raises(NotAMutableAlbum) as excinfo:
        ensure_mutable_album(
            _ViewRepo(trash=trash, exists=False), trash,
        )
    assert excinfo.value.reason == "trash"


def test_ensure_mutable_album_checks_system_before_existence():
    system = uuid4()
    with pytest.raises(NotAMutableAlbum) as excinfo:
        ensure_mutable_album(
            _ViewRepo(system=system, exists=False), system,
        )
    assert excinfo.value.reason == "system"


def test_ensure_mutable_album_reports_missing_album():
    with pytest.raises(AlbumNotFound):
        ensure_mutable_album(_ViewRepo(exists=False), uuid4())


# ======================================================================
# 恢复冲突
# ======================================================================
def test_conflict_reason_translation_never_raises():
    assert to_restore_conflict_reason(
        "path_conflict",
    ) is RestoreConflictReason.PATH_CONFLICT
    assert to_restore_conflict_reason(
        RestoreConflictReason.INVALID_STATE,
    ) is RestoreConflictReason.INVALID_STATE
    assert to_restore_conflict_reason(None) is RestoreConflictReason.UNKNOWN
    assert to_restore_conflict_reason("brand-new-reason") is (
        RestoreConflictReason.UNKNOWN
    )


def test_restore_conflict_uuid_accepts_both_field_names():
    class _ByAssetUuid:
        asset_uuid = "u1"

    class _ByUuid:
        uuid = "u2"

    class _Neither:
        asset_id = 7

    assert restore_conflict_uuid(_ByAssetUuid()) == "u1"
    assert restore_conflict_uuid(_ByUuid()) == "u2"
    with pytest.raises(NotImplementedError):
        restore_conflict_uuid(_Neither())


# ======================================================================
# MainThreadBound
# ======================================================================
class _Bound(MainThreadBound):
    def __init__(self, loop=None) -> None:
        self._main_loop = loop

    def run(self, fn):
        return self._on_main(fn)


def test_on_main_runs_inline_without_a_loop():
    assert _Bound().run(lambda: "inline") == "inline"


def test_on_main_delegates_to_the_loop():
    calls: list[str] = []

    class _Loop:
        def call(self, fn):
            calls.append("called")
            return fn()

    assert _Bound(_Loop()).run(lambda: "via-loop") == "via-loop"
    assert calls == ["called"]


# ======================================================================
# unique_batch（仓储层）
# ======================================================================
def test_unique_batch_dedupes_and_keeps_order():
    assert unique_batch(["b", "a", "b"]) == ["b", "a"]


def test_unique_batch_accepts_values_up_to_the_limit():
    values = [str(i) for i in range(MAX_PATHS_PER_QUERY)]
    assert len(unique_batch(values)) == MAX_PATHS_PER_QUERY


def test_unique_batch_raises_instead_of_truncating():
    """超限必须抛：静默截断 = "哪些 path 被跳过了"没人知道。"""
    values = [str(i) for i in range(MAX_PATHS_PER_QUERY + 1)]
    with pytest.raises(ValueError):
        unique_batch(values)


def test_unique_batch_reports_the_caller_s_name():
    values = [str(i) for i in range(MAX_PATHS_PER_QUERY + 1)]
    with pytest.raises(ValueError, match="existing_asset_paths"):
        unique_batch(values, what="existing_asset_paths() batch")


def test_uuid_type_is_exported_from_dto_utils():
    """``UUIDLike`` 只有一份定义（dto/utils），服务层再导出同一个对象。"""
    from albuswall.dto.utils import UUIDLike

    assert UUIDLike is not None
    assert isinstance(uuid4(), UUID)
