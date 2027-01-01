"""Local reports that retain frames, provenance, and counter-evidence."""

from __future__ import annotations

import csv
import hashlib
import json
import os
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import quote

from . import lifecycle, roster
from .analysis import aggregate, analyze, condition, inspect_first, opening_cycle
from .anchors import cue_responses, resolve, rule_id
from .batching import sample_label
from .comparison import QUESTIONS, check_summary, vote_summary
from .game import HEIGHT, PROFILES, WIDTH, Step, parse_resolution
from .review import DIMENSIONS, digest, load_trace, undelivered
from .session import write_json

HEADINGS = {
    "usability": "What was clear?",
    "difficulty": "Where did play get hard?",
    "frustration": "What could make a retry frustrating?",
    "fun": "What might be worth repeating?",
}
MODES = {
    "discover": "First look",
    "guided": "With instructions",
    "route": "Scripted route",
    "idle": "Idle control",
    "manual": "External player",
    "live": "Agent playtest",
    "replay": "Input replay",
}
STYLE = """
:root{color-scheme:light;--ink:#192a32;--muted:#53656b;--green:#116c60;--line:#d2dad6;--page:#f3f5f0}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1260px;margin:auto;padding:28px 32px 60px}
header,.line,.controls,.bar{display:flex;align-items:center;gap:14px;justify-content:space-between;flex-wrap:wrap}
header{border-bottom:1px solid var(--line);padding-bottom:15px;font-size:14px}nav{display:flex;gap:18px;flex-wrap:wrap}
h1,h2,h3,p{margin:0}h1{font-size:clamp(32px,5vw,54px);letter-spacing:-.05em;line-height:1.08;margin:22px 0 10px}
h2{font-size:23px;letter-spacing:-.03em;margin:23px 0 12px}h3{font-size:19px;line-height:1.25;letter-spacing:-.025em;margin-bottom:10px}
p{margin:7px 0}a{color:var(--green);text-underline-offset:3px}small,.muted{color:var(--muted);font-size:14px}
.tag{font-size:11px;line-height:1.2;font-weight:780;letter-spacing:.1em;text-transform:uppercase;color:var(--green)}
.screen{background:#102027;color:white;border-radius:14px;padding:12px;overflow:hidden;align-self:start}
.screen img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#071115;border-radius:6px}
.split{display:grid;grid-template-columns:1.75fr 1fr;gap:26px;margin:24px 0;align-items:start}
.controls{justify-content:flex-start;flex-wrap:nowrap;margin-top:11px;gap:8px}
select,input[type=number]{font:inherit;color:var(--ink);padding:6px 9px;border:1px solid #8fa29b;border-radius:6px;max-width:100%}
button:disabled{opacity:.5}button{cursor:pointer;color:inherit;font:inherit;border:0;border-radius:6px;padding:5px 12px;background:#d9eee6}
button:focus-visible,a:focus-visible{outline:3px solid #e99339;outline-offset:2px}
.controls button{color:white;background:#27434b;font-size:18px}.controls button:hover{background:var(--green)}
input[type=range]{min-width:0;flex:1;accent-color:#64dabb}#position{font-variant-numeric:tabular-nums;font-size:13px;min-width:68px}
.pad{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;border-top:1px solid #35505a;
margin:10px 4px 0;padding:11px 0 4px;font-size:12px;color:#d9e6e7;font-variant-numeric:tabular-nums}
.pad .readout{flex:1 1 150px;line-height:1.4}.pad strong{display:block;font-size:14px;color:#86ecd0}
.pad .sticks,.pad .axis{display:flex;align-items:center;gap:8px}.pad .sticks{gap:14px}
.pad .stick{position:relative;width:34px;height:34px;border-radius:50%;border:1px solid #73919a;
background:linear-gradient(#405d66,#405d66) center/1px 100% no-repeat,
linear-gradient(#405d66,#405d66) center/100% 1px no-repeat,#1c343b}
.pad .stick i{position:absolute;width:9px;height:9px;transform:translate(-50%,-50%);background:#86ecd0;border-radius:50%}
.pad .axis span{min-width:47px}.pad .triggers{display:grid;grid-template-columns:auto auto auto;align-items:center;gap:1px 5px}
.pad .track{width:43px;height:6px;border-radius:3px;background:#405d66;overflow:hidden}
.pad .track i{display:block;height:100%;background:#86ecd0}.pad .triggers span{text-align:right;min-width:34px}
#caption{font-size:14px;padding:2px 5px;color:#e7eeed;margin:10px 0 0}
.check{padding:12px 0;border-top:1px solid var(--line);font-size:14px}.check h3{font-size:16px;margin:4px 0}
.check small{font-size:12px}.status{color:var(--muted);font-size:12px;text-transform:uppercase;font-weight:750}
.seen{color:#106857}.missed,.warn{color:#984309}.notice{background:#fff3d9;border-left:4px solid #d57537;padding:9px 13px;margin:12px 0}
.cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:15px}
article,.tile{background:white;border:1px solid var(--line);border-radius:12px;padding:18px;min-width:0;overflow-wrap:anywhere}
article .tag{margin-bottom:11px}.frames{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0 0}
.jump{font:600 13px/1.4 system-ui;color:var(--green);background:#e0efe7;padding:4px 8px;border-radius:5px;text-decoration:none}
.jump:hover,.jump.active{color:white;background:var(--green)}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;border-bottom:1px solid var(--line);padding:9px;vertical-align:top}
th{font-weight:650}.scroll{overflow:auto}code{font-size:13px}details{margin:17px 0}summary{cursor:pointer;font-weight:660}
.tile{padding:0;display:block;color:inherit;text-decoration:none}.tile img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#122530;border-radius:12px 12px 0 0}.tile div{padding:14px 18px}
.tile .tag{margin-bottom:6px}.tile:hover{border-color:var(--green)}
.experiments{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0 25px}
.experiments a{display:block;background:#dfefea;border:1px solid #bcdcd2;border-radius:8px;padding:10px 16px;text-decoration:none;font-weight:620}
.experiments a:hover{border-color:var(--green)}
[hidden]{display:none!important}
.scope{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:18px 0}
.scope label{font-weight:620}.scope select{margin-left:7px}
.scope output{font-size:14px;color:var(--muted)}
.pairs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:13px 0}
.pairs img{display:block;width:100%;border-radius:6px}
.split>*{min-width:0;overflow-wrap:anywhere}header{overflow-wrap:anywhere}
@media(max-width:620px){
 .pairs{grid-template-columns:1fr}
 #moments table,#moments tbody,#moments td,#moments tr{display:block}
 #moments thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
 #moments tr{background:white;border:1px solid var(--line);border-radius:10px;margin:8px 0;padding:12px}
 #moments td{border:0;padding:2px;overflow-wrap:anywhere}
 #moments td:nth-child(3){color:var(--green);font-weight:650;margin-top:5px}
}
.notice{overflow-wrap:anywhere}
@media(max-width:860px){main{padding:16px}.cards,.split{grid-template-columns:1fr}.split{gap:16px}.controls{gap:6px}header{gap:8px}}
"""
PAGE = Template("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file: data:; media-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>$title · Couchmix playtest</title><style>$style</style><main>$body</main>$script</html>""")
PLAYER = """
<script>
const rows=JSON.parse(document.getElementById('slides').textContent);
const frame=document.getElementById('frame'), slider=document.getElementById('slider');
function padState(report, i){
 const pad=document.getElementById(i?'pad'+(i+1):'pad'), axes=report.axes;
 const status=report.delivered===false?'delivery unconfirmed':'received';
 pad.querySelector('strong').textContent='P'+(i+1)+' '+status+' · '+report.buttons;
 pad.querySelector('.timing').textContent=report.timing;
 const percent=v=>Math.round(v*100)+'%';
 pad.querySelectorAll('.axis').forEach((item,k)=>{
   const x=axes[2*k], y=axes[2*k+1], dot=item.querySelector('i');
   dot.style.left=percent(.5+.37*x);dot.style.top=percent(.5+.37*y);
   const label=k?'RS':'LS';
   item.querySelector('span').textContent=label+' '+percent(Math.hypot(x,y));
   item.title=label+' · X '+percent(x)+' · Y '+percent(y);
   item.setAttribute('aria-label',item.title);
 });
 pad.querySelectorAll('.track').forEach((item,k)=>{
   const value=percent(axes[k+4]);
   item.querySelector('i').style.width=value;
   item.nextElementSibling.textContent=value;
 });
}
function show(i){
 i=Math.max(0,Math.min(rows.length-1,Number(i)||0)); slider.value=i;
 const row=rows[i];row.pads?.forEach(padState);frame.src=row.file; frame.alt='Screen '+i;
 document.getElementById('position').textContent='#'+i+' / '+(rows.length-1);
 document.getElementById('caption').textContent=row.caption;
 document.querySelectorAll('.jump').forEach(b=>b.classList.toggle('active',Number(b.dataset.i)===i));
}
document.querySelectorAll('.jump').forEach(b=>b.addEventListener('click',e=>{
 e.preventDefault();show(b.dataset.i);frame.scrollIntoView({block:'center'});
}));
document.getElementById('back').onclick=()=>show(slider.valueAsNumber-1);
document.getElementById('next').onclick=()=>show(slider.valueAsNumber+1);
slider.oninput=()=>show(slider.valueAsNumber);
document.addEventListener('keydown',e=>{
 if(e.target===slider||e.altKey||e.metaKey||e.ctrlKey)return;
 if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
 e.preventDefault();show(slider.valueAsNumber+(e.key==='ArrowLeft'?-1:1));
 }
});
function fromLink(){
 const match=location.hash.match(/^#frame-([0-9]+)$/);
 show(match?Number(match[1]):slider.valueAsNumber);
}
window.addEventListener('hashchange',fromLink);
fromLink();
</script>"""


