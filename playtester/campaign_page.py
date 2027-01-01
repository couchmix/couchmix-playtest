"""The campaign report: what was reached, what's wrong, and what a person should judge."""

from __future__ import annotations

import re
import shlex
from html import escape
from pathlib import Path
from urllib.parse import quote

from . import (
    attempts,
    audio_metrics,
    briefing,
    craft,
    difficulty_report,
    moments,
    reel_page,
    scope,
    snapshots,
    state,
    story,
    verdicts,
    watch_report,
)
from .campaign import SEVERITY_RANK, STOPPED, inspection_resolution
from .goals import confirmed_block
from .report import masthead

SAVE = reel_page.script("""
const out=document.getElementById('saved');
function vote(card,verdict){
 mark(card,verdict);
 progress(cards.filter(c=>c.querySelector('.result,[aria-pressed=true]')).length,cards.length);
 statusLine.textContent='Download your picks below.';
 out.textContent='';
}
document.getElementById('save').onclick=()=>{
 const by=voter.value.trim(), answers=[];
 for(const card of cards){
  const pick=card.querySelector('[aria-pressed=true]');
  if(pick)answers.push({id:card.dataset.id,verdict:pick.value,comment:card.querySelector('.note').value.trim()});
 }
 if(!by||!answers.length){out.textContent=by?'Pick at least one answer first.':'Add your name first.';return}
 const link=document.createElement('a');
 link.href=URL.createObjectURL(new Blob([JSON.stringify({campaign:facts.campaign,by,answers},null,1)],{type:'application/json'}));
 link.download='answers.json';link.click();
 setTimeout(()=>URL.revokeObjectURL(link.href),30000);
 statusLine.textContent='';
 out.textContent='Saved '+answers.length+' to answers.json. Give the file to your agent, or run '+facts.command;
};
""")

CLOSED = {"reached": "Reached", "not-applicable": "Not applicable", "blocked": "Blocked", "open": "Not reached"}
ROUTE_LABELS = {
    "main": "Main path",
    "side": "Side content",
    "mode": "Modes",
    "choice": "Player choices",
    "system": "Game systems",
    "ending": "Endings",
}


def _route_summary(route: dict, goals: list[dict], *, targeted: bool) -> str:
    counts = route["counts"].values()
    reached = sum(c["reached"] for c in counts)
    total = reached + sum(c["open"] + c["blocked"] for c in counts)
    if targeted:
        noun = "discovered route item"
        empty = "No additional route items recorded."
    else:
        noun = "known target"
        empty = "No targets recorded yet."
    progress = (
        f"Reached {reached} of {total} {noun}{'s' if total != 1 else ''}." if total else empty
    )
    inventory = next((g for g in goals if g.get("key") == "inventory"), None)
    if not route["audited"] or not inventory or inventory["status"] != "reached":
        audit = "The inventory still needs checking."
    elif inventory["waiting"]:
        audit = "The inventory awaits a second opinion."
    else:
        audit = "A second agent checked the inventory."
    return f"{progress} {audit}"


def _target_groups(goals: list[dict]):
    """Keep each discovery under the request that defines its boundary."""
    requests = [g for g in goals if g.get("requested")]
    yield "Requested targets", requests
    discoveries = {}
    for goal in goals:
        if goal.get("kind"):
            discoveries.setdefault(goal.get("within"), []).append(goal)
    for request in requests:
        if items := discoveries.pop(request["id"], []):
            yield f"Discoveries within {_goal_text(request, True)}", items
    if discoveries:
        yield "Unassigned discoveries", [g for items in discoveries.values() for g in items]
    checks = [g for g in goals if not g.get("kind") and not g.get("requested")]
    if checks:
        yield "Campaign goals", checks


def _deliverables(directory: Path, findings: list[dict]) -> tuple[list[str], list[str]]:
    """Discover unlinked campaign markdown notes and exported highlight reels."""
    if not directory.is_dir():
        return [], []
    attached = {rel for f in findings for rel in f.get("evidence_files", [])}
    notes = []
    reels = []
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
            continue
        suffix = entry.suffix.lower()
        if suffix == ".md" and entry.name not in ("summary.md", "script.md"):
            notes.append(entry.name)
        elif suffix == ".mp4":
            reels.append(entry.name)
    ev_dir = directory / "evidence"
    if ev_dir.is_dir() and not ev_dir.is_symlink():
        for name in ("highlights.mp4", "reel.mp4"):
            rel = f"evidence/{name}"
            path = ev_dir / name
            if rel not in attached and path.is_file() and not path.is_symlink():
                reels.append(rel)
    return notes, reels


def _goal_groups(route: dict | None, goals: list[dict]):
    if not route:
        yield "", goals
        return
    for kind, label in ROUTE_LABELS.items():
        counts = route["counts"][kind]
        parts = [f"{counts[k]} {k}" for k in ("reached", "open", "blocked") if counts[k]]
        if counts["not-applicable"]:
            parts.append(f"{counts['not-applicable']} excluded")
        summary = " · ".join(parts) or "No targets recorded"
        yield f"{label} · {summary}", [x for x in goals if x.get("kind") == kind]
    yield "Campaign goals", [x for x in goals if not x.get("kind")]


