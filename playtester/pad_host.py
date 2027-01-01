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
import mmap
import os
import select
import socket
import struct
import sys
import termios
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
EV_FF, FF_RUMBLE, FF_GAIN = 0x15, 0x50, 0x60
_FF = struct.Struct("<IIQ6Hi")
_MAGIC = b"PFF1"
_COUNTER, _UPLOAD, _PLAY, _ERASE, _GAIN = range(5)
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


class Rumble:
    """One pair of virtual motors, with the game's pauses removed from elapsed time."""

    def __init__(self, slot, *, enabled=None):
        self.pad = slot + 1
        self.enabled = os.environ.get("PLAYTEST_PAD_RUMBLE") != "0" if enabled is None else enabled
        self.stats = dict.fromkeys(
            (
                "uploads",
                "plays",
                "stops",
                "zero_uploads",
                "max_strong",
                "max_weak",
                "dropped_telemetry",
            ),
            0,
        )
        self.events = deque(maxlen=64)
        self.counters = []
        self.origin = time.monotonic_ns()
        self.frozen = None
        self.last = self.total = self.longest = 0
        self.active = self.owner = self.started = self.until = None
        self.muted = self.disconnected = False
        self.gain = 65535

    def add_counter(self, fd):
        # Mapped size-sealed counters still report drops if a game exits with a
        # full socket. Accept no arbitrary files, resizable mappings or unbounded fds.
        try:
            seals = fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL
            if (
                len(self.counters) < 64
                and os.fstat(fd).st_size == 8
                and fcntl.fcntl(fd, fcntl.F_GET_SEALS) & seals == seals
            ):
                self.counters.append(mmap.mmap(fd, 8, access=mmap.ACCESS_READ))
        except (OSError, ValueError):
            pass
        finally:
            os.close(fd)

    def _event(self, at, op, **fields):
        self.events.append({"pad": self.pad, "at_ms": round(at / 1e6, 3), "op": op, **fields})

    def _stop(self, at, reason):
        if self.active is not None:
            duration = at - self.started
            self.total += duration
            self.longest = max(self.longest, duration)
            self.stats["stops"] += 1
            self._event(at, "stop", id=self.active, reason=reason)
            self.active = self.owner = self.started = self.until = None

    def _advance(self, now):
        raw = now if self.frozen is None else self.frozen
        self.last = max(self.last, raw - self.origin)
        if self.until is not None and self.until <= self.last:
            self._stop(self.until, "expired")
        return self.last

    def control(self, command, now):
        at = self._advance(now)
        if command == b"F" and self.frozen is None:
            self.frozen = now
        elif command == b"U":
            if self.frozen is not None:
                self.origin += now - self.frozen
                self.frozen = None
            self.muted = False
        elif command == b"M":
            self._stop(at, "suspend")
            self.muted = True
        elif command == f"M{self.pad}".encode():
            self._stop(at, "disconnect")
            self.disconnected = True
        elif command == f"C{self.pad}".encode():
            self.disconnected = False

    def closed(self, client):
        # Each independent evdev open has one socket. The kernel only reports
        # EOF once all dup aliases have closed, including on process exit.
        if self.owner is client:
            self._stop(self._advance(time.monotonic_ns()), "close")

    def observe(self, frame, client=None):
        _, drops, timestamp, op, effect, strong, weak, length, _, value = frame
        if op == _COUNTER or not self.enabled:
            return
        self.stats["dropped_telemetry"] += drops
        at = self._advance(min(timestamp, time.monotonic_ns()))
        owns_active = self.owner is client and self.active == effect
        if op == _UPLOAD:
            self.stats["uploads"] += 1
            self._event(at, "upload", id=effect, strong=strong, weak=weak, length_ms=length)
            if not (strong or weak):
                self.stats["zero_uploads"] += 1
                if owns_active:
                    self._stop(at, "zero_upload")
        elif op == _PLAY:
            if not value:
                if owns_active:
                    self._stop(at, "explicit")
                return
            self.stats["plays"] += 1
            self.stats["max_strong"] = max(self.stats["max_strong"], strong)
            self.stats["max_weak"] = max(self.stats["max_weak"], weak)
            running = bool(self.gain and (strong or weak) and not (self.disconnected or self.muted))
            self._event(
                at, "play", id=effect, strong=strong, weak=weak, length_ms=length, active=running
            )
            if not running:
                if owns_active:
                    self._stop(at, "silent")
                return
            if self.active is None:
                self.started = at
            self.active, self.owner = effect, client
            # The console treats a zero length as play-until-stopped.
            self.until = at + length * 1_000_000 if length else None
        elif op == _ERASE and owns_active:
            self._stop(at, "erase")
        elif op == _GAIN:
            self.gain = value
            self._event(at, "gain", value=value)
            if not value:
                self._stop(at, "gain")

    def summary(self, now):
        at = self._advance(now)
        duration = at - self.started if self.started is not None else 0
        return {
            **self.stats,
            "dropped_telemetry": self.stats["dropped_telemetry"]
            + sum(struct.unpack_from("<Q", view)[0] for view in self.counters),
            "active_ms_total": round((self.total + duration) / 1e6, 3),
            "longest_continuous_ms": max(self.longest, duration) // 1000 / 1000,
            "active": self.active is not None,
        }


