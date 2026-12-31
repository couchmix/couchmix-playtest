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
SHIM_SRC = Path(__file__).with_name("pad_shim.c")
SHIM_BIN = RUNTIME / "libpad_shim.so"
SHIM_HASH = RUNTIME / "libpad_shim.sha256"


def ensure_pad_shim() -> Path:
    """Compile the zero-dependency evdev preload shim on demand."""
    digest = hashlib.sha256(SHIM_SRC.read_bytes()).hexdigest()
    if SHIM_BIN.is_file() and SHIM_HASH.is_file() and SHIM_HASH.read_text().strip() == digest:
        return SHIM_BIN
    cc = shutil.which(os.getenv("CC", "cc"))
    if not cc:
        raise RuntimeError("A C compiler (cc) is required to build the Couchmix pad shim")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    tmp = SHIM_BIN.with_suffix(f".so.{os.getpid()}.tmp")
    try:
        subprocess.run(
            [cc, "-O2", "-shared", "-fPIC", "-Wall", "-Wextra", str(SHIM_SRC), "-o", str(tmp), "-ldl"],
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


class Proxy:
    """Private Couchmix P1 controller service using couchmix-input's dev_input socket."""

    def __init__(self, directory: Path, work: Path):
        self.stack = contextlib.ExitStack()
        self.log = directory / "controller.log"
        self.work = work
        self.sock: socket.socket | None = None
        self.incoming = None
        self.axis_check: list[dict] = []
        self.shim_path: Path | None = None
        self.meta_path = work / "pad.meta"
        self.evdev_sock = work / "evdev.sock"
        self.ctl_sock = work / "evdev_ctl.sock"
        self.placeholder = work / "event0"

    def _start(self, args):
        log = self.stack.enter_context(self.log.open("ab"))
        env = {"PATH": os.environ["PATH"], "HOME": str(self.work)}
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

    def _request(self, op: str, **fields):
        message = {"cmd": "dev_input", "op": op, "pad": 1, **fields}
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
                    raise RuntimeError(f"Couchmix rejected P1 {op}: {reply.get('error')}")
                return reply
        raise TimeoutError("No reply from couchmix-input")

    def _disconnect(self):
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            self._request("release")
            self._request("disconnect")

    def start(self, kind: str = "native"):
        fingerprint(kind)
        self.shim_path = ensure_pad_shim()
        self.placeholder.write_bytes(b"")
        helper = self._start(
            [
                sys.executable,
                "-B",
                "-I",
                str(Path(__file__).with_name("pad_host.py")),
                str(CONSOLE),
                str(self.work),
            ]
        )
        if _line(helper, self.log, time.monotonic() + 10) != "LISTENING":
            raise RuntimeError(f"Could not start couchmix-input. See {self.log}")
        self.sock = self.stack.enter_context(socket.socket(socket.AF_UNIX))
        self.sock.settimeout(5)
        self.sock.connect(str(self.work / "input.sock"))
        self.incoming = self.stack.enter_context(self.sock.makefile("rb"))
        self._request("connect")
        self.stack.callback(self._disconnect)
        if _line(helper, self.log, time.monotonic() + 10) != "READY":
            raise RuntimeError(f"Couchmix could not prepare P1 evdev device. See {self.log}")

    def evdev_state(self) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2.0)
            conn.connect(str(self.ctl_sock))
            conn.sendall(b"S\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)

    def wait_for_client(self, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.evdev_state()["total_opens"] > 0:
                return True
            time.sleep(0.05)
        return self.evdev_state()["total_opens"] > 0

    def send(self, names) -> State:
        state = State.from_controls(names)
        self._request("state", buttons=state.buttons, axes=state.axes)
        return state

    def verify(self, state: State, frames: int) -> dict:
        """Confirm couchmix-input emitted the exact requested evdev state."""
        deadline = time.monotonic() + 1.0
        observed = None
        while time.monotonic() < deadline:
            observed = self.evdev_state()
            if state.matches(observed["buttons"], observed["axes"]):
                break
            time.sleep(0.005)
        evidence = state.check(observed, None, frames)
        evidence["evdev_clients"] = observed["clients"]
        evidence["unread_bytes"] = observed["unread_bytes"]
        return evidence

    def check_axes(self):
        """Exercise all six axes by 2% and return to neutral before gameplay."""
        self.axis_check = []
        for names in AXIS_CHECK:
            state = self.send(names)
            time.sleep(0.04)
            self.axis_check.append(self.verify(state, 0))

    def close(self):
        self.stack.close()
