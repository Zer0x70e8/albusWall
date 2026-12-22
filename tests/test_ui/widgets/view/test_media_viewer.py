# test_media_viewer: MediaViewer（原 ImageViewer）的平移限制 / 切换资产复位 / 控件条。

"""``ui.widgets.view.media_viewer`` 的四组行为：

1. **平移**：任何情况下都能移动内容（小图、适应窗口时也行），但内容被移出
   画面时视口里必须还留着 ``MIN_VISIBLE_RATIO`` 的可见比例；
2. **切换资产复位**：换一张图（``set_pixmap``）缩放与偏移一起归零，视图状态
   不跨资产存活；
3. **进度条**：默认内部造一条铺在底部；也可以把外部创建的进度条交进来
   （``reparent=True`` 收编 / ``False`` 只驱动），拆下来时内部造的删掉、
   外部交进来的保留；
4. **音量条**：锚在进度条的音量按钮上方，进按钮出现、都离开就收起。

不在收集期 import 界面包（见 ``tests/test_ui/conftest.py`` 的说明），
视图类一律在用例内 import。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

_SIZE = (400, 300)


def _viewer(qapp, width: int = _SIZE[0], height: int = _SIZE[1]):
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = MediaViewer()
    viewer.resize(width, height)
    return viewer


def _pixmap(width: int, height: int):
    from PySide6.QtGui import QColor, QPixmap

    pixmap = QPixmap(width, height)
    pixmap.fill(QColor(90, 90, 90))
    return pixmap


def _visible_ratio(viewer):
    """内容落在视口里的比例 ``(宽, 高)``（相对视口尺寸）。"""
    rect = viewer.image_rect()
    view = float(viewer.width())
    view_h = float(viewer.height())
    left = max(0.0, rect.left())
    right = min(view, rect.right())
    top = max(0.0, rect.top())
    bottom = min(view_h, rect.bottom())
    return (
        max(0.0, right - left) / view,
        max(0.0, bottom - top) / view_h,
    )


def _drag(viewer, dx: float, dy: float):
    """直接推偏移并夹一次 —— 与鼠标拖动走同一条 ``_clamp_offset``。"""
    from PySide6.QtCore import QPointF

    viewer._offset = viewer.offset() + QPointF(dx, dy)
    viewer._clamp_offset()
    return viewer.offset()


# --------------------------------------------------------------- 平移 ----
def test_a_small_image_can_still_be_dragged(qapp) -> None:
    """图比视口小（改造前 ``max(0, ...)`` 直接夹成 0）也必须拖得动。"""
    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(40, 30))
    assert viewer.offset().x() == 0.0

    offset = _drag(viewer, 60.0, 40.0)

    assert offset.x() > 0.0 and offset.y() > 0.0


def test_dragging_never_pushes_the_content_out_of_sight(qapp) -> None:
    """推很远之后：视口里还剩 ``MIN_VISIBLE_RATIO`` 的可见比例（宽高各算）。"""
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(1000, 1000))

    _drag(viewer, 100000.0, 100000.0)
    ratio_x, ratio_y = _visible_ratio(viewer)

    assert ratio_x == pytest.approx(MediaViewer.MIN_VISIBLE_RATIO, abs=1e-3)
    assert ratio_y == pytest.approx(MediaViewer.MIN_VISIBLE_RATIO, abs=1e-3)


def test_the_visible_floor_holds_on_both_sides(qapp) -> None:
    """往左上也一样（夹的是绝对值，不是只挡右下）。"""
    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(1000, 1000))

    _drag(viewer, -100000.0, -100000.0)

    ratio_x, ratio_y = _visible_ratio(viewer)
    assert ratio_x > 0.0 and ratio_y > 0.0


def test_content_smaller_than_the_floor_stays_fully_inside_the_viewport(qapp) -> None:
    """比可见下限还小的内容：整块必须留在视口里（不能"整块消失"）。

    注意「小」说的是**显示尺寸**：适应窗口会把小图放大到铺满视口，所以要先把
    缩放下限压下去，才有一条真的比 ``MIN_VISIBLE_RATIO`` 还小的内容。
    """
    from PySide6.QtCore import QPointF

    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(20, 20))
    viewer._zoom_to(viewer.MIN_SCALE, QPointF(0.0, 0.0))
    assert viewer.image_rect().width() < viewer.width() * viewer.MIN_VISIBLE_RATIO

    _drag(viewer, 100000.0, 100000.0)

    rect = viewer.image_rect()
    assert rect.left() >= -1e-6
    assert rect.top() >= -1e-6
    assert rect.right() <= viewer.width() + 1e-6
    assert rect.bottom() <= viewer.height() + 1e-6


def test_the_floor_does_not_depend_on_the_zoom(qapp) -> None:
    """放大之后规则不变：仍然只留 ``MIN_VISIBLE_RATIO`` 的可见比例。"""
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(1000, 1000))
    viewer.zoom_actual()

    _drag(viewer, 100000.0, 100000.0)

    ratio_x, _ = _visible_ratio(viewer)
    assert ratio_x == pytest.approx(MediaViewer.MIN_VISIBLE_RATIO, abs=1e-3)


# --------------------------------------------------- 切换资产复位 ----
def test_switching_asset_resets_zoom_and_pan(qapp) -> None:
    """换一张图：缩放回到适应窗口、偏移归零（视图状态不跨资产存活）。"""
    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(1000, 1000))
    viewer.zoom_actual()
    _drag(viewer, 120.0, 90.0)
    assert viewer.offset() != viewer.offset() * 0.0      # 确实动过
    assert viewer.effective_scale != viewer._fit_scale()  # 确实放大过

    viewer.set_pixmap(_pixmap(800, 600))

    assert viewer.offset().x() == 0.0
    assert viewer.offset().y() == 0.0
    assert viewer.effective_scale == pytest.approx(viewer._fit_scale())


def test_clearing_the_view_resets_state_too(qapp) -> None:
    viewer = _viewer(qapp)
    viewer.set_pixmap(_pixmap(1000, 1000))
    viewer.zoom_in()
    _drag(viewer, 50.0, 50.0)

    viewer.clear()

    assert viewer.offset().x() == 0.0
    assert viewer.effective_scale == 1.0


def test_the_old_preserve_state_entry_is_gone() -> None:
    """``replace_pixmap``（保留缩放只换图）已删：它和"换资产就复位"是相反的。"""
    from albuswall.ui.widgets.view.media_viewer import MediaViewer

    assert not hasattr(MediaViewer, "replace_pixmap")


# ------------------------------------------------------- 改名的出口 ----
def test_the_media_viewer_is_exported_under_its_new_name(qapp) -> None:
    """新名字能拿到；旧名字（``ImageViewer``）不再是界面层的出口。"""
    from albuswall.ui import widgets as widget_package
    from albuswall.ui.widgets import MediaViewer

    assert MediaViewer.__name__ == "MediaViewer"
    assert "MediaViewer" in widget_package.__all__
    assert "ImageViewer" not in widget_package.__all__


# --------------------------------------------------------- 进度条 ----
def test_the_default_progress_bar_is_installed_internally(qapp) -> None:
    from albuswall.ui.widgets.view.media_progress_bar import MediaProgressBar

    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()

    assert isinstance(bar, MediaProgressBar)
    assert bar.parentWidget() is viewer
    assert viewer.progress_bar is bar


def test_the_internal_bar_sits_at_the_bottom_and_follows_a_resize(qapp) -> None:
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()
    viewer.set_controls_visible(True)
    # 隐藏的控件收不到 resizeEvent（Qt 攒着，等 show 时再发），所以真的显示出来
    viewer.show()
    qapp.processEvents()

    assert bar.geometry().bottom() <= viewer.height()
    assert bar.geometry().left() > 0
    bottom_before = bar.geometry().bottom()

    viewer.resize(640, 480)
    qapp.processEvents()
    assert bar.geometry().bottom() > bottom_before
    assert bar.geometry().bottom() <= viewer.height()
    viewer.close()


def test_controls_visible_toggles_the_bar(qapp) -> None:
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()

    assert not viewer.controls_visible()
    assert bar.isHidden()

    viewer.set_controls_visible(True)
    assert viewer.controls_visible()
    assert not bar.isHidden()

    viewer.set_controls_visible(False)
    assert bar.isHidden()


def test_an_external_bar_can_be_adopted(qapp) -> None:
    """``reparent=True``（默认）：照 Qt 的做法收为子控件、由这层摆放。"""
    from PySide6.QtWidgets import QWidget

    viewer = _viewer(qapp)
    external = QWidget()
    external.resize(200, 28)

    returned = viewer.set_progress_bar(external)

    assert returned is external
    assert external.parentWidget() is viewer
    assert viewer.progress_bar is external


def test_an_external_bar_can_keep_its_own_home(qapp) -> None:
    """``reparent=False``：进度条被别的层挡住时，宿主自己装在别处，这层只驱动。"""
    from PySide6.QtWidgets import QWidget

    viewer = _viewer(qapp)
    host = QWidget()
    external = QWidget(host)
    external.setGeometry(11, 22, 200, 28)

    viewer.set_progress_bar(external, reparent=False)

    assert external.parentWidget() is host
    assert external.geometry().getRect() == (11, 22, 200, 28)


def test_replacing_the_bar_keeps_an_external_one_alive(qapp) -> None:
    """换下来的时候：内部造的删掉，外部交进来的只解绑（不删、不隐藏）。"""
    from PySide6.QtWidgets import QWidget

    viewer = _viewer(qapp)
    external = QWidget(viewer)
    viewer.set_progress_bar(external)
    viewer.set_progress_bar()                       # 换回内部默认那条

    assert viewer.progress_bar is not external
    assert external.parentWidget() is viewer        # 还在，只是不归它管了


def test_replacing_a_bar_leaves_the_host_connections_alone(qapp) -> None:
    """拆进度条只断**这层自己连的**：宿主连在外部进度条上的槽不能被顺手删掉。"""
    from PySide6.QtWidgets import QWidget

    from albuswall.ui.widgets.view.media_progress_bar import MediaProgressBar

    viewer = _viewer(qapp)
    host = QWidget()
    external = MediaProgressBar(host)
    host_seen: list[float] = []
    external.seek_requested.connect(host_seen.append)

    viewer.set_progress_bar(external, reparent=False)
    viewer.set_progress_bar()                      # 换回内部默认那条
    external.seek_requested.emit(0.5)

    assert host_seen == [0.5]


def test_a_non_widget_bar_is_refused(qapp) -> None:
    viewer = _viewer(qapp)
    with pytest.raises(TypeError):
        viewer.set_progress_bar("not a widget")


def test_progress_position_is_pushed_to_the_bar(qapp) -> None:
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()

    viewer.set_position(0.4)

    assert bar.position() == pytest.approx(0.4)
    assert viewer.position() == pytest.approx(0.4)


def test_a_new_bar_starts_with_the_state_already_held(qapp) -> None:
    """换进度条不是"进度归零"：状态存在视图上，新装上来就对。"""
    viewer = _viewer(qapp)
    viewer.set_position(0.7)
    viewer.set_muted(True)

    bar = viewer.set_progress_bar()

    assert bar.position() == pytest.approx(0.7)
    assert bar.is_muted()


def test_the_bar_seek_intent_is_re_emitted(qapp) -> None:
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()
    seen: list[float] = []
    viewer.seek_requested.connect(seen.append)

    bar.seek_requested.emit(0.25)

    assert seen == [pytest.approx(0.25)]


def test_the_volume_button_intent_is_re_emitted_and_remembered(qapp) -> None:
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()
    seen: list[bool] = []
    viewer.mute_toggled.connect(seen.append)

    bar.volume_button.click()

    assert seen == [True]
    assert viewer.is_muted()


# --------------------------------------------------------- 音量条 ----
def test_the_volume_bar_anchors_on_the_volume_button(qapp) -> None:
    """音量条浮在音量按钮上方（在所在窗口的坐标系里），不是布局的一环。"""
    viewer = _viewer(qapp)
    bar = viewer.set_progress_bar()
    viewer.set_controls_visible(True)
    viewer.show()

    assert viewer.show_volume_bar()
    volume_bar = viewer.volume_bar
    button = bar.volume_button
    button_top_left = button.mapToGlobal(button.rect().topLeft())
    volume_top_left = volume_bar.mapToGlobal(volume_bar.rect().topLeft())

    assert volume_bar.isVisible()
    assert volume_top_left.y() < button_top_left.y()      # 在按钮上方
    centered = (
        volume_top_left.x() + volume_bar.width() / 2.0)
    assert centered == pytest.approx(
        button_top_left.x() + button.width() / 2.0, abs=2.0)
    viewer.close()


def test_the_volume_bar_follows_the_pushed_volume(qapp) -> None:
    viewer = _viewer(qapp)
    viewer.set_progress_bar()

    viewer.set_volume(0.3)

    assert viewer.volume() == pytest.approx(0.3)
    assert viewer.volume_bar.volume() == pytest.approx(0.3)


def test_hiding_controls_hides_the_volume_bar(qapp) -> None:
    viewer = _viewer(qapp)
    viewer.set_progress_bar()
    viewer.set_controls_visible(True)
    viewer.show()
    viewer.show_volume_bar()

    viewer.set_controls_visible(False)

    assert not viewer.volume_bar_visible()
    viewer.close()


def test_no_volume_bar_without_a_progress_bar(qapp) -> None:
    """没有进度条（也就没有音量按钮）时不显示音量条。"""
    viewer = _viewer(qapp)

    assert not viewer.show_volume_bar()
    assert not viewer.volume_bar_visible()
