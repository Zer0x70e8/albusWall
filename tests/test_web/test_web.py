# test_web: Web 界面 —— 被动主循环、选项登记、HTTP 表面。

"""这里钉住三件事：

1. **主循环真的能跑**：:class:`~albuswall.web.application.WebApplication` 把 ASGI
   应用交给 uvicorn、阻塞到退出、把退出码带出来；
2. **跨线程投递真的通**：``call_soon`` 把回调排回**跑 uvicorn 的那个线程**（服务层
   写入口的线程边界全靠它）；
3. **插件只登记选项**：``builtin_web`` 不碰容器 —— ``[ui] ui = web`` 才登记
   ``main_loop`` 的 ``web`` 候选，选不选它由 ``[plugin] main_loop`` 决定。

界面那一层（路由）只测**契约**：读走容器里的服务、写走
``main_loop_service.call``。真正的数据来自主进程的服务，用例里用替身替它们 ——
这里要证明的是「这一层把请求翻译成服务调用」，不是「服务本身查得对」。
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from albuswall.configue import (
    ConfigItem,
    DefaultNamespace,
    register_file,
    register_item,
    set_value,
)
from albuswall.configue.bootstrap import UI_FILE
from albuswall.core.application import CoreApplication
from albuswall.core.container import Container
from albuswall.core.main_loop import MainLoop
from albuswall.core.options import MAIN_LOOP_KEY
from albuswall.core.plugins import PluginContext
from albuswall.core.registry import hooks_map
from albuswall.dto.album import Album, Asset
from albuswall.dto.asset import FavoriteResult
from albuswall.plugins.builtin_web import WEB_OPTION, builtin_web, web_requested

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 等服务器起来 / 收尾的上限（秒）。本机回环足够，给宽一点避免慢机器上抖动。
_WAIT_SECONDS = 15.0


# ===========================================================================
# 用的东西
# ===========================================================================

def _context(app: CoreApplication) -> PluginContext:
    """给 ``plugins.builtin_web`` 的工厂一个上下文。

    工厂收 :class:`~albuswall.core.plugins.PluginContext`（不再是容器本体）：
    ``ctx.provide_option`` 记来源、``ctx.on("init", first=True)`` 插队，都靠它。
    """
    return PluginContext(name="builtin_web", container=app.container, app=app)


def _free_port() -> int:
    """找一个空闲的 TCP 端口（bind 0 → 拿系统分的那个号）。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http(
        base: str,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    """发一个请求，返回 ``(状态码, 正文)``；HTTP 错误也返回，不抛。"""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=_WAIT_SECONDS) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


class _Served:
    """把 :class:`WebApplication` 跑在一个后台线程里，主线程发请求。

    ``run()`` 只在主线程装信号处理器，所以在别的线程里跑它正好什么信号都不碰
    （用例不该改进程的信号处理器）。退出走 ``quit()``，与 ``SIGTERM`` 同一路径。
    """

    def __init__(self, app: Any) -> None:
        self.app = app
        self.loop = _new_loop(app, _free_port())

    def __enter__(self) -> _Served:
        self._thread = threading.Thread(
            target=self.loop.run, name="web-test", daemon=True)
        self._thread.start()
        self._wait_ready()
        return self

    def __exit__(self, *_exc: object) -> None:
        # 不给退出码：用例自己 quit(code) 过的话，那个码要留着
        self.loop.quit()
        self._thread.join(timeout=_WAIT_SECONDS)
        assert not self._thread.is_alive(), "the web main loop did not stop"

    @property
    def base(self) -> str:
        host, port = self.loop.address
        return f"http://{host}:{port}"

    def _wait_ready(self) -> None:
        """轮询到「端口有人应答」为止；起不来就带着日志失败。"""
        deadline = time.monotonic() + _WAIT_SECONDS
        while time.monotonic() < deadline:
            if not self._thread.is_alive():
                raise AssertionError(
                    f"the web main loop exited early (code={self.loop.code})")
            try:
                with socket.create_connection(self.loop.address, timeout=0.5):
                    return
            except OSError:
                time.sleep(0.05)
        raise AssertionError(
            f"the web server did not listen on {self.loop.address} "
            f"within {_WAIT_SECONDS}s")


def _new_loop(app: Any, port: int) -> Any:
    """造一个挂在 ``app`` / ``port`` 上的 Web 主循环。"""
    from albuswall.web.application import WebApplication

    loop = WebApplication()
    loop.set_app(app)
    loop.set_address("127.0.0.1", port)
    return loop


@contextmanager
def _ping_app() -> Iterator[Any]:
    """一个最小的 ASGI 应用：只有 ``/ping``。"""
    fastapi = pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")

    app = fastapi.FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"pong": True}

    yield app


def _album(title: str) -> Album:
    return Album(uuid=uuid4(), title=title, description=f"{title} album")


def _asset(album: Album) -> Asset:
    return Asset(
        uuid=uuid4(),
        file_path="smoke/sample.png",
        original_name="sample.png",
        mime_type="image/png",
        file_hash="0" * 32,
        source_id=0,
        is_favorite=False,
    )


class _FakeView:
    """``view_service`` 的替身：相册 / 资产都是固定的那几个。"""

    def __init__(self) -> None:
        self.album = _album("All")
        self.asset = _asset(self.album)
        self.listed: list[tuple[UUID, int, int]] = []

    def list_album_uuids(self) -> list[UUID]:
        return [self.album.uuid]

    def get_album(self, album_uuid: Any, **_kwargs: Any) -> Album | None:
        return self.album if album_uuid == self.album.uuid else None

    def list_assets(
            self, album_uuid: Any, *, offset: int = 0, limit: int = 100,
    ) -> list[Asset]:
        self.listed.append((album_uuid, offset, limit))
        return [self.asset][offset:offset + limit]


class _FakeQueryService:
    """``query_service`` 的替身：记下每次求值的参数，回一页固定的结果。

    路由那一层只该证明一件事：**把请求翻译成服务调用**（表达式、分页原样给下去，
    结果包成 JSON）。真正的语法与求值在 ``tests/test_query.py`` 里钉。
    """

    def __init__(self, item: Asset | None = None) -> None:
        self.item = item
        self.runs: list[tuple[str, int, int]] = []
        self.cursors: list[str | None] = []

    def run(
            self, text: str, *, offset: int = 0, limit: int = 100,
            cursor: str | None = None,
    ):
        from albuswall.service.query import QueryPage

        self.runs.append((text, offset, limit))
        self.cursors.append(cursor)
        items = [self.item] if self.item is not None else []
        return QueryPage(
            items=items, total=len(items),
            order_key="taken_at_asc", expr=text.strip(),
            sort=("-taken",), pagination="cursor", next_cursor=None)

    def visibility_for(self, text: str):
        """详情页读单张资产时用的可见性口径（只认 ``include-hidden:true``）。"""
        from albuswall.common.enums.visibility import HiddenReason
        from albuswall.dto.visibility import AssetVisibility

        if "include-hidden:true" in text:
            return AssetVisibility.of(HiddenReason.USER_HIDDEN)
        return None


class _FakeMainLoopService:
    """``main_loop_service`` 的替身：记下**是否**有写操作来排队。"""

    def __init__(self) -> None:
        self.calls = 0
        self.threads: list[str] = []

    def call(self, fn: Any) -> Any:
        self.calls += 1
        self.threads.append(threading.current_thread().name)
        return fn()


class _FakeOps:
    """``asset_ops_service`` 的替身：只实现用例要用的那个写入口。"""

    def __init__(self) -> None:
        self.written: list[tuple[UUID, bool]] = []

    def set_favorite(self, asset_uuid: Any, favorite: bool) -> FavoriteResult:
        self.written.append((asset_uuid, favorite))
        return FavoriteResult(asset_uuid=UUID(str(asset_uuid)), outcome="updated",
                              previous_value=not favorite)


# ===========================================================================
# 主循环：run / quit / call_soon
# ===========================================================================

def test_the_loop_serves_its_asgi_app_and_quits_with_a_code() -> None:
    """跑起来能应答，``quit()`` 之后 ``run()`` 返回那个退出码。"""
    with _ping_app() as app, _Served(app) as served:
        status, body = _http(served.base, "/ping")
        assert status == 200
        assert json.loads(body) == {"pong": True}

        served.loop.quit(0)
    assert served.loop.code == 0


def test_a_signal_code_set_through_quit_is_returned_as_the_exit_code() -> None:
    """退出码语义与其它主循环一致：信号 = ``128 + signum``（此处 143 = SIGTERM）。"""
    with _ping_app() as app, _Served(app) as served:
        served.loop.quit(143)
    assert served.loop.code == 143


def test_call_soon_runs_the_callback_on_the_loop_thread() -> None:
    """``call_soon`` 把回调排回**跑 uvicorn 的那个线程**（服务层写入口的边界）。"""
    with _ping_app() as app, _Served(app) as served:
        done = threading.Event()
        seen: dict[str, Any] = {}

        def callback() -> None:
            seen["thread"] = threading.current_thread().name
            done.set()

        served.loop.call_soon(callback)

        assert done.wait(timeout=_WAIT_SECONDS), "the callback never ran"
    assert served.loop is not None
    assert seen["thread"] == "web-test"


def test_call_soon_before_run_reports_that_the_loop_is_unavailable() -> None:
    """主循环还没起来：抛 ``NotImplementedError``，让服务层退化为同步执行。

    ``MainLoopService.call`` 就是靠这一条区分「没有可用主循环」和「循环坏了」的
    （见 ``service/main_loop_service.py`` 的分支 2/3）。
    """
    from albuswall.web.application import WebApplication

    loop = WebApplication()

    with pytest.raises(NotImplementedError):
        loop.call_soon(lambda: None)


def test_running_without_an_app_fails_loudly_instead_of_hanging() -> None:
    """装配层没跑过（没有 ASGI 应用）：返回非零退出码，不挂住进程。"""
    from albuswall.web.application import WebApplication

    loop = WebApplication()

    assert loop.run() == 1
    assert loop.code == 1


def test_the_web_loop_is_a_main_loop() -> None:
    """它占的就是主循环那个位置：``MainLoop`` 的一个实现。"""
    from albuswall.web.application import WebApplication

    assert issubclass(WebApplication, MainLoop)


# ===========================================================================
# 插件：只登记选项，不碰容器
# ===========================================================================

