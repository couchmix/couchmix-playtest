"""Exercise force feedback from a jailed engine, with no hardware controllers involved."""

import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from playtester import pad_host


@pytest.fixture(scope="module")
def binaries(tmp_path_factory):
    if not shutil.which("cc") or not shutil.which("bwrap"):
        pytest.skip("A C compiler and Bubblewrap are required")
    temp = tmp_path_factory.mktemp("ff")
    probe, shim = temp / "probe", temp / "shim.so"
    flags = ["cc", "-O2", "-Werror", "-Wall", "-Wextra"]
    source = Path(pad_host.__file__).with_name("pad_shim.c")
    probe_src = Path(__file__).with_name("rumble_probe.c")
    subprocess.run(
        [
            *flags,
            "-shared",
            "-fPIC",
            "-Wl,-z,now,--wrap=dlsym,--wrap=pthread_mutex_lock",
            "-DCHECK_SIGNAL_SAFETY",
            source,
            probe_src,
            "-o",
            shim,
            "-ldl",
        ],
        check=True,
    )
    subprocess.run([*flags, "-rdynamic", probe_src, "-o", probe], check=True)
    return probe, shim


@pytest.mark.runtime
@pytest.mark.parametrize("mode", ["off", "basic", "pressure", "close"])
def test_jailed_force_feedback(binaries, monkeypatch, mode):
    probe, shim = binaries
    monkeypatch.setenv("PLAYTEST_PAD_RUMBLE", "0" if mode == "off" else "1")
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        manager = pad_host.SocketPadManager(work, 1)
        try:
            pad = manager.slots[0]
            pad.create({1: [304], 3: []}, "Test", 1, 2, 3, 4, "couchmix/pad0")
            event = work / "event0"
            event.touch()
            args = [
                "bwrap",
                "--die-with-parent",
                "--ro-bind",
                "/usr",
                "/usr",
                "--ro-bind",
                "/lib",
                "/lib",
                "--ro-bind-try",
                "/lib64",
                "/lib64",
                "--dev",
                "/dev",
                "--dir",
                "/dev/input",
                "--ro-bind",
                event,
                "/dev/input/event0",
                "--ro-bind",
                pad.meta_path,
                "/pad/pad0.meta",
                "--bind",
                work / "pads-ipc/evdev0.sock",
                "/pad/evdev0.sock",
                "--ro-bind",
                shim,
                "/shim.so",
                "--ro-bind",
                probe,
                "/test",
                "--setenv",
                "PLAYTEST_PAD_DIR",
                "/pad",
                "--setenv",
                "PLAYTEST_PAD_COUNT",
                "1",
                "--setenv",
                "LD_PRELOAD",
                "/shim.so",
                "--remount-ro",
                "/",
                "--",
                "/test",
                mode,
            ]
            # Don't read until the client exits, including in the backpressure case.
            result = subprocess.run(args, capture_output=True, timeout=5, check=True)
            manager.poll_sockets()
            manager.snapshot()
            observed = manager.feedback(b"R")
            stats = observed["rumble"]
            assert stats["enabled"] is (mode != "off")
            if mode == "off":
                assert stats["uploads"] == stats["plays"] == stats["dropped_telemetry"] == 0
            elif mode == "close":
                assert stats["uploads"] == 22
                assert stats["plays"] == stats["stops"] == 20
                assert not stats["pads"]["1"]["active"]
                assert not stats["dropped_telemetry"]
                stops = [e for e in observed["rumble_events"] if e["op"] == "stop"]
                assert len(stops) == 20
                assert all(e["reason"] == "close" and e["id"] == 1 for e in stops)
            elif mode == "pressure":
                assert stats["plays"] > 0 and stats["dropped_telemetry"] > 0
                assert stats["plays"] + stats["dropped_telemetry"] == 100_000
                assert stats["stops"] == 1 and not stats["pads"]["1"]["active"]
            else:
                assert result.stdout == b"ok\n"
                assert stats["uploads"] == 20 and stats["plays"] == 5
                assert stats["stops"] == 5 and stats["zero_uploads"] == 1
                assert stats["max_strong"] == 65535 and stats["max_weak"] == 32768
                assert stats["active_ms_total"] >= 40 and stats["longest_continuous_ms"] >= 25
                assert [
                    row["reason"] for row in observed["rumble_events"] if row["op"] == "stop"
                ] == [
                    "explicit",
                    "zero_upload",
                    "expired",
                    "gain",
                    "erase",
                ]
        finally:
            manager.destroy()


def test_active_duration_freezes_and_suspend_stops():
    pad = pad_host.Rumble(0, enabled=True)
    start = pad.origin
    ms = 1_000_000

    def play(at, duration=0):
        now = start + at * ms
        with patch.object(pad_host.time, "monotonic_ns", return_value=now):
            pad.observe((0, 0, now, pad_host._PLAY, 0, 5, 0, duration, 0, 1))

    play(0, 250)
    pad.control(b"F", start + 100 * ms)
    assert pad.summary(start + 10_000 * ms)["active_ms_total"] == 100
    pad.control(b"U", start + 12_000 * ms)
    assert pad.summary(start + 13_000 * ms)["active_ms_total"] == 250
    play(14_000)
    pad.control(b"M", start + 14_100 * ms)
    assert pad.summary(start + 25_000 * ms)["active_ms_total"] == 350
    pad.control(b"U", start + 26_000 * ms)
    pad.control(b"M1", start + 26_200 * ms)
    play(26_500)
    assert not pad.summary(start + 30_000 * ms)["active"]
    pad.control(b"C1", start + 31_000 * ms)
    for i in range(100):
        play(31_100 + i * 100)
    assert len(pad.events) == 64
    assert pad.summary(start + 41_100 * ms)["longest_continuous_ms"] == 10_000


