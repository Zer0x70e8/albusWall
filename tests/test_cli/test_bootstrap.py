# test_bootstrap: the cli subpackage's IPC wiring smoke.

"""``cli`` 这一层只做一次登记：端点管理器与服务进容器，时机交给 ``Application``
钩子（``on_init`` bind、``on_loop`` 挂 handler、``on_exit`` 收尾）。

**装载点在插件**：``registry_cli`` 在 ``plugins.cli`` 的 ``setup`` 期被调用，
loop 钩子是插件 ``start()`` 里登记的 :func:`~albuswall.cli.bootstrap.mount_cli`。
这里直接用这两个函数（跳过插件），因为插件读平台默认端点，而用例一律要临时
端点；插件本身的接线由 ``test_plugin_registers_the_loop_mount`` 单独钉。

用例全部用**临时端点 + 临时 authkey**，不碰用户真实的运行时目录：

* 装配用例验证形状——谁是 ``ipc``、谁是 ``cli_service``、三条钩子各登记了几条；
* 端到端用例**按钩子跑一遍**（init → loop），再以 ``IpcClient`` 走真实协议——
  ``ping`` 由 IPC 层回，``help`` / ``version`` 由 ``cli._service`` 回，未知方法回
  ``unknown_command``；``exit`` 钩子收尾后端点应消失。

``Application.on_*`` 是全局的（真实入口每个进程只跑一次），所以这里用 autouse
fixture 把 ``init`` / ``loop`` / ``exit`` 三条列表还原，并且只跑「本次
``registry_cli`` 新加的那几条钩子」，避免跨用例污染。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

import albuswall
from albuswall.cli import registry_cli
from albuswall.cli._service import CliService
from albuswall.cli.bootstrap import (
    CLI_MANAGER_KEY,
    CLI_SECTION,
    CLI_SERVICE_KEY,
    mount_cli,
)
from albuswall.configue import DefaultNamespace, configclass
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    registry_config,
    setup_config,
)
from albuswall.core import Container, hooks_map
from albuswall.core.application import CoreApplication
from albuswall.core.plugins import PluginContext
from albuswall.infrastructure.ipc import (
    IPC_SECTION,
    PROTOCOL_VERSION,
    IpcClient,
    IpcManager,
    IpcRemoteError,
    register_ipc,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 测试端点共用的密钥：显式传入，端点服务端与客户端才能握手。
AUTHKEY = b"albuswall-cli-bootstrap-test"

_HOOK_NAMES = ("init", "loop", "exit")


@pytest.fixture(autouse=True)
def clean_app_hooks() -> Iterator[None]:
    """``Application.on_*`` 是全局的：用例跑完把三条钩子列表还原。"""
    saved = {name: list(hooks_map[name]) for name in _HOOK_NAMES}
    yield
    for name, hooks in saved.items():
        hooks_map[name][:] = hooks


def _context(app: CoreApplication) -> PluginContext:
    """给 ``plugins.cli`` 工厂一个上下文（它只用到 ``ctx.container`` / ``ctx.on``）。"""
    return PluginContext(name="cli", container=app.container, app=app)


def run_our_hooks(name: str, marks: dict[str, int], *args) -> None:
    """只跑本次 ``registry_cli`` 新登记的钩子，顺序与 ``app.exec()`` 一致。"""
    for hook in list(hooks_map[name])[marks[name]:]:
        hook(*args)


@pytest.fixture
def boot(tmp_path):
    """跑一次 ``registry_cli`` + 登记 loop 钩子（与 ``plugins.cli`` 的 start 等价）。"""
    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    container = Container()
    endpoint = str(tmp_path / "ipc.sock")
    service = registry_cli(container, endpoint=endpoint, authkey=AUTHKEY)
    # 插件在 ``start()`` 里做的就是这一行（见 albuswall/plugins/cli.py）
    hooks_map["loop"].append(lambda _app: mount_cli(container))
    return SimpleNamespace(
        container=container,
        endpoint=endpoint,
        service=service,
        marks=marks,
    )


# ---------------------------------------------------------------------------
# 装配形状：一个函数，三条钩子
# ---------------------------------------------------------------------------

def test_registry_puts_manager_and_service_in_the_container(boot):
    manager = boot.container.require(CLI_MANAGER_KEY)
    service = boot.container.require(CLI_SERVICE_KEY)

    assert isinstance(manager, IpcManager)
    assert isinstance(service, CliService)
    assert service is boot.service
    assert manager.endpoint == boot.endpoint
    # 别名指向同一个对象，不是第二份
    assert boot.container.require("ipc_service") is manager


def test_registry_binds_and_mounts_nothing_yet(boot):
    """登记 ≠ 启动：端点还没 bind，handler 还没挂，命令表也还没装配。"""
    assert not os.path.exists(boot.endpoint)
    assert boot.container.require(CLI_MANAGER_KEY).handler_enabled is False
    assert boot.service.started is False


def test_registry_registers_init_and_exit_hooks(boot):
    """init / exit 来自 ``register_ipc`` 与 cli 各一条；loop 由插件登记。"""
    assert boot.marks["init"] + 1 == len(hooks_map["init"])
    assert boot.marks["exit"] + 2 == len(hooks_map["exit"])
    # loop 不在 registry_cli 里登记：fixture 模拟了插件那一步
    assert boot.marks["loop"] + 1 == len(hooks_map["loop"])
    assert boot.service.started is False          # 只登记，不启动


# ---------------------------------------------------------------------------
# 钩子时序：init 先 bind，loop 才让业务面上线
# ---------------------------------------------------------------------------

def test_init_binds_and_loop_mounts_the_handler(boot):
    manager: IpcManager = boot.container.require(CLI_MANAGER_KEY)

    run_our_hooks("init", boot.marks)
    assert os.path.exists(boot.endpoint)          # 端点在手 = 单实例锁
    assert boot.service.started is False          # 业务面还没上线

    run_our_hooks("loop", boot.marks, object())
    assert boot.service.started is True
    assert manager.handler_enabled is True


def test_exit_unmounts_the_handler_and_removes_the_endpoint(boot):
    run_our_hooks("init", boot.marks)
    run_our_hooks("loop", boot.marks, object())

    run_our_hooks("exit", boot.marks)

    assert boot.service.started is False
    assert boot.container.require(CLI_MANAGER_KEY).handler_enabled is False
    assert not os.path.exists(boot.endpoint)


# ---------------------------------------------------------------------------
# 端到端：按钩子跑起来，走真实协议
# ---------------------------------------------------------------------------

@pytest.fixture
def running(boot):
    """“启动”一次：init → loop；用例结束无论成败都跑 exit 收尾。"""
    run_our_hooks("init", boot.marks)
    run_our_hooks("loop", boot.marks, object())
    try:
        yield boot.container.require(CLI_MANAGER_KEY)
    finally:
        run_our_hooks("exit", boot.marks)


def test_ping_is_answered_by_the_ipc_layer(running: IpcManager):
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        info = client.ping()
    assert info["pid"] is not None
    assert info["endpoint"] == running.endpoint
    assert info["protocol_version"] == PROTOCOL_VERSION
    assert info["handler_enabled"] is True


def test_help_lists_the_builtin_methods(running: IpcManager):
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        result = client.call("help")
    # 注册表里的命令（能自给自足的域，如 keymap / ui）也一并列出
    assert {"help", "version"} <= set(result["methods"])
    assert result["protocol_version"] == PROTOCOL_VERSION


def test_version_reports_both_versions(running: IpcManager):
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        result = client.call("version")
    assert result["version"] == albuswall.__version__
    assert result["protocol_version"] == PROTOCOL_VERSION


def test_unknown_method_is_a_remote_error(running: IpcManager):
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        with pytest.raises(IpcRemoteError) as caught:
            client.call("nope")
    assert caught.value.code == "unknown_command"
    assert caught.value.exit_code == 64          # ExitCode.USAGE_ERROR


def test_bad_params_shape_is_a_remote_error(running: IpcManager):
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        with pytest.raises(IpcRemoteError) as caught:
            client.call_raw({"method": "help", "params": [1, 2]})
    assert caught.value.code == "bad_request"
    assert caught.value.exit_code == 64


def test_unknown_method_keeps_the_endpoint_alive(running: IpcManager):
    """一条坏请求只影响它自己：连接线程吞掉异常，服务继续应答。"""
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        with pytest.raises(IpcRemoteError):
            client.call("nope")
    with IpcClient(running.endpoint, AUTHKEY, timeout=2.0) as client:
        assert client.ping()["endpoint"] == running.endpoint


# ---------------------------------------------------------------------------
# 两个开关：[cli] enabled / [ipc] enabled
#
# 读的是主配置文件里的两个声明项（``CliConf`` / ``IpcConf``）。本仓库的
# ``tests/conftest.py`` 会在每个用例前后清空 ``DefaultNamespace``，而声明只在
# import 时执行一次，所以用例里要先把声明**在用例内部**重做一遍，再走
# ``registry_config`` + ``setup_config`` 读文件——顺序与 ``entry.main._boot`` 一致
# （声明先于加载）。
# ---------------------------------------------------------------------------

def _config_container(tmp_path, text: str) -> Container:
    """装好配置门面的容器：配置目录里先写好 ``text``，再走两个装配阶段。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / CONFIG_FILE_NAME).write_text(text, encoding="utf-8")
    container = Container()
    registry_config(
        container,
        config_dir=config_dir,
        cache_dir=tmp_path / "cache",
    )
    setup_config(container)
    return container


