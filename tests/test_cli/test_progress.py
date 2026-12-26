# test_progress: 进度回传的三层（会话 / 渲染 / 客户端显示）。

"""多段回传的**出站**端与显示端，分三层钉：

1. **会话**（``cli.progress``）：``Reporter`` 的节流、阶段切换、收尾；
   没人订阅时是空操作（GUI / 单测 / 老客户端一行多余输出都没有）；
2. **渲染**（``cli.render.progress_line``）：纯字符串，一条帧 → 一行，
   总量未知就不画条，超宽按**显示宽度**截断（中文算两列）；
3. **显示**（``cli.cli._ProgressView``）：画在 **stderr**、**只在终端**画、
   收尾**擦掉** —— 这三条合起来保证"stdout 是结果"这条契约不破。
"""

from __future__ import annotations

import io

import pytest

from albuswall.cli import progress as progress_mod
from albuswall.cli.progress import NO_OP, Reporter, report
from albuswall.cli.render import display_width, progress_line

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# --------------------------------------------------------------------------- #
# 1. 会话：Reporter
# --------------------------------------------------------------------------- #
def test_a_detached_reporter_sends_nothing_and_is_marked_inactive():
    frames: list = []
    reporter = Reporter(None)

    reporter.phase("扫", total=10)
    reporter.update(5)
    reporter.done()

    assert reporter.active is False
    assert frames == []


def test_phase_changes_always_emit_even_inside_the_throttle_window():
    frames: list = []
    reporter = Reporter(frames.append)

    reporter.phase("分组", total=3)          # 阶段帧：立刻发
    reporter.update(1)                       # 紧跟阶段的第一条也放行
    reporter.update(2)                       # 同一节流窗口里：被节流掉
    reporter.phase("撤标签", total=3)         # 换阶段：必须立刻发，不管节流

    assert [(f["label"], f["current"]) for f in frames] == [
        ("分组", 0), ("分组", 1), ("撤标签", 0),
    ]
    assert frames[0] == {"label": "分组", "current": 0, "total": 3,
                         "message": ""}


def test_the_same_count_is_not_emitted_twice():
    frames: list = []
    reporter = Reporter(frames.append)

    reporter.phase("扫", total=5)
    reporter.update(2)
    reporter.update(2)
    reporter.update(2)

    assert [f["current"] for f in frames] == [0, 2]


def test_updates_are_throttled_but_a_late_one_gets_through():
    import time

    frames: list = []
    reporter = Reporter(frames.append)
    reporter.phase("扫", total=100)          # 帧 1：阶段

    for value in range(1, 6):                # 连着报 5 次（同一瞬间）
        reporter.update(value)
    assert [f["current"] for f in frames] == [0, 1]   # 只有第一条放行

    time.sleep(progress_mod.MIN_INTERVAL + 0.01)
    reporter.update(6)
    assert [f["current"] for f in frames] == [0, 1, 6]   # 窗口过了就放行


def test_done_fills_the_bar_to_the_total():
    frames: list = []
    reporter = Reporter(frames.append)

    reporter.phase("扫", total=7)
    reporter.done("完成")

    assert frames[-1] == {"label": "扫", "current": 7, "total": 7,
                          "message": "完成"}


def test_done_without_a_total_is_a_no_op():
    frames: list = []
    reporter = Reporter(frames.append)
    reporter.phase("扫")                     # 没给总量
    reporter.done()

    assert len(frames) == 1                  # 只有那条 phase 帧


def test_a_broken_emit_is_swallowed_and_then_disabled():
    calls: list = []

    def boom(payload):
        calls.append(payload)
        raise RuntimeError("connection gone")

    reporter = Reporter(boom)
    reporter.phase("扫", total=2)
    reporter.update(1, )
    assert reporter.active is False          # 出口坏了就别再试
    assert len(calls) == 1


def test_report_outside_a_request_is_a_silent_no_op():
    """没人在听（GUI / 单测）：``report`` 什么都不做，也不抛。"""
    report(label="扫", current=1, total=2, message="x")   # 不抛就是通过
    assert progress_mod.current() is NO_OP


