"""Where a campaign stands, what still stops it from being done, and what to do next."""

from __future__ import annotations

from pathlib import Path

from . import (
    attempts,
    craft,
    diagnostics,
    goals,
    impressions,
    moments,
    resume,
    roster,
    scope,
    snapshots,
    state,
    story,
    verdicts,
    watch_report,
)
from .campaign import STOPPED, compute_coverage
from .game import parse_resolution
from .live import status_session


def _running(directory: Path, sessions) -> list[str]:
    out = []
    for name, trace in sessions:
        folder = directory / "sessions" / name
        live = trace.get("state") == "running" and (folder / "live.json").is_file()
        if live and status_session(folder).get("running"):
            out.append(name)
    return out


def gate(directory: Path, *, running=None) -> dict:
    """Everything that still has to happen before the campaign can be called done."""
    directory = Path(directory).resolve()
    state.need_current(directory)
    mode = state.load(directory, "campaign", {}).get("scope", "chapter")
    # Older targeted ledgers predate route discovery. Keep their original gate.
    targeted = mode in ("targeted", "targets")
    parts = {
        "play": goals.missing(directory),
        "impressions": impressions.missing(directory),
        "look": craft.audio_missing(directory) if mode == "targets" else craft.missing(directory),
        "story": [] if targeted else story.missing(directory),
        "moments": [] if targeted else moments.missing(directory),
        "review": verdicts.missing(directory),
    }
    if mode == "targeted" and (directory / "script.json").is_file():
        parts["story"] = story.missing(directory)
    if mode in scope.SCOPES:
        parts["inventory"] = []
        for lead in state.load(directory, "notebook", {}).get("leads", []):
            if lead["status"] == "open":
                parts["inventory"].append(f"Resolve {lead['id']}: {lead['text']}")
        if not scope.summary(state.active_goals(directory), directory)["audited"]:
            parts["inventory"].append("Check for missed content and submit campaign route CAMPAIGN audit")
    if running is None:
        running = _running(directory, state.sessions(directory))
    if running:
        parts["sessions"] = [f"Stop {name} (live stop)" for name in running]
    missing = [line for lines in parts.values() for line in lines]
    return {"ok": True, "scope": mode, "done": not missing, "missing": missing, "by_part": parts}


