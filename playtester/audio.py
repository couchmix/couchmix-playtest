"""Private PulseAudio monitor. The recording clock follows completed game ticks."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from .audio_metrics import CHANNELS, RATE, measure
from .game import FPS

BLOCK = CHANNELS * 2
BYTES_PER_TICK = RATE * BLOCK // FPS
DUMMY = {"captured": False, "driver": "dummy"}


class ActivePCM:
    """Always drain the monitor, committing only the interval between unfreeze and freeze."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.changed = threading.Condition()
        self.start: int | None = None
        self.received = 0
        self.pcm = (folder / "active.pcm").open("wb", buffering=0)
        self.index = folder / "index.jsonl"

    def feed(self, data: bytes):
        with self.changed:
            if self.start is not None:
                if self.pcm.write(data) != len(data):
                    raise OSError("Incomplete PCM write")
                self.received += len(data)
                self.changed.notify_all()

    def begin(self, tick: int):
        with self.changed:
            if self.pcm.tell() != tick * BYTES_PER_TICK or self.start is not None:
                raise ValueError("Audio capture lost its place in the game timeline")
            self.start = tick
            self.received = 0

    def pause(self, tick: int, *, tail=0.08):
        with self.changed:
            if self.start is None:
                return
            size = (tick - self.start) * BYTES_PER_TICK
            if size < 0:
                raise ValueError("Audio segment ends before it starts")
            # A final block can still be in the device buffer after SIGSTOP.
            self.changed.wait_for(lambda: self.received >= size, timeout=tail)
            offset = self.start * BYTES_PER_TICK
            end = offset + size
            # Complete a short interval with silence and trim excess locally, so
            # one slow controller read cannot shift the rest of the soundtrack.
            self.pcm.truncate(end)
            self.pcm.seek(end)
            row = {
                "start": self.start,
                "end": tick,
                "offset": offset,
                "bytes": size,
                "received": self.received,
            }
            self.start = None
            with self.index.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")

    def close(self):
        with self.changed:
            if self.start is not None:
                self.pcm.truncate(self.start * BYTES_PER_TICK)
                self.start = None
            self.pcm.close()


# The live daemon can be killed without running any Python cleanup. Arm the
# child *after* spawning, avoiding preexec_fn in an already threaded process.
_PARENT_GUARD = """
import ctypes, os, signal, sys
if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != int(sys.argv[1]):
    sys.exit(1)
os.execv(sys.argv[2], sys.argv[2:])
"""


def _spawn(args, env, log, stdout=subprocess.DEVNULL):
    return subprocess.Popen(
        [sys.executable, "-c", _PARENT_GUARD, str(os.getpid()), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=log,
        start_new_session=True,
    )


def _stop(proc):
    if proc and proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Capture:
    """One local sink and recorder, isolated from host sound and other games."""

    def __init__(self, directory: Path):
        self.folder = directory / "audio"
        self.socket: Path | None = None
        self.server = self.recorder = self.thread = self.track = None
        self.ready = threading.Event()
        self.stopping = False
        self.error: str | None = None

    def _start(self, runtime: Path, server: str, recorder: str):
        pulse = runtime / "pulse"
        pulse.mkdir(mode=0o700)
        sock = self.socket = pulse / "native"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(runtime),
            "XDG_RUNTIME_DIR": str(runtime),
            "PULSE_RUNTIME_PATH": str(pulse),
            "PULSE_STATE_PATH": str(pulse),
        }
        self.folder.mkdir(exist_ok=True)
        with (self.folder / "capture.log").open("ab") as log:
            self.server = _spawn(
                [
                    server,
                    "--daemonize=no",
                    "--exit-idle-time=-1",
                    "--disallow-exit",
                    "--use-pid-file=no",
                    "--disable-shm=yes",
                    "--log-level=error",
                    "-n",
                    "-L",
                    "module-null-sink sink_name=playtest format=s16le rate=48000 channels=2",
                    "-L",
                    f"module-native-protocol-unix auth-anonymous=1 socket={sock}",
                ],
                env,
                log,
            )
            deadline = time.monotonic() + 3
            while not sock.is_socket():
                if self.server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("PulseAudio could not start an isolated sink")
                time.sleep(0.01)
            self.recorder = _spawn(
                [
                    recorder,
                    "--raw",
                    "--format=s16le",
                    "--rate=48000",
                    "--channels=2",
                    "--latency-msec=20",
                    "-d",
                    "playtest.monitor",
                ],
                {**env, "PULSE_SERVER": f"unix:{sock}"},
                log,
                subprocess.PIPE,
            )
        self.track = ActivePCM(self.folder)
        self.thread = threading.Thread(target=self._drain, name="audio-monitor", daemon=True)
        self.thread.start()

    def _drain(self):
        try:
            fd = self.recorder.stdout.fileno()
            carry = b""
            while data := os.read(fd, 16384):
                data = carry + data
                size = len(data) // BLOCK * BLOCK
                carry = data[size:]
                if not size:
                    continue
                self.track.feed(data[:size])
                self.ready.set()
            if not self.stopping:
                self.error = "PulseAudio monitor closed unexpectedly"
        except (OSError, ValueError) as exc:
            if not self.stopping:
                self.error = str(exc)
        finally:
            self.ready.set()

    def begin(self, tick: int):
        # The null sink's initial wakeup can take two seconds. Most games
        # finish booting later. Any remaining wait happens while frozen.
        if not self.error and not self.ready.wait(6):
            self.error = "PulseAudio monitor sent no audio blocks"
        if not self.error:
            try:
                self.track.begin(tick)
            except (OSError, ValueError) as exc:
                self.error = str(exc)

    def pause(self, tick: int):
        if not self.error:
            try:
                self.track.pause(tick)
            except (OSError, ValueError) as exc:
                self.error = str(exc)

    def close(self):
        self.stopping = True
        _stop(self.recorder)
        _stop(self.server)
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1)
        if self.socket is not None:
            with contextlib.suppress(OSError):
                self.socket.unlink(missing_ok=True)
        if self.recorder:
            self.recorder.stdout.close()
        if self.track:
            with contextlib.suppress(OSError):
                self.track.close()
                # A game that fails before launch yields never reaches finish().
                raw = self.folder / "active.pcm"
                if not raw.stat().st_size:
                    raw.unlink()


