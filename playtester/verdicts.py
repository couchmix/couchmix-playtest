"""A second agent checks findings and goal claims, and sets each finding's severity."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
from pathlib import Path

from . import attempts, scope, state
from .batching import sample_label
from .game import FPS, ROOT
from .live import live_ticks

VERDICTS = ("upheld", "overstated", "refuted", "unclear")
# How the reviewer relates to the player. Only the first two count as a second opinion.
RELATIONS = ("other-model", "fresh-agent", "self")
SEVERITY_GUIDE = {
    "blocker": "The game crashes, freezes, or can't be continued.",
    "major": "Most players will hit it, and it spoils or stops something they came for.",
    "minor": "Noticeable, but players get past it within seconds without help.",
    "polish": "Only worth fixing once everything else is done.",
}
_FINDING = ("title", "summary", "category", "claim", "challenge", "session", "frames")
_FINDING += ("evidence_files", "repro_inputs", "source_ref", "seen_in_play", "lines")
_GOAL = ("text", "status", "reason", "evidence", "attempts")


def fingerprint(item: dict) -> str:
    keys = _FINDING if item["id"].startswith("F") else _GOAL
    if item["id"].startswith("G"):
        # Leave fingerprints of pre-scope goals unchanged.
        scoped = ("kind", "after", "requested", "counted", "challenge")
        scoped += ("targets", "target_fingerprints", "leads")
        keys += tuple(k for k in scoped if k in item)
    data = json.dumps({k: item.get(k) for k in keys}, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def standing(item: dict, rounds: list[dict]) -> dict | None:
    """The latest outside verdict, if the item still says what it said then."""
    for row in reversed(rounds):
        if row["item"] == item["id"] and row["relation"] != "self":
            return row if row["fingerprint"] == fingerprint(item) else None
    return None


def waiting(directory: Path) -> list[dict]:
    rounds = state.load(directory, "reviews", [])
    items = [f for f in state.load(directory, "findings", []) if f["status"] != "dropped"]
    items += [g for g in state.load(directory, "goals", []) if g["status"] != "open"]
    out = []
    for item in items:
        verdict = standing(item, rounds)
        # A refuted claim that was simply made again is still refuted.
        if verdict is None or verdict["verdict"] not in ("upheld", "overstated"):
            out.append(item)
    return out


def _link(path: Path, base: Path) -> str:
    return os.path.relpath(path, base)


def _facts(directory: Path) -> list[str]:
    lines = []
    for name, trace in state.sessions(directory):
        frames = trace["frames"]
        played = live_ticks(frames) / FPS
        moves = sum(1 for r in frames if r.get("source") == "live")
        text = f"- `{name}`: {moves} live moves, {played:.0f}s of live play, state {trace.get('state')}"
        if trace.get("branched_from"):
            text += f", replays {Path(trace['branched_from']['session']).name} to {trace['branched_from']['until']}"
        if trace.get("branch_drift"):
            text += " (the replay drifted from the original)"
        if trace.get("branch_reference"):
            text += f" (drift unverified, reference was a {trace['branch_reference']})"
        if trace.get("save_from"):
            text += f", continues the save from {Path(trace['save_from']).name}"
        lines.append(text)
    return lines or ["- No sessions recorded."]


@state.transaction
def packet(directory: Path) -> dict:
    """Write what a reviewer needs, without the author's severity or arguments for it."""
    state.need_current(directory)
    items = waiting(directory)
    if not items:
        return {"ok": True, "items": [], "packet": None, "note": "Nothing is waiting for review"}
    folder = directory / "reviews"
    folder.mkdir(exist_ok=True)
    number = len(list(folder.glob("packet-*.md"))) + 1
    path = folder / f"packet-{number:02}.md"
    campaign = state.load(directory, "campaign", {})
    game = campaign["game"]
    lines = [
        f"# Review packet {number}: {game['title']}",
        "",
        ("You are the second opinion. Another agent played this game and wrote these claims. "
        "Assume each one may be wrong or exaggerated until the pictures say otherwise. "
        "Open the pictures. Don't rule from the text."),
        "",
        ("For a finding, check that the evidence shows it, that it isn't intended, how easily a "
        "player gets past it, and whether a claim about difficulty is hiding under another "
        "category. For a goal, check that the cited frame shows it happening. Be strict about "
        "`not-applicable` and `blocked`."),
        "",
        "Severity, for findings you uphold or call overstated:",
        "",
        *[f"- **{k}**: {v}" for k, v in SEVERITY_GUIDE.items()],
        "",
        "Submit one verdict per item from the playtest repository:",
        "",
        "```",
        f"{ROOT / 'playtest'} campaign review {shlex.quote(str(directory))} submit ITEM \\",
        "  --reviewer NAME --relation other-model|fresh-agent --verdict upheld|overstated|refuted|unclear \\",
        '  [--severity minor] --checked "what you opened or replayed" --reason "why"',
        "```",
        "",
        ("To see more, use `./playtest live strip`, `live crop` and `live sheet` on a session, "
        "with `--out` outside this campaign so nothing in it changes. "
        "To try something, start a session outside this campaign with `live start ... --out DIR`."),
        "",
        "## What was played",
        "",
        *_facts(directory),
        "",
    ]
    mode = campaign.get("scope")
    if mode in ("full", "targets"):
        lines += [
            f"## Scope · {mode}", "", campaign["goal"], "",
            ("Match each win or visit to the requested destination. Reject menu highlights, "
            "duplicate runs counted as different content, and detours substituted for targets. "
            "Check the observation against the pictures. For numbered counts, verify distinct "
            "units in game order unless the request specifies otherwise."), "",
        ]
        if mode == "full":
            lines += [
                ("For the inventory, compare the entire list with the maps, mode and unlock "
                "screens, endings and available script. Refute omitted paths, unplayed options "
                "or unsupported exclusions, including dismissed leads. Confirm that the ending "
                "really ends the game or the defined endless run."), "",
            ]
    earlier = state.load(directory, "reviews", [])
    for item in items:
        lines += _describe(directory, folder, item, earlier)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "packet": str(path), "items": [i["id"] for i in items]}


