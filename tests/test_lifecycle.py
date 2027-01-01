"""Home, controller loss and rumble boundaries without a running game."""

import signal
from unittest.mock import Mock

import pytest

from playtester import lifecycle, runtime, virtual_clock
from playtester.controls import State
from playtester.game import Game, Step
from playtester.proxy import Proxy


@pytest.fixture
def rig(tmp_path, monkeypatch):
    calls = []
    proxy = Proxy(tmp_path, tmp_path, pad_count=2)
    proxy._request = lambda op, pad, **state: calls.append((op, pad, state))

    def control(command):
        calls.append(command)
        if command == b"R\n":
            return {"rumble": {"plays": 3}, "rumble_events": []}
        return {"ok": True}

    proxy._control = control
    game = Game("trial", "Trial", tmp_path, tmp_path, "native", tmp_path / "start", players=2)
    runner = runtime.CouchmixRuntime(game, tmp_path, tmp_path, proxy, players=("local", "local"))
    runner.proc = Mock(pid=10001)
    runner.proc.poll.return_value = None
    runner.frozen = True
    runner._sleep_alive = lambda seconds: calls.append(("sleep", seconds))
    runner._toplevel = lambda action: calls.append(action) or True
    monkeypatch.setattr(runtime.shutil, "which", lambda _: None)
    monkeypatch.setattr(runtime, "_descendants", lambda pid, _: [pid])
    monkeypatch.setattr(runtime, "_signal_tree", lambda _, sig, *a, **kw: calls.append(sig))
    return runner, calls


def test_loss_preserves_evdev_neutral_until_explicit_reconnect(rig):
    runner, calls = rig
    report = runner.lifecycle({"op": "disconnect", "pad": 2})
    assert report["observed"]["disconnected_pads"] == [2]
    assert runner.disconnected_pads == frozenset({2})
    assert str(runner.effective_step(Step.parse("all=x:4:2"))) == "x:4:2"
    assert str(runner.effective_step(Step.parse("p2=b:4:2"))) == "wait:4:2"
    with pytest.raises(ValueError, match="Opposite"):
        runner.effective_step(Step.parse("p2=left+right:4"))
    with pytest.raises(ValueError, match="already disconnected"):
        runner.lifecycle(report)
    for inputs in ({1: ("a",), 2: ("x",)}, (), {2: ("b",)}):
        assert runner.proxy.send(inputs)[2] == State.from_controls(())
    assert calls[:2] == [("disconnect", 2, {}), b"M2\n"]
    assert [row[:2] for row in calls[2:]] == [("state", 1)] * 3
    runner.lifecycle({"op": "reconnect", "pad": 2})
    assert not runner.disconnected_pads
    assert calls[-3:] == [
        ("connect", 2, {}),
        ("state", 2, {"buttons": (), "axes": (0,) * 6}),
        b"C2\n",
    ]
    assert runner.proxy.send({2: ("x",)})[2] == State.from_controls(("x",))


@pytest.mark.parametrize("pause_clock", [False, True])
def test_suspend_virtual_clock_exposes_only_the_selected_gap(
    rig, tmp_path, monkeypatch, pause_clock
):
    runner, calls = rig
    # There is a 2s pause before Home, a 3s suspension and another 1s before resume.
    times = iter((0, 6) if pause_clock else (0, 2, 5, 6))
    monkeypatch.setattr(virtual_clock, "_sample", lambda: (next(times) * 10**9,) * 3)
    runner.clock = virtual_clock.VirtualClock(tmp_path / "clock")
    try:
        runner.clock.freeze()
        request = {"op": "suspend", "pause_clock": pause_clock, "seconds": 3}
        report = runner.lifecycle({**request, "observed": {"disconnected_pads": [1]}})
        assert lifecycle.normalize(report, 2) == request
        assert report["observed"]["disconnected_pads"] == []
        assert report["observed"]["clock_paused"] is pause_clock
        assert runner.frozen and runner.clock.paused is not None
        assert calls == [
            ("release", 1, {}),
            ("release", 2, {}),
            b"M\n",
            "minimize",
            ("sleep", 3),
            "focus",
        ]
        runner._unfreeze()
        assert calls[-2:] == [b"U\n", signal.SIGCONT]
        assert runner.clock.offsets == ((6 if pause_clock else 3) * 10**9,) * 3
    finally:
        runner.clock.close()