def start(directory: Path, runtime: Path) -> Capture | None:
    server = shutil.which("pulseaudio")
    recorder = shutil.which("parec")
    if not server or not recorder:
        return None
    capture = Capture(directory)
    try:
        capture._start(runtime, server, recorder)
        return capture
    except BaseException as exc:
        capture.close()
        if isinstance(exc, (OSError, RuntimeError)) and not isinstance(exc, InterruptedError):
            return None
        raise


def _write_wav(raw: Path, out: Path, start: int, end: int):
    """Read a committed interval without loading a long session into memory."""
    remaining = (end - start) * BYTES_PER_TICK
    if not 0 <= start < end or raw.stat().st_size < end * BYTES_PER_TICK:
        raise ValueError("The captured audio does not cover that interval")
    out.parent.mkdir(parents=True, exist_ok=True)
    with raw.open("rb") as src, wave.open(str(out), "wb") as dest:
        dest.setparams((CHANNELS, 2, RATE, remaining // BLOCK, "NONE", ""))
        src.seek(start * BYTES_PER_TICK)
        while remaining:
            data = src.read(min(remaining, 1 << 20))
            if not data:
                raise ValueError("The audio recording ended early")
            dest.writeframesraw(data)
            remaining -= len(data)


def finish(directory: Path, capture: Capture | None, frames: list[dict]) -> dict:
    """Finalize before encoding the film. Sound failures must not lose a playtest."""
    if not capture:
        return DUMMY.copy()
    path = directory / "audio.wav"
    temp = directory / ".writing.wav"
    raw = capture.folder / "active.pcm"
    try:
        if capture.error:
            return {"captured": False, "driver": "pulse-null-sink", "error": capture.error}
        if not frames or not frames[-1]["ticks"]:
            return {"captured": False, "driver": "pulse-null-sink"}
        _write_wav(raw, temp, 0, frames[-1]["ticks"])
        metrics = measure(temp, frames)
        temp.replace(path)
        return metrics
    except (OSError, ValueError, wave.Error, EOFError) as exc:
        return {"captured": False, "driver": "pulse-null-sink", "error": str(exc)}
    finally:
        for scratch in (raw, temp):
            with contextlib.suppress(OSError):
                scratch.unlink(missing_ok=True)


def _clip_wav(wav: Path, dest: Path, first: int, last: int):
    with wave.open(str(wav), "rb") as src, wave.open(str(dest), "wb") as dst:
        dst.setparams(src.getparams())
        first_sample = first * src.getframerate() // FPS
        count = last * src.getframerate() // FPS - first_sample
        if first_sample + count > src.getnframes():
            raise ValueError("The captured audio does not cover that interval")
        src.setpos(first_sample)
        while count:
            part = min(count, RATE)
            data = src.readframes(part)
            if len(data) != part * src.getnchannels() * src.getsampwidth():
                raise ValueError("The WAV recording ended early")
            dst.writeframesraw(data)
            count -= part


def export(directory: Path, start: int, end: int, *, out_path: Path | None = None) -> dict:
    """Cut committed PCM by trace frame number, during play or after finalization."""
    directory = directory.resolve()
    trace = json.loads((directory / "trace.json").read_text())
    if error := ((trace.get("runtime") or {}).get("audio") or {}).get("error"):
        raise ValueError(f"Audio capture failed in this session: {error}")
    frames = trace["frames"]
    if not 0 <= start < end < len(frames):
        raise ValueError(f"Use 0 <= from < to <= {len(frames) - 1}")
    first, last = frames[start]["ticks"], frames[end]["ticks"]
    if not 0 <= first < last:
        raise ValueError("Choose frames that span positive play time")
    out = (out_path or directory / "clips" / f"audio-{start:03}-{end:03}.wav").resolve()
    wav = directory / "audio.wav"
    raw = directory / "audio/active.pcm"
    if out == wav or out.suffix.lower() != ".wav":
        raise ValueError("Select a .wav clip path separate from the session's audio.wav")
    if not wav.is_file() and not raw.is_file():
        raise ValueError("No audio was captured in this session")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        dest = Path(tmp) / "clip.wav"
        if wav.is_file():
            try:
                _clip_wav(wav, dest, first, last)
            except (wave.Error, EOFError) as exc:
                raise ValueError(f"Invalid session WAV at {wav}") from exc
        else:
            _write_wav(raw, dest, first, last)
        dest.replace(out)
    return {
        "ok": True,
        "audio": str(out),
        "from": start,
        "to": end,
        "seconds": (last - first) / FPS,
    }
