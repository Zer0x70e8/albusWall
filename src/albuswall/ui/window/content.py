#
"""内容层：窗口最底层的虚拟滚动网格。

内容层就是一个 :class:`~albuswall.ui.widgets.view.tile_view.TileView`（``QListView``
的等大方格封装），这里只补上「它在窗口里的身份」：

* ``objectName`` = ``Content`` —— 主题样式表（``#Content``）按名字命中它；
* 不带 model / delegate：数据由
  :class:`~albuswall.ui.presenter.content_presenter.ContentPresenter` 用
  :meth:`~albuswall.ui.widgets.view.tile_view.TileView.setModel` 投进来，缩略图
  异步回填到模型上（``AssetGridModel.set_pixmap``）。
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from ..keymap.navigation import NavContext, action, context, table
from ..widgets import TileView

__all__ = ["Content"]


class Content(TileView):
    """内容层容器（铺满窗口，压在所有图层最底）。"""

    #: 内容页请求打开搜索（``/``）。信号只表达意图，真正的搜索栏由
    #: presenter 接线（``SearchPresenter.focus_search``）。
    search_requested = Signal()
    #: 内容页请求「给光标这格打标签」（``T``）：打开详情页并直接进标签编辑。
    tag_input_requested = Signal()
    #: 内容页请求「改光标这格的相册归属」（``A``）：打开详情页的相册浮层。
    album_move_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        # 主题用 ``#Content`` 命中这个视图（含 ``background: transparent``）。
        self.setObjectName("Content")

    # ------------------------------------------------------------------ #
    # 操作入口（导航上下文）
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """内容页的操作入口：``/`` 打开搜索（vim 的搜索入口）。

        光标移动 / 空格预览是 :class:`TileView` 自己的原生行为，不在这里
        重复声明；这里只补页面级动作。
        """
        return context(
            "content",
            baseline=table(
                action(
                    "content.search", ("/",),
                    handler=self.request_search,
                    description="Focus the search bar",
                ),
                action(
                    "content.tag_input", ("T",),
                    handler=self.request_tag_input,
                    description="Edit tags of the current asset",
                ),
                action(
                    "content.album_move", ("A",),
                    handler=self.request_album_move,
                    description="Change the album of the current asset",
                ),
            ),
        )

    def request_search(self) -> bool:
        """``content.search``：请求打开搜索栏（由 presenter 接线）。"""
        self.search_requested.emit()
        return True

    def request_tag_input(self) -> bool:
        """``content.tag_input``：请求进入「标签编辑」（打开详情 + 输入框）。"""
        self.tag_input_requested.emit()
        return True

    def request_album_move(self) -> bool:
        """``content.album_move``：请求改相册归属（打开详情 + 相册浮层）。"""
        self.album_move_requested.emit()
        return True
