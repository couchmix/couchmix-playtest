"""What the player still has to do. Goals decide when a campaign may end."""

from __future__ import annotations

from pathlib import Path

from . import roster, scope, state
from .game import Step
from .review import check_controller

SEEDS = (
    ("play", "Get past the menus into real play."),
    (
        "unit",
        ("Finish one whole unit: a level, race, puzzle, mission or scene. "
        "In an endless game, one full run to its score."),
    ),
    ("setback", "Fail for real, see what the game does, and recover."),
    (
        "breadth",
        "Play, not just select, up to four starting characters, vehicles, loadouts or routes.",
    ),
    ("save", "Quit, start again from the save, and check that progress is still there."),
)
MIN_OWN_GOALS = 2
BLOCKED_ATTEMPTS = 3
CLOSED = ("reached", "not-applicable", "blocked")


def seed() -> list[dict]:
    return [
        {"id": f"G{i:02}", "key": key, "text": text, "status": "open"}
        for i, (key, text) in enumerate(SEEDS, 1)
    ]


@state.transaction
def add(directory: Path, text: str) -> dict:
    state.need_current(directory)
    rows = state.load(directory, "goals", [])
    text = state.required(text, "a goal someone could check on screen")
    if any(r["text"].casefold() == text.casefold() for r in rows):
        raise ValueError("That goal already exists")
    row = {"id": state.next_id(rows, "G"), "key": None, "text": text, "status": "open"}
    row["created"] = state.now()
    rows.append(row)
    state.save(directory, "goals", rows)
    return {"ok": True, "goal": row}


def _by_key(rows, key):
    return next((r for r in rows if r.get("key") == key), None)


def _isolated_pad(frame: dict, trace: dict) -> int | None:
    """Only the held segment establishes delivery. Its release is neutral on every pad."""
    # Character selection and join prompts also respond to isolated pads. Require
    # the player to identify gameplay before asking a reviewer to verify the actor.
    stage = (frame.get("stage_before") or "").strip().casefold()
    if frame.get("source") != "live" or stage not in ("play", "gameplay", "combat"):
        return None
    pads = Step.parse(frame["input"]).pads
    segments = frame.get("controller")
    if len(pads) != 1 or not segments:
        return None
    check_controller(trace, frame)
    pad = pads[0][0]
    live = trace["controller"].get("pads_live", {})
    readback = segments[0].get("pads", {}).get(str(pad), {})
    if live.get(str(pad)) is True and readback.get("delivered") is True:
        return pad
    return None


def _check_multiplayer(directory: Path, places, frames, update):
    """One real 2P unit and a demonstration at the game's local player limit."""
    maximum = roster.local_limit(state.load(directory, "campaign", {})["game"]["players"])
    traces = {name: state.read_trace(directory, name) for name in {s for s, _ in places}}
    sizes = {name: len(roster.signature(trace)) for name, trace in traces.items()}
    isolated = {name: {} for name in traces}
    for (name, number), frame in zip(places, frames, strict=True):
        if sizes[name] > 1 and (pad := _isolated_pad(frame, traces[name])):
            isolated[name][number] = pad

    matches = [
        a for a in state.load(directory, "attempts", [])
        if a.get("players") == 2 and sizes.get(a["session"]) == 2
        and a["outcome"] in ("win", "score") and not a["assisted"]
        and (a["session"], a["end"]) in places
    ]
    if not matches:
        raise ValueError("Cite the end of an unassisted 2P win or score (campaign attempt CAMPAIGN add)")
    for a in matches:
        pads = {
            pad for number, pad in isolated[a["session"]].items()
            if a["start"] < number <= a["end"]
        }
        if pads == {1, 2}:
            update["attempts"] = [a["id"]]
            break
    else:
        raise ValueError("Cite each pad acting alone with --stage play during the same 2P attempt")
    if maximum > 2 and not any(
        sizes[name] == maximum and set(pads.values()) == set(range(1, maximum + 1))
        for name, pads in isolated.items()
    ):
        raise ValueError(f"Cite each pad acting alone with --stage play in one {maximum}P session")
    state.required(update["reason"], "a --reason describing who joined, HUD or viewport layout and FPS")


def multiplayer_interruption(directory: Path, trace: dict) -> str | None:
    """An interrupted launch can have a requested roster but no frames or joined players."""
    if (
        trace.get("mode") == "live" and trace.get("state") == "interrupted"
        and trace.get("game", {}).get("slug") == state.load(directory, "campaign", {})["game"]["slug"]
        and len(roster.signature(trace)) > 1
    ):
        return trace.get("error")
    return None