def _goal_text(goal: dict, scoped: bool, *, show_kind=False) -> str:
    if not scoped:
        return goal["text"]
    after = f" (after {goal['after']})" if goal.get("after") else ""
    kind = ROUTE_LABELS.get(goal.get("kind")) if show_kind and goal.get("within") else None
    label = f"{kind} · " if kind else ""
    text = f"{goal['id']}{after} · {label}{goal['text']}"
    if goal.get("challenge") and goal["challenge"] != goal["text"]:
        text += f" — {goal['challenge']}"
    return text


def _goal_note(goal: dict) -> str:
    note = goal.get("reason", "")
    if goal.get("finding"):
        note = f"{goal['finding']} · {note}"
    if goal.get("defer"):
        note = f"{note} Retry plan — {goal['defer']}".strip()
    return note


def _link_losses(tries: dict, goals: list[dict]):
    """A block may cite only attempts. Link their final screens in both reports."""
    blocked = [g for g in goals if g["status"] == "blocked" and g.get("attempts")]
    for goal in blocked:
        losses = [tries[key] for key in goal["attempts"] if key in tries]
        if losses:
            goal["challenge"] = losses[0]["challenge"]
            places = [f"{a['session']}:{a['end']}" for a in losses]
            goal["evidence"] = list(dict.fromkeys([*goal.get("evidence", []), *places]))


def _goal_previews(directory: Path, slug: str, goals: list[dict], tries: dict) -> dict:
    """Choose one recorded picture per reached goal without trimming its evidence."""
    reached = [g for g in goals if g["status"] == "reached" and g.get("evidence")]
    if not reached:
        return {}
    frames = {
        name: trace.get("frames", [])
        for name, trace in state.sessions(directory)
        if trace.get("game", {}).get("slug") == slug
    }
    previews = {}
    for goal in reached:
        ids = goal.get("attempts") or []
        attempt = tries.get(ids[0]) if len(ids) == 1 else None
        end = f"{attempt['session']}:{attempt['end']}" if attempt else None
        best = None
        for place in goal["evidence"]:
            session, number = state.place(place)
            rows = frames.get(session, [])
            if number >= len(rows):
                continue
            row = rows[number]
            sample = row.get("sample")
            if row.get("source") != "live" or state.is_access(row):
                continue
            if sample and sample.get("step") != number:
                continue  # The timing record reused a picture from an earlier move.
            path = Path("sessions", session, row.get("file") or "")
            if path.as_posix() != _frame_path(place) or not (directory / path).is_file():
                continue
            rank = (place == end, not sample, scope.play_frame(row, include_result=True))
            if best is None or rank >= best:  # Prefer the last citation on a tie.
                best = rank
                previews[goal["id"]] = (place, bool(sample))
    return previews


def audio_notice(coverage: dict) -> str:
    if coverage.get("audio_captured"):
        return "Audio captured. " + audio_metrics.describe(coverage.get("audio", {})) + ". No listening review recorded."
    tracks = [s.get("audio", {}) for s in coverage.get("sessions", [])]
    if any(t.get("error") for t in tracks):
        return "Not assessed. Audio capture failed. Check the session traces."
    if any(t.get("recording") for t in tracks):
        return "Recording. Stop the session to measure and review audio."
    if any(t.get("driver") == "pulse-null-sink" for t in tracks):
        return "Not assessed. No active game audio was recorded."
    if not coverage["sessions_total"]:
        return "Not assessed. No sessions recorded."
    return "Not assessed. Sessions ran with headless dummy audio (SDL_AUDIODRIVER=dummy)."


def _observations(directory: Path, targeted: bool, coverage: dict) -> dict:
    looks = state.load(directory, "looks", [])
    notes = {}
    for name in craft.VISUAL_SURFACES:
        seen = [x["note"] for x in looks if x["surface"] == name]
        if seen or not targeted:
            notes[name.capitalize()] = " ".join(seen) if seen else "Not looked at."
    script = story.status(directory)
    if script["extracted"] or not targeted:
        notes["Script"] = _story_line(script)
    if not coverage.get("audio_captured"):
        notes["Audio"] = audio_notice(coverage)
    return notes


