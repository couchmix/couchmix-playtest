"""Drive live RPC, recording and replay with an in-process console and synthetic screens."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

import cli
from playtester import live, mcp_server, reproduce, runtime, session, state
from playtester.game import display_options
from playtester.mcp_policy import Access
from playtester.proxy import Proxy


@pytest.mark.parametrize(
    "options",
    [
        {"resolution": "540p", "performance_mode": True},
        {"resolution": "540p", "cap_height": 720},
        {"cap_height": 1080},
        {"cap_height": 119},
        {"cap_height": 4321},
        {"cap_height": True},
    ],
)
def test_invalid_cap_fails_before_launch(tmp_path, options):
    with pytest.raises(ValueError, match="cap"):
        live.start_session("unused", tmp_path / "bad", **options)
    assert not (tmp_path / "bad").exists()


def test_cap_defaults_and_override():
    assert display_options() == ((960, 540), None)
    assert display_options(performance_mode=True) == ((1920, 1080), 720)
    assert display_options(cap_height=600) == ((1920, 1080), 600)
    assert display_options("540p", 120) == ((960, 540), 120)
    sd = {"resolution": [960, 540]}
    assert display_options(cap_height=360, recorded=sd) == ((960, 540), 360)
    assert display_options(cap_height=540, recorded=sd) == ((1920, 1080), 540)
    assert display_options(performance_mode=True, recorded=sd) == ((1920, 1080), 720)
    hd = {"resolution": [1920, 1080], "cap_height": 720}
    assert display_options(recorded=hd) == ((1920, 1080), 720)
    assert display_options("1080p", recorded=hd) == ((1920, 1080), None)
    assert display_options("540p", recorded=hd) == ((960, 540), None)


def test_web_save_handler_errors_appear_in_the_trace(tmp_path):
    log = tmp_path / "game.log"
    error = "Error occurred in handler for 'couchmix:storage': SyntaxError: Invalid JSON"
    log.write_text(f"[error] dbus/connection refused\n{error}\n{error}\n")
    assert session._extract_runtime_errors(log) == [error]


@pytest.fixture
def suspension_gaps(monkeypatch):
    """Keep the actual daemon, controller filtering and trace writer. Stub out external I/O."""
    gaps = []

    def launch(game, directory, **options):
        assert options["resolution"] == (1920, 1080) and options["cap_height"] == 720
        assert options["players"] == ("p1", "p2")
        proxy = Proxy(directory, directory, pad_count=2)
        proxy._request = Mock()
        proxy._control = Mock(
            return_value={"ok": True, "rumble": {"plays": 1}, "rumble_events": []}
        )
        runner = runtime.CouchmixRuntime(game, directory, directory, proxy, **options)
        runner.players = [{"kind": "profile", "id": p} for p in ("playtest", "playtest2")]
        runner.proc = SimpleNamespace(poll=lambda: None)
        runner.frozen = True
        runner._sleep_alive = gaps.append
        runner._toplevel = lambda action: True
        picture = Image.new("RGB", (96, 54))
        runner.step = lambda *a, **kw: picture
        runner.batch = lambda actions, **kw: (
            picture,
            [runtime.ExecutedStep(a, [], 0) for a in actions],
        )
        runner.start_film = Mock()
        runner.film = SimpleNamespace(samples=list, trip=None, count=0, error=None)
        return nullcontext(runner)

    for recorder in (live, session):
        monkeypatch.setattr(recorder, "launch", launch)
        monkeypatch.setattr(recorder, "source_id", lambda game: {})
    monkeypatch.setattr(live, "signal", Mock())
    monkeypatch.setattr(live, "finish", Mock(return_value=None))
    monkeypatch.setattr(live, "render", Mock())
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = {}

        def start(argv, **kwargs):
            cfg = Path(argv[-1])
            worker = pool.submit(live._serve, cfg)
            workers[cfg.parent] = worker
            return SimpleNamespace(
                poll=lambda: (worker.result() or 0) if worker.done() else None, returncode=0
            )

        monkeypatch.setattr(live, "subprocess", Mock(Popen=start))
        try:
            yield gaps
        finally:
            for folder, worker in workers.items():
                with suppress(OSError):
                    live._send_rpc(live._socket_path(folder), {"cmd": "stop"}, timeout=2)
                worker.result(timeout=10)


def test_live_lifecycle_and_replay(tmp_path, pad_game_fixture, suspension_gaps, capsys):
    game = pad_game_fixture
    run = tmp_path / "first"
    start = ["live", "start", str(game.repo), "--out", str(run)]
    cli.main([*start, "--players", "2", "--performance-mode", "--idle-timeout", "5"])
    assert json.loads(capsys.readouterr().out)["cap_height"] == 720
    cli.main(["live", "pad", str(run), "disconnect", "2"])
    assert json.loads(capsys.readouterr().out)["disconnected_pads"] == [2]
    result = live.act_session(run, ["p1=a,p2=b:18"])
    assert result["input"] == "a:18" and result["requested_input"] == "p1=a,p2=b:18"
    assert live.status_session(run)["stats"]["controls_tried_by_pad"] == {"1": ["a"], "2": []}
    pad = {"session": str(run), "action": "reconnect", "pad": 2}
    suspend = {"session": str(run), "action": "suspend"}
    for tool, args in (("live_pad", pad), ("live_console", suspend)):
        with pytest.raises(ValueError, match="reviewer"):
            mcp_server.dispatch_tool(tool, args, Access(role="reviewer"))
    with pytest.raises(ValueError, match="seconds"):
        mcp_server.dispatch_tool("live_console", {**suspend, "seconds": 0})
    assert mcp_server.dispatch_tool("live_pad", pad)["disconnected_pads"] == []
    assert live.act_session(run, ["p2=b:12"])["input"] == "p2=b:12"
    after = mcp_server.dispatch_tool("live_console", suspend)
    assert after["lifecycle"]["pause_clock"] is False and suspension_gaps == [3.0]
    assert after["stats"]["live_seconds"] == 0.5
    trace = state.load(run, "trace", {})
    assert trace["runtime"]["rumble"]["plays"] == 1
    rows = trace["frames"]
    assert rows[2]["requested_input"] == "p1=a,p2=b:18"
    assert [r["id"] for r in rows if r["source"] == "lifecycle"] == [1, 3, 5]
    assert rows[5]["lifecycle"] == after["lifecycle"] and rows[5]["input"] == "wait:12"
    assert Path(after["screen"]).is_file()

    branch = tmp_path / "branch"
    started = mcp_server.dispatch_tool(
        "live_start",
        {
            "target": str(game.repo),
            "directory": str(branch),
            "replay_from": str(run),
            "idle_timeout": 5,
        },
    )
    assert started["cap_height"] == 720 and started["stats"]["live_seconds"] == 0
    for replay in (
        state.load(branch, "trace", {}),
        session.run(game, tmp_path / "plain", "replay", replay=trace),
        session.run(game, tmp_path / "film", "replay", replay=trace, record_film=True),
    ):
        assert replay["runtime"]["cap_height"] == 720
        events = [r["lifecycle"]["op"] for r in replay["frames"] if "lifecycle" in r]
        assert events == ["disconnect", "reconnect", "suspend"]
        assert [r["input"] for r in replay["frames"]] == [r["input"] for r in rows]
    assert suspension_gaps == [3.0] * 4


def test_reproduce_keeps_suspend_separate_from_adjacent_inputs(tmp_path, monkeypatch):
    rows = [
        {},
        {"id": 1, "input": "wait:12", "lifecycle": {"op": "suspend"}},
        {"id": 2, "input": "a:8"},
    ]
    event = Mock(return_value={"frame_id": 1})
    act = Mock(return_value={"frame_id": 2, "input": "a:8"})
    monkeypatch.setattr(live, "lifecycle_session", event)
    monkeypatch.setattr(live, "act_session", act)
    assert reproduce._play(tmp_path, {"frames": rows}, 2) is None
    event.assert_called_once_with(tmp_path, {"op": "suspend"})
    assert act.call_args.args == (tmp_path, ["a:8"])


@pytest.mark.parametrize("bad", [{"input": "a:12"}, {"sample": {"step": 1}}, {"lifecycle": {}}])
def test_replay_rejects_malformed_event(pad_game_fixture, bad):
    frame = {"source": "lifecycle", "input": "wait:12", "lifecycle": {"op": "suspend"}, **bad}
    trace = {"game": pad_game_fixture.serializable(), "frames": [{}, frame]}
    with pytest.raises(ValueError):
        session.replay_actions(trace, pad_game_fixture)