def frame_link(i):
    if i is None:
        return ""
    return f'<a class="jump" href="screens/{i:03}.jpg" data-i="{i}">#{i}</a>'


def observation_template(path, trace):
    target = path / "observations.csv"
    if not target.exists():
        with target.open("x", newline="") as file:
            csv.writer(file).writerow(list(trace["game"]["checks"]))


def device_name(trace):
    if trace["game"].get("device") != "gamepad":
        return "Keyboard"
    count = len(trace.get("controller", {}).get("pads", [1]))
    return "Couchmix P1" + (f"–P{count}" if count > 1 else "")


def controller_summary(trace):
    if trace["game"].get("device") != "gamepad":
        return None
    reports = [item for row in trace["frames"] for item in row["controller"]]
    evidence = {}
    if "pads" in trace["controller"]:
        # Count states separately from time intervals shared by all controllers.
        evidence["verified_states"] = sum(len(item["pads"]) for item in reports)
        missed = dict.fromkeys(map(str, trace["controller"]["pads"]), 0)
        for row in trace["frames"]:
            for key in undelivered(row):
                missed[key] += 1
        evidence["undelivered"] = missed
    legacy_godot = (
        trace.get("protocol", 1) in (3, 4) and trace["game"].get("engine") == "godot"
    )
    return {
        **trace["controller"],
        **evidence,
        "verified_intervals": len(reports),
        "unstable_intervals": sum(
            item["stable_frames"] < item["frames"] for item in reports if "stable_frames" in item
        )
        if legacy_godot
        else None,
    }


def split_messages(trace):
    # The engine can report unreleased resources after the last game frame.
    errors, shutdown = [], []
    for msg in trace.get("runtime_errors", []):
        bucket = shutdown if "resources still in use at exit" in msg else errors
        bucket.append(msg)
    return errors, shutdown


def input_evidence(summary, trace=None):
    if not summary:
        return ""
    runtime = (trace or {}).get("runtime") or {}
    reader = summary["readback"] + ("()" if summary["readback"] == "navigator.getGamepads" else "")
    late = summary["unstable_intervals"]
    count = summary.get("verified_states", summary["verified_intervals"])
    if runtime.get("backend") == "couchmix":
        kind = runtime.get("kind", "game")
        extra = f" · {runtime['web_runtime']}" if runtime.get("web_runtime") else ""
        width, height = parse_resolution(runtime.get("resolution"))
        if (width, height) != (WIDTH, HEIGHT) or runtime.get("cap_height"):
            extra += f" · {width}×{height}"
        if cap := runtime.get("cap_height"):
            extra += f" · game capped at {cap}p"
        if damage := trace.get("corrupt_save"):
            extra += f" · assisted · damaged save ({damage['mode']})"
        pads = ", ".join(f"P{pad}" for pad in summary.get("pads", [1]))
        note = (
            f'<p class="muted">Universal Couchmix runtime ({escape(kind)}{escape(extra)}) · '
            f"{escape(runtime.get('compositor', 'labwc'))} + {escape(runtime.get('sandbox', 'bwrap'))} + "
            f"{escape(runtime.get('capture', 'grim'))} · {escape(pads)} via couchmix-input · "
            f"{count} controller states verified at {escape(reader)}. "
            "No game-specific configuration or engine bridge was used.</p>"
        )
        if "pads" in summary:
            for i, name in enumerate(roster.signature(trace), 1):
                key = str(i)
                status = (
                    "live" if summary["pads_live"][key]
                    else "opened, no current reader" if summary["pads_opened"][key]
                    else "never opened"
                )
                dropped = summary["stalled_drops"][key]
                missed = summary["undelivered"][key]
                css = "notice" if missed or not summary["pads_live"][key] else "muted"
                note += (
                    f'<p class="{css}">P{i} · {escape(name)} · {status} · '
                    f"Active inputs without confirmed delivery · {missed} · "
                    f"Stalled readers dropped · {dropped}</p>"
                )
        elif summary.get("pad_opened") is False:
            note += (
                '<p class="notice">No game process opened /dev/input/event0 during this trial. '
                "Check whether the game reads Couchmix gamepads.</p>"
            )
        frames = runtime.get("frame_summary") or {}
        if frames.get("active_frames") and frames.get("active_ms"):
            fps = frames["active_frames"] / (frames["active_ms"] / 1000)
            note += (
                f'<p class="muted">Wayland proxy observed {int(frames["total_commits"])} frame commits '
                f"({fps:.1f} active FPS average across unpaused play).</p>"
            )
    else:
        note = (
            f'<p class="muted">Couchmix input proxy · P1 · {count} controller states verified through {escape(reader)}. '
            "Includes neutral intervals. A private Linux device replaces the physical gamepad. "
            "Physical latency and player intent need separate testing.</p>"
        )
    if summary.get("axis_check"):
        note += (
            '<p class="muted">Before play, all six axes on each pad moved to 2% and returned to neutral. '
            "These two device checks are excluded from play time and input counts.</p>"
        )
    if late:
        note += f'<p class="notice">{late} input intervals changed during the hold. Check timing in the input log.</p>'
    return note


