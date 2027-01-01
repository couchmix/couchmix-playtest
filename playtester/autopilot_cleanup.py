"""Graceful Linux cleanup for detached playtester sessions after a slice."""

from __future__ import annotations

import os
import select
import signal
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from . import live, state
from .game import ROOT

_PROC = Path("/proc")


def _candidates(campaign):
    """Only inspect commands writing this campaign's live daemon logs."""
    # Reproduction replays use the same detached live server as ordinary play.
    roots = (campaign / "sessions", campaign / "reproductions")
    for proc in _PROC.iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            log = (proc / "fd/1").readlink()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        folder = log.parent
        if log.name != "daemon.log" or not any(root in folder.parents for root in roots):
            continue
        if folder.resolve() != folder:
            continue
        # A nested campaign owns its own sessions.
        if next((p for p in log.parents if (p / "campaign.json").is_file()), None) != campaign:
            continue
        yield proc, folder


def _owns(proc, folder):
    # Some tools inherit the same output. Match the exact Popen in live.start_session.
    config = folder / ".live-config.json"
    command = (proc / "cmdline").read_bytes().split(b"\0")
    if command[1:] != [b"-m", b"playtester.live", b"--serve", os.fsencode(config), b""]:
        return False
    # The MCP launcher uses the project's virtualenv even when the driver
    # itself was invoked with a different Python.
    exe, launcher = proc / "exe", ROOT / ".venv/bin/python"
    if (
        not (exe.samefile(sys.executable) or launcher.is_file() and exe.samefile(launcher))
        or (proc / "cwd").readlink() != ROOT
        or (proc / "fd/1").readlink() != folder / "daemon.log"
        or config.is_symlink()
        or not config.is_file()
        or config.stat().st_nlink != 1
    ):
        raise ValueError("Cannot confirm live daemon ownership")
    # live.json first appears after boot. Its PID and socket can also be stale.
    cfg = state.load(folder, ".live-config", {})
    if (
        not isinstance(cfg, dict)
        or cfg.get("directory") != str(folder)
        or cfg.get("socket") != str(live._socket_path(folder))
    ):
        raise ValueError("Unexpected live daemon configuration")
    return True


def stop_sessions(campaign: Path) -> list[str]:
    """Stop only this campaign's daemons, including interrupted launches. Run after runner exit."""
    campaign = campaign.absolute()
    if (
        campaign.resolve() != campaign
        or (campaign / "sessions").is_symlink()
        or (campaign / "reproductions").is_symlink()
        or (campaign / "campaign.json").is_symlink()
        or not (campaign / "campaign.json").is_file()
    ):
        raise ValueError("Expected an unlinked campaign")
    pending, errors = {}, []
    with ExitStack() as handles:
        for proc, folder in _candidates(campaign):
            name = folder.relative_to(campaign).as_posix().removeprefix("sessions/")
            try:
                # Pin before checking identity. Never signal a recycled PID, a whole
                # process group, or a socket or PID read from campaign metadata.
                fd = os.pidfd_open(int(proc.name))
                handles.callback(os.close, fd)
                if not _owns(proc, folder):
                    continue
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                pending[fd] = name
            except (ProcessLookupError, FileNotFoundError):
                continue
            except (OSError, ValueError) as exc:
                errors.append(f"{name} ({exc})")
        # The daemon unwinds launch() and can spend time encoding a long film.
        deadline = time.monotonic() + 180
        for fd, name in pending.items():
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            if not poller.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                errors.append(f"{name} (still running)")
    if errors:
        raise RuntimeError("Could not stop live sessions: " + ", ".join(errors))
    return sorted(pending.values())