@pytest.fixture
def ui_ini() -> Any:
    """声明 ``[ui] ui``（住在 ``ui.ini``），交出一个「把它写成某个值」的开关。"""
    register_file(DefaultNamespace, UI_FILE)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("ui", "ui"), file=UI_FILE, annotation=str,
                   default="builtin"),
    )

    def write(value: str) -> None:
        set_value(DefaultNamespace, UI_FILE, ("ui", "ui"), value)

    return write


@pytest.fixture
def main_loop_row() -> Any:
    """声明 ``[plugin] main_loop``（住在主配置），交出一个写它的开关。"""
    register_file(DefaultNamespace, "config.ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("plugin", MAIN_LOOP_KEY), file="config.ini",
                   annotation=str, default="builtin"),
    )

    def write(value: str) -> None:
        set_value(DefaultNamespace, "config.ini",
                  ("plugin", MAIN_LOOP_KEY), value)

    return write


@pytest.fixture
def clean_init_hooks() -> Iterator[None]:
    """插件会把 hook 插进**全局** ``hooks_map``：用完放回去。"""
    before = list(hooks_map["init"])
    try:
        yield
    finally:
        hooks_map["init"][:] = before


def test_the_plugin_stands_down_when_ui_ui_is_not_web(ui_ini: Any) -> None:
    """``[ui] ui`` 没点名 web：连 fastapi 都不 import，什么都不登记。"""
    pytest.importorskip("fastapi")
    ui_ini("builtin")

    app = CoreApplication()
    before = list(hooks_map["init"])

    assert web_requested(app.container) is False
    assert builtin_web(_context(app)) is None
    assert app.options.names(MAIN_LOOP_KEY) == ("headless",)
    assert hooks_map["init"] == before


def test_the_plugin_offers_the_web_option_and_the_host_publishes_it(
        ui_ini: Any, main_loop_row: Any, clean_init_hooks: None) -> None:
    """``[ui] ui = web`` 登记候选；``[plugin] main_loop = web`` 由宿主选它。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    ui_ini("web")
    main_loop_row(WEB_OPTION)

    app = CoreApplication()
    builtin_web(_context(app))

    # 插件只登记候选，不碰容器：那个键在宿主 resolve 之前是空的
    assert WEB_OPTION in app.options.names(MAIN_LOOP_KEY)
    assert app.container.get(MAIN_LOOP_KEY) is None

    loop = app.resolve_option(MAIN_LOOP_KEY)

    from albuswall.web.application import WebApplication

    assert isinstance(loop, WebApplication)
    # 宿主要求的东西在「那个键」上，选出来的东西在「web_loop」上也看得见
    assert app.container.require(MAIN_LOOP_KEY) is loop
    assert app.container.get("web_loop") is loop
    # init hook 插在最前面：其它插件的 on_init 跑之前界面就装好了
    assert hooks_map["init"], "the plugin registered no init hook"


def test_the_plugin_warns_when_the_host_did_not_select_the_web_loop(
        ui_ini: Any, main_loop_row: Any, clean_init_hooks: None,
        caplog: pytest.LogCaptureFixture) -> None:
    """点了界面实现却没选主循环：日志里说清该写哪一行，并照旧回落 headless。"""
    pytest.importorskip("fastapi")
    ui_ini("web")
    main_loop_row("builtin")             # 默认值：没改过

    app = CoreApplication()
    with caplog.at_level("WARNING"):
        builtin_web(_context(app))

    assert any(
        "main_loop = web" in record.message for record in caplog.records
    ), "the misconfiguration was not explained in the log"

    loop = app.resolve_option(MAIN_LOOP_KEY)

    assert type(loop).__name__ == "HeadlessMainLoop"


def test_the_command_line_loop_choice_needs_no_config_edit(
        ui_ini: Any, main_loop_row: Any, clean_init_hooks: None) -> None:
    """``--main-loop web`` 一个参数就够了：两个配置文件都还是出厂值。

    「命令行压过配置行」的整条链：``entry.main._boot`` 把词写进容器 →
    ``configured_main_loop`` 先问容器 → 选择器据此选中 ``web`` 候选，且
    ``builtin_web`` 不再为「没选 web 界面」报警（命令行已经明确点名了）。

    连 ``[ui] ui``（界面实现那把开关）也不必改：选项名和界面实现是同一个词，
    所以 ``--main-loop web`` 同时就是「FastAPI 进进程」那句话 —— 见
    :func:`albuswall.plugins.builtin_web.web_requested`。
    """
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY
    from albuswall.web.application import WebApplication

    ui_ini("builtin")                            # 连 ui.ini 都没动
    main_loop_row("builtin")                     # 配置行也没动

    app = CoreApplication()
    app.container.set(MAIN_LOOP_CHOICE_KEY, WEB_OPTION)
    assert web_requested(app.container) is True
    builtin_web(_context(app))

    loop = app.resolve_option(MAIN_LOOP_KEY)

    assert isinstance(loop, WebApplication)
    assert app.container.get("web_loop") is loop


def test_the_command_line_picks_the_implementation_not_only_the_loop(
        ui_ini: Any) -> None:
    """命令行点名哪个选项，哪套界面就进进程 —— 另一套连 import 都不做。

    ``[ui] ui`` 与 ``--main-loop`` 说的是同一件事的两个名字（``builtin`` /
    ``web``），所以命令行给 ``headless`` 时两套都 stand down：进程里既没有 Qt
    也没有 FastAPI。
    """
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY
    from albuswall.plugins.builtin_ui import ui_requested

    container = CoreApplication().container
    ui_ini("builtin")                            # 持久偏好是 Qt

    assert web_requested(container) is False
    assert ui_requested(container) is True

    container.set(MAIN_LOOP_CHOICE_KEY, WEB_OPTION)
    assert web_requested(container) is True
    assert ui_requested(container) is False

    container.set(MAIN_LOOP_CHOICE_KEY, "headless")
    assert web_requested(container) is False
    assert ui_requested(container) is False


def test_an_explicit_command_line_choice_keeps_the_plugin_quiet(
        ui_ini: Any, main_loop_row: Any, clean_init_hooks: None,
        caplog: pytest.LogCaptureFixture) -> None:
    """命令行点了别的主循环（比如 ``--main-loop headless``）：不再劝用户改配置。

    那条 WARNING 是给「忘了改配置」的人看的；命令行是明确的选择，不该被念。
    """
    pytest.importorskip("fastapi")
    from albuswall.plugin.conf import MAIN_LOOP_CHOICE_KEY

    ui_ini("web")
    main_loop_row("builtin")

    app = CoreApplication()
    app.container.set(MAIN_LOOP_CHOICE_KEY, "headless")
    with caplog.at_level("WARNING"):
        builtin_web(_context(app))

    assert not [
        record for record in caplog.records
        if "main_loop = web" in record.message
    ]


# ===========================================================================
# HTTP 表面：读走容器里的服务，写走 main_loop_service
# ===========================================================================

@contextmanager
def _web_ui(view: _FakeView | None = None,
            loop_service: _FakeMainLoopService | None = None,
            ops: _FakeOps | None = None) -> Iterator[tuple[str, Container]]:
    """把真正的 ``create_app(container)`` 跑起来，容器里放替身服务。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from albuswall.web.server import create_app

    container = Container()
    container.set("main_loop_service", loop_service)
    if view is not None:
        container.set("view_service", view)
    if ops is not None:
        container.set("asset_ops_service", ops)

    with _Served(create_app(container)) as served:
        yield served.base, container


def test_health_answers_without_touching_any_service() -> None:
    """探活：不取服务也能答（主进程还活着这件事本身就值得问）。"""
    with _web_ui() as (base, _container):
        status, body = _http(base, "/api/health")

    assert status == 200
    assert json.loads(body)["status"] == "ok"
    assert json.loads(body)["ui"] == "web"


def test_albums_are_read_straight_from_the_view_service() -> None:
    """读路径：请求线程直接调服务（与 IPC 的 worker 线程同一条规矩）。"""
    view = _FakeView()
    with _web_ui(view) as (base, _container):
        status, body = _http(base, "/api/albums")

    assert status == 200
    albums = json.loads(body)
    assert [album["title"] for album in albums] == ["All"]
    # UUID 被转成了字符串（DTO 是 dataclass + UUID，不是 pydantic 模型）
    assert albums[0]["uuid"] == str(view.album.uuid)


def test_assets_are_paged_through_the_same_call_as_the_ipc_command() -> None:
    view = _FakeView()
    with _web_ui(view) as (base, _container):
        status, body = _http(
            base, f"/api/albums/{view.album.uuid}/assets?offset=0&limit=7")

    assert status == 200
    page = json.loads(body)
    assert page["items"][0]["uuid"] == str(view.asset.uuid)
    # 分页参数被原样交给了 service（口径与 IPC 的 album.assets 同源）
    assert view.listed == [(view.album.uuid, 0, 7)]


def test_the_query_endpoint_hands_the_expression_to_the_query_service() -> None:
    """搜索 / 排序那一行表达式原样交给 ``query_service``，结果包成 JSON。"""
    view = _FakeView()
    query = _FakeQueryService(view.asset)
    with _web_ui(view) as (base, container):
        container.set("query_service", query)
        status, body = _http(
            base, "/api/query/assets", method="POST",
            body={"expr": "in:abc tag:旅行 order:id_asc", "offset": 0, "limit": 7},
        )

    assert status == 200
    page = json.loads(body)
    assert query.runs == [("in:abc tag:旅行 order:id_asc", 0, 7)]
    assert page["items"][0]["uuid"] == str(view.asset.uuid)
    assert page["total"] == 1
    assert page["order"] == "taken_at_asc"
    assert page["expr"] == "in:abc tag:旅行 order:id_asc"
    # 排序链 / 分页方式 / 下一页 cursor 都在响应里（cursor 分页 + 尾部 offset 双口径）
    assert page["sort"] == ["-taken"]
    assert page["pagination"] == "cursor"
    assert page["next_cursor"] is None
    assert query.cursors == [None]


