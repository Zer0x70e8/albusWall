#
""""""

from typing import TYPE_CHECKING, Any, Callable, TypedDict

from albuswall.utils.registry import build_getters, register_all

from .album import AlbumRepository
from .asset import AssetRepository
from .candidate import CandidateRepository
from .dedupe import DedupeRepository
from .group import GroupRepository
from .import_ import ImportRepository
from .source import IngestSourceRepository
from .tag import TagRepository
from .thumbnail import ThumbnailRepository
from .trash import TrashRepository, TrashStateRepository
from .view import ViewRepository

if TYPE_CHECKING:
    from albuswall.core import Container


class Repositories(TypedDict):
    album_repo: AlbumRepository
    ingest_source_repo: IngestSourceRepository
    import_repo: ImportRepository
    candidate_repo: CandidateRepository
    thumbnail_repo: ThumbnailRepository
    view_repo: ViewRepository
    asset_repo: AssetRepository
    trash_repo: TrashRepository
    trash_state_repo: TrashStateRepository
    tag_repo: TagRepository
    dedupe_repo: DedupeRepository
    group_repo: GroupRepository


# 只有「需要特殊参数」的仓库才写进来，其余走默认工厂（``db``）。
#
# ``candidate_repo`` 是唯一一个不接主库的仓储：它的表（导入候选缓存）住在
# 缓存库 ``cache_db`` 里，所以显式绑缓存连接器。两个库不共连接、不共 schema，
# 只是同一个进程里的两个 SQLite 文件。
_ARG_MAP: dict[str, Callable[[Any, "Container"], Any]] = {
    "candidate_repo": lambda t, c: t(c.get("cache_db")),
}


def registry_repository(container: "Container"):
    register_all(
        build_getters(container, Repositories.__annotations__, arg_map=_ARG_MAP),
        container.reg,
    )
