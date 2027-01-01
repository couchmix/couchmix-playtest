"""Translate a player's request into durable, independently checkable goals."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import roster, state

SCOPES = ("full", "targeted")
KINDS = ("main", "side", "mode", "choice", "system", "ending")
FULL_GOAL = "Play through the entire game, check every route and ending, and account for gaps."
INVENTORY = "Check the route against the game's maps, menus, unlocks, endings and available text."
TARGET_INVENTORY = "Check for missed content and review the evidence inside the requested boundaries."


def select(*, scope=None, levels=(), rooms=(), missions=(), focus=(), targets=(), count=None, unit=None):
    """Named destinations and counts are different: three levels needn't include Level 3."""
    requests = []
    seen = set()
    for noun, names in (
        ("level", levels),
        ("room", rooms),
        ("mission", missions),
        ("focus", focus),
        ("boundary", targets),
    ):
        if names is not None and (
            not isinstance(names, (list, tuple)) or any(not isinstance(n, str) for n in names)
        ):
            raise ValueError(f"Give {noun} names as an array of strings")
        for value in names or ():
            name = state.required(value, f"a {noun} name", 1)
            label = name if noun in ("focus", "boundary") else f"{noun.title()} {name}"
            if label.casefold() in seen:
                raise ValueError(f"Duplicate target: {label}")
            seen.add(label.casefold())
            requests.append({"requested": noun, "text": label})
    if count is not None:
        if type(count) is not int or count < 1:
            raise ValueError("--count needs a positive integer")
        noun = state.required(
            unit if unit is not None else "level", "a singular unit name", 1
        ).lower()
        for n in range(1, count + 1):
            requests.append(
                {"requested": noun, "text": f"Distinct {noun} {n} of {count}", "counted": True}
            )
    elif unit is not None:
        raise ValueError("Use --unit with --count")
    if scope is None:
        scope = "targeted" if requests else "full"
    if scope not in SCOPES:
        raise ValueError(f"Choose a scope: {', '.join(SCOPES)}")
    if (scope == "targeted") != bool(requests):
        raise ValueError(
            "Use --scope targeted with a selector such as --target, or omit --scope and supply selectors"
        )
    return scope, requests


def append_inventory(rows, text=INVENTORY):
    rows.append(
        {"id": state.next_id(rows, "G"), "key": "inventory", "text": text, "status": "open"}
    )


def _append_multiplayer(rows: list[dict], players: int):
    maximum = roster.local_limit(players)
    if maximum < 2 or any(g.get("key") == "multiplayer" for g in rows):
        return
    text = "Finish a unit with two players. Show each pad controlling its own actor"
    text += f" at 2P and {maximum}P." if maximum > 2 else "."
    text += " Tag independent moves with --stage play. Check the HUD, viewports and FPS."
    rows.append(
        {"id": state.next_id(rows, "G"), "key": "multiplayer", "text": text, "status": "open"}
    )


def _append_stress(rows: list[dict]):
    if any(g.get("key") == "stress" for g in rows):
        return
    text = (
        "Stress-test mechanics, boundaries and progression from named saves or live play. "
        "Ignore a core mechanic or hold one input, try a shortcut or unusual transition, "
        "and compare outcomes across upgrades or choices. Record each with campaign stress."
    )
    rows.append({"id": state.next_id(rows, "G"), "key": "stress", "text": text, "status": "open"})


def initial(seed: list[dict], scope: str, requests: list[dict], *, players: int = 1) -> list[dict]:
    if scope == "targeted":
        seed = seed[:1]
        seed[0]["text"] = "Interact with the requested content in the live game."
        for i, request in enumerate(requests, 2):
            seed.append({"id": f"G{i:02}", "key": None, "status": "open", **request})
    append_inventory(seed, TARGET_INVENTORY if scope == "targeted" else INVENTORY)
    if scope == "full":
        _append_multiplayer(seed, players)
        _append_stress(seed)
    return seed


def _inventory(rows):
    return next((g for g in rows if g.get("key") == "inventory"), None)


def is_target(goal):
    """Expanding a campaign keeps its original requests alongside the route."""
    return bool(goal.get("kind") or goal.get("requested"))