def test_the_query_endpoint_takes_the_tail_page_in_one_request() -> None:
    """``tail`` = 取末尾那一页：网格的默认落点在最后一格，首屏要一次到位。

    实现是"先量总数再算起点"——**两次**求值同一个表达式，但只发一次请求。
    """
    view = _FakeView()
    query = _FakeQueryService(view.asset)
    with _web_ui(view) as (base, container):
        container.set("query_service", query)
        status, body = _http(
            base, "/api/query/assets", method="POST",
            body={"expr": "order:taken_at_asc", "limit": 7, "tail": True},
        )

    assert status == 200
    page = json.loads(body)
    assert page["total"] == 1
    assert page["offset"] == 0                       # total < limit → 起点就是 0
    assert len(query.runs) == 1                      # 量总数那一趟已经带回了这一页


@pytest.mark.parametrize("limit", [0, 5000])
def test_the_query_endpoint_rejects_a_bad_page_size(limit: int) -> None:
    view = _FakeView()
    query = _FakeQueryService(view.asset)
    with _web_ui(view) as (base, container):
        container.set("query_service", query)
        status, _body = _http(
            base, "/api/query/assets", method="POST",
            body={"expr": "", "limit": limit},
        )

    assert status == 400
    assert query.runs == []


def test_a_write_goes_through_the_main_loop_service() -> None:
    """写路径：排队回主循环线程 —— 请求处理器自己是跑在线程池里的。"""
    view, loop_service, ops = _FakeView(), _FakeMainLoopService(), _FakeOps()
    with _web_ui(view, loop_service, ops) as (base, _container):
        status, body = _http(
            base, f"/api/assets/{view.asset.uuid}/favorite",
            method="POST", body={"favorite": True},
        )

    assert status == 200
    assert json.loads(body)["outcome"] == "updated"
    assert ops.written == [(view.asset.uuid, True)]
    # 关键契约：写入口**没有**在请求线程里直接跑
    assert loop_service.calls == 1
    assert loop_service.threads != ["MainThread"]


def test_a_thumbnail_that_does_not_exist_yet_is_a_404(tmp_path: Path) -> None:
    """没有缩略图就老实回 404（按需生成，第一次打开时可能还没来得及出图）。"""

    class _ThumbRepo:
        def get_paths(self, _uuid: Any) -> None:
            return None

    with _web_ui() as (base, container):
        container.set("thumbnail_repo", _ThumbRepo())
        status, _body = _http(base, f"/api/assets/{uuid4()}/thumbnail")

    assert status == 404


def test_a_404_thumbnail_asks_the_thumbnail_service_to_generate_that_one() -> None:
    """还没出图的 404 要顺手把**这一张**排进生成队列。

    这是「整片缩略图出不来」的修法：Web 网格一页 60 张，而 ``request_bulk`` 一次
    最多排 ``batch_size``（默认 32）个 —— 只靠 ``ViewService.assets_viewed`` 那条
    **按页**广播，每页排在后面的那二十几张永远排不上（滚回去重看也不会再广播：
    那一页已经加载过了）。端点自己排（``request``，上限 1）就把「谁被看到谁生成」
    交回给请求本身，页大小与 ``batch_size`` 的差值不再决定谁出图。
    """

    class _ThumbRepo:
        def get_paths(self, _uuid: Any) -> None:
            return None

    class _ThumbService:
        def __init__(self) -> None:
            self.requested: list[Any] = []

        def request(self, asset_uuid: Any, *, visibility: Any = None) -> bool:
            self.requested.append(asset_uuid)
            return True

    asset_uuid = uuid4()
    with _web_ui() as (base, container):
        container.set("thumbnail_repo", _ThumbRepo())
        thumbs = _ThumbService()
        container.set("thumbnail_service", thumbs)
        status, _body = _http(
            base, f"/api/assets/{asset_uuid}/thumbnail?spec=small")

    assert status == 404
    assert [str(uuid) for uuid in thumbs.requested] == [str(asset_uuid)]


def test_a_404_thumbnail_asks_for_a_scope_that_includes_hidden() -> None:
    """404 排任务用的可见性口径必须放行"用户隐藏"。

    「被隐藏」库视图里那些资产界面上看得见、网格照样来取缩略图；生成侧
    ``get_task_input(visibility)`` 按口径过滤，用 ``TRASH``（只放行"删除"）
    就永远返回 None → 任务判成永久失败 → 那一页永远只有占位图。
    """

    class _ThumbRepo:
        def get_paths(self, _uuid: Any) -> None:
            return None

    class _ThumbService:
        def __init__(self) -> None:
            self.visibilities: list[Any] = []

        def request(self, asset_uuid: Any, *, visibility: Any = None) -> bool:
            self.visibilities.append(visibility)
            return True

    asset_uuid = uuid4()
    with _web_ui() as (base, container):
        container.set("thumbnail_repo", _ThumbRepo())
        thumbs = _ThumbService()
        container.set("thumbnail_service", thumbs)
        status, _body = _http(
            base, f"/api/assets/{asset_uuid}/thumbnail?spec=small")

    assert status == 404
    from albuswall.common.enums.visibility import HiddenReason

    (visibility,) = thumbs.visibilities
    assert visibility is not None
    assert visibility.allows(HiddenReason.USER_HIDDEN)
    assert not visibility.allows(HiddenReason.SOURCE_OFFLINE)


def test_a_thumbnail_service_that_blows_up_does_not_turn_404_into_500() -> None:
    """排不上任务（队列没了 / 服务没起来）时仍旧老实 404，不甩 500 给前端。"""

    class _ThumbRepo:
        def get_paths(self, _uuid: Any) -> None:
            return None

    class _ThumbService:
        def request(self, *_args: Any, **_kwargs: Any) -> bool:
            raise RuntimeError("the task queue is gone")

    with _web_ui() as (base, container):
        container.set("thumbnail_repo", _ThumbRepo())
        container.set("thumbnail_service", _ThumbService())
        status, _body = _http(base, f"/api/assets/{uuid4()}/thumbnail")

    assert status == 404


def test_a_thumbnail_that_is_on_disk_is_served_without_asking_for_a_regeneration(
        tmp_path: Path) -> None:
    """图已经在盘上：直接把字节交出去，既不再排任务也不再拼路径。"""
    from albuswall.dto.thumbnail.paths import ThumbnailPaths

    (tmp_path / "thumb-small.png").write_text("a-png-file", encoding="utf-8")

    class _ThumbRepo:
        def get_paths(self, _uuid: Any) -> Any:
            return ThumbnailPaths(base=str(tmp_path), small="thumb-small.png")

    class _ThumbService:
        def __init__(self) -> None:
            self.requested: list[Any] = []

        def request(self, asset_uuid: Any, **_kwargs: Any) -> bool:
            self.requested.append(asset_uuid)
            return True

    with _web_ui() as (base, container):
        container.set("thumbnail_repo", _ThumbRepo())
        thumbs = _ThumbService()
        container.set("thumbnail_service", thumbs)
        status, body = _http(
            base, f"/api/assets/{uuid4()}/thumbnail?spec=small")

    assert status == 200
    assert body == "a-png-file"
    assert thumbs.requested == []


def test_an_unknown_thumbnail_spec_is_a_400() -> None:
    with _web_ui() as (base, container):
        container.set("thumbnail_repo", object())
        status, _body = _http(
            base, f"/api/assets/{uuid4()}/thumbnail?spec=wide")

    assert status == 400


def test_the_page_shell_is_shipped_with_the_package() -> None:
    """首页壳是随包的非 .py 资源：少了它首页就是 404，所以这里钉住。"""
    from albuswall.web.server import INDEX_FILE

    assert INDEX_FILE.is_file()
    assert "AlbusWall" in INDEX_FILE.read_text(encoding="utf-8")


# ===========================================================================
# 界面内容：首页壳、静态资源、以及四个浮层页要用的那些端点
# ===========================================================================
#
# 这一组用例钉的是「Web 界面这一层把请求翻译成服务调用」——数据本身由服务单测覆盖，
# 这里只看：路由读的是哪个服务、参数有没有原样传下去、写有没有排队回主循环线程、
# 保底行为（缺服务 503 / 找不到 404）对不对。


def test_the_page_shell_references_assets_that_ship_with_the_package() -> None:
    """首页壳里每一个 ``/static/…`` 引用都必须真在包里。

    界面内容全在静态资源里（没有构建步骤），少一个文件就是「页面打开是白屏」——
    所以这里把 index.html 的引用逐个对一遍磁盘。
    """
    import re

    from albuswall.web.server import INDEX_FILE, STATIC_DIR

    html = INDEX_FILE.read_text(encoding="utf-8")
    references = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)

    assert references, "the shell references no static asset at all"
    for reference in references:
        relative = reference.removeprefix("/static/").lstrip("/")
        assert (STATIC_DIR / relative).is_file(), f"{reference} is missing"


def test_the_static_mount_serves_the_stylesheets_and_scripts() -> None:
    """静态资源挂在 ``/static`` 上：浏览器直接取，不经 Python 路由。"""
    with _web_ui() as (base, _container):
        style, css = _http(base, "/static/css/theme.css")
        script, js = _http(base, "/static/js/app.js")

    assert style == 200 and "--pill-l" in css
    assert script == 200 and "initContent" in js


class _RichView(_FakeView):
    """多一点读方法的 ``view_service`` 替身（详情 / 导航 / 原图路径要用）。"""

    def __init__(self) -> None:
        super().__init__()
        self.other = _album("Travel")
        self.physical = _album("Trip")
        self.full_path: str | None = None
        self.albums_of_asset: list[UUID] = []

    def list_album_uuids(self) -> list[UUID]:
        return [self.album.uuid, self.other.uuid, self.physical.uuid]

    def get_album(self, album_uuid: Any, **_kwargs: Any) -> Album | None:
        for album in (self.album, self.other, self.physical):
            if album_uuid == album.uuid:
                return album
        return None

    def get_scope(self, album_uuid: Any) -> str | None:
        return "active" if album_uuid == self.album.uuid else None

    def get_asset(self, asset_uuid: Any, **_kwargs: Any) -> Asset | None:
        return self.asset if str(asset_uuid) == str(self.asset.uuid) else None

    def get_asset_uuids(self, album_uuid: Any, **_kwargs: Any) -> list[UUID]:
        return [self.asset.uuid]

    def list_asset_album_uuids(self, _asset_uuid: Any) -> list[UUID]:
        return list(self.albums_of_asset)

    def get_asset_neighbours(
            self, _album_uuid: Any, _asset_uuid: Any, **_kwargs: Any,
    ) -> tuple[UUID | None, UUID | None, int, int]:
        return (None, None, 1, 1)

    def get_asset_full_path(
            self, _asset_uuid: Any, *, visibility: Any = None,
    ) -> str | None:
        return self.full_path