def test_stream_reassembles_split_and_coalesced_events():
    with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as client:
        pad = pad_host.SocketEvdev(Path(temp), 0, 255)
        try:
            pad.rumble.enabled = True
            client.connect(pad.server.getsockname())
            pad.accept_clients()
            peer = next(iter(pad.clients))
            data = pad_host._FF.pack(
                0x31464650, 1, pad.rumble.origin, pad_host._PLAY, 3, 10, 20, 0, 0, 1
            )
            client.sendall(data[:5])
            pad._drain(peer)
            assert pad.rumble.stats["plays"] == 0
            client.sendall(data[5:] + data)
            pad._drain(peer)
            assert pad.rumble.stats["plays"] == pad.rumble.stats["dropped_telemetry"] == 2
        finally:
            pad.destroy()


def test_long_rumble_note_requires_one_uninterrupted_live_interval(monkeypatch):
    monkeypatch.setenv("PLAYTEST_PAD_RUMBLE", "1")
    with tempfile.TemporaryDirectory() as temp:
        manager = pad_host.SocketPadManager(Path(temp), 2)
        try:
            pad = manager.slots[0].rumble
            start = pad.origin
            second = 1_000_000_000
            with patch.object(pad_host.time, "monotonic_ns") as clock:
                clock.return_value = start
                pad.observe((0, 0, start, pad_host._PLAY, 0, 1, 0, 0, 0, 1))
                clock.return_value += 4 * second
                manager.feedback(b"M")
                manager.feedback(b"F")
                clock.return_value += 10 * second
                manager.feedback(b"U")
                assert "note" not in manager.feedback(b"R")["rumble"]
                pad.observe((0, 0, clock.return_value, pad_host._PLAY, 0, 1, 0, 0, 0, 1))
                clock.return_value += 5 * second - 1
                assert "note" not in manager.feedback(b"R")["rumble"]
                clock.return_value += 1
                stats = manager.feedback(b"R")["rumble"]
                assert stats["note"] == "long_continuous_rumble"
                assert stats["active_ms_total"] == 9000
                assert stats["longest_continuous_ms"] == 5000
                assert stats["pads"]["2"]["active_ms_total"] == 0
        finally:
            manager.destroy()


def test_only_the_last_alias_of_the_sender_stops_rumble(monkeypatch):
    monkeypatch.setenv("PLAYTEST_PAD_RUMBLE", "1")
    with (
        tempfile.TemporaryDirectory() as temp,
        socket.socket(socket.AF_UNIX) as sender,
        socket.socket(socket.AF_UNIX) as probe,
    ):
        manager = pad_host.SocketPadManager(Path(temp), 1)
        try:
            pad = manager.slots[0]
            sender.connect(pad.server.getsockname())
            probe.connect(pad.server.getsockname())
            now = pad.rumble.origin

            def event(op, strength, value):
                return pad_host._FF.pack(0x31464650, 0, now, op, 0, strength, 0, 0, 0, value)

            with sender.dup() as alias:
                sender.sendall(event(pad_host._PLAY, 1, 1))
                sender.close()
                manager.poll_sockets()
                assert pad.rumble.active == 0
                # An independent process may reuse effect number zero.
                probe.sendall(
                    event(pad_host._UPLOAD, 0, 0)
                    + event(pad_host._ERASE, 0, 0)
                    + event(pad_host._PLAY, 0, 0)
                )
                probe.close()
                assert manager.feedback(b"R")["rumble"]["pads"]["1"]["active"]
                assert len(pad.clients) == 1
                alias.sendall(event(pad_host._PLAY, 2, 1))
            # No EVIOCRMFF or further input. EOF alone must stop the motors.
            manager.poll_sockets()
            result = manager.feedback(b"R")
            assert result["rumble"]["stops"] == 1
            assert not result["rumble"]["pads"]["1"]["active"]
            assert result["rumble_events"][-1]["reason"] == "close"
            assert not pad.clients
        finally:
            manager.destroy()


@pytest.mark.parametrize("boundary", ["close", "summary"])
def test_final_drain_reads_past_the_live_tick_budget(monkeypatch, boundary):
    monkeypatch.setenv("PLAYTEST_PAD_RUMBLE", "1")
    with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as client:
        manager = pad_host.SocketPadManager(Path(temp), 1)
        try:
            pad = manager.slots[0]
            client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 * 1024)
            client.settimeout(2)
            client.connect(pad.server.getsockname())
            fields = (0x31464650, 0, pad.rumble.origin, pad_host._PLAY, 0, 1, 0, 0, 0)
            client.sendall(pad_host._FF.pack(*fields, 1) * 3500 + pad_host._FF.pack(*fields, 0))
            manager.poll_sockets()
            assert 0 < pad.rumble.stats["plays"] <= 1024
            if boundary == "close":
                client.close()
                manager.snapshot()
                assert not pad.clients
            result = manager.feedback(b"R")
            assert result["rumble"]["plays"] == 3500
            assert result["rumble"]["stops"] == 1
            assert result["rumble_events"][-1]["reason"] == "explicit"
            assert len(result["rumble_events"]) == 64
        finally:
            manager.destroy()


def test_total_active_time_rounds_to_microseconds():
    with tempfile.TemporaryDirectory() as temp:
        manager = pad_host.SocketPadManager(Path(temp), 2)
        try:
            manager.slots[0].rumble.total = 100_000
            manager.slots[1].rumble.total = 200_000
            assert manager.feedback(b"R")["rumble"]["active_ms_total"] == 0.3
        finally:
            manager.destroy()
