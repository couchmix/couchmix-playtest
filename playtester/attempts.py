"""Recorded tries at a challenge. The only basis for saying how hard something is."""

from __future__ import annotations

import hashlib
import statistics
from pathlib import Path

from . import roster, state
from .game import FPS

OUTCOMES = ("win", "loss", "score", "abandoned")
MIN_STEPS = 2
MIN_TICKS = 2 * FPS
ENOUGH = 3
CAVEAT = (
    "The game was frozen while the agent chose each move. That hides how hard fast reactions are, "
    "and some losses are the agent's own clumsiness. Compare results with each other, "
    "not with what a person would score."
)


def _branch_point(trace: dict) -> int:
    return sum(1 for r in trace["frames"] if r.get("source") in ("boot", "branch")) - 1


def _assisted(
    directory: Path, rows, trace: dict, challenge: str, start: int, from_start: bool
) -> bool:
    """Did a named save or replay carry the player partway through this challenge?"""
    if trace.get("corrupt_save"):
        return True
    branch = trace.get("branched_from")
    replay_end = _branch_point(trace) if branch else 0
    # A session can spend many moves navigating after loading a partial save.
    # Keep its descendants subject to the same check, including after a replay.
    if not trace.get("snapshot") and (not branch or start > replay_end):
        return False
    if not from_start or start < replay_end:
        return True
    # A reused image can show the approach even after the challenge has started.
    if trace["frames"][start].get("sample", {}).get("step", start) != start:
        return True

    def mid_attempt(name: str, frame: int) -> bool:
        return any(
            row["session"] == name
            and row["start"] < frame < row["end"]
            and row["challenge"].casefold() == challenge.casefold()
            for row in rows
        )

    source = trace.get("snapshot_source")
    if source and mid_attempt(source["session"], source["frame"]):
        return True
    if branch:
        parent = Path(branch["session"]).resolve()
        if parent.is_relative_to(directory / "sessions"):
            name = parent.relative_to(directory / "sessions").as_posix()
            return mid_attempt(name, branch["until"])
    return False


def _nested(row: dict, challenge: str, start: int, end: int) -> bool:
    """Is one of the two a side challenge entered and left inside the other?"""
    if row["challenge"].casefold() == " ".join(challenge.split()).casefold():
        return False
    return row["start"] < start < end < row["end"] or start < row["start"] < row["end"] < end


def _measure(row: dict, rows: list[dict], frames: list[dict]):
    """Judge a try by its own moves. A bonus room inside it is a try of its own."""
    inner = [
        r
        for r in rows
        if r["session"] == row["session"] and row["start"] < r["start"] and r["end"] < row["end"]
    ]
    own = [
        f
        for f in frames[row["start"] + 1 : row["end"] + 1]
        if f.get("source") == "live" and not any(r["start"] < f["id"] <= r["end"] for r in inner)
    ]
    ticks = sum(f["ticks"] - frames[f["id"] - 1]["ticks"] for f in own)
    if len(own) < MIN_STEPS or ticks < MIN_TICKS:
        which = f"Inside {row['challenge']}, what's left is t" if inner else "T"
        raise ValueError(
            f"{which}oo short to be a real try: {len(own)} moves of its own in {ticks / FPS:.1f}s. "
            f"Needs {MIN_STEPS} moves and {MIN_TICKS / FPS:.0f}s"
        )
    row["moves"] = len(own)
    row["watch_events"] = [f["watch_event"] for f in own if f.get("watch_event")]
    row["inputs_sha256"] = hashlib.sha256(" ".join(f["input"] for f in own).encode()).hexdigest()


def _remeasure_around(row: dict, rows: list[dict], frames: list[dict]):
    for r in rows:
        if r["session"] == row["session"] and r["start"] < row["start"] and row["end"] < r["end"]:
            _measure(r, rows, frames)