def next_step(directory: Path, *, include_gate: bool = False) -> dict:
    """A short briefing that lets an agent with no memory of the campaign carry on."""
    directory = Path(directory).resolve()
    everything = state.sessions(directory)
    running_names = _running(directory, everything)
    status = gate(directory, running=running_names)
    left = dict(status["by_part"])
    campaign = state.load(directory, "campaign", {})
    coverage = compute_coverage(directory, sessions=everything, visuals=False)
    notebook = state.load(directory, "notebook", {})
    mode = campaign.get("scope", "chapter")
    plan = resume.plan(directory, everything, running_names)
    last = max(
        everything,
        key=lambda x: (
            plan["action"] == "attach" and x[0] == plan["session"],
            x[0] in running_names,
            x[1].get("created", ""),
        ),
        default=None,
    )
    session = None
    if last:
        name, trace = last
        folder = directory / "sessions" / name
        frame = trace["frames"][-1] if trace["frames"] else None
        running = name in running_names
        session = {
            "session": str(folder),
            "running": running,
            "players": list(roster.signature(trace)),
            "resolution": list(parse_resolution((trace.get("runtime") or {}).get("resolution"))),
            "pads_live": trace.get("controller", {}).get("pads_live"),
            "snapshot": trace.get("snapshot"),
            "frame": frame["id"] if frame else None,
            "screen": str(folder / frame["file"]) if frame else None,
            "last_note": next((r["cue"] for r in reversed(trace["frames"]) if r.get("cue")), ""),
        }
        if mode == "chapter" and not running and (folder / "save-snapshot/save").is_dir():
            session["continue_with"] = f"live start ... --save-from {folder}"
    rows = state.active_goals(directory)
    predictions = state.load(directory, "impressions", [])
    queue = scope.pending(rows, directory)
    scoped = mode != "chapter"
    if scoped and left["play"]:
        awaiting_block = False
        if rows[0]["status"] == "open":
            task = left["play"][0]
        elif queue:
            target = queue[0]
            if target["status"] == "blocked" and target.get("finding"):
                awaiting_block = True
                pair = {target["id"], target["finding"]}
                if any(item["id"] in pair for item in verdicts.waiting(directory)):
                    task = (
                        f"Check {target['id']} and the linked {target['finding']} with campaign review CAMPAIGN packet. "
                        "Resume play if the defect does not prevent this goal."
                    )
                else:
                    task = (
                        f"Retry {target['id']}. The linked {target['finding']} no longer verifies this block. "
                        "Reopen the goal for play or link the updated evidence and request another review."
                    )
            elif target.get("after") and state.pick(rows, target["after"], "prerequisite")["status"] == "blocked":
                task = (
                    f"Check other ways to reach {target['id']} · {target['text']}. "
                    f"If {target['after']} also prevents this goal, document and review its block separately."
                )
            elif target.get("requested") == "boundary" and not target.get("counted"):
                task = (
                    f"Check {target['id']} · {target['text']}. Discover and play each item with "
                    f"campaign route CAMPAIGN add ... --within {target['id']}, then close the request."
                )
            else:
                task = f"Play {target['id']} · {target['text']}."
            if not awaiting_block and (target.get("defer") or target["status"] == "blocked"):
                task += (
                    f" Retry with a different approach. {target.get('defer') or target['reason']}"
                )
        else:
            task = left["play"][0]
        advice = task if awaiting_block else f"{task} " + (
            plan["reason"]
            if plan["action"] == "choose"
            else "Use campaign resume, inspect the screen and continue."
        )
    elif session and session["running"] and left["play"]:
        advice = (
            f"Carry on in {session['session']}. Inspect the inline picture or {session['screen']}, then act"
        )
    elif left["play"]:
        advice = "Start a session and play. " + left["play"][0]
    elif left["impressions"]:
        advice = left["impressions"][0]
    elif mode != "targets" and campaign["phase"] in ("cold-start", "deep-explore") and any(left.values()):
        advice = "Play goals are closed. Move on with campaign note --phase critique"
    else:
        rest = [
            x
            for part in ("look", "story", "moments", "inventory", "sessions", "review")
            for x in left.get(part, [])
        ]
        advice = rest[0] if rest else "Nothing is missing. Finish with campaign note --phase done"
    if left["play"] and left["impressions"]:
        advice = f"{left['impressions'][0]}. {advice}"
    # A large game can have hundreds of targets. Keep the handoff small and the ledger complete.
    visible = rows
    parts = attempts.assess(directory)
    if scoped and len(rows) > 20:
        # Carry the original request with its discoveries, even when the parent
        # is waiting on a long list of children and isn't itself in the queue.
        parents = {g["within"] for g in queue[:8] if g.get("within")}
        visible = [g for g in rows if g.get("key") or g["id"] in parents] + queue[:8]
        left["play"] = left["play"][:8] + (
            [f"See campaign gate for {len(left['play']) - 8} more"] if len(left["play"]) > 8 else []
        )
        parts = parts[-8:]
    recent = state.load(directory, "attempts", [])[-4:]
    library = snapshots.list_snapshots(directory)
    route = coverage.get("route")
    reminders = watch_report.advisories(directory, before_audit=bool(route and not route["audited"]))
    if campaign["phase"] == "critique":
        for visit in coverage["diagnostics"][:3]:
            frames = ", ".join(map(str, visit["frames"]))
            reminders.append(f"Optional · {diagnostics.describe(visit)} Frames {frames}.")
    return {
        "ok": True,
        **({"gate": status} if include_gate else {}),
        "scope": mode,
        "players": list(roster.default(campaign)),
        "recent_tries": [
            {
                k: a[k]
                for k in (
                    "challenge",
                    "players",
                    "roster",
                    "approach",
                    "outcome",
                    "cause",
                    "session",
                    "end",
                    "snapshot",
                    "assisted",
                )
                if k in a
            }
            for a in recent
        ],
        "goal": campaign["goal"],
        "resume": plan,
        "checkpoint": notebook.get("checkpoint"),
        "snapshot_count": len(library),
        "snapshots": [
            {k: s[k] for k in ("name", "note", "session", "frame", "parent", "players") if k in s} for s in library[-8:]
        ],
        "running_sessions": [
            {
                "session": name,
                "snapshot": trace.get("snapshot"),
                "players": list(roster.signature(trace)),
                "resolution": list(parse_resolution((trace.get("runtime") or {}).get("resolution"))),
            }
            for name, trace in everything
            if name in running_names
        ],
        "recent_reproductions": state.load(directory, "reproductions", [])[-4:],
        "next_target": queue[0] if queue else None,
        "access_seconds": coverage.get("access_seconds", 0),
        "route": coverage.get("route"),
        "game": campaign["game"]["title"],
        "target": campaign["target"],
        "phase": campaign["phase"],
        "impression_count": len(predictions),
        "open_impressions": [
            {k: r[k] for k in ("id", "subject", "expect_at")}
            for r in predictions if r["status"] == "open"
        ],
        "next": advice,
        "advisories": reminders,
        "played_seconds": coverage["total_play_seconds"],
        "seconds_by_stage": coverage["seconds_by_stage"],
        "goals": [
            {
                k: g[k]
                for k in ("id", "status", "text", "kind", "requested", "within", "after", "defer", "challenge", "finding")
                if k in g
            }
            for g in visible
        ],
        "last_session": session,
        "controls": notebook.get("discovered_controls", {}),
        "controls_untried": coverage["controls_untried"],
        "open_leads": [f"{x['id']}: {x['text']}" for x in coverage["open_leads"]],
        "recent_notes": [n["text"] for n in notebook.get("notes", [])[-5:]],
        "attempts": [
            f"{a['challenge']} ({a['players']}P): {a['wins']} wins, {a['losses']} losses. {a['verdict']}"
            for a in parts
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
    previous = (campaign.get("stopped") or {}).get("previous", campaign["phase"])
    state.set_phase(directory, campaign, STOPPED)
    campaign["stopped"] = {
        "previous": previous,
        "reason": state.required(reason, "why it stops here"),
        "missing": left,
        "at": state.now(),
    }
    state.save(directory, "campaign", campaign)
    return {"ok": True, "phase": STOPPED, "missing": left}