def test_report_routes_to_the_installed_reporter():
    frames: list = []
    with progress_mod.use(Reporter(frames.append)) as reporter:
        assert reporter.active is True
        report(label="送进回收站", current=3, total=10, message="1.2 MB")

    # 第一次带这个 label：算换阶段（发 0 帧），紧跟的 progress 帧带上计数
    assert frames == [
        {"label": "送进回收站", "current": 0, "total": 10, "message": "1.2 MB"},
        {"label": "送进回收站", "current": 3, "total": 10, "message": "1.2 MB"},
    ]


def test_use_restores_the_previous_reporter():
    frames: list = []
    with progress_mod.use(Reporter(frames.append)):
        assert progress_mod.current().active is True
    assert progress_mod.current() is NO_OP


# --------------------------------------------------------------------------- #
# 2. 渲染：一条帧 → 一行
# --------------------------------------------------------------------------- #
def test_progress_line_draws_a_bar_with_percentage_and_message():
    line = progress_line(
        {"label": "送进回收站", "current": 500, "total": 5435,
         "message": "3.2 GB"},
        width=80,
    )

    assert line.startswith("送进回收站 [")
    assert "500/5435" in line
    assert "  9%" in line
    assert line.endswith("3.2 GB")
    assert display_width(line) <= 80


def test_progress_line_without_a_total_draws_no_bar():
    line = progress_line({"label": "扫描", "current": 7})

    assert line == "扫描 7"
    assert "[" not in line


def test_progress_line_falls_back_to_the_command_name():
    assert progress_line({"current": 3}, fallback_label="dedupe.clean") \
        == "dedupe.clean 3"


def test_progress_line_is_truncated_by_display_width():
    line = progress_line(
        {"label": "很长很长的阶段名字" * 3, "current": 1, "total": 2,
         "message": "尾巴"},
        width=30,
    )

    assert display_width(line) <= 30
    assert line.endswith("…")


def test_progress_line_handles_a_zero_or_garbage_total():
    assert progress_line({"label": "扫", "current": 2, "total": 0}) == "扫 2"
    assert progress_line({"label": "扫", "current": 2, "total": "x"}) == "扫 2"


# --------------------------------------------------------------------------- #
# 3. 显示：stderr 上的一行（终端才画）
# --------------------------------------------------------------------------- #
def _view(enabled: bool, fallback: str = "dedupe.clean"):
    from albuswall.cli.cli import _ProgressView

    stream = io.StringIO()
    return _ProgressView(stream, fallback_label=fallback, enabled=enabled), stream


def test_the_progress_view_writes_carriage_returns_when_enabled():
    view, stream = _view(True)

    view.show({"label": "送进回收站", "current": 1, "total": 4})

    assert view.enabled is True
    written = stream.getvalue()
    assert written.startswith("\r")          # 原地刷新，不换行
    assert "\n" not in written
    assert "1/4" in written


def test_the_progress_view_is_silent_when_disabled():
    """非终端（管道 / 日志 / CI）：一个字节都不写。"""
    view, stream = _view(False)

    view.show({"label": "送进回收站", "current": 1, "total": 4})
    view.clear()

    assert view.enabled is False
    assert stream.getvalue() == ""


def test_the_progress_view_clears_the_line_and_pads_over_longer_ones():
    view, stream = _view(True)

    view.show({"label": "很长很长很长很长的阶段名字", "current": 1, "total": 4})
    view.show({"label": "短", "current": 2, "total": 4})
    width_before_clear = len(stream.getvalue())
    view.clear()

    # 第二条用空格盖掉第一条的残留（否则屏幕上会留下半截字）
    assert "  " in stream.getvalue()
    # 收尾回到行首并擦干净
    assert stream.getvalue().endswith("\r")
    assert len(stream.getvalue()) > width_before_clear


def test_the_progress_view_is_a_no_op_before_any_frame():
    view, stream = _view(True)
    view.clear()
    assert stream.getvalue() == ""           # 没画过就别写一堆空格


