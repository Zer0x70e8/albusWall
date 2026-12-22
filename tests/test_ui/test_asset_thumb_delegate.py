# test_asset_thumb_delegate: 缩略图格子的绘制契约（软删渐变 / 收藏爱心）。

"""钉住 :class:`~albuswall.ui.delegate.AssetThumbDelegate` 的三条新规则：

1. **软删**格子：底部 20% 是灰的、往上到 80% 高度处 alpha 归零（压暗渐变压在
   缩略图上），剩余天数**居中**；
2. **普通**格子：一点渐变都不压 —— 缩略图原样透出来（"渐变不要总是绘制"）；
3. **收藏**格子：左下角画爱心，图标来自随包资源
   ``resources/themes/default/icons/favorite_icon.svg``；资源不可用时退回矢量
   手绘，绝不出现"已收藏却什么都没画"。

判定方式是**抓图采样**：纯白缩略图 → 直接看某点的颜色就够，不需要真窗口
（离屏 ``QApplication`` 就位即可，见 ``tests/test_ui/conftest.py``）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 一格抓图的边长（含左右留白）。
CELL = 128


@pytest.fixture
def model(qapp):
    """四个格子：普通 / 收藏 / 软删 / 软删且收藏。"""
    from albuswall.ui.model import AssetEntry, AssetGridModel

    def white() -> QPixmap:
        pixmap = QPixmap(CELL, CELL)
        pixmap.fill(QColor(255, 255, 255))
        return pixmap

    grid = AssetGridModel()
    grid.set_entries([
        AssetEntry(uuid="plain", pixmap=white(), favorite=False),
        AssetEntry(uuid="fav", pixmap=white(), favorite=True),
        AssetEntry(uuid="deleted", pixmap=white(), deleted=True, days_left=12),
        AssetEntry(uuid="both", pixmap=white(), favorite=True,
                   deleted=True, days_left=0),
    ])
    return grid


@pytest.fixture
def delegate(qapp):
    from albuswall.ui.delegate import AssetThumbDelegate

    return AssetThumbDelegate(padding=0, radius=0)


def _grab(delegate, model, row: int) -> QPixmap:
    """把第 ``row`` 格画进一张透明底的抓图里。"""
    canvas = QPixmap(CELL, CELL)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, CELL, CELL)
    delegate.paint(painter, option, model.index(row, 0))
    painter.end()
    return canvas


def _rgb(pixmap: QPixmap, fx: float, fy: float) -> tuple[int, int, int]:
    color = pixmap.toImage().pixelColor(
        int(CELL * fx), min(CELL - 1, int(CELL * fy)))
    return (color.red(), color.green(), color.blue())


def _redish(pixmap: QPixmap) -> int:
    """左下角那一片里"红"的像素数（爱心）。"""
    image = pixmap.toImage()
    count = 0
    for x in range(0, CELL // 4):
        for y in range(CELL - CELL // 4, CELL):
            color = image.pixelColor(x, y)
            if color.red() > 120 and color.green() < 130 and color.blue() < 130:
                count += 1
    return count


# --------------------------------------------------------------------------- #
# 软删：底部渐变压暗 + 居中倒计时
# --------------------------------------------------------------------------- #
def test_deleted_cell_is_darkened_only_at_the_bottom(delegate, model) -> None:
    shot = _grab(delegate, model, 2)

    bottom = _rgb(shot, 0.5, 0.98)
    assert bottom != (255, 255, 255), "底部 20% 应该压上灰色渐变"

    # 80% 高度往上 alpha 归零 → 仍是原图的白
    assert _rgb(shot, 0.5, 0.6) == (255, 255, 255)
    assert _rgb(shot, 0.5, 0.79) == (255, 255, 255)
    assert _rgb(shot, 0.5, 0.05) == (255, 255, 255)


def test_plain_cell_paints_no_gradient_at_all(delegate, model) -> None:
    shot = _grab(delegate, model, 0)

    for fy in (0.05, 0.5, 0.8, 0.98):
        assert _rgb(shot, 0.5, fy) == (255, 255, 255), (
            f"普通格子在 {fy:.0%} 处被压暗了 —— 渐变不该总是绘制")


def test_deleted_countdown_sits_at_the_bottom_centre(delegate, model, qapp) -> None:
    """倒计时贴在格子的**底部、水平居中**（不是压在中间）。"""
    from albuswall.ui.model import AssetEntry, AssetGridModel

    with_text = _grab(delegate, model, 2)

    # 同一格子，只是不给天数 → 只剩渐变，方便把"字"单独抠出来
    pixmap = QPixmap(CELL, CELL)
    pixmap.fill(QColor(255, 255, 255))
    plain = AssetGridModel()
    plain.set_entries([AssetEntry(uuid="d", pixmap=pixmap, deleted=True)])
    gradient_only = _grab(delegate, plain, 0)

    a = with_text.toImage()
    b = gradient_only.toImage()
    diff = [
        (x, y)
        for y in range(CELL)
        for x in range(CELL)
        if a.pixelColor(x, y) != b.pixelColor(x, y)
    ]
    assert diff, "给了天数就应该有文案"

    top = min(y for _, y in diff)
    left = min(x for x, _ in diff)
    right = max(x for x, _ in diff)

    assert top >= CELL * 0.7, "文案必须落在格子下半部分"
    # 水平居中：字块的中心与格子中线对齐（允许几个像素的取整误差）
    assert abs((left + right) / 2 - (CELL - 1) / 2) <= CELL * 0.08


def test_deleted_gradient_is_easy_to_see(delegate, model) -> None:
    """渐变要压得够明显（最深处远比缩略图暗）。"""
    shot = _grab(delegate, model, 2)
    bottom = _rgb(shot, 0.5, 0.99)
    assert max(bottom) < 110, f"底部压暗不够明显：{bottom}"


def test_deleted_and_favourite_show_both_markers(delegate, model) -> None:
    """软删与收藏是两条独立判断：回收站里的收藏同时有倒计时和爱心。"""
    shot = _grab(delegate, model, 3)

    assert _rgb(shot, 0.5, 0.99) != (255, 255, 255), "软删格子要压渐变"
    assert _redish(shot) > 0, "收藏的软删格子也要看得见爱心"


# --------------------------------------------------------------------------- #
# 相对大小：格子变大 / 变小，字和图标跟着等比缩放
# --------------------------------------------------------------------------- #
def _scaled_delegate():
    from albuswall.ui.delegate import AssetThumbDelegate

    return AssetThumbDelegate(padding=0, radius=0)


def _grab_at(delegate, model, row: int, edge: int) -> QPixmap:
    canvas = QPixmap(edge, edge)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, edge, edge)
    delegate.paint(painter, option, model.index(row, 0))
    painter.end()
    return canvas


def _band_ratio(pixmap: QPixmap, edge: int) -> float:
    """渐变带（底部非白像素）占格子高度的比例。"""
    image = pixmap.toImage()
    middle = edge // 2
    top = edge
    for y in range(edge - 1, -1, -1):
        if image.pixelColor(middle, y).getRgb()[:3] == (255, 255, 255):
            break
        top = y
    return (edge - top) / edge


def _heart_ratio(pixmap: QPixmap, edge: int) -> float:
    """爱心外接方框的边长占格子短边的比例。"""
    image = pixmap.toImage()
    xs = [
        x
        for x in range(edge // 2)
        for y in range(edge // 2, edge)
        if image.pixelColor(x, y).red() > 120
        and image.pixelColor(x, y).green() < 140
        and image.pixelColor(x, y).blue() < 140
    ]
    if not xs:
        return 0.0
    return (max(xs) - min(xs) + 1) / edge


@pytest.mark.parametrize("edge", [96, 192, 384])
def test_gradient_height_keeps_its_ratio(qapp, model, edge) -> None:
    from albuswall.ui.delegate.asset_thumb_delegate import GRADIENT_RATIO

    delegate = _scaled_delegate()
    shot = _grab_at(delegate, model, 2, edge)
    assert _band_ratio(shot, edge) == pytest.approx(GRADIENT_RATIO, abs=0.05)


@pytest.mark.parametrize("edge", [96, 192, 384])
def test_heart_keeps_its_relative_size(qapp, model, edge) -> None:
    """爱心在同一比例上跟着格子缩放（苹果风格的"小角标"，不抢照片）。"""
    from albuswall.ui.delegate.asset_thumb_delegate import ICON_RATIO

    delegate = _scaled_delegate()
    shot = _grab_at(delegate, model, 1, edge)
    assert _heart_ratio(shot, edge) == pytest.approx(ICON_RATIO, abs=0.03)


def test_badges_stay_small_relative_to_the_cell(qapp, model) -> None:
    """字号 / 图标都是"小角标"的量级（按苹果相册的口径收敛过）。"""
    from albuswall.ui.delegate.asset_thumb_delegate import (
        ICON_RATIO,
        TEXT_SIZE_RATIO,
    )

    assert TEXT_SIZE_RATIO <= 0.09, "倒计时是小字辅助信息，不该占满格子"
    assert ICON_RATIO <= 0.10, "爱心是小角标，不该压过缩略图"

    delegate = _scaled_delegate()
    # 128px 的格子上：字 ≈ 10px、爱心 ≈ 11px
    assert delegate._text_pixel_size(QRect(0, 0, CELL, CELL)) <= 11
    assert delegate._icon_ratio * CELL <= 12


# --------------------------------------------------------------------------- #
# 收藏：左下角爱心，图标来自随包资源
# --------------------------------------------------------------------------- #
def test_favourite_draws_a_heart_in_the_bottom_left(delegate, model) -> None:
    shot = _grab(delegate, model, 1)

    assert _redish(shot) > 0, "已收藏的格子左下角要有爱心"
    # 右下角不该有东西（爱心只在左下角）
    image = shot.toImage()
    assert image.pixelColor(CELL - 4, CELL - 4).getRgb()[0] == 255


def test_favourite_icon_comes_from_the_packaged_theme(delegate) -> None:
    """默认图标就是资源里那张 ``favorite_icon.svg``。"""
    from albuswall.resources import get
    from albuswall.ui.delegate.asset_thumb_delegate import FAVORITE_ICON_FILE

    assert (get("theme") / "icons" / FAVORITE_ICON_FILE).is_file()

    icon = delegate.favorite_icon()
    assert icon is not None and not icon.isNull()


def test_missing_resource_still_draws_a_heart(qapp, model) -> None:
    """资源图标不可用（或主题没配好）时退回矢量手绘，不留空。"""
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0)
    delegate._resource_icon_loaded = True     # noqa: SLF001 - 模拟资源缺失
    delegate._resource_icon = None            # noqa: SLF001
    assert delegate.favorite_icon() is None

    assert _redish(_grab(delegate, model, 1)) > 0


def test_explicit_icon_wins_over_the_resource(qapp, model) -> None:
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0)
    loud = QPixmap(18, 18)
    loud.fill(QColor(0, 200, 0))
    delegate.set_favorite_icon(loud)

    shot = _grab(delegate, model, 1)
    image = shot.toImage()
    greens = sum(
        1
        for x in range(CELL // 4)
        for y in range(CELL - CELL // 4, CELL)
        if image.pixelColor(x, y).green() > 150
        and image.pixelColor(x, y).red() < 120
    )
    assert greens > 0, "显式装上的图标应该盖过随包资源"
    assert _redish(shot) == 0


# --------------------------------------------------------------------------- #
# 未知状态
# --------------------------------------------------------------------------- #
def test_unknown_state_paints_nothing(qapp) -> None:
    """``None`` = 状态未知：不压渐变、不画爱心。"""
    from albuswall.ui.delegate import AssetThumbDelegate
    from albuswall.ui.model import AssetEntry, AssetGridModel

    pixmap = QPixmap(CELL, CELL)
    pixmap.fill(QColor(255, 255, 255))
    grid = AssetGridModel()
    grid.set_entries([AssetEntry(uuid="unknown", pixmap=pixmap)])

    delegate = AssetThumbDelegate(padding=0, radius=0)
    shot = _grab(delegate, grid, 0)

    assert _rgb(shot, 0.5, 0.98) == (255, 255, 255)
    assert _redish(shot) == 0


def test_gradient_ratio_is_configurable(qapp, model) -> None:
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0, gradient_ratio=0.5)
    shot = _grab(delegate, model, 2)

    assert delegate.gradient_ratio() == pytest.approx(0.5)
    assert _rgb(shot, 0.5, 0.55) != (255, 255, 255), "比例放大后压暗范围跟着变"


# --------------------------------------------------------------------------- #
# 选中 / 焦点：一层几乎透明的白色蒙版（不是描边，也不走样式表的蓝底）
# --------------------------------------------------------------------------- #
def _paint_state(delegate, model, flags, edge: int = CELL) -> QPixmap:
    canvas = QPixmap(edge, edge)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, edge, edge)
    if flags:
        option.state |= QStyle.StateFlag(flags)
    delegate.paint(painter, option, model.index(0, 0))
    painter.end()
    return canvas


def test_selected_cell_gets_a_nearly_transparent_white_veil(
        qapp, model, delegate) -> None:
    """选中 = 整格压一层薄白，边缘不再是蓝色描边。"""
    shot = _paint_state(delegate, model, QStyle.StateFlag.State_Selected)
    image = shot.toImage()

    # 边缘与中心都被提亮（白蒙版压在原图的白上仍偏亮，关键是**不能有蓝色**）
    for x, y in ((1, CELL // 2), (CELL // 2, 1), (CELL // 2, CELL // 2)):
        pixel = image.pixelColor(x, y)
        assert pixel.red() == pixel.green() == pixel.blue(), (
            f"选中的格子不该再出现彩色描边：{pixel.getRgb()}")


def test_selection_veil_does_not_overflow_the_cell(qapp, model, delegate) -> None:
    """蒙版严格止于格子边界（样式表那层蓝底会按 item 矩形多铺一截）。"""
    canvas = QPixmap(CELL, CELL)
    canvas.fill(QColor(0, 0, 0, 0))

    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, CELL, CELL)
    option.state |= QStyle.StateFlag.State_Selected
    delegate.paint(painter, option, model.index(0, 0))
    painter.end()

    # 画布比格子大一圈时，格子之外的像素必须一点没动
    bigger = QPixmap(CELL + 40, CELL + 40)
    bigger.fill(QColor(0, 0, 0, 0))
    painter = QPainter(bigger)
    option = QStyleOptionViewItem()
    option.rect = QRect(20, 20, CELL, CELL)
    option.state |= QStyle.StateFlag.State_Selected
    delegate.paint(painter, option, model.index(0, 0))
    painter.end()

    image = bigger.toImage()
    assert image.pixelColor(20, 5).getRgb()[3] == 0, "格子上方不该被蒙版波及"
    assert image.pixelColor(20, CELL + 25).getRgb()[3] == 0, "格子下方不该被蒙版波及"


def test_selection_veil_alpha_is_configurable(qapp, model) -> None:
    from albuswall.ui.delegate import AssetThumbDelegate

    faint = AssetThumbDelegate(padding=0, radius=0, selection_alpha=0)
    assert _paint_state(faint, model, QStyle.StateFlag.State_Selected) \
        .toImage().pixelColor(CELL // 2, CELL // 2).getRgb()[:3] == (255, 255, 255)

    strong = AssetThumbDelegate(padding=0, radius=0, selection_alpha=120)
    image = _paint_state(strong, model, QStyle.StateFlag.State_Selected).toImage()
    # 用深色缩略图才看得出蒙版：这里换个黑底再画一次
    from albuswall.ui.model import AssetEntry, AssetGridModel

    dark = QPixmap(CELL, CELL)
    dark.fill(QColor(0, 0, 0))
    grid = AssetGridModel()
    grid.set_entries([AssetEntry(uuid="dark", pixmap=dark)])
    lit = _paint_state(strong, grid, QStyle.StateFlag.State_Selected).toImage()
    assert lit.pixelColor(CELL // 2, CELL // 2).red() > 60, "蒙版应该把暗图提亮"
    assert image is not None


def test_highlight_can_be_switched_off(qapp, model) -> None:
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0, show_highlight=False)
    shot = _paint_state(delegate, model, QStyle.StateFlag.State_Selected)

    assert shot.toImage().pixelColor(CELL // 2, CELL // 2).getRgb()[:3] == (
        255, 255, 255)


def test_focus_alone_draws_a_fainter_veil(qapp) -> None:
    """没选中、只有键盘光标时蒙版更淡 —— 同样是薄白，不是描边。"""
    from albuswall.ui.delegate.asset_thumb_delegate import (
        FOCUS_VEIL_ALPHA,
        SELECTION_VEIL_ALPHA,
    )
    from albuswall.ui.delegate import AssetThumbDelegate
    from albuswall.ui.model import AssetEntry, AssetGridModel

    assert 0 < FOCUS_VEIL_ALPHA < SELECTION_VEIL_ALPHA < 80

    dark = QPixmap(CELL, CELL)
    dark.fill(QColor(0, 0, 0))
    grid = AssetGridModel()
    grid.set_entries([AssetEntry(uuid="dark", pixmap=dark)])
    delegate = AssetThumbDelegate(padding=0, radius=0)

    def level(flags) -> int:
        return _paint_state(delegate, grid, flags).toImage() \
            .pixelColor(CELL // 2, CELL // 2).red()

    plain = level(0)
    focused = level(QStyle.StateFlag.State_HasFocus)
    selected = level(QStyle.StateFlag.State_Selected)

    assert plain == 0
    assert plain < focused < selected, "焦点比选中的蒙版更淡，二者都提亮暗图"


# ===========================================================================
# 无图占位：只有"这类资产没有缩略图"才画，画面由 PlaceholderStyle 决定
# ===========================================================================
def _placeholder_cell(delegate, model, row: int) -> QPixmap:
    """抓一格（背景透明）—— 用来数"到底画了东西没有"。"""
    canvas = QPixmap(CELL, CELL)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, CELL, CELL)
    delegate.paint(painter, option, model.index(row, 0))
    painter.end()
    return canvas


def _painted_pixels(pixmap: QPixmap) -> int:
    """不透明像素数（0 = 这一格什么都没画）。"""
    image = pixmap.toImage()
    return sum(
        1
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() > 0
    )


@pytest.fixture
def placeholder_model(qapp):
    """两格都没有缩略图：一格是视频（有类型），一格还不知道类型。"""
    from albuswall.ui.model import AssetEntry, AssetGridModel

    grid = AssetGridModel()
    grid.set_entries([
        AssetEntry(uuid="video", title="clip.mp4", media_kind="video"),
        # 还没有类型 = "这条能出缩略图，只是还没好" → 不该画占位
        AssetEntry(uuid="pending", title="photo.png"),
    ])
    return grid


def test_a_known_kind_without_a_thumbnail_draws_the_placeholder(
        qapp, placeholder_model) -> None:
    """视频格子没有缩略图 → 画占位（默认：哭脸的媒体文件 + 文案）。"""
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0)
    shot = _placeholder_cell(delegate, placeholder_model, 0)

    assert _painted_pixels(shot) > 0, "有类型却没缩略图的格子必须画占位"


def test_an_unknown_kind_draws_nothing(qapp, placeholder_model) -> None:
    """``MediaKind`` 为 ``None``（还没查过类型）→ 一格都不画，保持空白。"""
    from albuswall.ui.delegate import AssetThumbDelegate

    delegate = AssetThumbDelegate(padding=0, radius=0)
    shot = _placeholder_cell(delegate, placeholder_model, 1)

    assert _painted_pixels(shot) == 0, \
        "「还没加载」与「类型不支持」必须画成两个样子"


def test_the_placeholder_style_can_be_turned_off(qapp, placeholder_model) -> None:
    """两条配置都留空（图标 + 文案）→ 关掉占位，回到一片空白。"""
    from albuswall.ui.delegate import AssetThumbDelegate
    from albuswall.ui.utils.media_placeholder import PlaceholderStyle

    delegate = AssetThumbDelegate(padding=0, radius=0)
    delegate.set_placeholder_style(PlaceholderStyle(icon="", text=""))

    assert delegate.placeholder_style().enabled is False
    assert _painted_pixels(_placeholder_cell(delegate, placeholder_model, 0)) == 0


def test_the_placeholder_icon_is_drawn_from_the_pushed_style(
        qapp, placeholder_model) -> None:
    """presenter 推来图标路径 → 委托画它（默认就是随包那张哭脸 SVG）。"""
    from albuswall.resources import get
    from albuswall.ui.delegate import AssetThumbDelegate
    from albuswall.ui.utils.media_placeholder import PlaceholderStyle

    icon = str(get("theme") / "icons" / "unsupported_media_icon.svg")
    delegate = AssetThumbDelegate(padding=0, radius=0)
    delegate.set_placeholder_style(PlaceholderStyle(icon=icon, text=""))

    shot = _placeholder_cell(delegate, placeholder_model, 0)
    # 图标居中：中心附近必须有像素
    center = shot.toImage().pixelColor(CELL // 2, CELL // 2)
    assert center.alpha() > 0, "图标应该画在格子中间"


def test_an_unreadable_placeholder_icon_falls_back_to_the_caption(
        qapp, placeholder_model) -> None:
    """图标路径写错（解不开）→ 只剩文案，不是整格空白。"""
    from albuswall.ui.delegate import AssetThumbDelegate
    from albuswall.ui.utils.media_placeholder import PlaceholderStyle

    delegate = AssetThumbDelegate(padding=0, radius=0)
    delegate.set_placeholder_style(
        PlaceholderStyle(icon="/nonexistent/nope.svg", text="video"))

    shot = _placeholder_cell(delegate, placeholder_model, 0)
    assert _painted_pixels(shot) > 0
