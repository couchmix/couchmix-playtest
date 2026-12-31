"""Where a campaign stands, what still stops it from being done, and what to do next."""

from __future__ import annotations

from pathlib import Path

from . import attempts, craft, goals, moments, state, story, verdicts
from .campaign import STOPPED, compute_coverage
from .live import status_session


def _running(directory: Path) -> list[str]:
    out = []
    for name, trace in state.sessions(directory):
        folder = directory / "sessions" / name
        live = trace.get("state") == "running" and (folder / "live.json").is_file()
        if live and status_session(folder).get("running"):
            out.append(name)
    return out


def gate(directory: Path) -> dict:
    """Everything that still has to happen before the campaign can be called done."""
    directory = Path(directory).resolve()
    state.need_current(directory)
    parts = {
        "play": goals.missing(directory),
        "look": craft.missing(directory),
        "story": story.missing(directory),
        "moments": moments.missing(directory),
        "review": verdicts.missing(directory),
    }
    running = _running(directory)
    if running:
        parts["sessions"] = [f"Stop {name} (live stop)" for name in running]
    missing = [line for lines in parts.values() for line in lines]
    return {"ok": True, "done": not missing, "missing": missing, "by_part": parts}


def next_step(directory: Path) -> dict:
    """A short briefing that lets an agent with no memory of the campaign carry on."""
    directory = Path(directory).resolve()
    left = gate(directory)["by_part"]
    campaign = state.load(directory, "campaign", {})
    coverage = compute_coverage(directory)
    notebook = state.load(directory, "notebook", {})
    everything = state.sessions(directory)
    last = max(everything, key=lambda x: x[1].get("created", ""), default=None)
    session = None
    if last:
        name, trace = last
        folder = directory / "sessions" / name
        frame = trace["frames"][-1] if trace["frames"] else None
        running = name in _running(directory)
        session = {
            "session": str(folder),
            "running": running,
            "frame": frame["id"] if frame else None,
            "screen": str(folder / frame["file"]) if frame else None,
            "last_note": next((r["cue"] for r in reversed(trace["frames"]) if r.get("cue")), ""),
        }
        if not running and (folder / "save-snapshot/save").is_dir():
            session["continue_with"] = f"live start ... --save-from {folder}"
    if session and session["running"] and left["play"]:
        advice = f"Carry on in {session['session']}. Open {session['screen']}, then act"
    elif left["play"]:
        advice = "Start a session and play. " + left["play"][0]
    elif campaign["phase"] in ("cold-start", "deep-explore"):
        advice = "Play goals are closed. Move on with campaign note --phase critique"
    else:
        rest = [x for part in ("look", "story", "moments", "sessions", "review") for x in left.get(part, [])]
        advice = rest[0] if rest else "Nothing is missing. Finish with campaign note --phase done"
    return {
        "ok": True,
        "game": campaign["game"]["title"],
        "target": campaign["target"],
        "phase": campaign["phase"],
        "next": advice,
        "played_seconds": coverage["total_play_seconds"],
        "seconds_by_stage": coverage["seconds_by_stage"],
        "goals": [
            {k: g[k] for k in ("id", "status", "text")} for g in state.load(directory, "goals", [])
        ],
        "last_session": session,
        "controls": notebook.get("discovered_controls", {}),
        "controls_untried": coverage["controls_untried"],
        "open_leads": [f"{x['id']}: {x['text']}" for x in coverage["open_leads"]],
        "recent_notes": [n["text"] for n in notebook.get("notes", [])[-5:]],
        "attempts": [
            f"{a['challenge']}: {a['wins']} wins, {a['losses']} losses. {a['verdict']}"
            for a in attempts.assess(directory)
        ],
        "runtime_errors": coverage["runtime_errors"],
        "missing": left,
    }


@state.transaction
def end_early(directory: Path, reason: str) -> dict:
    """Stop without meeting the gate. The report leads with this."""
    state.need_current(directory)
    left = gate(directory)["missing"]
    if not left:
        raise ValueError("Nothing is missing. Use campaign note --phase done")
    campaign = state.load(directory, "campaign", {})
    campaign["phase"] = STOPPED
    campaign["stopped"] = {
        "reason": state.required(reason, "why it stops here"),
        "missing": left,
        "at": state.now(),
    }
    state.save(directory, "campaign", campaign)
    return {"ok": True, "phase": STOPPED, "missing": left}