def test_cli_disabled_in_config_keeps_ipc_running(tmp_path, caplog):
    """``[cli] enabled = false``：命令面不挂，IPC 端点照旧 bind（ping 可用）。"""

    @configclass(CONFIG_FILE_NAME, (CLI_SECTION,), namespace=DefaultNamespace)
    class _DeclaredCli:
        enabled: bool = True

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    container = _config_container(tmp_path, "[cli]\nenabled = false\n")
    endpoint = str(tmp_path / "ipc.sock")

    with caplog.at_level("INFO", logger="albuswall.cli.bootstrap"):
        service = registry_cli(container, endpoint=endpoint, authkey=AUTHKEY)

    assert service is None
    assert container.get(CLI_SERVICE_KEY) is None
    manager: IpcManager = container.require(CLI_MANAGER_KEY)
    assert manager is not None
    assert "IPC endpoint stays" in caplog.text

    run_our_hooks("init", marks)
    assert os.path.exists(endpoint)            # IPC 没有被一起禁用
    assert manager.handler_enabled is False    # 但命令面没有上线
    run_our_hooks("exit", marks)
    assert not os.path.exists(endpoint)


def test_ipc_disabled_in_config_makes_cli_refuse(tmp_path, caplog):
    """``[ipc] enabled = false``：warning + 拒绝启动，什么都不登记。"""

    @configclass(CONFIG_FILE_NAME, (IPC_SECTION,), namespace=DefaultNamespace)
    class _DeclaredIpc:
        enabled: bool = True

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    container = _config_container(tmp_path, "[ipc]\nenabled = false\n")
    endpoint = str(tmp_path / "ipc.sock")

    with caplog.at_level("WARNING", logger="albuswall.cli.bootstrap"):
        service = registry_cli(container, endpoint=endpoint, authkey=AUTHKEY)

    assert service is None
    assert container.get(CLI_MANAGER_KEY) is None
    assert container.get(CLI_SERVICE_KEY) is None
    assert "CLI refused to start" in caplog.text
    assert all(len(hooks_map[name]) == marks[name] for name in _HOOK_NAMES)
    assert not os.path.exists(endpoint)


