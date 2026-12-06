# __init__: 整窗端到端用例那一桶（会真的把窗口显示出来）。

"""``tests/test_ui/window/`` —— **真窗口**上的端到端用例。

这个目录是"显示就好"与"数据 / 版位就对"之间的分界：这里的用例都真的
``Window()`` → ``show()`` → 等事件 → 抓像素 / 投递真实按键，所以

* 全部带 ``pytest.mark.headless``（见根目录 ``conftest.py`` 的第三个维度），
  **默认跳过**；
* 单独跑它们只要点名这个目录：

  .. code-block:: bash

      pytest tests/test_ui/window            # 整窗端到端
      pytest -m headless                     # 全部窗口用例（含其它目录里就地打标记的）
      pytest --gui-tests                     # 照常选，但把窗口用例一起跑

目录里放什么：只有"必须有一个真的、在屏幕上的窗口才说得通"的用例（导航投递、
焦点、主题渲染、磨砂底刷新）。只是造了 ``SettingView`` / ``GridTable`` 而不显示的
用例留在 ``tests/test_ui/setting/``、``tests/test_ui/widgets/delegate/`` 里，它们
在离屏 Qt 下就够，不需要打标记。

夹具仍然来自上一级（``tests/test_ui/conftest.py`` 的 ``qapp`` / ``ensure_visible``），
本目录没有自己的 conftest。
"""