class _RecordingView(_RichView):
    """记下详情页读资产时传进来的可见性口径（单张读的回归用）。"""

    def __init__(self) -> None:
        super().__init__()
        self.visibilities: list[Any] = []

    def get_asset(self, asset_uuid: Any, **kwargs: Any) -> Asset | None:
        self.visibilities.append(kwargs.get("visibility"))
        return super().get_asset(asset_uuid)

    def scope_visibility(self, _album_uuid: Any) -> Any:
        from albuswall.dto.visibility import HIDDEN_VIEW

        return HIDDEN_VIEW


class _FakeTagService:
    """``tag_service`` 的替身：搜索 / 标签内资产 / ensure_path 各记一笔。

    整理那一半（树 / 建 / 改名 / 删）也在这里：替身只把「这一层把请求翻译成了
    哪个服务调用」记下来，真正的规则（重名、级联、孤儿）在 ``TagService`` 里。
    """

    def __init__(self, tag: Any) -> None:
        self.tag = tag
        self.searched: list[tuple[str, Any, str]] = []
        self.paths: list[str] = []
        self.asset_uuid_calls: list[str] = []
        self.created: list[tuple[str, Any]] = []
        self.renamed: list[tuple[Any, str]] = []
        self.deleted: list[tuple[Any, bool]] = []
        #: ``delete(uuid, cascade=False)`` 时要抛 ``TagHasChildren`` 的子标签表。
        self.children_of: dict[str, list[str]] = {}
        #: ``list_tree`` 收到的孤儿策略。
        self.policies: list[str] = []
        #: 子标签固定一个 id：``list_tree`` 与 ``list_with_stats`` 两次读要能对上。
        self.child = _tag("japan")

    def search(
            self, keyword: str, *, album_uuid: Any = None, scope: str = "active",
            limit: int = 20,
    ) -> list[Any]:
        from albuswall.dto.tag.query import TagMatch

        self.searched.append((keyword, album_uuid, scope))
        return [TagMatch(tag=self.tag, asset_count=3, path="travel/japan")]

    def asset_uuids(
            self, tag_uuid: Any, *, scope: str = "active",
            include_descendants: bool = True,
    ) -> list[UUID]:
        self.asset_uuid_calls.append(str(tag_uuid))
        return [self.tag_asset_uuid]

    def ensure_path(self, text: str) -> Any:
        self.paths.append(text)
        return self.tag.uuid

    def get(self, _uuid: Any) -> Any:
        return self.tag

    # ---- 整理：树 / 建 / 改名 / 删 ----
    def list_tree(self, *, orphan_policy: str = "hide") -> list[Any]:
        from albuswall.dto.tag.query import TagTreeNode

        self.policies.append(orphan_policy)
        return [TagTreeNode(tag=self.tag, children=(
            TagTreeNode(tag=self.child, children=(), depth=1, path=("travel",)),
        ))]

    def list_with_stats(self, *, include_subtree: bool = False) -> list[Any]:
        from albuswall.dto.tag.query import TagWithStats

        return [
            TagWithStats(tag=self.tag, asset_count=3, child_count=1,
                         subtree_asset_count=5),
            TagWithStats(tag=self.child, asset_count=2, child_count=0,
                         subtree_asset_count=2),
        ]

    def list_orphans(self) -> list[Any]:
        return [_tag("orphan")]

    def create(self, name: str, parent_uuid: Any = None, **_kwargs: Any) -> Any:
        self.created.append((name, parent_uuid))
        return self.tag.uuid

    def rename(self, tag_uuid: Any, new_name: str) -> None:
        self.renamed.append((tag_uuid, new_name))

    def delete(self, tag_uuid: Any, *, cascade: bool = False) -> None:
        from albuswall.service.tag.errors import TagHasChildren

        children = self.children_of.get(str(tag_uuid), [])
        if children and not cascade:
            raise TagHasChildren(str(tag_uuid), children)
        self.deleted.append((tag_uuid, cascade))

    def path_label(self, _tag_uuid: Any) -> str:
        return "travel"


class _FakeAssetTagService:
    """``asset_tag_service`` 的替身：读当前标签 + 记全量设置的入参。"""

    def __init__(self, tag: Any, asset_uuid: UUID) -> None:
        self.tag = tag
        self.asset_uuid = asset_uuid
        self.sets: list[list[Any]] = []

    def list_of_asset(self, _asset_uuid: Any) -> list[Any]:
        return [self.tag]

    def set(self, _asset_uuid: Any, tag_uuids: Any) -> dict[str, Any]:
        self.sets.append(list(tag_uuids))
        return {"added": 1, "removed": 0, "existing": 0, "skipped_uuids": ()}


class _FakeAlbumService:
    """``album_service`` 的替身：建 / 改 / 删都记下来。"""

    def __init__(self) -> None:
        self.created: list[Any] = []
        self.patched: list[tuple[Any, Any]] = []
        self.deleted: list[tuple[Any, bool]] = []

    def create(self, album: Any) -> Album:
        self.created.append(album)
        return Album(uuid=uuid4(), title=album.title, description=album.description)

    def update(self, album_uuid: Any, patch: Any) -> bool:
        self.patched.append((album_uuid, patch))
        return True

    def delete(self, album_uuid: Any, *, cascade: bool = False) -> bool:
        self.deleted.append((album_uuid, cascade))
        return True


class _FakeSettingsService:
    """``config_settings_service`` 的替身：记下写了哪一项、值是什么。"""

    def __init__(self) -> None:
        self.writes: list[tuple[str, Any]] = []
        self.resets: list[str] = []
        self.flushes = 0

    def list(self, *, namespace: str | None = None) -> list[Any]:
        return [_setting("ui.theme", "default")]

    def set(self, name: str, value: Any, *, namespace: str = "default") -> Any:
        self.writes.append((name, value))
        return _setting(name, value)

    def reset(self, name: str, *, namespace: str = "default") -> Any:
        self.resets.append(name)
        return _setting(name, "default")

    def flush(self, *, namespace: str | None = None) -> dict[str, Any]:
        self.flushes += 1
        return {"written": {}, "total": 0, "pending": 0}


def _setting(name: str, value: Any, annotation: Any = str) -> Any:
    from albuswall.service.config_settings import Setting

    return Setting(
        name=name, path=tuple(name.split(".")), namespace="default",
        file="ui.ini", annotation=annotation, has_default=True, default="default",
        value=value, loaded=True, dirty=True, raw=value, deleted=False,
        choices=("default", "dark"),
    )


def _tag(name: str = "travel") -> Any:
    from albuswall.dto.tag.query import Tag

    return Tag(
        uuid=uuid4(), parent_uuid=None, name=name, norm_name=name,
        display_name=name, description=None, sort_order=0, is_deleted=False,
        deleted_at=None, created_at="", modified_at="",
    )


def test_the_asset_detail_carries_tags_albums_and_navigation() -> None:
    """详情页要的一整份数据：资产 + 标签 + 所属相册 + 翻页定位。"""
    view, tag = _RichView(), _tag()
    tagging = _FakeAssetTagService(tag, view.asset.uuid)
    view.albums_of_asset = [view.physical.uuid]

    with _web_ui(view) as (base, container):
        container.set("asset_tag_service", tagging)
        status, body = _http(
            base, f"/api/assets/{view.asset.uuid}?album={view.album.uuid}")

    assert status == 200
    detail = json.loads(body)
    assert detail["asset"]["uuid"] == str(view.asset.uuid)
    assert [item["uuid"] for item in detail["tags"]] == [str(tag.uuid)]
    assert detail["albums"] == [
        {"uuid": str(view.physical.uuid), "title": view.physical.title}]
    assert detail["navigation"]["index"] == 1
    assert detail["navigation"]["total"] == 1


def test_the_asset_detail_widens_the_view_expression_visibility_only() -> None:
    """详情页的单张读口径：视图口径**只放宽、不收窄**，且恒定放行「被隐藏」。

    钉三条：
    * 视图表达式放行的隐藏原因照样带上（``include-hidden:true`` → 放行隐藏）；
    * 「被隐藏」**恒定放行** —— 加个落在隐藏闭包里的标签能把一张图变成被隐藏，
      列表刷新之前还得点得开（见真库回归那条）；
    * 视图口径里的**正条件切片**（``only`` / 相册成员 / 重复标签成员）全丢掉：
      它们是「这张还在不在这个集合里」，改标签 / 改相册归属会改成员关系。
    """
    from albuswall.common.enums.visibility import HiddenReason

    view, tag = _RecordingView(), _tag()
    with _web_ui(view) as (base, container):
        container.set("asset_tag_service", _FakeAssetTagService(tag, view.asset.uuid))
        container.set("query_service", _FakeQueryService(view.asset))
        status, _body = _http(
            base,
            f"/api/assets/{view.asset.uuid}?album={view.album.uuid}"
            "&expr=include-hidden%3Atrue",
        )

    assert status == 200
    visibility = view.visibilities[-1]
    assert HiddenReason.USER_HIDDEN in visibility.allow
    assert visibility.only is None
    assert visibility.member_tag_uuids is None
    assert visibility.member_album_uuids is None


def test_the_asset_detail_honours_the_album_scope_visibility() -> None:
    """``Hidden`` / ``Trash`` 库视图点开单张：按相册 scope 口径放宽，照样读得到。

    库视图那几种**切片**（只看已删 / 只看隐藏 / 只看离线）不挡单张读 ——
    「未挂载」页里的图因此不会「格子里有、点开空白」。
    """
    from albuswall.common.enums.visibility import HiddenReason
    from albuswall.dto.visibility import HIDDEN_VIEW

    view = _RecordingView()          # scope_visibility 固定回 HIDDEN_VIEW
    with _web_ui(view) as (base, _container):
        status, _body = _http(
            base, f"/api/assets/{view.asset.uuid}?album={view.album.uuid}")

    assert status == 200
    visibility = view.visibilities[-1]
    assert HiddenReason.USER_HIDDEN in visibility.allow
    assert not visibility.sliced, "the view's slice must not gate a single read"
    assert HIDDEN_VIEW.allows(HiddenReason.USER_HIDDEN)


