"""Keep orchestration files outside game builds and campaign evidence."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path

from .game import Game
from .mcp_telemetry import Telemetry


def _directory(value, *, campaign=False):
    path = Path(value).expanduser().absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Use directories without symlinks")
    path = Path(os.path.abspath(path))
    if path.resolve() != path:
        raise ValueError("Use canonical directories without aliases")
    for folder in (path, *path.parents):
        if folder.exists() and not folder.is_dir():
            raise ValueError(f"Expected a directory at {folder}")
        if os.path.lexists(folder / "couchmix.json"):
            raise ValueError("Choose an output outside game directories")
        if os.path.lexists(folder / "campaign.json") and not (campaign and folder == path):
            raise ValueError("Keep outputs outside other campaign directories")
        if os.path.lexists(folder / "autopilot.json") and (campaign or folder != path):
            raise ValueError("Do not nest outputs inside an autopilot state directory")
    return path


def _file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Expected an unlinked regular file at {path}")


def _stages(external):
    stages = external / "stages"
    if stages.is_symlink() or stages.exists() and not stages.is_dir():
        raise ValueError("Expected an unlinked stages directory")
    if any(
        os.path.lexists(stages / name)
        for name in ("campaign.json", "couchmix.json", "autopilot.json")
    ):
        raise ValueError("Cannot use another game, campaign or state directory for stages")
    return stages


def resolve_paths(game: Game, out: Path, state_dir: Path | None = None) -> tuple[Path, Path]:
    """Resolve both destinations before creating either one, including during dry runs."""
    camp = _directory(out, campaign=True)
    external = _directory(
        state_dir if state_dir is not None else camp.with_name(camp.name + ".autopilot")
    )
    if external.is_relative_to(camp) or camp.is_relative_to(external):
        raise ValueError("Keep the state directory outside and separate from the campaign")
    for source in {game.repo.resolve(), game.app_root.resolve()}:
        for folder in (camp, external):
            if folder.is_relative_to(source) or source.is_relative_to(folder):
                raise ValueError("Keep outputs outside the game and its build directory")
    for folder, marker in ((camp, "campaign.json"), (external, "autopilot.json")):
        if os.path.lexists(folder / marker):
            _file(folder / marker)
        elif folder.exists() and any(folder.iterdir()):
            raise ValueError(f"Choose an empty directory or resume one containing {marker}")
    _stages(external)
    Telemetry(external / "telemetry.jsonl", camp)
    return camp, external


@contextmanager
def locked(external: Path, *, resume: bool):
    """Lock the directory itself so replacing autopilot.json preserves exclusivity."""
    external = _directory(external)
    if not resume:
        external.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(external, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Use a private state directory owned by you (mode 0700)")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another autopilot holds this state directory") from exc
        stages = _stages(external)
        current = None
        if resume:
            for p in external.iterdir():
                if p != stages:
                    _file(p)
            path = external / "autopilot.json"
            if not path.is_file() or not stages.is_dir():
                raise ValueError("Missing autopilot state or invalid stages directory")
            for p in stages.iterdir():
                _file(p)
            current = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(current, dict) or not current:
                raise ValueError("Expected an autopilot state object")
        else:
            if any(external.iterdir()):
                raise ValueError("Use --resume or choose an empty state directory")
            stages.mkdir(mode=0o700)
        try:
            yield current
        finally:
            if not resume and not os.path.lexists(external / "autopilot.json"):
                # A failed init must not strand an empty stages directory.
                with suppress(OSError):
                    stages.rmdir()
    finally:
        os.close(fd)


def save(external: Path, data: dict):
    """Atomically checkpoint under the directory lock. Never open an existing temp file."""
    path = _directory(external) / "autopilot.json"
    if os.path.lexists(path):
        _file(path)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=external, encoding="utf-8", delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


def stage_log(external: Path, stage: str) -> Path:
    """Reserve a fresh log under lock. An interrupted invocation may have logged before saving."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", stage):
        raise ValueError("Invalid stage name")
    folder = _stages(_directory(external))
    last = max(
        (int(m[1]) for p in folder.iterdir() if (m := re.match(r"(\d+)-", p.name))), default=0
    )
    path = folder / f"{last + 1:02d}-{stage}.jsonl"
    path.touch(mode=0o600, exist_ok=False)
    return path