PAD = """
<div class="pad" id="pad{suffix}" role="group" aria-label="P{pad} controller readback">
<div class="readout"><strong></strong><div class="timing"></div></div>
<div class="sticks">
<div role="img" class="axis"><div class="stick"><i></i></div><span></span></div>
<div role="img" class="axis"><div class="stick"><i></i></div><span></span></div>
</div><div class="triggers">
LT<div class="track"><i></i></div><span></span>
RT<div class="track"><i></i></div><span></span>
</div></div>
"""


def pad_readout(row, pad=1):
    """Display the received hold and its release, even on a post-release screenshot."""
    hold, *rest = [
        item["pads"][str(pad)] if "pads" in item else item for item in row["controller"]
    ]
    labels = {"up": "D-pad ↑", "down": "D-pad ↓", "left": "D-pad ←", "right": "D-pad →"}
    buttons = [labels.get(b, b.upper()) for b in hold["received_buttons"]]
    axes = hold["received_axes"]
    active = buttons or any(abs(a) >= 0.005 for a in axes)
    timing = f"{hold['frames']} ticks"
    if rest:
        timing += f" then {rest[0]['frames']} neutral"
    if rest and rest[0].get("delivered") is False:
        timing += " · release unconfirmed"
    if row.get("loading_ticks"):
        timing += f" · {row['loading_ticks']} loading"
    return {
        "delivered": hold.get("delivered"),
        "buttons": " + ".join(buttons) or ("Analog" if active else "Neutral"),
        "axes": axes,
        "timing": timing,
    }


def phrase(row):
    if row["source"] == "boot":
        return "Opening screen"
    timing = sample_label(row)
    return (
        f"{row['source'].title()} · {row['input']} · {row['ticks'] / 60:.2f} s of requested inputs"
        + (f" · {lifecycle.describe(row['lifecycle'])}" if row.get("lifecycle") else "")
        + (f" · {timing}" if timing else "")
    )


BLIND_FORM = r"""
<script>
document.getElementById("labels").onsubmit = function(e) {
 e.preventDefault();
 const fields=[...document.querySelectorAll('select[data-check]')];
 const data=['trace,check,result,frame'];
 for (const select of fields){
  const name=select.dataset.check;
  const num=document.getElementById("cite-"+name);
  if(select.value!=="unknown"&&!num.value){
   num.required=true;num.reportValidity();num.required=false;return;
  }
  data.push([this.dataset.id,name,select.value,num.value].join(','));
 }
 const blob=new Blob([data.join("\r\n")+"\r\n"],{type:"text/csv"});
 const link=document.createElement("a");
 link.download="labels.csv";link.href=URL.createObjectURL(blob);link.click();
 setTimeout(()=>URL.revokeObjectURL(link.href),1500);
};
document.querySelectorAll("[data-cite]").forEach(button=>{
 button.onclick=()=>{document.getElementById("cite-"+button.dataset.cite).value=slider.value;};
});
</script>"""


def blind_sheet(path, trace, player, script):
    """The observer sees the commands and screens but no findings or actor cues."""
    name = escape(trace["game"]["title"])
    last = len(trace["frames"]) - 1
    fields = ""
    for k, question in trace["game"]["checks"].items():
        k = escape(k)
        fields += (
            f'<section class="check"><h3>{escape(question)}</h3>'
            f'<p><label>Result <select required data-check="{k}"><option value="">Choose</option>'
            "<option>seen</option><option>missed</option><option>unknown</option></select></label></p>"
            f'<label>Frame <input id="cite-{k}" type="number" min="0" max="{last}" step="1"></label> '
            f'<button type="button" data-cite="{k}">Cite current</button></section>'
        )
    body = (
        "<header><b>Couchmix &nbsp;/&nbsp; Recording review</b></header>"
        f"<h1>{name}</h1><p>Review this recording without opening the automated report. "
        "Choose seen for a visible event, missed for a visible failed attempt, and unknown when uncertain "
        "or the opportunity never arose. Cite the first clear evidence.</p>"
        f'<div class="split">{player}<form id="labels" data-id="{digest(trace)}">{fields}'
        '<p><button type="submit">Download labels.csv</button></p><small>Keep the file beside trace.json in '
        "this recording’s folder. No data is sent.</small></form></div>"
    )
    (path / "blind.html").write_text(
        PAGE.substitute(title=name, style=STYLE, body=body, script=script + BLIND_FORM)
    )


def startup_report(path, trace):
    title = escape(trace["game"]["title"])
    reason = escape(trace.get("error") or "No screen has been recorded yet.")
    logs = " · ".join(
        f'<a href="{name}">{label}</a>'
        for name, label in (
            ("trace.json", "Trial details"),
            ("controller.log", "Controller log"),
            ("game.log", "Game log"),
        )
        if (path / name).is_file()
    )
    status = "Startup interrupted" if trace["state"] == "interrupted" else "Starting"
    body = (
        f"<header><b>Couchmix &nbsp;/&nbsp; Playtest</b><nav>{logs}</nav></header>"
        f"<h1>{title}</h1><p>{MODES[trace['mode']]} · {device_name(trace)}</p>"
        f'<p class="notice"><b>{status} before the first screen</b><br>{reason}</p>'
        "<p>No gameplay was observed. This attempt is excluded from player outcomes.</p>"
    )
    (path / "report.html").write_text(
        PAGE.substitute(title=title, style=STYLE, body=body, script="")
    )
    errors, shutdown = split_messages(trace)
    write_json(
        path / "summary.json",
        {
            "device": trace["game"].get("device", "keyboard"),
            "state": trace["state"],
            "controller": None,
            "startup_error": trace.get("error"),
            "runtime_errors": errors,
            "shutdown_errors": shutdown,
            "measurements": None,
            "outcomes": {},
        },
    )


