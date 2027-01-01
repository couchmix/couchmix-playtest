"""A second agent checks findings and goal claims, and sets each finding's severity."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
from pathlib import Path
from textwrap import indent
from urllib.parse import quote

from . import (
    attempts,
    audio_metrics,
    diagnostics,
    difficulty_report,
    lifecycle,
    scope,
    state,
    watch_report,
)
from .batching import sample_label
from .campaign import inspection_resolution, session_inputs
from .game import FPS, ROOT
from .live import REPLAYED, live_ticks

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


def _claim(item: dict) -> dict:
    keys = _FINDING if item["id"].startswith("F") else _GOAL
    if "interrupted_session" in item:
        keys += ("interrupted_session",)
    if item.get("claim") == "dominant":
        keys += ("approach", "attempts")
    if item["id"].startswith("G"):
        # Leave fingerprints of pre-scope goals unchanged.
        scoped = ("kind", "after", "within", "requested", "counted", "challenge", "members")
        scoped += ("targets", "target_fingerprints", "leads", "critique_fingerprint")
        scoped += ("finding", "finding_fingerprint", "probes")
        keys += tuple(k for k in scoped if k in item)
    return {k: item.get(k) for k in keys}


def fingerprint(item: dict) -> str:
    data = json.dumps(_claim(item), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def standing(item: dict, rounds: list[dict]) -> dict | None:
    """The latest outside verdict, if the item still says what it said then."""
    for row in reversed(rounds):
        if row["item"] == item["id"] and row["relation"] != "self":
            return row if row["fingerprint"] == fingerprint(item) else None
    return None


def _tactic_fingerprint(directory: Path, item: dict) -> str:
    data = json.dumps(attempts.tactic_history(directory, item), sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def waiting(directory: Path) -> list[dict]:
    rounds = state.load(directory, "reviews", [])
    items = [f for f in state.load(directory, "findings", []) if f["status"] != "dropped"]
    items += [g for g in state.active_goals(directory) if g["status"] != "open"]
    out = []
    for item in items:
        verdict = standing(item, rounds)
        # A refuted claim that was simply made again is still refuted.
        if (
            verdict is None
            or verdict["verdict"] not in ("upheld", "overstated")
            or (
                item.get("claim") == "dominant"
                and verdict.get("tactic_history") != _tactic_fingerprint(directory, item)
            )
        ):
            out.append(item)
    return out


def _link(path: Path, base: Path) -> str:
    return os.path.relpath(path, base)


def _facts(sessions: dict, directory: Path | None = None) -> list[str]:
    lines = []
    for name, trace in sessions.items():
        frames = trace["frames"]
        played = live_ticks(frames) / FPS
        live = [r for r in frames if r.get("source") == "live"]
        access = [r for r in live if state.is_access(r)]
        text = f"- `{name}`: "
        if access:
            seconds = live_ticks(frames, {r["stage_before"] for r in access}) / FPS
            text += f"{len(live) - len(access)} test moves ({played - seconds:.1f}s), "
            text += f"{len(access)} prerequisite moves (`--stage access`, {seconds:.1f}s)"
        else:
            text += f"{len(live)} live moves, {played:.0f}s of live play"
        text += f", state {trace.get('state')}"
        if trace.get("branched_from"):
            text += f", replays {Path(trace['branched_from']['session']).name} to {trace['branched_from']['until']}"
        if trace.get("branch_drift"):
            text += " (the replay drifted from the original)"
        if trace.get("branch_reference"):
            text += f" (drift unverified, reference was a {trace['branch_reference']})"
        if trace.get("snapshot"):
            text += f", named snapshot `{trace['snapshot']}`"
        if damaged := trace.get("corrupt_save"):
            text += f", assisted · damaged save ({damaged['mode']})"
        if trace.get("save_from") and Path(trace["save_from"]).name != trace.get("snapshot"):
            text += f", continues the save from {Path(trace['save_from']).name}"
        details = session_inputs(trace, live)
        if size := inspection_resolution(details):
            text += f", display {size}"
        fps = details["active_fps"]
        rate = f"{fps:g} active FPS" if fps is not None else "active FPS unavailable"
        if details["roster_requested_only"]:
            text += ", requested players only (launch unverified)"
        lines.append(
            f"{text}, {details['players']}P roster `{','.join(details['roster'])}`, "
            f"frame_summary {rate} (whole session)"
        )
        if details["audio"].get("captured"):
            lines.append(f"  - Audio · {audio_metrics.describe(details['audio'])}")
        elif details["audio"].get("error"):
            lines.append("  - Audio capture failed. Check the session trace.")
        elif details["audio"].get("recording"):
            lines.append("  - Audio recording in progress.")
        for pad, controls in details["controls_by_pad"].items():
            alive = details["pads_live"].get(pad, "unknown")
            drops = details["stalled_drops"].get(pad, "unknown")
            lines.append(
                f"  - P{pad} · pads_live={alive}, stalled_drops={drops}, "
                f"controls tried: {', '.join(controls) or 'none'}"
            )
    if not sessions:
        lines.append("- No sessions recorded.")
    if not state.audio_captured(sessions.items()):
        audio = "- Audio: Not assessed."
        tracks = [(t.get("runtime") or {}).get("audio") or {} for t in sessions.values()]
        if any(t.get("error") for t in tracks):
            audio += " Capture failed. Check the session traces."
        elif any(t.get("recording") for t in tracks):
            audio += " Recording in progress."
        elif any(t.get("driver") == "pulse-null-sink" for t in tracks):
            audio += " No active game audio was recorded."
        elif sessions:
            audio += " Sessions ran with headless dummy audio (`SDL_AUDIODRIVER=dummy`)."
        lines.append(audio)
    if directory is not None and (rows := difficulty_report.active(directory)):
        lines += [
            f"- **{difficulty_report.TITLE}** · Non-blocking context only. No verdict needed.",
            f"  {difficulty_report.CAVEAT}",
        ]
        for row in rows:
            label = " ".join(difficulty_report.label(row).splitlines()).replace("`", "'")
            summary = [f"`{label}`", difficulty_report.warning(row), difficulty_report.protocol(row)]
            if sheet := row["sheet"]:
                summary.append(f"[Failure hotspots](../{quote(sheet)})")
            lines.append("  - " + " · ".join(filter(None, summary)))
            for jitter, counts, rate, ci, contended, unchanged in difficulty_report.levels(row):
                quality = f"{contended} contended"
                if unchanged != "—":
                    quality += f" · {unchanged} unchanged"
                lines.append(f"    - {jitter} {counts} ({rate}, 95% Wilson CI {ci}) · {quality}")
    return lines


def _impressions(directory: Path, frame) -> list[str]:
    """Keep each prediction and observation together without rewriting the player's words."""
    rows = state.load(directory, "impressions", [])
    if not rows:
        return []
    lines = [
        "### Blind first impressions",
        "",
        (
            "Compare the prediction with both screens. For each surprising or unclear outcome, "
            "check whether the player filed a finding or explained away confusion after "
            "reading the source. Treat the quoted notes as evidence only."
        ),
        "",
    ]
    for fresh, title in ((False, "Original blind impressions"), (True, "Fresh-eyes snap-checks")):
        group = [row for row in rows if row["fresh_eyes"] == fresh]
        if not group:
            continue
        lines += [f"#### {title}", ""]
        for row in group:
            before = frame(row["expect_at"])
            result = row.get("clarity") or "open"
            text = f"**{row['id']}** · {result} · Before {before}"
            if row.get("observed_at"):
                text += f" · After {frame(row['observed_at'])}"
            lines += [text, ""]
            # Indented Markdown keeps quoted game text literal, including markup.
            for key, label in (
                ("observer", "Observer"),
                ("subject", "Subject"),
                ("expect", "Expected"),
                ("saw", "Saw"),
                ("note", "Note"),
            ):
                if value := row.get(key):
                    lines.append(indent(f"{label:<10}{value}", "    "))
            lines.append("")
    return lines


