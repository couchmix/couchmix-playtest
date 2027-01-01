"""Run Couchmix's real input service backed by private evdev stream sockets.

Only this helper imports couchmix_input. Couchmix creates the virtual pads,
defines their evdev capabilities, and translates dev_input commands into Linux
evdev SYN_REPORT packets as usual. Replacing virtualpad.UInput at the kernel
boundary keeps the host desktop and physical controllers isolated while letting
any engine inside Couchmix's jail read /dev/input/eventN through pad_shim.so.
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


def _free_minors(count: int) -> list[int]:
    """Give each pad a distinct minor unknown to the host's libudev."""
    available = []
    for minor in range(255, 191, -1):
        if not Path(f"/sys/dev/char/13:{minor}").exists():
            available.append(minor)
            if len(available) == count:
                return available
    raise RuntimeError(f"Not enough free evdev minors for {count} pads")


def _listen(path: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(32)
    server.setblocking(False)
    return server


class SocketEvdev:
    """Broadcasts couchmix-input's evdev SYN_REPORT packets to jailed game clients."""

    fd = None  # No host UI_GET_SYSNAME or mknod.

    def __init__(self, ipc: Path, slot: int, minor: int):
        self.minor = minor
        self.meta_path = ipc / f"pad{slot}.meta"
        self.server = _listen(ipc / f"evdev{slot}.sock")
        # True only after this reader received a broadcast. A late open cannot
        # confirm receipt of input sent before it connected.
        self.clients: dict[socket.socket, bool] = {}
        self.total_opens = 0
        self.reports_sent = 0
        self.stalled_drops = 0
        self.packet = bytearray()
        self.keys_down: set[int] = set()
        self.hat = [0, 0]
        self.axes = [0] * 6
        self.ready = False

    def create(self, caps, name, vendor, product, version, bustype, phys, **_):
        if self.ready:
            raise RuntimeError(f"Duplicate controller {phys}")
        axes = dict(caps[3])
        blob = (
            struct.pack("<I4H", self.minor, bustype, vendor, product, version)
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
        self.accept_clients()
        for client in list(self.clients):
            try:
                client.sendall(data)
                self.clients[client] = True
                continue
            except (BrokenPipeError, ConnectionResetError):
                # SDL routinely opens a probe, reads the device identity, then closes.
                pass
            except OSError:
                self.stalled_drops += 1
            del self.clients[client]
            client.close()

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

    def _reader_queues(self) -> tuple[int, int]:
        """Count readers that drained a broadcast and track total queued data separately."""
        total = drained = 0
        # Unchanged holds do not emit a new packet. TIOCOUTQ can return zero
        # after the reader has closed, so also check for hangups between writes.
        poller = select.poll()
        for client in self.clients:
            poller.register(client, 0)
        closed = {fd for fd, _ in poller.poll(0)}
        for client in list(self.clients):
            if client.fileno() not in closed:
                try:
                    buf = array.array("i", [0])
                    fcntl.ioctl(client.fileno(), termios.TIOCOUTQ, buf)
                    total += max(0, buf[0])
                    if self.clients[client] and buf[0] == 0:
                        drained += 1
                    continue
                except OSError:
                    pass
            del self.clients[client]
            client.close()
        return drained, total

    def snapshot(self) -> dict:
        drained, unread_bytes = self._reader_queues()
        return {
            "buttons": self._buttons(),
            "axes": [v / (32768 if v < 0 else 32767) for v in self.axes],
            "raw_axes": list(self.axes),
            "unread_bytes": unread_bytes,
            "clients": len(self.clients),
            "broadcast_clients": sum(self.clients.values()),
            "drained_clients": drained,
            "stalled_drops": self.stalled_drops,
            "total_opens": self.total_opens,
            "reports_sent": self.reports_sent,
        }

    def accept_clients(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except BlockingIOError:
                break
            conn.setblocking(False)
            self.clients[conn] = False
            self.total_opens += 1

    def close(self):
        # The manager owns the sockets for the lifetime of the service.
        pass

    def destroy(self):
        for client in self.clients:
            client.close()
        self.clients.clear()
        self.server.close()


class SocketPadManager:
    """Route UInput construction by physical identity, independent of creation order."""

    def __init__(self, work: Path, pad_count: int):
        if type(pad_count) is not int or not 1 <= pad_count <= 4:
            raise ValueError("Expected 1 to 4 pads")
        ipc = work / "pads-ipc"
        ipc.mkdir(exist_ok=True)
        self.slots = [
            SocketEvdev(ipc, slot, minor) for slot, minor in enumerate(_free_minors(pad_count))
        ]
        self.by_phys = {f"couchmix/pad{k}": pad for k, pad in enumerate(self.slots)}
        self.ctl = _listen(ipc / "evdev_ctl.sock")

    def create(self, *args, phys, **kwargs):
        if phys not in self.by_phys:
            raise RuntimeError(f"Unexpected virtual controller {phys}")
        return self.by_phys[phys].create(*args, phys=phys, **kwargs)

    def snapshot(self) -> dict:
        return {str(n): pad.snapshot() for n, pad in enumerate(self.slots, 1)}

    def poll_sockets(self):
        for pad in self.slots:
            pad.accept_clients()
        while True:
            try:
                req, _ = self.ctl.accept()
            except BlockingIOError:
                break
            with req:
                req.settimeout(1.0)
                with contextlib.suppress(OSError):
                    req.recv(64)
                    req.sendall(json.dumps(self.snapshot()).encode() + b"\n")

    def destroy(self):
        for pad in self.slots:
            pad.destroy()
        self.ctl.close()


def run(console: Path, work: Path, pad_count: int = 1):
    sys.path.insert(0, str(console / "input"))
    import couchmix_input as proxy

    args = SimpleNamespace(
        listen=str(work / "input.sock"),
        socket=str(work / "no-supervisor.sock"),
        pads_dir=str(work / "pads"),
        results=str(work),
    )
    manager = SocketPadManager(work, pad_count)
    proxy.virtualpad.UInput = manager.create
    proxy.virtualpad.AbsInfo = lambda *values: values
    service = proxy.Service(args)
    keys = [f"dev-pad-{k + 1}" for k in range(pad_count)]
    try:
        service.listen()
        service.handle_sup({"event": "state", "state": "idle"})
        print("LISTENING", flush=True)
        # A closed parent pipe stops this private service even on a failed trial.
        while not select.select([sys.stdin], [], [], 0)[0]:
            service.step(max_wait=0.01)
            # Entering running freezes the roster. Wait for every requested pad.
            if service.state == "idle" and all(service.pad_of(key) for key in keys):
                service.handle_sup({"event": "state", "state": "running"})
                for k, key in enumerate(keys):
                    if (
                        service.game_slot(key) != k
                        or k not in service.virtual
                        or not manager.slots[k].ready
                    ):
                        raise RuntimeError(f"Couchmix could not assign the P{k + 1} clone")
                print("READY", flush=True)
            manager.poll_sockets()
    finally:
        service.close()
        manager.destroy()


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 1)