def render(path: Path, rules=PROFILES):
    trace = load_trace(path, allow_unstarted=True)
    if not trace["frames"]:
        startup_report(path, trace)
        return trace, None
    game = trace["game"]
    audit = resolve(path, trace, rules)
    stats = analyze(trace, audit)
    stats["opening_cycle"] = opening_cycle(path, trace, stats["first_play_sample"])
    stats["visible_prompts"] = cue_responses(path, trace, rules)
    stats["inspect_first"] = inspect_first(trace, audit, stats)
    observation_template(path, trace)
    rows = trace["frames"]
    checks = audit["checks"] if audit else {}
    matches = check_summary(path, resolved=audit) if audit and trace["state"] == "complete" else {}
    first = stats["first_play_sample"]
    chosen = first if first is not None else len(rows) - 1
    slides = [{"file": r["file"], "caption": phrase(r)} for r in rows]
    gamepad = game.get("device") == "gamepad"
    pads = trace["controller"].get("pads", [1]) if gamepad else []
    pad_markup = "".join(PAD.format(pad=i, suffix="" if i == 1 else i) for i in pads)
    if gamepad:
        for slide, row in zip(slides, rows, strict=True):
            slide["pads"] = [pad_readout(row, i) for i in pads]
    title = escape(game["title"])
    info = (
        escape(trace["model"] or "fixed inputs") if trace["mode"] != "manual" else "manual inputs"
    )
    nav = ['<a href="trace.json">Input log</a>', '<a href="observations.csv">Observer sheet</a>']
    nav.append('<a href="blind.html">Blind review</a>')
    if (path / "review.json").exists():
        nav.append('<a href="review.json">Raw model review</a>')
        for i, old in enumerate(sorted((path / "history").glob("review-*.json")), 1):
            nav.append(f'<a href="history/{quote(old.name)}">Previous review {i}</a>')
    header = (
        f"<header><b>Couchmix &nbsp;/&nbsp; Playtest</b><nav>{''.join(nav)}</nav></header>"
        f'<h1>{title}</h1><div class="line"><b>{MODES[trace["mode"]]} · {device_name(trace)} · {info}</b>'
        f'<span class="muted">{len(rows)} screens · {stats["decisions"]} moves · {stats["input_seconds"]:.2f} s requested</span></div>'
        f"<p>{escape(game['brief'])}</p>"
    )
    build = trace["source"]
    stamp = build.get("revision", "")[:9] or "no Git revision"
    program = build.get("program_sha256", "")[:9]
    changes = " · local changes" if build.get("dirty") else ""
    hash_info = " · program " + program if program else " · entry file fingerprint only"
    header += (
        f'<p class="muted">{escape(trace["created"])} · {escape(stamp + changes + hash_info)}'
        f" · seed {trace['seed']} · condition {condition(trace)[:8]}</p>"
    )
    controller = controller_summary(trace)
    header += input_evidence(controller, trace)
    errors, shutdown = split_messages(trace)
    for label, issues in (("Runtime error", errors), ("At shutdown", shutdown)):
        if issues:
            messages = "<br>".join(escape(message) for message in issues)
            log = '<a href="game.log">Game log</a>' if (path / "game.log").is_file() else "Game log"
            header += f'<p class="notice"><b>{label} · {log}</b><br>{messages}</p>'
    if trace["state"] != "complete":
        header += f'<p class="notice">Incomplete trial. {escape(trace.get("error", "Recording stopped before completion."))}</p>'
    if trace.get("baseline_source") and trace["baseline_source"] != trace["source"]:
        header += '<p class="notice">This replay uses a different build fingerprint from its original recording.</p>'
    if trace.get("clock_note"):
        header += f'<p class="notice">{escape(trace["clock_note"])}</p>'
    if (trace.get("runtime", {}).get("virtual_clock") or {}).get("stop_timeouts"):
        header += '<p class="notice">At least one pause timed out. Engine time may include those pauses.</p>'
    if trace["mode"] == "idle":
        header += '<p class="notice">All controls returned to neutral after setup. The waits preserve the scripted route’s timing. Inspect unexpected progress for automatic actions or false alarms.</p>'
    if trace["mode"] in ("route", "replay", "guided"):
        header += '<p class="muted">Assisted trial. Scripted choices cannot demonstrate that a new player would find a control.</p>'
    evidence = ""
    for key, question in game["checks"].items():
        item = checks.get(
            key,
            {
                "result": "unknown",
                "frame": None,
                "evidence": "Not evaluated.",
                "origin": "unobserved",
            },
        )
        origin = {
            "reference": "Reference trial",
            "match": "Visual match",
            "model": "Model judgment",
            "unobserved": "No evidence",
        }[item["origin"]]
        result = item["result"]
        note = ""
        if "visual_result" in item:
            note = f'<p class="notice">Check this screen. Visual cue indicated {item["visual_result"]}, model indicated {item["model_result"]}. Excluded from agreement.</p>'
        if "input_conflict" in item:
            note = f'<p class="notice">{escape(item["input_conflict"])}</p>'
        votes = matches.get(key)
        if votes and votes["people"]:
            note += f'<p class="muted">Observed players · {escape(str(votes["outcomes"]))}</p>'
        evidence += (
            f'<section class="check"><div class="line"><span class="status {result}">{result} · {origin}</span>'
            f"{frame_link(item['frame'])}</div><h3>{escape(key.replace('_', ' ').capitalize())}</h3>"
            f"{escape(item['evidence'])}{note}<br><small>{escape(question)}</small></section>"
        )

    def screen(initial):
        return (
            f'<div class="screen"><img id="frame" src="{rows[initial]["file"]}" alt="Current game screen">'
            f'<div class="controls"><button id="back" aria-label="Previous screen">←</button>'
            f'<input type="range" id="slider" min="0" max="{len(rows) - 1}" value="{initial}" aria-label="Screen">'
            f'<button id="next" aria-label="Next screen">→</button><span id="position"></span></div>'
            f'{pad_markup}<p id="caption" aria-live="polite"></p></div>'
        )

    viewer = f'<div class="split">{screen(chosen)}<div>{evidence}</div></div>'
    prompts = ""
    if stats["visible_prompts"]:
        prompts = "<h2>What followed a visible prompt?</h2>"
        for item in stats["visible_prompts"].values():
            prompt = escape(item["evidence"])
            example = " · reference recording" if item["reference"] else ""
            prompts += (
                f"<article><p>{frame_link(item['first'])} {prompt}<small>{example}</small></p>"
            )
            response = item["command"]
            if response:
                held = (
                    " · already held " + ", ".join(response["already_down"])
                    if response["already_down"]
                    else ""
                )
                mapping = "includes" if response["includes_expected"] else "does not include"
                expected = escape(", ".join(item["expected"]))
                prompts += (
                    f"<p>Next input {frame_link(response['frame'])} <b>{escape(response['input'])}</b> "
                    f"<small>{escape(response['source'] + held)}</small></p>"
                    f'<p class="muted">This command {mapping} a listed control ({expected}). '
                    "Check the screen for its effect.</p>"
                )
            else:
                prompts += '<p class="muted">No input recorded while the cue was visible.</p>'
            prompts += "</article>"
    notes = "<h2>What to check with players</h2>"
    if trace["mode"] == "idle":
        notes += "<p>Experience judgments are withheld because the tester sent no play inputs.</p>"
    elif audit and audit.get("model") and not audit["conflicts"]:
        categories = [key for key in DIMENSIONS if key in audit]
        layout = "cards" if len(categories) == 3 else "pairs"
        notes += f'<p class="muted">Model observations and proposed tests. No player ratings are inferred.</p><div class="{layout}">'
        for category in categories:
            item = audit[category]
            refs = "".join(frame_link(i) for i in sorted(set(item["frames"])))
            notes += (
                f'<article><div class="tag">{category}</div><h3>{HEADINGS[category]}</h3>'
                f'<p>{escape(item["observation"])}</p><p class="muted">{escape(item["test"])}</p>'
                f'<div class="frames">{refs}</div></article>'
            )
        notes += "</div>"
    elif audit and audit["conflicts"]:
        notes += '<p class="notice">A claim conflicts with a visual check or the recorded controls. The experience notes are withheld pending inspection. The original response remains in the raw model review.</p>'
    else:
        notes += "<p>No qualitative review yet. The recorded screens can be reviewed later.</p>"
    notes += f"<p><b>Ask after play</b> &nbsp;{escape(game['question'])}</p>"
    variation = stats["variation_bits"]
    metrics = (
        f"<h2>Behavioral evidence</h2><p>{stats['setup']} setup moves · "
        f"{stats['loading_seconds']:.2f} s extra loading time · {stats['decision_seconds']:.1f} s waiting for decisions</p>"
        '<p class="muted">The game advances in bursts. These times cannot measure human reactions or controller latency.</p>'
    )
    if cycle := stats["opening_cycle"]:
        controls = " and ".join(escape(rows[i]["input"].partition(":")[0]) for i in cycle["frames"][:2])
        links = " ".join(frame_link(i) for i in cycle["frames"])
        metrics += (
            f"<p>Two opening screens revisited · alternating <b>{controls}</b> {links}</p>"
            '<p class="muted">These screens looked similar every other turn. Revisiting them may have been intentional.</p>'
        )
    for sequence in stats["opening_repeats"]:
        challenge = escape(rows[sequence["frames"][0]]["input"].partition(":")[0])
        links = " ".join(frame_link(i) for i in sequence["frames"])
        metrics += (
            f"<p>Before verified play · <b>{challenge}</b> pressed {len(sequence['frames'])} times {links}</p>"
            '<p class="muted">Repeated presses may be required to advance. Check what changed between them.</p>'
        )
    if stats["responses"]:
        metrics += "<p>First input after each visible check</p>"
        for check, response in stats["responses"].items():
            suffix = " · continued hold" if response["continued_hold"] else ""
            metrics += (
                f"<p>{escape(check)} {frame_link(response['after'])} → "
                f"<code>{escape(response['input'])}</code> {frame_link(response['frame'])} "
                f"<small>{escape(response['source'])}{suffix}</small></p>"
            )
        metrics += '<p class="muted">A subsequent command may be unrelated to the cue. Check its effect on the next screen.</p>'
    if stats["repeated_after_release"]:
        metrics += (
            "<p>Repeated command after release &nbsp;"
            + " ".join(frame_link(i) for i in stats["repeated_after_release"])
            + '</p><p class="muted">Repeats can signal an experiment, a required action or a missed cue.</p>'
        )
    if stats["low_change"]:
        metrics += (
            "<p>Little visible change after input &nbsp;"
            + " ".join(frame_link(i) for i in stats["low_change"])
            + '</p><p class="muted">Small changes may include useful actions in a fixed-camera room.</p>'
        )
    if variation is not None:
        metrics += f'<p>Input variation · {variation:.3f} bits between the two halves of sampled play. {stats["distinct_chords"]} distinct input combinations.</p><p class="muted">This describes changes in inputs. It has no calibrated relationship to fun.</p>'
    table = '<h2>Screen by screen</h2><div class="scroll"><table><thead><tr><th>After</th><th>Who</th><th>Controls · hold · release</th><th>Seconds</th><th>Player cue before the input</th></tr></thead><tbody>'
    for r in rows:
        table += (
            f"<tr><td>{frame_link(r['id'])}</td><td>{escape(r['source'])}</td>"
            f"<td><code>{escape(r['input'] or '—')}</code></td><td>{r['ticks'] / 60:.2f}</td><td>{escape(r['cue'] or '—')}</td></tr>"
        )
    table += '</tbody></table></div><p class="muted">Hold and release are measured in 60 Hz ticks. Previous and next arrows step through sampled screens.</p>'
    script = (
        '<script type="application/json" id="slides">'
        + json.dumps(slides).replace("<", "\\u003c")
        + "</script>"
        + PLAYER
    )
    blind_sheet(path, trace, screen(0), script)
    html = PAGE.substitute(
        title=title,
        style=STYLE,
        body=header + viewer + prompts + notes + metrics + table,
        script=script,
    )
    (path / "report.html").write_text(html)
    write_json(
        path / "summary.json",
        {
            "device": game.get("device", "keyboard"),
            "rules_sha256": rule_id(game["slug"], rules, game.get("device")),
            "controller": controller,
            "runtime_errors": errors,
            "shutdown_errors": shutdown,
            "measurements": stats,
            "outcomes": checks,
            "observations": matches,
            "conflicts": audit["conflicts"] if audit else [],
        },
    )
    return trace, audit


