"""Client for a private couchmix-input service. Never use a console's socket."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .controls import AXIS_CHECK, State
from .game import ROOT

RUNTIME = ROOT / ".venv/controller"
CONSOLE = (
    Path(os.getenv("COUCHMIX_ROOT", ROOT.parent / "couchmix")).expanduser().resolve() / "console"
)
PAD_HOST = Path(__file__).with_name("pad_host.py")
SHIM_SRC = Path(__file__).with_name("pad_shim.c")
CLOCK_SRC = SHIM_SRC.with_name("clock_shim.h")
SHIM_BIN = RUNTIME / "libpad_shim.so"
SHIM_HASH = RUNTIME / "libpad_shim.sha256"


def awaiting_read(pads: dict) -> bool:
    """One reader per pad suffices even if an engine also keeps a probe open."""
    return any(p["broadcast_clients"] and not p["drained_clients"] for p in pads.values())


def ensure_pad_shim() -> Path:
    """Compile the zero-dependency evdev preload shim on demand."""
    digest = hashlib.sha256(SHIM_SRC.read_bytes() + CLOCK_SRC.read_bytes()).hexdigest()
    if SHIM_BIN.is_file() and SHIM_HASH.is_file() and SHIM_HASH.read_text().strip() == digest:
        return SHIM_BIN
    cc = shutil.which(os.getenv("CC", "cc"))
    if not cc:
        raise RuntimeError("A C compiler (cc) is required to build the Couchmix pad shim")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    tmp = SHIM_BIN.with_suffix(f".so.{os.getpid()}.tmp")
    try:
        subprocess.run(
            [
                cc,
                "-O2",
                "-shared",
                "-fPIC",
                "-Wall",
                "-Wextra",
                "-Wl,-z,now",  # Bind clock-path symbols before signal handlers can run.
                str(SHIM_SRC),
                "-o",
                str(tmp),
                "-ldl",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        os.replace(tmp, SHIM_BIN)
        SHIM_HASH.write_text(digest + "\n")
    except subprocess.CalledProcessError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Failed to compile pad_shim.c: {exc.stderr}") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return SHIM_BIN


def fingerprint(kind: str = "native", web_runtime: Path | None = None) -> dict[str, str]:
    """Hash the exact Couchmix console components driving this trial."""
    files = [
        CONSOLE / "input/couchmix_input.py",
        CONSOLE / "input/virtualpad.py",
        CONSOLE / "runner/jail.py",
        CONSOLE / "runner/manifest.py",
        CONSOLE / "runner/wayland.py",
        CONSOLE / "runner/couchmix-wlproxy",
        SHIM_SRC,
        CLOCK_SRC,
        PAD_HOST,
    ]
    if not all(p.is_file() for p in files):
        raise RuntimeError("Set COUCHMIX_ROOT to a built Couchmix checkout with console runtime")
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    if kind == "web":
        marker = web_runtime / ".sha256" if web_runtime else None
        if marker and marker.is_file():
            hashes["web-runtime"] = marker.read_text().strip()
        elif (CONSOLE / "runner/web_runtime_pins.py").is_file():
            hashes["web_runtime_pins.py"] = hashlib.sha256(
                (CONSOLE / "runner/web_runtime_pins.py").read_bytes()
            ).hexdigest()
    return hashes


def _line(proc, log: Path, deadline: float) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
        raise TimeoutError(f"Timed out waiting for couchmix-input. See {log}")
    line = proc.stdout.readline(4096)
    if not line or not line.endswith(b"\n"):
        raise RuntimeError(f"Controller process stopped or sent an invalid reply. See {log}")
    return line.decode().strip()


def _stop(proc):
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    finally:
        if proc.stdout:
            proc.stdout.close()


class Proxy:
    """Private Couchmix controllers using couchmix-input's dev_input socket."""

    def __init__(self, directory: Path, work: Path, *, pad_count: int = 1, no_rumble: bool = False):
        if type(pad_count) is not int or not 1 <= pad_count <= 4:
            raise ValueError("Expected 1 to 4 pads")
        self.pad_count = pad_count
        self.disconnected_pads: set[int] = set()
        self.no_rumble = no_rumble
        self.rumble_control_errors = 0
        self.pads = range(1, pad_count + 1)
        self.pads_opened = {str(pad): False for pad in self.pads}
        self.pads_live = self.pads_opened.copy()
        self.stalled_drops = {str(pad): 0 for pad in self.pads}
        self.stack = contextlib.ExitStack()
        self.log = directory / "controller.log"
        self.work = work
        self.sock: socket.socket | None = None
        self.incoming = None
        self.axis_check: dict[str, list[dict]] = {str(pad): [] for pad in self.pads}
        self.shim_path: Path | None = None
        self.ipc = work / "pads-ipc"
        self.ctl_sock = self.ipc / "evdev_ctl.sock"

    def _start(self, args):
        log = self.stack.enter_context(self.log.open("ab"))
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.work),
            "PLAYTEST_PAD_RUMBLE": "0" if self.no_rumble else "1",
        }
        proc = subprocess.Popen(
            args,
            cwd=self.work,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            bufsize=0,
        )
        self.stack.callback(_stop, proc)
        return proc

    def _request(self, op: str, pad: int, **fields):
        message = {"cmd": "dev_input", "op": op, "pad": pad, **fields}
        self.sock.sendall(json.dumps(message).encode() + b"\n")
        deadline = time.monotonic() + 5
        # The service also publishes asynchronous slot / battery events.
        while time.monotonic() < deadline:
            line = self.incoming.readline(16384)
            if not line:
                raise RuntimeError(f"Controller service disconnected. See {self.log}")
            reply = json.loads(line)
            if reply.get("reply_to") == "dev_input":
                if not reply.get("ok"):
                    raise RuntimeError(f"Couchmix rejected P{pad} {op}: {reply.get('error')}")
                return reply
        raise TimeoutError("No reply from couchmix-input")

    def _disconnect(self, pad: int):
        for op in ("release", "disconnect"):
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                self._request(op, pad)

    def _check_pad(self, pad: int):
        if type(pad) is not int or pad not in self.pads:
            raise ValueError(f"Expected a pad number in 1..{self.pad_count}")

    def disconnect(self, pad: int):
        self._check_pad(pad)
        if pad in self.disconnected_pads:
            raise ValueError(f"P{pad} is already disconnected")
        # Couchmix zeroes the virtual pad and retains the same evdev device.
        self._request("disconnect", pad)
        self.disconnected_pads.add(pad)
        self.rumble_control(f"M{pad}\n".encode())

    def reconnect(self, pad: int):
        self._check_pad(pad)
        if pad not in self.disconnected_pads:
            raise ValueError(f"P{pad} is already connected")
        neutral = State.from_controls(())
        try:
            self._request("connect", pad)
            self._request("state", pad, buttons=neutral.buttons, axes=neutral.axes)
        except (OSError, RuntimeError, ValueError):
            self._disconnect(pad)
            raise
        self.disconnected_pads.remove(pad)
        self.rumble_control(f"C{pad}\n".encode())

    def release_all(self):
        for pad in self.pads:
            if pad not in self.disconnected_pads:
                self._request("release", pad)

    def start(self, kind: str = "native"):
        fingerprint(kind)
        self.shim_path = ensure_pad_shim()
        self.ipc.mkdir(exist_ok=True)
        for slot in range(self.pad_count):
            (self.work / f"event{slot}").write_bytes(b"")
        helper = self._start(
            [
                sys.executable,
                "-B",
                "-I",
                str(PAD_HOST),
                str(CONSOLE),
                str(self.work),
                str(self.pad_count),
            ]
        )
        if _line(helper, self.log, time.monotonic() + 10) != "LISTENING":
            raise RuntimeError(f"Could not start couchmix-input. See {self.log}")
        self.sock = self.stack.enter_context(socket.socket(socket.AF_UNIX))
        self.sock.settimeout(5)
        self.sock.connect(str(self.work / "input.sock"))
        self.incoming = self.stack.enter_context(self.sock.makefile("rb"))
        for pad in self.pads:
            self._request("connect", pad)
            self.stack.callback(self._disconnect, pad)
        if _line(helper, self.log, time.monotonic() + 10) != "READY":
            raise RuntimeError(f"Couchmix could not prepare evdev devices. See {self.log}")

    def _control(self, command: bytes) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2.0)
            conn.connect(str(self.ctl_sock))
            conn.sendall(command)
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
        response = json.loads(data)
        if not isinstance(response, dict):
            raise TypeError("Malformed evdev control response")
        return response

    def rumble_control(self, command: bytes):
        """Unavailable telemetry must never strand a stopped game on shutdown."""
        if self.no_rumble:
            return
        try:
            if self._control(command).get("ok") is True:
                return
        except (OSError, TypeError, ValueError):
            pass
        self.rumble_control_errors += 1

    def rumble_summary(self) -> dict:
        try:
            report = self._control(b"R\n")
            if isinstance(report.get("rumble"), dict) and isinstance(
                report.get("rumble_events"), list
            ):
                if self.rumble_control_errors:
                    report["rumble"]["control_errors"] = self.rumble_control_errors
                return report
        except (OSError, TypeError, ValueError):
            pass
        return {
            "rumble": {"enabled": not self.no_rumble, "available": False},
            "rumble_events": [],
        }

    def evdev_state(self) -> dict:
        observed = self._control(b"S\n")
        for key, slot in observed.items():
            self.pads_opened[key] = slot["total_opens"] > 0
            self.stalled_drops[key] = slot["stalled_drops"]
            self.pads_live[key] = slot["drained_clients"] > 0
        return observed

    def wait_for_client(self, timeout: float = 2.0) -> bool:
        """Allow discovery of all pads, retaining the historical P1 opened flag."""
        deadline = time.monotonic() + timeout
        while True:
            self.evdev_state()
            if all(self.pads_opened.values()) or time.monotonic() >= deadline:
                return self.pads_opened["1"]
            time.sleep(0.05)

    def send(self, names: tuple[str, ...] | dict[int, tuple[str, ...]]) -> dict[int, State]:
        controls = names if isinstance(names, dict) else {1: names}
        if any(type(pad) is not int or pad not in self.pads for pad in controls):
            raise ValueError(f"Expected a pad number in 1..{self.pad_count}")
        # Validate the whole segment before changing any pad. Omission releases a hold.
        states = {pad: State.from_controls(controls.get(pad, ())) for pad in self.pads}
        for pad, state in states.items():
            # Even a neutral dev_input state implicitly reconnects a missing pad.
            if pad in self.disconnected_pads:
                states[pad] = State.from_controls(())
                continue
            self._request("state", pad, buttons=state.buttons, axes=state.axes)
        return states

    def verify(self, states: dict[int, State], frames: int) -> dict:
        """Check all pads together, allowing a short grace period for the final read."""
        deadline = time.monotonic() + 1.0
        drain_deadline = time.monotonic() + 0.05
        while True:
            observed = self.evdev_state()
            matched = all(
                state.matches(observed[str(pad)]["buttons"], observed[str(pad)]["axes"])
                for pad, state in states.items()
            )
            if matched and (not awaiting_read(observed) or time.monotonic() >= drain_deadline):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.005)
        reports = {}
        for pad, state in states.items():
            key = str(pad)
            slot = observed[key]
            reports[key] = {
                **state.check(slot, None, frames, pad=pad),
                "evdev_clients": slot["broadcast_clients"],
                "drained_clients": slot["drained_clients"],
                "unread_bytes": slot["unread_bytes"],
                "delivered": self.pads_live[key],
                "stalled_drops": slot["stalled_drops"],
            }
        return {"frames": frames, "pads": reports}

    def check_axes(self):
        """Exercise all pads together so discovery-only probes cannot imply liveness."""
        self.axis_check = {str(pad): [] for pad in self.pads}
        for names in AXIS_CHECK:
            states = self.send(dict.fromkeys(self.pads, names))
            time.sleep(0.04)
            for key, report in self.verify(states, 0)["pads"].items():
                self.axis_check[key].append(report)

    def close(self):
        self.stack.close()