@state.transaction
def add(
    directory: Path,
    challenge: str,
    outcome: str,
    session: str,
    start: int,
    end: int,
    *,
    approach: str = "",
    variant: dict[str, str] | None = None,
    cause: str = "",
    hits: int | None = None,
    score: float | None = None,
    from_start: bool = False,
) -> dict:
    """Record one try, from the frame before its first move to the frame showing how it ended."""
    state.need_current(directory)
    if outcome not in OUTCOMES:
        raise ValueError(f"Outcome must be one of {', '.join(OUTCOMES)}")
    if outcome == "score" and score is None:
        raise ValueError("Give the --score this run ended with")
    if outcome == "loss":
        state.required(cause, "what caused the loss with --cause")
    rows = state.load(directory, "attempts", [])
    trace = state.read_trace(directory, session)
    frames = trace["frames"]
    if not 0 <= start < end < len(frames):
        raise ValueError(f"Use 0 <= start < end <= {len(frames) - 1} for session {session}")
    # The end is cited as evidence of the outcome. It must have its own picture.
    state.live_frame(directory, session, end)
    if any(state.is_access(row) for row in frames[start + 1 : end + 1]):
        raise ValueError("Start the test after prerequisite access play")
    name = state.session_name(directory, session)
    for r in rows:
        if r["session"] == name and start < r["end"] and r["start"] < end and not _nested(r, challenge, start, end):
            raise ValueError(
                f"Overlaps {r['id']} (frames {r['start']}–{r['end']}). Only a different challenge "
                "played from start to finish inside this one, such as a bonus room, may overlap"
            )
    moves = [r for r in frames[start + 1 : end + 1] if r.get("source") == "live"]
    ticks = moves[-1]["ticks"] - frames[moves[0]["id"] - 1]["ticks"]
    players = roster.signature(trace)
    row = {
        "id": state.next_id(rows, "A"),
        "challenge": state.required(challenge, "the challenge's name as the game shows it", 1),
        "outcome": outcome,
        "session": name,
        "players": len(players),
        "roster": list(players),
        "start": start,
        "end": end,
        "seconds": round(ticks / FPS, 1),
        "approach": state.required(approach, "the approach in a few words"),
        "variant": {k.strip().lower(): v.strip() for k, v in (variant or {}).items()},
        "cause": " ".join(cause.split()),
        "hits": hits,
        "score": score,
        "assisted": _assisted(directory, rows, trace, " ".join(challenge.split()), start, from_start),
        "created": state.now(),
    }
    if trace.get("snapshot"):
        row.update(snapshot=trace["snapshot"], from_start=from_start)
    _measure(row, rows, frames)
    rows.append(row)
    _remeasure_around(row, rows, frames)
    state.save(directory, "attempts", rows)
    return {"ok": True, "attempt": row, "assessment": assess(directory, row["challenge"])}


@state.transaction
def remove(directory: Path, attempt_id: str, reason: str) -> dict:
    """Take back a wrongly recorded attempt. The notebook keeps what was removed and why."""
    rows = state.load(directory, "attempts", [])
    row = state.pick(rows, attempt_id, "attempt")
    for goal in state.load(directory, "goals", []):
        if row["id"] in goal.get("attempts", []):
            raise ValueError(f"{goal['id']} was closed using {row['id']}. Reopen it first")
    for probe in state.load(directory, "stress", []):
        if any(span.get("attempt") == row["id"] for span in probe.get("spans", [])):
            raise ValueError(f"Remove stress probe {probe['id']} before removing {row['id']}")
    for finding in state.load(directory, "findings", []):
        if finding["status"] != "dropped" and row["id"] in finding.get("attempts", []):
            raise ValueError(f"Drop or revise finding {finding['id']} before removing {row['id']}")
    notebook = state.load(directory, "notebook", {})
    text = f"Removed {row['id']} ({row['challenge']}, {row['outcome']}): "
    text += state.required(reason, "a reason")
    notebook.setdefault("notes", []).append({"at": state.now(), "text": text})
    rows.remove(row)
    _remeasure_around(row, rows, state.read_trace(directory, row["session"])["frames"])
    state.save(directory, "attempts", rows)
    state.save(directory, "notebook", notebook)
    return {"ok": True, "removed": row["id"]}


def _challenge_tries(directory: Path, entry: dict) -> list[dict]:
    challenge = state.required(entry.get("challenge"), "the --challenge you tested", 1).casefold()
    if not entry["seen_in_play"]:
        raise ValueError("Cite live play of this tactic with --session and --frames")
    session = entry["session"]
    count = len(roster.signature(state.read_trace(directory, session)))
    return [
        row for row in state.load(directory, "attempts", [])
        if row["challenge"].casefold() == challenge
        and row.get("players", 1) == count
    ]