def test_the_asset_detail_opens_after_a_tag_makes_it_hidden(tmp_path: Path) -> None:
    """**真库回归**：加个标签把这张图变成「被隐藏」之后，详情页照旧打得开。

    隐藏的内容口径是「挂着 ``hidden`` 标签闭包的资产」（含挂在该子树下的别名
    → 别名指向的标签及其子树）。所以给一张图加一个落在那个闭包里的标签，它
    当场从 All 视图里消失 —— 而网格还没刷新（用户报的那一下：缩略图不更新）。
    此时点同一格：单张读要是按视图口径算，就是 ``no asset <uuid>`` →
    ``cannot open this asset`` + 详情页关掉，**连把标签摘掉 / 取消隐藏的入口都
    没有了**。这里钉住「照旧 200，还能编辑」。
    """
    from albuswall.common.constants.albums import (
        VIRTUAL_ALBUM_ALL_UUID,
        VIRTUAL_ALBUM_TRASH_UUID,
    )
    from albuswall.common.constants.tags import HIDDEN_TAG_UUID
    from albuswall.dto.source.command import IngestSourceCreate
    from albuswall.infrastructure.database.connector import (
        DEFAULT_SCHEMA_FILE,
        Connector,
    )
    from albuswall.repositories.asset import AssetRepository
    from albuswall.repositories.source import IngestSourceRepository
    from albuswall.repositories.tag import TagRepository
    from albuswall.repositories.view import ViewRepository
    from albuswall.service.asset.command.tagging import AssetTagService
    from albuswall.service.query import QueryService
    from albuswall.service.tag import AliasService, TagService
    from albuswall.service.view.service import ViewService

    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        conn = connector.connect()
        source = IngestSourceRepository(connector).create(
            IngestSourceCreate(title="lib", source_path=str(tmp_path)))
        asset_uuid = str(uuid4())
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash, taken_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (asset_uuid, "d/one.jpg", source, "one.jpg", "image/jpeg",
             asset_uuid, "2024-01-01T00:00:00"))
        conn.commit()

        tags = TagService(TagRepository(connector))
        r18 = tags.ensure_path("R18")
        # 别名挂在这个子树下 → 它指向的 R18（及其子树）落进隐藏闭包
        AliasService(TagRepository(connector)).create(
            "R18.link", r18, parent_uuid=HIDDEN_TAG_UUID)
        view = ViewService(ViewRepository(connector))
        query = QueryService(view, tags)
        tagging = AssetTagService(
            AssetRepository(connector), TagRepository(connector),
            ViewRepository(connector))

        # 打上 R18 → 这张图变成「被隐藏」，All 视图里查不到了
        tagging.add(asset_uuid, [r18])
        expr = f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc"
        assert view.get_asset(asset_uuid) is None, "tagging must hide it"
        assert view.get_asset(
            asset_uuid, visibility=query.visibility_for(expr)) is None
        assert query.run(expr, offset=0, limit=10).total == 0

        with _web_ui(view) as (base, container):
            container.set("query_service", query)
            container.set("asset_tag_service", tagging)
            container.set("tag_service", tags)
            status, body = _http(
                base,
                f"/api/assets/{asset_uuid}?album={VIRTUAL_ALBUM_ALL_UUID}"
                f"&expr={expr.replace(' ', '%20')}")

        assert status == 200
        assert json.loads(body)["asset"]["uuid"] == asset_uuid
        # 编辑入口也还在：标签端点照样认这张（隐藏不挡写）
        assert [item["uuid"] for item in
                json.loads(body)["tags"]] == [str(r18)]

        # 另一头：**删除照旧挡**。软删之后普通视图里点开还是 404（删掉就是
        # 「不在这儿了」），而回收站视图照旧读得到（进去才有恢复可点）。
        AssetRepository(connector).soft_delete(asset_uuid)
        with _web_ui(view) as (base, container):
            container.set("query_service", query)
            container.set("asset_tag_service", tagging)
            container.set("tag_service", tags)
            gone, _body = _http(
                base,
                f"/api/assets/{asset_uuid}?album={VIRTUAL_ALBUM_ALL_UUID}"
                f"&expr={expr.replace(' ', '%20')}")
            trash_expr = (
                f"in:{VIRTUAL_ALBUM_TRASH_UUID} order:taken_at_asc")
            kept, trash_body = _http(
                base,
                f"/api/assets/{asset_uuid}?album={VIRTUAL_ALBUM_TRASH_UUID}"
                f"&expr={trash_expr.replace(' ', '%20')}")

        assert gone == 404, "a soft-deleted asset must stay 404 in a normal view"
        assert kept == 200
        assert json.loads(trash_body)["asset"]["is_deleted"] is True
    finally:
        connector.close()


def test_the_media_endpoint_hands_out_the_file_and_404s_when_it_is_gone(
        tmp_path: Path) -> None:
    """原图端点：有文件就交给 FileResponse，路径没了回 404（不 500）。"""
    view = _RichView()
    sample = tmp_path / "note.txt"
    sample.write_text("hello", encoding="utf-8")
    view.full_path = str(sample)

    with _web_ui(view) as (base, _container):
        status, body = _http(base, f"/api/assets/{view.asset.uuid}/media")
    assert status == 200
    assert body == "hello"

    sample.unlink()
    with _web_ui(view) as (base, _container):
        status, _body = _http(base, f"/api/assets/{view.asset.uuid}/media")
    assert status == 404


def test_the_tag_filter_intersects_the_album_order_with_the_tag_subtree() -> None:
    """``?tag=`` 只留挂了这个标签的资产，顺序仍是相册那一套。"""
    view, tag = _RichView(), _tag()
    tags = _FakeTagService(tag)
    tags.tag_asset_uuid = view.asset.uuid

    with _web_ui(view) as (base, container):
        container.set("tag_service", tags)
        status, body = _http(
            base, f"/api/albums/{view.album.uuid}/assets?tag={tag.uuid}")

    assert status == 200
    page = json.loads(body)
    assert [item["uuid"] for item in page["items"]] == [str(view.asset.uuid)]
    assert page["total"] == 1
    assert tags.asset_uuid_calls == [str(tag.uuid)]


def test_tag_suggestions_are_scoped_to_the_current_album() -> None:
    """搜索建议跟着当前相册的 scope 走（虚拟相册按 scope，物理相册按 album）。"""
    view, tag = _RichView(), _tag()
    tags = _FakeTagService(tag)

    with _web_ui(view) as (base, container):
        container.set("tag_service", tags)
        _http(base, f"/api/tags?q=tra&album={view.album.uuid}")
        _http(base, f"/api/tags?q=tra&album={view.physical.uuid}")

    assert tags.searched == [
        ("tra", None, "active"),              # 虚拟 All：按作用域搜
        ("tra", view.physical.uuid, "active"),  # 物理相册：按相册搜
    ]


def test_tagging_writes_through_the_main_loop_and_returns_the_new_chips() -> None:
    """打标签：全量设置走写路径，并把新的 chip 列表带回来。"""
    view, tag = _RichView(), _tag()
    tagging = _FakeAssetTagService(tag, view.asset.uuid)
    loop_service = _FakeMainLoopService()

    with _web_ui(view, loop_service) as (base, container):
        container.set("asset_tag_service", tagging)
        status, body = _http(
            base, f"/api/assets/{view.asset.uuid}/tags",
            method="POST", body={"tags": [str(tag.uuid)]})

    assert status == 200
    payload = json.loads(body)
    assert payload["added"] == 1
    assert [item["uuid"] for item in payload["tags"]] == [str(tag.uuid)]
    assert tagging.sets == [[UUID(str(tag.uuid))]]
    assert loop_service.calls == 1


def test_an_ensure_path_request_creates_or_reuses_a_tag() -> None:
    """标签栏打字：``POST /api/tags`` 走 ``ensure_path``（写路径）。"""
    tag = _tag("travel/japan")
    tags = _FakeTagService(tag)
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("tag_service", tags)
        status, body = _http(
            base, "/api/tags", method="POST", body={"path": "travel/japan"})

    assert status == 201
    assert json.loads(body)["uuid"] == str(tag.uuid)
    assert tags.paths == ["travel/japan"]
    assert loop_service.calls == 1


def test_the_tag_tree_is_nested_with_counts_and_orphan_policy() -> None:
    """标签树：根 → 子层，每层带「直接挂多少张 / 子树多少张」，孤儿另列一份。"""
    tags = _FakeTagService(_tag("travel"))

    with _web_ui() as (base, container):
        container.set("tag_service", tags)
        status, body = _http(base, "/api/tags/tree")
        bad_policy, _ = _http(base, "/api/tags/tree?orphan=nonsense")

    assert status == 200
    assert bad_policy == 400
    assert tags.policies == ["hide"]
    payload = json.loads(body)
    assert payload["total"] == 2
    root = payload["roots"][0]
    assert root["label"] == "travel"
    assert root["asset_count"] == 3
    assert root["subtree_asset_count"] == 5
    assert root["child_count"] == 1
    child = root["children"][0]
    assert (child["label"], child["path"], child["asset_count"]) == (
        "japan", "travel/japan", 2)
    assert child["children"] == []
    assert [tag["label"] for tag in payload["orphans"]] == ["orphan"]


def test_creating_a_tag_accepts_a_path_or_a_name_with_a_parent() -> None:
    """两条建标签的入口：``path`` 走 ensure_path（复用 / 补中间层），
    ``name`` + ``parent`` 走 create（标签页的「新建根 / 新建子」）。都没给是 400。"""
    tag = _tag("travel")
    tags = _FakeTagService(tag)
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("tag_service", tags)
        by_path, _ = _http(base, "/api/tags", method="POST",
                           body={"path": "travel/japan"})
        by_name, by_name_body = _http(
            base, "/api/tags", method="POST",
            body={"name": "kyoto", "parent": str(tag.uuid)})
        nothing, _ = _http(base, "/api/tags", method="POST", body={})

    assert (by_path, by_name, nothing) == (201, 201, 400)
    assert tags.paths == ["travel/japan"]
    assert tags.created == [("kyoto", tag.uuid)]
    assert json.loads(by_name_body)["uuid"] == str(tag.uuid)
    assert loop_service.calls == 2


