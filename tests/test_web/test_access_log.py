# test_access_log: Web 界面的访问日志 —— 「谁连过来了」。

"""这里钉住四件事（都是 ``albuswall.web.access_log`` 的承诺）：

1. **远程设备连进来会留下一条 INFO**：来源地址 + ``User-Agent``，一个来源只记
   一次（重复请求不再刷屏）；
2. **被拒会留下一条 WARNING**（非回环、没带对令牌 → 401），并且**不泄露令牌**；
3. **本机回环不算「谁连过来了」**：只有 ``DEBUG`` 那一行；
4. **日志里永远没有令牌**：``?token=…`` / 请求头 / cookie 三种带法都不进日志。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 访问日志自己的 logger 名（``__name__``）。
_ACCESS_LOGGER = "albuswall.web.access_log"
#: 用例里用的令牌。
_TOKEN = "sekret-token-value"
#: 一个「手机浏览器」的 User-Agent（日志里要能看出是哪台设备）。
_AGENT = "Mozilla/5.0 (Linux; Android 14) AlbusWallTest/1.0"


# ===========================================================================
# 用的东西
# ===========================================================================

def _scope(
        path: str = "/api/albums",
        *,
        client: str = "192.168.1.42",
        port: int = 51234,
        headers: list[tuple[bytes, bytes]] | None = None,
        query: str = "",
        method: str = "GET",
) -> dict[str, Any]:
    """一个够用的 ASGI scope（访问日志只看这几样）。"""
    return {
        "type": "http",
        "method": method,
        "path": path,
        "client": (client, port),
        "headers": headers or [],
        "query_string": query.encode(),
    }


def _app() -> Any:
    """``AccessLogMiddleware`` 套 ``AccessMiddleware`` —— 与 ``create_app`` 同序。"""
    from albuswall.web.access_log import AccessLogMiddleware
    from albuswall.web.auth import AccessMiddleware, AccessToken

    async def inner(_scope: Any, _receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    gate = AccessMiddleware(inner, AccessToken(_TOKEN, "test"), trust_loopback=True)
    return AccessLogMiddleware(gate)


def _request(app: Any, scope: dict[str, Any]) -> int:
    """发一个「请求」，返回状态码。"""
    sending: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sending.append(message)

    asyncio.run(app(scope, receive, send))
    return int(sending[0]["status"])


def _lines(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """本模块这几条记录（``caplog`` 收的是整棵树的，按 logger 名筛一遍）。"""
    return [record.getMessage() for record in caplog.records
            if record.name == _ACCESS_LOGGER and record.levelno == level]


# ===========================================================================
# 1. 谁连过来了
# ===========================================================================

def test_a_device_that_gets_in_is_logged_once_with_its_address_and_user_agent(
        caplog: pytest.LogCaptureFixture) -> None:
    """远程设备连进来：一条 INFO（地址 + UA），后面的请求不再重复记。"""
    app = _app()
    headers = [
        (b"user-agent", _AGENT.encode()),
        (b"x-albuswall-token", _TOKEN.encode()),
    ]
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        assert _request(app, _scope(headers=headers)) == 200
        assert _request(app, _scope(headers=headers, path="/api/tags")) == 200

    lines = _lines(caplog, logging.INFO)
    assert len(lines) == 1, lines
    assert "192.168.1.42:51234" in lines[0]      # 谁
    assert _AGENT in lines[0]                     # 哪台设备
    assert "token via header" in lines[0]         # 凭什么进来


def test_a_forwarded_request_says_so_without_trusting_it(
        caplog: pytest.LogCaptureFixture) -> None:
    """经反代进来的请求：``X-Forwarded-For`` 只是线索，记下来备查。"""
    app = _app()
    headers = [
        (b"x-forwarded-for", b"10.0.0.9"),
        (b"x-albuswall-token", _TOKEN.encode()),
    ]
    with caplog.at_level(logging.INFO, logger=_ACCESS_LOGGER):
        assert _request(app, _scope(headers=headers, client="127.0.0.1")) == 200

    # 来源地址是回环（反代自己）→ 不算「新设备」，INFO 里什么都没有
    assert _lines(caplog, logging.INFO) == []


def test_every_request_gets_a_debug_line_with_the_auth_conclusion(
        caplog: pytest.LogCaptureFixture) -> None:
    """DEBUG 那一行：来源、方法、路径、状态码、耗时、凭什么进来。"""
    app = _app()
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        assert _request(app, _scope()) == 401                      # 远程、没令牌
        assert _request(app, _scope(
            headers=[(b"cookie", b"albuswall_token=" + _TOKEN.encode())])
        ) == 200                                                    # 远程、cookie
        assert _request(app, _scope(client="127.0.0.1")) == 200     # 本机

    # 「本机第一次见」也占一条 DEBUG（见下一个小节），这里只看请求那三行
    lines = [line for line in _lines(caplog, logging.DEBUG)
             if "GET /api/albums" in line]
    assert len(lines) == 3, lines
    assert "401" in lines[0] and "auth=denied" in lines[0]
    assert "200" in lines[1] and "auth=token:cookie" in lines[1]
    assert "200" in lines[2] and "auth=loopback" in lines[2]
    assert all(" ms" in line for line in lines)     # 耗时那一栏也在


def test_the_local_machine_is_not_reported_as_a_new_device(
        caplog: pytest.LogCaptureFixture) -> None:
    """本机回环 = 同一个人，不是「谁连过来了」：INFO 静默，只留 DEBUG。"""
    app = _app()
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        assert _request(app, _scope(client="127.0.0.1")) == 200

    assert _lines(caplog, logging.INFO) == []
    assert any("local client 127.0.0.1:51234" in line
               for line in _lines(caplog, logging.DEBUG))


# ===========================================================================
# 2. 被拒
# ===========================================================================

def test_a_refused_device_is_a_warning_that_names_the_address_and_the_path(
        caplog: pytest.LogCaptureFixture) -> None:
    """非回环、没有对令牌 → 401，并且日志说清是谁在敲哪条路径。"""
    app = _app()
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        assert _request(app, _scope(path="/api/assets")) == 401

    warnings = _lines(caplog, logging.WARNING)
    assert len(warnings) == 1, warnings
    assert "192.168.1.42:51234" in warnings[0]
    assert "/api/assets" in warnings[0]
    assert "401" in warnings[0]


def test_a_public_path_is_marked_as_public(caplog: pytest.LogCaptureFixture) -> None:
    """公开路径（探活 / 登录）不过闸门，日志里也照实说 ``public``。"""
    app = _app()
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        assert _request(app, _scope(path="/api/health")) == 200

    assert any("auth=public" in line for line in _lines(caplog, logging.DEBUG))


# ===========================================================================
# 3. 令牌永不进日志
# ===========================================================================

def test_the_token_never_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    """三种带法都不抄钥匙：查询串、请求头、cookie。"""
    app = _app()
    carriers = (
        {"query": f"token={_TOKEN}"},
        {"headers": [(b"x-albuswall-token", _TOKEN.encode())]},
        {"headers": [(b"cookie", b"albuswall_token=" + _TOKEN.encode())]},
    )
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        for carrier in carriers:
            assert _request(app, _scope(client=f"192.168.1.{len(caplog.records) + 7}",
                                        **carrier)) == 200
        # 被拒的那条路（令牌错）也不许把「错的那个值」写出来
        assert _request(app, _scope(
            client="192.168.9.9", headers=[(b"x-albuswall-token", b"wrong-guess")]
        )) == 401

    dumped = "\n".join(record.getMessage() for record in caplog.records)
    assert _TOKEN not in dumped
    assert "wrong-guess" not in dumped
    assert "query" in dumped            # 只记「怎么带的」，不记「带的是什么」


# ===========================================================================
# 4. 接线：这一层真的挂在闸门外面
# ===========================================================================

def test_the_access_log_wraps_the_gate_in_the_real_app() -> None:
    """``create_app`` 里日志在**外层** —— 被 401 拒掉的请求才看得见。"""
    pytest.importorskip("fastapi")
    from albuswall.core.container import Container
    from albuswall.web.access_log import AccessLogMiddleware
    from albuswall.web.auth import AccessMiddleware
    from albuswall.web.server import create_app

    app = create_app(Container())
    classes = [middleware.cls for middleware in app.user_middleware]

    assert classes[:2] == [AccessLogMiddleware, AccessMiddleware]


def test_a_non_http_scope_is_passed_through_untouched(
        caplog: pytest.LogCaptureFixture) -> None:
    """lifespan / websocket 不记：这个界面的连接全是 HTTP。"""
    from albuswall.web.access_log import AccessLogMiddleware

    seen: list[str] = []

    async def inner(scope: Any, _receive: Any, _send: Any) -> None:
        seen.append(str(scope.get("type")))

    app = AccessLogMiddleware(inner)
    with caplog.at_level(logging.DEBUG, logger=_ACCESS_LOGGER):
        asyncio.run(app({"type": "lifespan"}, None, None))

    assert seen == ["lifespan"]
    assert caplog.records == []


# ===========================================================================
# 5. 级别：默认就看得见「谁连过来了」
# ===========================================================================
#
# 随包的 ``log_config.ini`` 把 root 设成 WARNING（「健康启动应当安静」），所以
# 「默认看得见」这件事本身要有人负责：新配置靠文件里那一节，老配置靠
# ``ensure_access_log_level`` 那一次抬升。

#: 在子进程里装随包配置（``fileConfig`` 会动全局 logging，不能在本进程做）。
_INI_PROBE = """
import logging
import logging.config
import sys