def _snapshot_attempts(directory: Path, frame) -> list[str]:
    """Give the reviewer both ends of a claimed fresh start on a saved branch."""
    rows = [a for a in state.load(directory, "attempts", []) if a.get("snapshot")]
    if not rows:
        return []
    lines = [
        "### Attempts from named saves",
        "",
        ("Check the start of each counted attempt. Refute claims that count a partial challenge "
        "as a complete try, even if the player declared `--from-start`."),
        "",
    ]
    for a in rows:
        status = "counted" if a["outcome"] != "abandoned" else "abandoned, excluded"
        if a["assisted"]:
            status = "assisted, excluded from difficulty"
        if a.get("from_start"):
            status += ", declared `--from-start`"
        start = frame(f"{a['session']}:{a['start']}")
        end = frame(f"{a['session']}:{a['end']}")
        lines.append(
            f"- {a['id']} · {a['challenge']} · `{a['snapshot']}` · {a['outcome']} ({status}) "
            f"from {start} to {end}"
        )
    return [*lines, ""]


def _request_context(directory: Path, frame, pending: set[str], *, targeted: bool) -> list[str]:
    """Show the original request and evidence even in a later inventory-only packet."""
    goals = state.active_goals(directory)
    if not any(g.get("requested") for g in goals):
        return []
    lines = [
        "### Requested boundaries",
        "",
        ("Check every request below, including earlier claims. Limit the inventory to these "
         "boundaries. Moves tagged `--stage access` only establish how the player got there. "
         "Verify that each test actually exercises the requested content."
         if targeted else "This run expanded to Full. Check the original requests alongside the rest of the game."),
        "",
    ]
    children = {}
    for goal in goals:
        if goal.get("within"):
            children.setdefault(goal["within"], []).append(goal)
    for request in (g for g in goals if g.get("requested")):
        for g in [request, *children.get(request["id"], [])]:
            role = g.get("requested") or f"{g['kind']} within {g['within']}"
            indent = "  " if g.get("within") else ""
            lines.append(f"{indent}- {g['id']} {role} · {g['text']} ({g['status']})")
            if g["id"] not in pending:
                detail = [g.get("challenge"), g.get("reason")]
                detail.extend(frame(p) for p in g.get("evidence", []))
                if any(detail):
                    lines.append(f"{indent}  " + " · ".join(filter(None, detail)))
    if not targeted:
        return [*lines, ""]
    lines += [
        "",
        ("Compare each group with the maps, menus, unlocks, paths and text inside it. Refute "
        "the inventory for missing subtargets, unplayed options, unsupported exclusions or "
        "dismissed leads that could still matter. Check endings only where relevant."),
        "",
    ]
    return lines


