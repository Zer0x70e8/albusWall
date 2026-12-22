# test_device_mount: device sources, mount escalation, device trigger, schema gate.

"""设备源的完整链路：``ingest_source.device`` → 设备在场 → 挂载 → 目录可见。

这个模块钉住四层各自的**契约**，而不是实现细节：

* 设备标识的形态校验（``utils.path.is_valid_device``）与挂载点校验；
* ``IngestSource`` 的"配置不成立"与"环境不成立"分离 —— 设备源的
  ``source_path`` 在挂载前不存在，必须能被判成"等一等"而不是"配置错了"；
* ``MountService``：已挂载即幂等、挂载点被别的设备占住要报错、设备不在场
  要报错、命令参数按平台组对；
* ``privilege_candidates``：三平台"向用户要权限"的通道顺序；
* ``DeviceTriggerService``：只在状态**翻转**时回调，持续在场不反复唤醒；
* ``Connector`` 的 schema 版本闸门：旧库（``target_path`` 时代）按
  ``migrations`` 的更新脚本升级，**没有脚本就走不了** —— 抛
  ``MigrationPathError`` 并原样留着库文件；新建库被盖章成当前 ``SCHEMA_VERSION``；
* ``SourceStateService``：设备不在场不跟踪、挂载成功才跟踪、显式挂载失败
  抛 ``SourceMountFailed``。
"""

from __future__ import annotations

import sqlite3
from typing import Optional

import pytest

from albuswall.dto.source.command import IngestSourceCreate
from albuswall.dto.source.query import IngestSource
from albuswall.dto.source.events import SourcePurgeReport  # noqa: F401  (契约导入)
from albuswall.dto.trigger import TriggerConfig
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    SCHEMA_VERSION,
    Connector,
    MigrationPathError,
)
from albuswall.infrastructure.mount import device_trigger as device_trigger_mod
from albuswall.infrastructure.mount.detect import MountedVolume
from albuswall.infrastructure.mount.device_trigger import DeviceTriggerService
from albuswall.infrastructure.mount.elevate import (
    MountPermissionError,
    privilege_candidates,
)
from albuswall.infrastructure.mount.service import MountError, MountService
from albuswall.repositories.source import IngestSourceRepository
from albuswall.service.source.errors import SourceMountFailed
from albuswall.service.source.state.service import SourceStateService
from albuswall.utils.path import is_valid_device, is_valid_mount_point
from albuswall.utils.signals import Signal

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 设备标识 / 挂载点形态
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("device", [
    "/dev/sda1",
    "/dev/disk/by-uuid/4329425C354C6A25",
    "UUID=4329425C354C6A25",
    "LABEL=DATA",
    "PARTUUID=abcd-01",
    "Z:",
    "Z:\\",
    "//nas/photos",
    "\\\\nas\\photos",
    "disk2s1",
])
def test_valid_device_specs_are_accepted(device):
    assert is_valid_device(device) is True


@pytest.mark.parametrize("device", [
    "", "   ", "/media/data", "hello world", "nas photos", "some-dir/",
])
def test_invalid_device_specs_are_rejected(device):
    assert is_valid_device(device) is False


def test_mount_point_forms_are_validated_per_platform():
    assert is_valid_mount_point("/media/data")
    assert is_valid_mount_point("Z:")
    assert is_valid_mount_point("\\\\server\\share")
    assert not is_valid_mount_point("media/data")
    assert not is_valid_mount_point("")


# --------------------------------------------------------------------------- #
# DTO 语义：配置不成立 vs 环境不成立
# --------------------------------------------------------------------------- #

def _device_source(**overrides) -> IngestSource:
    kwargs = dict(
        id=1,
        title="lib",
        source_path="/media/data/album/library",
        device="UUID=4329425C354C6A25",
        mount_point="/media/data",
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    )
    kwargs.update(overrides)
    return IngestSource(**kwargs)