def gather(directory: Path, coverage: dict) -> dict:
    """Everything both reports show, worked out once."""
    campaign = state.load(directory, "campaign", {})
    findings = state.load(directory, "findings", [])
    rounds = state.load(directory, "reviews", [])
    goal_rows = state.active_goals(directory)
    waiting = {i["id"] for i in verdicts.waiting(directory)}
    confirmed = [f for f in findings if f["status"] == "confirmed" and f["id"] not in waiting]
    confirmed.sort(key=lambda f: (SEVERITY_RANK[f["severity"]], f["id"]))
    stopped = campaign.get("stopped") if campaign["phase"] == STOPPED else None
    targeted = campaign.get("scope") in ("targeted", "targets")
    route = coverage.get("route")
    goals = [{**g, "waiting": g["id"] in waiting} for g in goal_rows]
    if route and not route["audited"]:
        # An edited critique can make an approved inventory obsolete without changing its row.
        for goal in goals:
            if goal.get("key") == "inventory" and goal["status"] == "reached":
                goal.update(status="open", reason="Evidence changed since the last check.")
                goal.pop("evidence", None)
    # Match the reviewed claim before adding display-only links to blocked goals.
    checks = {}
    reviewers = set()
    for item in [*goals, *confirmed]:
        if item["status"] == "open" or item["id"] in waiting:
            continue
        if item["status"] == "blocked" and item.get("finding") and not confirmed_block(directory, item):
            continue
        review = verdicts.standing(item, rounds)
        if not review or review["relation"] not in ("fresh-agent", "other-model"):
            continue
        if review.get("checked") and review.get("reviewer"):
            reviewers.add(review["reviewer"])
            if review["verdict"] == "upheld":
                checks[item["id"]] = f"Checked by {review['reviewer']} · {review['checked']}"
    left = (stopped or {}).get("missing", [])
    if campaign["phase"] == "done" or (stopped and (route or targeted)):
        # Discoveries and later reviews can reopen a previously closed route.
        left = briefing.gate(directory)["missing"]
    if stopped:
        headline = f"Stopped early. {stopped['reason'].rstrip('.')}."
    elif campaign["phase"] == "done" and left:
        headline = "Still in progress. This campaign has unfinished work."
    elif campaign["phase"] == "done":
        headline = "Finished."
        if reviewers:
            headline += f" Claims checked by {', '.join(sorted(reviewers))}."
    else:
        headline = f"Still in progress ({campaign['phase']})."
    for gap in coverage.get("gaps", []):
        headline += f" Coverage gap — {gap}"
    title, progress = "How far it got", ""
    tries = {r["id"]: r for r in state.load(directory, "attempts", [])}
    if route or targeted:
        _link_losses(tries, goals)
    if targeted:
        title = "Targeted playtest"
        targets = [g for g in goals if g.get("requested")]
        count = sum(g["status"] == "reached" for g in targets)
        noun = "target" if len(targets) == 1 else "targets"
        progress = f"Reached {count} of {len(targets)} requested {noun}."
    elif route:
        title = "Full-game coverage"
    if route:
        progress = (progress + " " + _route_summary(route, goals, targeted=targeted)).strip()
    groups = _target_groups(goals) if targeted and route else _goal_groups(route, goals)
    clips = state.load(directory, "moments", [])
    if coverage.get("audio_captured"):
        moments.inspect_audio(directory, clips)
    notes_files, reel_exports = _deliverables(directory, findings)
    return {
        "campaign": campaign,
        "headline": headline,
        "notes_files": notes_files,
        "reel_exports": reel_exports,
        "done": campaign["phase"] == "done" and not left,
        "left": left,
        "goals": goals,
        "checks": checks,
        "previews": _goal_previews(directory, campaign["game"]["slug"], goals, tries),
        "targeted": targeted,
        "scope_title": title,
        "progress": progress,
        "groups": list(groups),
        "reached": sum(g["status"] == "reached" for g in goals),
        "confirmed": confirmed,
        "unreviewed": [f for f in findings if f["status"] != "dropped" and f["id"] in waiting],
        "rejected": [r for r in rounds if r["verdict"] == "refuted" and r["relation"] != "self"],
        "rounds": rounds,
        "titles": {f["id"]: f["title"] for f in findings} | {g["id"]: g["text"] for g in goal_rows},
        "moments": clips,
        "protected": [m for m in clips if any(a["verdict"] == "fun" for a in m["answers"])],
        "impressions": state.load(directory, "impressions", []),
        "stress": state.load(directory, "stress", []),
        "watch": watch_report.bookmarks(directory),
        "listening": audio_metrics.listening(state.load(directory, "looks", [])),
        "wav_files": {
            s["path"] for s in coverage["sessions"]
            if (directory / s["path"] / "audio.wav").is_file()
        },
        "balance": attempts.assess(directory),
        "timing": difficulty_report.active(directory),
        "snapshots": snapshots.list_snapshots(directory),
        "reproductions": state.load(directory, "reproductions", []),
        "observations": _observations(directory, targeted, coverage),
        "coverage": coverage,
    }


def _time(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:g} second{'s' if seconds != 1 else ''}"
    return f"{seconds / 60:.0f} minutes"


def _played(c: dict) -> str:
    stages = c["seconds_by_stage"]
    menus = sum(v for k, v in stages.items() if k in ("menu", "transition"))
    played = _time(c["total_play_seconds"])
    if c.get("scope") == "targeted":
        steps = c["total_steps"]
        played += f" within the requested targets ({steps} step{'s' if steps != 1 else ''})"
    else:
        played += " played"
    text = f"{played} over {c['sessions_total']} session"
    text += "" if c["sessions_total"] == 1 else "s"
    if menus:
        text += f", {_time(menus)} of it in menus"
    if stages.get("untagged"):
        text += f", {_time(stages['untagged'])} untagged"
    if steps := c.get("access_steps"):
        duration = _time(c["access_seconds"])
        text += (
            f". Prerequisite play is counted separately "
            f"({duration}, {steps} step{'s' if steps != 1 else ''})"
        )
    return text + ". Replayed stretches aren't counted."