def lead_claims(notebook):
    return [
        {key: lead.get(key, "") for key in ("id", "text", "status", "note")}
        for lead in notebook.get("leads", [])
    ]


def invalidate(rows, *, within=None):
    """A new discovery or changed claim reopens the inventory and its containing request."""
    if within:
        parent = state.pick(rows, within, "requested target")
        if parent.get("requested") and parent["status"] == "reached":
            for key in ("reason", "closed", "evidence", "challenge", "members", "attempts"):
                parent.pop(key, None)
            parent["status"] = "open"
    item = _inventory(rows)
    if item:
        for key in (
            "reason", "closed", "evidence", "targets", "target_fingerprints", "leads",
            "critique_fingerprint",
        ):
            item.pop(key, None)
        item["status"] = "open"


def _route(directory):
    state.need_current(directory)
    mode = state.load(directory, "campaign", {}).get("scope")
    if mode not in SCOPES:
        raise ValueError("For a legacy campaign, use campaign expand to map the whole game")
    return mode, state.load(directory, "goals", [])


@state.transaction
def expand(directory: Path) -> dict:
    """Extend a narrower run without discarding saves, evidence or reviews."""
    from . import impressions

    state.need_current(directory)
    campaign = state.load(directory, "campaign", {})
    if campaign.get("scope") == "full":
        raise ValueError("Already a full-game campaign")
    from .goals import seed

    rows = state.load(directory, "goals", [])
    # Keep historical IDs and reviewed claims. An old chapter milestone has no bearing
    # on Full completion. Its record stays available alongside the original request.
    if old := next((r for r in rows if r.get("key") == "chapter"), None):
        campaign["previous_chapter_goal"] = old
        rows.remove(old)
    for goal in seed():
        if not any(r.get("key") == goal["key"] for r in rows):
            rows.append({**goal, "id": state.next_id(rows, "G")})
    if inventory := _inventory(rows):
        invalidate(rows)
        inventory["text"] = INVENTORY
    else:
        append_inventory(rows)
    _append_multiplayer(rows, campaign["game"].get("players", 1))
    _append_stress(rows)
    gap = state.blind_ended(directory, campaign) and not impressions.has_original(directory)
    campaign.update(
        scope="full",
        previous_goal=campaign.get("goal"),
        goal=FULL_GOAL,
        updated=state.now(),
        require_blind_impression=not gap,
    )
    if gap:
        campaign["blind_impression_gap"] = (
            "Expanded to Full after critique began without an original blind first impression."
        )
    phase = campaign["phase"]
    if phase in ("done", "stopped-early"):
        phase = "critique" if (directory / "script.json").exists() else "deep-explore"
    state.set_phase(directory, campaign, phase)
    state.save(directory, "goals", rows)
    state.save(directory, "campaign", campaign)
    return {
        "ok": True,
        "scope": "full",
        "phase": campaign["phase"],
        "next": "Map all remaining routes with campaign route CAMPAIGN add",
        **(
            {
                "note": campaign["blind_impression_gap"]
                + " Ask a new observer to check an unfamiliar screen with --fresh-eyes."
            }
            if gap
            else {}
        ),
    }


@state.transaction
def add(
    directory: Path, kind: str, names: list[str], after: str | None = None, *, within=None
) -> dict:
    mode, rows = _route(directory)
    if mode == "targeted" or within:
        requests = [g for g in rows if g.get("requested")]
        if not requests:
            raise ValueError("--within requires a requested target. Omit it for a Full route")
        if not within and len(requests) == 1:
            within = requests[0]["id"]
        if not within or not state.pick(rows, within, "requested target").get("requested"):
            raise ValueError("Choose the requested target for this discovery with --within G02")
        within = within.upper()
    if kind not in KINDS or not names:
        raise ValueError(f"Give names and a kind: {', '.join(KINDS)}")
    if after:
        parent = state.pick(rows, after, "prerequisite")
        if not parent.get("kind"):
            raise ValueError("--after must name an earlier route target")
        after = parent["id"]
    added = []
    for name in names:
        text = state.required(name, "the name shown in the game", 1)
        if any(
            r.get("kind") == kind and r.get("within") == within
            and r["text"].casefold() == text.casefold() for r in rows
        ):
            raise ValueError(f"Already on the route: {text}")
        row = {
            "id": state.next_id(rows, "G"),
            "key": None,
            "kind": kind,
            "text": text,
            "status": "open",
        }
        if within:
            row["within"] = within
        if after:
            row["after"] = after
        rows.append(row)
        added.append(row)
    invalidate(rows, within=within)
    state.save(directory, "goals", rows)
    return {"ok": True, "added": added}


