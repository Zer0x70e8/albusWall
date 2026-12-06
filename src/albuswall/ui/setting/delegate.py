#
"""设置行的**绘制**（v1，已停用）：一行 = 名字 + 当前值 + 一行灰色注解。

⚠️ **本模块不再被任何地方引用** —— 设置页已换成
:class:`~albuswall.ui.widgets.delegate.dual_render_delegate.GridTable` 的栅格
委托（行换算见 :mod:`albuswall.ui.setting.rows` / :mod:`albuswall.ui.setting.kinds`），
气泡式手绘的这一版只在「两行纯文本」那一代用过。保留它是因为这一版把"为什么
自己画、颜色取自哪档主题"的理由写全了；确认新表格稳定后可以直接删掉本文件。

为什么当时自己画
================

表单要的是"左边名字、右边值、下面一行灰字"，而 ``QStyledItemDelegate``
默认只有一行文本；给每个条目塞一个 ``QWidget``（``setIndexWidget``）在几百
行时会拖慢滚动。这里按需画两行文字：一次 ``paint()`` 里三块文本，零子控件。

段标题行也在这里画（一条分隔线 + 段名 + 命中条数），它不可选中，只是视觉分组。

颜色全部取自主题里"深灰面板"那一档（与 ``main_window.qss`` 里 ``#Setting*``
那组规则同色系）——委托画的是像素，QSS 管不到，所以这里的常量就是那一份
主题色的镜像。
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
)

from .model import EntryRole, HeaderCountRole, HeaderRole, SettingEntry

__all__ = ["SettingRowDelegate"]

#: 设置项行高（像素）：两行文本 + 上下留白。
ROW_HEIGHT = 48
#: 段标题行高。
HEADER_HEIGHT = 30
#: 内容区左右留白。
H_MARGIN = 14
#: 设置项的上下留白。
V_MARGIN = 6

_TEXT = QColor(238, 238, 238)
_DIM = QColor(178, 178, 178, 225)
_FAINT = QColor(150, 150, 150, 180)
_ACCENT = QColor(120, 200, 255)
_WARNING = QColor(255, 205, 120)
_SELECTED = QColor(0, 122, 255, 90)
_HOVER = QColor(255, 255, 255, 18)
_SEPARATOR = QColor(255, 255, 255, 28)

#: 值 / 注解用等宽字体族（一行里对齐的是数据的形状，不是排版效果）。
_MONO_FAMILIES = ["monospace", "Menlo", "Consolas", "DejaVu Sans Mono"]


class SettingRowDelegate(QStyledItemDelegate):
    """把一条 :class:`SettingEntry` 画成表单行。"""

    # ------------------------------------------------------------------ #
    # 尺寸
    # ------------------------------------------------------------------ #
    def sizeHint(  # noqa: N802 - Qt 命名
            self, option: QStyleOptionViewItem, index: QModelIndex,
    ) -> QSize:
        height = HEADER_HEIGHT if index.data(HeaderRole) else ROW_HEIGHT
        return QSize(option.rect.width(), height)

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paint(
            self,
            painter: QPainter,
            option: QStyleOptionViewItem,
            index: QModelIndex,
    ) -> None:
        painter.save()
        try:
            if index.data(HeaderRole):
                self._paint_header(painter, option, index)
            else:
                entry = index.data(EntryRole)
                if isinstance(entry, SettingEntry):
                    self._paint_entry(painter, option, entry)
        finally:
            painter.restore()

    # -- 段标题 ---------------------------------------------------------
    @staticmethod
    def _paint_header(
            painter: QPainter,
            option: QStyleOptionViewItem,
            index: QModelIndex,
    ) -> None:
        rect: QRect = option.rect
        text_rect = rect.adjusted(H_MARGIN, 0, -H_MARGIN, 0)

        font = QFont(painter.font())
        font.setBold(True)
        font.setPointSizeF(max(7.5, font.pointSizeF() * 0.95))
        painter.setFont(font)
        painter.setPen(_DIM)

        metrics = QFontMetrics(font)
        title = str(index.data(Qt.ItemDataRole.DisplayRole) or "").upper()
        count = str(index.data(HeaderCountRole) or "")
        count_width = metrics.horizontalAdvance(count) + 8
        title_width = max(0, text_rect.width() - count_width)
        painter.drawText(
            QRect(text_rect.left(), text_rect.top(), title_width, text_rect.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            metrics.elidedText(title, Qt.TextElideMode.ElideRight, title_width),
        )
        if count:
            painter.setPen(_FAINT)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignRight
                             | Qt.AlignmentFlag.AlignVCenter, count)

        painter.setPen(_SEPARATOR)
        painter.drawLine(
            rect.left() + H_MARGIN, rect.bottom(),
            rect.right() - H_MARGIN, rect.bottom(),
        )

    # -- 一行设置项 -----------------------------------------------------
    @staticmethod
    def _paint_entry(
            painter: QPainter,
            option: QStyleOptionViewItem,
            entry: SettingEntry,
    ) -> None:
        rect: QRect = option.rect
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(rect, _SELECTED)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(rect, _HOVER)

        content = rect.adjusted(H_MARGIN, V_MARGIN, -H_MARGIN, -V_MARGIN)
        base_font = QFont(painter.font())
        name_font = QFont(base_font)
        name_font.setBold(True)
        value_font = QFont(base_font)
        value_font.setFamilies(_MONO_FAMILIES)
        name_metrics = QFontMetrics(name_font)
        value_metrics = QFontMetrics(value_font)

        # 第一行：名字（左）+ 当前值（右，等宽，最多占一半宽度）
        line_one = QRect(content.left(), content.top(),
                         content.width(), name_metrics.height())
        value_text = entry.value_text
        value_width = min(
            value_metrics.horizontalAdvance(value_text) + 4,
            int(content.width() * 0.55),
        )
        value_rect = QRect(line_one.right() - value_width + 1, line_one.top(),
                           value_width, line_one.height())
        name_rect = QRect(line_one.left(), line_one.top(),
                          max(0, value_rect.left() - line_one.left() - 12),
                          line_one.height())

        painter.setFont(name_font)
        painter.setPen(_TEXT if entry.loaded else _FAINT)
        painter.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            name_metrics.elidedText(entry.name, Qt.TextElideMode.ElideMiddle,
                                    name_rect.width()),
        )

        painter.setFont(value_font)
        painter.setPen(_ACCENT if entry.dirty else _TEXT)
        painter.drawText(
            value_rect,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            value_metrics.elidedText(value_text, Qt.TextElideMode.ElideLeft,
                                     value_rect.width()),
        )

        # 第二行：类型 · 文件 · 状态（灰字）
        meta = _meta_text(entry)
        if meta:
            meta_rect = QRect(content.left(), line_one.bottom() + 2,
                              content.width(), content.bottom() - line_one.bottom() - 1)
            meta_font = QFont(base_font)
            meta_font.setPointSizeF(max(7.0, base_font.pointSizeF() * 0.85))
            painter.setFont(meta_font)
            painter.setPen(_WARNING if entry.dirty else _DIM)
            painter.drawText(
                meta_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                QFontMetrics(meta_font).elidedText(
                    meta, Qt.TextElideMode.ElideRight, meta_rect.width()),
            )


def _meta_text(entry: SettingEntry) -> str:
    """一行注解：类型 / 文件 / 状态，以及"默认值是什么"。"""
    parts = [part for part in (entry.type_name, entry.file) if part]
    if entry.dirty:
        parts.append("unsaved")
    elif not entry.loaded:
        parts.append("default")
    if (entry.has_default and entry.default_text
            and entry.default_text != entry.value_text):
        parts.append(f"default: {entry.default_text}")
    return " · ".join(parts)