def _opinions(row: dict) -> str:
    if not row["answers"]:
        return "Nobody has judged this yet."
    return " ".join(
        f"{a['by']}: {a['verdict']}." + (f" “{a['comment']}”" if a["comment"] else "")
        for a in row["answers"]
    )


def _balance_line(part: dict) -> str:
    label = f"{part['players']}P · " if "players" in part else ""
    text = f"{label}{part['verdict']}. {part['wins']} wins, {part['losses']} losses"
    if part["median_win_seconds"] is not None:
        text += f", median win {part['median_win_seconds']:.0f}s"
    if part["median_hits"] is not None:
        text += f", {part['median_hits']:g} hits taken"
    if part["median_score"] is not None:
        text += f", median score {part['median_score']:g}"
    for name, counts in part.get("snapshots", {}).items():
        text += f". From {name}, {counts['finished']} fair finishes and {counts['assisted']} assisted tries"
    return text


def _impression(row: dict):
    who = f"Fresh eyes · {row['observer']}" if row["fresh_eyes"] else "Blind"
    clarity = row.get("clarity") or "awaiting observation"
    label = f"{row['id']} · {clarity} · {who} · {row['subject']}"
    detail = f"Expected “{row['expect']}”"
    links = [(f"Before · {row['expect_at']}", _frame_path(row["expect_at"]))]
    if row["status"] == "resolved":
        detail += f" · Saw “{row['saw']}”"
        if row.get("note"):
            detail += f" · {row['note']}"
        links.append((f"After · {row['observed_at']}", _frame_path(row["observed_at"])))
    return label, detail, links


def _stress_probe(row: dict):
    label = f"{row['id']} · {row['axis']}"
    if "absent" in row:
        return label, f"Absent · {row['absent']}", []
    detail = f"Tried “{row['what']}” · Result “{row['result']}”"
    links = []
    for span in row["spans"]:
        start = f"{span['session']}:{span['start']}"
        end = f"{span['session']}:{span['end']}"
        context = [span[key] for key in ("setup", "attempt") if key in span]
        links.append((" · ".join([*context, f"Start · {start}"]), _frame_path(start)))
        links.append((f"End · {end}", _frame_path(end)))
    return label, detail, links


def _bookmarks(g):
    """Share link destinations and evidence labels between both reports."""
    if g["impressions"]:
        priority = {"unclear": 0, "surprising": 0, "clear": 2}
        rows = sorted(g["impressions"], key=lambda row: priority.get(row.get("clarity"), 1))
        yield "First impressions", [_impression(row) for row in rows]
    if g["stress"]:
        yield "Stress tests", [_stress_probe(row) for row in g["stress"]]
    if g["watch"]:
        yield watch_report.TITLE, g["watch"]
    if g["coverage"].get("audio_captured"):
        tracks = []
        for s in g["coverage"]["sessions"]:
            audio = s["audio"]
            if audio.get("captured"):
                links = [("WAV", f"{s['path']}/audio.wav")] if s["path"] in g["wav_files"] else []
                tracks.append((s["name"], audio_metrics.describe(audio), links))
            elif audio.get("error"):
                tracks.append((s["name"], "Capture failed", []))
            elif audio.get("recording"):
                tracks.append((s["name"], "Recording in progress", []))
            else:
                tracks.append((s["name"], "No audio recorded", []))
        heard, status = g["listening"]
        if not heard:
            tracks.append((status, "Signal measurements alone cannot establish how the game sounds.", []))
        for row in heard:
            links = [(Path(c).name, c) for c in row.get("clips", [])]
            links += [(place, _frame_path(place)) for place in row.get("at", [])]
            tracks.append((status, row["note"], links))
        yield "Audio", tracks
    inspections = []
    for session in g["coverage"]["sessions"]:
        if size := inspection_resolution(session):
            label = f"{session['name']} · {size}"
            players = f"{session['players']}P"
            if session["roster_requested_only"]:
                players += " requested only"
            detail = f"{players} · {session['state']}"
            inspections.append((label, detail, [("Trace", f"{session['path']}/trace.json")]))
    if inspections:
        yield "Inspection sessions", inspections
    multiplayer = [s for s in g["coverage"]["sessions"] if s.get("players", 1) > 1]
    if multiplayer:
        items = []
        for session in multiplayer:
            label = f"{session['name']} · {session['players']}P ({', '.join(session['roster'])})"
            if session["roster_requested_only"]:
                label += " · requested players only"
            fps = session["active_fps"]
            detail = [f"{fps:g} active FPS across the session" if fps is not None else "FPS unavailable"]
            for pad, controls in session["controls_by_pad"].items():
                live = "reading" if session["pads_live"].get(pad) else "no verified read"
                drops = session["stalled_drops"].get(pad, 0)
                detail.append(f"P{pad} {live}, {drops} stalled drops · {', '.join(controls) or 'idle'}")
            items.append((label, " · ".join(detail), [("Trace", f"{session['path']}/trace.json")]))
        yield "Multiplayer sessions", items
    if g["snapshots"]:
        items = []
        for item in g["snapshots"]:
            parent = f" from {item['parent']}" if item.get("parent") else ""
            place = f"{item['session']}:{item['frame']}"
            items.append(
                (item["name"], f"{place}{parent} · {item['note']}", [("Screen", item["screen"])])
            )
        yield "Named saves", items
    if g["reproductions"]:
        items = []
        for check in g["reproductions"]:
            key = check["id"]
            path = f"reproductions/{key}"
            label = f"{key} · {check['finding'] or check['session']} · {check['result']}"
            detail = f"{check['session']} frames {check['from']}–{check['to']}"
            if check.get("snapshot"):
                detail += f" from {check['snapshot']}"
            if check.get("build_changed"):
                detail += " · different build"
            if check["drift"]:
                detail += " · replay drift or interruption"
            detail += f" · screen {check['visual']} · watch {check['watch']} · error {check['runtime_error']}"
            links = [("Diagnostics", f"{path}/result.json")]
            if check.get("comparison"):
                links.append(("Screens", f"{path}/comparison.png"))
            items.append((label, detail, links))
        yield "Reproduction checks", items