BALLOT = r"""
<script>
const form=document.getElementById('ballot');
const questions=Array.from(form.querySelectorAll('select[name]'));
const saved=[];
const button=document.getElementById("save");
form.onsubmit=function(e){
 e.preventDefault();
 const order=document.getElementById('order').value;
 const values=questions.map(q=>q.value==="first"?order[0]:q.value==="second"?order[1]:q.value);
 saved.push([order,...values]);
 form.reset();
 document.getElementById("total").textContent=saved.length+" response"+(saved.length===1?"":"s")+" ready to save";
 button.disabled=false;
 document.getElementById("order").focus();
};
button.onclick=function(){
 const lines=[["order",...questions.map(q=>q.name)],...saved];
 const csv=lines.map(x=>x.join(",")).join("\r\n")+"\r\n";
 const blob=new Blob([csv],{type:"text/csv"});
 const a=document.createElement("a");
 a.href=URL.createObjectURL(blob);a.download="votes.csv";a.click();
 setTimeout(()=>URL.revokeObjectURL(a.href),1500);
};
</script>"""


def ballot_page(path, title):
    """A stand-alone response sheet without screenshots, paths or predictions."""
    body = (
        "<header><b>Couchmix &nbsp;/&nbsp; Player responses</b></header>"
        f"<h1>{escape(title)}</h1>"
        "<p>After trying both versions, think about each question separately. "
        "Choose both equally if the two felt the same, or neither if neither fits.</p>"
        '<form id="ballot"><article><h3>For the organizer</h3>'
        '<label>Play order <select id="order" required><option value="">Choose</option>'
        '<option value="AB">A then B</option><option value="BA">B then A</option></select></label>'
        '<p class="muted">Vary the order between sessions. Record one independent response at a time.</p>'
        "</article><h2>Your experience</h2>"
    )
    for name, question in QUESTIONS.items():
        body += (
            f'<article class="line"><label for="{name}"><b>{escape(question)}</b></label>'
            f'<select required name="{name}" id="{name}"><option value="">Choose</option>'
            '<option value="first">First</option><option value="second">Second</option>'
            '<option value="tie">Both equally</option><option value="neither">Neither</option>'
            "</select></article>"
        )
    body += (
        '<p><button type="submit">Add response</button></p></form>'
        '<h2>Save this session</h2><span id="total" aria-live="polite">No responses yet</span> '
        '<button disabled id="save">Download votes.csv</button>'
        '<p class="muted">Keep this page open until you download the responses. Each download '
        "contains all responses from this page session. Closing or refreshing the page clears them. "
        "No names are collected and no data is sent.</p>"
    )
    (path / "ballot.html").write_text(
        PAGE.substitute(title=escape(title), style=STYLE, body=body, script=BALLOT)
    )