@state.transaction
def defer(directory: Path, goal_id: str, note: str) -> dict:
    """Move a stuck target behind other playable ones. Repeated deferrals rotate fairly."""
    state.need_current(directory)
    rows = state.load(directory, "goals", [])
    item = state.pick(rows, goal_id, "goal")
    if item["status"] not in ("open", "blocked") or not is_target(item):
        raise ValueError("Defer an open or blocked route or requested target")
    item["defer"] = state.required(note, "where to retry and what to change")
    item["turn"] = 1 + max((r.get("turn", 0) for r in rows), default=0)
    state.save(directory, "goals", rows)
    return {"ok": True, "goal": item}


def pending(rows, directory=None):
    """Follow available content first, then return to deferred and blocked targets."""
    from .goals import confirmed_block

    # A verified block lets us investigate dependents. It never gives them
    # credit or satisfies the prerequisite for claiming a win in check_evidence.
    resolved = {
        g["id"] for g in rows
        if g["status"] in ("reached", "not-applicable")
        or (directory and is_target(g) and confirmed_block(directory, g))
    }
    parents = {
        g["within"] for g in rows
        if g.get("within") and g["id"] not in resolved
    }
    ready = [
        g
        for g in rows
        if is_target(g)
        and g["status"] in ("open", "blocked")
        and g["id"] not in resolved
        and g["id"] not in parents
        and (not g.get("after") or g["after"] in resolved)
    ]
    return sorted(
        ready, key=lambda g: (bool(g.get("turn") or g["status"] == "blocked"), g.get("turn", 0))
    )


def summary(rows, directory: Path | None = None):
    from .goals import confirmed_block

    counts = {k: dict.fromkeys(("open", "reached", "blocked", "not-applicable"), 0) for k in KINDS}
    for g in rows:
        if g.get("kind"):
            counts[g["kind"]][g["status"]] += 1
    audit = _inventory(rows)
    audited = bool(audit and audit["status"] == "reached")
    if audited and directory is not None and audit.get("critique_fingerprint"):
        audited = audit["critique_fingerprint"] == critique_fingerprint(directory)
    if audited and directory is not None:
        audited = all(
            confirmed_block(directory, g)
            for g in rows if is_target(g) and g["status"] == "blocked" and g.get("finding")
        )
    return {"counts": counts, "audited": audited}


def _check_name(item, challenge):
    """Reject explicit conflicts. A title like 'River' may still be Level 4 on the map."""
    noun = item.get("requested")
    if item.get("counted") or noun not in ("level", "mission", "room"):
        return
    wanted = item["text"].casefold().removeprefix(noun + " ")
    actual = challenge.casefold()
    # A bare number or explicit label is checkable. The first word of a title
    # ("24 Hours to Live") or part of a compound ID ("2-1") isn't an ordinal.
    number = re.match(rf"^{noun} #?(\d+)(?:$|\s|:\s)", actual)
    if not number:
        number = re.match(r"^(\d+)(?:$|:\s)", actual)
    if number and wanted.isdecimal() and int(number[1]) != int(wanted):
        raise ValueError(f"{challenge} doesn't match {item['text']}")
    letter = re.match(rf"^{noun} ([a-z])(?:$|\s|:\s)", actual)
    if letter and re.fullmatch("[a-z]", wanted) and letter[1] != wanted:
        raise ValueError(f"{challenge} doesn't match {item['text']}")


def play_frame(frame, *, include_result=False):
    """Stage tags are optional and game-specific. Probes also record live, untagged moves."""
    stage = (frame.get("stage_before") or "").strip().casefold()
    return (
        frame.get("source") == "live"
        and stage not in ("menu", "transition", "loading", "access")
        and (include_result or stage != "result")
    )