def test_renaming_a_tag_is_a_single_write() -> None:
    """改名：一条 PATCH，空名是 400（不发请求）。"""
    tag = _tag("travel")
    tags = _FakeTagService(tag)
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("tag_service", tags)
        status, body = _http(
            base, f"/api/tags/{tag.uuid}", method="PATCH", body={"name": "trips"})
        blank, _ = _http(
            base, f"/api/tags/{tag.uuid}", method="PATCH", body={"name": "  "})

    assert status == 200
    assert json.loads(body)["label"] == "travel"
    assert tags.renamed == [(tag.uuid, "trips")]
    assert blank == 400
    assert loop_service.calls == 1


def test_deleting_a_tag_with_children_is_a_409_until_it_is_cascaded() -> None:
    """删标签：有子标签时先 409（正文带 children —— 界面据此问「一起删吗」），
    带 ``cascade=true`` 才真的删下去。"""
    tag = _tag("travel")
    tags = _FakeTagService(tag)
    tags.children_of[str(tag.uuid)] = [str(uuid4()), str(uuid4())]
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("tag_service", tags)
        blocked, blocked_body = _http(
            base, f"/api/tags/{tag.uuid}", method="DELETE")
        cascaded, cascaded_body = _http(
            base, f"/api/tags/{tag.uuid}?cascade=true", method="DELETE")

    assert blocked == 409
    detail = json.loads(blocked_body)["detail"]
    assert len(detail["children"]) == 2
    assert "2 child" in detail["message"]
    assert cascaded == 200
    assert json.loads(cascaded_body)["deleted"] is True
    assert tags.deleted == [(tag.uuid, True)]      # 被 409 拦下的那次没有落库


def test_a_missing_service_is_a_503_and_not_a_traceback() -> None:
    """服务没注册：503 + 说清是哪个服务（不给用户看回溯）。"""
    with _web_ui() as (base, _container):
        status, body = _http(base, "/api/albums")
        tags_status, _tags_body = _http(base, "/api/tags?q=x")

    assert status == 503
    assert "view_service" in body
    assert tags_status == 503


def test_album_writes_are_scheduled_on_the_main_loop_thread() -> None:
    """相册的建 / 改 / 删都是写入口：一律排队回主循环线程。"""
    view = _RichView()
    albums = _FakeAlbumService()
    loop_service = _FakeMainLoopService()

    with _web_ui(view, loop_service) as (base, container):
        container.set("album_service", albums)
        created, created_body = _http(
            base, "/api/albums", method="POST", body={"title": "New"})
        patched, _patched_body = _http(
            base, f"/api/albums/{view.physical.uuid}", method="PATCH",
            body={"title": "Renamed"})
        deleted, _deleted_body = _http(
            base, f"/api/albums/{view.physical.uuid}?cascade=true",
            method="DELETE")

    assert (created, patched, deleted) == (201, 200, 200)
    assert json.loads(created_body)["title"] == "New"
    assert albums.created[0].title == "New"
    assert albums.patched[0][0] == view.physical.uuid
    assert albums.patched[0][1].title == "Renamed"
    # 没传的字段保持 UNSET（PATCH 语义：只改传了的）
    assert albums.patched[0][1].description is not None
    assert albums.deleted == [(view.physical.uuid, True)]
    assert loop_service.calls == 3


def test_a_patch_without_fields_is_rejected_instead_of_silently_noop() -> None:
    """PATCH 一个字段都没给：400（而不是「成功但什么也没改」）。"""
    view = _RichView()
    albums = _FakeAlbumService()
    loop_service = _FakeMainLoopService()

    with _web_ui(view, loop_service) as (base, container):
        container.set("album_service", albums)
        status, _body = _http(
            base, f"/api/albums/{view.physical.uuid}", method="PATCH", body={})

    assert status == 400
    assert albums.patched == []
    assert loop_service.calls == 0


def test_settings_writes_go_through_the_main_loop_and_flush_is_separate() -> None:
    """设置：改一项 / 恢复默认 / 落盘三个动作，都排队回主循环线程。"""
    settings = _FakeSettingsService()
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("config_settings_service", settings)
        listed, _listed_body = _http(base, "/api/settings")
        written, _written_body = _http(
            base, "/api/settings/ui.theme", method="POST", body={"value": "dark"})
        reset, _reset_body = _http(base, "/api/settings/ui.theme", method="DELETE")
        flushed, _flushed_body = _http(base, "/api/settings/flush", method="POST")

    assert (listed, written, reset, flushed) == (200, 200, 200, 200)
    assert settings.writes == [("ui.theme", "dark")]
    assert settings.resets == ["ui.theme"]
    assert settings.flushes == 1
    assert loop_service.calls == 3


class _StrictSettingsService(_FakeSettingsService):
    """只认 ``ui.theme`` 的替身：其余项按真实服务的口径抛领域异常。

    真实服务抛的是 ``ConfigSettingError`` 家族 —— 那是 ``AppError`` 的子类，
    **不是** ``ServiceError``（它带协议码 / 退出码，CLI 那边自己认）。Web 这一层
    的 :func:`albuswall.web.api.domain_errors` 只认 ``ServiceError`` +
    ``ValueError`` 时，这些「用户写错了」的分支全被兜成 500，界面只能显示
    ``Internal Server Error``，而不是服务写好的人话。
    """

    def set(self, name: str, value: Any, *, namespace: str = "default") -> Any:
        from albuswall.service.config_settings import (
            InvalidSettingValue,
            UnknownSetting,
        )

        if name not in {"ui.theme"}:
            raise UnknownSetting(name, namespace)
        if value not in {"default", "dark"}:
            raise InvalidSettingValue(name, f"{value!r} is not one of the choices")
        return super().set(name, value, namespace=namespace)

    def reset(self, name: str, *, namespace: str = "default") -> Any:
        from albuswall.service.config_settings import UnknownSetting

        if name not in {"ui.theme"}:
            raise UnknownSetting(name, namespace)
        return super().reset(name, namespace=namespace)


def test_a_setting_domain_error_is_a_400_and_not_a_500() -> None:
    """设置域自己的错误家族也要翻译成 4xx：项名不认识 / 值转不出来。

    界面侧的价值：toast 里显示的是「unknown setting: 'no.such.setting'」，
    而不是一句 ``Internal Server Error``。
    """
    settings = _StrictSettingsService()
    loop_service = _FakeMainLoopService()

    with _web_ui(loop_service=loop_service) as (base, container):
        container.set("config_settings_service", settings)
        unknown, unknown_body = _http(
            base, "/api/settings/no.such.setting", method="POST",
            body={"value": "x"})
        reset, reset_body = _http(
            base, "/api/settings/no.such.setting", method="DELETE")
        invalid, invalid_body = _http(
            base, "/api/settings/ui.theme", method="POST",
            body={"value": "nope"})

    assert (unknown, reset, invalid) == (400, 400, 400)
    assert "unknown setting" in json.loads(unknown_body)["detail"]
    assert "unknown setting" in json.loads(reset_body)["detail"]
    assert "invalid value" in json.loads(invalid_body)["detail"]
    assert settings.writes == []


def test_a_broken_import_rules_text_is_a_400_and_not_a_500() -> None:
    """导入规则写成坏 JSON：400（界面那个 textarea 是用户直接编辑的）。

    解析发生在表单构造那一步（请求体 → ``IngestSourceForm``），在服务被调用
    之前 —— 它必须和其余写操作一样落在 ``domain_errors()`` 的翻译范围里，
    否则用户看到的只是一句 500。
    """

    class _Sources:
        def list_sources(self) -> list[Any]:
            return []

        def get_source(self, source_id: int) -> Any:
            return None

    with _web_ui() as (base, container):
        container.set("source_service", _Sources())
        status, body = _http(
            base, "/api/sources", method="POST",
            body={"title": "x", "source_path": "/tmp", "import_rules": "{oops"})

    assert status == 400
    assert "import rules are not valid JSON" in json.loads(body)["detail"]


def test_quit_asks_the_main_loop_to_stop() -> None:
    """退出：请求主循环退出（等价关闭 Qt 主窗口）。"""

    class _Loop:
        def __init__(self) -> None:
            self.quit_codes: list[Any] = []

        def quit(self, code: Any = None) -> None:
            self.quit_codes.append(code)

    with _web_ui() as (base, container):
        loop = _Loop()
        container.set("main_loop", loop)
        status, body = _http(base, "/api/app/quit", method="POST")

    assert status == 200
    assert json.loads(body) == {"quitting": True}
    assert loop.quit_codes == [0]


def test_quit_without_a_main_loop_is_a_503() -> None:
    with _web_ui() as (base, _container):
        status, _body = _http(base, "/api/app/quit", method="POST")
    assert status == 503


def test_the_web_ui_runs_end_to_end_under_a_minimal_dom() -> None:
    """界面本体（那些 .js）真的跑得起来：在 Node + 极小 DOM 里按用户操作点一遍。

    与上面那些用例的分工：那边钉 HTTP 契约（哪个端点读哪个服务、写有没有排队），
    这条钉**界面本体** —— 模块顶层初始化顺序、DOM id 对不对得上、按钮有没有接线、
    渲染出来的是不是该有的东西。Python 侧钉不住这些（它们只在浏览器里发生），所以
    这里把界面真的跑一遍：``tests/test_web/dom_smoke/run.mjs``。

    没有 node 就跳过：这是一条额外的冒烟，不是跑测试的前提。
    """
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not available; the web UI smoke test is skipped")

    harnesses = (
        ("run.mjs",),                       # 本机：回环免令牌，界面直接起来
        ("run_paging.mjs",),                # 大库：首屏取尾页之后，滚动到哪都取得回来
        ("run_nav_holes.mjs",),             # 详情页导航栏跨到还没加载的那一页（稀疏数组的洞）
        ("run_media_teardown.mjs",),        # 切走 / 关页面后，上一个视频不许继续下原文件
        ("run_gate.mjs",),                  # 外部设备：手输令牌
        ("run_gate.mjs", "--url-token"),    # 外部设备：首屏 ?token=… 直接进
    )
    folder = Path(__file__).resolve().parent / "dom_smoke"
    for args in harnesses:
        result = subprocess.run(
            [node, *[str(folder / arg) if arg.endswith(".mjs") else arg
                     for arg in args]],
            capture_output=True, text=True, timeout=180,
        )
        assert result.returncode == 0, f"{args}:\n{result.stdout}\n{result.stderr}"
        assert "ALL OK" in result.stdout, args


