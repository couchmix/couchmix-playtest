"""Real Couchmix input, glibc evdev discovery and delivery inside a private jail."""

import contextlib
import select
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest

from playtester.pad_host import SocketEvdev, _free_minors
from playtester.proxy import CONSOLE, Proxy, awaiting_read, fingerprint
from playtester.runtime import _isolate_input


def test_distinct_minors_or_fail(monkeypatch):
    monkeypatch.setattr(Path, "exists", lambda p: p.name not in {"13:253", "13:194"})
    assert _free_minors(2) == [253, 194]
    with pytest.raises(RuntimeError, match="free evdev minors"):
        _free_minors(3)


def test_delivery_requires_reading_a_broadcast():
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        pad = SocketEvdev(Path(tmp), slot=0, minor=255)
        stack.callback(pad.destroy)
        pad._broadcast(b"before open")
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1.0)
            client.connect(pad.server.getsockname())
            pad.accept_clients()
            snapshot = pad.snapshot()
            assert snapshot["clients"] == 1 and snapshot["broadcast_clients"] == 0
            pad._broadcast(b"after open")
            assert pad.snapshot()["unread_bytes"] > 0
            assert client.recv(64) == b"after open"
            snapshot = pad.snapshot()
            assert snapshot["broadcast_clients"] == 1 and snapshot["unread_bytes"] == 0
        assert pad.snapshot()["broadcast_clients"] == 0


def test_only_a_reader_that_drained_the_broadcast_proves_delivery():
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        pad = SocketEvdev(Path(tmp), slot=0, minor=255)
        stack.callback(pad.destroy)
        idle, reader, late = [stack.enter_context(socket.socket(socket.AF_UNIX)) for _ in range(3)]
        for client in (idle, reader):
            client.connect(pad.server.getsockname())
        pad._broadcast(b"first")
        late.connect(pad.server.getsockname())
        pad.accept_clients()
        before = pad.snapshot()
        assert before["clients"] == 3 and before["broadcast_clients"] == 2
        assert before["drained_clients"] == 0 and awaiting_read({"1": before})
        assert reader.recv(64) == b"first"
        after = pad.snapshot()
        assert after["unread_bytes"] > 0 and after["drained_clients"] == 1
        assert not awaiting_read({"1": after})
        assert awaiting_read({"1": after, "2": before})
        pad._broadcast(b"second")
        assert pad.snapshot()["drained_clients"] == 0
        assert late.recv(64) == b"second"
        assert pad.snapshot()["drained_clients"] == 1
        late.close()
        assert pad.snapshot()["drained_clients"] == 0


def test_isolation_keeps_graphics_devices_and_existing_private_input_dir():
    args = [
        "--dev-bind",
        "/dev/dri/node",
        "/dev/dri/node",
        "--dir",
        "/dev/input",
        "--remount-ro",
        "/",
        "--",
        "game",
    ]
    original = args.copy()
    _isolate_input(args)
    assert args == original
    args[3:5] = ["--dev-bind", "/dev/couchmix-pads", "/dev/input"]
    _isolate_input(args)
    assert args == original


@pytest.mark.parametrize("count", [True, 0, -1, 1.5, 5])
def test_bad_pad_counts(tmp_path, count):
    with pytest.raises(ValueError, match="1 to 4"):
        Proxy(tmp_path, tmp_path, pad_count=count)


def test_all_slots_are_sent_or_nothing(tmp_path, monkeypatch):
    proxy = Proxy(tmp_path, tmp_path, pad_count=3)
    sent = []
    monkeypatch.setattr(proxy, "_request", lambda op, pad, **s: sent.append((pad, s["buttons"])))
    with pytest.raises(ValueError):
        proxy.send({1: ("x",), 3: ("left", "right")})
    with pytest.raises(ValueError):
        proxy.send({4: ("a",)})
    assert sent == []
    proxy.send({2: ("b",)})
    proxy.send(("a",))
    assert sent == [(1, ()), (2, ("b",)), (3, ()), (1, ("a",)), (2, ()), (3, ())]