def _block_finding(directory: Path, finding_id: str, *, multiplayer: bool) -> dict:
    entry = state.pick(state.load(directory, "findings", []), finding_id, "finding")
    if entry["status"] == "dropped" or not entry.get("session"):
        raise ValueError("Link a current finding with live evidence")
    trace = state.read_trace(directory, entry["session"])
    if multiplayer:
        allowed = {2, roster.local_limit(state.load(directory, "campaign", {})["game"]["players"])}
        if len(roster.signature(trace)) not in allowed:
            raise ValueError("Link a finding from a 2P or maximum-player session")
    if entry.get("seen_in_play") and entry["frames"]:
        for number in entry["frames"]:
            state.live_frame(
                directory, entry["session"], number, allow_access=True, allow_lifecycle=True
            )
    elif not multiplayer:
        raise ValueError("A route blocker needs live frames showing where progress stops")
    elif not entry.get("interrupted_session") or (
        entry["interrupted_session"] != multiplayer_interruption(directory, trace)
    ):
        raise ValueError("The finding needs live multiplayer evidence or a recorded crash")
    return entry


def confirmed_block(directory: Path, goal: dict) -> bool:
    """A changed, dropped or independently rejected finding no longer excuses the gap."""
    from .verdicts import fingerprint, standing

    if goal["status"] != "blocked" or not goal.get("finding"):
        return False
    multiplayer = goal.get("key") == "multiplayer"
    if not multiplayer and not scope.is_target(goal):
        return False
    try:
        finding = _block_finding(directory, goal["finding"], multiplayer=multiplayer)
    except (OSError, ValueError):
        return False
    rounds = state.load(directory, "reviews", [])
    review = standing(finding, rounds)
    if not multiplayer:
        # A real bug can still be unrelated to the requested destination.
        # Require a separate judgment of the link as well as the defect.
        link = standing(goal, rounds)
        if not link or link["verdict"] != "upheld":
            return False
        if not review or review["verdict"] != "upheld" or review["severity"] != "blocker":
            return False
    return bool(
        finding["status"] == "confirmed"
        and fingerprint(finding) == goal.get("finding_fingerprint")
        and review and review["verdict"] in ("upheld", "overstated")
    )


def _solo_losses(directory: Path):
    return (
        a for a in state.load(directory, "attempts", [])
        if a["outcome"] == "loss" and not a["assisted"] and a.get("players", 1) == 1
    )


def _check_reached(directory: Path, rows: list[dict], goal: dict, places, frames, update):
    key = goal.get("key")
    # Only old, already saved goals can have a chapter key.
    order = ["play", "unit", "chapter"]
    if key in order[1:]:
        earlier = _by_key(rows, order[order.index(key) - 1])
        if earlier and earlier["status"] == "open":
            raise ValueError(f"Close {earlier['id']} first: {earlier['text']}")
        if earlier and earlier["status"] == "reached":
            session, frame = state.place(earlier["evidence"][-1])
            if any(s == session and f <= frame for s, f in places):
                raise ValueError(f"Cite a later moment than {earlier['id']} ({session}:{frame})")
    if key == "multiplayer":
        _check_multiplayer(directory, places, frames, update)
    if key == "stress":
        from .stress import validated

        state.required(update["reason"], "a summary of the probe outcomes and any findings")
        probes = validated(directory)
        spans = [span for probe in probes for span in probe.get("spans", [])]
        update["probes"] = probes
        update["attempts"] = list(dict.fromkeys(s["attempt"] for s in spans if s.get("attempt")))
        # End frames are fresh evidence. Starts may be the boot or a replay boundary.
        for span in spans:
            end = (span["session"], span["end"])
            if end not in places:
                places.append(end)
    if key == "setback" and not any(_solo_losses(directory)):
        raise ValueError("Record the unassisted failure first: campaign attempt CAMPAIGN add ... --outcome loss in solo play")
    if key == "breadth" and len(set(places)) < 2:
        raise ValueError("Cite play with at least two different choices, as two session:frame places")
    if key == "save" and not any(state.read_trace(directory, s).get("save_from") for s, _ in places):
        raise ValueError("Cite a session started with live start --save-from")