def test_device_source_config_is_valid_even_when_directory_is_missing(tmp_path):
    source = _device_source(source_path=str(tmp_path / "not-mounted-yet"))

    # 配置本身成立：设备标识与挂载点都合法。
    assert source.is_config_void() is False
    # 但环境不成立：目录还不存在（设备没挂载）。
    assert source.is_reachable() is False
    assert source.is_void() is True


def test_device_source_without_mount_point_is_a_config_error():
    source = _device_source(mount_point=None)
    assert source.is_config_void() is True


def test_device_source_with_malformed_device_is_a_config_error():
    assert _device_source(device="not a device").is_config_void() is True
    assert _device_source(device=None).is_config_void() is False  # 非设备源


def test_plain_directory_source_keeps_its_semantics(tmp_path):
    source = IngestSource(id=2, title="plain", source_path=str(tmp_path))
    assert source.is_config_void() is False
    assert source.is_reachable() is True
    assert source.is_void() is False


# --------------------------------------------------------------------------- #
# MountService
# --------------------------------------------------------------------------- #

class _FakeMounter:
    """记录调用、可配置"已挂载 / 在场"的最小替身。"""

    def __init__(
            self,
            *,
            present: bool = True,
            mounted: Optional[MountedVolume] = None,
            fail: Optional[MountError] = None,
    ) -> None:
        self.present = present
        self.mounted = mounted
        self.fail = fail
        self.calls: list[tuple[str, str, Optional[str], Optional[str]]] = []

    def is_device_present(self, device: Optional[str]) -> bool:
        return bool(device) and self.present

    def mounted_at(self, mount_point: Optional[str]) -> Optional[MountedVolume]:
        return self.mounted

    def is_mounted(self, mount_point: Optional[str]) -> bool:
        return self.mounted is not None

    def mount(self, device, mount_point, *, fs_type=None, options=None):
        self.calls.append((device, mount_point, fs_type, options))
        if self.fail is not None:
            raise self.fail
        self.mounted = MountedVolume(device=device, mount_point=mount_point)
        return self.mounted


def test_mount_command_is_built_per_platform():
    service = MountService(os_name="linux")
    assert service.build_command("/dev/sda1", "/mnt/x") == [
        "mount", "/dev/sda1", "/mnt/x"
    ]
    assert service.build_command(
        "/dev/sda1", "/mnt/x", "ntfs", "uid=1000"
    ) == ["mount", "-t", "ntfs", "-o", "uid=1000", "/dev/sda1", "/mnt/x"]
    # fstype=auto 时不写 -t，交给系统探测
    assert service.build_command("/dev/sda1", "/mnt/x", "auto") == [
        "mount", "/dev/sda1", "/mnt/x"
    ]


def test_mount_is_idempotent_when_the_same_device_is_mounted():
    mounted = MountedVolume(device="/dev/sda1", mount_point="/media/data")
    service = MountService(
        os_name="linux",
        present=lambda device: True,
        find=lambda point: mounted,
    )
    assert service.is_mounted("/media/data")
    # 同一设备（UUID 写法解析不到节点时按原样比较，见 _same_device）
    result = service.mount("UUID=4329425C354C6A25", "/media/data")
    assert result is mounted


def test_mount_point_occupied_by_another_device_is_an_error():
    mounted = MountedVolume(device="/dev/sdb1", mount_point="/media/data")
    service = MountService(
        os_name="linux",
        present=lambda device: True,
        find=lambda point: mounted,
    )
    with pytest.raises(MountError) as excinfo:
        service.mount("/dev/sda1", "/media/data")
    assert excinfo.value.reason == "occupied"


def test_mount_requires_the_device_to_be_present():
    service = MountService(
        os_name="linux",
        present=lambda device: False,
        find=lambda point: None,
    )
    with pytest.raises(MountError) as excinfo:
        service.mount("/dev/sda1", "/media/data")
    assert excinfo.value.reason == "device_absent"