def _describe(directory: Path, base: Path, item: dict, earlier: list[dict]) -> list[str]:
    def frame(place: str) -> str:
        session, number = state.place(place)
        row = state.read_trace(directory, session)["frames"][number]
        folder = state.session_dir(directory, session)
        label = sample_label(row)
        timing = f"({label}) · input" if label else "after"
        return f"[{place}]({_link(folder / row['file'], base)}) {timing} `{row['input']}`"

    lines = [f"## {item['id']}", ""]
    if item["id"].startswith("G"):
        lines += [f"Goal: {item['text']}", "", f"Claimed: **{item['status']}**"]
        if item.get("kind"):
            lines.append(f"- Route: {item['kind']}")
        if item.get("challenge"):
            lines.append(f"- Played: {item['challenge']}")
        if item.get("targets"):
            lines += [f"- {target}" for target in item["targets"]]
        for lead in item.get("leads", []):
            note = f" — {lead['note']}" if lead["note"] else ""
            lines.append(f"- {lead['id']} {lead['text']} ({lead['status']}){note}")
        if item.get("reason"):
            lines.append(f"- Reason given: {item['reason']}")
        lines += [f"- Shown in {frame(p)}" for p in item.get("evidence", [])]
        rows = {a["id"]: a for a in state.load(directory, "attempts", [])}
        for name in item.get("attempts", []):
            a = rows[name]
            result = f"lost to {a['cause']}" if a["outcome"] == "loss" else a["outcome"]
            place = f"{a['session']}:{a['end']}"
            shown = "" if place in item.get("evidence", []) else f" {frame(place)}"
            lines.append(
                f"- {name} · {a['challenge']}: {a['approach']}, {a['moves']} moves in "
                f"{a['seconds']}s, {result}.{shown}"
            )
    else:
        lines += [f"**{item['title']}** ({item['category']})", "", item["summary"], ""]
        seen = "Seen in play." if item.get("seen_in_play") else "Found in the game's text or code, not seen in play."
        lines.append(f"- {seen}")
        listed = set()
        if item.get("session"):
            lines += [f"- {frame(item['session'] + ':' + str(n))}" for n in item["frames"]]
            shown = state.read_trace(directory, item["session"])["frames"]
            folder = state.session_dir(directory, item["session"]).resolve()
            listed = {folder / shown[n]["file"] for n in item["frames"]}
        files = [f for f in item["evidence_files"] if (directory / f).resolve() not in listed]
        lines += [f"- [{Path(f).name}]({_link(directory / f, base)})" for f in files]
        if item["repro_inputs"]:
            lines.append(f"- Inputs: `{' → '.join(item['repro_inputs'])}`")
        if item["source_ref"]:
            lines.append(f"- Source: `{item['source_ref']}`")
        for row in state.load(directory, "script", {}).get("rows", []):
            if row["id"] in item.get("lines", []):
                lines.append(f"- {row['id']} `{row['path']}:{row['line']}`: “{row['text']}”")
        if item.get("challenge"):
            for part in attempts.assess(directory, item["challenge"]):
                lines.append(
                    f"- {part['challenge']}: {part['wins']} wins, {part['losses']} losses in "
                    f"{part['finished']} fair tries. {part['verdict']}. Causes: {part['causes'] or 'none'}"
                )
            lines.append(f"- {attempts.CAVEAT}")
    for row in earlier:
        if row["item"] == item["id"]:
            lines.append(f"- Earlier verdict by {row['reviewer']}: {row['verdict']}. {row['reason']}")
    return [*lines, ""]


