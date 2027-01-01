"""Evidence for visual inspection, listening and explicit listening deferrals."""

from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path

from . import film, scope, state

VISUAL_SURFACES = {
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


SURFACES = {
    **VISUAL_SURFACES,
    "audio": (
        "Listen for music fit and repetition, sound effects as feedback, voice and radio clarity "
        "or stale lines, balance, clipping, pause behavior and loop seams."
    ),
}


PICTURES = (".png", ".jpg", ".jpeg", ".webp")


def _is_strip(directory: Path, file: str) -> bool:
    """Was this file made by live strip, from one of this campaign's sessions?"""
    mark = hashlib.sha256((directory / file).read_bytes()).hexdigest()
    return any(
        mark in json.loads(log.read_text(encoding="utf-8"))
        for log in (directory / "sessions").rglob("strips.json")
    )


def _has_soundtrack(path: Path) -> bool:
    if path.suffix.lower() == ".mp4":
        return film.has_audio(path)
    if path.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as src:
            if not src.getnframes():
                return False
            src.setpos(src.getnframes() - 1)
            return len(src.readframes(1)) == src.getnchannels() * src.getsampwidth()
    except (wave.Error, EOFError, OSError):
        return False


def _listening(directory, places, clips, deferred):
    tracks = {
        name: (trace.get("runtime") or {}).get("audio") or {}
        for name, trace in state.sessions(directory)
    }
    captured = {name for name, track in tracks.items() if track.get("captured")}
    if any(track.get("recording") for track in tracks.values()) and not captured:
        raise ValueError("Audio is recording. Run live stop before recording a listening review")
    if not captured:
        raise ValueError("This campaign has no captured audio. No listening review is required")
    if deferred and (places or clips):
        raise ValueError(
            "Use --unassessed-listener with just a note explaining why nobody listened"
        )
    if not deferred and not (places or clips):
        raise ValueError(
            "Cite the audio you heard with --clip or --at, or use --unassessed-listener"
        )
    for session, frame in places:
        if tracks.get(session, {}).get("recording"):
            raise ValueError(f"Run live stop on {session} first to finalize the recording")
        if session not in captured:
            raise ValueError(f"Session {session} has no captured audio")
        state.live_frame(directory, session, frame, timing_only=True)
    files = []
    root = directory / "sessions"
    for name in clips or []:
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise ValueError(f"No such clip in this campaign: {name}")
        if path.is_relative_to(root) and not any(path.is_relative_to(root / s) for s in captured):
            raise ValueError(f"Clip is outside the recorded audio sessions: {name}")
        if not _has_soundtrack(path):
            raise ValueError(f"Cite a WAV or MP4 with recorded audio: {name}")
        files.append(path.relative_to(directory).as_posix())
    return {"unassessed_listener": deferred, "clips": files}


@state.transaction
def look(
    directory: Path,
    surface: str,
    note: str,
    *,
    at: list[str] | None = None,
    images: list[str] | None = None,
    absent: bool = False,
    clips: list[str] | None = None,
    unassessed_listener: bool = False,
) -> dict:
    """Record an evidence-backed observation or an explicit gap."""
    state.need_current(directory)
    if surface not in SURFACES:
        raise ValueError(f"Surface must be one of {', '.join(SURFACES)}")
    note = state.required(note, "an observation or reason with --note")
    places = state.places(directory, at)
    mode = state.load(directory, "campaign", {}).get("scope")
    listening = {}
    if surface == "audio":
        if absent or images:
            raise ValueError(
                "Use --clip, --at or --unassessed-listener for audio, without --absent or --image"
            )
        listening = _listening(directory, places, clips, unassessed_listener)
    elif clips or unassessed_listener:
        raise ValueError("--clip and --unassessed-listener are only for audio")
    elif mode in scope.SCOPES:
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
    if surface != "audio" and not absent and not places:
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
        **listening,
        "created": state.now(),
    }
    rows.append(row)
    scope.save_critique(directory, "looks", rows)
    if mode == "targeted":
        remaining = missing(directory)
    else:
        done = seen(directory)
        remaining = [s for s in VISUAL_SURFACES if s not in done]
        if audio_missing(directory):
            remaining.append("audio")
    return {"ok": True, "look": row, "remaining": remaining}


def seen(directory: Path) -> set[str]:
    return {r["surface"] for r in state.load(directory, "looks", [])}


def audio_missing(directory: Path) -> list[str]:
    """One listened observation or an explicit deferral covers captured campaign audio."""
    if any(
        row["surface"] == "audio"
        and not row.get("absent")
        and (row.get("unassessed_listener") or row.get("at") or row.get("clips"))
        for row in state.load(directory, "looks", [])
    ):
        return []
    if not state.audio_captured(state.sessions(directory)):
        return []
    return [
        (
            f"{SURFACES['audio']} Use campaign look CAMPAIGN audio with --clip or --at. "
            "If nobody can listen, record --unassessed-listener with --note."
        )
    ]


def missing(directory: Path) -> list[str]:
    if state.load(directory, "campaign", {}).get("scope") == "targeted":
        out = []
        if not any(
            r["surface"] in VISUAL_SURFACES and not r.get("absent") and r.get("at")
            for r in state.load(directory, "looks", [])
        ):
            out.append("Inspect the requested content with campaign look and cite live evidence")
    else:
        done = seen(directory)
        out = [
            f"Look at {name}. {text}" for name, text in VISUAL_SURFACES.items() if name not in done
        ]
    return out + audio_missing(directory)
