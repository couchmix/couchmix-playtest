"""Named, immutable bookmarks of a game's own saves, with independent live branches."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import live, resume, roster, runtime, state
from .game import parse_resolution
from .session import write_json

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def _path(directory: Path, name: str) -> Path:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError(
            "Use 1–80 letters, digits, dots, dashes or underscores, starting with a letter or digit"
        )
    path = directory.resolve() / "snapshots" / name
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Snapshot directories cannot be links")
    return path


def _metadata(path: Path, slug: str) -> dict:
    record = path / "snapshot.json"
    if record.is_symlink() or not record.is_file():
        raise ValueError(f"No named snapshot {path.name!r}")
    data = state.load(path, "snapshot", {})
    if (
        not isinstance(data, dict)
        or data.get("name") != path.name
        or not isinstance(data.get("game"), dict)
        or data["game"].get("slug") != slug
        or data.get("screen") != f"snapshots/{path.name}/screen.jpg"
        or not all(isinstance(data.get(k), str) for k in ("session", "created", "note"))
        or type(data.get("frame")) is not int
        or "parent" not in data
        or not isinstance(data["parent"], str | None)
    ):
        raise ValueError(f"Invalid snapshot {path.name!r} for {slug}")
    return data


def list_snapshots(directory: Path) -> list[dict]:
    """Read just the small descriptors for briefings. A launch validates the actual files."""
    directory = directory.resolve()
    root = directory / "snapshots"
    if not root.is_dir() or root.is_symlink():
        return []
    slug = state.load(directory, "campaign", {})["game"]["slug"]
    items = []
    for path in root.iterdir():
        if not _NAME.fullmatch(path.name) or path.is_symlink():
            continue
        try:
            items.append(_metadata(path, slug))
        except (OSError, ValueError):
            continue
    return sorted(items, key=lambda s: (s["created"], s["name"]))


def _fingerprint(path: Path, metadata: dict) -> str:
    """Detect edited or missing save files before restoring a bookmark."""
    if not runtime.validate_save_tree(path):
        raise ValueError("No saved data. Use an in-game save or checkpoint before capturing")
    screen = path / "screen.jpg"
    if screen.is_symlink() or not screen.is_file():
        raise ValueError("Missing snapshot reference screen")
    identity = {k: v for k, v in metadata.items() if k != "sha256"}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode())
    for root in (screen, *runtime.save_parts(path)):
        for entry in (root, *sorted(root.rglob("*"))):
            digest.update(os.fsencode(entry.relative_to(path)) + b"\0")
            if entry.is_file():
                with entry.open("rb") as fp:
                    digest.update(hashlib.file_digest(fp, "sha256").digest())
    return digest.hexdigest()


def validate(path: Path, slug: str) -> dict:
    """Check a named save before use, including when inherited by a replay."""
    data = _metadata(path, slug)
    if data.get("sha256") != _fingerprint(path, data):
        raise ValueError(f"Snapshot {path.name!r} changed since capture")
    return data


def resolve(directory: Path, name: str) -> Path:
    path = _path(directory, name)
    validate(path, state.load(directory, "campaign", {})["game"]["slug"])
    return path


def _stop(directory: Path, session: str, slug: str) -> tuple[Path, dict]:
    """Request a clean shutdown before looking for any saved data."""
    if Path(session).is_absolute() or ".." in Path(session).parts:
        raise ValueError("Choose a session name inside this campaign")
    folder = state.session_dir(directory, session)
    if (
        folder != directory / "sessions" / session.removeprefix("sessions/")
        or (folder / "trace.json").is_symlink()
        or (folder / "live.json").is_symlink()
    ):
        raise ValueError("Session or its metadata cannot be a link")
    trace = state.load(folder, "trace", {})
    if trace.get("mode") != "live" or trace.get("game", {}).get("slug") != slug:
        raise ValueError(f"Choose a live session of {slug}")
    if trace.get("state") == "running":
        status = live.status_session(folder)
        if (
            not status.get("running")
            or status.get("session") != str(folder)
            or status.get("game") != slug
        ):
            raise ValueError(f"Cannot verify the running session {session}")
        live.stop_session(folder)
        trace = state.load(folder, "trace", {})
    if trace.get("state") != "complete" or not trace.get("frames"):
        raise ValueError("Snapshot needs a completed session with a final screen")
    export = trace.get("save_export")
    if export is not None and not export.get("clean"):
        raise ValueError(export.get("reason") or "Save did not flush cleanly")
    return folder, trace


def capture(directory: Path, name: str, session: str, note: str) -> dict:
    """Stop a live session if needed, then publish a copy of its exported save and last screen."""
    note = state.required(note, "what this save lets another player try")
    with resume.session_lock(directory) as camp:
        path = _path(camp, name)
        if path.exists():
            raise ValueError(f"Snapshot {name!r} already exists. Choose another name")
        path.parent.mkdir(exist_ok=True)
        game = state.load(camp, "campaign", {})["game"]
        folder, trace = _stop(camp, session, game["slug"])
        seed = folder / "save-snapshot"
        if not runtime.validate_save_tree(seed):
            raise ValueError("No saved data. Use an in-game save or checkpoint before capturing")
        last = trace["frames"][-1]
        screen = folder / last["file"]
        if (
            last.get("sample")
            or not screen.is_file()
            or screen.resolve() != screen
            or not screen.is_relative_to(folder)
        ):
            raise ValueError("Missing or invalid final screenshot")
        info = {
            "name": name,
            "created": state.now(),
            "game": {"slug": game["slug"], "device": game.get("device", "gamepad")},
            "source": trace.get("source", {}),
            "players": list(roster.signature(trace)),
            "session": folder.relative_to(camp / "sessions").as_posix(),
            "frame": last["id"],
            "parent": trace.get("snapshot"),
            "note": note,
            "screen": f"snapshots/{name}/screen.jpg",
        }
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            stage = Path(temp) / "snapshot"
            runtime.copy_saves(seed, stage)
            reference = stage / "screen.jpg"
            shutil.copyfile(screen, reference)
            if (
                last.get("sha256")
                and hashlib.sha256(reference.read_bytes()).hexdigest() != last["sha256"]
            ):
                raise ValueError("Final screenshot does not match the recorded frame")
            info["sha256"] = _fingerprint(stage, info)
            write_json(stage / "snapshot.json", info)
            stage.rename(path)
    return {"ok": True, "snapshot": info, "screen": str(path / "screen.jpg")}


def branch(
    directory: Path,
    name: str,
    *,
    count: int = 1,
    players=None,
    resolution=None,
    no_audio=False,
    no_virtual_clock=False,
) -> dict:
    """Start independent sessions in parallel. A failed launch stops its siblings."""
    if type(count) is not int or count < 1:
        raise ValueError("Choose a positive integer for the number of branches")
    if resolution is not None:
        parse_resolution(resolution)
    with resume.session_lock(directory) as camp:
        seed = resolve(camp, name)
        campaign = state.load(camp, "campaign", {})
        if players is not None:
            roster.parse(players, campaign["game"])
        destinations = [resume.reserve(camp / "sessions") for _ in range(count)]
        jobs = {}
        try:
            with ThreadPoolExecutor() as pool:
                for path in destinations:
                    jobs[path] = pool.submit(
                        resume.start,
                        campaign["game"],
                        path,
                        seed,
                        players=players,
                        resolution=resolution,
                        no_audio=no_audio,
                        no_virtual_clock=no_virtual_clock,
                    )
                started = [job.result() for job in jobs.values()]
        except BaseException as exc:
            # The pool has settled. A sibling can finish booting after the first failure.
            for path in destinations:
                job = jobs.get(path)
                succeeded = job is not None and not job.cancelled() and job.exception() is None
                try:
                    if succeeded or (path / "live.json").is_file():
                        status = live.stop_session(path)
                        if status and status.get("running"):
                            exc.add_note(f"Still running: {path}")
                            continue
                    if not any(path.iterdir()):
                        path.rmdir()
                    elif succeeded:
                        # A boot-only sibling was never handed to the player. Keep
                        # its logs out of coverage, preserving any diagnostic evidence.
                        trace = state.load(path, "trace", {})
                        if len(trace.get("frames", [])) <= 1 and trace.get("state") == "complete":
                            failed = camp / "failed-branches"
                            if failed.is_symlink():
                                raise ValueError("Failed branch storage cannot be a link")
                            failed.mkdir(exist_ok=True)
                            path.rename(Path(tempfile.mkdtemp(dir=failed)) / path.name)
                except (ValueError, OSError, RuntimeError) as error:
                    exc.add_note(f"Could not clean up {path}: {error}")
            raise
        if campaign["phase"] == "stopped-early":
            resume._clear_stop(camp, campaign.get("stopped"))
        return {"ok": True, "snapshot": name, "branches": started, "screen": started[0]["screen"]}