@state.transaction
def close(
    directory: Path,
    goal_id: str,
    status: str,
    *,
    at: list[str] | None = None,
    reason: str = "",
    challenge: str = "",
    finding: str | None = None,
) -> dict:
    """Close a goal as reached, not-applicable or blocked, or reopen it."""
    state.need_current(directory)
    rows = state.load(directory, "goals", [])
    goal = state.pick(rows, goal_id, "goal")
    if goal.get("key") == "inventory" and status != "open":
        raise ValueError("Use campaign route CAMPAIGN audit to check the complete inventory")
    multiplayer = goal.get("key") == "multiplayer"
    if finding is not None and not (status == "blocked" and (multiplayer or scope.is_target(goal))):
        raise ValueError("Use --finding only for a blocked route, target or multiplayer goal")
    places = state.places(directory, at)
    allow_access = status == "blocked" and finding is not None
    frames = [
        state.live_frame(
            directory, session, frame, allow_access=allow_access, allow_lifecycle=allow_access
        )
        for session, frame in places
    ]
    update = {"status": status, "reason": " ".join(reason.split()), "closed": state.now()}
    if scope.is_target(goal) or goal.get("key") == "inventory":
        scope.invalidate(rows, within=goal.get("within"))
    if status == "open":
        for name in (
            "evidence", "reason", "closed", "attempts", "challenge", "defer", "turn", "members",
            "finding", "finding_fingerprint", "probes",
        ):
            goal.pop(name, None)
        goal["status"] = "open"
        state.save(directory, "goals", rows)
        return {"ok": True, "goal": goal}
    if status not in CLOSED:
        raise ValueError(f"Use open, {', '.join(CLOSED)}")
    if goal.get("key") == "play" and status != "reached":
        raise ValueError("If the game can't be played at all, use campaign end-early and say why")
    if goal.get("key") == "stress" and status != "reached":
        raise ValueError("Check each axis or explain it with campaign stress CAMPAIGN absent, then close as reached")
    if status == "reached":
        if not places and goal.get("key") != "stress":
            raise ValueError("Say where it happened with --at session:frame")
        _check_reached(directory, rows, goal, places, frames, update)
    elif status == "not-applicable":
        if multiplayer:
            raise ValueError("This game advertises multiplayer. Reach it or document the block")
        state.required(reason, "a reason a second reviewer could check")
    elif multiplayer or finding is not None:
        from .verdicts import fingerprint

        state.required(reason, "where play stops and what was tried")
        entry = _block_finding(
            directory, state.required(finding, "a --finding ID", 1), multiplayer=multiplayer
        )
        update.update(finding=entry["id"], finding_fingerprint=fingerprint(entry))
        if not places:
            places = [(entry["session"], number) for number in entry["frames"]]
    else:
        state.required(reason, "where play stops and what was tried")
        tries = [
            a
            for a in _solo_losses(directory)
            if a["challenge"].casefold() == challenge.strip().casefold()
        ]
        if len(tries) < BLOCKED_ATTEMPTS or len({a["inputs_sha256"] for a in tries}) < 2:
            raise ValueError(
                f"Blocked needs {BLOCKED_ATTEMPTS} recorded losses at one --challenge, played in "
                f"at least two different ways. Fair losses recorded: {len(tries)}"
            )
        if len({a["approach"].casefold() for a in tries}) < 2:
            raise ValueError("Try at least two different approaches before giving up")
        update["attempts"] = [a["id"] for a in tries]
    update["evidence"] = [f"{s}:{f}" for s, f in places]
    if scope.is_target(goal):
        scope.check_evidence(directory, rows, goal, places, frames, " ".join(challenge.split()), update)
    for field in ("attempts", "challenge", "defer", "turn", "members", "finding", "finding_fingerprint", "probes"):
        goal.pop(field, None)
    goal.update(update)
    state.save(directory, "goals", rows)
    return {"ok": True, "goal": goal}


def missing(directory: Path) -> list[str]:
    rows = state.active_goals(directory)
    mode = state.load(directory, "campaign", {}).get("scope", "chapter")
    out = []
    for row in rows:
        if row.get("key") == "inventory":
            continue
        if row["status"] == "open":
            out.append(f"{row['id']} is open: {row['text']}")
        elif mode != "chapter" and row["status"] == "blocked":
            if mode == "full" and row.get("key") == "multiplayer":
                if not confirmed_block(directory, row):
                    out.append(
                        f"{row['id']} is blocked. Link a current, independently confirmed "
                        f"multiplayer finding (currently {row.get('finding') or 'none'})"
                    )
            elif mode in scope.SCOPES and scope.is_target(row) and row.get("finding"):
                if not confirmed_block(directory, row):
                    out.append(
                        f"{row['id']} is blocked. An independent reviewer must uphold "
                        f"{row['finding']} as a blocker and verify that it prevents this target."
                    )
            else:
                out.append(f"{row['id']} is blocked: {row['text']}")
    if mode in ("targeted", "targets"):
        return out
    if mode == "full":
        for kind in ("main", "ending"):
            if not any(r.get("kind") == kind and r["status"] != "not-applicable" for r in rows):
                out.append(f"Map the {kind} content with campaign route CAMPAIGN add {kind}")
        return out
    own = sum(1 for r in rows if not r.get("key"))
    if own < MIN_OWN_GOALS:
        out.append(
            f"Add {MIN_OWN_GOALS - own} more goals specific to this game (campaign goal CAMPAIGN add), "
            "such as a boss, a mode or a mission it advertises"
        )
    return out
