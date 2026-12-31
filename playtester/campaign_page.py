"""The campaign report: what was reached, what's wrong, and what a person should judge."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from urllib.parse import quote

from . import attempts, craft, moments, state, story, verdicts
from .campaign import SEVERITY_RANK, STOPPED

STYLE = """
.banner{padding:14px 18px;border-radius:12px;margin:16px 0;background:#fff4e5;border:1px solid #f0c48a}
.banner.good{background:#e8f5f0;border-color:#a9d8c8}
.goal{display:grid;grid-template-columns:120px 1fr;gap:14px;padding:10px 0;border-top:1px solid var(--line)}
.goal b{font-size:13px}.goal .reached{color:#0f5a4f}.goal .open,.goal .blocked{color:#9a3412}
.goal .not-applicable{color:var(--muted)}
.moment{background:white;border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:0 0 16px}
.moment video{width:100%;max-width:760px;display:block;border-radius:8px;background:#071115}
.moment fieldset{border:0;padding:0;margin:12px 0 8px;display:flex;gap:8px;flex-wrap:wrap}
.moment legend{font-weight:650;padding:0;margin-bottom:8px}
.moment label{border:1px solid var(--line);border-radius:999px;padding:6px 14px;cursor:pointer}
.moment label:has(input:checked){background:var(--green);color:white}
.moment label:has(input:focus-visible){outline:2px solid var(--green);outline-offset:2px}
.moment input[type=radio]{position:absolute;opacity:0}
.moment textarea,.save input{width:100%;max-width:760px;font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:8px}
.save{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0 0 28px}.save input{max-width:240px}
.save button{font:inherit;font-weight:650;padding:9px 16px;border:0;border-radius:8px;background:var(--green);color:white;cursor:pointer}
@media(max-width:560px){.goal{grid-template-columns:1fr;gap:2px}}
"""

SAVE = """<script>
const facts=JSON.parse(document.getElementById('facts').textContent), out=document.getElementById('saved');
document.getElementById('save').onclick=()=>{
 const by=document.getElementById('by').value.trim(), answers=[];
 for(const card of document.querySelectorAll('.moment')){
  const pick=card.querySelector('input:checked');
  if(pick)answers.push({id:card.dataset.id,verdict:pick.value,comment:card.querySelector('textarea').value.trim()});
 }
 if(!by||!answers.length){out.textContent=by?'Pick at least one answer first.':'Add your name first.';return}
 const link=document.createElement('a');
 link.href=URL.createObjectURL(new Blob([JSON.stringify({campaign:facts.campaign,by,answers},null,1)],{type:'application/json'}));
 link.download='answers.json';link.click();
 out.textContent='Saved '+answers.length+' to answers.json. Give that file to your agent, or run: '+facts.command;
};
</script>"""

CLOSED = {"reached": "Reached", "not-applicable": "Not in this game", "blocked": "Blocked", "open": "Not reached"}


def gather(directory: Path, coverage: dict) -> dict:
    """Everything both reports show, worked out once."""
    campaign = state.load(directory, "campaign", {})
    findings = state.load(directory, "findings", [])
    rounds = state.load(directory, "reviews", [])
    goal_rows = state.load(directory, "goals", [])
    waiting = {i["id"] for i in verdicts.waiting(directory)}
    confirmed = [f for f in findings if f["status"] == "confirmed" and f["id"] not in waiting]
    confirmed.sort(key=lambda f: (SEVERITY_RANK[f["severity"]], f["id"]))
    reviewers = sorted({r["reviewer"] for r in rounds if r["relation"] != "self"})
    reached = sum(g["status"] == "reached" for g in goal_rows)
    stopped = campaign.get("stopped") if campaign["phase"] == STOPPED else None
    if stopped:
        headline = f"Stopped early. {stopped['reason'].rstrip('.')}."
    elif campaign["phase"] == "done":
        headline = f"Finished. Claims checked by {', '.join(reviewers)}."
    else:
        headline = f"Still in progress ({campaign['phase']})."
    return {
        "campaign": campaign,
        "headline": headline,
        "done": campaign["phase"] == "done",
        "left": [] if campaign["phase"] == "done" else (stopped or {}).get("missing", []),
        "goals": [{**g, "waiting": g["id"] in waiting} for g in goal_rows],
        "reached": reached,
        "confirmed": confirmed,
        "unreviewed": [f for f in findings if f["status"] != "dropped" and f["id"] in waiting],
        "rejected": [r for r in rounds if r["verdict"] == "refuted" and r["relation"] != "self"],
        "rounds": rounds,
        "titles": {f["id"]: f["title"] for f in findings} | {g["id"]: g["text"] for g in goal_rows},
        "moments": state.load(directory, "moments", []),
        "balance": attempts.assess(directory),
        "story": story.status(directory),
        "looks": state.load(directory, "looks", []),
        "coverage": coverage,
    }


def _time(seconds: float) -> str:
    return f"{seconds:.0f} seconds" if seconds < 120 else f"{seconds / 60:.0f} minutes"


def _played(c: dict) -> str:
    stages = c["seconds_by_stage"]
    menus = sum(v for k, v in stages.items() if k in ("menu", "transition"))
    text = f"{_time(c['total_play_seconds'])} played over {c['sessions_total']} session"
    text += "" if c["sessions_total"] == 1 else "s"
    if menus:
        text += f", {_time(menus)} of it in menus"
    if stages.get("untagged"):
        text += f", {_time(stages['untagged'])} untagged"
    return text + ". Replayed stretches aren't counted."


def _opinions(row: dict) -> str:
    if not row["answers"]:
        return f"Nobody has judged this yet. The agent's guess: {row['guess']}."
    return " ".join(
        f"{a['by']}: {a['verdict']}." + (f" “{a['comment']}”" if a["comment"] else "")
        for a in row["answers"]
    )


def _balance_line(part: dict) -> str:
    text = f"{part['verdict']}. {part['wins']} wins, {part['losses']} losses"
    if part["median_win_seconds"] is not None:
        text += f", median win {part['median_win_seconds']:.0f}s"
    if part["median_hits"] is not None:
        text += f", {part['median_hits']:g} hits taken"
    if part["median_score"] is not None:
        text += f", median score {part['median_score']:g}"
    return text


def _story_line(s: dict) -> str:
    if not s["extracted"]:
        return "The game's text hasn't been read yet."
    text = f"Read {s['read']} of {s['lines']} lines of text. {s['seen_in_play']} were also marked as seen in play."
    return text + (f" The rest was left: {s['stopped']}" if s.get("stopped") else "")


def _changed_severity(f: dict) -> str:
    before = f.get("author_severity")
    if before and before != f["severity"]:
        return f"The player called this {before}. The reviewer changed it."
    return ""


def markdown(directory: Path, g: dict) -> str:
    game = g["campaign"]["game"]
    lines = [f"# Playtest: {game['title']}", "", f"**{g['headline']}**", ""]
    lines += [f"- Still missing: {x}" for x in g["left"]]
    lines += ["", _played(g["coverage"]), "", "## How far it got", ""]
    for x in g["goals"]:
        text = f"- **{CLOSED[x['status']]}**: {x['text']}"
        if x.get("reason"):
            text += f" {x['reason']}"
        if x.get("evidence"):
            text += f" ({', '.join(x['evidence'])})"
        lines.append(text + (" _Not checked by a second agent yet._" if x["waiting"] and x["status"] != "open" else ""))
    lines += ["", "## Problems", ""]
    if not g["confirmed"]:
        lines += ["None confirmed.", ""]
    for f in g["confirmed"]:
        lines += [f"### {f['severity'].capitalize()}: {f['title']} ({f['id']}, {f['category']})", "", f["summary"], ""]
        if not f.get("seen_in_play"):
            lines.append("- Found in the game's text or code. Not seen in play.")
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
            lines.append(f"- [{m['title']}]({m['clip']}) ({m['seconds']:.0f}s). {m['question']} _{_opinions(m)}_")
        lines.append("")
    lines += ["## Balance", ""]
    if g["balance"]:
        lines += [attempts.CAVEAT, ""]
        for part in g["balance"]:
            lines.append(f"- **{part['challenge']}**: {_balance_line(part)}")
            lines += [f"  - {name}: {_balance_line(v)}" for name, v in part["variants"].items()]
            for cause, count in part["causes"].items():
                lines.append(f"  - Lost {count}× to {cause}")
    else:
        lines.append("Not assessed. No tries were recorded.")
    lines += ["", "## What was looked at", ""]
    for name in craft.SURFACES:
        notes = [x["note"] for x in g["looks"] if x["surface"] == name]
        lines.append(f"- **{name.capitalize()}**: {' '.join(notes) if notes else 'Not looked at.'}")
    lines += [f"- **Script**: {_story_line(g['story'])}", ""]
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


def html_body(directory: Path, g: dict, card) -> tuple[str, str]:
    """Return the page body and its script. `card` renders one finding."""
    game = g["campaign"]["game"]
    missing = "".join(f"<li>{escape(x)}</li>" for x in g["left"])
    body = [
        ('<header><span class="tag">Couchmix playtest</span><nav><a href="#problems">Problems</a>'
        '<a href="#judge">For you to judge</a><a href="#balance">Balance</a>'
        '<a href="#sessions">Sessions</a></nav></header>'),
        f"<h1>{escape(game['title'])}</h1>",
        f'<div class="banner{" good" if g["done"] else ""}"><b>{escape(g["headline"])}</b>'
        + (f"<ul>{missing}</ul>" if missing else "")
        + "</div>",
        f'<p class="muted">{escape(_played(g["coverage"]))}</p>',
        "<h2>How far it got</h2>",
    ]
    for x in g["goals"]:
        links = " ".join(_frame_link(directory, p) for p in x.get("evidence", []))
        note = f'<br><span class="muted">{escape(x["reason"])}</span>' if x.get("reason") else ""
        if x["waiting"] and x["status"] != "open":
            note += '<br><span class="muted">Not checked by a second agent yet.</span>'
        body.append(
            f'<div class="goal"><b class="{x["status"]}">{CLOSED[x["status"]]}</b>'
            f"<div>{escape(x['text'])} {links}{note}</div></div>"
        )
    body.append('<section id="problems"><h2>Problems</h2><div class="findings">')
    for f in g["confirmed"]:
        extra = "" if f.get("seen_in_play") else "Found in the game's text or code. Not seen in play. "
        body.append(card(directory, f, extra + _changed_severity(f)))
    body.append("</div>" if g["confirmed"] else '</div><p class="muted">None confirmed.</p>')
    body.append('</section><section id="judge"><h2>For you to judge</h2>')
    script = ""
    if g["moments"]:
        body.append("<p>The agent picked these but can't tell you whether they're fun.</p>")
        body += [_moment(m) for m in g["moments"]]
        facts = {
            "campaign": g["campaign"]["created"],
            "command": f"./playtest campaign moment {directory} import answers.json",
        }
        body.append(
            '<div class="save"><input id="by" placeholder="Your name" aria-label="Your name">'
            '<button id="save" type="button">Save answers</button>'
            '<span id="saved" class="muted" role="status"></span></div>'
            f'<script type="application/json" id="facts">{json.dumps(facts).replace("<", chr(92) + "u003c")}</script>'
        )
        script = SAVE
    else:
        body.append('<p class="muted">No clips picked yet.</p>')
    body.append('</section><section id="balance"><h2>Balance</h2>')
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
    body.append("</section><h2>What was looked at</h2><ul>")
    for name in craft.SURFACES:
        notes = [x["note"] for x in g["looks"] if x["surface"] == name]
        text = " ".join(notes) if notes else "Not looked at."
        body.append(f"<li><b>{name.capitalize()}</b>: {escape(text)}</li>")
    body.append(f"<li><b>Script</b>: {escape(_story_line(g['story']))}</li></ul>")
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
    return "".join(body), script


def _frame_link(directory: Path, place: str) -> str:
    session, frame = state.place(place)
    return f'<a href="{quote(f"sessions/{session}/screens/{frame:03}.jpg")}">{escape(place)}</a>'


def _moment(m: dict) -> str:
    choices = "".join(
        f'<label><input type="radio" name="{m["id"]}" value="{a}">{a.capitalize()}</label>'
        for a in moments.ANSWERS
    )
    return (
        f'<article class="moment" data-id="{m["id"]}"><h3>{escape(m["title"])}</h3>'
        f'<video controls loop muted playsinline preload="metadata" src="{quote(m["clip"])}"></video>'
        f"<fieldset><legend>{escape(m['question'])}</legend>{choices}</fieldset>"
        f'<textarea rows="2" placeholder="Anything to add?" aria-label="Comment on {escape(m["title"])}"></textarea>'
        f'<p class="muted">{escape(_opinions(m))}</p>'
        f"<details><summary>Why the agent picked it</summary><p>{escape(m['why'])}</p></details></article>"
    )


