"""The visual pass. Each surface of the game gets looked at on purpose, in stills and in motion."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import scope, state

SURFACES = {
    "menus": "Title, selection and settings screens: legible from a couch, consistent, clear how to go on and back.",
    "hud": "Score, health, prompts and markers during play: readable over every background, not colliding.",
    "world": (
        "Compare regions in live sheet --novel for distinct identities and consistent art. "
        "Check how metal, stone, glass, water, skin and foliage respond to light. "
        "Look for floating props or feet, missing or over-dark shadows, exposed undersides, "
        "seams, missing structures and impossible architecture."
    ),
    "motion": (
        "Inspect anticipation, contact and recovery in film strips. Check hitbox alignment, "
        "sliding feet, movement without body motion, abrupt pops and clipping mid-move. "
        "Follow the camera through movement, turns, transitions and the first frames after stick release."
    ),
    "overlays": "Pause, dialogs and transitions over the game.",
    "endings": "What appears on winning, losing, finishing or scoring.",
    "words": "Dialogue, objectives and signs where they appear: cut off, mistimed, or wrong for the moment.",
}


PICTURES = (".png", ".jpg", ".jpeg", ".webp")


def _is_strip(directory: Path, file: str) -> bool:
    """Was this file made by live strip, from one of this campaign's sessions?"""
    mark = hashlib.sha256((directory / file).read_bytes()).hexdigest()
    return any(
        mark in json.loads(log.read_text(encoding="utf-8"))
        for log in (directory / "sessions").rglob("strips.json")
    )


@state.transaction
def look(
    directory: Path,
    surface: str,
    note: str,
    *,
    at: list[str] | None = None,
    images: list[str] | None = None,
    absent: bool = False,
) -> dict:
    """Record what an actual look at one surface showed, good or bad."""
    state.need_current(directory)
    if surface not in SURFACES:
        raise ValueError(f"Surface must be one of {', '.join(SURFACES)}")
    note = state.required(note, "what you saw")
    places = state.places(directory, at)
    mode = state.load(directory, "campaign", {}).get("scope")
    if mode in scope.SCOPES:
        for session, frame in places:
            state.live_frame(directory, session, frame)
    files = []
    for name in images or []:
        path = Path(name)
        path = (path if path.is_absolute() else directory / path).resolve()
        if not path.is_file() or not path.is_relative_to(directory):
            raise ValueError(f"No such picture in this campaign: {name}")
        if path.suffix.lower() not in PICTURES:
            raise ValueError(f"{name} isn't a picture")
        files.append(path.relative_to(directory).as_posix())
    if absent and surface in ("menus", "world", "motion"):
        raise ValueError(f"Every game has {surface}")
    if not absent and not places:
        raise ValueError("Cite the frames you looked at with --at session:frame")
    if surface == "motion" and not any(_is_strip(directory, f) for f in files):
        raise ValueError(
            "Judge motion from film. Make a strip with live strip SESSION --from A --to B "
            "--out CAMPAIGN/evidence/NAME.png and pass that file with --image"
        )
    rows = state.load(directory, "looks", [])
    row = {
        "id": state.next_id(rows, "K"),
        "surface": surface,
        "note": note,
        "absent": absent,
        "at": [f"{s}:{f}" for s, f in places],
        "images": files,
        "created": state.now(),
    }
    rows.append(row)
    scope.save_critique(directory, "looks", rows)
    remaining = missing(directory) if mode == "targeted" else [s for s in SURFACES if s not in seen(directory)]
    return {"ok": True, "look": row, "remaining": remaining}


def seen(directory: Path) -> set[str]:
    return {r["surface"] for r in state.load(directory, "looks", [])}


def missing(directory: Path) -> list[str]:
    if state.load(directory, "campaign", {}).get("scope") == "targeted":
        if any(not r.get("absent") and r.get("at") for r in state.load(directory, "looks", [])):
            return []
        return ["Inspect the requested content with campaign look and cite live evidence"]
    done = seen(directory)
    return [f"Look at {name}. {text}" for name, text in SURFACES.items() if name not in done]
