"""Cold film passes. Only the coordinator sees calibration timing and session identities."""

from __future__ import annotations

import json
import stat
import tempfile
from pathlib import Path

from . import film, watch_observations, watcher
from .game import FPS

_PROMPT = (
    "Read packet.md. Use only this folder's numbered clips and a native video and audio model. "
    "Watch at least 2 FPS with sound on. Inspect short clips at 12 FPS. For longer clips, "
    "start at 2 FPS and recheck brief or suspect intervals at 12 FPS and full resolution. "
    "Give precise clip-relative times for brief changes. "
    "Write the complete JSON array to observations.json as instructed. If you cannot review "
    "all the supplied picture and sound, leave the file absent and explain what was missing."
)


def _view(folder, run):
    """run(cwd, prompt) starts a fresh viewer without MCP and raises on failure."""
    run(folder, _PROMPT)
    path = folder / "observations.json"
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise ValueError("Watcher returned no observations.json") from exc
    if (
        path.resolve() != path
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > 4 << 20
    ):
        raise ValueError("Expected a private observations.json file up to 4 MiB")
    items = json.loads(path.read_text(encoding="utf-8"))
    if type(items) is not list:
        raise ValueError("Expected a JSON array of observations")
    return items


def calibrate(run) -> dict:
    """Keep the answer key in memory. Require both boundaries of each event."""
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="film-") as tmp:
        folder = Path(tmp)
        truth = watcher.canary(folder)["truth"]
        items = _view(folder, run)

    clips = {"clip-01.mp4": {"has_audio": True, "start_tick": 0, "end_tick": 10 * FPS}}
    for item in items:
        watch_observations.validate_observation(item, clips)

    def match(kinds, target, tolerance):
        start, end = truth[target]
        return any(
            row["kind"] in kinds
            and abs(row["start_s"] - start) <= tolerance + 1e-9
            and abs(row["end_s"] - end) <= tolerance + 1e-9
            for row in items
        )

    visual = match(("ui", "visual", "motion"), "hud_seconds", 1 / film.FILM_FPS)
    audio = match(("audio",), "silence_seconds", 0.5)
    return {"ok": visual and audio, "visual": visual, "audio": audio}


def watch(campaign: Path, run, *, viewer: str, relation: str) -> dict:
    """Submit only after the entire pass succeeds, including an explicit empty result."""
    packet = None
    try:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="film-") as tmp:
            folder = Path(tmp)
            packet = watcher.prepare(campaign, out_dir=folder)
            items = _view(folder, run)
        return watcher.submit(
            campaign, packet["pass_id"], watcher=viewer, relation=relation, observations=items
        )
    except BaseException:
        # This export is gone. A manual export can still receive its own submission.
        if packet is not None:
            watch_observations.skip_prepared(campaign, packet["pass_id"])
        raise
