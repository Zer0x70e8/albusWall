#
"""schema 迁移（更新脚本）的发现与加载。

约定
----
* 一个迁移脚本就是本目录下的一个 ``.py`` 文件，**文件名就是它覆盖的版本区间**：
  ``v{from}_to_v{to}.py``（可带一个 ``_描述`` 后缀，如
  ``v1_to_v2_add_thumb_columns.py``）。``from`` / ``to`` 都是 schema 版本号
  （见 :data:`albuswall.infrastructure.database.connector.SCHEMA_VERSION`），
  要求 ``to > from``，并且**同一个 ``from`` 只能有一个脚本**（分叉 = 不知道该
  走哪条）。
* 每个脚本必须暴露 ``upgrade(conn) -> None``：接收当前连接，把库从 ``from``
  的形态改造成 ``to`` 的形态。
* 脚本**不要**自己 ``BEGIN`` / ``COMMIT`` / ``conn.commit()``：事务边界由
  :class:`~albuswall.infrastructure.database.connector.Connector` 托管
  （每一步一个事务，失败整步回滚）。迁移期间外键是关掉的（SQLite 重建表必须
  如此：``DROP TABLE`` 会连带触发别的表的外键动作），约束正确性由每一步结束前
  的 ``PRAGMA foreign_key_check`` 兜底。
* 一次结构变更要动三处，缺一不可：
    1. 建表脚本 ``resources/sql/*.sql`` 改成**当前形态**（新建库永远按它建）；
    2. ``SCHEMA_VERSION`` +1（主库）或 ``CACHE_SCHEMA_VERSION`` +1（缓存库）；
    3. 放一个 ``v{旧}_to_v{新}.py`` 把旧库搬上来（**只有主库需要**，缓存库是
       派生数据，版本对不上就整份删掉重建，不写脚本）。

``__init__.py`` 自己不是脚本；``_`` 开头的文件（私有工具 / 公共 helper）会被
跳过；目录里其它对不上号的文件（README、``.sql`` 草稿）同样跳过。
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Optional, Union

__all__ = [
    "MIGRATION_DIR",
    "Migration",
    "MigrationError",
    "MigrationPathError",
    "discover",
    "load",
    "plan",
]

#: 迁移脚本所在目录（本包自己）。
MIGRATION_DIR = Path(__file__).resolve().parent

#: 文件名模式：``v{from}_to_v{to}`` + 可选的 ``_描述`` 后缀。
_FILE_PATTERN = re.compile(
    r"^v(?P<from_version>\d+)_to_v(?P<to_version>\d+)(?:_[0-9A-Za-z_]+)?$"
)

Directory = Union["Path", str, None]


class MigrationError(RuntimeError):
    """迁移脚本加载 / 执行失败（该步已回滚，库停在它之前的版本）。"""


class MigrationPathError(RuntimeError):
    """旧库没有可用的迁移路径：缺脚本、区间越界，或这个库不允许迁移。"""


@dataclass(frozen=True)
class Migration:
    """一个迁移脚本：把 schema 从 ``from_version`` 带到 ``to_version``。"""

    from_version: int
    to_version: int
    path: Path

    @property
    def script(self) -> str:
        """脚本文件名 —— 日志和 ``schema_migrations`` 历史表都用它指认这一步。"""
        return self.path.name


def discover(directory: Directory = None) -> tuple[Migration, ...]:
    """扫描目录，返回按 ``from_version`` 排序的迁移脚本。

    只认 ``v{from}_to_v{to}[_描述].py``；``_`` 开头的文件和对不上号的文件跳过。
    版本区间非法（``to <= from``）或同一个 ``from`` 出现两个脚本，都直接
    ``ValueError`` —— 宁可启动时炸，也不要等到某台机器上才发现走错了脚本。
    """
    base = Path(directory) if directory is not None else MIGRATION_DIR
    found: dict[int, Migration] = {}
    for path in sorted(base.glob("*.py")):
        if path.name.startswith("_"):
            continue
        match = _FILE_PATTERN.match(path.stem)
        if match is None:
            continue
        from_version = int(match["from_version"])
        to_version = int(match["to_version"])
        if to_version <= from_version:
            raise ValueError(
                f"迁移脚本 {path.name} 的版本区间非法：to 必须大于 from"
            )
        conflict = found.get(from_version)
        if conflict is not None:
            raise ValueError(
                f"迁移脚本冲突：{conflict.script} 与 {path.name} 都从 "
                f"v{from_version} 出发，无法决定该用哪一个"
            )
        found[from_version] = Migration(from_version, to_version, path)
    return tuple(found[version] for version in sorted(found))


def plan(
        current_version: int,
        target_version: int,
        directory: Directory = None,
) -> tuple[Migration, ...]:
    """从 ``current_version`` 走到 ``target_version`` 要依次跑的脚本。

    每一步都从"当前所在版本"重新出发（``v{cur}_to_v{next}``），不跳版本、
    不猜缺口。走不到目标就是 :class:`MigrationPathError`；已经比目标新也是
    —— 迁移只向上走，降级不在契约里。
    """
    if current_version > target_version:
        raise MigrationPathError(
            f"schema 版本 v{current_version} 高于本程序需要的 v{target_version}："
            f"迁移只能向上走，不提供降级"
        )
    if current_version == target_version:
        return ()

    available = discover(directory)
    steps: list[Migration] = []
    cursor = current_version
    while cursor < target_version:
        step = next((m for m in available if m.from_version == cursor), None)
        if step is None:
            known = "、".join(m.script for m in available) or "（目录里一个脚本都没有）"
            raise MigrationPathError(
                f"缺少从 schema v{cursor} 出发的迁移脚本（目标 v{target_version}）。"
                f"已发现的脚本：{known}。请补齐脚本，或删除该库文件重建"
            )
        if step.to_version > target_version:
            raise MigrationPathError(
                f"迁移脚本 {step.script} 会把 v{cursor} 直接带到 "
                f"v{step.to_version}，越过了本程序需要的 v{target_version}"
            )
        steps.append(step)
        cursor = step.to_version
    return tuple(steps)


def load(migration: Migration) -> Callable[[Any], None]:
    """按文件路径加载脚本，返回它的 ``upgrade(conn)`` 函数。

    按路径加载而不是 ``import albuswall...``：这样临时目录里的脚本（测试、外部
    工具）一样能用。模块名由文件名派生且带前缀，不会和真实包模块撞名；每次
    加载都是一个新模块对象，脚本的模块级状态不会跨次复用。
    """
    module_name = f"albuswall_migration_{migration.path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, migration.path)
    if spec is None or spec.loader is None:  # pragma: no cover - 路径是刚扫出来的
        raise MigrationError(f"无法加载迁移脚本 {migration.script}")
    module: ModuleType = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as err:
        raise MigrationError(
            f"迁移脚本 {migration.script} 加载失败：{err}"
        ) from err
    upgrade: Optional[Any] = getattr(module, "upgrade", None)
    if not callable(upgrade):
        raise MigrationError(
            f"迁移脚本 {migration.script} 缺少 upgrade(conn) 函数"
        )
    return upgrade
