#
"""浮层页的公共框：**全宽关闭条 + 内容区**。

四页（相册 / 导入源 / 详情 / 设置）以前各自手搓这一套，于是边距和关闭条宽度
各写各的（实测：标题栏下沿对齐时，内容左缘分别是 9 / 10 / 9 / 18，关闭条宽
1162 / 1160 / 1162 / 1180）—— 切页时内容会左右跳几个像素。这里把"框"收成一个
基类，页面只写自己的内容::

    OverlayPage                       ← 磨砂底（BlurLabel）
    └ main_layout (边距 0, 间距 0)
       ├ close_button                 ← 全宽、贴边、40px 的胶囊
       └ body (QWidget)
          └ body_layout               ← 内容区的边距 / 间距由子类给

**关闭按钮为什么是全宽贴边的**：四页原本就是这个形态（页面第一行一条横贯的
胶囊，点它收起浮层），只是有的内缩 9px、有的贴边。统一成贴边、整宽，切页时
这条横条的位置和宽度不再变。

`body` 而不是 `content`：``Album`` 已经用 ``self.content`` 指它自己那块可滚动的
内容控件，沿用同一个名字会撞车（并且会让相册页的滚动区被基类覆盖）。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from ..i18n import Retranslatable
from ..widgets import BlurLabel
from .utils import install_close_button

__all__ = ["OverlayPage"]


class OverlayPage(Retranslatable, BlurLabel):
    """浮层里的一页：磨砂底 + 全宽关闭条 + 一块内容区。"""

    #: 关闭按钮的 ``objectName``（主题里 ``#AlbumCloseButton`` 这类选择器按名字
    #: 命中）。子类必须给值：``auto_set_object_names`` 的"属性归属命名"会把按钮
    #: 记在**定义它的类**名下，基类定义的话就成了 ``OverlayPageCloseButton``。
    CLOSE_OBJECT_NAME: str = "OverlayCloseButton"

    #: 内容区外边距（px）。
    CONTENT_MARGIN: int = 9
    #: 内容区里各块之间的间距（px）。
    CONTENT_SPACING: int = 6

    #: 用户点关闭条：窗口据此收起浮层。
    close_requested = Signal()

    def __init__(
            self,
            parent: QWidget | None = None,
            *,
            target: QWidget | None = None,
    ) -> None:
        super().__init__(parent, target=target, draw_label_content=False)

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.close_button = install_close_button(
            self, object_name=self.CLOSE_OBJECT_NAME)
        # 全宽：不靠布局给，显式声明，免得某个页面少写一行就变成小方块。
        self.close_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.close_button.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True)
        self.close_button.clicked.connect(self.close_requested.emit)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(
            self.CONTENT_MARGIN, self.CONTENT_MARGIN,
            self.CONTENT_MARGIN, self.CONTENT_MARGIN)
        self.body_layout.setSpacing(self.CONTENT_SPACING)

        self.main_layout.addWidget(self.close_button)
        self.main_layout.addWidget(self.body, 1)

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """页面级文案：关闭条的提示（子类覆盖时记得 ``super()``）。"""
        self.close_button.setToolTip(self.tr("Close"))

    # ------------------------------------------------------------------ #
    # 焦点
    # ------------------------------------------------------------------ #
    def focus_initial(self) -> bool:
        """进入页面时焦点落在哪；``False`` = 本页没有更好的落点。

        子类覆盖；``PassthroughStack`` 换页后由 ``WindowPresenter`` 调一次。
        """
        return False
