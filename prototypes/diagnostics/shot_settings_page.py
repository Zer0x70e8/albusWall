#
"""把设置页整页拍成 PNG（离屏渲染），用来做**视觉**检查。

跑法::

    QT_QPA_PLATFORM=offscreen .venv/bin/python \
        prototypes/diagnostics/shot_settings_page.py /tmp/shots

产物：
* ``settings-page.png``   整页（页头 / 搜索框 / 表格 / 页脚）
* ``settings-page-selected.png`` 选中一行后的样子
* ``settings-page-scrolled.png`` 滚动到中段的样子
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from PySide6.QtCore import QEventLoop, QTimer          # noqa: E402
from PySide6.QtWidgets import QApplication             # noqa: E402

THEME = REPO / "src" / "albuswall" / "resources" / "themes" / "default" / "main_window.qss"


def pump(ms: int = 0) -> None:
    app = QApplication.instance()
    if ms:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
    app.processEvents()


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/shots")
    out.mkdir(parents=True, exist_ok=True)

    app = QApplication([])

    from albuswall.configue.bootstrap import registry_config, setup_config
    from albuswall.core.container import Container
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.window.window import Window

    container = Container()
    registry_config(container)
    setup_config(container)

    window = Window()
    window.resize(1180, 800)
    window.setStyleSheet(THEME.read_text(encoding="utf-8"))

    presenter = SettingsPresenter(container, window=window)
    if not presenter.reload():
        print("reload failed")
        return 1
    window.show_settings()
    window.show()
    pump()
    pump(200)

    page = window.settings_page
    page.grab().save(str(out / "settings-page.png"))

    view = page.view
    grid = view.list_view
    model = grid.model()
    # 选中一行（跳过段标题）
    target = 1
    grid.setCurrentIndex(model.index(target, 0))
    grid.selectRow(target)
    pump()
    page.grab().save(str(out / "settings-page-selected.png"))

    grid.clearSelection()
    grid.verticalScrollBar().setValue(int(grid.verticalScrollBar().maximum() * 0.45))
    pump()
    page.grab().save(str(out / "settings-page-scrolled.png"))

    print("rows:", model.rowCount(), "->", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