def test_combined_probe_reconnects_before_focus_and_resume(rig):
    runner, calls = rig
    request = {"op": "disconnect", "pad": 1, "with_suspend": True}
    runner.lifecycle(request)
    assert not runner.disconnected_pads
    assert calls == [
        ("disconnect", 1, {}),
        b"M1\n",
        ("release", 2, {}),
        b"M\n",
        "minimize",
        ("sleep", 3),
        ("connect", 1, {}),
        ("state", 1, {"buttons": (), "axes": (0,) * 6}),
        b"C1\n",
        "focus",
    ]


@pytest.mark.parametrize(
    "event",
    [
        {"op": "disconnect", "pad": True},
        {"op": "disconnect", "pad": 3},
        {"op": "disconnect", "pad": 1, "with_suspend": 1},
        {"op": "disconnect", "pad": 1, "with_suspend": True, "pause_clock": True},
        {"op": "reconnect", "pad": 1, "with_suspend": True},
        {"op": "suspend", "pause_clock": "false"},
        *({"op": "suspend", "seconds": n} for n in (0, -1, True, float("inf"), float("nan"), 121)),
    ],
)
def test_reject_invalid_probe_before_side_effects(rig, event):
    runner, calls = rig
    with pytest.raises(ValueError):
        runner.lifecycle(event)
    assert not calls and not runner.disconnected_pads


def test_no_virtual_clock_adjustment_after_failed_handshake(rig):
    runner, calls = rig
    runner.clock = Mock(paused=None)
    with pytest.raises(ValueError, match="successfully frozen"):
        runner.lifecycle({"op": "suspend", "pause_clock": True})
    assert not calls
    runner.lifecycle({"op": "suspend"})
    assert not runner.clock.mock_calls


def test_rumble_pauses_once_and_shutdown_caches_before_unfreeze(rig):
    runner, calls = rig
    runner.frozen = False
    runner._freeze()
    runner._freeze()
    runner.close()
    assert runner.rumble_summary() == {"rumble": {"plays": 3}, "rumble_events": []}
    assert calls == [signal.SIGSTOP, b"F\n", b"R\n", b"U\n", signal.SIGCONT]


def test_unavailable_telemetry_does_not_strand_game(rig):
    runner, calls = rig
    runner.proxy._control = Mock(side_effect=OSError)
    runner.close()
    assert runner.rumble_summary()["rumble"]["available"] is False
    assert calls == [signal.SIGCONT]


def test_failed_reconnect_keeps_missing_pad_silent(rig):
    runner, calls = rig
    proxy = runner.proxy
    proxy.disconnect(2)
    send = proxy._request

    def fail_state(op, pad, **state):
        if pad == 2 and op == "state":
            raise RuntimeError("state failed")
        send(op, pad, **state)

    proxy._request = fail_state
    with pytest.raises(RuntimeError, match="state failed"):
        proxy.reconnect(2)
    assert runner.disconnected_pads == {2}
    assert calls[-1] == ("disconnect", 2, {})
    assert b"C2\n" not in calls
    assert proxy.send({2: ("x",)})[2] == State.from_controls(())


def test_failed_sleep_restores_focus_and_pause(rig):
    runner, calls = rig
    runner.clock = Mock(paused=(0, 0, 0))
    runner._sleep_alive = Mock(side_effect=RuntimeError("early exit"))
    with pytest.raises(RuntimeError, match="early exit"):
        runner.lifecycle({"op": "suspend"})
    runner.clock.resume.assert_called_once_with()
    runner.clock.freeze.assert_called_once_with()
    assert calls[-1] == "focus" and runner.frozen


@pytest.mark.parametrize("disabled", [True, False])
def test_rumble_option_overrides_parent_environment(tmp_path, monkeypatch, disabled):
    proxy = Proxy(tmp_path, tmp_path, no_rumble=disabled)
    monkeypatch.setenv("PLAYTEST_PAD_RUMBLE", "1" if disabled else "0")
    start = Mock()
    monkeypatch.setattr(runtime.subprocess, "Popen", start)
    try:
        proxy._start(["controller"])
        env = start.call_args.kwargs["env"]
        assert env["PLAYTEST_PAD_RUMBLE"] == ("0" if disabled else "1")
        assert set(env) == {"PLAYTEST_PAD_RUMBLE", "PATH", "HOME"}
    finally:
        proxy.close()