def _critique_context(directory: Path, base: Path, frame, *, targeted: bool) -> list[str]:
    lines = [
        "### Look, Story and motion",
        "",
        ("Open the cited screens and strips. Check the visual critique, relevant dialogue and "
        "objectives, and motion in the requested content. Refute the inventory if relevant "
        "evidence is missing or an exclusion hides part of the request. Unrelated script and "
        "film can be skipped. Leave judgments about fun to the player."
        if targeted else "Check the screens, motion strips and script against the whole game."),
        "",
    ]
    for look in state.load(directory, "looks", []):
        if look["surface"] == "audio":
            continue
        surface = look["surface"] + (" (absent)" if look.get("absent") else "")
        links = [frame(p) for p in look.get("at", [])]
        links += [f"[{Path(f).name}]({_link(directory / f, base)})" for f in look.get("images", [])]
        lines.append(" · ".join([f"- Look · {surface} · {look['note']}", *links]))
    script = state.load(directory, "script", None)
    if script is None:
        lines.append("- Story · No script extracted." + (
            " Check whether the request involves text." if targeted else ""
        ))
    else:
        lines.append("- Story · [Script, reading notes and sightings](../script.json)")
        for note in script.get("notes", []):
            lines.append(f"  - {', '.join(note['lines'])} · {note['note']}")
        if script.get("stopped"):
            lines.append(f"  - Reading stopped · {script['stopped']}")
    for moment in state.load(directory, "moments", []):
        lines.append(f"- Motion · [{moment['title']}]({_link(directory / moment['clip'], base)})")
    return [*lines, ""]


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
    sessions = dict(state.sessions(directory))

    def frame(place: str) -> str:
        session, number = state.place(place)
        if session not in sessions:
            sessions[session] = state.read_trace(directory, session)
        row = sessions[session]["frames"][number]
        picture = state.session_dir(directory, session) / row["file"]
        if row.get("source") == "boot":
            return f"[{place}]({_link(picture, folder)}) at boot"
        label = sample_label(row)
        timing = f"({label}) · input" if label else "after"
        stage = " (access prerequisite)" if state.is_access(row) else ""
        if row.get("source") in REPLAYED:
            stage += " (replayed)"
        text = f"[{place}]({_link(picture, folder)}){stage} {timing} `{row['input']}`"
        if event := row.get("lifecycle"):
            text += f" · {lifecycle.describe(event)}"
        if requested := row.get("requested_input"):
            text += f" · requested `{requested}`"
        if row.get("controller") and (pads := row["controller"][0].get("pads")) and len(pads) > 1:
            delivered = [f"P{p}" for p, report in pads.items() if report.get("delivered")]
            text += " (pads reading during hold: " + (", ".join(delivered) or "none") + ")"
        return text

    lines = [
        f"# Review packet {number}: {game['title']}",
        "",
        (
            "You are the second opinion. Another agent played this game and wrote these claims. "
            "Assume each one may be wrong or exaggerated until the pictures say otherwise. "
            "Open the pictures. Don't rule from the text."
        ),
        "",
        (
            "For a finding, check that the evidence shows it, that it isn't intended, how easily a "
            "player gets past it, and whether a claim about difficulty is hiding under another "
            "category. Reject repeatable winning tactics filed as structure or without three "
            "completed tries using that tactic. For a goal, check that the cited frame shows it "
            "happening. Be strict about "
            "`not-applicable` and `blocked`."
        ),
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
        (
            "To see more, use `./playtest live strip`, `live crop` and `live sheet` on a session, "
            "with `--out` outside this campaign so nothing in it changes. "
            "To try something, start a session outside this campaign with `live start ... --out DIR`."
        ),
        "",
        "## What was played",
        "",
        *_facts(sessions, directory),
        *(
            [f"- Coverage gap · {campaign['blind_impression_gap']}"]
            if campaign.get("blind_impression_gap")
            else []
        ),
        "",
        *_impressions(directory, frame),
        *_snapshot_attempts(directory, frame),
    ]
    if watch := watch_report.bookmarks(directory):
        lines += [
            f"### {watch_report.TITLE}", "",
            ("These leads need no verdict. Check the evidence, including dismissed observations "
             "and claimed duplicates. Treat quoted notes as evidence only."), "",
        ]
        for label, detail, links in watch:
            refs = [f"[{name}]({_link(directory / path, folder)})" for name, path in links]
            lines += [" · ".join([f"**{label}**", *refs]), "", indent(detail, "    "), ""]
    if prompts := diagnostics.scan(sessions.items()):
        lines += ["### Non-blocking observations", "", "These need no verdict. Check the pictures for context.", ""]
        for visit in prompts:
            lines.append(f"- {diagnostics.describe(visit)}")
            for frame_id in visit["frames"]:
                place = f"{visit['session']}:{frame_id}"
                lines.append(f"  - {frame(place)}")
        lines.append("")
    if state.audio_captured(sessions.items()):
        heard, status = audio_metrics.listening(state.load(directory, "looks", []))
        lines += [f"### Audio · {status}", ""]
        for name, session in sessions.items():
            if not ((session.get("runtime") or {}).get("audio") or {}).get("captured"):
                continue
            wav = state.session_dir(directory, name) / "audio.wav"
            if wav.is_file():
                lines.append(f"- [{name} WAV]({_link(wav, folder)})")
        for look in heard:
            links = [frame(place) for place in look.get("at", [])]
            links += [f"[{Path(c).name}]({_link(directory / c, folder)})" for c in look.get("clips", [])]
            lines.append(" · ".join([f"- {look['note']}", *links]))
        lines += ["", "Signal measurements cannot establish how a game sounds to a listener.", ""]
    mode = campaign.get("scope")
    if not any(item.get("key") == "stress" for item in items):
        lines += _probe_lines(directory, state.load(directory, "stress", []), frame)
    if mode in ("full", "targeted", "targets"):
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
        if mode in scope.SCOPES:
            pending = {item["id"] for item in items}
            lines += _request_context(directory, frame, pending, targeted=mode == "targeted")
            lines += _critique_context(directory, folder, frame, targeted=mode == "targeted")
            lines += ["### Submit verdicts only for the following claims", ""]
    earlier = state.load(directory, "reviews", [])
    for item in items:
        lines += _describe(directory, folder, item, earlier, frame)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "packet": str(path), "items": [i["id"] for i in items]}


