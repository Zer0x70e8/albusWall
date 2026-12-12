#
"""入库后的动作出口：相簿与标签（**相簿视图抽象**在 :class:`AlbumDirectory`）。

为什么单独一层
--------------
导入链路的写入顺序是死的：``assets`` 行先存在，``album_assets`` /
``asset_tags`` 才有可指的主键。所以"入库后处理"不能写在改写链里（那时资产
还没有 id），只能由服务层在 ``insert_asset`` 成功之后执行。本模块定义那个
执行面：

* :class:`AlbumRef` —— 相簿的**最小视图**（``uuid`` + 标题）。规则、配置、
  UI 想表达"加入哪个相簿"时不必知道 `albums` 表长什么样；
* :class:`AlbumDirectory` —— **相簿视图抽象**：按标题 ``find`` / ``create`` /
  ``ensure``。为什么按标题而不是 uuid：源的 JSON 配置里写不出 uuid（也没人
  会为了写规则先去查库），而且"标题不存在就建"才是配置语义；
* :class:`AssetActions` —— 动作出口协议（ensure 相簿 / 加成员 / 打标签），
  导入服务只认这三个方法；
* :class:`RepositoryAssetActions` / :class:`RepositoryAlbumDirectory` ——
  默认实现，全部走仓储（**不**往服务层穿：导入跑在 worker 线程上，写服务的
  信号是主线程的事）。

容错
----
动作失败不改变"资产已经入库"这个事实：调用方（``ImportService``）逐条
``try/except`` + 记日志。本模块的实现也坚持"能不抛就不抛"—— 找不到相簿 /
标签建不出来时返回 ``None`` / 忽略，让上层记一条 warning 就收手。

幂等
----
三个写口都天然幂等：``albums.create`` 只在 ``find`` 未命中时调用；
``add_many_to_album`` / ``add_tags_to_asset`` 内部是 ``INSERT OR IGNORE``。
重复导入同一条路径时不会产生重复成员行。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, Protocol, Sequence
from uuid import UUID

from albuswall.dto.album.command import AlbumCreate
from albuswall.dto.tag.command import TagCreate
from albuswall.log import Logger, getLogger

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免 import 仓储模块
    from albuswall.repositories.album import AlbumRepository
    from albuswall.repositories.asset import AssetRepository
    from albuswall.repositories.tag import TagRepository
    from albuswall.repositories.view import ViewRepository

__all__ = [
    "AlbumDirectory",
    "AlbumRef",
    "AssetActions",
    "RepositoryAlbumDirectory",
    "RepositoryAssetActions",
]

_logger: Logger = getLogger(__name__)


# ===========================================================================
# 相簿视图抽象
# ===========================================================================
@dataclass(frozen=True, slots=True)
class AlbumRef:
    """相簿的最小视图：只有"我叫什么、我是谁"。

    配置 / 规则只需要标题；动作执行只需要 uuid。两者都在这里，调用方不必
    认识 ``albums`` 表的其余列。
    """

    uuid: UUID
    title: str

    def __str__(self) -> str:
        return f"{self.title} ({self.uuid})"


class AlbumDirectory(Protocol):
    """相簿视图抽象：按**标题**解析 / 创建相簿。"""

    def find(self, title: str) -> Optional[AlbumRef]:
        """按标题查可见相簿；不存在返回 ``None``。"""
        ...

    def create(self, title: str, description: str = "") -> Optional[AlbumRef]:
        """建一个相簿；失败返回 ``None``（由调用方记日志）。"""
        ...

    def ensure(self, title: str) -> Optional[AlbumRef]:
        """有就返回，没有就建。"""
        ...


class RepositoryAlbumDirectory:
    """``AlbumDirectory`` 的默认实现。

    读走 ``ViewRepository``（"看得见的相簿"口径与 UI 一致），
    写走 ``AlbumRepository``（建相簿）。
    """

    def __init__(
            self,
            albums: "AlbumRepository",
            view: "ViewRepository",
    ) -> None:
        self._albums = albums
        self._view = view

    def find(self, title: str) -> Optional[AlbumRef]:
        normalized = (title or "").strip()
        if not normalized:
            return None
        album = self._view.find_album_by_title(normalized)
        if album is None:
            return None
        return AlbumRef(uuid=album.uuid, title=album.title)

    def create(self, title: str, description: str = "") -> Optional[AlbumRef]:
        normalized = (title or "").strip()
        if not normalized:
            return None
        try:
            album_uuid = self._albums.create(
                AlbumCreate(title=normalized, description=description),
            )
        except Exception:  # noqa: BLE001 —— 建不出来只是一条 warning
            _logger.exception(
                "Failed to create album %r for the import rules", normalized,
            )
            return None
        return AlbumRef(uuid=album_uuid, title=normalized)

    def ensure(self, title: str) -> Optional[AlbumRef]:
        return self.find(title) or self.create(title)

    def __repr__(self) -> str:
        return f"RepositoryAlbumDirectory(albums={type(self._albums).__name__})"


# ===========================================================================
# 动作出口
# ===========================================================================
class AssetActions(Protocol):
    """入库后的动作出口（导入服务只认这三个方法）。"""

    def ensure_album(self, title: str) -> Optional[AlbumRef]:
        """按标题解析相簿（不存在就建）。"""
        ...

    def add_to_album(self, album: AlbumRef, asset_uuid: UUID) -> bool:
        """把资产加入相簿；返回是否真的新增了成员关系。"""
        ...

    def add_tags(self, asset_uuid: UUID, tag_paths: Sequence[str]) -> int:
        """按路径给资产打标签（路径不存在就建）；返回新增绑定数。"""
        ...


class RepositoryAssetActions:
    """``AssetActions`` 的默认实现：资产仓储写成员 / 绑定，标签仓储建路径。"""

    def __init__(
            self,
            assets: "AssetRepository",
            tags: "TagRepository",
            albums: "AlbumDirectory",
    ) -> None:
        self._assets = assets
        self._tags = tags
        self._albums = albums

    # ------------------------------------------------------------------ 相簿
    def ensure_album(self, title: str) -> Optional[AlbumRef]:
        return self._albums.ensure(title)

    def add_to_album(self, album: AlbumRef, asset_uuid: UUID) -> bool:
        added = self._assets.add_many_to_album(album.uuid, [asset_uuid])
        return bool(added)

    # ------------------------------------------------------------------ 标签
    def add_tags(self, asset_uuid: UUID, tag_paths: Sequence[str]) -> int:
        tag_uuids: list[UUID] = []
        for path in tag_paths:
            tag_uuid = self._ensure_tag_path(path)
            if tag_uuid is not None:
                tag_uuids.append(tag_uuid)
        if not tag_uuids:
            return 0
        return self._assets.add_tags_to_asset(asset_uuid, tag_uuids)

    def _ensure_tag_path(self, path: str) -> Optional[UUID]:
        """``parent/child`` → 最深标签 uuid（每段"同层同名复用，否则新建"）。

        实现与 ``TagService.ensure_path`` 同语义，但**不**走服务层：导入在
        worker 线程上，服务层的写信号属于主线程的事，这里只写表。
        """
        parts = [
            part.strip()
            for part in str(path or "").replace("\\", "/").split("/")
            if part.strip()
        ]
        if not parts:
            return None

        parent: Optional[UUID] = None
        for part in parts:
            existing = self._tags.find_by_name(parent, part)
            if existing is not None:
                parent = existing
                continue
            created = self._tags.create(TagCreate(
                name=part, display_name=part, parent_uuid=parent,
            ))
            if created is None:
                # 并发下别人抢先建了同名标签：再查一次，仍没有就放弃这条路径。
                created = self._tags.find_by_name(parent, part)
            if created is None:
                _logger.warning(
                    "Failed to ensure tag %r while importing; path dropped",
                    path,
                )
                return None
            parent = created
        return parent

    def __repr__(self) -> str:
        return (
            "RepositoryAssetActions("
            f"assets={type(self._assets).__name__}, "
            f"tags={type(self._tags).__name__}, "
            f"albums={type(self._albums).__name__})"
        )