def test_mount_runs_the_expected_command(tmp_path):
    ran: list[list[str]] = []
    mount_point = tmp_path / "mnt"

    def _runner(argv, timeout):
        ran.append(list(argv))

    service = MountService(
        os_name="linux",
        present=lambda device: True,
        find=lambda point: None,
        runner=_runner,
    )
    with pytest.raises(MountError) as excinfo:          # 挂载表没变 → verify_failed
        service.mount(
        "/dev/sda1", str(mount_point), fs_type="ntfs", options="uid=1000",
    )
    assert excinfo.value.reason == "verify_failed"
    assert mount_point.is_dir()                        # 挂载点目录被建出来了
    assert len(ran) == 1
    assert ran[0][0] == "mount"
    assert ran[0][-2:] == ["/dev/sda1", str(mount_point)]


def test_mount_reports_permission_failures():
    def _runner(argv, timeout):
        raise MountPermissionError("no way to elevate")

    service = MountService(
        os_name="linux",
        present=lambda device: True,
        find=lambda point: None,
        runner=_runner,
    )
    with pytest.raises(MountError) as excinfo:
        service.mount("/dev/sda1", "/tmp/albuswall-mnt-test")
    assert excinfo.value.reason == "permission"


# --------------------------------------------------------------------------- #
# 提权通道
# --------------------------------------------------------------------------- #

def test_linux_privilege_candidates_prefer_the_interactive_channel(monkeypatch):
    monkeypatch.setattr(
        "albuswall.infrastructure.mount.elevate._is_root", lambda: False
    )
    argv = ["mount", "/dev/sda1", "/media/data"]

    # 免密 sudo 可用：它最省事，排在 pkexec 前面（无需用户介入）
    candidates = privilege_candidates(
        argv, os_name="linux", which=lambda name: f"/usr/bin/{name}",
        has_gui=True, sudo_ok=True,
    )
    assert candidates == [
        ["sudo", "-n", *argv],
        ["pkexec", *argv],
        argv,
    ]

    # 需要密码的 sudo：先弹 pkexec 的 polkit 对话框，再退到 sudo -n
    candidates = privilege_candidates(
        argv, os_name="linux", which=lambda name: f"/usr/bin/{name}",
        has_gui=True, sudo_ok=False,
    )
    assert candidates == [
        ["pkexec", *argv],
        ["sudo", "-n", *argv],
        argv,
    ]

    # 无图形会话且没有 sudo：只剩裸命令
    candidates = privilege_candidates(
        argv, os_name="linux", which=lambda name: None, has_gui=False,
        sudo_ok=False,
    )
    assert candidates == [argv]


def test_macos_privilege_candidates_use_osascript(monkeypatch):
    monkeypatch.setattr(
        "albuswall.infrastructure.mount.elevate._is_root", lambda: False
    )
    argv = ["mount", "/dev/disk2s1", "/Volumes/data"]
    candidates = privilege_candidates(
        argv, os_name="darwin", which=lambda name: None, has_gui=True,
    )
    assert candidates[0][0] == "/usr/bin/osascript"
    assert "with administrator privileges" in candidates[0][2]
    assert candidates[-1] == argv


def test_root_does_not_escalate(monkeypatch):
    monkeypatch.setattr(
        "albuswall.infrastructure.mount.elevate._is_root", lambda: True
    )
    argv = ["mount", "/dev/sda1", "/media/data"]
    assert privilege_candidates(argv, os_name="linux") == [argv]


# --------------------------------------------------------------------------- #
# 设备触发
# --------------------------------------------------------------------------- #

def _trigger_config(device: str) -> TriggerConfig:
    cfg = TriggerConfig()
    cfg.update_mode = cfg.update_mode.__class__.DEVICE_TRIGGER
    cfg.device_trigger.enabled = True
    cfg.device_trigger.target = device
    return cfg


