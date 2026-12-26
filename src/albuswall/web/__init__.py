#
"""``albuswall.web`` —— Web 界面层（FastAPI 服务 + 一个被动的 uvicorn 主循环）。

和 ``albuswall.ui`` 是同一个位置上的另一个实现：**主循环**那个容器键
（``main_loop``）的又一个候选。装载点是插件
``albuswall.plugins.builtin_web``：它在 ``setup`` 里往选项注册表登记
``web`` 候选，宿主按 ``[plugin] main_loop`` 选一个再写进容器。

主进程就是后台服务
==================

Web 界面**不另起进程、也不走 IPC**：路由处理器拿的是主进程那个容器，服务直接
调。所以「写」路径必须排队回主循环线程（``main_loop_service.call``），而主循环
线程正是跑 uvicorn 的那个。

四块，各管一件事：

============================  ===============================================
``web/auth.py``              **对外连接**：访问令牌（配置 / ``<state>/web_token`` /
                             临时）、ASGI 中间件（``/api/*`` 除探活与认证端点外都要
                             令牌）、配对 URL
``web/application.py``       被动主循环：把 ASGI 应用交给 uvicorn、阻塞到退出、
                             带出退出码、线程安全地投递回调
``web/bootstrap.py``         boot 层：补读 ``[web]`` → 造 FastAPI 应用 → 交给
                             主循环 → 容器键 ``web_loop`` / ``web_app``
``web/server.py``            ASGI 应用本身：首页壳 + ``/static`` 挂载 + 各域
                             路由的登记点
``web/conf.py``              ``[web] host`` / ``[web] port`` 的声明与读取
============================  ===============================================

它不是一个「临时示例」，而是 Qt 界面的**整页移植**：标题栏（相册 / 搜索 / 更多
三个按钮 + 浮动搜索栏）、内容网格，以及四个浮层页（相册 / 导入源 / 详情 / 设置）
都在，设计语言直接搬 ``resources/themes/default/main_window.qss`` 的那一套
（Big Capsule + 磨砂深色玻璃，取色表与尺寸阶梯逐条对应）。

再往外一层，按职责分两组：

============================  ===============================================
``web/api/``                 HTTP 表面：**一个域一个模块**（auth / albums / assets /
                             tags / sources / settings / app），与 ``cli/commands`` 同
                             一个形状；读在请求线程里调服务，写一律
                             ``main_loop_service.call`` 排队回主循环线程
``web/static/``              界面本体：一份壳 HTML + CSS（设计令牌 / 主窗口 /
                             四个页面）+ ES module 的 JS（视图与动作），随包分发，
                             **没有构建步骤**
============================  ===============================================

界面内容（HTML / CSS / JS / 图标）全部随包分发，随 ``static/`` 目录一起装。

开关（两把，和 Qt 界面同一套口径）
==================================

* ``[ui] ui = web``（偏好文件 ``ui.ini``）—— 界面实现选 Web：``builtin_ui``
  整个 stand down（连 Qt 都不 import），本插件登记 ``web`` 候选；
* ``[plugin] main_loop = web``（主配置）—— 宿主的主循环选它。两行都写才起
  服务：只写前者会在日志里看到一条回落到 ``headless`` 的 WARNING（附提示）。

**一行都不用写的写法**：命令行 ``albuswall --main-loop web``。命令行压过配置行，
而且选项名就是界面实现的词，所以它同时满足上面两把开关（Qt 连 import 都不做）。

"""

from __future__ import annotations

from .application import WebApplication

__all__ = [
    "WebApplication",
]
