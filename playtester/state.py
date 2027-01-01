"""Shared campaign storage: one lock per campaign, and lookups into recorded sessions."""

from __future__ import annotations

import fcntl
import functools
import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .session import write_json

FORMAT = 2
_held = threading.local()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def locked(directory: Path, *, read_only: bool = False):
    """Hold the campaign for one whole read-change-write. Safe to nest within a thread."""
    directory = Path(directory).resolve()
    if not (directory / "campaign.json").is_file():
        raise ValueError(f"No campaign.json found in {directory}")
    depths = _held.__dict__.setdefault("depths", {})
    if depths.get(directory):
        depths[directory] += 1
        try:
            yield directory
        finally:
            depths[directory] -= 1
        return
    # Inspecting a pristine or archived campaign must not add a file to its audit.
    lock = directory / ".lock"
    if read_only and not lock.exists():
        yield directory
        return
    with lock.open("r" if read_only else "a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        depths[directory] = 1
        try:
            yield directory
        finally:
            del depths[directory]


def transaction(function):
    """Run a function whose first argument is the campaign directory under the campaign lock."""

    @functools.wraps(function)
    def wrapped(directory, *args, **kwargs):
        with locked(directory) as resolved:
            return function(resolved, *args, **kwargs)

    return wrapped


def load(directory: Path, name: str, default):
    path = directory / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def active_goals(directory: Path) -> list[dict]:
    """Retain historical milestones on disk without imposing them on a Full run."""
    rows = load(directory, "goals", [])
    if load(directory, "campaign", {}).get("scope") == "full":
        return [g for g in rows if g.get("key") != "chapter"]
    return rows


def blind_ended(directory: Path, campaign: dict) -> bool:
    """Older campaigns can show prior critique only through their phase or script."""
    reviewed = ("critique", "confirm", "done")
    return bool(
        campaign.get("blind_ended")
        or campaign.get("phase") in reviewed
        or (campaign.get("stopped") or {}).get("previous") in reviewed
        or (directory / "script.json").exists()
    )


def set_phase(directory: Path, campaign: dict, phase: str) -> None:
    """Remember prior critique before a transition can erase the last sign of it."""
    if phase in ("critique", "confirm", "done") or blind_ended(directory, campaign):
        campaign.setdefault("blind_ended", now())
    campaign["phase"] = phase
    campaign.pop("stopped", None)


def save(directory: Path, name: str, data):
    write_json(directory / f"{name}.json", data)
    if name != "campaign":
        from .goals import confirmed_block

        campaign = load(directory, "campaign", {})
        if name == "script":
            campaign.setdefault("blind_ended", now())
        if (
            name in ("goals", "reviews", "findings")
            and campaign.get("format", 1) >= FORMAT
            and campaign.get("phase") == "done"
            and any(
                g["status"] == "open"
                or (
                    g["status"] == "blocked"
                    and campaign.get("scope") in ("full", "targeted", "targets")
                    and not confirmed_block(directory, g)
                )
                for g in active_goals(directory)
            )
        ):
            phase = "critique" if (directory / "script.json").exists() else "deep-explore"
            set_phase(directory, campaign, phase)
        campaign["updated"] = now()
        write_json(directory / "campaign.json", campaign)


def is_current(directory: Path) -> bool:
    """Format 1 campaigns keep the rules they were started with."""
    return load(Path(directory), "campaign", {}).get("format", 1) >= FORMAT


def need_current(directory: Path):
    if not is_current(directory):
        raise ValueError("This campaign uses the old format. Start a new one to use this command.")


def next_id(rows: list[dict], letter: str) -> str:
    return f"{letter}{max((int(r['id'][1:]) for r in rows), default=0) + 1:02}"


def pick(rows: list[dict], item: str, what: str) -> dict:
    found = next((r for r in rows if r["id"].upper() == item.upper()), None)
    if not found:
        known = ", ".join(r["id"] for r in rows) or "none yet"
        raise ValueError(f"Unknown {what} {item!r}. Recorded: {known}")
    return found


def required(value: str | None, what: str, minimum: int = 3) -> str:
    text = " ".join((value or "").split())
    if len(text) < minimum:
        raise ValueError(f"Give {what}")
    return text


def session_dir(directory: Path, session: str) -> Path:
    name = str(session).strip("/").removeprefix("sessions/")
    folder = (directory / "sessions" / name).resolve()
    if not folder.is_relative_to(directory / "sessions") or not (folder / "trace.json").is_file():
        raise ValueError(f"No recorded session {session!r} in this campaign")
    return folder


def session_name(directory: Path, session: str) -> str:
    """One spelling per session, so places can be compared and linked."""
    return session_dir(directory, session).relative_to(directory / "sessions").as_posix()


def read_trace(directory: Path, session: str) -> dict:
    return json.loads((session_dir(directory, session) / "trace.json").read_text(encoding="utf-8"))


def sessions(directory: Path) -> list[tuple[str, dict]]:
    root = directory / "sessions"
    found = []
    for path in sorted(root.rglob("trace.json")) if root.is_dir() else ():
        try:
            trace = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # Sweeps and other experiments aren't play, wherever they were saved.
        if trace.get("mode") != "live":
            continue
        found.append((path.parent.relative_to(root).as_posix(), trace))
    return found


def audio_captured(sessions) -> bool:
    """Older recordings were silent and have no audio metadata."""
    return any(
        ((trace.get("runtime") or {}).get("audio") or {}).get("captured")
        for _, trace in sessions
    )


def is_access(frame: dict) -> bool:
    """Prerequisite play is recorded separately from the requested test."""
    return (frame.get("stage_before") or "").strip().casefold() == "access"


def observed_frame(row: dict) -> bool:
    """A fresh view of the running game, including the return from a console event."""
    return row.get("source") == "live" or (
        row.get("source") == "lifecycle" and bool(row.get("lifecycle"))
    )


def live_frame(
    directory: Path,
    session: str,
    frame: int,
    *,
    timing_only=False,
    allow_access=False,
    allow_lifecycle=False,
) -> dict:
    """A frame the agent reached by playing. Boot and replayed frames prove nothing new."""
    trace = read_trace(directory, session)
    campaign = load(directory, "campaign", {})
    if campaign.get("scope") in ("full", "targeted", "targets"):
        slug = campaign["game"]["slug"]
        if trace.get("mode") != "live" or trace.get("game", {}).get("slug") != slug:
            raise ValueError(f"{session} is not a live session of {slug}")
    frames = trace["frames"]
    if not 0 <= int(frame) < len(frames):
        raise ValueError(f"Session {session} has frames 0–{len(frames) - 1}, not {frame}")
    row = frames[int(frame)]
    if row.get("source") != "live" and not (allow_lifecycle and observed_frame(row)):
        raise ValueError(f"Frame {frame} of {session} was replayed or is the boot screen. Cite live play")
    if is_access(row) and not allow_access:
        raise ValueError("Prerequisite access play cannot establish coverage. Cite the actual test")
    if not timing_only and (row.get("sample") or {}).get("step", frame) != frame:
        raise ValueError(
            f"Frame {frame} of {session} reuses an earlier image. Cite a fresh picture or use --each"
        )
    return row


def places(directory: Path, items) -> list[tuple[str, int]]:
    """Read session:frame places and check that the frames exist."""
    out = []
    for item in items or ():
        session, frame = place(item)
        count = len(read_trace(directory, session)["frames"])
        if frame >= count:
            raise ValueError(f"Session {session} has frames 0–{count - 1}, not {frame}")
        out.append((session_name(directory, session), frame))
    return out


def place(text: str) -> tuple[str, int]:
    """Read session:frame."""
    session, sep, frame = str(text).rpartition(":")
    if not sep or not frame.isdigit():
        raise ValueError(f"Use session:frame, got {text!r}")
    return session, int(frame)