logging.config.fileConfig(sys.argv[1])

access = logging.getLogger("albuswall.web.access_log")
print("access", access.getEffectiveLevel())
print("ui", logging.getLogger("albuswall.ui").getEffectiveLevel())

logging.getLogger("albuswall.web.access_log").info("access: who-connected")
logging.getLogger("albuswall.ui.window").info("ui: still-quiet")
"""


def test_the_shipped_log_config_prints_who_connected_and_nothing_else() -> None:
    """随包配置：访问日志默认开（INFO），界面层仍然安静（WARNING）。"""
    import subprocess
    import sys
    from pathlib import Path

    ini = (Path(__file__).resolve().parents[2] / "src" / "albuswall"
           / "resources" / "config" / "log_config.ini")

    result = subprocess.run(
        [sys.executable, "-c", _INI_PROBE, str(ini)],
        capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "access 20" in result.stdout        # 20 = INFO
    assert "ui 30" in result.stdout            # 30 = WARNING
    assert "who-connected" in result.stderr
    assert "still-quiet" not in result.stderr


def test_a_legacy_log_config_is_lifted_to_info_but_never_pulled_down(
        caplog: pytest.LogCaptureFixture) -> None:
    """老配置（没有这一节）也要看得见；但用户配的更细级别不许被抬回去。"""
    from albuswall.web.access_log import ensure_access_log_level

    access = logging.getLogger(_ACCESS_LOGGER)
    upstream = logging.getLogger("albuswall")
    # ``albuswall.web`` 是这两个 logger 的**父**：它被抬到 INFO 之后，没有自己
    # 级别的 access_log 会继承它 —— 所以这个用例也要把它还原（见下面第三段）。
    web = logging.getLogger("albuswall.web")
    saved = (access.level, web.level, upstream.level)
    try:
        # 老配置：root / albuswall 是 WARNING，这一节不存在（NOTSET = 跟着上游）
        access.setLevel(logging.NOTSET)
        web.setLevel(logging.NOTSET)
        upstream.setLevel(logging.WARNING)
        assert ensure_access_log_level() is True
        assert access.getEffectiveLevel() == logging.INFO
        # 同一次抬升也把 web 层抬上来：``web: open <url>`` 那几条 INFO 同理，
        # 否则 conf.ini 承诺的「启动时把 URL 打进日志」在老配置下是空的。
        assert web.getEffectiveLevel() == logging.INFO

        # 用户写了 [log] level = DEBUG：已经看得见，不许被抬回 INFO
        access.setLevel(logging.NOTSET)
        web.setLevel(logging.NOTSET)
        upstream.setLevel(logging.DEBUG)
        assert ensure_access_log_level() is False
        assert access.getEffectiveLevel() == logging.DEBUG

        # 两节都有自己的级别（新配置的 INFO）：尊重它们，不动
        access.setLevel(logging.INFO)
        web.setLevel(logging.INFO)
        upstream.setLevel(logging.WARNING)
        assert ensure_access_log_level() is False
    finally:
        access.setLevel(saved[0])
        web.setLevel(saved[1])
        upstream.setLevel(saved[2])
