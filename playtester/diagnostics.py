"""Optional prompts for a second look. No automated findings or completion rules."""

from __future__ import annotations

from collections import deque

from .game import FPS, Step
from .visuals import SAME_SCREEN_HAMMING, hamming

OVERLAYS = {"menu", "pause", "map", "overlay", "inventory"}


def _chord(row):
    try:
        return Step.parse(row.get("input") or "").chord
    except ValueError:
        return ()


def _stage(row):
    return (row.get("stage_before") or "").strip().casefold()


def _live(row):
    return row.get("source") == "live" and _stage(row) != "access"


def _toggle(before, opened, closed, rate):
    """A quick detour from A to a distinct B and back to A on the same control."""
    if _stage(opened) not in OVERLAYS and _stage(closed) not in OVERLAYS:
        return None
    if not all(_live(row) for row in (before, opened, closed)):
        return None
    if not 0 < closed["ticks"] - before["ticks"] <= 3 * rate:
        return None
    chord = _chord(opened)
    if not chord or chord != _chord(closed):
        return None
    a, b, c = (row.get("dhash") for row in (before, opened, closed))
    if not all(isinstance(h, str) and len(h) == 32 for h in (a, b, c)):
        return None
    try:
        if hamming(a, c) > SAME_SCREEN_HAMMING:
            return None
        if min(hamming(a, b), hamming(b, c)) >= 2 * SAME_SCREEN_HAMMING:
            return chord
    except ValueError:
        # A malformed legacy hash cannot establish a return to the same scene.
        return None
    return None


def _repeated_overlay(trace):
    # Require four similar visits in a short window, with gameplay and a
    # changing underlying scene. Repeated taps in a stationary menu don't count.
    rows = trace.get("frames", [])
    rate = trace.get("ticks_per_second", FPS)
    if not isinstance(rate, (float, int)) or rate <= 0:
        return None
    visits = deque(maxlen=4)
    for i in range(1, len(rows) - 1):
        chord = _toggle(rows[i - 1], rows[i], rows[i + 1], rate)
        if not chord:
            continue
        if visits:
            prior, control = visits[-1]
            between = rows[prior + 2 : i]
            if (
                control != chord
                or not all(_live(r) for r in between)
                or not any(
                    _stage(r) in ("play", "combat") and _chord(r) not in ((), chord)
                    for r in between
                )
            ):
                visits.clear()
        visits.append((i, chord))
        if len(visits) < visits.maxlen:
            continue
        first = visits[0][0]
        ticks = rows[i]["ticks"] - rows[first]["ticks"]
        if not 0 < ticks <= 45 * rate:
            continue
        if any(
            hamming(rows[first]["dhash"], rows[j]["dhash"]) > SAME_SCREEN_HAMMING for j, _ in visits
        ):
            continue
        if all(
            hamming(rows[first - 1]["dhash"], rows[j - 1]["dhash"]) <= SAME_SCREEN_HAMMING
            for j, _ in visits
        ):
            continue
        return {
            "kind": "repeated_overlay",
            "frames": [rows[j]["id"] for j, _ in visits],
            "control": "+".join(chord),
            "seconds": round(ticks / rate, 1),
        }
    return None


def scan(sessions):
    """At most one example per session. Never infer player intent from a toggle."""
    return [
        {"session": name, **visit}
        for name, trace in sessions
        if (visit := _repeated_overlay(trace))
    ]


def describe(visit):
    return (
        f"{visit['session']} · {visit['control']} opened a similar overlay four times "
        f"in {visit['seconds']:g}s during play. Check whether the returns were useful or "
        "the player needed more guidance."
    )
