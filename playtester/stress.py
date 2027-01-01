"""Experiments that test whether mechanics, boundaries and choices matter in play."""

from __future__ import annotations

from pathlib import Path

from . import scope, state
from .live import REPLAYED

AXES = ("lazy", "shortcut", "progression")


def _editable(directory):
    state.need_current(directory)
    for goal in state.active_goals(directory):
        if goal.get("key") == "stress" and goal["status"] != "open":
            raise ValueError(f"Reopen {goal['id']} before changing its stress probes")
    return state.load(directory, "stress", [])


def _check_span(directory, span, linked):
    session, start, end = span["session"], span["start"], span["end"]
    trace = state.read_trace(directory, session)
    slug = state.load(directory, "campaign", {})["game"]["slug"]
    if trace.get("mode") != "live" or trace.get("game", {}).get("slug") != slug:
        raise ValueError(f"{session} is not a live session of {slug}")
    frames = trace["frames"]
    if type(start) is not int or type(end) is not int or not 0 <= start < end < len(frames):
        raise ValueError(f"Use 0 <= from < to <= {len(frames) - 1} for session {session}")
    # A replay can supply the starting state. Only new play supplies the outcome.
    first = frames[start]
    if not state.observed_frame(first) and first.get("source") not in ("boot", *REPLAYED):
        raise ValueError("Start at a recorded live, console, boot or replay frame")
    if frames[end].get("source") != "live":
        raise ValueError("End the probe on a live frame")
    folder = state.session_dir(directory, session)
    for n in (start, end):
        if frames[n].get("sample"):
            raise ValueError(f"Use an exact picture at {session}:{n}. Freeze there or use --each")
        image = (folder / frames[n].get("file", "")).resolve()
        if not image.is_relative_to(folder) or not image.is_file():
            raise ValueError(f"Missing screenshot for {session}:{n}")
    moves = frames[start + 1 : end + 1]
    if any(state.is_access(row) for row in moves):
        raise ValueError("Start the test after prerequisite access play")
    if not linked and any(not state.observed_frame(row) for row in moves):
        raise ValueError("Start the probe after the replay and use live moves")
    # Attempts already have a minimum duration and move count, including the result.
    play = sum(scope.play_frame(row) for row in moves)
    if linked and not play:
        raise ValueError("Cite an attempt with live gameplay, e.g. --stage play")
    if not linked and play < 2:
        raise ValueError("Cite at least 2 live gameplay moves, e.g. --stage play")


def _check(directory, probe, rows, recorded):
    axis = probe["axis"]
    if axis not in AXES:
        raise ValueError(f"Choose a stress axis from {', '.join(AXES)}")
    for row in rows:
        if row["axis"] == axis and ("absent" in row or "absent" in probe):
            raise ValueError(f"Remove {row['id']} first. The axis already has an entry")
    if "absent" in probe:
        probe["absent"] = state.required(probe["absent"], f"a checkable reason {axis} is absent")
        return
    probe["what"] = state.required(probe.get("what"), "what you tried with --what")
    probe["result"] = state.required(probe.get("result"), "what happened with --result")
    spans = probe["spans"]
    linked = any("attempt" in span for span in spans)
    if linked and not all("attempt" in span for span in spans):
        raise ValueError("Compare two attempts or two live spans")
    if axis == "lazy" and not linked:
        raise ValueError("For lazy, cite a completed --attempt (win, loss or score)")
    if axis == "progression":
        if len(spans) != 2:
            raise ValueError("Compare two --attempt IDs or two --session/--from/--to spans")
        a, b = spans
        labels = [state.required(s.get("setup"), "two --setup labels", 1) for s in spans]
        if labels[0].casefold() == labels[1].casefold():
            raise ValueError("Compare two distinct --setup labels")
        if a["session"] == b["session"] and a["start"] < b["end"] and b["start"] < a["end"]:
            raise ValueError("The two progression tests must not overlap")
    elif len(spans) != 1:
        raise ValueError(f"Cite one --attempt or one --session/--from/--to span for {axis}")
    for span in spans:
        if linked:
            attempt = state.pick(recorded, span["attempt"], "attempt")
            if any(attempt[k] != span[k] for k in ("session", "start", "end")):
                raise ValueError(f"{attempt['id']} no longer matches probe {probe['id']}")
            if axis == "lazy" and attempt["outcome"] not in ("win", "loss", "score"):
                raise ValueError("The lazy attempt must end in a win, loss or score")
        _check_span(directory, span, linked)