def test_the_cli_passes_an_on_progress_callback_to_the_remote_call(
        monkeypatch, capsys):
    """客户端把 ``on_progress`` 一路给了 ``remote.execute``（默认非终端 → 不显示）。"""
    import albuswall.cli.cli as cli
    from albuswall.core import ExitCode

    monkeypatch.setattr(cli, "probe_instance", lambda **_: {"pid": 1})

    seen = {}

    def fake_execute(request, on_progress=None):
        seen["has_callback"] = callable(on_progress)
        if on_progress is not None:
            on_progress({"label": "扫", "current": 1, "total": 2})
        return {"ok": True}

    monkeypatch.setattr(cli.remote, "execute", fake_execute)

    assert cli.main(["config", "list"]) == ExitCode.OK
    captured = capsys.readouterr()
    assert seen["has_callback"] is True
    # capsys 的 stderr 不是终端 → 进度一个字符都不该出现在屏幕上
    assert "扫" not in captured.err
    assert captured.out.strip() == "ok: True"


# --------------------------------------------------------------------------- #
# 4. 会话的另一半（实例侧）：CliService 把 emit 装进上下文
# --------------------------------------------------------------------------- #
def _service_with_progress_command():
    """一个会报进度的假命令 + 挂着它的 CliService。"""
    from albuswall.cli._service import CliService
    from albuswall.cli.command import CommandRegistry

    registry = CommandRegistry()

    @registry.command("prog.run", help_="假的长命令：报两帧进度")
    def prog_run():
        report(label="扫描", total=3)
        report(label="扫描", current=3, total=3)
        return {"done": True}

    registry.freeze()
    return CliService(registry=registry)


def test_the_instance_side_routes_emit_into_the_progress_context():
    frames: list = []
    service = _service_with_progress_command()

    result = service(
        {"method": "prog.run", "params": {}, "stream": True}, frames.append,
    )

    assert result == {"done": True}
    # 第二句带的是同一个 label → 不算换阶段（进度条不许弹回 0），只报进度
    assert [(f["label"], f["current"]) for f in frames] == [
        ("扫描", 0), ("扫描", 3),
    ]


def test_without_stream_the_command_runs_and_reports_nothing():
    """老客户端（没有 ``stream``）：命令照跑，进度丢弃（``emit=None``）。"""
    service = _service_with_progress_command()

    result = service({"method": "prog.run", "params": {}}, None)

    assert result == {"done": True}
    assert progress_mod.current() is NO_OP      # 退出后上下文已还原


def test_progress_state_does_not_leak_between_requests():
    frames: list = []
    service = _service_with_progress_command()

    service({"method": "prog.run", "params": {}, "stream": True}, frames.append)
    assert progress_mod.current() is NO_OP

    frames.clear()
    service({"method": "prog.run", "params": {}}, None)
    assert frames == []


def test_reporting_the_same_label_again_does_not_restart_the_bar():
    """命令每帧都带同一个 label：**不许**每帧弹回 0（真机上的闪烁 bug）。"""
    frames: list = []
    reporter = Reporter(frames.append)

    reporter.phase("送进回收站", total=5400)
    for step in range(1, 4):
        import time as _time

        _time.sleep(progress_mod.MIN_INTERVAL + 0.01)
        reporter.phase("送进回收站", total=5400)      # 同一个名字 → 空操作
        reporter.update(step * 180, total=5400)

    assert [f["current"] for f in frames] == [0, 180, 360, 540]
    assert all(f["label"] == "送进回收站" for f in frames)


def test_a_new_label_does_restart_the_bar():
    frames: list = []
    reporter = Reporter(frames.append)

    reporter.phase("分组扫描", total=10)
    reporter.update(5)
    reporter.phase("送进回收站", total=20)

    assert [(f["label"], f["current"], f["total"]) for f in frames] == [
        ("分组扫描", 0, 10), ("分组扫描", 5, 10), ("送进回收站", 0, 20),
    ]
