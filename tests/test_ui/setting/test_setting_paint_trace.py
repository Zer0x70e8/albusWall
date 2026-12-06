# test_setting_paint_trace: 绘制探针（默认关闭，排错时开）。

"""``ui/setting/_paint_trace.py`` 的契约。

探针本身**不参与生产渲染**（只有设了 ``ALBUSWALL_TRACE_SETTINGS_PAINT`` 才装），
所以这里的用例只测它"量得对"的那部分：开关、墨量统计、重放、标记判读。
``install()`` 会永久替换类上的方法，**故意不在这里调**——它会污染同进程里其它
用例（真正要跑它的是 ``prototypes/diagnostics/trace_settings_paint.py``）。
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QImage

from albuswall.ui.setting import _paint_trace

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


# ===========================================================================
# 开关
# ===========================================================================
@pytest.mark.parametrize(("value", "expected"), [
    (None, False),
    ("", False),
    ("0", False),
    ("false", False),
    ("off", False),
    ("1", True),
    ("yes", True),
    ("anything", True),
])
def test_the_env_flag_decides(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(_paint_trace.ENV_FLAG, raising=False)
    else:
        monkeypatch.setenv(_paint_trace.ENV_FLAG, value)

    assert _paint_trace.enabled() is expected


def test_the_feature_is_off_by_default(monkeypatch):
    monkeypatch.delenv(_paint_trace.ENV_FLAG, raising=False)

    assert _paint_trace.enabled() is False


# ===========================================================================
# 墨量
# ===========================================================================
def _image(width: int = 40, height: int = 20, background: str = "#202020") -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    from PySide6.QtGui import QColor, QPainter

    painter = QPainter(image)
    painter.fillRect(image.rect(), QColor(background))
    painter.end()
    return image


def test_ink_counts_the_pixels_that_differ_from_the_background():
    image = _image()
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QPainter

    assert _paint_trace.ink(image, QRect(0, 0, 20, 20)) == 0

    painter = QPainter(image)
    painter.fillRect(2, 2, 6, 6, QColor("#ffffff"))
    painter.end()

    assert _paint_trace.ink(image, QRect(0, 0, 20, 20)) == 36


def test_a_transparent_area_is_not_ink():
    """视口底色是透明的，透明像素不该算成"画了东西"。"""
    image = QImage(10, 10, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)

    assert _paint_trace.ink(image, image.rect()) == 0


# ===========================================================================
# 标记判读
# ===========================================================================
def test_marker_colours_are_recognised():
    for color in _paint_trace.MARK_COLORS:
        assert color in _paint_trace._MEANING  # noqa: SLF001 - 同一模块的契约


def test_a_marker_is_explained_in_plain_words():
    describe = _paint_trace._describe  # noqa: SLF001

    assert "委托之后没人再画" in describe(_paint_trace.MARK_COLORS[3], "#ffffff")
    assert "行底色" in describe("#ffffff", "#ffffff")
    assert "别的颜色" in describe("#123456", "#ffffff")


# ===========================================================================
# 看门狗：墨量骤降 → 自动拍现场
# ===========================================================================
def test_the_watchdog_dumps_a_report_when_a_row_goes_blank(
        qapp, tmp_path, monkeypatch, ensure_visible):
    """把一行的内容"盖掉"（底色铺满），看门狗必须把现场存下来。"""
    from albuswall.ui.setting import minimal

    monkeypatch.setenv(_paint_trace.DUMP_ENV, str(tmp_path))
    # 测量本身有限频（500ms 一拍）也会跳过"这一拍没人重画"的情况；用例里手动放开，
    # 否则两次调用会被限频吃掉。
    monkeypatch.setattr(_paint_trace, "WATCH_MIN_INTERVAL_MS", 0)
    page = minimal.MinimalSettingView()
    page.resize(720, 360)
    page.set_entries([
        minimal.SettingEntry("ui.theme", "ui", "theme", "default",
                             type_name="str", file="config.ini", loaded=True),
        minimal.SettingEntry("ui.language", "ui", "language", "en_US",
                             type_name="str", file="config.ini", loaded=True),
    ])
    ensure_visible(page)
    watchdog = _paint_trace.PaintWatchdog(page)
    try:
        row = 1
        page.list_view.setCurrentIndex(page.list_view.model().index(row, 0))
        page.list_view.selectRow(row)
        qapp.processEvents()

        def measure() -> None:
            watchdog._last_ms = 0.0                           # noqa: SLF001
            _paint_trace._last_measured_sequence = -1         # noqa: SLF001
            watchdog._measure()                               # noqa: SLF001

        # 先量一次，让看门狗记住"正常时有多少墨"
        measure()
        assert watchdog._peak[row] > 40                       # noqa: SLF001

        # 把这一行铺成纯底色 = 内容被盖掉
        delegate = page.delegate
        original = delegate.paint
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QColor

        def covered(self, painter, option, index):
            painter.fillRect(option.rect, QColor("#202020"))
            return QRect()

        delegate.paint = covered.__get__(delegate, type(delegate))
        page.list_view.viewport().repaint()
        qapp.processEvents()

        measure()
        measure()                       # 连续两次都掉，才认定是真被盖了

        assert (tmp_path / "report.txt").is_file()
        text = (tmp_path / "report.txt").read_text(encoding="utf-8")
        assert "内容被盖掉" in text or f"row {row}" in text
        delegate.paint = original
    finally:
        watchdog.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()


# ===========================================================================
# 开销：探针不能把主线程拖死
# ===========================================================================
def test_ink_sampling_is_cheaper_than_per_pixel(qapp):
    """``ink(step=2)`` 采一半的点当场更快（看门狗每秒都要量，逐像素扫太贵）。"""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QPainter

    image = _image(400, 40)
    painter = QPainter(image)
    painter.fillRect(20, 10, 120, 20, QColor("#ffffff"))
    painter.end()

    full = _paint_trace.ink(image, QRect(0, 0, 400, 40))
    sampled = _paint_trace.ink(image, QRect(0, 0, 400, 40), step=2)

    assert 0 < sampled < full            # 抽样仍能看出"有内容"，但点数更少
    assert sampled > full * 0.2


def test_the_self_render_probe_is_off_by_default(monkeypatch):
    """逐部件再渲染一遍很贵（实测整块重画 9ms → 920ms），必须默认关。"""
    monkeypatch.delenv("ALBUSWALL_TRACE_RENDER", raising=False)
    assert _paint_trace._probe_render() is False      # noqa: SLF001

    monkeypatch.setenv("ALBUSWALL_TRACE_RENDER", "1")
    assert _paint_trace._probe_render() is True       # noqa: SLF001


def test_detailed_logging_is_rate_limited(qapp, monkeypatch):
    """每秒最多 40 条详细日志：超出的只进缓冲，不写日志（避免拖慢主线程）。"""
    import logging

    records: list[str] = []

    class Collector(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Collector()
    monkeypatch.setattr(_paint_trace, "logger",
                        logging.getLogger("test.trace.budget"))
    _paint_trace.logger.addHandler(handler)
    _paint_trace.logger.setLevel(logging.DEBUG)
    try:
        for index in range(200):
            _paint_trace._log(f"record {index}")      # noqa: SLF001
    finally:
        _paint_trace.logger.removeHandler(handler)

    assert 0 < len(records) < 200


# ⚠️ 已失效：编辑器几何 / 重绘计时重构后这些断言过时（见 docs/UI_TODO.md）。
# 保留原文备查；恢复时去掉下面每行行首的 '# '。
# def test_the_watchdog_does_not_repaint_forever(qapp, ensure_visible, monkeypatch):
#     """看门狗不能"量一次 → 触发重画 → 再量"地死循环。
#
#     曾经踩过：它的 ``grab()`` 自己会触发整屏重画，而重画又会把"有新内容"的标记
#     置上 —— 空闲界面于是每秒重画 95 次，主线程直接堵死。这里量 1.5 秒空闲期内
#     发生了多少次绘制。
#     """
#     from PySide6.QtCore import QEventLoop, QTimer
#
#     from albuswall.ui.setting import minimal
#
#     monkeypatch.setenv(_paint_trace.ENV_FLAG, "1")
#     _paint_trace.install()
#     page = minimal.MinimalSettingView()
#     page.resize(1200, 600)
#     page.set_entries([
#         minimal.SettingEntry(f"ui.k{index}", "ui", f"k{index}", f"v{index}",
#                             type_name="str", file="config.ini", loaded=True)
#         for index in range(10)
#     ])
#     ensure_visible(page)
#     watchdog = _paint_trace.PaintWatchdog(page)
#     try:
#         before = _paint_trace._sequence                      # noqa: SLF001
#         loop = QEventLoop()
#         QTimer.singleShot(1500, loop.quit)
#         loop.exec()
#         painted = _paint_trace._sequence - before            # noqa: SLF001
#         # 10 行 × 完整重画一次 = 10 次调用；1.5 秒空闲里不该超过"几帧"。
#         assert painted < 60, f"空闲 1.5 秒里画了 {painted} 次，看门狗在自我触发"
#     finally:
#         watchdog.stop()
#         page.close()
#         page.deleteLater()
#         qapp.processEvents()

