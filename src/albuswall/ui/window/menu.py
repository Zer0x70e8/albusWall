#
"""标题栏「更多」菜单。

只声明结构：动作对象由外部接线（本组件不认识任何业务）。

:meth:`Menu.retranslate_ui` 只改文字、不重建菜单 —— 动作对象被外部信号
连着，重建会把连接弄丢。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from ..i18n import Retranslatable
from ..keymap.navigation import NavContext, action, context, table

__all__ = ["Menu"]


class Menu(Retranslatable, QMenu):
    """标题栏「更多」菜单。"""

    # ---- 子控件声明（类型注解） ----
    source_action: QAction
    setting_action: QAction
    exit_action: QAction

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        # 只声明结构：动作的文案由 retranslate_ui() 填
        self.source_action = self.addAction("")
        self.setting_action = self.addAction("")
        self.addSeparator()
        self.exit_action = self.addAction("")

        self.retranslate_ui()

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """重新设置各菜单项文字。"""
        self.source_action.setText(self.tr("Import Source"))
        self.setting_action.setText(self.tr("Settings"))
        self.exit_action.setText(self.tr("Quit"))

    # ------------------------------------------------------------------ #
    # 操作入口（导航上下文）
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """「更多」菜单的操作入口：导入源 / 设置 / 退出。

        菜单**内部**的方向键、回车、字母助记归 Qt 的 ``QMenu``；这里只把
        三个菜单项暴露成动作，让键盘 / 命令能触发同一条路（``QAction``
        已由外部接好）。
        """
        return context(
            "menu",
            baseline=table(
                action(
                    "menu.source", (),
                    handler=self.request_source,
                    description="Show / hide the import-source page",
                ),
                action(
                    "menu.settings", (),
                    handler=self.request_settings,
                    description="Open the settings page",
                ),
                action(
                    "menu.exit", (),
                    handler=self.request_exit,
                    description="Quit albusWall",
                ),
            ),
        )

    def request_source(self) -> bool:
        """``menu.source``：触发菜单项（与点击同一出口）。"""
        self.source_action.trigger()
        return True

    def request_settings(self) -> bool:
        """``menu.settings``：触发菜单项（与点击同一出口）。"""
        self.setting_action.trigger()
        return True

    def request_exit(self) -> bool:
        """``menu.exit``：触发菜单项（与点击同一出口）。"""
        self.exit_action.trigger()
        return True