def test_device_trigger_fires_only_on_transitions():
    present = {"/dev/sda1": False}
    fired: list[object] = []
    service = DeviceTriggerService(
        fired.append, probe=lambda device: present[device],
    )
    service.start({1: _trigger_config("/dev/sda1")})
    try:
        # 与启动基线一致：不触发
        assert service.poll_once() == []

        present["/dev/sda1"] = True                    # 插入
        assert service.poll_once() == [1]

        # 持续在场：不重复触发（否则每次唤醒都可能重新提权挂载）
        assert service.poll_once() == []

        present["/dev/sda1"] = False                   # 拔出
        assert service.poll_once() == [1]
    finally:
        service.stop()
    assert fired == []


def test_device_trigger_groups_keys_by_device():
    present = {"/dev/sda1": False, "UUID=abc": False}
    service = DeviceTriggerService(
        lambda key: None, probe=lambda device: present[device],
    )
    service.start({
        1: _trigger_config("/dev/sda1"),
        2: _trigger_config("/dev/sda1"),
        3: _trigger_config("UUID=abc"),
    })
    try:
        present["/dev/sda1"] = True
        assert sorted(service.poll_once()) == [1, 2]
    finally:
        service.stop()


def test_device_trigger_upsert_takes_a_baseline_without_firing():
    present = {"/dev/sdb1": True}
    service = DeviceTriggerService(
        lambda key: None, probe=lambda device: present[device],
    )
    service.start({})
    try:
        service.upsert(9, _trigger_config("/dev/sdb1"))
        assert service.poll_once() == []            # 新设备：只记基线
        present["/dev/sdb1"] = False
        assert service.poll_once() == [9]
    finally:
        service.stop()


def test_device_trigger_remove_stops_watching():
    present = {"/dev/sda1": False}
    service = DeviceTriggerService(
        lambda key: None, probe=lambda device: present[device],
    )
    service.start({1: _trigger_config("/dev/sda1")})
    try:
        service.remove(1)
        present["/dev/sda1"] = True
        assert service.poll_once() == []
    finally:
        service.stop()


def test_device_trigger_probe_errors_are_treated_as_absent():
    def _probe(device: str) -> bool:
        raise OSError("boom")

    service = DeviceTriggerService(lambda key: None, probe=_probe)
    service.start({1: _trigger_config("/dev/sda1")})
    try:
        assert service.poll_once() == []            # 探测失败 = 视为不在场，不翻转
    finally:
        service.stop()


# --------------------------------------------------------------------------- #
# schema 版本闸门：版本对不上没路可走就拒绝，绝不悄悄改造旧库
# --------------------------------------------------------------------------- #

_LEGACY_INGEST_SOURCE = """
CREATE TABLE ingest_source (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    title                   TEXT    NOT NULL,
    description             TEXT,
    source_path  TEXT,
    mount_point  TEXT,
    target_path  TEXT,
    auto_mount              INTEGER NOT NULL DEFAULT 0,
    file_type_check         TEXT    NOT NULL DEFAULT 'suffix',
    file_types              TEXT    NOT NULL DEFAULT '[]',
    tags                    TEXT    NOT NULL DEFAULT '[]',
    subfolder_recursion     INTEGER NOT NULL DEFAULT 0,
    subfolder_recursion_depth INTEGER,
    trigger_config          TEXT,
    disabled                INTEGER NOT NULL DEFAULT 0,
    is_deleted              INTEGER NOT NULL DEFAULT 0,
    deleted_at              TEXT,
    created_at              TEXT    NOT NULL DEFAULT '',
    modified_at             TEXT    NOT NULL DEFAULT ''
);
"""