def _story_line(s: dict) -> str:
    if not s["extracted"]:
        return "The game's text hasn't been read yet."
    text = f"Read {s['read']} of {s['lines']} lines of text. {s['seen_in_play']} were also marked as seen in play."
    return text + (f" The rest was left: {s['stopped']}" if s.get("stopped") else "")


def _finding_context(f: dict) -> str:
    if f.get("interrupted_session"):
        return f"Session {f['session']} was interrupted. {f['interrupted_session']}"
    if not f.get("seen_in_play"):
        return "Found in the game's text or code. Not seen in play."
    if frames := f.get("access_frames"):
        return "Seen during prerequisite play at " + ", ".join(f"{f['session']}:{n}" for n in frames) + "."
    return ""


def _changed_severity(f: dict) -> str:
    before = f.get("author_severity")
    if before and before != f["severity"]:
        return f"The player called this {before}. The reviewer changed it."
    return ""


def _md(text: str) -> str:
    """Keep recorded text literal, including screen text that looks like links or HTML."""
    inline = " ".join(text.splitlines())
    return re.sub(r"([\\`*_\[\]])", r"\\\1", escape(inline, quote=False))


def _timing_markdown(rows: list[dict]) -> list[str]:
    lines = ["", f"### {difficulty_report.TITLE}", "", difficulty_report.CAVEAT, ""]
    for row in rows:
        lines += [f"#### {_md(difficulty_report.label(row))}", ""]
        if warning := difficulty_report.warning(row):
            lines += [f"**{warning}**", ""]
        lines += [_md(difficulty_report.protocol(row)), ""]
        headers = difficulty_report.HEADERS
        for cells in (headers, ["---"] * len(headers), *difficulty_report.levels(row)):
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        if spots := difficulty_report.hotspots(row):
            lines += ["**Failure hotspots**", "", *(f"- {_md(s)}" for s in spots), ""]
        if sheet := row["sheet"]:
            lines += [f"![Failure hotspot comparisons]({quote(sheet)})", ""]
    return lines


def _timing_html(rows: list[dict]) -> str:
    body = [f"<h3>{difficulty_report.TITLE}</h3>", f'<p class="muted">{difficulty_report.CAVEAT}</p>']
    for row in rows:
        body.append(f"<h4>{escape(difficulty_report.label(row))}</h4>")
        if warning := difficulty_report.warning(row):
            body.append(f'<p class="banner"><strong>{warning}</strong></p>')
        body.append(f"<p>{escape(difficulty_report.protocol(row))}</p>")
        body.append('<div class="scroll"><table><thead><tr>')
        body.extend(f'<th scope="col">{h}</th>' for h in difficulty_report.HEADERS)
        body.append("</tr></thead><tbody>")
        for cells in difficulty_report.levels(row):
            body.append("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>")
        body.append("</tbody></table></div>")
        if spots := difficulty_report.hotspots(row):
            body.append("<p><b>Failure hotspots</b></p><ul>")
            body.extend(f"<li>{escape(s)}</li>" for s in spots)
            body.append("</ul>")
        if sheet := row["sheet"]:
            path = quote(sheet)
            body.append(
                f'<a href="{path}"><img src="{path}" loading="lazy" style="max-width:100%" '
                'alt="Failure hotspot comparisons"></a>'
            )
    return "".join(body)