@state.transaction
def submit(
    directory: Path,
    item_id: str,
    verdict: str,
    *,
    reviewer: str,
    relation: str,
    checked: str,
    reason: str,
    severity: str | None = None,
) -> dict:
    """Record a verdict and apply it. The history is never rewritten."""
    state.need_current(directory)
    if verdict not in VERDICTS:
        raise ValueError(f"Verdict must be one of {', '.join(VERDICTS)}")
    if relation not in RELATIONS:
        raise ValueError(f"Relation must be one of {', '.join(RELATIONS)}")
    finding = item_id.upper().startswith("F")
    name = "findings" if finding else "goals"
    rows = state.load(directory, name, [])
    item = state.pick(rows, item_id, "finding or goal")
    if item["status"] in ("open", "dropped"):
        raise ValueError(f"{item['id']} is {item['status']}, so there is nothing to review")
    if finding and verdict in ("upheld", "overstated") and severity not in SEVERITY_GUIDE:
        raise ValueError(f"Give your own --severity: {', '.join(SEVERITY_GUIDE)}")
    if not finding and verdict == "overstated":
        raise ValueError("A goal claim is upheld, refuted or unclear")
    rounds = state.load(directory, "reviews", [])
    row = {
        "item": item["id"],
        "verdict": verdict,
        "severity": severity if finding and verdict in ("upheld", "overstated") else None,
        "author_severity": item.get("author_severity"),
        "reviewer": state.required(reviewer, "who is reviewing", 1),
        "relation": relation,
        "checked": state.required(checked, "what you opened or replayed"),
        "reason": state.required(reason, "a reason"),
        "fingerprint": fingerprint(item),
        "at": state.now(),
    }
    rounds.append(row)
    if relation != "self":
        if finding and verdict in ("upheld", "overstated"):
            item.update(status="confirmed", severity=severity, reviewed_by=row["reviewer"])
        elif finding and verdict == "refuted":
            item.update(status="dropped", reviewed_by=row["reviewer"])
        elif finding:
            item["status"] = "hypothesis"
        elif verdict == "refuted":
            row["claim"] = {k: item.get(k) for k in _GOAL}
            if scope.is_target(item) or item.get("key") == "inventory":
                scope.invalidate(rows)
            for key in ("evidence", "reason", "closed", "attempts", "challenge"):
                item.pop(key, None)
            item["status"] = "open"
        item["updated"] = state.now()
    state.save(directory, "reviews", rounds)
    state.save(directory, name, rows)
    note = None
    if relation == "self":
        note = "Recorded, but a self-review doesn't count as a second opinion"
    return {"ok": True, "review": row, "item": item, "note": note, "waiting": [i["id"] for i in waiting(directory)]}


def missing(directory: Path) -> list[str]:
    items = waiting(directory)
    if not items:
        return []
    names = ", ".join(i["id"] for i in items)
    return [f"A second agent still has to review {names} (campaign review packet)"]
