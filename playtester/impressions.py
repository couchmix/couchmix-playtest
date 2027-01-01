"""What a player expected from a frozen screen, recorded before trying it."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path

from . import scope, state
from .live import REPLAYED

CLARITIES = ("clear", "surprising", "unclear")


def has_original(directory: Path) -> bool:
    return any(not r["fresh_eyes"] for r in state.load(directory, "impressions", []))


def _session(directory, at):
    name, frame = state.place(at)
    name = state.session_name(directory, name)
    trace = state.read_trace(directory, name)
    slug = state.load(directory, "campaign", {})["game"]["slug"]
    if trace.get("mode") != "live" or trace.get("game", {}).get("slug") != slug:
        raise ValueError(f"{name} is not a live session of {slug}")
    return name, frame, trace


@state.transaction
def expect(
    directory: Path, *, at: str, subject: str, expect: str, fresh_eyes: str | None = None
) -> dict:
    """Append a prediction. Only its outcome can be supplied later."""
    state.need_current(directory)
    campaign = state.load(directory, "campaign", {})
    if fresh_eyes is None and state.blind_ended(directory, campaign):
        raise ValueError(
            "Blind play ended when critique began. Use --fresh-eyes <label> only for a "
            "fresh-context subagent with no source or campaign notes."
        )
    observer = (
        state.required(fresh_eyes, "a fresh observer label", 1) if fresh_eyes is not None else None
    )
    # Live sessions have second-resolution timestamps. Remember the other recordings
    # that already exist so one made in this same second cannot supply a past result.
    root = directory / "sessions"
    prior = sorted(p.parent.relative_to(root).as_posix() for p in root.rglob("trace.json"))
    name, frame, trace = _session(directory, at)
    frames = trace["frames"]
    if trace.get("state") != "running" or frame != len(frames) - 1:
        raise ValueError("Predict at the current frame of a running session, before the next input")
    head = frames[frame]
    valid = state.observed_frame(head) or head.get("source") in ("boot", *REPLAYED)
    if not valid or (head.get("sample") or {}).get("step", frame) != frame:
        raise ValueError("Use a fresh picture of the current screen, not a reused film sample")
    rows = state.load(directory, "impressions", [])
    row = {
        "id": state.next_id(rows, "I"),
        "subject": state.required(subject, "the visible subject", 1),
        "expect": state.required(expect, "what you expect to happen"),
        "expect_at": f"{name}:{frame}",
        "created": state.now(),
        "prior_sessions": prior,
        "fresh_eyes": observer is not None,
        "observer": observer,
        "status": "open",
    }
    rows.append(row)
    scope.save_critique(directory, "impressions", rows)
    return {"ok": True, "impression": row}


@state.transaction
def observe(
    directory: Path, impression_id: str, *, at: str, saw: str, clarity: str, note: str = ""
) -> dict:
    """Resolve once, using a live move made after the prediction."""
    state.need_current(directory)
    rows = state.load(directory, "impressions", [])
    row = state.pick(rows, impression_id, "impression")
    if row["status"] != "open":
        raise ValueError(f"{row['id']} is already resolved")
    if clarity not in CLARITIES:
        raise ValueError(f"Choose clarity from {', '.join(CLARITIES)}")
    session, frame, trace = _session(directory, at)
    before, number = state.place(row["expect_at"])
    if before == session:
        if frame <= number:
            raise ValueError("Cite a live move strictly after the prediction")
    else:
        try:
            later = datetime.fromisoformat(trace["created"]) >= datetime.fromisoformat(
                row["created"]
            )
        except (KeyError, TypeError, ValueError):
            later = False
        if not later or session in row["prior_sessions"]:
            raise ValueError("A different session must have started after the prediction")
    state.live_frame(directory, session, frame, allow_access=True)
    row.update(
        status="resolved",
        observed_at=f"{session}:{frame}",
        saw=state.required(saw, "what actually happened"),
        clarity=clarity,
        note=note.strip(),
        resolved_at=state.now(),
    )
    scope.save_critique(directory, "impressions", rows)
    return {"ok": True, "impression": row}


def listing(directory: Path) -> dict:
    state.need_current(directory)
    rows = state.load(directory, "impressions", [])
    return {
        "ok": True,
        "impressions": rows,
        "by_status": dict(Counter(r["status"] for r in rows)),
        "by_clarity": dict(Counter(r["clarity"] for r in rows if "clarity" in r)),
    }


def missing(directory: Path) -> list[str]:
    campaign = state.load(directory, "campaign", {})
    rows = state.load(directory, "impressions", [])
    pending = [
        f"Resolve open first impression {r['id']} (campaign impression CAMPAIGN observe)"
        for r in rows
        if r["status"] == "open"
    ]
    if (
        campaign.get("scope") == "full"
        and campaign.get("require_blind_impression")
        and not any(not r["fresh_eyes"] for r in rows)
    ):
        if state.blind_ended(directory, campaign):
            pending.append(
                "Blind play ended without an original first impression. Use campaign end-early "
                "or start a new Full campaign with a fresh player."
            )
        else:
            pending.append(
                "Record a blind first impression before critique (campaign impression CAMPAIGN expect)"
            )
    return pending