def test_register_ipc_does_not_bind_when_ipc_is_disabled(tmp_path):
    """``[ipc] enabled = false`` 是 IPC 自己的开关：直接登记也不 bind。"""

    @configclass(CONFIG_FILE_NAME, (IPC_SECTION,), namespace=DefaultNamespace)
    class _DeclaredIpc:
        enabled: bool = True

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    container = _config_container(tmp_path, "[ipc]\nenabled = false\n")
    endpoint = str(tmp_path / "ipc.sock")

    register_ipc(container, endpoint=endpoint, authkey=AUTHKEY)

    run_our_hooks("init", marks)
    assert not os.path.exists(endpoint)
    assert container.require(CLI_MANAGER_KEY).handler_enabled is False

    run_our_hooks("exit", marks)
    assert not os.path.exists(endpoint)


def test_the_two_switches_can_be_overridden_explicitly(tmp_path, caplog):
    """显式覆盖优先于配置：给 ``ipc=True`` 时不会被配置里的 ``false`` 拦住。"""
    container = Container()
    endpoint = str(tmp_path / "ipc.sock")

    with caplog.at_level("WARNING", logger="albuswall.cli.bootstrap"):
        refused = registry_cli(
            container, endpoint=endpoint, authkey=AUTHKEY, ipc=False,
        )
    assert refused is None
    assert container.get(CLI_MANAGER_KEY) is None

    service = registry_cli(container, endpoint=endpoint, authkey=AUTHKEY,
                           enabled=True, ipc=True)
    assert isinstance(service, CliService)


# ---------------------------------------------------------------------------
# 包装 / 实现：configue 读出来的开关交给 _registry_cli 装
# ---------------------------------------------------------------------------

def test_the_implementation_takes_resolved_switches_and_reads_no_config(tmp_path):
    """``_registry_cli`` 收的是**布尔定论**：没有门面也能跑，两个开关它照办。

    装饰面（``registry_cli``）负责「问配置」，实现只负责「照着装」—— 于是
    「``ipc`` 为假 → 什么都不登记」这条规则不依赖任何配置状态，喂两个布尔就能验。
    """
    from albuswall.cli.bootstrap import _registry_cli

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    container = Container()
    endpoint = str(tmp_path / "ipc.sock")

    refused = _registry_cli(
        container, namespace=DefaultNamespace,
        endpoint=endpoint, authkey=AUTHKEY, enabled=True, ipc=False,
    )
    assert refused is None
    assert container.get(CLI_MANAGER_KEY) is None
    assert container.get(CLI_SERVICE_KEY) is None
    assert all(len(hooks_map[name]) == marks[name] for name in _HOOK_NAMES)

    # 同一个容器再来一次，这次 IPC 开、命令面关：端点登记、服务不登记
    no_surface = _registry_cli(
        container, namespace=DefaultNamespace,
        endpoint=endpoint, authkey=AUTHKEY, enabled=False, ipc=True,
    )
    assert no_surface is None
    assert container.require(CLI_MANAGER_KEY) is not None
    assert container.get(CLI_SERVICE_KEY) is None