def markdown(directory: Path, g: dict) -> str:
    game = g["campaign"]["game"]
    lines = [f"# Playtest: {game['title']}", "", f"**{_md(g['headline'])}**", ""]
    scoped = bool(g["progress"])
    lines += [f"- Still missing: {x}" for x in g["left"]]
    lines += ["", _played(g["coverage"]), ""]
    if g["protected"]:
        lines += ["## What to Protect (Human-Confirmed)", ""]
        for m in g["protected"]:
            lines.append(f"- [{_md(m['title'])}]({quote(m['clip'])}) · {_md(_opinions(m))}")
        lines.append("")
    lines += [f"## {g['scope_title']}", ""]
    if scoped:
        lines += [g["progress"], ""]
    for title, goals in g["groups"]:
        if title:
            lines += [f"### {title}", ""]
        for x in goals:
            text = f"- **{CLOSED[x['status']]}**: {_goal_text(x, scoped, show_kind=g['targeted'])}"
            if note := _goal_note(x):
                text += f" {note}"
            if x.get("evidence"):
                links = [f"[{p}]({_frame_href(p)})" if scoped else p for p in x["evidence"]]
                text += f" ({', '.join(links)})"
            if x["waiting"] and x["status"] != "open":
                text += " _Not checked by a second agent yet._"
            elif check := g["checks"].get(x["id"]):
                text += f" · {_md(check)}"
            lines.append(text)
        if title and goals:
            lines.append("")
    for title, items in _bookmarks(g):
        lines += ["", f"## {title}", ""]
        for label, detail, links in items:
            refs = " · ".join(f"[{_md(name)}]({quote(path)})" for name, path in links)
            lines.append(f"- **{_md(label)}** · {_md(detail)}" + (f" · {refs}" if refs else ""))
    lines += ["", "## Problems", ""]
    if not g["confirmed"]:
        lines += ["None confirmed.", ""]
    for f in g["confirmed"]:
        lines += [f"### {f['severity'].capitalize()}: {f['title']} ({f['id']}, {f['category']})", "", f["summary"], ""]
        if context := _finding_context(f):
            lines.append("- " + context)
        for label, key in (("For players", "player_impact"), ("Fix", "recommendation"), ("Source", "source_ref")):
            if f.get(key):
                lines.append(f"- {label}: {f[key]}")
        if f["repro_inputs"]:
            lines.append(f"- Inputs: `{' → '.join(f['repro_inputs'])}`")
        if f["evidence_files"]:
            lines.append("- Evidence: " + ", ".join(f"[{Path(p).name}]({p})" for p in f["evidence_files"]))
        if _changed_severity(f):
            lines.append(f"- {_changed_severity(f)}")
        lines.append("")
    if g["moments"]:
        lines += ["## For you to judge", "", "The agent can't tell you whether these are fun.", ""]
        for m in g["moments"]:
            review = ""
            if m["answers"]:
                review = f" · Agent guessed {_md(m['guess'])}"
                if m.get("why"):
                    review += f" · {_md(m['why'])}"
            lines.append(
                f"- [{_md(m['title'])}]({quote(m['clip'])}) ({m['seconds']:.0f}s) · "
                f"{_md(m['question'])} _{_md(_opinions(m))}_{review}"
            )
        lines.append("")
    if g["balance"] or g["timing"] or not g["targeted"]:
        lines += ["## Balance", ""]
    if g["balance"]:
        lines += [attempts.CAVEAT, ""]
        for part in g["balance"]:
            lines.append(f"- **{part['challenge']}**: {_balance_line(part)}")
            lines += [f"  - {name}: {_balance_line(v)}" for name, v in part["variants"].items()]
            for cause, count in part["causes"].items():
                lines.append(f"  - Lost {count}× to {cause}")
    elif g["timing"] or not g["targeted"]:
        lines.append("Not assessed. No tries were recorded.")
    if g["timing"]:
        lines += _timing_markdown(g["timing"])
    if g["observations"]:
        lines += ["", "## What was looked at", ""]
        lines += [f"- **{name}**: {note}" for name, note in g["observations"].items()] + [""]
    if g["unreviewed"]:
        lines += ["## Not checked yet", "", "Only one agent has seen these. Don't act on them yet.", ""]
        lines += [f"- {f['id']} ({f['category']}): {f['title']}" for f in g["unreviewed"]]
        lines.append("")
    if g["rejected"]:
        lines += ["## Thrown out in review", ""]
        lines += [f"- {r['item']} {g['titles'].get(r['item'], '')}: {r['reason']} ({r['reviewer']})" for r in g["rejected"]]
        lines.append("")
    if g["coverage"]["runtime_errors"]:
        lines += ["## Errors in the game's log", ""]
        lines += [f"- `{e}`" for e in g["coverage"]["runtime_errors"]] + [""]
    return "\n".join(lines)


def report_header(campaign: dict, notes=(), reels=()) -> str:
    date = campaign.get("updated", "")[:10]
    links = f"<time>{escape(date)}</time>" if date else ""
    links += '<a href="summary.md">Summary</a>'
    for files, label in ((notes, "Play notes"), (reels, "Highlights")):
        for path in files:
            name = escape(Path(path).name)
            text = label if len(files) == 1 else name
            links += f'<a href="{quote(path)}" title="{name}">{text}</a>'
    return masthead("Playtest report", links)


def section_nav(sections: list[tuple[str, str, int | None]]) -> str:
    links = []
    for key, label, count in sections:
        total = f"<small>{count}</small>" if count is not None else ""
        links.append(f'<a href="#{key}">{label}{total}</a>')
    return f'<nav class="sections" aria-label="Report sections">{"".join(links)}</nav>'


