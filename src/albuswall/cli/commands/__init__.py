#
"""命令实现：一个业务域一个模块。

``cli`` 包按职责分成三块，命令不再和装配 / 传输同居：

==============================  ===============================================
``cli.command``                 **机制**：``Command`` / ``Param`` 模型、注册表、分派器
``cli.commands``                **命令**：取参数 → 调 service → 返回结构
``cli.local`` / ``cli.remote``  传输**机制**：本地注册表、动词解析、IPC 转发
``cli.cli`` / ``bootstrap``     **装配与编排**：phase 顺序、生命周期、容器
==============================  ===============================================

模块分三类，装配方式不同：

* **业务命令**（:data:`MODULES`）——注册进 ``CommandRegistry``，由
  ``cli._service`` 经 ``Dispatcher`` 调用。每个模块只暴露
  ``setup(registry, container)``，由 :func:`setup` 按元组顺序调用一次。
  *所有* 远端命令（含 ``config.*``）都走这一条路，形状完全一致：
  ``Param`` schema + ``<域>`` 命名空间入口；
* **本地命令**（:data:`LOCAL_MODULES`）——在客户端进程里回答、不需要实例，
  导入即 ``@register`` 登记：``builtin``（``help`` / ``version``）。

规矩（沿用旧 ``service/command/handlers`` 那套，别再长回去）：

1. **显式清单，不扫目录**。新命令 = 新模块 + 在下面的元组里加一行；
   ``tests/test_cli/test_commands.py`` 会检查「目录里的每个模块都在清单里」，
   注册顺序与加载面因此始终可预测。
2. **命令只做三件事**：取参数 → 调 service → 返回 JSON 原生类型
   （``dict`` / ``list`` / ``str`` / 标量）。超过约 15 行说明逻辑该下沉到
   service。
3. **不打印、不碰终端、不 ``SystemExit``**：渲染是 ``cli.render`` 的唯一职责
   （``--json`` / ``--format`` / 对齐 / ``✓`` 标记），退出码是 ``cli.cli`` 的
   唯一职责。命令返回结构，剩下的交给它们。
4. **只站在 service 的公开接口上**：不 import repo、不碰容器内部 key；
   service 的异常由 ``cli.dispatch_errors`` 统一翻成带 ``code`` / ``exit_code``
   的 ``DispatchError``（``Dispatcher`` 的兜底分支挂的就是它），命令里不必
   为每个调用套 ``try/except``。
5. **``Param`` 的 schema 属于命令层**，别从 service 签名反推；构造参数一律走
   ``_params.py``（构造期就挡住「可选位置参数漏 default」「flag 非 bool」）。
6. **``pass_raw`` 只给诊断 / 命名空间命令**（``help``、``<域>`` 入口），业务
   命令一律用 ``Param`` schema——否则 GUI 生成不出表单、CLI 提示不出用法。
"""

from __future__ import annotations

from albuswall.core import Container

from ..command import CommandRegistry
from . import (
    album,
    asset,
    config,
    dedupe,
    import_,
    job,
    keymap,
    source,
    tag,
    task,
    thumbnail,
    trash,
    ui,
)
from ._protocol import HandlerModule

__all__ = ["LOCAL_MODULES", "MODULES", "setup"]

#: 业务命令模块：``setup(registry, container)`` 注册进注册表（顺序即注册顺序）。
MODULES: tuple[HandlerModule, ...] = (
    # ---- 业务域：一个域一个 ``<域>`` 命名空间入口 + 若干叶子命令 ----
    source,      # 导入源（五层）+ 源回收站：最底层，别的域引用它的实体
    import_,     # 手动唤醒导入 worker（正常链路是扫描完成信号自动驱动）
    dedupe,      # 同源去重（正常链路是导入完成信号自动驱动）
    asset,       # 资产写命令（收藏 / 回收站 / 相册成员 / 标签绑定）
    album,       # 相簿生命周期（主语是「一个相簿」）
    tag,         # 标签树 + 别名（``tag.alias.*``）
    trash,       # **资产级**回收站（保留期清理 / 清空 / 恢复）
    thumbnail,   # 按需生成 + 维护（统计 / 路径 / 手动催 / 清孤儿）
    task,        # 后台任务查询（TaskService 自身的水位）
    job,         # 后台作业：提交完走人，回头查状态（async 入口的另一半）
    config,      # 软件设置（``config.ini`` 读写；没有 configue 门面时不登记）
    # 只读内省（keymap / ui 的依赖由 UI 启动流程写入容器，命令体内懒取）
    keymap,
    ui,
)

#: 本地命令模块：导入即登记，客户端启动时加载（见 ``cli.local``）。
LOCAL_MODULES: tuple[str, ...] = ("builtin",)


def setup(registry: CommandRegistry, container: Container) -> None:
    """按 :data:`MODULES` 顺序注册所有业务域。

    ``runtime_checkable`` 只能验证 ``setup`` 属性存在，挡得住拼写错误
    （如 ``def setupx``），挡不住签名反了（``setup(container, registry)``）：
    后者靠 mypy / 测试挡。
    """
    for module in MODULES:
        assert isinstance(module, HandlerModule), (
            f"{module.__name__} 未实现 HandlerModule 契约（缺 setup）"
        )
        module.setup(registry, container)