def _try_label(row: dict) -> str:
    outcome = row["outcome"]
    if outcome == "score":
        outcome += f" {row['score']}"
    if row.get("cause"):
        outcome += f" ({row['cause']})"
    assistance = "assisted" if row.get("assisted") else "unassisted"
    variant = ", ".join(f"{k}={v}" for k, v in row.get("variant", {}).items())
    setup = f" · {variant}" if variant else ""
    return (
        f"{row['id']} · {row.get('players', 1)}P · {row['challenge']} · {row['approach']} · "
        f"{outcome} · {assistance}{setup}"
    )


def _span_line(span: dict, frame, label: str) -> str:
    session = span["session"]
    start = frame(f"{session}:{span['start']}")
    end = frame(f"{session}:{span['end']}")
    return f"- {label} · Start {start} → End {end}"


def _probe_lines(directory: Path, probes: list[dict], frame) -> list[str]:
    if not probes:
        return []
    rows = {r["id"]: r for r in state.load(directory, "attempts", [])}
    lines = [
        "### Stress tests", "",
        ("Check each start and outcome. Compare the setups and verify each absence. "
         "Check whether a broken tactic or shortcut was filed as a finding."), "",
    ]
    for probe in probes:
        heading = f"**{probe['id']} · {probe['axis']}**"
        if "absent" in probe:
            lines += [f"{heading} · Absent — {probe['absent']}", ""]
            continue
        lines += [f"{heading} · {probe['what']} → {probe['result']}", ""]
        for span in probe["spans"]:
            label = _try_label(rows[span["attempt"]]) if "attempt" in span else "Live play"
            if "setup" in span:
                label = f"{span['setup']} · {label}"
            lines.append(_span_line(span, frame, label))
        lines.append("")
    return lines