def pair_page(path: Path):
    data = json.loads((path / "comparison.json").read_text())
    summary = vote_summary(path)
    ballot_page(path, data["game"])
    heading = escape(data["game"]) + " · paired trials"
    body = (
        "<header><b>Couchmix &nbsp;/&nbsp; Playtest</b><nav>"
        '<a href="comparison.json">Model responses</a><a href="ballot.html">Blank ballot</a><a href="votes.csv">Votes</a>'
        "</nav></header>"
        f"<h1>{heading}</h1>"
        "<p>One reviewer saw two anonymous recordings in both orders. Each column uses the original trial letters. "
        "Disagreement yields an unknown prediction.</p>"
    )
    if data.get("presentation_seed") is None:
        body += '<p class="notice">Pilot comparison. Seed was not held fixed across presentations. A change of vote cannot be attributed to order alone.</p>'
    else:
        body += f'<p class="muted">Both presentations used seed {int(data["presentation_seed"])}. Agreement is a stability check only.</p>'
    for message in data["warnings"]:
        body += f'<p class="notice">{escape(message)}</p>'
    body += '<div class="pairs">'
    for letter in "AB":
        folder = Path(data["paths"][letter])
        if not (folder / "trace.json").is_file():
            body += f"<article>Recording {letter} is unavailable on this computer.</article>"
            continue
        trace = load_trace(folder)
        if digest(trace) != data["traces"][letter]:
            raise ValueError(f"Recording {letter} has changed since the comparison")
        url = quote(os.path.relpath(folder, path))
        caption = escape(folder.parent.name + "/" + folder.name)
        last = trace["frames"][-1]
        body += (
            f'<a class="tile" href="{url}/report.html"><img src="{url}/{last["file"]}" '
            f'alt="Final screen of {letter}"><div><b>{letter}</b> · {caption}</div></a>'
        )
    body += (
        '</div><h2>Order check</h2><div class="scroll"><table><thead><tr>'
        "<th>Question</th><th>A shown first</th><th>B shown first</th>"
        "<th>Prediction</th><th>Player choices</th></tr></thead><tbody>"
    )
    for key, question in QUESTIONS.items():
        item = data["dimensions"][key]
        choices = summary["dimensions"][key]
        votes = (
            " · ".join(f"{k} {n}" for k, n in choices["votes"].items())
            if summary["responses"]
            else "None collected"
        )
        body += (
            f"<tr><td>{escape(question)}</td><td>{escape(item['forward']['choice'])}</td>"
            f"<td>{escape(item['reversed']['choice'])}</td>"
            f"<td><b>{escape(item['prediction'])}</b></td><td>{votes}</td></tr>"
        )
    body += (
        "</tbody></table></div><p>These are uncalibrated predictions. Have people play both versions "
        "before revealing the predictions. Use the original A and B labels even when B was played first.</p>"
        '<h2>Cited screens</h2><p class="muted">Frame numbers below always refer to the original A and B. '
        "In the second raw explanation the reviewer called the original B “A” and the original A “B”.</p>"
    )
    for k, question in QUESTIONS.items():
        body += f"<article><h3>{escape(question)}</h3>"
        for name, order in (("forward", "A shown first"), ("reversed", "B shown first")):
            judgment = data["dimensions"][k][name]
            links = []
            for side in "AB":
                frame = judgment[side.lower()]
                url = quote(os.path.relpath(data["paths"][side], path))
                links.append(f'<a href="{url}/screens/{frame:03}.jpg">{side} #{frame}</a>')
            body += (
                f"<p><b>{order}</b> · {' · '.join(links)}</p><p>{escape(judgment['reason'])}</p>"
            )
        body += "</article><br>"
    (path / "comparison.html").write_text(
        PAGE.substitute(title=heading, style=STYLE, body=body, script="")
    )


FILTER = """
<script>
const picker=document.getElementById('game');
const device=document.getElementById('device');
function selectGame(){
 document.querySelectorAll('[data-game]').forEach(item=>{
  item.hidden=(!!picker.value && item.dataset.game!==picker.value) ||
    (!!device?.value && item.dataset.device!==device.value);
 });
 for(const section of document.querySelectorAll('#moments,.experiments')){
  section.hidden=!section.querySelector('[data-game]:not([hidden])');
 }
 const cards=document.querySelectorAll('.tile:not([hidden])');
 const partial=[...cards].filter(item=>item.dataset.partial).length;
 const states=[...cards].reduce((n,card)=>n+Number(card.dataset.states),0);
 document.getElementById('count').textContent=(cards.length-partial)+' complete'+
   (partial?' · '+partial+' interrupted':'')+(states?' · '+states+' pad states verified':'');
}
picker.addEventListener('change',selectGame);
device?.addEventListener('change',selectGame);
selectGame();
</script>"""


def filters(titles, mixed):
    devices = (
        '<label>Input<select id="device"><option value="gamepad" selected>Couchmix gamepads</option>'
        '<option value="keyboard">Keyboard</option><option value="">All inputs</option></select></label>'
        if mixed
        else ""
    )
    choices = "".join(f"<option>{escape(title)}</option>" for title in sorted(set(titles.values())))
    return (
        '<div class="scope"><label>Game<select id="game"><option value="">All games</option>'
        + choices
        + "</select></label>"
        + devices
        + '<output id="count" for="game"></output>'
        '<a href="#trials">Trials</a><a href="#outcomes">Outcomes</a></div>'
    )


