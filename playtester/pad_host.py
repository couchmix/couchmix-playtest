"""Run Couchmix's real input service backed by a private evdev stream socket.

Only this helper imports couchmix_input. Couchmix creates the P1 virtual pad,
defines its evdev capabilities, and translates dev_input commands into Linux
evdev SYN_REPORT packets as usual. Replacing virtualpad.UInput at the kernel
boundary keeps the host desktop and physical controllers isolated while letting
any engine inside Couchmix's jail read /dev/input/event0 through pad_shim.so.
"""

from __future__ import annotations

import array
import contextlib
import fcntl
import json
import select
import socket
import struct
import sys
import termios
import time
from pathlib import Path
from types import SimpleNamespace

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_CNT = 64
# Matches console/input/virtualpad.py DEV_KEYS and DEV_AXES.
KEY_NAMES = {
    0x130: "a",
    0x131: "b",
    0x133: "x",
    0x134: "y",
    0x13A: "back",
    0x13B: "start",
    0x13D: "ls",
    0x13E: "rs",
    0x136: "lb",
    0x137: "rb",
}
HAT_X, HAT_Y = 16, 17
AXIS_INDEX = {0: 0, 1: 1, 3: 2, 4: 3, 2: 4, 5: 5}  # ABS_X,Y,RX,RY,Z,RZ -> LX,LY,RX,RY,LT,RT


def _free_minor() -> int:
    """Pick an evdev minor not present on the host so libudev never misidentifies it."""
    for minor in range(255, 191, -1):
        if not Path(f"/sys/dev/char/13:{minor}").exists():
            return minor
    return 255


class SocketEvdev:
    """Broadcasts couchmix-input's evdev SYN_REPORT packets to jailed game clients."""

    fd = None  # No host UI_GET_SYSNAME or mknod.

    def __init__(self, work: Path):
        self.work = work
        self.meta_path = work / "pad.meta"
        self.sock_path = work / "evdev.sock"
        self.ctl_path = work / "evdev_ctl.sock"
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.sock_path))
        self.server.listen(32)
        self.server.setblocking(False)
        self.ctl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.ctl.bind(str(self.ctl_path))
        self.ctl.listen(8)
        self.ctl.setblocking(False)
        self.clients: list[socket.socket] = []
        self.total_opens = 0
        self.reports_sent = 0
        self.packet = bytearray()
        self.keys_down: set[int] = set()
        self.hat = [0, 0]
        self.axes = [0] * 6
        self.ready = False

    def create(self, caps, name, vendor, product, version, bustype, phys, **_):
        if self.ready:
            raise RuntimeError("Only one local controller is supported")
        axes = dict(caps[3])
        minor = _free_minor()
        blob = (
            struct.pack("<I4H", minor, bustype, vendor, product, version)
            + name.encode().ljust(128, b"\0")[:128]
            + phys.encode().ljust(128, b"\0")[:128]
            + sum(1 << k for k in [0, *caps]).to_bytes(8, "little")
            + sum(1 << k for k in caps[1]).to_bytes(96, "little")
            + sum(1 << k for k in axes).to_bytes(8, "little")
            + b"".join(
                struct.pack("6i", *axes.get(code, (0, 0, 0, 0, 0, 0))) for code in range(ABS_CNT)
            )
        )
        self.meta_path.write_bytes(blob)
        self.ready = True
        return self

    def write(self, kind, code, value):
        if kind == EV_KEY:
            if value:
                self.keys_down.add(code)
            else:
                self.keys_down.discard(code)
        elif kind == EV_ABS:
            if code == HAT_X:
                self.hat[0] = value
            elif code == HAT_Y:
                self.hat[1] = value
            elif code in AXIS_INDEX:
                self.axes[AXIS_INDEX[code]] = value
        sec, usec = divmod(time.monotonic_ns() // 1000, 1_000_000)
        self.packet.extend(struct.pack("@llHHi", sec, usec, kind, code, value))
        if kind == EV_SYN and code == 0:
            data = bytes(self.packet)
            self.packet.clear()
            self.reports_sent += 1
            self._broadcast(data)

    def _broadcast(self, data: bytes):
        alive = []
        for client in self.clients:
            try:
                client.sendall(data)
                alive.append(client)
            except OSError:
                client.close()
        self.clients = alive

    def _buttons(self) -> list[str]:
        pressed = [KEY_NAMES[k] for k in self.keys_down if k in KEY_NAMES]
        if self.hat[0] < 0:
            pressed.append("left")
        elif self.hat[0] > 0:
            pressed.append("right")
        if self.hat[1] < 0:
            pressed.append("up")
        elif self.hat[1] > 0:
            pressed.append("down")
        return sorted(pressed)

    def _unread_bytes(self) -> int:
        total = 0
        alive = []
        for client in self.clients:
            try:
                buf = array.array("i", [0])
                fcntl.ioctl(client.fileno(), termios.TIOCOUTQ, buf)
                total += max(0, buf[0])
                alive.append(client)
            except OSError:
                client.close()
        self.clients = alive
        return total

    def snapshot(self) -> dict:
        return {
            "buttons": self._buttons(),
            "axes": [v / (32768 if v < 0 else 32767) for v in self.axes],
            "raw_axes": list(self.axes),
            "clients": len(self.clients),
            "total_opens": self.total_opens,
            "reports_sent": self.reports_sent,
            "unread_bytes": self._unread_bytes(),
        }

    def poll_sockets(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except BlockingIOError:
                break
            conn.setblocking(True)
            self.clients.append(conn)
            self.total_opens += 1
        while True:
            try:
                req, _ = self.ctl.accept()
            except BlockingIOError:
                break
            with req:
                req.settimeout(1.0)
                try:
                    req.recv(64)
                    req.sendall(json.dumps(self.snapshot()).encode() + b"\n")
                except OSError:
                    pass

    def close(self):
        pass

    def destroy(self):
        for client in self.clients:
            with contextlib.suppress(OSError):
                client.close()
        self.clients.clear()
        for sock in (self.server, self.ctl):
            with contextlib.suppress(OSError):
                sock.close()


def run(console: Path, work: Path):
    sys.path.insert(0, str(console / "input"))
    import couchmix_input as proxy

    args = SimpleNamespace(
        listen=str(work / "input.sock"),
        socket=str(work / "no-supervisor.sock"),
        pads_dir=str(work / "pads"),
        results=str(work),
    )
    pad = SocketEvdev(work)
    proxy.virtualpad.UInput = pad.create
    proxy.virtualpad.AbsInfo = lambda *values: values
    service = proxy.Service(args)
    announced = False
    try:
        service.listen()
        service.handle_sup({"event": "state", "state": "idle"})
        print("LISTENING", flush=True)
        # A closed parent pipe stops this private service even on a failed trial.
        while not select.select([sys.stdin], [], [], 0)[0]:
            service.step(max_wait=0.01)
            if service.state == "idle" and service.pads:
                service.handle_sup({"event": "state", "state": "running"})
                if service.game_slot("dev-pad-1") != 0 or 0 not in service.virtual:
                    raise RuntimeError("Couchmix could not assign the P1 clone")
                if not announced and pad.ready:
                    print("READY", flush=True)
                    announced = True
            pad.poll_sockets()
    finally:
        service.close()
        pad.destroy()


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