def test_every_service_method_the_web_api_calls_exists_on_the_real_services() -> None:
    """Web API 调到的服务方法名，必须在真实服务类上真的存在。

    这是给基础设施重构留的护栏：这一层只按**鸭子类型**调服务（容器里取出来就用，
    没有接口声明），所以服务侧一改名，Web 界面会在请求时才开始 500。这条用例把
    「Web 这一层到底依赖哪些动词」写成一张显式的表 —— 改服务名的那一边改了，
    这里立刻会红，而不是等用户点开页面。
    """
    from albuswall.service.album.service import AlbumService
    from albuswall.service.asset.command.ops import AssetOpsService
    from albuswall.service.asset.command.tagging import AssetTagService
    from albuswall.service.config_settings import ConfigSettingsService
    from albuswall.service.source.command.service import SourceService
    from albuswall.service.tag.service import TagService
    from albuswall.service.thumbnail.service import ThumbnailService
    from albuswall.service.view.service import ViewService

    expected: dict[type, tuple[str, ...]] = {
        ViewService: (
            "list_album_uuids", "get_album", "get_scope", "list_assets",
            "get_asset_uuids", "get_asset", "list_asset_album_uuids",
            "get_asset_neighbours", "get_asset_full_path",
        ),
        AlbumService: ("create", "update", "delete", "count_members"),
        AssetOpsService: (
            "set_favorite", "set_hidden", "trash", "restore",
            "add_to_album", "remove_from_album",
        ),
        AssetTagService: ("list_of_asset", "set"),
        TagService: (
            "search", "asset_uuids", "ensure_path", "get",
            # 整理那一半（树 / 建 / 改名 / 删）
            "list_tree", "list_with_stats", "list_orphans", "create", "rename",
            "delete", "path_label",
        ),
        SourceService: ("list_sources", "get_source", "create", "update", "delete"),
        ConfigSettingsService: ("list", "set", "reset", "flush"),
        # 缩略图端点自己排任务（见 `api/assets.py::_request_generation`）。
        ThumbnailService: ("request",),
    }

    missing = {
        cls.__name__: [name for name in names if not hasattr(cls, name)]
        for cls, names in expected.items()
    }
    assert not {key: value for key, value in missing.items() if value}, missing


def test_the_api_surface_registers_every_domain_route() -> None:
    """路由表就是这份清单：少一条 = 界面上的某个按钮点了没反应。"""
    from albuswall.web.server import create_app

    paths = set(create_app(Container()).openapi()["paths"])

    for expected in (
        "/api/health",
        "/api/albums",
        "/api/albums/{album_uuid}",
        "/api/albums/{album_uuid}/assets",
        "/api/assets/{asset_uuid}",
        "/api/assets/{asset_uuid}/thumbnail",
        "/api/assets/{asset_uuid}/media",
        "/api/assets/{asset_uuid}/favorite",
        "/api/assets/{asset_uuid}/hidden",
        "/api/assets/{asset_uuid}/trash",
        "/api/assets/{asset_uuid}/restore",
        "/api/assets/{asset_uuid}/tags",
        "/api/assets/{asset_uuid}/albums",
        "/api/tags",
        "/api/tags/tree",
        "/api/tags/{tag_uuid}",
        "/api/sources",
        "/api/sources/{source_id}",
        "/api/settings",
        "/api/settings/flush",
        "/api/settings/{name}",
        "/api/app/quit",
    ):
        assert expected in paths, f"route {expected} is missing"


def test_setup_web_attaches_the_app_to_the_loop_and_the_container() -> None:
    """boot 层那一段：``[web]`` 地址交给主循环、应用进容器键 ``web_app``。

    没有配置器时地址退回默认（只回环的 127.0.0.1:8730）—— 一个配置行读不到不该
    拦住界面；这条也顺带钉住「默认不对外」这个约定。
    """
    from albuswall.web.application import WebApplication
    from albuswall.web.bootstrap import WEB_APP_KEY, setup_web

    container = Container()
    loop = WebApplication()

    app = setup_web(container, loop)

    assert loop.app is app
    assert container.get(WEB_APP_KEY) is app
    assert loop.address == ("127.0.0.1", 8730)
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/" in paths and "/api/health" in paths


def test_a_setting_whose_annotation_is_a_typing_construct_still_serializes() -> None:
    """``annotation`` 是 ``int | None`` / ``Optional[str]`` 时也必须能回。

    真实配置里这样的行不少（声明写成 ``int | None`` 的，读回来就是
    ``types.UnionType`` / ``typing.Union``，不是 ``type``）。直接把它们交给
    pydantic 会抛 ``Unable to serialize unknown type: <class 'typing.Union'>`` ——
    整页 500，设置页直接打不开。这条钉住那个兜底。
    """
    from typing import Optional

    class _UnionSettings(_FakeSettingsService):
        def list(self, *, namespace: str | None = None) -> list[Any]:
            return [
                _setting("log.level", "INFO"),
                _setting("trash.retention_days", 30, annotation=Optional[int]),
                _setting("thumbnail.size", 256, annotation=int | None),
            ]

    with _web_ui(loop_service=_FakeMainLoopService()) as (base, container):
        container.set("config_settings_service", _UnionSettings())
        status, body = _http(base, "/api/settings")

    assert status == 200
    payload = json.loads(body)
    assert [item["name"] for item in payload] == [
        "log.level", "trash.retention_days", "thumbnail.size"]
    # 注解按它的可读形态给出来（界面只把它当文本显示）
    assert payload[0]["type_name"] == "str"
    assert payload[1]["annotation"] == str(Optional[int])
    assert payload[2]["annotation"] == str(int | None)


# ===========================================================================
# 对外连接：访问令牌（web/auth.py + api/auth.py）
# ===========================================================================
#
# 规则只有三条，用例就按三条钉：
#
#   1. 本机回环默认免令牌（`[web] trust_loopback`）—— 上面所有用例都靠它照旧跑；
#   2. **非回环地址永远要令牌**，没有「关掉认证」的开关；
#   3. 令牌可以走 cookie（首屏 `?token=` 换来的）／请求头／查询参数三种带法。

import asyncio


class _AuthServer:
    """一个只带认证中间件的 ASGI 应用：请求进来就被判「放行 / 401」。"""

    def __init__(self, token: str, *, trust_loopback: bool = True) -> None:
        from albuswall.web.auth import AccessMiddleware, AccessToken

        async def inner(_scope, _receive, send) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        self.app = AccessMiddleware(
            inner, AccessToken(token, "test"), trust_loopback=trust_loopback)

    def status(self, path: str = "/api/albums", *, client: str = "127.0.0.1",
               headers: list[tuple[bytes, bytes]] | None = None,
               query: str = "") -> int:
        """发一个「请求」，返回状态码。"""
        scope = {
            "type": "http",
            "path": path,
            "client": (client, 51234),
            "headers": headers or [],
            "query_string": query.encode(),
        }
        sending: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sending.append(message)

        asyncio.run(self.app(scope, receive, send))
        return int(sending[0]["status"])


def test_a_loopback_client_needs_no_token_by_default() -> None:
    """同一台机器 = 同一个人：本机回环免令牌（这是上面所有用例的前提）。"""
    server = _AuthServer("sekret")

    assert server.status(client="127.0.0.1") == 200
    assert server.status(client="::1") == 200


def test_trusting_loopback_can_be_turned_off() -> None:
    """多用户共用的机器：``[web] trust_loopback = false`` → 本机也要令牌。"""
    server = _AuthServer("sekret", trust_loopback=False)

    assert server.status(client="127.0.0.1") == 401
    assert server.status(
        client="127.0.0.1",
        headers=[(b"x-albuswall-token", b"sekret")],
    ) == 200


def test_another_device_always_needs_the_token() -> None:
    """**非回环地址永远要令牌** —— 没有配置能把这一条关掉。"""
    server = _AuthServer("sekret", trust_loopback=True)

    assert server.status(client="192.168.1.42") == 401
    # 头 / cookie / 查询参数：三种带法都认
    assert server.status(
        client="192.168.1.42", headers=[(b"x-albuswall-token", b"sekret")]) == 200
    assert server.status(
        client="192.168.1.42", headers=[(b"cookie", b"albuswall_token=sekret")]) == 200
    assert server.status(client="192.168.1.42", query="token=sekret") == 200


def test_a_wrong_token_is_still_refused() -> None:
    """令牌错一位也不行（而且是定长比较，不给计时侧信道）。"""
    server = _AuthServer("sekret")

    for headers, query in (
        ([(b"x-albuswall-token", b"sekret")], ""),
        ([], "token=sekret"),
        ([(b"cookie", b"albuswall_token=sekret")], ""),
    ):
        assert server.status(client="192.168.1.42",
                             headers=[(h[0], h[1] + b"!") for h in headers],
                             query=query + ("x" if query else "")) == 401


def test_health_and_the_auth_endpoints_stay_reachable_without_a_token() -> None:
    """探活与「换 cookie」本身必须够得着，否则远程设备没法登录。"""
    server = _AuthServer("sekret")

    for path in ("/api/health", "/api/auth/status", "/api/auth/session",
                 "/api/auth/logout"):
        assert server.status(path, client="192.168.1.42") == 200, path


def test_the_page_shell_and_static_files_are_public() -> None:
    """页面壳与静态资源不含数据 —— 登录页就是从它们来的。"""
    server = _AuthServer("sekret")

    assert server.status("/", client="192.168.1.42") == 200
    assert server.status("/static/js/app.js", client="192.168.1.42") == 200


def test_a_token_file_is_created_once_and_reused(tmp_path: Path) -> None:
    """自动生成的令牌落在 ``<state>/web_token``（0600），而且**重启不变**。"""
    from albuswall.web.auth import _read_or_create

    path = tmp_path / "state" / "web_token"

    first = _read_or_create(path)
    second = _read_or_create(path)

    assert first == second
    assert len(first) >= 32
    assert path.read_text(encoding="ascii").strip() == first
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_an_empty_or_broken_token_file_is_rebuilt(tmp_path: Path) -> None:
    """空 / 损坏的文件当「没有」处理：重建一个（否则远端永远进不来）。"""
    from albuswall.web.auth import _read_or_create

    path = tmp_path / "web_token"
    path.write_text("   \n", encoding="ascii")

    token = _read_or_create(path)

    assert token.strip() and path.read_text(encoding="ascii").strip() == token


