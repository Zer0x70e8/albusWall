"""设置页交互体检：一次写回之后的整表刷新，**不许**把视口和当前行打回顶部。

复现的是两个用户报的现象（它们是同一个根因）：

1. **已经开着一个输入框时再点别处的输入框**：提交前一个 → presenter 重读整表
   → ``beginResetModel`` → 视口弹回顶部，于是新编辑器"开在顶部那一行的对应
   位置"（位置算得没错，是整页先滚走了）。触发条件是"前一格真的改了值"——
   没改就不会写回，也不会刷新；
2. **点勾选框**：点一下直接改值 → 同样的一次刷新 → 整页弹回顶部。

修法在 :meth:`albuswall.ui.setting.view.SettingView.set_entries`：换表前后把
「视口最上面是哪一行、停在哪」和「当前选中哪一条」记下来再放回去。

跑法::

    QT_QPA_PLATFORM=offscreen python prototypes/diagnostics/trace_settings_refresh.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer            # noqa: E402
from PySide6.QtTest import QTest                                      # noqa: E402
from PySide6.QtWidgets import QApplication                            # noqa: E402

THEME = (ROOT / "src" / "albuswall" / "resources" / "themes" / "default"
         / "main_window.qss")


def pump(app: QApplication, ms: int = 0) -> None:
    """跑 ``ms`` 毫秒事件循环（浮层的模糊计时器 100ms 后动一次）。"""
    if ms:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()
    app.processEvents()


def setting(name: str, value: object, type_name: str = "str"):
    """一条 ``Setting`` 快照（与真配置器同形）。"""
    from albuswall.service.config_settings import Setting

    section, _, key = name.partition(".")
    annotation = {"str": str, "int": int, "bool": bool, "float": float}.get(
        type_name, str)
    return Setting(
        name=name, path=(section, key), namespace="default", file="config.ini",
        annotation=annotation, has_default=True, default=value, value=value,
        loaded=True, dirty=False,
    )


class Provider:
    """假配置值提供器：只回答 ``list()``，写回由 :class:`FakeMain` 改它。"""

    def __init__(self, rows) -> None:
        self.rows = list(rows)
        self.calls = 0

    def list(self, *, namespace=None):
        self.calls += 1
        return list(self.rows)

    def reload(self) -> None:
        """没有文件可读。"""


class FakeMain(QObject):
    """假的主 presenter：``update_settings`` 改值后报 ``ok``（真链路会落盘）。"""

    def __init__(self, provider: Provider) -> None:
        super().__init__()
        self.provider = provider
        self.writes: list[dict] = []

    def add_child(self, child):
        """presenter 树装配用的钩子（这里是空壳）。"""

    def update_settings(self, values, **_kwargs):
        self.writes.append(dict(values))
        for name, value in values.items():
            type_name = "bool" if isinstance(value, bool) else "str"
            self.provider.rows = [
                setting(name, value, type_name) if row.name == name else row
                for row in self.provider.rows
            ]
        return {"ok": True}


def main() -> None:
    app = QApplication([])
    from albuswall.core.container import Container
    from albuswall.ui.presenter.settings_presenter import SettingsPresenter
    from albuswall.ui.window.window import Window

    rows = []
    for index in range(30):
        rows.append(setting(f"ui.key_{index:02d}", f"value{index}"))
        if index % 6 == 0:                  # 勾选框均匀分布：任何滚动位置都看得到一个
            rows.append(setting(f"ui.key_{index:02d}b", True, "bool"))
    provider = Provider(rows)
    fake_main = FakeMain(provider)

    window = Window()
    window.resize(1000, 700)
    window.setStyleSheet(THEME.read_text(encoding="utf-8"))
    presenter = SettingsPresenter(Container(), window=window, parent=None)
    presenter._parent = fake_main            # noqa: SLF001 - 单测式的接线
    presenter._settings_service = lambda: provider        # noqa: SLF001
    presenter._reload_files = lambda: None                # noqa: SLF001
    presenter.on_start()
    assert presenter.reload() is True
    window.show_settings()
    window.show()
    pump(app, 200)

    view = window.settings_page.view
    grid = view.list_view
    model = view.model
    bar = grid.verticalScrollBar()

    def spec_point(row: int, field: str = "value"):
        """行内某个子部件的中心点 + 它的视口矩形。"""
        index = model.index(row, 0)
        cell = grid.visualRect(index)
        layout = view.delegate.layout_of(index)
        spec = next(spec for spec in layout if spec.field == field)
        rect = view.delegate.spec_rect(
            cell, spec, view.delegate.row_units(layout))
        return rect.center(), rect

    def visible_rows() -> list[int]:
        return [
            row for row in range(model.rowCount())
            if grid.viewport().rect().contains(
                grid.visualRect(model.index(row, 0)).center())
        ]

    print(f"rows={model.rowCount()}  scroll_max={bar.maximum()}")

    # ---- 1. 开着一个输入框，再点别处的输入框 ------------------------------
    bar.setValue(bar.maximum())
    pump(app)
    shown = visible_rows()
    first, second = shown[1], shown[-1]
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton,
                     pos=spec_point(first)[0])
    pump(app)
    editor = view.delegate.open_editor
    print(f"1) 开编辑器 @row {first}: editor={editor is not None} "
          f"scroll={bar.value()}")
    if editor is not None:
        QTest.keyClicks(editor, "X")        # 只有真改了值，关编辑器时才会写回
        pump(app)
    target_point, target_rect = spec_point(second)
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=target_point)
    pump(app, 50)
    print(f"   writes={fake_main.writes}")
    print(f"   点 row {second} → 视口最上行={grid.rowAt(0)} "
          f"当前行={grid.currentIndex().row()} scroll={bar.value()} "
          f"编辑器几何={(view.delegate.open_editor.geometry().getRect()
                         if view.delegate.open_editor else None)} "
          f"（点的矩形={target_rect.getRect()}）")

    # ---- 2. 点勾选框 ------------------------------------------------------
    bar.setValue(bar.maximum() // 2 + 7)     # 半行位置：恢复要精确到像素
    pump(app)
    flags = [row for row in visible_rows()
             if model.entry_at(row) is not None
             and model.entry_at(row).type_name == "bool"]
    if not flags:
        print("2) 这个滚动位置没有可见的勾选框，跳过")
    else:
        row = flags[len(flags) // 2]
        before_rect = grid.visualRect(model.index(row, 0)).getRect()
        before_scroll = bar.value()
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=spec_point(row)[0])
        pump(app, 50)
        after_rect = grid.visualRect(model.index(row, 0)).getRect()
        print(f"2) 点勾选框 @row {row}: writes={fake_main.writes[-1:]} "
              f"scroll {before_scroll} → {bar.value()}  "
              f"行矩形 {before_rect} → {after_rect} "
              f"{'一致' if before_rect == after_rect else '跳了'}")

    window.close()
    app.processEvents()


if __name__ == "__main__":
    main()
