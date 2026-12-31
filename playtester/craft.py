"""The visual pass. Each surface of the game gets looked at on purpose, in stills and in motion."""

from __future__ import annotations

from pathlib import Path

from . import state

SURFACES = {
    "menus": "Title, selection and settings screens: legible from a couch, consistent, clear how to go on and back.",
    "hud": "Score, health, prompts and markers during play: readable over every background, not colliding.",
    "world": "Places and props in stills: clipping, floating, seams, flat lighting, placeholder or repeated art.",
    "motion": "Characters, attacks, camera and effects in film strips: contact, sliding, popping, clipping mid-move.",
    "overlays": "Pause, dialogs and transitions over the game.",
    "endings": "What appears on winning, losing, finishing or scoring.",
    "words": "Dialogue, objectives and signs where they appear: cut off, mistimed, or wrong for the moment.",
}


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
    places = [state.place(p) for p in at or []]
    for session, frame in places:
        state.read_trace(directory, session)["frames"][frame]
    files = []
    for name in images or []:
        path = Path(name)
        path = (path if path.is_absolute() else directory / path).resolve()
        if not path.is_file() or not path.is_relative_to(directory):
            raise ValueError(f"No such picture in this campaign: {name}")
        files.append(path.relative_to(directory).as_posix())
    if absent and surface in ("menus", "world", "motion"):
        raise ValueError(f"Every game has {surface}")
    if not absent and not places:
        raise ValueError("Cite the frames you looked at with --at session:frame")
    if surface == "motion" and not any("strip" in Path(f).name for f in files):
        raise ValueError("Judge motion from a film strip: live strip SESSION --from A --to B")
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
    state.save(directory, "looks", rows)
    return {"ok": True, "look": row, "remaining": [s for s in SURFACES if s not in seen(directory)]}


def seen(directory: Path) -> set[str]:
    return {r["surface"] for r in state.load(directory, "looks", [])}


def missing(directory: Path) -> list[str]:
    done = seen(directory)
    return [f"Look at {name}. {text}" for name, text in SURFACES.items() if name not in done]