def _coverage_html(g: dict) -> str:
    scoped = bool(g["progress"])
    body = [f'<h2>{escape(g["scope_title"])}</h2>']
    if scoped:
        body.append(f'<p>{escape(g["progress"])}</p>')
    body.append(f'<p class="muted">{escape(_played(g["coverage"]))}</p>')
    for title, goals in g["groups"]:
        if title and not goals:
            body.append(f'<p class="muted">{escape(title)}</p>')
            continue
        if title:
            pending = any(x["status"] in ("open", "blocked") for x in goals)
            body.append(f'<details class="route"{" open" if pending else ""}><summary>{escape(title)}</summary>')
        for x in goals:
            links = " ".join(f'<a href="{_frame_href(p)}">{escape(p)}</a>' for p in x.get("evidence", []))
            links = f'<div class="refs">{links}</div>' if links else ""
            note = _goal_note(x)
            note = f'<span class="muted">{escape(note)}</span>' if note else ""
            if x["waiting"] and x["status"] != "open":
                note += '<span class="muted">Not checked by a second agent yet.</span>'
            elif check := g["checks"].get(x["id"]):
                note += f'<span class="muted">{escape(check)}</span>'
            picture = _goal_picture(x, g["previews"].get(x["id"]))
            body.append(
                f'<div class="goal"><b class="{x["status"]}">{CLOSED[x["status"]]}</b>'
                f"<div>{escape(_goal_text(x, scoped, show_kind=g['targeted']))} {links}{note}</div>{picture}</div>"
            )
        if title:
            body.append("</details>")
    return "".join(body)


def _overview(g: dict) -> str:
    campaign, coverage = g["campaign"], g["coverage"]
    duration = _time(coverage["total_play_seconds"])
    sessions = coverage["sessions_total"]
    scope = "Targeted" if g["targeted"] else "Full game" if campaign.get("scope") == "full" else ""
    info = [scope, f"{duration} played", f"{sessions} session{'s' if sessions != 1 else ''}"]
    summary = " · ".join(part for part in info if part)
    missing = "".join(f"<li>{escape(x)}</li>" for x in g["left"])
    if missing:
        missing = f"<ul>{missing}</ul>"
        if g["progress"] and len(g["left"]) > 5:
            missing = f'<details><summary>{len(g["left"])} remaining tasks</summary>{missing}</details>'
    complete = g["done"] and not g["coverage"].get("gaps")
    status = "status-line" if complete else "notice"
    body = [
        report_header(campaign, g["notes_files"], g["reel_exports"]),
        '<div class="overview">',
        f'<div><h1>{escape(campaign["game"]["title"])}</h1><p>{summary}</p></div>',
        f'<div><p class="{status}">{escape(g["headline"])}</p>{missing}</div></div>',
    ]
    if g["protected"]:
        body.append('<section class="protected"><h2>What to Protect (Human-Confirmed)</h2><ul>')
        for m in g["protected"]:
            body.append(
                f'<li><a href="#moment-{escape(m["id"])}">{escape(m["title"])}</a>'
                f' · {escape(_opinions(m))}</li>'
            )
        body.append("</ul></section>")
    return "".join(body)


def _notes_html(g: dict) -> tuple[str, str]:
    watch = ""
    body = []
    for title, items in _bookmarks(g):
        entries = []
        for label, detail, links in items:
            refs = "".join(f'<a href="{quote(path)}">{escape(name)}</a>' for name, path in links)
            suffix = f'<span class="refs">{refs}</span>' if refs else ""
            entries.append(f"<li><b>{escape(label)}</b>{escape(detail)}{suffix}</li>")
        group = f'<h2>{title}</h2><ul class="notes">{"".join(entries)}</ul>'
        if title == watch_report.TITLE:
            watch = group
        else:
            body.append(group)
    if g["observations"]:
        body.append('<h2>What was looked at</h2><ul class="notes">')
        for name, text in g["observations"].items():
            body.append(f"<li><b>{escape(name)}</b>{escape(text)}</li>")
        body.append("</ul>")
    if g["unreviewed"]:
        rows = "".join(f"<li>{f['id']} ({f['category']}): {escape(f['title'])}</li>" for f in g["unreviewed"])
        body.append(f"<h2>Not checked yet</h2><p>Only one agent has seen these. Don't act on them yet.</p><ul>{rows}</ul>")
    if g["rejected"]:
        rows = "".join(
            f"<li>{r['item']} {escape(g['titles'].get(r['item'], ''))}: {escape(r['reason'])} "
            f'<span class="muted">({escape(r["reviewer"])})</span></li>'
            for r in g["rejected"]
        )
        body.append(f"<h2>Thrown out in review</h2><ul>{rows}</ul>")
    if g["coverage"]["runtime_errors"]:
        rows = "".join(f"<li><code>{escape(e)}</code></li>" for e in g["coverage"]["runtime_errors"])
        body.append(f"<h2>Errors in the game's log</h2><ul>{rows}</ul>")
    return watch, "".join(body)


