"""Exclude pauses from engine time. The supervisor, display and drivers use real time."""

from __future__ import annotations

import ctypes
import mmap
import os
import struct
import time
from pathlib import Path

# This is the ABI shared with clock_shim.h. The host is the only writer.
_MAGIC = 0x5054434C4F434B31
_EPOCH = 16
_CLOCKS = (time.CLOCK_MONOTONIC, time.CLOCK_MONOTONIC_RAW, time.CLOCK_BOOTTIME)


def enabled(disabled: bool = False) -> bool:
    return not disabled and os.environ.get("PLAYTEST_VIRTUAL_CLOCK") != "0"


def replay_note(original: dict, replay: dict) -> str | None:
    def mode(trace):
        return ((trace.get("runtime") or {}).get("virtual_clock") or {}).get("enabled", False)

    if mode(original) != mode(replay):
        return (
            "Pause timing differs. "
            + ("Only the original" if mode(original) else "Only the replay")
            + " subtracts pauses from engine clocks. Compare outcomes before attributing drift."
        )
    return None


def wait_stopped(pids: list[int], timeout: float = 0.025) -> bool:
    """Bound the pause handshake even when a driver blocks in a kernel call."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(_stopped(pid, deadline) for pid in pids):
            return True
        time.sleep(0.0002)
    return False


def _stopped(pid: int, deadline: float) -> bool:
    root = f"/proc/{pid}/task"
    try:
        threads = os.listdir(root)
    except FileNotFoundError:
        return True
    for tid in threads:
        if time.monotonic() >= deadline:
            return False
        try:
            with open(f"{root}/{tid}/stat", "rb") as status:
                # The thread name is parenthesized and may itself contain ')'.
                state = status.read().rsplit(b") ", 1)[-1][:1]
        except (FileNotFoundError, ProcessLookupError):
            continue
        if state not in (b"T", b"t", b"Z", b"X"):
            return False
    return True


def _sample():
    return tuple(time.clock_gettime_ns(clock) for clock in _CLOCKS)


class VirtualClock:
    """Publish a coherent offset for each clock before continuing the process tree."""

    def __init__(self, path: Path):
        # Pair aligned atomic stores with the preload's atomic loads. Even
        # epochs are stable, including for a thread stopped mid-read.
        store = getattr(ctypes.CDLL("libatomic.so.1"), "__atomic_store_8")
        store.argtypes = (ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int)
        store.restype = None
        self._store = store
        with path.open("x+b") as file:
            file.truncate(4096)
            self.page = mmap.mmap(file.fileno(), 4096)
        struct.pack_into("=QIIQqqq", self.page, 0, _MAGIC, 1, 0, 0, 0, 0, 0)
        self._addr = ctypes.addressof(ctypes.c_char.from_buffer(self.page))
        self.epoch = 0
        self.offsets = (0, 0, 0)
        self.paused = None

    def freeze(self):
        if self.page.closed:
            raise ValueError("Virtual clock is closed")
        if self.paused is None:
            self.paused = _sample()

    def resume(self):
        if self.paused is None:
            return
        now = _sample()
        offsets = tuple(
            offset + max(0, end - start)
            for offset, start, end in zip(self.offsets, self.paused, now, strict=True)
        )
        # Sequential consistency for both edges of the write (GCC __ATOMIC_SEQ_CST).
        self._store(self._addr + _EPOCH, self.epoch + 1, 5)
        for i, offset in enumerate(offsets, 1):
            self._store(self._addr + _EPOCH + 8 * i, offset, 5)
        self.epoch += 2
        self._store(self._addr + _EPOCH, self.epoch, 5)
        self.offsets = offsets
        self.paused = None

    def close(self):
        self.paused = None
        self.page.close()