def test_the_wrapper_hands_the_configured_switches_to_the_implementation(
    tmp_path, monkeypatch,
):
    """``registry_cli`` 只做一件事：把配置读成布尔再交出去。"""
    import albuswall.cli.bootstrap as bootstrap

    seen = {}

    def spy(container, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(bootstrap, "_registry_cli", spy)
    container = Container()

    bootstrap.registry_cli(container, endpoint=str(tmp_path / "ipc.sock"))

    # 没有门面 → 默认库 → 两个开关都按启用（True = 布尔，不是配置对象）
    assert seen["ipc"] is True
    assert seen["enabled"] is True
    assert seen["namespace"] is DefaultNamespace


# ---------------------------------------------------------------------------
# 插件装载：命令面由 ``plugins.cli`` 装，不在 ``entry.main._boot`` 里
# ---------------------------------------------------------------------------

class _FakeSurface:
    """``CliService`` 的替身：只记事件。"""

    def __init__(self) -> None:
        self.events: list[str] = []

    def mount(self, container) -> object:
        self.events.append("mount")
        return object()

    def start(self) -> None:
        self.events.append("start")

    def shutdown(self) -> None:
        self.events.append("shutdown")


def test_plugin_registers_the_loop_mount(monkeypatch):
    """``setup`` 期登记端点与服务，``start`` 期登记 loop 钩子。"""
    import albuswall.cli.bootstrap as bootstrap
    from albuswall.plugins.cli import cli as cli_plugin

    surface = _FakeSurface()
    mounted = []

    monkeypatch.setattr(bootstrap, "registry_cli", lambda c: surface)
    monkeypatch.setattr(
        bootstrap, "mount_cli",
        lambda c: mounted.append(c) or True,
    )

    app = CoreApplication()
    container = app.container
    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    # 工厂收的是 PluginContext（与 ``BasePlugin.setup(ctx)`` 同一个对象）
    lifecycle = cli_plugin(_context(app))      # setup 期（phase 2）
    assert lifecycle is not None
    start, stop = lifecycle
    # 装配期不登记 loop：那时还排在 main_loop_service.start() 之前
    assert len(hooks_map["loop"]) == marks["loop"]

    start()                                    # exec 期、init 之后
    assert len(hooks_map["loop"]) == marks["loop"] + 1

    run_our_hooks("loop", marks, object())
    assert mounted == [container]
    assert surface.events == []                # mount/start 由 mount_cli 负责

    stop()
    assert surface.events == ["shutdown"]


def test_plugin_stays_out_when_the_surface_is_disabled(monkeypatch):
    """``[ipc]`` / ``[cli]`` 关闭时 ``registry_cli`` 返回 None：插件不挂任何东西。"""
    import albuswall.cli.bootstrap as bootstrap
    from albuswall.plugins.cli import cli as cli_plugin

    monkeypatch.setattr(bootstrap, "registry_cli", lambda c: None)

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    assert cli_plugin(_context(CoreApplication())) is None
    assert all(len(hooks_map[name]) == marks[name] for name in _HOOK_NAMES)


def test_main_boot_does_not_assemble_the_cli():
    """``entry.main._boot`` 不装配命令面——装载点是插件。

    唯一允许的 cli 引用是 ``[cli]`` 段的**声明**（``cli/conf.py``）：配置器
    只填充已声明的行，声明必须早于 ``setup_config``，而插件要到 phase 2 才
    被 import。
    """
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "src" / "albuswall" / "entry" / "main.py"
    ).read_text()
    # 文档里可以提名字，但不得出现在代码里（去掉注释与字符串后再判）
    code = "\n".join(
        line for line in source.splitlines()
        if not line.lstrip().startswith("#")
    )
    body = code.split('"""')
    executable = "".join(body[::2])          # 去掉模块 / 函数 docstring
    assert "registry_cli(" not in executable
    assert "mount_cli(" not in executable
    cli_imports = [
        line.strip() for line in source.splitlines()
        if line.startswith("from albuswall.cli")
    ]
    assert cli_imports == ["from albuswall.cli.conf import CliConf  # noqa: F401"]