def test_the_token_comes_from_the_config_when_it_is_pinned() -> None:
    """``[web] token`` 有值就用它：换机 / 重装后设备不用重新配对。"""
    from albuswall.configue import ConfigItem, register_file, register_item, set_value
    from albuswall.configue import DefaultNamespace
    from albuswall.web.auth import AccessToken

    register_file(DefaultNamespace, "config.ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("web", "token"), file="config.ini", annotation=str,
                   default=""),
    )
    set_value(DefaultNamespace, "config.ini", ("web", "token"), "pinned-token")

    token = AccessToken.resolve(Container())

    assert token.value == "pinned-token"
    assert token.source == "config"


def test_without_a_configurator_the_token_is_ephemeral() -> None:
    """没有配置器（单测 / 无配置宿主）时**不碰真用户目录**：令牌只活在内存里。"""
    from albuswall.web.auth import AccessToken, token_file_path

    assert token_file_path(Container()) is None
    token = AccessToken.resolve(Container())
    assert token.source == "ephemeral"
    assert len(token.value) >= 32


def _post_and_capture_cookie(
        base: str, path: str, body: dict[str, Any],
) -> tuple[int, str]:
    """POST 一个 JSON，返回 ``(状态码, Set-Cookie 的值)``（配对那条链路要看它）。"""
    request = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_WAIT_SECONDS) as response:
            return response.status, response.headers.get("set-cookie", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("set-cookie", "")


def test_a_device_that_needs_a_token_pairs_once_and_then_rides_the_cookie() -> None:
    """整条配对链路：没令牌 401 → ``POST /api/auth/session`` 换 cookie → 之后自动带上。

    把 ``[web] trust_loopback`` 设成 ``false``，让 ``_Served`` 这条**回环**连接也变成
    「必须带令牌」的客户端 —— 那样走的才是外部设备那一套，cookie（``<img>`` /
    ``<video>`` 靠的正是它）这条路才能被真的走一遍。
    """
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from albuswall.configue import (
        ConfigItem,
        DefaultNamespace,
        register_file,
        register_item,
        set_value,
    )
    from albuswall.web.auth import AccessToken
    from albuswall.web.server import create_app

    register_file(DefaultNamespace, "config.ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("web", "trust_loopback"), file="config.ini",
                   annotation=bool, default=True),
    )
    set_value(DefaultNamespace, "config.ini", ("web", "trust_loopback"), False)
    try:
        container = Container()
        container.set("main_loop_service", _FakeMainLoopService())
        container.set("view_service", _RichView())
        token = AccessToken.resolve(container).value

        with _Served(create_app(container)) as served:
            denied, _denied_body = _http(served.base, "/api/albums")
            alive, _alive_body = _http(served.base, "/api/health")
            _, status_body = _http(served.base, "/api/auth/status")
            wrong, wrong_cookie = _post_and_capture_cookie(
                served.base, "/api/auth/session", {"token": "nope"})
            paired, cookie_header = _post_and_capture_cookie(
                served.base, "/api/auth/session", {"token": token})

            cookie = cookie_header.split(";", 1)[0]
            with_cookie, cookie_body = _http(
                served.base, "/api/albums", headers={"Cookie": cookie})
            with_header, header_body = _http(
                served.base, "/api/albums", headers={"X-AlbusWall-Token": token})
            with_query, _query_body = _http(served.base, f"/api/albums?token={token}")
    finally:
        set_value(DefaultNamespace, "config.ini", ("web", "trust_loopback"), True)

    assert denied == 401                                   # 没令牌进不去
    assert alive == 200                                    # 探活永远公开
    assert json.loads(status_body)["required"] is True     # 这个客户端要令牌
    assert json.loads(status_body)["authenticated"] is False
    assert wrong == 401 and wrong_cookie == ""             # 错令牌不发 cookie
    assert paired == 200 and cookie.startswith("albuswall_token=")
    assert json.loads(cookie_body)                         # cookie 那一路通了
    assert json.loads(header_body)                         # 请求头那一路
    assert with_cookie == with_header == with_query == 200


def test_the_loopback_client_reports_that_it_needs_no_token() -> None:
    """本机：状态接口说「不用令牌、已经通过」——界面据此不弹登录框。"""
    with _web_ui() as (base, _container):
        status, body = _http(base, "/api/auth/status")

    assert status == 200
    payload = json.loads(body)
    assert payload["local"] is True
    assert payload["required"] is False
    assert payload["authenticated"] is True


def test_the_connect_links_carry_the_token_and_name_the_token_source() -> None:
    """「连接其他设备」面板的数据：本机那条不带令牌，远程的带上。"""
    from albuswall.web.auth import AccessToken

    with _web_ui() as (base, container):
        token = AccessToken.resolve(container).value
        status, body = _http(base, "/api/auth/link")

    assert status == 200
    link = json.loads(body)
    assert link["token"] == token
    assert link["token_source"] in ("ephemeral", "token-file", "config")
    assert link["loopback_only"] is True          # 默认只监听回环
    assert link["urls"] == [{"label": "this device", "url": "http://127.0.0.1:8730/"}]


def test_connect_urls_cover_every_lan_address_and_keep_loopback_clean() -> None:
    """监听 ``0.0.0.0`` 时：每个局域网地址一条带令牌的 URL，外加本机那条。"""
    from albuswall.web.auth import connect_urls

    urls = connect_urls("0.0.0.0", 8730, "tok")

    assert urls[-1] == {"label": "this device", "url": "http://127.0.0.1:8730/"}
    for entry in urls[:-1]:
        assert entry["url"] == f"http://{entry['label']}:8730/?token=tok"


def test_a_loopback_only_host_reports_no_remote_url() -> None:
    """只监听回环时诚实地说「没有远程 URL」，而不是给一条连不上的。"""
    from albuswall.web.auth import connect_urls

    urls = connect_urls("127.0.0.1", 8730, "tok")

    assert urls == [{"label": "this device", "url": "http://127.0.0.1:8730/"}]


def test_loopback_addresses_are_recognised() -> None:
    from albuswall.web.auth import is_loopback

    for value in ("127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1", "localhost"):
        assert is_loopback(value), value
    for value in ("192.168.1.2", "10.0.0.1", "", None, "example.com", "0.0.0.0"):
        assert not is_loopback(value), value


# ===========================================================================
# 界面本体：CSS 与「hidden」的契约
# ===========================================================================
#
# 这一类 bug 不写这条用例就看不见：`el.hidden = true` 是**属性**，DOM 冒烟测的是这个
# 属性；而浏览器默认的 `[hidden] { display: none }` 属于**用户代理样式**，作者 CSS 里
# 只要写了一句 `display: flex`（比如弹层、面板），就一定压过它 —— 于是「点了 Close
# 没反应」，那层面板从页面一打开就盖在相册上（背后是模糊的相册），而所有 JS 层面的
# 断言全绿。这条用例把「谁会被 hidden 控制」和「谁的 CSS 写了 display」对了一遍。

#: 会被 JS 用 ``hidden`` 属性控制显隐的组件（class 名 → 人话）。新增弹层 / 面板时
#: 加进来 —— 它会替你检查那条 `[hidden] { display: none }` 有没有写。
_HIDDEN_CONTROLLED: dict[str, str] = {
    "dialog-backdrop": "模态框 / 配对面板的整屏底",
    "login-backdrop": "登录页整屏底",
    "login-client": "登录页「服务器看到谁」那行",
    "login-error": "登录页报错行",
    "overlay-stack": "浮层栈",
    "floating-search": "浮动搜索栏",
    "search-suggestions": "搜索建议列表",
    "content-empty": "网格空状态文案",
    "detail-hud": "详情页底部叠加层",
    "detail-nav": "详情页缩略图条",
    "info-panel": "详情页信息面板",
    "album-picker": "详情页相册选择浮层",
    "toast": "轻量提示条",
}


def test_every_hidden_controlled_element_can_actually_be_hidden_by_css() -> None:
    """``hidden = true`` 必须真的把元素藏起来：作者 CSS 的 ``display`` 不能压过它。

    规则：**只要某个组件在自己的规则里设了 ``display``（非 none），就必须另外写一条
    ``[hidden] { display: none }``**。漏一条的症状是「代码里已经隐藏了、界面上还在」，
    而且它偏偏不会让 JS 断言失败（``hidden`` 属性确实变成了 true）。
    """
    import re

    from albuswall.web.server import STATIC_DIR

    css = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((STATIC_DIR / "css").glob("*.css"))
    )
    # 去掉注释，免得注释里的文字被当成选择器
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    rules = [(selector.strip(), body)
             for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]

    problems: list[str] = []
    for token, description in _HIDDEN_CONTROLLED.items():
        patterns = (f".{token}", f"#{token}")
        sets_display = any(
            "display" in body and re.search(r"display\s*:\s*(?!none)", body)
            and any(pattern in selector for pattern in patterns)
            for selector, body in rules
        )
        if not sets_display:
            continue          # 作者没写 display → UA 的 [hidden] 规则照旧生效
        has_hidden_rule = any(
            re.search(rf"{re.escape(pattern)}\s*\[hidden\]", selector)
            and "display" in body and "none" in body
            for selector, body in rules
            for pattern in patterns
        )
        if not has_hidden_rule:
            problems.append(
                f"{token}（{description}）在自己的规则里设了 display，"
                "却没有 `[hidden] { display: none }` —— hidden = true 在界面上无效")

    assert not problems, "\n".join(problems)


def test_the_shell_marks_the_panels_it_controls_with_the_hidden_attribute() -> None:
    """会被隐藏的组件在初始 HTML 里就该带着 ``hidden``（别等 JS 去藏）。

    这一条防的是反方向：某个面板初始可见、靠 JS 在启动时藏起来 —— 那在 JS 出错或
    加载慢的半拍里，用户就会看到一个本该不存在的面板盖在界面上。
    """
    import re

    from albuswall.web.server import INDEX_FILE

    html = INDEX_FILE.read_text(encoding="utf-8")
    for token in ("dialog-backdrop", "login-backdrop", "connect-backdrop",
                  "overlay-stack", "toast"):
        # class 或 id 都算：`connect-backdrop` 是 id（class 是 dialog-backdrop）
        match = re.search(
            rf'<[^>]*(?:class|id)="[^"]*\b{re.escape(token)}\b[^"]*"[^>]*>', html)
        assert match, f"{token} is missing from the shell"
        assert "hidden" in match.group(0), (
            f"{token} must carry the hidden attribute in the shell (it may not start visible)")