def tactic_history(directory: Path, entry: dict) -> list[dict]:
    """Review every outcome with the tactic, even attempts abandoned or added after filing."""
    approach = entry["approach"].casefold()
    return [r for r in _challenge_tries(directory, entry) if r["approach"].casefold() == approach]


def tactic_tries(directory: Path, entry: dict) -> list[dict]:
    """Count completed tries with one tactic. Snapshot assistance is fine for this question."""
    rows = [r for r in _challenge_tries(directory, entry) if r["outcome"] in ("win", "loss", "score")]
    session = entry["session"]
    shown = {
        row["approach"].casefold() for row in rows
        if row["session"] == session and any(row["start"] < f <= row["end"] for f in entry["frames"])
    }
    approach = " ".join(entry.get("approach", "").split()).casefold()
    if not approach and len(shown) == 1:
        approach = next(iter(shown))
    if approach not in shown:
        raise ValueError("Cite a completed try at this --challenge and specify its --approach")
    tries = [row for row in rows if row["approach"].casefold() == approach]
    if len(tries) < ENOUGH:
        raise ValueError(
            f"A dominant tactic needs at least {ENOUGH} completed tries with the same --challenge, "
            f"--approach and player count. Recorded {len(tries)}, including assisted tries"
        )
    if not any(row["outcome"] in ("win", "score") for row in tries):
        raise ValueError("A dominant tactic needs evidence of a win or score")
    return tries


def _summary(rows: list[dict], players: int) -> dict:
    wins = [r for r in rows if r["outcome"] == "win"]
    decided = [r for r in rows if r["outcome"] in ("win", "loss")]
    scores = [r["score"] for r in rows if r["score"] is not None]
    hits = [r["hits"] for r in rows if r["hits"] is not None]
    causes: dict[str, int] = {}
    for r in rows:
        if r["outcome"] == "loss":
            causes[r["cause"]] = causes.get(r["cause"], 0) + 1
    assessed = players == 1 and len(rows) >= ENOUGH
    verdict = "Assessed" if assessed else f"Not assessed ({len(rows)} of {ENOUGH} tries)"
    if players > 1:
        verdict = "Difficulty not assessed (one agent driving multiple pads)"
    return {
        "finished": len(rows),
        "wins": len(wins),
        "losses": len(decided) - len(wins),
        "median_win_seconds": statistics.median(r["seconds"] for r in wins) if wins else None,
        "median_hits": statistics.median(hits) if hits else None,
        "median_score": statistics.median(scores) if scores else None,
        "causes": dict(sorted(causes.items(), key=lambda x: -x[1])),
        "assessed": assessed,
        "verdict": verdict,
    }


def assess(directory: Path, challenge: str | None = None) -> list[dict]:
    """Per challenge and player count, then per variant. Assisted and abandoned tries are only counted."""
    rows = state.load(Path(directory), "attempts", [])
    groups: dict[tuple[str, int], list[dict]] = {}
    for row in rows:
        if challenge is None or row["challenge"].casefold() == challenge.strip().casefold():
            # Attempts predating roster recording could only be solo.
            key = (row["challenge"].casefold(), row.get("players", 1))
            groups.setdefault(key, []).append(row)
    out = []
    for (_, players), group in groups.items():
        fair = [r for r in group if not r["assisted"] and r["outcome"] != "abandoned"]
        variants: dict[str, list[dict]] = {}
        for r in fair:
            if r["variant"]:
                label = ", ".join(f"{k} {v}" for k, v in sorted(r["variant"].items()))
                variants.setdefault(label, []).append(r)
        parts = {k: _summary(v, players) for k, v in variants.items()}
        snapshots = {}
        for r in group:
            if name := r.get("snapshot"):
                counts = snapshots.setdefault(name, {"assisted": 0, "finished": 0})
                if r["assisted"]:
                    counts["assisted"] += 1
                elif r["outcome"] != "abandoned":
                    counts["finished"] += 1
        out.append(
            {
                "challenge": group[0]["challenge"],
                "players": players,
                **_summary(fair, players),
                **({"snapshots": snapshots} if snapshots else {}),
                "assisted": sum(r["assisted"] for r in group),
                "abandoned": sum(r["outcome"] == "abandoned" for r in group),
                "variants": parts,
                "comparable": sorted(k for k, v in parts.items() if v["assessed"]),
            }
        )
    return out
