"""The supervisor publishes offsets while the game is stopped, before sending SIGCONT."""

import os
import signal
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from playtester import runtime, virtual_clock


def test_offset_epochs_exclude_just_the_frozen_intervals(tmp_path, monkeypatch):
    samples = iter([(100, 90, 120), (130, 125, 110), (230, 230, 230), (231, 235, 269)])
    monkeypatch.setattr(virtual_clock, "_sample", lambda: next(samples))
    path = tmp_path / "clock"
    clock = virtual_clock.VirtualClock(path)
    try:
        assert path.stat().st_size == 4096
        for expected in [(2, 30, 35, 0), (4, 31, 40, 39)]:
            clock.freeze()
            clock.freeze()
            clock.resume()
            clock.resume()
            assert struct.unpack_from("=Qqqq", path.read_bytes(), 16) == expected
    finally:
        clock.close()
    with pytest.raises(ValueError, match="closed"):
        clock.freeze()


@pytest.mark.parametrize("ready", [True, False])
def test_publish_before_continue_only_if_all_threads_stopped(tmp_path, game, monkeypatch, ready):
    runner = runtime.CouchmixRuntime(game, tmp_path, tmp_path, Mock())
    runner.proc = SimpleNamespace(pid=10001)
    runner.clock = virtual_clock.VirtualClock(tmp_path / "clock")
    history = []

    def send(pid, sig, children, *, pids=None):
        if sig == signal.SIGCONT:
            assert pids == [pid]
        history.append((sig, runner.clock.epoch))
        return [pid]

    def stopped(pids, *, timeout):
        assert pids == [runner.proc.pid]
        assert 0 < timeout <= 0.025
        assert runner.clock.paused is None
        assert history[-1] == (signal.SIGSTOP, 0)
        return ready

    monkeypatch.setattr(runtime, "_signal_tree", send)
    monkeypatch.setattr(runtime, "_descendants", lambda pid, children, **kw: [pid])
    monkeypatch.setattr(virtual_clock, "wait_stopped", stopped)
    try:
        runner._freeze()
        runner._freeze()
        runner._unfreeze()
        runner._unfreeze()
        assert history == [(signal.SIGSTOP, 0), (signal.SIGCONT, 2 if ready else 0)]
        assert runner.clock_stats["stop_timeouts"] == int(not ready)
        assert runner.clock_stats["pauses"] == 1
    finally:
        runner.clock.close()


@pytest.mark.parametrize("last_scan", [0.024, 0.026])
def test_stop_rescans_for_late_forks_with_one_shared_deadline(monkeypatch, last_scan):
    now = 0.0
    scans = iter([([1, 2], 0.010), ([1, 2, 3], 0.020), ([1, 2, 3], last_scan)])
    waits = []

    def scan(pid, children, *, stop):
        nonlocal now
        assert stop
        found, now = next(scans)
        return found

    def stopped(pids, *, timeout):
        waits.append((pids, timeout))
        return True

    monkeypatch.setattr(runtime.time, "monotonic", lambda: now)
    monkeypatch.setattr(virtual_clock, "wait_stopped", stopped)
    monkeypatch.setattr(runtime, "_descendants", scan)
    assert runtime._wait_tree_stopped(1, None, [1], 0.025) == (last_scan <= 0.025)
    assert [pids for pids, _ in waits] == [[1], [1, 2], [1, 2, 3]]
    assert [s for _, s in waits] == pytest.approx([0.025, 0.015, 0.005])


def test_freeze_covers_detached_helper_spawned_by_worker_thread():
    # A separate process group evades killpg, and a worker's child is absent
    # from the leader's /proc/<pid>/task/<pid>/children.
    code = """
import subprocess, sys, threading
def worker():
    with subprocess.Popen(["sleep", "10"], start_new_session=True) as helper:
        print(helper.pid, flush=True)
        sys.stdin.read(1)
        helper.terminate()
thread = threading.Thread(target=worker)
thread.start()
thread.join()
"""
    with subprocess.Popen(
        [sys.executable, "-c", code], start_new_session=True, text=True,
        stdout=subprocess.PIPE, stdin=subprocess.PIPE,
    ) as proc:
        helper = int(proc.stdout.readline())
        try:
            pids = runtime._signal_tree(proc.pid, signal.SIGSTOP, lambda pid: [])
            assert set(pids) == {proc.pid, helper}
            assert virtual_clock.wait_stopped(pids, timeout=1)
        finally:
            runtime._signal_tree(proc.pid, signal.SIGCONT, lambda pid: [])
            try:
                proc.communicate("x", timeout=2)
            except subprocess.TimeoutExpired:
                os.kill(helper, signal.SIGKILL)
                proc.kill()
                raise
        assert proc.returncode == 0


@pytest.mark.parametrize(
    ("flag", "env", "on"), [(False, "1", True), (True, "1", False), (False, "0", False)]
)
def test_default_clock_and_opt_out(monkeypatch, flag, env, on):
    monkeypatch.setenv("PLAYTEST_VIRTUAL_CLOCK", env)
    assert virtual_clock.enabled(flag) == on


def test_older_replay_reports_difference_only_when_mode_changes():
    paused = {"runtime": {"virtual_clock": {"enabled": True}}}
    raw = {"runtime": {"virtual_clock": {"enabled": False}}}
    assert virtual_clock.replay_note({}, raw) is None
    assert virtual_clock.replay_note(paused, paused) is None
    assert "Only the replay" in virtual_clock.replay_note({}, paused)
    assert "Only the original" in virtual_clock.replay_note(paused, raw)
