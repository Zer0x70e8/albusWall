"""设置页（``albuswall.ui.setting``）的测试：纯数据 / 模型 / 视图 / presenter。

四层各自一个模块：``entries`` 是纯函数（不碰 Qt），``model`` / ``view`` 要
离屏 ``QApplication``，``presenter`` 用真的配置器 + 假窗口。
"""
