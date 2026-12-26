#
"""导入源页 presenter：卡片列表 + 详情表单 + 右键菜单。

职责
====

* 持有卡片模型（``SourceCardModel``）并按 uuid 对齐刷新；
* 把视图意图翻译成 ``SourceService`` 写入（新建 / PATCH / 启用禁用 / 删除）；
* 表单 ⇄ DTO 的桥在 :mod:`.source_form`（视图不认 DTO，DTO 不认 Qt）；
* **订阅服务的信号**：``SourceService.source_created`` / ``source_changed`` /
  ``source_deleted``、``SourceTrashService.sources_changed``、
  ``SourceRuntime.scan_finished`` 全部经
  :class:`~albuswall.ui.utils.signal_adapter.SignalAdapter` 排队回主线程，
  槽里才碰 UI。

为什么必须订阅服务信号（而不是"自己写完自己刷新"）
==================================================

旧实现的刷新触发点只有本 presenter 自己的写方法：界面里改一个源 → 自己
``reload()``；但**命令层 / IPC 改源**（``albuswall source.add`` 等）走的是同一
个 ``SourceService``，它发完 ``source_created`` 就结束了 —— 界面侧没人听，
于是"用命令行加了个源，窗口里看不到"。现在刷新由**服务的事实**驱动：

.. code-block:: text

    SourceService.create ──emit(source_created)──→ 本 presenter（queued）→ reload()
    SourceTrashService.delete_source ──emit(sources_changed)──→ 同上

本地写与远程写因此走同一条同步路径；presenter 自己的写方法仍然可以顺手
``reload()``（草稿 / 打开新行这类**交互流程**需要立刻生效），重复一次
``reload()`` 只是多一次廉价查询。

选中态不变量（本次修的"添加失败"）
==================================

::

    左侧列表非空  ⇒  一定有一项被选中
    右侧表单打开  ⇒  一定有当前源（_current_id 不是 None）

旧实现允许"右侧开着、左边什么都没选"这个状态存在（关详情 / 当前源被删 /
草稿被丢弃都会落进去），而「应用」在这个状态下是**静默 return** —— 用户点了
应用，什么都没发生，看起来像"添加失败"。

三条路径现在都收敛到 :meth:`_drop_selection`：**收起右侧表单**，再让左侧光标
落到"原行号"上（下一项顶上来；越界则退到末行 —— 与 vim 删掉一行后光标停在
相邻行的语义一致）。只补选、不打开表单：收起表单是"暂时不看细节"，不是
"这条源不存在"。

数据身份
========

卡片行号 ⇄ 源 id 的映射由 ``SourceCardModel.uuid`` 保存（``str(id)``）：
本 presenter 只维护一份 ``row → id`` 的旁路表用于菜单操作，视图侧永远
按行号说话。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from PySide6.QtCore import QModelIndex, QPoint, Signal
from PySide6.QtWidgets import QMenu

from albuswall.dto.source.command import form_from_source
from albuswall.dto.source.query import MANUAL_SOURCE_ID
from albuswall.log import getLogger
from albuswall.ui.model import SourceCardModel

from .base import Presenter, register_presenter
from .source_form import (
    apply_form,
    close_form,
    form_to_create,
    form_to_update,
    install_device_candidates,
    install_import_rules_editor,
    install_rule_candidates,
    read_form,
)

if TYPE_CHECKING:
    from albuswall.core.container import Container
    from albuswall.ui.window.source.core import IngestSource as IngestSourceView
    from albuswall.ui.window.window import Window

    from .main import MainPresenter

__all__ = ["SourcePresenter"]

# ``albuswall.log.getLogger``：带上带类型的 ``trace()``，不依赖
# 「别人先补过丁」这种 import 顺序。
logger = getLogger(__package__)

#: 新建草稿行的哨兵 id（不落库；提交后才变成真实 id）。
DRAFT_SOURCE_ID: Final[int] = -1


class SourcePresenter(Presenter):
    """导入源页 presenter。"""

    name = "source"

    #: 源列表发生变化（本地写成功 / 服务广播）。
    sources_changed = Signal()
    #: 面向用户的错误（窗口 toast）。
    error = Signal(str)
    #: 面向用户的提示（窗口 toast）：扫描结果这类"发生了什么"的事实。
    notice = Signal(str)

    def __init__(
            self,
            container: Container,
            *,
            window: Window,
            parent: MainPresenter | None = None,
    ) -> None:
        super().__init__(container, parent=parent)
        self._window = window
        self._view: IngestSourceView = window.source
        self._source_service = self.service("source_service")
        self._trash_service = self.service("source_trash_service")

        self._model = SourceCardModel(parent=self)
        self._row_ids: list[int] = []
        self._current_id: int | None = None
        self._draft_dto: Any | None = None
        #: 当前选中项最后一次所在的**行号**。模型重建（``set_entries`` 会
        #: reset）后 Qt 会丢掉光标，这个行号是"相邻项补选"的唯一依据。
        self._current_row: int = 0
        #: 用户刚写过的那条源：只把**它的**扫描结果说给用户听。
        #: 定时源的周期扫描、开机对账的首轮扫描都不打扰（见
        #: :meth:`_on_scan_finished`）。
        self._scan_watch: int | None = None

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        view = self._view
        view.set_model(self._model)
        view.card_clicked.connect(self._on_card_clicked)
        view.context_menu_requested.connect(self._on_context_menu_requested)
        view.add_button.clicked.connect(self._on_add_requested)
        view.apply_button.clicked.connect(self._on_apply_requested)
        view.detail_closed.connect(self._on_detail_closed)

        # 设备候选：视图只发意图，探测在本层（``infrastructure.mount``）。
        install_device_candidates(view.detail_widget)
        # 导入规则：列表行文字的格式化器 + 下拉候选（相簿 / 标签来自库里）。
        install_import_rules_editor(view.detail_widget)
        self._refresh_rule_candidates()

        self._bind_backend()
        self.reload()

    def _refresh_rule_candidates(self) -> None:
        """把相簿标题 / 标签路径灌进规则表单的下拉（打开详情 / 保存后各一次）。

        只在用户看得见表单的时机刷，不订阅相簿 / 标签信号：这两个域的变更由
        album / tag presenter 自己广播，本页不需要为了几行下拉框常驻订阅。
        """
        install_rule_candidates(
            self._view.detail_widget,
            view_service=self.service("view_service"),
            tag_service=self.service("tag_service"),
        )

    def retranslate(self) -> None:
        """语言切换：卡片标题里的默认兜底文案要重新取译文。"""
        self.reload()

    # ------------------------------------------------------------------ #
    # 后端信号（服务 → 主线程）
    # ------------------------------------------------------------------ #
    def _bind_backend(self) -> None:
        """订阅服务的变更信号（缺服务 / 缺信号时静默降级）。

        三组来源，覆盖"源配置变了"的全部事实来源：

        * ``SourceService`` 的 ``source_created`` / ``source_changed`` /
          ``source_deleted`` —— 所有写入口（界面 / 命令层 / IPC）都经过它；
        * ``SourceTrashService.sources_changed`` —— 回收站路径的软删 / 恢复 /
          异步 purge（``purged`` 在 reconciler 工作线程上发射，必须排队）；
        * ``SourceRuntime.scan_finished`` —— 扫描结算（工作线程），目前只记
          日志；卡片列表不随扫描结果变化。

        ``queued=True`` 一律打开：这些信号可能在工作线程发射，而槽里会碰
        视图模型。
        """
        source_service = self._source_service
        for signal_name in ("source_created", "source_changed", "source_deleted"):
            self.subscribe(
                source_service, signal_name, self._on_backend_changed,
                queued=True)
        self.subscribe(
            self._trash_service, "sources_changed", self._on_backend_changed,
            queued=True)
        self.subscribe(
            self.service("source_runtime"), "scan_finished",
            self._on_scan_finished, queued=True)

    def _on_backend_changed(self, **kwargs: Any) -> None:
        """服务说源变了（主线程排队执行）：重拉列表。

        * ``source_*`` 带 ``source_id``；
        * ``sources_changed`` 带 ``source_id`` + ``kind``（``soft_delete`` /
          ``restore`` / ``purged``）。

        不区分具体哪一条：卡片列表很小，一次全量重拉比按行打补丁更不容易
        出现"界面与库不一致"。
        """
        logger.debug(
            "source presenter: backend change %s -> reload",
            {k: v for k, v in kwargs.items() if k != "sender"})
        self.reload()
        self.sources_changed.emit()

    def _on_scan_finished(self, **kwargs: Any) -> None:
        """扫描结算（工作线程 → 主线程）：把**用户刚动过的那条源**说清楚。

        为什么要冒泡到 toast："加了个源，网格里什么都没出现"有两种完全不同的
        原因，而界面此前**都不说话** ——

        * 源扫到了文件、导入成功了 → 网格自己会长出新格子（这里不打扰，
          新资产由 ``ImportService.assets_imported`` 驱动）；
        * 源一个文件都没匹配到（路径 / 文件类型填错、目录是空的）或扫描失败
          → 界面上就是"什么都没变"，看起来和"界面没刷新"一模一样。

        后者必须有一句话说清楚。**只对本次交互写过的源**弹提示（见
        :attr:`_scan_watch`）：定时源的周期扫描、开机对账的首轮扫描都只记
        debug，不制造噪音。
        """
        event = kwargs.get("event")
        source_id = getattr(event, "source_id", None)
        scanned = int(getattr(event, "scanned_file_count", 0) or 0)
        new_files = int(getattr(event, "new_file_count", 0) or 0)
        inserted = int(getattr(event, "inserted_count", 0) or 0)
        error = getattr(event, "error", None)
        skipped = bool(getattr(event, "skipped", False))

        logger.debug(
            "source presenter: scan finished source_id=%s scanned=%d new=%d "
            "inserted=%d skipped=%s error=%r",
            source_id, scanned, new_files, inserted, skipped, error)

        watched = self._scan_watch is not None and source_id == self._scan_watch
        if not watched:
            return
        self._scan_watch = None

        title = self._source_title(source_id)
        if error:
            self.error.emit(
                self.tr("Scan failed for “{source}”: {error}").format(
                    source=title, error=error))
            return
        if skipped:
            self.notice.emit(
                self.tr("“{source}” was removed or disabled; scan skipped")
                .format(source=title))
            return
        if new_files > 0:
            # 新资产会由 ImportService.assets_imported 广播，网格自己刷新。
            self.notice.emit(
                self.tr("Scanning “{source}”: {count} new file(s)")
                .format(source=title, count=new_files))
            return
        self.notice.emit(
            self.tr("Scan finished: no new files in “{source}” "
                    "({count} scanned; check the path and file types)")
            .format(source=title, count=scanned))

    def _source_title(self, source_id: Any) -> str:
        """扫描事件里只有 id：读一次源配置拿标题（读不到就用 id 兜底）。"""
        if self._source_service is not None and source_id is not None:
            try:
                dto = self._source_service.get_source(int(source_id))
            except Exception:  # noqa: BLE001 - 只是给 toast 拼标题
                dto = None
            title = str(getattr(dto, "title", "") or "").strip()
            if title:
                return title
        return str(source_id)

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    @property
    def model(self) -> SourceCardModel:
        return self._model

    def _default_title(self) -> str:
        return self.tr("Untitled ingest source")

    def reload(self) -> None:
        """从数据库全量拉取导入源，刷新卡片列表。"""
        ids: list[int] = []
        cards: list[Any] = []

        if self._draft_dto is not None:
            ids.append(DRAFT_SOURCE_ID)
            cards.append(self._draft_dto)

        dtos: list[Any] = []
        if self._source_service is not None:
            try:
                dtos = list(self._source_service.list_sources() or ())
            except Exception:  # noqa: BLE001
                logger.exception("source presenter: list_sources failed")
                dtos = []
        for dto in dtos:
            ids.append(int(dto.id))
            cards.append(dto)

        self._row_ids = ids
        self._model.set_cards(cards)

        if self._current_id is not None and self._current_id not in ids:
            # 当前源已经不在列表里（被删 / 被异步 purge）：右侧收起 + 补选。
            self._drop_selection()
            return
        # ``set_entries`` 是整体 reset，Qt 会丢掉光标：这里把它放回原行号
        # （「未选中」视觉状态就是这么来的，不需要用户点一下才恢复）。
        self._select_adjacent()

    def _dto_for_id(self, source_id: int) -> Any | None:
        if source_id == DRAFT_SOURCE_ID:
            return self._draft_dto
        if self._source_service is None:
            return None
        try:
            return self._source_service.get_source(source_id)
        except Exception:  # noqa: BLE001
            logger.exception(
                "source presenter: get_source failed (id=%s)", source_id)
            return None

    # ------------------------------------------------------------------ #
    # 视图交互
    # ------------------------------------------------------------------ #
    def _source_id_at(self, index: QModelIndex) -> int | None:
        if not index.isValid():
            return None
        row = int(index.row())
        if not 0 <= row < len(self._row_ids):
            return None
        return self._row_ids[row]

    def _on_card_clicked(self, index: QModelIndex) -> None:
        source_id = self._source_id_at(index)
        if source_id is None:
            return
        self._current_row = int(index.row())
        self._current_id = source_id
        dto = self._dto_for_id(source_id)
        if dto is None:
            self.reload()
            return
        self._refresh_rule_candidates()
        apply_form(self._view.detail_widget, form_from_source(dto))

    def _on_detail_closed(self) -> None:
        """关闭详情：未提交的草稿直接丢弃，列表光标留在原处。

        「详情关掉了」不等于「这条源没了」：左侧仍要有一项选中（不变量见
        模块 docstring），因此这里只丢草稿，然后让光标停在原来那一行。
        """
        if self._draft_dto is not None:
            # 草稿是内存里的临时行（行号固定 0）：丢掉它之后，原行号上顶上来
            # 的就是第一条真实源，正好是「相邻」。
            self._draft_dto = None
            self._current_id = None
            self.reload()
            return
        self._select_adjacent()

    # ------------------------------------------------------------------ #
    # 「未选中」状态：右侧收起 + 左侧补选相邻项
    # ------------------------------------------------------------------ #
    def _drop_selection(self) -> None:
        """进入「没有当前源」的状态：**收起右侧表单**，左侧改选相邻卡片。

        三条路径都收敛到这里（删除当前源 / 外部把当前源删了 / 应用时发现没有
        当前源）—— 以前它们各自静默地把 ``_current_id`` 清成 ``None``，右侧
        表单却还开着，于是「应用」变成什么都没发生（这正是"添加失败"的根因）。
        """
        logger.trace(
            "flow: source selection dropped (id=%s row=%s)",
            self._current_id, self._current_row)
        self._current_id = None
        self._draft_dto = None
        close_form(self._view.detail_widget)
        self._view.close_detail(emit=False)
        self._select_adjacent()

    def _select_adjacent(self) -> None:
        """把左侧列表的光标放到"原行号"上，并记为当前源。

        语义照 vim 删除一行之后的光标：**停在原来的行号**，让下一项顶上来；
        原来的行号已经越界（删掉的是最后一项）就退到上一行（末行）。列表空了
        就什么都不选 —— 这时右侧必须是收起的。

        只补选、不打开表单（``IngestSource.select_row`` 不会触发 ``clicked``）。
        """
        total = len(self._row_ids)
        if total <= 0:
            self._current_id = None
            self._view.close_detail(emit=False)
            return
        if self._current_id is not None and self._current_id in self._row_ids:
            # 当前源还在（只是行号可能因草稿插入 / 删除而位移）：光标回到它身上，
            # 别因为"相邻"把它换成另一条。
            row = self._row_ids.index(self._current_id)
        else:
            # 当前源没了：停在原行号，让下一项顶上来（越界退到末行）。
            row = min(max(int(self._current_row), 0), total - 1)
        if not self._view.select_row(row):
            return
        self._current_row = row
        self._current_id = self._row_ids[row]
        logger.trace(
            "flow: source selection follows to row=%d id=%s",
            row, self._current_id)

    def _on_add_requested(self) -> None:
        """顶部「添加」：造一张内存草稿并直接打开详情页。"""
        if self._source_service is None:
            self.error.emit(self.tr("The ingest source service is unavailable"))
            return
        if self._draft_dto is None:
            self._draft_dto = _make_draft(self._default_title())
            self._refresh_rule_candidates()
            logger.trace("flow: source draft created")
            self.reload()
        self._open_row(0)

    def _on_apply_requested(self) -> None:
        """详情页「应用」：草稿态新建，普通态 PATCH。"""
        if self._current_id is None:
            # 走到这里说明界面停在"没有当前源、右侧却还开着"的坏状态上。
            # 静默 return 会让「应用」看起来什么都没发生（用户报的"添加失败"
            # 就是这么来的）：收敛到统一出口 —— 收起右侧、补选相邻项。
            logger.trace("flow: source apply rejected (no current source)")
            self._drop_selection()
            return
        if self._current_id == DRAFT_SOURCE_ID:
            self._create_from_draft()
            return
        if self._source_service is None:
            return
        try:
            # 规则框里是手写 JSON：读表单就可能抛（非法 JSON / 非数组）。
            patch = form_to_update(read_form(self._view.detail_widget))
        except ValueError as exc:
            logger.info("source presenter: invalid form input: %s", exc)
            self.error.emit(str(exc))
            return
        try:
            self._source_service.update(self._current_id, patch)
        except Exception as exc:  # noqa: BLE001
            logger.exception("source presenter: update failed")
            self.error.emit(str(exc))
            return
        logger.trace("flow: source updated id=%s", self._current_id)
        self._scan_watch = self._current_id
        self.reload()

    def _create_from_draft(self) -> None:
        if self._source_service is None:
            return
        try:
            form = read_form(self._view.detail_widget)
            payload = form_to_create(form, self._default_title())
        except ValueError as exc:
            logger.info("source presenter: invalid form input: %s", exc)
            self.error.emit(str(exc))
            return
        try:
            new_id = self._source_service.create(payload)
        except Exception as exc:  # noqa: BLE001
            logger.exception("source presenter: create failed")
            self.error.emit(str(exc))
            return
        logger.trace(
            "flow: source created id=%s title=%r",
            new_id, getattr(payload, "title", ""))
        # 刚建的源：它的扫描结果要报给用户（"为什么网格里没有出现东西"）。
        self._scan_watch = new_id
        self._draft_dto = None
        self.reload()
        self._current_id = new_id
        self._open_source(new_id)
        self.sources_changed.emit()

    def _open_row(self, row: int) -> None:
        """让视图打开第 ``row`` 张卡片（触发/跳过详情模式都交给视图）。"""
        index = self._model.index(row, 0)
        if index.isValid():
            self._view.open_card(index)

    def _open_source(self, source_id: int) -> None:
        try:
            row = self._row_ids.index(source_id)
        except ValueError:
            return
        self._open_row(row)

    # ------------------------------------------------------------------ #
    # 右键菜单：删除 / 禁用 / 恢复
    # ------------------------------------------------------------------ #
    def _on_context_menu_requested(
            self, index: QModelIndex, global_pos: QPoint) -> None:
        source_id = self._source_id_at(index)
        if source_id is None or source_id in (DRAFT_SOURCE_ID, MANUAL_SOURCE_ID):
            return
        dto = self._dto_for_id(source_id)
        if dto is None:
            return
        self._exec_context_menu(source_id, dto, global_pos)

    def _exec_context_menu(
            self, source_id: int, dto: Any, global_pos: QPoint) -> None:
        """两态循环：普通态 [删除][禁用/启用]，确认态 [恢复][确认删除]。"""
        disabled = bool(getattr(dto, "disabled", False))
        toggle_label = self.tr("Enable") if disabled else self.tr("Disable")

        confirm_mode = False
        while True:
            menu = QMenu(self._view)
            if confirm_mode:
                restore_action = menu.addAction(self.tr("Restore"))
                confirm_action = menu.addAction(self.tr("Confirm delete"))
                choose = menu.exec(global_pos)
                if choose is None:
                    return
                if choose is restore_action:
                    confirm_mode = False
                    continue
                if choose is confirm_action:
                    self.delete_source(source_id)
                    return
                return

            delete_action = menu.addAction(self.tr("Delete"))
            toggle_action = menu.addAction(toggle_label)
            choose = menu.exec(global_pos)
            if choose is None:
                return
            if choose is delete_action:
                confirm_mode = True
                continue
            if choose is toggle_action:
                self.set_source_disabled(source_id, not disabled)
                return
            return

    # ------------------------------------------------------------------ #
    # 写操作
    # ------------------------------------------------------------------ #
    def delete_source(self, source_id: int) -> bool:
        """删除导入源（回收站可用时走软删 + 异步 purge）。"""
        if source_id == MANUAL_SOURCE_ID:
            self.error.emit(self.tr("A virtual root ingest source cannot be deleted"))
            return False

        service: Any = self._trash_service or self._source_service
        if service is None:
            return False
        try:
            if self._trash_service is not None:
                done = self._trash_service.delete_source(source_id)
            else:
                self._source_service.delete(source_id)
                done = True
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "source presenter: delete failed (id=%s)", source_id)
            self.error.emit(str(exc))
            return False

        logger.trace("flow: source deleted id=%s (trash=%s)",
                     source_id, self._trash_service is not None)
        if done:
            # 清状态交给 ``reload`` 里的"当前源不在列表里"分支（``_drop_selection``）：
            # 删除是一条路径，外部 purge / 命令行删除是另两条，三者必须同一种收尾。
            self.reload()
            self.sources_changed.emit()
        return bool(done)

    def set_source_disabled(self, source_id: int, disabled: bool) -> bool:
        """启用 / 禁用导入源（DB 行保留，禁用 ≠ 删除）。"""
        if self._source_service is None:
            return False
        try:
            if disabled:
                self._source_service.disable(source_id)
            else:
                self._source_service.enable(source_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "source presenter: toggle failed (id=%s)", source_id)
            self.error.emit(str(exc))
            return False
        self.reload()
        return True


def _make_draft(title: str) -> Any:
    """构造一张「还没落库」的导入源草稿（与读模型同形状）。"""
    from albuswall.dto.source.query import IngestSource

    return IngestSource(id=DRAFT_SOURCE_ID, title=title, source_path="")


# --------------------------------------------------------------------------- #
# 登记
# --------------------------------------------------------------------------- #

@register_presenter
def _build_source_presenter(
        container: Container,
        main: MainPresenter,
) -> Presenter | None:
    window = main.window
    if window is None:
        logger.warning("source presenter skipped: no window bound")
        return None
    return SourcePresenter(container, window=window, parent=main)