def _probe_command(proxy, large_files):
    binary = proxy.work / "probe"
    args = ["cc", "-O2", "-Wall", "-Wextra", "-Werror"]
    if large_files:
        args.append("-D_FILE_OFFSET_BITS=64")
    subprocess.run([*args, Path(__file__).with_name("pad_probe.c"), "-o", binary], check=True)
    # Simulate a console that already has controller clones attached. Never
    # mount actual host devices in this test, even if isolation regresses.
    host = proxy.work / "console-pads"
    host.mkdir()
    (host / "event3").touch()
    (host / "host-marker").touch()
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
        "--dev-bind",
        host,
        "/dev/input",
        "--ro-bind",
        proxy.ipc,
        "/run/couchmix/pad",
        "--ro-bind",
        proxy.shim_path,
        "/shim.so",
        "--ro-bind",
        binary,
        "/probe",
        "--ro-bind",
        binary,
        "/other/event0",
        "--setenv",
        "LD_PRELOAD",
        "/shim.so",
        "--setenv",
        "PLAYTEST_PAD_DIR",
        "/run/couchmix/pad",
    ]
    if proxy.pad_count != 1:
        args.extend(["--setenv", "PLAYTEST_PAD_COUNT", str(proxy.pad_count)])
    else:
        args.extend(["--unsetenv", "PLAYTEST_PAD_COUNT"])
    for slot in reversed(range(proxy.pad_count)):
        args.extend(["--ro-bind", proxy.work / f"event{slot}", f"/dev/input/event{slot}"])
    args.extend(["--remount-ro", "/", "--", "/probe", str(proxy.pad_count)])
    _isolate_input(args)
    return args


def _expect(proc, line):
    assert select.select([proc.stdout], [], [], 5)[0], f"Timeout waiting for {line!r}"
    assert proc.stdout.readline().strip() == line


@pytest.mark.runtime
@pytest.mark.parametrize(("count", "large_files"), [(1, False), (4, False), (4, True)])
def test_evdev_probe(count, large_files):
    if not (
        shutil.which("cc")
        and shutil.which("bwrap")
        and (CONSOLE / "input/couchmix_input.py").is_file()
        and (CONSOLE / "runner/couchmix-wlproxy").is_file()
    ):
        pytest.skip("C compiler, bubblewrap and built Couchmix console required")

    # Short temporary paths keep Linux's sun_path under 108 bytes.
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        proxy = Proxy(Path(tmp), Path(tmp), pad_count=count)
        stack.callback(proxy.close)
        proxy.start()
        assert "pad_host.py" in fingerprint()
        cmd = _probe_command(proxy, large_files)
        subprocess.run([*cmd, "0"], check=True, timeout=5)
        assert not (proxy.work / "console-pads/event0").exists()
        assert proxy.wait_for_client()
        assert all(proxy.pads_opened.values())
        assert not any(proxy.pads_live.values())
        proxy.check_axes()
        assert not any(proxy.pads_live.values())
        assert not any(proxy.stalled_drops.values())
        assert all(s["clients"] == 0 for s in proxy.evdev_state().values())
        dead = proxy.verify(proxy.send({count: ("a",)}), 1)["pads"][str(count)]
        assert dead["evdev_clients"] == 0 and not dead["delivered"]
        proxy.send(())

        # Fill P4's socket while the other three readers check every report.
        repeats = 2
        if count == 4:
            # SO_SNDBUF is host-dependent. Linux charges each queued 48-byte
            # packet (including its socket buffer) well over 256 bytes.
            with socket.socket(socket.AF_UNIX) as sock:
                size = sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
            repeats = 2 * (size // 512 + 1) + 1  # finish with a nonneutral hold

        proc = stack.enter_context(
            subprocess.Popen([*cmd, str(repeats)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        )
        stack.callback(proc.kill)
        _expect(proc, b"READY")
        proxy.check_axes()
        assert all(proxy.pads_live.values())
        for checks in proxy.axis_check.values():
            assert len(checks) == 2 and all(c["delivered"] for c in checks)
        keys = {n: (name,) for n, name in enumerate("abxy"[:count], 1)}
        press = proxy.verify(proxy.send(keys), 5)
        assert press["frames"] == 5
        assert all(rep["delivered"] for rep in press["pads"].values())
        # A second fd on the same pad stays open without reading the release.
        with socket.socket(socket.AF_UNIX) as idle:
            idle.connect(str(proxy.ipc / "evdev0.sock"))
            states = proxy.send(())
            releases = proxy.verify(states, 3)["pads"]
            assert all(rep["delivered"] for rep in releases.values())
            assert releases["1"]["evdev_clients"] == 2
            assert releases["1"]["drained_clients"] == 1
            assert releases["1"]["unread_bytes"] > 0
        for frame in range(2, repeats):
            states = proxy.send(keys if frame % 2 == 0 else ())
        _expect(proc, b"DONE")
        reports = proxy.verify(states, 1)["pads"]
        assert len(reports) == count
        for key, rep in reports.items():
            assert rep["delivered"] == proxy.pads_live[key] == (key != "4")
            assert rep["evdev_clients"] == int(key != "4")
            assert rep["stalled_drops"] == proxy.stalled_drops[key] == int(key == "4")
        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
        # No state change, hence no broadcast. A hung-up reader still cannot
        # count as proof that a held button is reaching the game.
        again = proxy.verify(proxy.send(keys if count == 4 else ()), 1)
        assert not any(rep["delivered"] for rep in again["pads"].values())
