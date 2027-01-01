"""What the player still has to do. Goals decide when a campaign may end."""

from __future__ import annotations

from pathlib import Path

from . import scope, state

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


def _check_reached(directory: Path, rows: list[dict], goal: dict, places: list[tuple[str, int]]):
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
    if key == "setback" and not any(
        a["outcome"] == "loss" and not a["assisted"] for a in state.load(directory, "attempts", [])
    ):
        raise ValueError("Record the unassisted failure first: campaign attempt add ... --outcome loss")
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
) -> dict:
    """Close a goal as reached, not-applicable or blocked, or reopen it."""
    state.need_current(directory)
    rows = state.load(directory, "goals", [])
    goal = state.pick(rows, goal_id, "goal")
    if goal.get("key") == "inventory" and status != "open":
        raise ValueError("Use campaign route audit to check the complete inventory")
    places = state.places(directory, at)
    frames = [state.live_frame(directory, session, frame) for session, frame in places]
    update = {"status": status, "reason": " ".join(reason.split()), "closed": state.now()}
    if scope.is_target(goal) or goal.get("key") == "inventory":
        scope.invalidate(rows, within=goal.get("within"))
    if status == "open":
        for name in ("evidence", "reason", "closed", "attempts", "challenge", "defer", "turn", "members"):
            goal.pop(name, None)
        goal["status"] = "open"
        state.save(directory, "goals", rows)
        return {"ok": True, "goal": goal}
    if status not in CLOSED:
        raise ValueError(f"Use open, {', '.join(CLOSED)}")
    if goal.get("key") == "play" and status != "reached":
        raise ValueError("If the game can't be played at all, use campaign end-early and say why")
    if status == "reached":
        if not places:
            raise ValueError("Say where it happened with --at session:frame")
        _check_reached(directory, rows, goal, places)
    elif status == "not-applicable":
        state.required(reason, "a reason a second reviewer could check")
    else:
        state.required(reason, "where play stops and what was tried")
        tries = [
            a
            for a in state.load(directory, "attempts", [])
            if a["challenge"].casefold() == challenge.strip().casefold() and a["outcome"] == "loss" and not a["assisted"]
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
    for field in ("attempts", "challenge", "defer", "turn", "members"):
        goal.pop(field, None)
    goal.update(update)
    state.save(directory, "goals", rows)
    return {"ok": True, "goal": goal}


def missing(directory: Path) -> list[str]:
    rows = state.active_goals(directory)
    mode = state.load(directory, "campaign", {}).get("scope", "chapter")
    out = [
        f"{r['id']} is {r['status']}: {r['text']}" for r in rows
        if r.get("key") != "inventory"
        and (r["status"] == "open" or (mode != "chapter" and r["status"] == "blocked"))
    ]
    if mode in ("targeted", "targets"):
        return out
    if mode == "full":
        for kind in ("main", "ending"):
            if not any(r.get("kind") == kind and r["status"] != "not-applicable" for r in rows):
                out.append(f"Map the {kind} content with campaign route add {kind}")
        return out
    own = sum(1 for r in rows if not r.get("key"))
    if own < MIN_OWN_GOALS:
        out.append(
            f"Add {MIN_OWN_GOALS - own} more goals specific to this game (campaign goal add), "
            "such as a boss, a mode or a mission it advertises"
        )
    return out
