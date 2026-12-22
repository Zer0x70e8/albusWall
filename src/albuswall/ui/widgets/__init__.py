# -*- coding: utf-8 -*-
"""AlbusWall UI widgets.

Flat public surface: callers never need to know about the physical
``widget`` / ``view`` / ``layout`` split.

    from albuswall.ui.widgets import GridTable, TileView, CloseButton
    from albuswall.ui.widgets import GridSpec              # 一格内的排版描述

Import cost stays minimal: every public name maps to the **exact** module that
defines it, so importing ``TileView`` only imports ``view/tile_view.py``
(and its own dependencies) — never the whole package. The sub-packages are
exposed as well, for callers that want to be explicit about the layer:

    from albuswall.ui.widgets.layout import Grid12Layout
    from albuswall.ui.widgets import view
委托类控件是独立子包（``widget.delegate``）：``GridTable`` 按行布局摆多个
真实控件（说明 label 在左、控件在右），``GridSpec`` 描述一个子部件的位置。

表单类排版是独立子包（``widgets.delegate``）：``GridTable`` 按行布局摆多个
真实控件（说明 label 在左、控件在右），``GridSpec`` 描述一个子部件的位置、
种类与样式变体。

Add a new class: put it in the matching sub-package, list it in that
sub-package's ``_LAZY`` / ``__all__`` **and** in ``_LAZY`` below.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._lazy import install

# ============================================================
# 公开名 -> 定义它的模块（相对本包）。刻意写死，不在 import 时扫描目录：
# 只有真正取用的那个名字对应的模块才会被 import。
# ============================================================
_LAZY: dict[str, str] = {
    # ---- layout ----
    "ColumnLayoutCalculator": "layout.column_layout_calculator",
    "Grid12Layout": "layout.grid12_layout",
    "SearchBarLayoutPlaceholder": "layout.search_bar_layout",
    # ---- view ----
    "ColumnListView": "view.column_list_view",
    "MediaProgressBar": "view.media_progress_bar",
    "MediaViewer": "view.media_viewer",
    "MediaVolumeBar": "view.media_volume_bar",
    "SquareGridView": "view.square_grid",
    "TagChipView": "view.tag_chip_view",
    "TileView": "view.tile_view",
    # ---- widget (primitives) ----
    "CloseButton": "widget.action_buttons",
    "FoldButton": "widget.action_buttons",
    "MaximizeButton": "widget.action_buttons",
    "MinimizeButton": "widget.action_buttons",
    "PinButton": "widget.action_buttons",
    "AnchoredPopup": "widget.anchored_popup",
    "BlurLabel": "widget.blur_overlay_label",
    "CollapsibleGroupBox": "widget.collapsible_group_box",
    "FloatingSearchBar": "widget.floating_search_bar",
    "SearchSuggestionPopup": "widget.floating_search_bar",
    "ImageLoader": "widget.image_loader",
    "PixmapCache": "widget.image_loader",
    "get_cache": "widget.image_loader",
    "get_loader": "widget.image_loader",
    "PassthroughStack": "widget.passthrough_stack_widget",
    "TagChipDelegate": "widget.tag_chip_delegate",
    "MarqueeLabel": "widget.marquee_label",
    "TagLabel": "widget.tag_label",
    # ---- delegate (widgets.delegate 子包) ----
    "DualRenderDelegate": "delegate",
    "GridSpec": "delegate",
    "GridTable": "delegate",
}

#: 顶层子包（按名字导入也行：``from albuswall.ui.widgets import view``）
_SUBPACKAGES: tuple[str, ...] = ("delegate", "layout", "view", "widget")

__all__ = [
    "AnchoredPopup",
    "BlurLabel",
    "CloseButton",
    "CollapsibleGroupBox",
    "ColumnLayoutCalculator",
    "ColumnListView",
    "DualRenderDelegate",
    "GridSpec",
    "GridTable",
    "FloatingSearchBar",
    "FoldButton",
    "Grid12Layout",
    "ImageLoader",
    "MarqueeLabel",
    "MediaProgressBar",
    "MediaViewer",
    "MediaVolumeBar",
    "MaximizeButton",
    "MinimizeButton",
    "PassthroughStack",
    "PinButton",
    "PixmapCache",
    "SearchBarLayoutPlaceholder",
    "SearchSuggestionPopup",
    "SquareGridView",
    "TagChipDelegate",
    "TagChipView",
    "TagLabel",
    "TileView",
    "get_cache",
    "get_loader",
    "layout",
    "view",
    "widget",
]

# ============================================================
# 仅类型检查器 / IDE 可见，运行时不会执行
# ============================================================
if TYPE_CHECKING:  # pragma: no cover
    from . import delegate, layout, view, widget
    from .delegate import DualRenderDelegate, GridSpec, GridTable
    from .layout import (
        ColumnLayoutCalculator,
        Grid12Layout,
        SearchBarLayoutPlaceholder,
    )
    from .view import (
        ColumnListView,
        MediaProgressBar,
        MediaViewer,
        MediaVolumeBar,
        SquareGridView,
        TagChipView,
        TileView,
    )
    from .widget import (
        AnchoredPopup,
        BlurLabel,
        CloseButton,
        CollapsibleGroupBox,
        FloatingSearchBar,
        FoldButton,
        ImageLoader,
        MarqueeLabel,
        MaximizeButton,
        MinimizeButton,
        PassthroughStack,
        PinButton,
        PixmapCache,
        SearchSuggestionPopup,
        TagChipDelegate,
        TagLabel,
        get_cache,
        get_loader,
    )

install(__name__, globals(), _LAZY, _SUBPACKAGES)
