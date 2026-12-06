# test_setting_grid_style: 行的三色 + 控件形态，各只有一个来源。

"""``ui/setting/grid_style.py`` 的契约（含两条踩过的坑）。

用例分两层：调色板 / 样式表的**纯断言**（不画东西，快），以及一次**像素抽查**
（真的把一行画出来，钉住"悬停不要把底铺成不透明"和"选中底只画一层"）。
后者是当初的 bug 现场：悬停行是一块不透明的 ``(247,247,247)``、选中行被两层
55% 的蓝叠成 80% —— 整行内容看起来被背景盖掉了。
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QPalette

from albuswall.ui.setting.grid_style import (
    GRID_QSS,
    ROW_HOVER,
    ROW_PLAIN,
    ROW_SELECTED,
    SELECTION_ALPHA,
    SELECTION_COLOR,
    SELECTION_COVERAGE,
    SELECTION_LAYERS,
    TEXT,
    row_palette,
)
from albuswall.ui.setting.view import SettingView

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

#: 悬停底最多能有多实：再高就会把文字压下去（当初的默认值是 247）。
HOVER_ALPHA_LIMIT = 60
#: 选中底是两层 20% 的蓝（≈ 36%，alpha 90 上下）；主题那条 55% 叠两层是 203。
SELECTED_ALPHA_LIMIT = 150


# ===========================================================================
# 调色板：普通 / 悬停 / 选中
# ===========================================================================
def test_the_plain_row_is_transparent(qapp):
    """普通行不铺底：页面面板的渐变透出来。"""
    assert row_palette().color(QPalette.ColorRole.Base).alpha() == ROW_PLAIN.alpha() == 0


def test_the_hover_row_is_a_faint_white_not_an_opaque_panel(qapp):
    """悬停底必须半透明 —— 不透明的话近白色的文字就看不见了。"""
    hover = row_palette().color(QPalette.ColorRole.AlternateBase)

    assert hover.alpha() == ROW_HOVER.alpha()
    assert 0 < hover.alpha() <= HOVER_ALPHA_LIMIT


def test_the_selected_background_is_left_to_the_stylesheet(qapp):
    """调色板不掺和选中底：它只认 ``SELECTION_COLOR`` 那一条。"""
    assert row_palette().color(QPalette.ColorRole.Highlight).alpha() == 0
    assert ROW_SELECTED.alpha() == 0


def test_the_text_roles_are_light_and_opaque(qapp):
    palette = row_palette()

    for role in (
        QPalette.ColorRole.Text,
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.ButtonText,
    ):
        color = palette.color(role)
        assert color.red() == TEXT.red()
        assert color.alpha() > 200


def test_row_palette_keeps_the_roles_it_does_not_own(qapp):
    """其余角色沿用传进来的调色板（主题的滚动条、按钮之类还要用）。"""
    base = QPalette()
    base.setColor(QPalette.ColorRole.ToolTipBase, TEXT)

    assert row_palette(base).color(QPalette.ColorRole.ToolTipBase) == TEXT


# ===========================================================================
# 样式表：选中底只声明一次，值控件的文字色显式给
# ===========================================================================
def test_the_selection_alpha_is_solved_for_the_layer_count():
    """选中底会被画 ``SELECTION_LAYERS`` 遍：声明的 alpha 要按这个反解。"""
    expected = 1 - (1 - SELECTION_COVERAGE) ** (1 / SELECTION_LAYERS)
    assert SELECTION_ALPHA == pytest.approx(expected)
    assert 0 < SELECTION_ALPHA < SELECTION_COVERAGE


def test_the_selection_colour_is_declared_exactly_once():
    assert GRID_QSS.count("selection-background-color") == 2   # 表格 + 值控件
    assert GRID_QSS.count(SELECTION_COLOR) == 1
    assert "QTableView" in GRID_QSS


def test_value_widgets_pin_their_text_colour():
    """不钉死就会被主题那条 ``rgba(240,240,240,0.92)`` 冲淡（叠在浅底上看不见）。"""
    assert "QLineEdit, QPlainTextEdit, QComboBox" in GRID_QSS
    assert "color: rgba(238, 238, 238, 242);" in GRID_QSS


# ===========================================================================
# 像素抽查：真的把页面画出来
# ===========================================================================
def entry(name: str, value: object, type_name: str = "str"):
    from albuswall.ui.setting import SettingEntry

    return SettingEntry(
        name=name,
        section=name.split(".", 1)[0],
        key=name.split(".", 1)[1],
        value=value,
        type_name=type_name,
        file="config.ini",
        loaded=True,
    )


@pytest.fixture
def page(qapp, ensure_visible):
    from .test_setting_view import drop_page

    page = SettingView()
    page.resize(720, 360)
    page.set_entries([entry("ui.language", "en_US"), entry("ui.theme", "default")])
    ensure_visible(page)
    yield page
    drop_page(page, qapp)


def _row_bg(page, row: int):
    """某一行右端的底色（避开文字与子部件）。"""
    image = page.list_view.viewport().grab().toImage()
    rect = page.list_view.visualRect(page.model.index(row, 0))
    return image.pixelColor(rect.right() - 4, rect.center().y())


def _ink(page, row: int, x0: int, x1: int) -> int:
    """区域里偏离"该行底色"的像素数（= 有没有画出东西）。"""
    image = page.list_view.viewport().grab().toImage()
    rect = page.list_view.visualRect(page.model.index(row, 0))
    bg = image.pixelColor(rect.right() - 4, rect.center().y())
    x1 = min(x1, image.width())
    count = 0
    for y in range(rect.top(), rect.bottom()):
        for x in range(x0, x1):
            color = image.pixelColor(x, y)
            if color.alpha() < 100:
                continue
            diff = (abs(color.red() - bg.red()) + abs(color.green() - bg.green())
                    + abs(color.blue() - bg.blue()))
            if diff > 45:
                count += 1
    return count


def test_a_plain_row_has_no_background_and_shows_its_text(page):
    page.list_view.clearSelection()          # 页面默认选中第一个命中行

    assert _row_bg(page, 1).alpha() == 0
    assert _ink(page, 1, 8, 700) > 100


def test_a_selected_row_keeps_a_soft_layer_and_its_text(page):
    """选中底要淡（当初叠成 80% 的浓蓝，把整行内容压没了）。"""
    page.list_view.selectRow(1)
    page.list_view.setCurrentIndex(page.model.index(1, 0))

    bg = _row_bg(page, 1)
    assert bg.alpha() < SELECTED_ALPHA_LIMIT
    assert bg.alpha() > 40
    assert _ink(page, 1, 8, 700) > 100


def test_a_hovered_row_gets_a_faint_layer_and_keeps_its_text(page):
    from PySide6.QtTest import QTest

    page.list_view.clearSelection()
    QTest.mouseMove(page.list_view.viewport(),
                    page.list_view.visualRect(page.model.index(2, 0)).center())

    bg = _row_bg(page, 2)
    assert bg.alpha() <= HOVER_ALPHA_LIMIT + 20        # 底色是淡的，不是一块实心灰
    assert _ink(page, 2, 8, 700) > 100