def test_legacy_database_without_a_migration_path_is_rejected(tmp_path):
    """旧结构的库（``user_version=0`` + 有表）必须**报错**，不能被悄悄改造。

    版本比代码旧时程序会按 ``migrations`` 的更新脚本升级；但 ``v0`` 这种
    "有表却没盖过版本号"的库没有、也不该有迁移脚本（那是更早年代的手工产物），
    所以缺脚本时必须拒绝：不猜结构、不重放建表脚本，库文件原样留着。
    """
    db_file = tmp_path / "data" / "db.db"
    db_file.parent.mkdir(parents=True)
    legacy = sqlite3.connect(db_file)
    legacy.executescript(_LEGACY_INGEST_SOURCE)
    legacy.execute(
        "INSERT INTO ingest_source (id, title, source_path, mount_point,"
        " target_path, auto_mount) VALUES (5, 'old', '/mnt/old', '/mnt',"
        " '/dev/sdb1', 1)"
    )
    legacy.commit()
    legacy.close()

    connector = Connector(db_file, schema_file=DEFAULT_SCHEMA_FILE)
    try:
        with pytest.raises(MigrationPathError) as excinfo:
            connector.connect()
        assert "v0" in str(excinfo.value)
        assert "v1" in str(excinfo.value)
        assert str(db_file.resolve()) in str(excinfo.value)
    finally:
        connector.close()

    # 拒绝之后库文件原样留着（不删除、不改造、版本号也没被盖章）。
    assert db_file.exists()
    untouched = sqlite3.connect(db_file)
    try:
        assert untouched.execute("PRAGMA user_version").fetchone()[0] == 0
        columns = {
            row[1]
            for row in untouched.execute("PRAGMA table_info(ingest_source)")
        }
        assert "target_path" in columns, "被拒绝的库不该被改过结构"
    finally:
        untouched.close()


def test_new_database_is_stamped_with_current_schema_version(tmp_path):
    connector = Connector(
        tmp_path / "data" / "db.db", schema_file=DEFAULT_SCHEMA_FILE,
    )
    try:
        conn = connector.connect()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(ingest_source)")
        }
        assert {"device", "fs_type", "mount_options"} <= columns
        assert "target_path" not in columns
    finally:
        connector.close()


# --------------------------------------------------------------------------- #
# 仓储：device 字段 + trigger_config 目标回填
# --------------------------------------------------------------------------- #

@pytest.fixture
def source_repo(tmp_path):
    connector = Connector(
        tmp_path / "data" / "db.db", schema_file=DEFAULT_SCHEMA_FILE,
    )
    yield IngestSourceRepository(connector)
    connector.close()


def test_repository_round_trips_device_fields(source_repo):
    new_id = source_repo.create(IngestSourceCreate(
        title="data disk",
        source_path="/media/data/album/library",
        device="UUID=4329425C354C6A25",
        mount_point="/media/data",
        fs_type="ntfs",
        mount_options="uid=1000,gid=1000,utf8",
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))

    source = source_repo.get_sync_candidate(new_id)
    assert source is not None
    assert source.device == "UUID=4329425C354C6A25"
    assert source.mount_point == "/media/data"
    assert source.fs_type == "ntfs"
    assert source.mount_options == "uid=1000,gid=1000,utf8"
    assert source.auto_mount is True
    assert source.is_config_void() is False


def test_trigger_config_target_is_hydrated_from_device(source_repo):
    new_id = source_repo.create(IngestSourceCreate(
        title="data disk",
        source_path="/media/data/album/library",
        device="UUID=4329425C354C6A25",
        mount_point="/media/data",
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))

    config = source_repo.get_trigger_config(new_id)
    assert config is not None
    # 存储形态里没有 target：仓储用 device 列回填，门面/触发器才拿得到目标。
    assert config.device_trigger.target == "UUID=4329425C354C6A25"
    assert config.is_void() is False

    all_configs = {c.id: c for c in source_repo.get_all_trigger_configs()}
    assert all_configs[new_id].device_trigger.target == "UUID=4329425C354C6A25"


