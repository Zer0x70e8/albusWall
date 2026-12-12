# test_database_split: the main database and the cache database are two files.

"""两个库的契约：主库放用户数据，缓存库放派生数据，两者互不依赖。

这个模块钉住的是**拆分本身**，不是 SQL 细节：

* 候选缓存表只存在于缓存库里（主库 schema 里没有它）；
* 两个 ``Connector`` 各指一个文件，扫描时的"见过的路径"由两个仓储各答一半，
  结果与老的单库 ``find_missing_paths`` 同义；
* 资产插入（主库）与候选置终态（缓存库）是两次提交，由服务层组合；
* 缓存库可以整份删掉：删了下一次 ``connect()`` 会按自己的 schema 重建，
  主库一个字节都不动。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from albuswall.common.enums import CandidateStatus
from albuswall.dto.import_ import AssetCandidateCache, AssetCreate
from albuswall.infrastructure.database.connector import (
    CACHE_SCHEMA_FILE,
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.candidate import CandidateRepository
from albuswall.repositories.import_ import AssetInsertStatus, ImportRepository

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _tables(connector: Connector) -> set[str]:
    conn = connector.connect()
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {row["name"] for row in rows}


@pytest.fixture
def databases(tmp_path: Path):
    """(主库文件, 缓存库文件, ImportRepository, CandidateRepository)。

    ``Connector`` 是懒的（第一次 ``connect()`` 才建文件），所以这里先各连一次，
    文件名 / 表结构从那时起就是真的。
    """
    main_file = tmp_path / "data" / "db.db"
    cache_file = tmp_path / "cache" / "cache.db"
    main = Connector(main_file, schema_file=DEFAULT_SCHEMA_FILE)
    cache = Connector(cache_file, schema_file=CACHE_SCHEMA_FILE)
    main_tables, cache_tables = _tables(main), _tables(cache)
    yield main_file, cache_file, main_tables, cache_tables, \
        ImportRepository(main), CandidateRepository(cache)
    main.close()
    cache.close()


def test_candidate_table_lives_only_in_the_cache_database(databases):
    main_file, cache_file, main_tables, cache_tables, _i, _c = databases

    assert main_file.is_file() and cache_file.is_file()
    assert main_file != cache_file

    assert "assets" in main_tables
    assert "asset_candidate_cache" not in main_tables
    assert "asset_candidate_cache" in cache_tables
    assert "assets" not in cache_tables


def test_scan_sees_paths_in_both_databases(databases):
    _main, _cache, _mt, _ct, import_repo, candidate_repo = databases

    candidate_repo.create_candidate_cache_batch([
        AssetCandidateCache(
            uuid=uuid4(), path="queued.jpg", source_id=0, mime_type="image/jpeg"),
    ])
    asset = AssetCreate(
        uuid=uuid4(), file_path="imported.jpg", original_name="imported.jpg",
        mime_type="image/jpeg", file_hash="h1", source_id=0,
    )
    assert import_repo.insert_asset(asset).status is AssetInsertStatus.INSERTED

    batch = ("queued.jpg", "imported.jpg", "new.jpg")
    known = import_repo.existing_asset_paths(0, *batch)
    known |= candidate_repo.existing_paths(0, *batch)

    assert known == {"queued.jpg", "imported.jpg"}


def test_duplicate_asset_is_reported_not_raised(databases):
    _main, _cache, _mt, _ct, import_repo, candidate_repo = databases

    asset = AssetCreate(
        uuid=uuid4(), file_path="a.jpg", original_name="a.jpg",
        mime_type="image/jpeg", file_hash="h", source_id=0,
    )
    first = import_repo.insert_asset(asset)
    assert first.status is AssetInsertStatus.INSERTED
    assert first.uuid == asset.uuid

    second = import_repo.insert_asset(
        AssetCreate(
            uuid=uuid4(), file_path="a.jpg", original_name="a.jpg",
            mime_type="image/jpeg", file_hash="h2", source_id=0,
        )
    )
    assert second.status is AssetInsertStatus.DUPLICATE
    assert second.uuid is None

    # 服务层把 duplicate 翻译成候选的 skipped（见 ImportService._finalize）。
    candidate_repo.create_candidate_cache_batch([
        AssetCandidateCache(
            uuid=uuid4(), path="a.jpg", source_id=0, mime_type="image/jpeg"),
    ])
    skipped_id = list(candidate_repo.get_pending_candidates(limit=1))[0].id
    candidate_repo.mark_candidate_skipped(skipped_id)
    assert (
        candidate_repo.get_candidate_status(skipped_id) is CandidateStatus.SKIPPED
    )


def test_candidate_final_state_is_written_to_the_cache_database(databases):
    _main, cache_file, _mt, _ct, _import_repo, candidate_repo = databases

    candidate_repo.create_candidate_cache_batch([
        AssetCandidateCache(
            uuid=uuid4(), path="x.jpg", source_id=0, mime_type="image/jpeg"),
    ])
    pending = list(candidate_repo.get_pending_candidates(limit=1))
    assert len(pending) == 1
    candidate_id = pending[0].id

    candidate_repo.mark_candidate_done(candidate_id)
    assert candidate_repo.get_candidate_status(candidate_id) is CandidateStatus.DONE

    with sqlite3.connect(cache_file) as conn:
        status = conn.execute(
            "SELECT status FROM asset_candidate_cache WHERE id = ?",
            (candidate_id,),
        ).fetchone()[0]
    assert status == CandidateStatus.DONE.value


def test_cache_database_can_be_deleted_and_is_rebuilt(tmp_path: Path):
    main_file = tmp_path / "data" / "db.db"
    cache_file = tmp_path / "cache" / "cache.db"

    cache = Connector(cache_file, schema_file=CACHE_SCHEMA_FILE)
    CandidateRepository(cache).create_candidate_cache_batch([
        AssetCandidateCache(
            uuid=uuid4(), path="y.jpg", source_id=1, mime_type="image/jpeg"),
    ])
    cache.close()

    # 用户删掉缓存库：下一次 connect 会按缓存库自己的 schema 重建。
    # 不需要谁手工清 ``Connector._initialized_dbs`` —— 文件在连接前不存在，
    # 连接就把这次初始化当成"新建库"重新建表。
    cache_file.unlink()
    assert not cache_file.exists()

    rebuilt = Connector(cache_file, schema_file=CACHE_SCHEMA_FILE)
    assert "asset_candidate_cache" in _tables(rebuilt)
    assert list(CandidateRepository(rebuilt).get_pending_candidates()) == []
    rebuilt.close()

    # 主库完全没被碰过（这个用例里它甚至还没建）。
    assert not main_file.exists()