def check_evidence(directory, rows, item, places, frames, challenge, update):
    """Only live evidence for the requested game counts. Reviewers check screen meaning."""
    status = update["status"]
    if status == "blocked":
        return
    if item.get("requested") and status != "reached":
        raise ValueError("A requested target can't be skipped. Leave it open or report the block")
    if not places:
        raise ValueError("Cite live evidence with --at session:frame")
    if status != "reached":
        return
    if item.get("after") and state.pick(rows, item["after"], "prerequisite")["status"] in (
        "open",
        "blocked",
    ):
        raise ValueError(f"Resolve {item['after']} first")
    members = [g for g in rows if g.get("within") == item["id"]]
    request = None if item.get("counted") else item.get("requested")
    if request == "boundary" or members:
        from .verdicts import fingerprint

        if request == "boundary" and not any(g["status"] == "reached" for g in members):
            raise ValueError(
                f"Discover and play the content first with campaign route CAMPAIGN add ... --within {item['id']}"
            )
        if any(g["status"] in ("open", "blocked") for g in members):
            raise ValueError(f"Finish the discoveries within {item['id']} first")
        update["members"] = {g["id"]: fingerprint(g) for g in members}
    menus_count = item.get("kind") == "system" or request in ("focus", "boundary")
    fresh = {
        location
        for location, frame in zip(update["evidence"], frames, strict=True)
        if menus_count or play_frame(frame, include_result=True)
    }
    if not fresh:
        raise ValueError(
            "Cite actual play, e.g. --stage play, combat, dialogue or result. "
            "If a menu shows the outcome, keep it and add --at for a gameplay frame as well."
        )
    if item.get("requested"):
        state.required(update["reason"], "a --reason describing what happened at this target")
    if item.get("kind") == "main" or item.get("requested") in ("level", "mission"):
        matches = [
            a
            for a in state.load(directory, "attempts", [])
            if (a["session"], a["end"]) in places
            and a["outcome"] in ("win", "score")
            and not a["assisted"]
        ]
        if len(matches) != 1:
            raise ValueError(
                "Cite the end frame of one unassisted win or score for this challenge. "
                "Use separate goals for distinct wins. Check campaign attempt CAMPAIGN list for end frames."
            )
        attempt = matches[0]
        trace = state.read_trace(directory, attempt["session"])
        moves = trace["frames"][attempt["start"] + 1 : attempt["end"] + 1]
        if not any(play_frame(r) for r in moves):
            raise ValueError("Record live gameplay in the attempt, e.g. --stage play or combat")
        if challenge and challenge.casefold() != attempt["challenge"].casefold():
            raise ValueError("The challenge must match the recorded attempt")
        challenge = attempt["challenge"]
        update["attempts"] = [attempt["id"]]
    if item.get("counted"):
        challenge = state.required(challenge, "the distinct on-screen name with --challenge", 1)
    if challenge:
        _check_name(item, challenge)
        update["challenge"] = challenge
    # Several goals may share a map or other context, but each new goal needs
    # at least one qualifying moment not already cited for any of its peers.
    group = "kind" if item.get("kind") else "requested"
    peers = []
    for other in rows:
        if other is item or other["status"] != "reached" or other.get(group) != item[group]:
            continue
        if challenge and challenge.casefold() == other.get("challenge", "").casefold():
            message = f"{other['id']} already counts {challenge}."
            if item.get("requested") and not item.get("counted"):
                raise ValueError(f"{message} It doesn't match {item['text']}")
            raise ValueError(f"{message} Play a different one")
        if fresh.intersection(other.get("evidence", [])):
            peers.append(other["id"])
            fresh.difference_update(other["evidence"])
    if not fresh:
        raise ValueError(f"Cite a different moment than {', '.join(peers)}")


