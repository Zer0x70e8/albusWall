#
"""Handler 模块契约：``handlers/<domain>.py`` 必须满足的规范接口。

``handlers/`` 是命令适配层——把外部入口（CLI / IPC / GUI）翻译成 service
调用。为了让 ``handlers/__init__.py`` 和 bootstrap 能统一装配，每个
handler 模块只暴露一个模块级 ``setup``，不导出任何其他名字。

本文件只定义结构，不 import 任何具体 handler 模块，避免循环导入。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from albuswall1.command import CommandRegistry
from albuswall1.core import Container


@runtime_checkable
class HandlerModule(Protocol):
    """业务命令适配模块的结构契约。

    ``setup`` 在 bootstrap 阶段被调用**恰好一次**，时机约定：

    - 所有业务 service 已注册到容器之后
    - ``registry.freeze()`` 之前

    因此 ``setup`` 里可以安全地 ``container.require(...)``；一旦 ``freeze``
    之后再注册会抛 ``RegistryFrozen``。

    编写 handler 的硬约束：

    1. **依赖在 ``setup`` 顶部解析**，闭包捕获，handler 函数体内不再调
       ``container.get`` / ``container.require``。解析一律用
       ``container.require``：缺依赖时它在启动期抛 ``MissingDependencyError``
       （``KeyError`` 子类），装配失败立即暴露；``container.get`` 会把这个
       异常吞成 ``None``，把失败推迟到用户敲命令时才炸。
    2. **依赖纪律：handler 只调 service，不调 ``*_repo``**。repo 是 service
       的内部依赖，是分层细节，不出现在 handler 里。需要新数据时先在
       ``service/`` 补一个**最小接口**（只暴露当前命令用到的方法，不要
       顺手设计完整 API），再让 handler 依赖容器 key；缺 service 不是
       「handler 直调 repo」的理由。同时**不 import 业务 service 的具体类** ——
       只依赖容器 key；需要类型安全时给 service 定义 ``Protocol``。

       新增 service 时，``service/__init__.py`` 的 ``Services.__annotations__``
       与 ``_ARG_MAP`` **必须同步添加**，缺一不可：``build_getters`` 的默认
       工厂是 ``type_(container.get("db"))`` —— 只写 ``Services`` 不写
       ``_ARG_MAP``，服务会被塞进一个 **db 连接器**当第一个位置参数（repo），
       构造居然能成功，然后在该服务第一次被调用时炸 ``AttributeError``；
       这比启动期 ``MissingDependencyError`` 难查得多。
    3. **handler 函数只做三件事**：取参数 → 调 service → 返回可序列化
       结果（dict / list / 基本类型 / str）。超过约 15 行说明逻辑该
       下沉到 service。
    4. **不抛非 ``DispatchError`` 的异常**。业务错误应抛 ``DispatchError``
       子类以获得正确的 ``code`` 和 ``exit_code``。服务层异常（如
       ``SourceError``）有统一翻译：``service/command/dispatch_errors.py``
       把 ``ServiceError`` 家族映射成带码的 ``DispatchError``，``Dispatcher``
       在兜底分支里调用它；只有**认不出**的异常才会变成 ``CommandFailed``。
       所以 handler 里不必为每个服务调用套 ``try/except`` —— 但仍然优先让
       服务抛类型化异常，别抛裸 ``RuntimeError``。
    5. **``params`` 的 schema 属于命令层**。``Param.name/kind/short/help``
       是给 CLI/GUI 看的契约，不要从 service 的签名反推。注意
       ``Param.type`` **不参与运行时转换**：``Dispatcher._bind`` 只校验
       ``choices``，值原样交给 handler。类型由入口保证——CLI 侧是
       ``ast.literal_eval``；GUI / IPC 直接构造请求的调用方需自行强转。
       ``Param`` 构造期自带两条硬校验：可选位置参数必须给 ``default``
       （否则 ``_bind`` 填 ``None``，把"缺参"变成 handler 里的
       ``AttributeError`` → ``CommandFailed``）、``flag`` 只能用
       ``type=bool``。
       **``Param.name`` 必须是合法 Python 标识符**（下划线风格，如
       ``asset_uuid`` / ``include_deleted``）：``Dispatcher`` 用
       ``**bound_kwargs`` 调 handler，带连字符的名字（``asset-uuid``）
       会直接 ``TypeError`` → ``CommandFailed``。面向用户的连字符写法
       只出现在 ``help`` / CLI 展示层，不进 ``Param.name``。
    6. **``groups`` 与 ``acl`` 语义不同**。``acl`` 非空时**完全替代**
       ``groups`` 做执行判定；``groups`` 只影响可见性（``help`` 列表、
       菜单、补全）。所以 ``groups={"admin"}, acl={"readonly"}`` 的语义是
       「admin 看得见，但只有 readonly 身份能执行」。``subject`` 为空
       ``frozenset()`` 表示**匿名**（不是"跳过权限"）：任何非空的
       ``groups`` / ``acl`` 都不放行。
    7. **``pass_raw`` 不允许用于业务命令**。它是诊断 / 自省类命令的特权
       （本包用例是 ``help`` 与 ``config*``），把原始 ``(args, kwargs)``
       直接交给 handler，绕过 ``Param`` 绑定。业务命令一律用 ``Param``
       schema——否则 GUI 生成不出表单、CLI 提示不出用法、review 时直接
       拒绝。代码层没有运行时拦截，靠 review 拦。
       **入参切分只在入口做一次**：``args`` 只放位置参数，``kwargs`` 只放
       开关 / 选项。切词与取值规则**只有一份**，在
       :mod:`albuswall1.command.argv`（POSIX sh 切词 + Python 字面量
       取值；``--name a b c`` 多值收成列表，``--no-name`` 取反，
       ``--`` 之后全是位置参数）。入口按它切好后，handler **不要**再去
       ``args`` 里扫 ``"--json"`` 这类字面量——那会把 ``--`` 之后的字面
       位置参数误当开关，也会让同一份语义有两处实现、两套判定
       （``config registry x`` 与 ``config.registry x`` 分叉）。
       同理，多个入口指向同一实现时（命名空间转发），必须复用同一份
       handler 与其校验，不要各写一遍。
    8. **handler 跑在 IPC 工作线程**（线程名 ``ipc-conn``），不是主循环
       线程。线程边界因此**不在 handler 里**：需要主线程属主状态的写操作由
       **服务的写入口**自己搬回主线程（``service/main_loop_service.py``，
       见 ``SourceService.create/update/delete`` 与
       ``SourceStateService.refresh_source/mount_source``）。所以：

       * 不要自己 ``loop.call_soon`` 或起线程去"回主线程"——那会把边界
         摊到 N 个 handler 上，并绕开服务的超时/关闭语义；
       * **不要**在 handler 里同步等一个"主线程在等的任务"（例如主线程
         正 ``join`` 的任务里再调 handler 用到的服务），否则就是死锁；
       * 长耗时不要在这里等：服务提供 ``start_xxx`` → ``status_xxx``
         两段式，命令只负责启动与查询（handler 本身仍是"取参数 → 调服务
         → 返回可序列化结果"）。

    满足此契约的模块在 ``handlers/__init__.py`` 里显式列出即可，
    **不要**用 ``importlib`` 扫描目录自动发现——注册顺序和失败点都
    会变得不可预测。

    示例::

        # handlers/album.py
        from albuswall1.command.model import Command, Param
        from albuswall1.command.registry import CommandRegistry
        from albuswall1.core import Container


        def setup(registry: CommandRegistry, container: Container) -> None:
            # 示例假设该 key 已注册；容器 key 命名自由，这里只是占位名。
            svc = container.require("<your_service_key>")

            def album_list(limit: int = 20) -> list[dict]:
                return svc.list(limit=limit)

            def album_remove(name: str, *, force: bool = False) -> dict:
                return svc.remove(name, force=force)

            registry.register(Command(
                path="album.list",
                func=album_list,
                help_="列出相册",
                groups=frozenset({"user"}),
                params=(
                    Param("limit", kind="opt", type=int,
                          default=20, help="返回数量"),
                ),
            ))
            registry.register(Command(
                path="album.remove",
                func=album_remove,
                help_="删除相册",
                groups=frozenset({"user"}),
                acl=frozenset({"admin"}),
                params=(
                    Param("name", kind="pos", required=True,
                          help="相册名"),
                    Param("force", kind="flag", type=bool,
                          default=False, help="跳过确认"),
                ),
            ))

            # 反例：container.get(...) 缺依赖返回 None，直到命令被调用才
            #       AttributeError
            # 正例：container.require(...) 缺依赖启动期 MissingDependencyError
            #       （KeyError 子类）
    """

    def setup(
            self,
            registry: CommandRegistry,
            container: Container,
    ) -> None:
        """注册本域的所有命令。

        :param registry: 进程默认注册表。此时尚未 ``freeze``。
        :param container: 已装配好业务 service 的容器。
        """
        ...
