#
"""``AlbumService`` —— 相簿本身的生命周期（``albums`` 的唯一写入口）。

职责范围
--------
* 建 / 改名 / 改描述 / 设封面 / 排序 / 软删 / 恢复；
* **不管** `album_assets` 的成员增删 —— 那是资产写用例的主语
  （``AssetOpsService.add_to_album`` / ``remove_from_album`` /
  ``move_between_albums``）。

读走 ``ViewService``（同一套可见性口径），写走这里。因此"列表里看得到"和
"能改名"永远一致：两者都基于 ``albums.is_deleted = 0``。

与 ``AssetOpsService`` 共享的守卫
---------------------------------
"不能改系统相册 / 回收站相册"这条，本服务**复用** ``AssetOpsService`` 的实现
语义，但**不**注入它（那会造出一条"相簿写依赖资产写"的怪边）。这里只依赖
``ViewRepository`` 的两个判定函数，与 ``AssetOpsService.ensure_mutable_album``
逐字同源 —— 名字相同、顺序相同（先回收站、再系统、最后存在性），因为
虚拟相册不落表，顺序反了会把 Trash 误判成"不存在"。

线程语义
--------
纯 DB 写，无后台行为、不切线程。UI 写路径直接调用即可；命令层需要
跨线程安全时由 ``MainLoopService`` 在调用侧决定（相簿写不碰任何属主线程状态）。

信号
----
写库生效后发一个信号（契约 ``cb(sender: AlbumService, *, album_uuid: str,
kind: str)``），``kind`` 取 ``created`` / ``updated`` / ``deleted`` /
``restored`` / ``reordered``：

* 只带 uuid 与「发生了什么」，不带快照 —— 订阅方（UI presenter）自己从
  ``ViewService`` 读最新值，避免信号里传一份可能已经过期的副本；
* 因此**命令层 / IPC 里的写**也能被界面看到：界面不是"自己改了自己刷新"，
  而是"服务说变了就刷新"，本地写与远程写走同一条同步路径；
* ``Signal`` 同步派发、发射方总是在调用它的线程 —— 目前只有主线程的写路径
  会发射（UI / 主循环里的 IPC 命令），订阅方仍按跨线程处理（``queued``）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from albuswall.dto.album.command import AlbumCreate, AlbumReorder, AlbumUpdate
from albuswall.dto.album.query import Album
from albuswall.dto.sentinel import UNSET
from albuswall.dto.utils import UUIDLike, to_uuid
from albuswall.log import getLogger
from albuswall.service.errors import AlbumNotFound, NotAMutableAlbum
from albuswall.service.shared import (
    Described,
    emit_quietly,
    ensure_mutable_album,
)
from albuswall.utils.signals import SignalDescriptor

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.album import AlbumRepository
    from albuswall.repositories.view import ViewRepository

__all__ = ["AlbumService"]


logger = getLogger(__name__)


class AlbumService(Described):
    """相簿写用例（被动服务）。

    本服务不认识 Qt：变更事实通过 :attr:`album_changed` 广播出去，
    界面（presenter）自己决定怎么刷新。
    """

    #: 相簿变更（类属性 → 必须用 ``SignalDescriptor``，lazy 且实例间共享）。
    #: 契约：``cb(sender: AlbumService, *, album_uuid: str, kind: str)``
    album_changed = SignalDescriptor("album_changed")

    def __init__(
            self,
            album_repo: "AlbumRepository",
            view_repo: "ViewRepository",
    ) -> None:
        self._albums = album_repo
        self._view = view_repo

    # ------------------------------------------------------------------ #
    # 日志
    # ------------------------------------------------------------------ #
    def _describe_fields(self, *, verbose: bool):
        if verbose:
            yield f"album={type(self._albums).__name__}"
            yield f"view={type(self._view).__name__}"

    # ------------------------------------------------------------------ #
    # 信号
    # ------------------------------------------------------------------ #
    def _emit(self, album_uuid: object, kind: str) -> None:
        """广播 :attr:`album_changed`（契约 ``cb(sender, *, album_uuid, kind)``）。

        订阅方异常不该打断写路径；兜底见 :func:`service.shared.emit_quietly`。

        每个写动词在这里留一条 INFO（本服务此前没有任何日志）：相册被谁
        改名 / 删除 / 换封面，事后能查。
        """
        logger.info("album %s: uuid=%s", kind, album_uuid)
        emit_quietly(
            self.album_changed, self,
            album_uuid=str(album_uuid or ""), kind=kind,
        )

    # ------------------------------------------------------------------ #
    # 守卫
    # ------------------------------------------------------------------ #
    def ensure_mutable_album(self, album_uuid: UUIDLike) -> None:
        """确保相簿存在且不是系统 / 回收站相册。

        实现与 ``AssetOpsService`` **共用** ``service.shared`` 的那一份
        （顺序：先回收站、再系统相册、最后存在性）。

        Raises:
            NotAMutableAlbum: 回收站相册（``reason="trash"``）/ 系统相册
                （``reason="system"``）。
            AlbumNotFound: 不存在或已软删。
        """
        ensure_mutable_album(self._view, album_uuid)

    # ------------------------------------------------------------------ #
    # 写
    # ------------------------------------------------------------------ #
    def create(self, album: AlbumCreate) -> Album:
        """建相簿，返回读模型（调用方通常要立刻显示它）。

        ``cover_uuid`` 指向的资产不可见时，封面留空而不是报错 —— 建相簿不该
        因为"顺手指定的封面已经不在"而失败。
        """
        new_uuid = self._albums.create(album)
        created = self._view.get_album(new_uuid)
        if created is None:  # pragma: no cover - 刚建的行必然可见
            raise AlbumNotFound(new_uuid)
        self._emit(created.uuid, "created")
        return created

    def update(self, album_uuid: UUIDLike, patch: AlbumUpdate) -> bool:
        """PATCH 相簿；返回是否真的写了库（空 patch / 无变化 → False）。

        守卫与 ``delete`` **不同**：内置虚拟相册（All / Trash / …）从 schema v2
        起是 ``albums`` 的种子行，用户可以给它**改名 / 调排序 / 设封面**
        （"不做限制"），所以这里只拒绝一件事 —— **动它的 ``album_type``**
        （那是焊死的语义位，2..6，改了就不是原来的视图了）。

        普通相册照旧走 :func:`~albuswall.service.shared.ensure_mutable_album`
        （先回收站 → 再系统 → 最后存在性）。

        Raises:
            AlbumNotFound / NotAMutableAlbum: 守卫失败。
            ValueError: ``album_type`` 不在用户可选的集合里（DTO 层）。
        """
        uuid = to_uuid(album_uuid)
        builtin = (
            self._view.is_trash_album(uuid) or self._view.is_system_album(uuid)
        )
        if builtin:
            if patch.album_type is not UNSET:
                raise NotAMutableAlbum(uuid, reason="system")
        else:
            ensure_mutable_album(self._view, uuid)
        written = self._albums.update(album_uuid, patch)
        if written:
            self._emit(album_uuid, "updated")
        return written

    def rename(self, album_uuid: UUIDLike, new_title: str) -> bool:
        """改标题（空标题由 ``AlbumUpdate.derived_title`` 抛 ``ValueError``）。"""
        return self.update(album_uuid, AlbumUpdate(title=new_title))

    def set_cover(
            self, album_uuid: UUIDLike, cover_uuid: Optional[UUIDLike],
    ) -> bool:
        """设封面；``None`` = 清空。"""
        return self.update(
            album_uuid, AlbumUpdate(cover_uuid=cover_uuid),
        )

    def reorder(self, order: AlbumReorder) -> int:
        """按给定顺序重排相簿（一个事务内写完），返回更新的行数。

        不存在的 uuid 被跳过（UI 拿过期列表重排很常见）。
        """
        updated = self._albums.reorder(order.album_uuids)
        if updated:
            # 重排是一批相簿一起动：没有单一 subject，``album_uuid`` 留空串，
            # 订阅方按 kind 刷新整张列表即可。
            self._emit("", "reordered")
        return updated

    def delete(self, album_uuid: UUIDLike, *, cascade: bool = False) -> bool:
        """软删相簿（成员行默认保留，恢复时原样回来）。

        Raises:
            AlbumNotFound / NotAMutableAlbum: 守卫失败。
        """
        self.ensure_mutable_album(album_uuid)
        deleted = self._albums.soft_delete(album_uuid, cascade=cascade)
        if deleted:
            self._emit(album_uuid, "deleted")
        return deleted

    def restore(self, album_uuid: UUIDLike) -> bool:
        """撤销软删。

        与 ``delete`` 不同，这里**不**做可写性守卫：被软删的相簿已经不满足
        ``album_exists``，"恢复"本来就是对不可见对象的操作。只拒绝虚拟相册
        （它们没有行可恢复）。
        """
        uuid = to_uuid(album_uuid)
        if self._view.is_trash_album(uuid) or self._view.is_system_album(uuid):
            raise NotAMutableAlbum(uuid, reason="system")
        restored = self._albums.restore(uuid)
        if restored:
            self._emit(uuid, "restored")
        return restored

    # ------------------------------------------------------------------ #
    # 读（少量确认用；完整读走 ViewService）
    # ------------------------------------------------------------------ #
    def get(self, album_uuid: UUIDLike) -> Album:
        """取相簿 DTO（不可见 / 不存在 → ``AlbumNotFound``）。

        只是为了"写完立刻回读"方便；列表 / 详情请走 ``ViewService``。
        """
        album = self._view.get_album(album_uuid)
        if album is None:
            raise AlbumNotFound(to_uuid(album_uuid))
        return album

    def exists(
            self, album_uuid: UUIDLike, *, include_deleted: bool = False,
    ) -> bool:
        return self._albums.exists(
            album_uuid, include_deleted=include_deleted,
        )

    def count_members(self, album_uuid: UUIDLike) -> int:
        """成员数（不过滤资产可见性）。"""
        return self._albums.count_members(album_uuid)