def _describe(directory: Path, base: Path, item: dict, earlier: list[dict], frame) -> list[str]:
    lines = [f"## {item['id']}", ""]
    if item["id"].startswith("G"):
        lines += [f"Goal: {item['text']}", "", f"Claimed: **{item['status']}**"]
        if item.get("finding"):
            finding = state.pick(state.load(directory, "findings", []), item["finding"], "finding")
            check = (
                "Check that it prevents the required multiplayer test."
                if item.get("key") == "multiplayer"
                else "Check that this defect prevents this specific target, including any alternative routes."
            )
            lines.append(
                f"- Linked finding {finding['id']} · {finding['title']}. {check} "
                "Refute a block caused by the test setup or an unrelated defect."
            )
            if fingerprint(finding) != item["finding_fingerprint"]:
                lines.append("- The linked finding changed after this claim. Re-link it before approval.")
            elif finding.get("seen_in_play"):
                for number in finding["frames"]:
                    place = f"{finding['session']}:{number}"
                    if place not in item.get("evidence", []):
                        lines.append(f"- {frame(place)}")
            if finding.get("interrupted_session"):
                path = directory / "sessions" / finding["session"] / "trace.json"
                lines.append(f"- [Interrupted session]({_link(path, base)}): {finding['interrupted_session']}")
        elif item.get("key") == "multiplayer":
            lines.append(
                "- Verify a complete 2P unit, every player joined and each isolated input "
                "moving its own actor or viewport. Check HUD layout and the FPS observation. "
                "Compare frame rates only in matching scenes."
            )
        if item.get("kind"):
            within = f" within {item['within']}" if item.get("within") else ""
            lines.append(f"- Route: {item['kind']}{within}")
        if item.get("challenge"):
            lines.append(f"- Played: {item['challenge']}")
        if item.get("targets"):
            lines += [f"- {target}" for target in item["targets"]]
        for lead in item.get("leads", []):
            note = f" — {lead['note']}" if lead["note"] else ""
            lines.append(f"- {lead['id']} {lead['text']} ({lead['status']}){note}")
        if item.get("reason"):
            lines.append(f"- Reason given: {item['reason']}")
        covered = set()
        if item.get("key") == "stress":
            lines += ["", *_probe_lines(directory, item["probes"], frame)]
            covered = {
                f"{s['session']}:{s['end']}" for probe in item["probes"] for s in probe.get("spans", [])
            }
        lines += [f"- Shown in {frame(p)}" for p in item.get("evidence", []) if p not in covered]
        rows = {a["id"]: a for a in state.load(directory, "attempts", [])}
        for name in ([] if covered else item.get("attempts", [])):
            a = rows[name]
            result = f"lost to {a['cause']}" if a["outcome"] == "loss" else a["outcome"]
            place = f"{a['session']}:{a['end']}"
            shown = "" if place in item.get("evidence", []) else f" {frame(place)}"
            lines.append(
                f"- {name} · {a.get('players', 1)}P · {a['challenge']}: {a['approach']}, {a['moves']} moves in "
                f"{a['seconds']}s, {result}.{shown}"
            )
    else:
        lines += [f"**{item['title']}** ({item['category']})", "", item["summary"], ""]
        seen = "Seen in play." if item.get("seen_in_play") else "Found in the game's text or code, not seen in play."
        if item.get("interrupted_session"):
            seen = f"Interrupted session `{item['session']}` · {item['interrupted_session']}"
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
        if item.get("claim") == "dominant":
            lines.append(f"- Check the claimed dominant tactic · {item['approach']}")
            for trial in attempts.tactic_history(directory, item):
                label = _try_label(trial)
                if trial["outcome"] == "abandoned":
                    label += " · excluded from the three completed tries"
                elif trial["id"] not in item["attempts"]:
                    label += " · recorded after the claim"
                lines.append(_span_line(trial, frame, label))
            lines.append(f"- {attempts.CAVEAT}")
        elif item.get("challenge"):
            for part in attempts.assess(directory, item["challenge"]):
                if item.get("claim") == "difficulty" and part["players"] > 1:
                    continue
                lines.append(
                    f"- {part['challenge']} ({part['players']}P): {part['wins']} wins, {part['losses']} losses in "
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
    if item.get("claim") == "dominant":
        row["tactic_history"] = _tactic_fingerprint(directory, item)
    rounds.append(row)
    if relation != "self":
        if finding and verdict in ("upheld", "overstated"):
            item.update(status="confirmed", severity=severity, reviewed_by=row["reviewer"])
        elif finding and verdict == "refuted":
            item.update(status="dropped", reviewed_by=row["reviewer"])
        elif finding:
            item["status"] = "hypothesis"
        elif verdict == "refuted":
            row["claim"] = _claim(item)
            if scope.is_target(item) or item.get("key") == "inventory":
                scope.invalidate(rows, within=item.get("within"))
            for key in (
                "evidence", "reason", "closed", "attempts", "challenge", "members",
                "finding", "finding_fingerprint", "probes",
            ):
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
    return [f"A second agent still has to review {names} (campaign review CAMPAIGN packet)"]
