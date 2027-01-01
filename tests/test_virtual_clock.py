"""Real Linux group stops exercise both sides of the shared clock page."""

import os
import select
import signal
import subprocess
import time
from pathlib import Path

import pytest

from playtester.proxy import ensure_pad_shim
from playtester.virtual_clock import VirtualClock


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    folder = tmp_path_factory.mktemp("probe")
    cc = [
        "cc",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-pthread",
        Path(__file__).with_name("clock_probe.c"),
    ]
    driver = folder / "libdrm_probe.so"
    subprocess.run([*cc, "-DDRIVER", "-shared", "-fPIC", "-o", driver], check=True)
    subprocess.run([*cc, "-DEARLY", "-shared", "-fPIC", "-o", folder / "early.so"], check=True)
    binary = folder / "probe"
    subprocess.run([*cc, driver, "-o", binary], check=True)
    return binary


def run_probe(probe, tmp_path, mode, *, stops, seconds, enabled=True):
    path = tmp_path / "clock"
    clock = VirtualClock(path)
    env = {"LD_PRELOAD": str(ensure_pad_shim())}
    if enabled:
        env["PLAYTEST_CLOCK"] = str(path)
    process = subprocess.Popen(
        [probe, mode], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    frozen = 0.0
    try:
        assert select.select([process.stdout], [], [], 5)[0], "Probe failed to start"
        assert process.stdout.readline().strip() == "READY"
        for _ in range(stops):
            time.sleep(0.2 if mode == "wait" else 0.002)
            process.send_signal(signal.SIGSTOP)
            # WUNTRACED reports completion of the entire thread-group stop.
            pid, status = os.waitpid(process.pid, os.WUNTRACED)
            assert pid == process.pid and os.WIFSTOPPED(status)
            clock.freeze()
            start = time.monotonic()
            time.sleep(seconds)
            frozen += time.monotonic() - start
            clock.resume()
            process.send_signal(signal.SIGCONT)
        output, _ = process.communicate("x", timeout=8)
        assert process.returncode == 0, output
        print(output.strip())
        return frozen, [line.split() for line in output.splitlines()]
    finally:
        process.kill()
        process.wait()
        clock.close()


@pytest.mark.parametrize(("enabled", "stops"), [(True, 250), (False, 30)])
def test_clocks_never_reverse_and_driver_keeps_real_time(probe, tmp_path, enabled, stops):
    frozen, rows = run_probe(probe, tmp_path, "spin", stops=stops, seconds=0.003, enabled=enabled)
    (wall,) = [float(row[1]) for row in rows if row[0] == "driver"]
    assert wall > frozen
    clocks = [row for row in rows if row[0] == "clock"]
    assert len(clocks) == 4
    for _, clock, backwards, samples, elapsed in clocks:
        assert int(samples) > stops and int(backwards) == 0, clock
        assert wall - float(elapsed) == pytest.approx(frozen if enabled else 0, abs=0.06)


def test_virtual_deadlines_survive_five_second_freeze(probe, tmp_path):
    _, rows = run_probe(probe, tmp_path, "wait", stops=1, seconds=5)
    results = {name: float(value) for name, value in rows}
    # Realtime and driver deadlines still expire while the process is stopped.
    assert 0.1 < results.pop("realtime") < 1.5
    assert 0.1 < results.pop("driver") < 1.5
    assert 0 < results.pop("ticks") < 60  # 60 Hz, no 300-expiration backlog
    assert 0.14 <= results.pop("timer") < 1
    assert len(results) == 12 and {"futex", "futex_relative", "pi2"} <= results.keys()
    for name, elapsed in results.items():
        assert 1.95 <= elapsed < 3, name


def test_preload_constructor_signals_realtime_pi_and_cancellation(probe, tmp_path):
    path = tmp_path / "clock"
    clock = VirtualClock(path)
    try:
        # A prior pause makes a mistaken offset on a realtime deadline observable.
        clock.freeze()
        time.sleep(0.5)
        clock.resume()
        env = {
            "LD_PRELOAD": f"{ensure_pad_shim()}:{probe.with_name('early.so')}",
            "PLAYTEST_CLOCK": str(path),
        }
        output = subprocess.check_output([probe, "abi"], env=env, text=True, timeout=5)
    finally:
        clock.close()
    print(output.strip())
    results = dict(line.split() for line in output.splitlines())
    assert results["early"] == results["cancellation"] == results["reuse"] == "ok"
    assert results["signals"] == "1000"
    assert 0.075 <= float(results["legacy_pi"]) < 0.4
    assert 0.8 < float(results["remaining"]) < 1.0


def test_timer_armed_while_another_thread_is_blocked_reading(probe, tmp_path):
    _, rows = run_probe(probe, tmp_path, "timer", stops=1, seconds=0.5)
    (_, ticks, fired), (_, armed) = rows
    assert 0.095 <= (int(fired) - int(armed)) / 1e9 < 1
    assert 1 <= int(ticks) < 6  # A 60 Hz timer must not count the 500 ms pause.


@pytest.mark.parametrize("kind", ["signal", "broadcast"])
def test_notification_while_timeout_reacquires_mutex(probe, tmp_path, kind):
    _, rows = run_probe(probe, tmp_path, kind, stops=1, seconds=0.7)
    [(_, code, predicate, elapsed)] = rows
    assert int(predicate) == 1 and int(code) == 0
    assert 0.14 <= float(elapsed) < 0.45