def experiments(path, titles, devices):
    links = []
    for file in sorted(path.rglob("comparison.json")):
        if not file.resolve().is_relative_to(path.resolve()):
            continue
        pair_page(file.parent)
        data = json.loads(file.read_text())
        url = quote((file.parent / "comparison.html").relative_to(path).as_posix())
        label = (
            "paired predictions"
            if data.get("presentation_seed") is not None
            else "pilot predictions"
        )
        title = escape(data["game"])
        device = escape(data.get("device", "keyboard"))
        links.append(
            f'<a data-game="{title}" data-device="{device}" href="{url}">{title} · {label}</a>'
        )
    for file in sorted(path.rglob("sweep.json")):
        if file.parent == path or not file.resolve().is_relative_to(path.resolve()):
            continue
        data = json.loads(file.read_text())
        url = quote((file.parent / "index.html").relative_to(path).as_posix())
        title = escape(titles.get(data["game"], data["game"]))
        if data.get("kind") == "commands" and data.get("original") is None:
            label = f"next move · {int(data['trials'][0]['ticks'])} ticks"
        else:
            test = "input" if data.get("kind") == "commands" else "timing"
            label = f"{test} at #{int(data['move'])}"
        status = file.parent / "sweep-checks.json"
        if status.is_file():
            checks = json.loads(status.read_text())
            if not checks["matched_build_fingerprints"]:
                label += " · build changed"
            elif not checks["matched_commands"]:
                label += " · other inputs changed"
        first = file.parent / data["trials"][0]["path"]
        device = escape(devices.get(first, data.get("device", "keyboard")))
        label += " · " + escape(file.parent.name.replace("-", " "))
        links.append(
            f'<a data-game="{title}" data-device="{device}" href="{url}">{title} · {label}</a>'
        )
    return '<div class="experiments">' + "".join(links) + "</div>" if links else ""


def review_queue(findings):
    if not findings:
        return ""
    body = (
        '<section id="moments"><h2>Moments to inspect</h2>'
        '<p class="muted">One suggestion per open-ended recording when evidence is available. '
        "Inspect the cited frame and its neighbors. They do not establish human preferences.</p>"
        '<div class="scroll"><table><thead><tr><th>Game</th><th>Recording</th><th>Why look here?</th>'
        "<th>Evidence or proposed test</th></tr></thead><tbody>"
    )
    for item in findings:
        url = quote(item["path"]) + "/report.html#frame-" + str(item["frame"])
        body += (
            f'<tr data-game="{escape(item["game"])}" data-device="{escape(item["device"])}"><td><b>{escape(item["game"])}</b></td>'
            f'<td><a href="{url}">{escape(item["path"])} #{item["frame"]}</a></td>'
            f"<td>{escape(item['reason'])}</td><td>{escape(item['detail'])}</td></tr>"
        )
    return body + "</tbody></table></div></section>"


def check_sweep(path, study, recordings):
    """Test the single-change assumption across actual recorded commands."""
    move = study["move"]
    commands = study.get("kind") == "commands"
    controls = set()
    builds = set()
    images = set()
    for case in study["trials"]:
        name = case["path"]
        if name not in recordings:
            raise ValueError(f"Missing recorded sweep case {name}")
        trace = recordings[name]
        if trace["state"] != "complete" or not 1 <= move < len(trace["frames"]):
            raise ValueError(f"Incomplete sweep case {name}")
        rows = trace["frames"]
        images.add(hashlib.sha256((path / name / rows[move - 1]["file"]).read_bytes()).hexdigest())
        builds.add(json.dumps(trace["source"], sort_keys=True))
        command = Step.parse(rows[move]["input"])
        variant = command.ticks if commands else (command.pads, command.rest)
        controls.add(
            (
                trace["game"]["slug"],
                trace["game"]["boot"],
                roster.signature(trace),
                trace["ticks_per_second"],
                tuple(r["input"] for r in rows if r["id"] != move),
                variant,
            )
        )
    result = {
        "recordings": len(study["trials"]),
        "move": move,
        "matched_commands": len(controls) == 1,
        "matched_build_fingerprints": len(builds) == 1,
        "identical_preceding_images": len(images) == 1,
        "program_fingerprints": all(t["source"].get("program_sha256") for t in recordings.values()),
    }
    write_json(path / "sweep-checks.json", result)
    return result


def sweep_notice(checks):
    messages = []
    if not checks["matched_commands"]:
        messages.append(
            "Other recorded inputs or timing settings also differ. This test cannot isolate the selected change."
        )
    if not checks["matched_build_fingerprints"]:
        messages.append("Build metadata changed during replay. Repeat on a stable build.")
    if not checks["program_fingerprints"]:
        messages.append(
            "These older traces identify only the entry file and available Git metadata."
        )
    if not checks["identical_preceding_images"]:
        messages.append(
            "Screens just before the selected move differ. Check the starting position and any animated elements."
        )
    info = (
        " ".join(messages)
        if messages
        else "Inputs outside this move, build fingerprints and preceding images matched."
    )
    style = (
        "notice"
        if not checks["matched_commands"] or not checks["matched_build_fingerprints"]
        else "muted"
    )
    return f'<p class="{style}">{info} <a href="sweep-checks.json">Replay checks</a></p>'