def test_device_trigger_without_device_is_void(source_repo):
    new_id = source_repo.create(IngestSourceCreate(
        title="no device",
        source_path="/tmp",
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))
    config = source_repo.get_trigger_config(new_id)
    assert config is not None
    assert config.is_void() is True     # 没有可等的设备 → 不该注册触发器


# --------------------------------------------------------------------------- #
# 状态层：设备在场 / 挂载 / 跟踪集
# --------------------------------------------------------------------------- #

class _FakeRuntime:
    """只记录对账计划的运行时替身。"""

    def __init__(self) -> None:
        self.plans: list[dict] = []
        self.rescans: list[int] = []

    def reconcile(self, **plan) -> None:
        self.plans.append(plan)

    def rescan(self, source_id: int) -> None:
        self.rescans.append(source_id)

    def shutdown(self) -> None:  # pragma: no cover - 契约占位
        pass


def _make_state(source_repo, mounter) -> tuple[SourceStateService, _FakeRuntime]:
    runtime = _FakeRuntime()
    state = SourceStateService(
        source_repo,
        runtime,
        source_created=Signal("created"),
        source_changed=Signal("changed"),
        source_deleted=Signal("deleted"),
        trash_changed=Signal("trash"),
        mounter=mounter,
    )
    return state, runtime


def _create_mounted_source(repo, tmp_path) -> int:
    library = tmp_path / "library"
    library.mkdir()
    return repo.create(IngestSourceCreate(
        title="data",
        source_path=str(library),
        device="UUID=4329425C354C6A25",
        mount_point=str(tmp_path / "mnt"),
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))


def test_state_tracks_the_source_once_the_device_is_attached(
        source_repo, tmp_path,
):
    source_id = _create_mounted_source(source_repo, tmp_path)

    mounter = _FakeMounter(present=False)
    state, runtime = _make_state(source_repo, mounter)
    state.refresh_source(source_id)
    # 设备没插上：不跟踪，也不提交扫描任务
    assert state.is_tracked(source_id) is False
    assert mounter.calls == []

    # 设备插入（等价于 DeviceTriggerService 回调 → refresh_source）
    mounter.present = True
    state.refresh_source(source_id)
    assert state.is_tracked(source_id) is True
    assert mounter.calls[0][0] == "UUID=4329425C354C6A25"
    assert mounter.calls[0][1] == str(tmp_path / "mnt")


def test_state_does_not_track_when_mount_fails(source_repo, tmp_path):
    source_id = _create_mounted_source(source_repo, tmp_path)
    mounter = _FakeMounter(
        present=True,
        fail=MountError("denied", reason="permission"),
    )
    state, _runtime = _make_state(source_repo, mounter)
    state.refresh_source(source_id)
    assert state.is_tracked(source_id) is False


def test_state_does_not_track_when_the_directory_is_still_missing(
        source_repo, tmp_path,
):
    # auto_mount 关掉：目录得由系统自己挂出来。挂载"成功"（没动作）但目录
    # 依然不存在 → 不跟踪。
    source_id = source_repo.create(IngestSourceCreate(
        title="external",
        source_path=str(tmp_path / "missing"),
        device="UUID=abc",
        mount_point=str(tmp_path / "mnt"),
        auto_mount=False,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))
    mounter = _FakeMounter(present=True)
    state, _runtime = _make_state(source_repo, mounter)
    state.refresh_source(source_id)
    assert state.is_tracked(source_id) is False
    assert mounter.calls == []          # auto_mount=False 不替用户挂载


def test_explicit_mount_raises_for_a_non_device_source(source_repo, tmp_path):
    source_id = source_repo.create(IngestSourceCreate(
        title="plain", source_path=str(tmp_path),
    ))
    mounter = _FakeMounter(present=True)
    state, _runtime = _make_state(source_repo, mounter)
    from albuswall.service.source.errors import SourcePathInvalid

    with pytest.raises(SourcePathInvalid):
        state.mount_source(source_id)