class SocketEvdev:
    """Broadcasts couchmix-input's evdev SYN_REPORT packets to jailed game clients."""

    fd = None  # No host UI_GET_SYSNAME or mknod.

    def __init__(self, ipc: Path, slot: int, minor: int):
        self.minor = minor
        self.rumble = Rumble(slot)
        self.pending = {}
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
        # DevPad has no physical motors, so explicitly offer the same rumble
        # slots as a real rumble-capable VirtualPad to the game in the jail.
        events = {0, *caps} - {EV_FF}
        effects = 0
        if self.rumble.enabled:
            events.add(EV_FF)
            effects = (1 << FF_RUMBLE) | (1 << FF_GAIN)
        blob = (
            struct.pack("<I4H", self.minor, bustype, vendor, product, version)
            + name.encode().ljust(128, b"\0")[:128]
            + phys.encode().ljust(128, b"\0")[:128]
            + sum(1 << k for k in events).to_bytes(8, "little")
            + sum(1 << k for k in caps[1]).to_bytes(96, "little")
            + sum(1 << k for k in axes).to_bytes(8, "little")
            + b"".join(
                struct.pack("6i", *axes.get(code, (0, 0, 0, 0, 0, 0))) for code in range(ABS_CNT)
            )
            + effects.to_bytes(16, "little")
            + struct.pack("<I", 16 if effects else 0)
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

    def _drain(self, client, *, final=False) -> bool:
        """Read bounded reverse traffic, returning true on EOF or a dead socket."""
        pending = self.pending[client]
        # Limit live input latency. Before closing or reporting, allow up to
        # 1 MiB (32,768 frames) even when a sender is flooding the socket.
        for _ in range(128 if final else 4):
            try:
                data, ancillary, _, _ = client.recvmsg(
                    8192, socket.CMSG_SPACE(4), socket.MSG_CMSG_CLOEXEC
                )
            except BlockingIOError:
                return False
            except OSError:
                return True
            for level, kind, raw in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    for (fd,) in struct.iter_unpack("i", raw):
                        self.rumble.add_counter(fd)
            if not data:
                return True
            pending.extend(data)
            cursor = 0
            while cursor + _FF.size <= len(pending):
                start = pending.find(_MAGIC, cursor)
                if start == -1:
                    cursor = len(pending) - len(_MAGIC) + 1
                    break
                if start + _FF.size > len(pending):
                    cursor = start
                    break
                self.rumble.observe(_FF.unpack_from(pending, start), client)
                cursor = start + _FF.size
            del pending[:cursor]
        return False

    def collect_feedback(self, *, final=False):
        self.accept_clients()
        for client in list(self.clients):
            if self._drain(client, final=final):
                self._remove(client, drained=True)

    def _remove(self, client, *, drained=False):
        if not drained:
            self._drain(client, final=True)
        self.rumble.closed(client)
        del self.pending[client]
        del self.clients[client]
        client.close()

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
            self._remove(client)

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
            self._remove(client)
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
            self.pending[conn] = bytearray()
            self.total_opens += 1

    def close(self):
        # The manager owns the sockets for the lifetime of the service.
        pass

    def destroy(self):
        for client in list(self.clients):
            self._remove(client)
        for view in self.rumble.counters:
            view.close()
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

    def feedback(self, command):
        # Control boundaries, especially freeze and the last pre-shutdown
        # summary, must include writes queued since the last service tick.
        for pad in self.slots:
            pad.collect_feedback(final=True)
        now = time.monotonic_ns()
        if command != b"R":
            for pad in self.slots:
                pad.rumble.control(command, now)
            return {"ok": True}
        pads = {str(pad.rumble.pad): pad.rumble.summary(now) for pad in self.slots}
        total = {"enabled": self.slots[0].rumble.enabled, "pads": pads}
        for key in (
            "uploads",
            "plays",
            "stops",
            "zero_uploads",
            "dropped_telemetry",
        ):
            total[key] = sum(row[key] for row in pads.values())
        total["active_ms_total"] = round(sum(row["active_ms_total"] for row in pads.values()), 3)
        for key in ("max_strong", "max_weak", "longest_continuous_ms"):
            total[key] = max(row[key] for row in pads.values())
        if total["longest_continuous_ms"] >= 5000:
            total["note"] = "long_continuous_rumble"
        events = [row for pad in self.slots for row in pad.rumble.events]
        return {"rumble": total, "rumble_events": sorted(events, key=lambda row: row["at_ms"])}

    def poll_sockets(self):
        for pad in self.slots:
            pad.collect_feedback()
        while True:
            try:
                req, _ = self.ctl.accept()
            except BlockingIOError:
                break
            with req:
                req.settimeout(1.0)
                with contextlib.suppress(OSError):
                    command = req.recv(64).strip()
                    result = self.snapshot() if command == b"S" else self.feedback(command)
                    req.sendall(json.dumps(result).encode() + b"\n")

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