def critique_fingerprint(directory: Path) -> str:
    """Tie a scoped coverage claim to what the reviewer can inspect. Human votes are separate."""
    evidence = {
        "looks": state.load(directory, "looks", []),
        "script": state.load(directory, "script", None),
        "moments": [
            {k: v for k, v in m.items() if k != "answers"}
            for m in state.load(directory, "moments", [])
        ],
    }
    # Keep earlier audits valid when no new evidence has been recorded.
    if impressions := state.load(directory, "impressions", []):
        evidence["impressions"] = impressions
    if probes := state.load(directory, "stress", []):
        evidence["stress"] = probes
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def save_critique(directory: Path, name: str, data) -> None:
    """Reopen the audit when the evidence a reviewer would see changes."""
    state.save(directory, name, data)
    if state.load(directory, "campaign", {}).get("scope") not in SCOPES:
        return
    rows = state.load(directory, "goals", [])
    item = _inventory(rows)
    if item and item["status"] == "reached" and (
        name in ("impressions", "stress")
        or (name == "looks" and data and data[-1]["surface"] == "audio")
        or not summary(rows, directory)["audited"]
    ):
        invalidate(rows)
        item["reason"] = "Evidence changed since the last check."
        state.save(directory, "goals", rows)


@state.transaction
def audit(directory: Path, *, at: list[str], reason: str, absent: dict[str, str]) -> dict:
    """The final cross-check is itself reviewed. New discoveries invalidate it."""
    from . import craft, goals, impressions, story, verdicts

    mode, rows = _route(directory)
    if pending := impressions.missing(directory):
        raise ValueError(pending[0])
    if mode == "full" and story.missing(directory):
        raise ValueError("Read the extracted script before the final inventory check")
    targets = [g for g in rows if is_target(g)]
    if any(
        g["status"] == "open" or (g["status"] == "blocked" and not goals.confirmed_block(directory, g))
        for g in targets
    ):
        raise ValueError(
            "Finish all known route targets and requests before the inventory check. "
            "A blocker needs independent approval of both the finding and the blocked goal."
        )
    leads = lead_claims(state.load(directory, "notebook", {}))
    for lead in leads:
        if lead["status"] == "open":
            raise ValueError(f"Resolve open lead {lead['id']} before the inventory check")
        if lead["status"] == "wontfix":
            state.required(lead["note"], f"a reason for dismissing {lead['id']} with --lead-note")
    if mode == "targeted":
        if not any(g.get("requested") and g["status"] in ("reached", "blocked") for g in targets):
            raise ValueError("Reach the requested content before the inventory check")
        if absent:
            raise ValueError("Only Full needs --absent explanations for whole-game categories")
        if missing := craft.missing(directory):
            raise ValueError(missing[0])
        if (directory / "script.json").is_file() and story.missing(directory):
            raise ValueError("Read the relevant script or explain which lines are outside the target")
        reason = state.required(reason, "how you checked the requested content for omissions")
    else:
        # A verified obstruction is a known gap. Never label its kind absent.
        have = {g["kind"] for g in targets if g.get("kind") and g["status"] in ("reached", "blocked")}
        if not {"main", "ending"} <= have:
            raise ValueError(
                "Reach main play and an ending, or a full run and its result in an endless game"
            )
        missing = set(KINDS) - have
        if set(absent) != missing:
            raise ValueError(
                "Explain exactly these absent kinds with --absent kind=why: "
                + (", ".join(sorted(missing)) or "none")
            )
        reason = state.required(reason, "how you checked for overlooked content")
        for k, why in sorted(absent.items()):
            reason += f" No {k}: {state.required(why, 'why this kind is absent')}."
    places = state.places(directory, at)
    if not places:
        raise ValueError("Cite the screens you checked with --at session:frame")
    for session, frame in places:
        state.live_frame(directory, session, frame)
    item = _inventory(rows)
    item.update(
        status="reached",
        reason=reason,
        evidence=[f"{s}:{f}" for s, f in places],
        targets=[
            f"{g['id']} {g.get('kind') or 'requested'} · {g['text']} ({g['status']})"
            for g in targets
        ],
        # The list can look identical even after a reviewer refuted a win and it was replayed.
        target_fingerprints={g["id"]: verdicts.fingerprint(g) for g in targets},
        leads=leads,
        closed=state.now(),
    )
    if mode == "targeted" or any((directory / f"{name}.json").exists() for name in ("impressions", "stress", "looks")):
        item["critique_fingerprint"] = critique_fingerprint(directory)
    state.save(directory, "goals", rows)
    return {"ok": True, "goal": item}