def _record(directory, probe, rows, recorded):
    probe.update(id=state.next_id(rows, "S"), created=state.now())
    _check(directory, probe, rows, recorded)
    rows.append(probe)
    scope.save_critique(directory, "stress", rows)
    return {"ok": True, "probe": probe}


@state.transaction
def add(
    directory: Path,
    axis: str,
    *,
    what: str,
    result: str,
    attempts=(),
    sessions=(),
    starts=(),
    ends=(),
    setups=(),
) -> dict:
    """Cite recorded tries or give one frame range per live test."""
    rows = _editable(directory)
    recorded = state.load(directory, "attempts", [])
    spans = []
    if attempts:
        if sessions or starts or ends:
            raise ValueError("Choose --attempt or a live --session/--from/--to span")
        for name in attempts:
            row = state.pick(recorded, name, "attempt")
            span = {k: row[k] for k in ("session", "start", "end")}
            spans.append({**span, "attempt": row["id"]})
    else:
        if not len(sessions) == len(starts) == len(ends):
            raise ValueError("Give --session, --from and --to together for each test")
        for session, start, end in zip(sessions, starts, ends, strict=True):
            name = state.session_name(directory, session)
            spans.append({"session": name, "start": start, "end": end})
    if setups:
        if axis != "progression" or len(setups) != len(spans):
            raise ValueError("Provide one --setup per test for progression only")
        for span, label in zip(spans, setups, strict=True):
            span["setup"] = state.required(label, "a --setup label", 1)
    probe = {"axis": axis, "what": what, "result": result, "spans": spans}
    return _record(directory, probe, rows, recorded)


@state.transaction
def absent(directory: Path, axis: str, reason: str) -> dict:
    """Explain why a particular test does not apply to this game."""
    rows = _editable(directory)
    return _record(directory, {"axis": axis, "absent": reason}, rows, [])


@state.transaction
def remove(directory: Path, probe_id: str, reason: str) -> dict:
    rows = _editable(directory)
    probe = state.pick(rows, probe_id, "stress probe")
    reason = state.required(reason, "a reason for removing the probe")
    notebook = state.load(directory, "notebook", {})
    text = f"Removed {probe['id']} ({probe['axis']}): {reason}"
    notebook.setdefault("notes", []).append({"at": state.now(), "text": text})
    rows.remove(probe)
    scope.save_critique(directory, "stress", rows)
    state.save(directory, "notebook", notebook)
    return {"ok": True, "removed": probe["id"]}


def listing(directory: Path) -> dict:
    state.need_current(directory)
    rows = state.load(directory, "stress", [])
    seen = {row["axis"] for row in rows}
    return {"ok": True, "probes": rows, "missing": [axis for axis in AXES if axis not in seen]}


@state.transaction
def validated(directory: Path) -> list[dict]:
    """Recheck evidence at goal close so a stale or missing link cannot establish coverage."""
    ledger = listing(directory)
    if ledger["missing"]:
        missing = ", ".join(ledger["missing"])
        raise ValueError(f"Missing stress tests for {missing}. Use campaign stress CAMPAIGN add or absent")
    recorded = state.load(directory, "attempts", [])
    rows = ledger["probes"]
    for i, probe in enumerate(rows):
        _check(directory, probe, rows[:i], recorded)
    return rows