def _clips_html(directory: Path, g: dict) -> str:
    body = ["<h2>For you to judge</h2>"]
    for rel in g.get("reel_exports", []):
        href = quote(rel)
        name = escape(Path(rel).name)
        body.append(
            f'<p>Combined highlight reel · <a href="{href}">{name}</a></p>'
            f'<video controls playsinline preload="metadata" src="{href}" '
            f'aria-label="Combined highlight reel {name}"></video>'
        )
    if g["moments"]:
        body.append(
            "<p>Pick a verdict for each clip you watch, then download your answers below. "
            "Import the file and refresh the report to see how your picks compare.</p>"
        )
        clips = g["moments"]
        body.append(reel_page.progress_bar(sum(bool(m["answers"]) for m in clips), len(clips)))
        body.extend(_moment(m) for m in clips)
        folder = shlex.quote(str(directory))
        facts = {
            "campaign": g["campaign"]["created"],
            "command": (
                f"./playtest campaign moment {folder} import answers.json"
                f" && ./playtest campaign report {folder}"
            ),
        }
        body.append(
            f'<div class="save"><input id="by" maxlength="{moments.MAX_NAME}" '
            'placeholder="Your name" aria-label="Your name">'
            '<button id="save" type="button">Save answers</button>'
            '<span id="saved" class="muted" role="status"></span></div>'
            + reel_page.facts(facts)
        )
    elif not g.get("reel_exports"):
        body.append('<p class="muted">No clips picked yet.</p>')
    return "".join(body)


def _balance_html(g: dict) -> str:
    body = ["<h2>Balance</h2>"]
    if g["balance"]:
        body.append(f'<p class="muted">{escape(attempts.CAVEAT)}</p><ul>')
        for part in g["balance"]:
            inner = [f"{escape(k)}: {escape(_balance_line(v))}" for k, v in part["variants"].items()]
            inner += [f"Lost {n}× to {escape(cause)}" for cause, n in part["causes"].items()]
            nested = f"<ul>{''.join(f'<li>{x}</li>' for x in inner)}</ul>" if inner else ""
            body.append(f"<li><b>{escape(part['challenge'])}</b>: {escape(_balance_line(part))}{nested}</li>")
        body.append("</ul>")
    else:
        body.append('<p class="muted">Not assessed. No tries were recorded.</p>')
    if g["timing"]:
        body.append(_timing_html(g["timing"]))
    return "".join(body)


def html_body(directory: Path, g: dict, card) -> tuple[str, str]:
    """Keep fragment links in the same order as the sections included for this scope."""
    findings = []
    for f in g["confirmed"]:
        extra = " ".join(filter(None, (_finding_context(f), _changed_severity(f))))
        findings.append(card(directory, f, extra))
    problems = "".join(findings) or '<p class="muted">No confirmed problems.</p>'
    sections = [
        ("problems", "Problems", len(findings), "<h2>Problems</h2>" + problems),
        ("coverage", "Coverage", None, _coverage_html(g)),
    ]
    if not findings:
        sections.reverse()
    watch, notes = _notes_html(g)
    if watch:
        sections.append(("watch", "Film watch", None, watch))
    if notes:
        sections.append(("notes", "Notes", None, notes))
    if g["moments"] or g["reel_exports"] or not g["targeted"]:
        sections.append(("judge", "Clips", len(g["moments"]) or None, _clips_html(directory, g)))
    if g["balance"] or g["timing"] or not g["targeted"]:
        sections.append(("balance", "Balance", None, _balance_html(g)))

    nav = [(key, label, count) for key, label, count, _ in sections]
    nav.append(("sessions", "Sessions", g["coverage"]["sessions_total"]))
    body = [_overview(g), section_nav(nav)]
    for key, _, _, content in sections:
        cls = "reel" if key == "judge" else key
        body.append(f'<section id="{key}" class="{cls}">{content}</section>')
    return "".join(body), SAVE if g["moments"] else ""


def _frame_path(place: str) -> str:
    session, frame = state.place(place)
    return f"sessions/{session}/screens/{frame:03}.jpg"


def _frame_href(place: str) -> str:
    return quote(_frame_path(place))


def _goal_picture(goal: dict, preview: tuple[str, bool] | None) -> str:
    if not preview:
        return ""
    place, sampled = preview
    href = _frame_href(place)
    label = "Film sample" if sampled else "Frame"
    alt = escape(f"Screen for {goal['text']} at {place}")
    return (
        f'<div class="gallery"><a href="{href}">'
        f'<img src="{href}" alt="{alt}" loading="lazy">'
        f'<span>{label} · {escape(place)}</span></a></div>'
    )


def _moment(m: dict) -> str:
    review = f'<p class="muted">{escape(_opinions(m))}</p>'
    if m["answers"]:
        review += f'<p class="result">Agent guessed {escape(m["guess"])}</p>'
        if m.get("why"):
            review += (
                '<details><summary>Why the agent picked it</summary>'
                f'<p>{escape(m["why"])}</p></details>'
            )
    return reel_page.card(m, review=review)
