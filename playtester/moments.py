"""Stretches of film for a person to judge. The agent can point at fun but can't certify it."""

from __future__ import annotations

import json
from pathlib import Path

from . import film, scope, state
from .game import FPS

GUESSES = ("delight", "tedium", "unsure")
ANSWERS = ("fun", "fine", "dull", "annoying")
LONGEST = 45


@state.transaction
def add(
    directory: Path,
    title: str,
    guess: str,
    session: str,
    start: int,
    end: int,
    *,
    why: str = "",
    question: str = "",
) -> dict:
    """Mark play from frame `start` to frame `end` and cut a clip of it."""
    state.need_current(directory)
    if guess not in GUESSES:
        raise ValueError(f"Guess must be one of {', '.join(GUESSES)}")
    folder = state.session_dir(directory, session)
    frames = state.read_trace(directory, session)["frames"]
    if not 0 <= start < end < len(frames):
        raise ValueError(f"Use 0 <= start < end <= {len(frames) - 1} for session {session}")
    state.live_frame(directory, session, end, timing_only=True)
    if any(state.is_access(row) for row in frames[start + 1 : end + 1]):
        raise ValueError("Start the test after prerequisite access play")
    first, last = frames[start]["ticks"], frames[end]["ticks"]
    if last - first > LONGEST * FPS:
        raise ValueError(f"Keep clips under {LONGEST}s. This one is {(last - first) / FPS:.0f}s")
    rows = state.load(directory, "moments", [])
    row = {
        "id": state.next_id(rows, "M"),
        "title": state.required(title, "a title"),
        "guess": guess,
        "why": state.required(why, "why this stretch is worth a person's time"),
        "question": state.required(question, "one question to ask about it"),
        "session": state.session_name(directory, session),
        "start": start,
        "end": end,
        "seconds": round((last - first) / FPS, 1),
        "answers": [],
        "created": state.now(),
    }
    clip = directory / "moments" / f"{row['id']}.mp4"
    film.cut(folder, first, last, clip)
    row["has_audio"] = film.has_audio(clip)
    row["clip"] = clip.relative_to(directory).as_posix()
    preview = directory / "moments" / f"{row['id']}.png"
    film.strip(folder, first, last, preview, count=3, title=row["title"])
    row["preview"] = preview.relative_to(directory).as_posix()
    rows.append(row)
    scope.save_critique(directory, "moments", rows)
    return {"ok": True, "moment": row}


@state.transaction
def answer(directory: Path, moment_id: str, verdict: str, *, by: str, comment: str = "") -> dict:
    """Store what a person said. One answer per person, the latest wins."""
    if verdict not in ANSWERS:
        raise ValueError(f"Answer must be one of {', '.join(ANSWERS)}")
    rows = state.load(directory, "moments", [])
    row = state.pick(rows, moment_id, "moment")
    by = state.required(by, "who answered", 1)
    row["answers"] = [a for a in row["answers"] if a["by"].casefold() != by.casefold()]
    row["answers"].append({"by": by, "verdict": verdict, "comment": comment.strip(), "at": state.now()})
    state.save(directory, "moments", rows)
    return {"ok": True, "moment": row}


@state.transaction
def load_answers(directory: Path, file: Path) -> dict:
    """Read the answers file that the report page saves."""
    data = json.loads(Path(file).read_text(encoding="utf-8"))
    game = state.load(directory, "campaign", {})
    if data.get("campaign") != game.get("created"):
        raise ValueError("These answers belong to a different campaign")
    for item in data["answers"]:
        answer(directory, item["id"], item["verdict"], by=data["by"], comment=item.get("comment", ""))
    return {"ok": True, "answers": len(data["answers"]), "by": data["by"]}


def missing(directory: Path) -> list[str]:
    if state.load(directory, "moments", []):
        return []
    return ["Mark at least one stretch of play for a person to judge (campaign moment CAMPAIGN add)"]