def index(path: Path, rules=PROFILES):
    expected = {}
    for plan in path.rglob("batch.json"):
        if not plan.resolve().is_relative_to(path.resolve()):
            continue
        batch = json.loads(plan.read_text())
        expected[plan.parent] = {row["profile"]["slug"]: row["source"] for row in batch["games"]}
    changed = {}
    trials = []
    tiles = []
    conditions = {}
    titles = {}
    priority = {}
    findings = []
    recordings = {}
    devices = {}
    sweepfile = path / "sweep.json"
    sweep = json.loads(sweepfile.read_text()) if sweepfile.is_file() else None
    cases = {t["path"]: t for t in sweep["trials"]} if sweep else {}
    commands = sweep and sweep.get("kind") == "commands"
    for folder in sorted(p.parent for p in path.rglob("trace.json")):
        if not folder.resolve().is_relative_to(path.resolve()):
            continue
        if not (folder / "trace.json").resolve().is_relative_to(path.resolve()):
            continue
        trial, audit = render(folder, rules)
        trials.append((trial, audit))
        relative = folder.relative_to(path).as_posix()
        slug = trial["game"]["slug"]
        titles[slug] = trial["game"]["title"]
        device = devices[folder] = trial["game"].get("device", "keyboard")
        plan = next((expected[p] for p in folder.parents if p in expected), {})
        if slug in plan and trial["source"] != plan[slug]:
            changed.setdefault((titles[slug], device), []).append(relative)
        url = quote(relative)
        conditions.setdefault(condition(trial), []).append(relative)
        partial = trial["state"] != "complete"
        priority[relative] = (partial, not audit, not trial["frames"])
        if not trial["frames"]:
            status = "Startup interrupted" if trial["state"] == "interrupted" else "Starting"
            title = escape(titles[slug])
            tiles.append(
                f'<a class="tile" data-game="{title}" data-device="{escape(device)}" '
                f'data-partial="yes" data-states="0" href="{url}/report.html">'
                f'<div><p class="tag">{MODES[trial["mode"]]} · {device_name(trial)}</p>'
                f'<h3>{title}</h3><p class="warn">{status} before the first screen</p>'
                f"<small>{escape(relative)}</small></div></a>"
            )
            continue
        summary = json.loads((folder / "summary.json").read_text())
        stats = summary["measurements"]
        controller = summary["controller"] or {}
        states = controller.get("verified_states", controller.get("verified_intervals", 0))
        if stats["inspect_first"]:
            findings.append(
                {
                    "path": relative,
                    "game": trial["game"]["title"],
                    "device": device,
                    **stats["inspect_first"],
                }
            )
        start = stats["first_play_sample"]
        row = trial["frames"][start if start is not None else -1]
        label = MODES[trial["mode"]] if trial["state"] == "complete" else "Interrupted"
        target = f"{url}/report.html"
        caption = escape(trial["game"]["title"])
        detail = escape(relative)
        if relative in cases:
            recordings[relative] = trial
            case = cases[relative]
            row = trial["frames"][-1]
            checks = {k: entry["result"] for k, entry in audit["checks"].items()} if audit else {}
            label = "Final screen"
            caption = (
                str(case["frames"]) + " ticks · " + escape(trial["frames"][sweep["move"]]["input"])
            )
            detail = escape(" · ".join(f"{k} {v}" for k, v in checks.items()) or "Unchecked")
            if commands:
                row = trial["frames"][sweep["move"]]
                label = f"Immediately after #{sweep['move']}"
                caption = escape(row["input"])
                detail = "Whole recording · " + detail
            target += f"#frame-{row['id']}"
        elif audit and audit.get("conflicts"):
            detail += ' · <b class="warn">Disputed evidence</b>'
        if summary["runtime_errors"]:
            detail += ' · <b class="warn">Runtime error</b>'
        elif summary["shutdown_errors"]:
            detail += ' · <b class="warn">Shutdown warning</b>'
        tiles.append(
            f'<a class="tile" href="{target}" data-game="{escape(titles[slug])}"'
            f' data-device="{escape(device)}" data-states="{states}" data-partial="{"yes" if partial else ""}"><img alt="" loading="lazy" src="{url}/{row["file"]}">'
            f'<div><p class="tag">{label} · {device_name(trial)} · {len(trial["frames"])} screens</p>'
            f"<h3>{caption}</h3><small>{detail}</small></div></a>"
        )
    if not trials:
        raise ValueError(f"No recorded trials in {path}")
    groups = aggregate(trials)
    for group in groups:
        group["recordings"] = sorted(conditions[group["condition"]], key=priority.get)
    write_json(path / "study.json", groups)
    mixed = len(set(devices.values())) > 1
    multi = (len(set(titles.values())) > 1 or mixed) and not sweep
    warnings = "".join(
        f'<p class="notice" data-game="{escape(title)}" data-device="{escape(device)}">The build fingerprint changed between planning and launch for '
        + escape(", ".join(paths))
        + ". Use the recorded trial fingerprints before comparing results.</p>"
        for (title, device), paths in sorted(changed.items())
    )
    intro = (
        "<h1>Playtest recordings</h1><p>Open a trial to inspect the inputs, screenshots and evidence.</p>"
        + (filters(titles, mixed) if multi else "")
        + warnings
        + experiments(path, titles, devices)
        + review_queue(sorted(findings, key=lambda x: (x["game"], x["path"])))
    )
    if commands and sweep["original"] is None:
        intro = (
            f"<h1>{escape(trials[0][0]['game']['title'])} · next move</h1>"
            f"<p>Replay the recorded inputs, then try one extra command at #{sweep['move']}. "
            "Each card shows the result after the same number of additional ticks.</p>"
            '<p><a href="sweep.json">Original test data</a></p>'
        )
    elif commands:
        intro = (
            f"<h1>{escape(trials[0][0]['game']['title'])} · input test</h1>"
            f"<p>Move #{sweep['move']} originally sent <code>{escape(sweep['original'])}</code>. "
            "Each replacement uses the same total number of ticks. The cards show its immediate result. "
            "All other commands stay the same.</p>"
            '<p class="muted">A different held input may carry into the next move. '
            '<a href="sweep.json">Original test data</a></p>'
        )
    elif sweep:
        intro = (
            f"<h1>{escape(trials[0][0]['game']['title'])} · timing test</h1>"
            f"<p>Move #{sweep['move']} originally sent <code>{escape(sweep['original'])}</code>. "
            "Only the hold duration changes. Each card shows the final screen after the full sequence.</p>"
            '<p class="muted">Unknown can mean a cue was absent. Look at the final screens before drawing conclusions. '
            'Longer holds also advance the game clock. <a href="sweep.json">Original sweep data</a></p>'
        )
    if sweep:
        intro += sweep_notice(check_sweep(path, sweep, recordings))
    layout = "pairs" if sweep and len(tiles) in (2, 4) else "cards"
    body = (
        '<header><b>Couchmix &nbsp;/&nbsp; Playtest</b><a href="study.json">Study data</a></header>'
        + intro
        + f'<h2 id="trials">Trials</h2><div class="{layout}">'
        + "".join(tiles)
        + '</div><h2 id="outcomes">Observed outcomes</h2>'
        '<p class="muted">Unknown includes unobserved events and disputed checks. Unreviewed and interrupted trials are excluded. Checks used to fit a detector appear under Reference only. Select a condition to open its first example.</p>'
        '<div class="scroll"><table><thead><tr><th>Game</th><th>Condition</th><th>Check</th><th>Seen</th><th>Missed</th><th>Unknown</th><th>Reference</th></tr></thead><tbody>'
    )
    for group in groups:
        example = group["recordings"][0]
        device = group["device"]
        if group["roster"]:
            device += " (" + ", ".join(group["roster"]) + ")"
        counted = group["total"] - group["interrupted"] - group["unreviewed"]
        for k, count in group["checks"].items():
            body += (
                f'<tr data-game="{escape(group["game"])}" data-device="{escape(group["device"])}"><td>{escape(group["game"])}</td>'
                f'<td><a href="{quote(example)}/report.html">'
                f"{escape(example)}</a> · {MODES[group['mode']]} · {escape(device)} · {group['budget']} inputs"
                f" · {counted} of {group['total']} evaluated</td><td>{escape(k)}</td><td>{count['seen']}</td>"
                f"<td>{count['missed']}</td><td>{count['unknown']}</td><td>{group['references'][k]}</td></tr>"
            )
    body += "</tbody></table></div>"
    (path / "index.html").write_text(
        PAGE.substitute(title="Recordings", style=STYLE, body=body, script=FILTER if multi else "")
    )
    return groups
