#
"""资产格子委托：缩略图 + 软删倒计时 / 收藏爱心（+ 可选标题）。

绘制顺序（每条都只读 :class:`~albuswall.ui.model.roles.ItemRole`，模型
没给的 role 一律按「未知」处理，不画）：

1. **软删**（``ItemRole.Deleted`` 为 ``True``，或回收站口径给了
   ``ItemRole.DaysLeft``）——

   * 底部压一层渐变：底部 20% 灰色、往上到 80% 高度处 alpha 归零
     （``QLinearGradient`` 的两段色标：``1 - ratio`` 处透明、``1.0`` 处灰）；
   * 剩余天数**贴在底部、水平居中**显示（``剩余 12 天`` / ``今天清除``）。

   渐变**只在软删格子上画**：普通格子一层都不压，重绘时也不会构造渐变对象。

2. **收藏**（``ItemRole.Favorite`` 为 ``True``）—— 左下角画一颗爱心。
   图标优先用**随包资源** ``resources/themes/default/icons/favorite_icon.svg``
   （主题切换时 presenter 会把它换成当前主题的同一张图），资源读不到 / Qt
   解码不了 SVG 时退回矢量手绘的心形，保证「收藏一定有标记」。

3. **无图占位**（:meth:`_draw_placeholder`）—— 没有缩略图的格子按
   ``ItemRole.MediaKind`` 画一张**占位图**（默认是随包那张哭脸的媒体文件
   ``unsupported_media_icon.svg``）加一句文案。外观是 :class:`PlaceholderStyle`
   （图标文件 + 文案模板），**由 presenter 从 ``[ui]`` 推过来**
   （``set_placeholder_style``）—— 委托自己不读配置、不认识服务、也不判断
   格式，只做"按给定的图标和文案画一格"。

   ``ItemRole.MediaKind`` 为 ``None``（这条资产**能**出缩略图，只是还没好 /
   没找到文件）时一格都不画：空白表达"还没有"，占位表达"这类东西本来没有"。

4. **视频角标**（:meth:`_draw_video_badge`）—— 视频**有**缩略图时在正中盖一个
   半透明圆底 + 播放三角。视频的缩略图是 ffmpeg 抽的一帧静图，不盖个角标就和
   图片长得一模一样；没有缩略图时那一格已经有 ``VIDEO`` 占位，角标不重复画。

**相对大小**：渐变高度、字号、留白、爱心边长、选中蒙版全部按格子尺寸算比例
（见 ``GRADIENT_RATIO`` / ``TEXT_SIZE_RATIO`` / ``ICON_RATIO`` 等常量），
格子从 96px 放大到 512px 时倒计时和爱心跟着一起长，不会缩成一个小点。

**选中 / 焦点**：不再描边，也不再用样式表那层「半透明蓝」——整格压一层几乎
透明的白色（``SELECTION_VEIL_ALPHA`` 默认 38 ≈ 15%，只有光标时更淡）。蒙版
严格铺在缩略图内容区上，不会像样式表高亮那样按 item 矩形多铺一截（选中后
蓝底比图片高）。

因此同一个委托能服务：

* 相册内的资产网格（``TileView`` / 内容层 ``Window.content``）；
* 任何实现了 ``ItemRole`` 的模型 —— 不需要改委托。

``None`` 与 ``False`` 语义不同：``None`` 表示「状态未知」，不画角标；
``False`` 才表示「明确未收藏」。软删与收藏是**两条独立判断**：回收站里
被收藏过的资产会同时看到倒计时和爱心。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

from ..model.roles import ItemRole
from ..utils.media_placeholder import (
    DEFAULT_PLACEHOLDER_STYLE,
    PlaceholderStyle,
)
from .square_thumb_delegate import SquareThumbDelegate

__all__ = ["FAVORITE_ICON_FILE", "AssetThumbDelegate", "resource_icon"]

#: 收藏爱心的图标文件名（随包主题里 ``themes/default/icons/`` 下那一张）。
FAVORITE_ICON_FILE = "favorite_icon.svg"

#: 渐变占格子高度的比例：底部这一段从透明压到灰色，其余高度完全透明。
GRADIENT_RATIO = 0.2

#: 软删格子的压暗色（底部渐变的最大不透明度落在这一层灰上）。
#: 够暗才看得清「这格被删了」；倒计时是压在这层灰上的白字。
GRADIENT_COLOR = QColor(40, 40, 40, 230)

#: 倒计时字号占格子高度的比例（格子放大 / 缩小都跟着走）。
#:
#: 苹果相册的口径：格子里这类角标文案是很小的辅助信息（在照片网格上按
#: 「格子高度 ≈ 8~9pt 字」的量级），不是标题。所以这里给到 7.5%：128px 的
#: 格子约 10px 字，384px 的格子约 29px —— 跟着格子长，但始终是"小字"。
TEXT_SIZE_RATIO = 0.075

#: 文案与格子左右 / 下边的留白占格子宽高的比例。
TEXT_MARGIN_RATIO = 0.05

#: 爱心边长占格子短边的比例（格子放大 / 缩小都跟着走）。
#:
#: 同样按苹果风格收敛：128px 的格子约 9px 爱心（图标自身还有留白，
#: 实际画出来的心形约 8px），贴着左下角，不抢照片本身。
ICON_RATIO = 0.09

#: 爱心与格子左 / 下边的间距占格子宽高的比例。
ICON_MARGIN_RATIO = 0.035

#: 选中高亮蒙版的 alpha（白，几乎透明）：整格压一层薄白，不再描边。
SELECTION_VEIL_ALPHA = 38

#: 只有键盘光标、没有选中时的蒙版 alpha（比选中的更淡）。
FOCUS_VEIL_ALPHA = 20

#: 字号 / 图标 / 留白的下限（像素）：格子再小也还看得见，但别小到糊。
MIN_TEXT_SIZE = 8
MIN_ICON_SIZE = 7
MIN_MARGIN = 2

#: 手绘心形的填充色（资源图标读不到时的兜底）。
HEART_COLOR = QColor(255, 59, 48)

#: 视频的 ``ItemRole.MediaKind`` 取值。委托**只认字符串**，不认识 ``MediaKind``
#: 枚举（同一套约定见 ``ui/model/roles.py`` 的条目说明）。
VIDEO_KIND = "video"

#: 视频角标的圆底半径占格子短边比例（正好压在正中，不碰左下爱心 / 底部标题）。
VIDEO_BADGE_RATIO = 0.18

#: 视频角标的底色与三角颜色。
VIDEO_BADGE_BACKGROUND = QColor(0, 0, 0, 130)
VIDEO_BADGE_FOREGROUND = QColor(255, 255, 255, 240)

#: 无图占位文案的字号占格子高度比例（与软删倒计时同一量级：小字）。
PLACEHOLDER_TEXT_RATIO = 0.11

#: 无图占位文案的颜色（中性灰，亮 / 暗主题下都读得清）。
PLACEHOLDER_COLOR = QColor(150, 150, 150)

#: 无图占位图标的边长占格子短边的比例（有文案时再让出底部一行）。
PLACEHOLDER_ICON_RATIO = 0.46

#: 占位图标 + 文案同时存在时，文案所占的高度比例（图标据此上移）。
PLACEHOLDER_CAPTION_RATIO = 0.18


def _play_triangle(center: QPoint, radius: float):
    """播放三角的三个顶点（向右，``radius`` 为外接圆半径）。"""
    import math

    angles = (-90.0, 90.0, 30.0)   # 上、下、右 —— 绕中心转成"向右的三角"
    points = []
    for degree in angles:
        rad = math.radians(degree)
        points.append(QPoint(
            int(round(center.x() + radius * math.cos(rad) * 0.9 + radius * 0.18)),
            int(round(center.y() + radius * math.sin(rad) * 0.86)),
        ))
    return points


def resource_icon(name: str) -> QIcon | None:
    """按文件名从随包资源里装一张主题图标；读不到 / 解码失败返回 ``None``。

    路径是 ``resources/themes/default/icons/<name>`` —— 与
    :data:`~albuswall.ui.presenter.theme.ICON_EXPR` 展开出来的默认位置一致，
    所以「主题没配好」时委托自己也能把爱心画出来。
    """
    try:
        from albuswall.resources import get
        path = get("theme") / "icons" / str(name)
    except Exception:  # noqa: BLE001 —— 资源缺失只该影响角标，不该冒泡
        return None
    icon = QIcon(str(path))
    return None if icon.isNull() else icon


class AssetThumbDelegate(SquareThumbDelegate):
    """资产格子的绘制委托（软删倒计时 + 收藏爱心）。

    :param radius:         圆角半径（像素，0 表示直角）
    :param padding:        格子内边距
    :param show_favorite:  是否在已收藏的格子上画爱心
    :param show_days_left: 是否在回收站格子上画剩余天数
    :param show_deleted:   是否给软删格子压渐变压暗（视觉降权）
    :param show_title:     是否在底部叠一行标题
    :param gradient_ratio: 压暗渐变占格子高度的比例（默认 0.2）
    :param gradient_color: 压暗渐变的底色（alpha 决定最深处的不透明度）
    :param text_ratio:     倒计时字号占格子高度的比例
    :param icon_ratio:     爱心边长占格子短边的比例
    :param show_highlight: 选中 / 当前格是否压一层几乎透明的白色蒙版
    :param selection_alpha: 选中蒙版的 alpha（``0``~``255``）
    :param focus_alpha:     只有键盘光标、没有选中时的蒙版 alpha

    字号 / 图标 / 留白 / 渐变**全部按格子尺寸算比例**：格子从 96px
    放大到 512px，倒计时和爱心跟着一起长，不会在大格子里缩成一个小点。
    """

    def __init__(
            self,
            parent: Any = None,
            *,
            radius: int = 8,
            padding: int = 4,
            show_favorite: bool = True,
            show_days_left: bool = True,
            show_deleted: bool = True,
            show_title: bool = False,
            gradient_ratio: float = GRADIENT_RATIO,
            gradient_color: QColor | None = None,
            text_ratio: float = TEXT_SIZE_RATIO,
            icon_ratio: float = ICON_RATIO,
            show_highlight: bool = True,
            selection_alpha: int = SELECTION_VEIL_ALPHA,
            focus_alpha: int = FOCUS_VEIL_ALPHA,
    ) -> None:
        super().__init__(
            parent,
            decoration_role=int(ItemRole.Pixmap),
            padding=padding,
            border_radius=radius,
        )
        self._show_favorite = bool(show_favorite)
        self._show_days_left = bool(show_days_left)
        self._show_deleted = bool(show_deleted)
        self._show_title = bool(show_title)
        self._show_highlight = bool(show_highlight)
        self._selection_alpha = _clamp_alpha(selection_alpha)
        self._focus_alpha = _clamp_alpha(focus_alpha)

        # 选中 / 焦点都不让样式表铺底色或画焦点方框：我们自己压一层薄白蒙版。
        # 样式表那层「半透明蓝」还会按 item 矩形铺，高度比缩略图大一截。
        self.set_selection_background_visible(False)
        self.set_focus_background_visible(False)

        self._gradient_ratio = _clamp_ratio(gradient_ratio)
        self._gradient_color = (
            QColor(gradient_color) if gradient_color is not None
            else QColor(GRADIENT_COLOR)
        )
        self._text_ratio = _clamp_ratio(text_ratio)
        self._icon_ratio = _clamp_ratio(icon_ratio)

        #: 显式装上的收藏图标（``None`` = 还没装过 / 回退到随包资源）。
        #: 无图占位的外观（图标 + 文案模板）；presenter 通过
        #: :meth:`set_placeholder_style` 推过来，缺省 = 没有图标、文案是大类名。
        self._placeholder_style: PlaceholderStyle = DEFAULT_PLACEHOLDER_STYLE
        #: 占位图标的解码缓存：``(路径, 边长) → QPixmap``。每帧重解码一张 SVG
        #: 是这里唯一可能变慢的地方，所以按尺寸缓存；换风格时清空。
        self._placeholder_pixmaps: dict[tuple[str, int], QPixmap] = {}
        self._favorite_icon: QIcon | None = None
        #: 随包资源的爱心（懒加载一次，之后一直复用）。
        self._resource_icon: QIcon | None = None
        self._resource_icon_loaded = False

    # ------------------------------------------------------------------ #
    # 外观配置
    # ------------------------------------------------------------------ #
    def set_show_favorite(self, visible: bool) -> None:
        self._show_favorite = bool(visible)

    def set_show_days_left(self, visible: bool) -> None:
        self._show_days_left = bool(visible)

    def set_show_deleted(self, visible: bool) -> None:
        self._show_deleted = bool(visible)

    def set_show_title(self, visible: bool) -> None:
        self._show_title = bool(visible)

    def set_show_highlight(self, visible: bool) -> None:
        self._show_highlight = bool(visible)

    def set_selection_alpha(self, alpha: int) -> None:
        """选中蒙版的 alpha（``38`` ≈ 15% 白，几乎透明）。"""
        self._selection_alpha = _clamp_alpha(alpha)

    def set_focus_alpha(self, alpha: int) -> None:
        self._focus_alpha = _clamp_alpha(alpha)

    def set_gradient_ratio(self, ratio: float) -> None:
        """软删压暗渐变占格子高度的比例（``0.2`` = 底部 20%）。"""
        self._gradient_ratio = _clamp_ratio(ratio)

    def gradient_ratio(self) -> float:
        return self._gradient_ratio

    def set_gradient_color(self, color: QColor) -> None:
        self._gradient_color = QColor(color)

    def set_text_ratio(self, ratio: float) -> None:
        """倒计时字号占格子高度的比例（默认 ``0.11``）。"""
        self._text_ratio = _clamp_ratio(ratio)

    def text_ratio(self) -> float:
        return self._text_ratio

    def set_icon_ratio(self, ratio: float) -> None:
        """爱心边长占格子短边的比例（默认 ``0.14``）。"""
        self._icon_ratio = _clamp_ratio(ratio)

    def icon_ratio(self) -> float:
        return self._icon_ratio

    def set_placeholder_style(self, style: PlaceholderStyle | None) -> None:
        """装无图占位的外观（``None`` = 回到默认：没有图标、文案是大类名）。

        由 presenter 从 ``[ui] unsupported_media_icon`` /
        ``[ui] unsupported_media_text`` 解析后推过来（见
        :mod:`albuswall.ui.presenter.media_placeholder`）；委托自己不读配置。
        换风格会清掉图标解码缓存，并在有内容变化时重绘。
        """
        new_style = (
            DEFAULT_PLACEHOLDER_STYLE if style is None else style)
        if new_style == self._placeholder_style:
            return
        self._placeholder_style = new_style
        self._placeholder_pixmaps.clear()

    def placeholder_style(self) -> PlaceholderStyle:
        """当前的无图占位外观。"""
        return self._placeholder_style

    def set_favorite_icon(self, icon: QIcon | QPixmap | None) -> None:
        """装收藏爱心图标（``None`` = 回到随包资源里的 ``favorite_icon.svg``）。"""
        if isinstance(icon, QPixmap):
            icon = None if icon.isNull() else QIcon(icon)
        if icon is not None and icon.isNull():
            icon = None
        self._favorite_icon = icon

    def favorite_icon(self) -> QIcon | None:
        """当前生效的爱心图标（显式装的优先，否则随包资源）。"""
        if self._favorite_icon is not None:
            return self._favorite_icon
        if not self._resource_icon_loaded:
            self._resource_icon_loaded = True
            self._resource_icon = resource_icon(FAVORITE_ICON_FILE)
        return self._resource_icon

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def _draw_placeholder(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,  # noqa: ARG002 - 钩子签名统一
            index,
    ) -> None:
        """没有缩略图的格子：按 ``ItemRole.MediaKind`` 画占位图 + 文案。

        为什么不是"什么都不画"（改造前的行为）：一片空白的格子说不清
        "还没加载"「加载失败」「这类东西本来就没有缩略图」这三件事，用户在
        网格上看到的就是一堆无法区分的空位。占位（默认是一张哭脸的媒体文件）
        让视频 / 音频 / 文档 / 认不出的格式一眼可辨，同时**不假装**它是张图。

        ``MediaKind`` 为 ``None`` 时**一格都不画** —— 那表示"这条资产能出
        缩略图，只是还没好 / 文件不在"，空白才是它该有的样子；把两种情况画成
        同一个占位会让人以为图片丢了。外观由 ``_placeholder_style`` 决定（图标
        路径 + 文案模板，presenter 推过来）。
        """
        kind = index.data(ItemRole.MediaKind)
        style = self._placeholder_style
        if kind is None or not style.enabled:
            return

        label = style.label_for(kind)
        icon = self._placeholder_pixmap(style.icon, target)
        if icon is None and not label:
            return
        edge = max(1, min(target.width(), target.height()))

        painter.save()
        try:
            box = QRect(target)
            if icon is not None and label:
                # 图标在上、文案在下：图标居中于"让出底部一行"的区域
                caption = max(1, int(round(edge * PLACEHOLDER_CAPTION_RATIO)))
                box = QRect(
                    target.left(), target.top(),
                    target.width(), max(1, target.height() - caption))
                self._draw_placeholder_icon(painter, box, icon)
                self._draw_placeholder_text(
                    painter, target, label, edge, bottom=True)
            elif icon is not None:
                self._draw_placeholder_icon(painter, box, icon)
            else:
                self._draw_placeholder_text(painter, target, label, edge)
        finally:
            painter.restore()

    def _placeholder_pixmap(
            self, path: str, target: QRect) -> QPixmap | None:
        """取占位图标（按边长缓存）；没有图标 / 解码失败返回 ``None``。"""
        if not path:
            return None
        edge = max(1, min(target.width(), target.height()))
        side = max(1, int(round(edge * PLACEHOLDER_ICON_RATIO)))
        key = (path, side)
        if key in self._placeholder_pixmaps:
            cached = self._placeholder_pixmaps[key]
            # 空图 = 上次就解不开（记下来，别每帧重试一次）
            return cached if not cached.isNull() else None
        icon = QIcon(path)
        pixmap = QPixmap() if icon.isNull() else icon.pixmap(side, side)
        self._placeholder_pixmaps[key] = pixmap   # 失败也缓存：空图即"没有"
        return None if pixmap.isNull() else pixmap

    @staticmethod
    def _draw_placeholder_icon(
            painter: QPainter, box: QRect, pixmap: QPixmap) -> None:
        """把占位图标居中画进 ``box``。"""
        x = box.left() + max(0, (box.width() - pixmap.width()) // 2)
        y = box.top() + max(0, (box.height() - pixmap.height()) // 2)
        painter.drawPixmap(x, y, pixmap)

    @staticmethod
    def _draw_placeholder_text(
            painter: QPainter,
            target: QRect,
            label: str,
            edge: int,
            *,
            bottom: bool = False,
    ) -> None:
        """画占位文案：只有文案时居中，和图标一起时贴底部。"""
        painter.save()
        try:
            font = QFont(painter.font())
            font.setBold(True)
            font.setPixelSize(
                max(MIN_TEXT_SIZE, int(round(edge * PLACEHOLDER_TEXT_RATIO))))
            painter.setFont(font)
            painter.setPen(PLACEHOLDER_COLOR)
            align = (
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom
                if bottom else Qt.AlignmentFlag.AlignCenter
            )
            painter.drawText(target, int(align), label)
        finally:
            painter.restore()

    def _draw_overlay(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,
            index,
    ) -> None:
        # 1) 软删：先压渐变再看收藏 —— 渐变只在这条分支里画，普通格子一次都不压
        days_left = index.data(ItemRole.DaysLeft)
        if self._is_deleted(index, days_left):
            self._draw_deleted(painter, target, option, days_left)

        if self._show_title:
            self._draw_title(painter, target, option, index)

        # 2) 收藏：左下角一颗爱心（与软删独立，回收站里的收藏也看得到）
        if self._show_favorite and index.data(ItemRole.Favorite) is True:
            self._draw_favorite_icon(painter, target)

        # 3) 视频角标：只在**真有缩略图**时盖（没有图时那一格已经有占位了）
        if self._has_video_badge(index):
            self._draw_video_badge(painter, target)

    def _has_video_badge(self, index) -> bool:
        """该不该画视频角标：是视频 **并且**这一格已经画着缩略图。

        ``MediaKind`` 为 ``None``（还没查过类型）时不算 —— 与占位同一套口径：
        不知道就别画。
        """
        kind = index.data(ItemRole.MediaKind)
        key = str(getattr(kind, "value", kind) or "").strip().lower()
        if key != VIDEO_KIND:
            return False
        pixmap = index.data(self._decoration_role)
        return isinstance(pixmap, QPixmap) and not pixmap.isNull()

    @staticmethod
    def _draw_video_badge(painter: QPainter, target: QRect) -> None:
        """格子正中盖一枚"可播放"角标：半透明圆底 + 白色三角。

        为什么放在正中：左下是爱心、右下是软删倒计时 / 角标、底部是标题，
        只有中心不会被别的东西压住。
        """
        edge = max(1, min(target.width(), target.height()))
        radius = max(6.0, edge * VIDEO_BADGE_RATIO)
        center = target.center()

        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(VIDEO_BADGE_BACKGROUND)
            painter.drawEllipse(center, radius, radius)

            # 三角：向右，视觉重心靠右一点点（几何重心在中间的三角会偏左）
            inset = radius * 0.52
            path = QPainterPath()
            path.addPolygon(_play_triangle(center, inset))
            painter.setBrush(VIDEO_BADGE_FOREGROUND)
            painter.drawPath(path)
        finally:
            painter.restore()

    def _draw_selection(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,
            index,  # noqa: ARG002
    ) -> None:
        """选中 / 当前格：整格压一层**几乎透明的白色**（不描边）。

        蒙版严格铺在内容区 ``target`` 上 —— 不像样式表那层高亮会按 item 矩形
        铺出去一截（选中后蓝底比缩略图高），这里盖多少画多少。
        """
        if not self._show_highlight:
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        if not (selected or focused):
            return
        alpha = self._selection_alpha if selected else self._focus_alpha
        if alpha <= 0:
            return

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(target, QColor(255, 255, 255, alpha))
        painter.restore()

    # ------------------------------------------------------------------ #
    # 内部：软删（渐变 + 底部居中倒计时）
    # ------------------------------------------------------------------ #
    def _is_deleted(self, index, days_left: Any) -> bool:
        """这一格是不是软删格子（``Deleted`` 标记，或回收站口径给了天数）。"""
        if not self._show_deleted:
            return False
        if index.data(ItemRole.Deleted) is True:
            return True
        return days_left is not None

    def _draw_deleted(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,
            days_left: Any,
    ) -> None:
        """软删格子的叠加层：底部渐变 + 贴在底部的剩余时间。"""
        self._draw_bottom_gradient(painter, target)
        if self._show_days_left and days_left is not None:
            self._draw_bottom_text(
                painter, target, option, self._days_text(int(days_left)))

    def _draw_bottom_gradient(self, painter: QPainter, target: QRect) -> None:
        """底部 ``gradient_ratio`` 由灰渐变到透明（其余高度完全透明）。

        只在这里构造渐变 —— 非软删的格子连 ``QLinearGradient`` 都不会建。
        """
        if target.isEmpty():
            return
        ratio = self._gradient_ratio
        if ratio <= 0.0:
            return

        bottom = QColor(self._gradient_color)
        transparent = QColor(bottom)
        transparent.setAlpha(0)

        gradient = QLinearGradient(
            QPointF(float(target.left()), float(target.top())),
            QPointF(float(target.left()), float(target.bottom() + 1)),
        )
        gradient.setColorAt(0.0, transparent)
        # 1 - ratio 处仍是全透明：于是只有底部那一段在往上淡出
        gradient.setColorAt(max(0.0, 1.0 - ratio), transparent)
        gradient.setColorAt(1.0, bottom)

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(target, gradient)
        painter.restore()

    def _draw_bottom_text(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,
            text: str,
    ) -> None:
        """把 ``text`` 画在格子**底部、水平居中**（带暗影，压在任何图上都读得出）。

        字号 / 留白都按格子尺寸算：格子放大，字跟着一起放大。
        """
        if not text:
            return
        painter.save()
        font = QFont(option.font)
        font.setPixelSize(self._text_pixel_size(target))
        painter.setFont(font)
        metrics = painter.fontMetrics()

        margin = max(MIN_MARGIN, int(round(min(
            target.width(), target.height()) * TEXT_MARGIN_RATIO)))
        band = QRect(
            target.left() + margin,
            target.bottom() - margin - metrics.height() + 1,
            max(0, target.width() - 2 * margin),
            metrics.height(),
        )
        elided = metrics.elidedText(
            text, Qt.TextElideMode.ElideRight, band.width())
        if not elided:
            painter.restore()
            return

        align = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        shadow = max(1, int(round(metrics.height() * 0.08)))
        painter.setPen(QColor(0, 0, 0, 170))
        painter.drawText(band.translated(0, shadow), align, elided)
        painter.setPen(QColor(255, 255, 255, 245))
        painter.drawText(band, align, elided)
        painter.restore()

    def _text_pixel_size(self, target: QRect) -> int:
        """倒计时字号（像素）：格子高度 × :data:`TEXT_SIZE_RATIO`。"""
        return max(
            MIN_TEXT_SIZE,
            int(round(target.height() * self._text_ratio)),
        )

    # ------------------------------------------------------------------ #
    # 内部：收藏（左下角爱心）
    # ------------------------------------------------------------------ #
    def _draw_favorite_icon(self, painter: QPainter, target: QRect) -> None:
        """左下角画收藏爱心（资源图标优先，读不到就手绘）。

        边长 / 间距按格子短边算比例：格子放大，爱心跟着一起放大。
        """
        edge = min(target.width(), target.height())
        size = max(MIN_ICON_SIZE, int(round(edge * self._icon_ratio)))
        size = min(size, edge)
        if size <= 0:
            return
        margin = max(MIN_MARGIN, int(round(edge * ICON_MARGIN_RATIO)))
        margin = min(margin, max(0, (target.width() - size) // 2))
        box = QRect(
            target.left() + margin,
            target.bottom() - size - margin + 1,
            size,
            size,
        )

        icon = self.favorite_icon()
        painter.save()
        if icon is not None and not icon.isNull():
            icon.paint(painter, box, Qt.AlignmentFlag.AlignCenter)
        else:
            self._draw_heart(painter, box)
        painter.restore()

    @staticmethod
    def _draw_heart(painter: QPainter, box: QRect) -> None:
        """资源图标缺失时的兜底：按 ``box`` 画一颗矢量爱心。"""
        if box.isEmpty():
            return
        x = float(box.left())
        y = float(box.top())
        w = float(box.width())
        h = float(box.height())

        def at(fx: float, fy: float) -> QPointF:
            return QPointF(x + w * fx, y + h * fy)

        # 单位方框里的经典心形（顶部中间凹、底部收成尖）
        path = QPainterPath()
        path.moveTo(at(0.50, 0.26))
        path.cubicTo(at(0.50, 0.16), at(0.40, 0.04), at(0.24, 0.04))
        path.cubicTo(at(0.04, 0.04), at(0.02, 0.30), at(0.02, 0.30))
        path.cubicTo(at(0.02, 0.52), at(0.26, 0.74), at(0.50, 0.96))
        path.cubicTo(at(0.74, 0.74), at(0.98, 0.52), at(0.98, 0.30))
        path.cubicTo(at(0.98, 0.30), at(0.96, 0.04), at(0.76, 0.04))
        path.cubicTo(at(0.60, 0.04), at(0.50, 0.16), at(0.50, 0.26))
        path.closeSubpath()

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(HEART_COLOR))
        painter.drawPath(path)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 内部：标题
    # ------------------------------------------------------------------ #
    def _draw_title(
            self,
            painter: QPainter,
            target: QRect,
            option: QStyleOptionViewItem,
            index,
    ) -> None:
        title = str(index.data(ItemRole.Title) or "")
        if not title:
            return

        painter.save()
        font = QFont(option.font)
        font.setPixelSize(self._text_pixel_size(target))
        painter.setFont(font)
        metrics = painter.fontMetrics()

        margin = max(MIN_MARGIN, int(round(min(
            target.width(), target.height()) * TEXT_MARGIN_RATIO)))
        height = min(target.height(), metrics.height() + 2 * margin)
        band = QRect(
            target.x(),
            target.y() + target.height() - height,
            target.width(),
            height,
        )
        painter.fillRect(band, QColor(0, 0, 0, 140))
        painter.setPen(QColor(255, 255, 255, 235))
        painter.drawText(
            band.adjusted(margin, 0, -margin, 0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            metrics.elidedText(
                title, Qt.TextElideMode.ElideMiddle,
                max(0, band.width() - 2 * margin)),
        )
        painter.restore()

    # ------------------------------------------------------------------ #
    # 内部：文案
    # ------------------------------------------------------------------ #
    def _days_text(self, days: int) -> str:
        """剩余天数文案（本地化；``<=0`` 表示今天清空）。"""
        if days <= 0:
            return self.tr("Deleted today")
        return self.tr("%1 days left").replace("%1", str(days))


def _clamp_alpha(alpha: int) -> int:
    try:
        value = int(alpha)
    except (TypeError, ValueError):
        return SELECTION_VEIL_ALPHA
    return min(max(value, 0), 255)


def _clamp_ratio(ratio: float) -> float:
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return GRADIENT_RATIO
    return min(max(value, 0.0), 1.0)