def test_explicit_mount_raises_source_mount_failed(source_repo, tmp_path):
    source_id = _create_mounted_source(source_repo, tmp_path)
    mounter = _FakeMounter(
        present=False,
        fail=MountError("absent", reason="device_absent"),
    )
    state, _runtime = _make_state(source_repo, mounter)
    with pytest.raises(SourceMountFailed) as excinfo:
        state.mount_source(source_id)
    assert excinfo.value.source_id == source_id


def test_device_trigger_module_uses_the_detect_probe_by_default():
    # 默认探测器就是 detect.device_present（不额外引入第二套判断）
    assert device_trigger_mod.device_present is not None


# --------------------------------------------------------------------------- #
# 装配：trigger_facade 默认拿到设备触发器
# --------------------------------------------------------------------------- #

def test_trigger_facade_ships_a_device_handler(source_repo, monkeypatch):
    """``register_trigger_service`` 不传 ``device_handler`` 时用自带实现。

    这是整条自动挂载链路的第一环：没有设备后端，``update_mode=device_trigger``
    的源永远不会被唤醒（设备插入后没人发 ``trigger_refresh_signal``）。
    """
    from albuswall.core import Container
    from albuswall.infrastructure.trigger import register_trigger_service

    monkeypatch.setattr(
        "albuswall.infrastructure.mount.device_trigger.device_present",
        lambda device: present.get(device, False),
    )
    present = {"/dev/sda1": False}

    container = Container()
    container.set(
        "trigger_refresh_signal", Signal("TriggerRefreshRequested")
    )
    fired: list[object] = []
    container.get("trigger_refresh_signal").connect(
        lambda _sender, *, source_id: fired.append(source_id)
    )
    register_trigger_service(container)

    facade = container.get("trigger_facade")
    handler = facade._device_service           # 装配断言，见 docstring
    assert isinstance(handler, DeviceTriggerService)

    source_id = source_repo.create(IngestSourceCreate(
        title="data disk",
        source_path="/media/data/album/library",
        device="/dev/sda1",
        mount_point="/media/data",
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))
    config = source_repo.get_trigger_config(source_id)
    facade.start({source_id: config})
    try:
        service = facade._device_service
        assert service.targets == {source_id: "/dev/sda1"}

        present["/dev/sda1"] = True
        changed = service.poll_once()
        assert changed == [source_id]
        for key in changed:
            # 直接派发回调，不等轮询线程（callback 就是 facade 的
            # update_callback，它固定发 trigger_refresh_signal）
            service._dispatch(key)
        assert fired == [source_id]
    finally:
        facade.stop()


def test_state_drops_the_source_when_the_device_is_removed(
        source_repo, tmp_path,
):
    """设备拔出 → 源从跟踪集剔除（配置没变，变的是环境）。"""
    source_id = _create_mounted_source(source_repo, tmp_path)
    mounter = _FakeMounter(present=True)
    state, runtime = _make_state(source_repo, mounter)

    state.refresh_source(source_id)
    assert state.is_tracked(source_id) is True

    mounter.present = False                       # 拔出
    state.refresh_source(source_id)
    assert state.is_tracked(source_id) is False
    assert runtime.plans[-1] == {"removed_ids": (source_id,)}


def test_start_only_tracks_sources_whose_device_is_attached(
        source_repo, tmp_path,
):
    tracked_id = _create_mounted_source(source_repo, tmp_path)
    absent_id = source_repo.create(IngestSourceCreate(
        title="absent",
        source_path=str(tmp_path / "also-missing"),
        device="/dev/sdz9",
        mount_point=str(tmp_path / "mnt2"),
        auto_mount=True,
        trigger_config={
            "update_mode": "device_trigger",
            "device_trigger": {"enabled": True},
        },
    ))
    mounter = _FakeMounter(present=True)
    # /dev/sdz9 不在场：按设备标识区分
    mounter.is_device_present = lambda device: device != "/dev/sdz9"
    state, runtime = _make_state(source_repo, mounter)
    state.start()
    try:
        assert state.is_tracked(tracked_id) is True
        assert state.is_tracked(absent_id) is False
        plan = runtime.plans[-1]
        assert set(plan["added"]) == {tracked_id}
    finally:
        state.shutdown()


