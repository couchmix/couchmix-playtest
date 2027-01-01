"""Read-only film watch context shared by the handoff, review packet and reports."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from . import state
from .game import FPS

TITLE = "Backseat film watch"
Bookmark = tuple[str, str, list[tuple[str, str]]]


def _hints(row: dict) -> str:
    text = ""
    if row["near_pause"]:
        text += f" · near pause ({row['pause_count']} within ±0.5 s, possible recording seam)"
    if row["nearby"]:
        text += f" · nearby {', '.join(row['nearby'])} (timing alone cannot establish coverage)"
    return text


def advisories(directory: Path, *, before_audit: bool) -> list[str]:
    when = " before audit" if before_audit else ""
    return [
        f"Optional{when} · {TITLE} · {row['session']} · {row['kind']} ({row['confidence']}) · "
        f"“{row['summary']}”{_hints(row)} · campaign watch CAMPAIGN resolve {row['id']} --status ..."
        for row in state.load(directory, "watch", {}).get("observations", [])
        if row["status"] == "open"
    ]


def _observation(row: dict) -> Bookmark:
    status = row["status"]
    if status == "filed":
        status += f" as {row['finding']}"
    elif status == "clipped":
        status += f" as {row['moment']}"
    elif status == "duplicate":
        status += f" of {row['of']}"
    label = f"{row['id']} · {row['pass_id']} · {row['kind']} · {row['confidence']} confidence · {status}"
    start, end = row["tick_range"]
    frames = ", ".join(map(str, row["approx_frames"])) or "unavailable"
    detail = (
        f"“{row['summary']}” · {row['clip']} {row['start_s']:g}–{row['end_s']:g}s · "
        f"{row['session']} film {start / FPS:.2f}–{end / FPS:.2f}s "
        f"(approximate ±1–2 s, ticks {start}–{end}) · "
        f"Overlapping moves {frames}. Screenshots can be later."
        f"{_hints(row)}"
    )
    if span := row.get("evidence_ticks"):
        detail += f" · Extract covers film {span[0] / FPS:.2f}–{span[1] / FPS:.2f}s"
    if reason := row.get("reason"):
        detail += f" · Reason given · “{reason}”"
    links = [("Session film", f"sessions/{row['session']}/film.mp4")]
    if row.get("strip"):
        links.append(("Verification strip", row["strip"]))
    if row.get("audio"):
        links.append(("Audio clip", row["audio"]))
    return label, detail, links


def bookmarks(directory: Path) -> list[Bookmark]:
    """Distinguish pending and skipped exports from submissions with zero observations."""
    ledger = state.load(directory, "watch", {})
    groups = defaultdict(list)
    for row in ledger.get("observations", []):
        groups[row["pass_id"]].append(row)
    items = []
    for entry in ledger.get("passes", []):
        label = f"{entry['id']} · {entry['status']}"
        rows = groups[entry["id"]]
        clips = entry["clips"]
        detail = (
            f"{', '.join(entry['sessions'])} · {entry['seconds']:g}s of unique footage · "
            f"{clips} clip{'s' if clips != 1 else ''} ({entry['audio_clips']} with audio)"
        )
        if entry["status"] == "submitted":
            count = sum(row["status"] == "open" for row in rows)
            detail = f"{entry['watcher']} ({entry['relation']}) · {detail}"
            detail += f" · {len(rows)} observation{'s' if len(rows) != 1 else ''}, {count} open"
        elif entry["status"] == "skipped":
            detail += " · Film review incomplete. No submission received."
        else:
            detail += " · Awaiting submission"
        if entry.get("skipped"):
            omitted = [f"{name} ({why})" for name, why in entry["skipped"].items()]
            detail += " · Skipped " + ", ".join(omitted)
        items.append((label, detail, []))
        items.extend(_observation(row) for row in rows)
    return items