# --------------------------------------------------------------------------- #
# CLI：--device / --mount-point / --device-trigger
# --------------------------------------------------------------------------- #

class _CliFakeStateService:
    """命令层用不到 state，真被调到就是测试写错了。"""

    def mount_source(self, source_id: int) -> None:      # pragma: no cover
        raise AssertionError("not expected")

    def refresh_source(self, source_id: int) -> None:     # pragma: no cover
        raise AssertionError("not expected")


class _CliFakeRuntime:
    """命令层用不到运行控制，真被调到就是测试写错了。"""

    def status(self, source_id=None):                     # pragma: no cover
        return []

    def force_scan(self, source):                         # pragma: no cover
        return None

    def stop_scan(self, source_id: int) -> bool:          # pragma: no cover
        return False


class _CliFakeTrashService:
    """命令层用不到回收站，真被调到就是测试写错了。"""

    def purge_source_now(self, source_id: int):           # pragma: no cover
        raise AssertionError("not expected")


def _source_cli(source_repo):
    """把 ``source.*`` 命令装进一个最小容器，返回 (registry, container)。"""
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.commands import source as source_commands
    from albuswall.core import Container
    from albuswall.service.source.command.service import SourceService

    container = Container()
    container.set("source_service", SourceService(source_repo))
    container.set("source_state_service", _CliFakeStateService())
    container.set("source_runtime", _CliFakeRuntime())
    container.set("source_trash_service", _CliFakeTrashService())

    registry = CommandRegistry()
    source_commands.setup(registry, container)
    return registry, container


def test_cli_creates_a_device_source_with_a_device_trigger(source_repo):
    registry, _container = _source_cli(source_repo)
    create = registry.get("source.create")
    assert create is not None

    result = create.func(
        title="DATA",
        source_path="/media/data/album/library",
        device="UUID=4329425C354C6A25",
        mount_point="/media/data",
        fs_type="ntfs",
        auto_mount=True,
        device_trigger=True,
    )
    assert set(result) == {"id"}

    source = source_repo.get_sync_candidate(result["id"])
    assert source.device == "UUID=4329425C354C6A25"
    assert source.trigger_config["update_mode"] == "device_trigger"
    assert source.trigger_config["device_trigger"]["enabled"] is True


def test_cli_update_can_disable_the_device_trigger(source_repo):
    registry, _container = _source_cli(source_repo)
    created = registry.get("source.create").func(
        title="DATA",
        source_path="/media/data/album/library",
        device="/dev/sda1",
        mount_point="/media/data",
        auto_mount=True,
        device_trigger=True,
    )
    source_id = created["id"]

    registry.get("source.update").func(
        source_id=source_id, device_trigger=False,
    )
    config = source_repo.get_sync_candidate(source_id).trigger_config
    # 两个开关都关掉 → 存储形态退化成"仅手动"（没有 device_trigger 子树）
    assert config["update_mode"] == "manual"


def test_cli_rejects_auto_mount_without_a_device(source_repo):
    from albuswall.service.source.errors import SourceDeviceInvalid

    registry, _container = _source_cli(source_repo)
    with pytest.raises(SourceDeviceInvalid) as excinfo:
        registry.get("source.create").func(
            title="oops",
            source_path="/tmp/library",
            auto_mount=True,
        )
    assert excinfo.value.reason == "device_required"


def test_cli_lists_devices_without_touching_the_database(source_repo):
    registry, _container = _source_cli(source_repo)
    rows = registry.get("source.devices").func()
    assert isinstance(rows, list)
    for row in rows:
        assert "identifier" in row
        assert is_valid_device(str(row["identifier"]))
