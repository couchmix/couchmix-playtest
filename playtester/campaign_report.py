"""Offline Markdown and interactive HTML reports for persistent playtest campaigns."""

from __future__ import annotations

import contextlib
from html import escape
from pathlib import Path
from urllib.parse import quote

from . import campaign_page, state
from .campaign import (
    CATEGORIES,
    SEVERITIES,
    SEVERITY_RANK,
    compute_coverage,
    load_campaign,
)
from .live import PRIMARY_CONTROLS
from .report import PAGE, STYLE, render

CAMPAIGN_STYLE = (
    STYLE
    + """
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:18px 0 24px}
.kpi{background:white;border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:24px;letter-spacing:-.03em;color:var(--ink)}
.kpi span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;font-weight:650}
.filters{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0 18px}
.chip{font-size:13px;padding:5px 11px;border-radius:999px;background:#e4ece8;border:1px solid transparent;cursor:pointer}
.chip.active{background:var(--green);color:white}
.findings{display:grid;gap:16px;margin:14px 0 28px}
.finding{background:white;border:1px solid var(--line);border-left:5px solid var(--green);border-radius:12px;padding:18px 20px}
.finding.sev-blocker{border-left-color:#b42318}.finding.sev-major{border-left-color:#d57537}
.finding.sev-minor{border-left-color:#ca8a04}.finding.sev-polish{border-left-color:#4b6b75}
.finding.sev-preserve{border-left-color:#116c60;background:#f7fbf9}
.badges{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
.badge{font-size:11px;font-weight:760;letter-spacing:.08em;text-transform:uppercase;padding:3px 8px;border-radius:999px}
.b-blocker{background:#fee4e2;color:#912018}.b-major{background:#ffedd5;color:#9a3412}
.b-minor{background:#fef9c3;color:#854d0e}.b-polish{background:#e2e8f0;color:#334155}
.b-preserve{background:#d9eee6;color:#0f5a4f}.b-cat{background:#eef2f0;color:#27434b}
.b-status{background:#f1f5f9;color:#475569}
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px;margin:12px 0}
.gallery a{display:block;background:#102027;border-radius:8px;overflow:hidden;text-decoration:none}
.gallery img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#071115}
.gallery span{display:block;padding:5px 8px;font-size:12px;color:#d9e6e7}
.pad-grid{display:flex;flex-wrap:wrap;gap:7px;margin:10px 0 18px}
.ctrl{font-size:12px;padding:4px 9px;border-radius:6px;border:1px solid var(--line);background:white;color:var(--muted)}
.ctrl.used{background:#dff1ea;border-color:#9fd3c1;color:#0f5247;font-weight:640}
.meta-list{display:grid;gap:6px;margin:10px 0 0;font-size:14px}
.meta-list code{background:#edf2ef;padding:1px 5px;border-radius:4px}
"""
)

FILTER_SCRIPT = """<script>
const cards=[...document.querySelectorAll('.finding')];
let activeCat='all', activeSev='all';
function apply(){
  let shown=0;
  for(const c of cards){
    const ok=(activeCat==='all'||c.dataset.cat===activeCat)&&(activeSev==='all'||c.dataset.sev===activeSev);
    c.hidden=!ok;
    if(ok)shown++;
  }
  const out=document.getElementById('shown-count');
  if(out)out.textContent=shown+' of '+cards.length+' findings shown';
}
document.querySelectorAll('[data-filter-cat]').forEach(btn=>btn.onclick=()=>{
  activeCat=btn.dataset.filterCat;
  document.querySelectorAll('[data-filter-cat]').forEach(b=>b.classList.toggle('active',b===btn));
  apply();
});
document.querySelectorAll('[data-filter-sev]').forEach(btn=>btn.onclick=()=>{
  activeSev=btn.dataset.filterSev;
  document.querySelectorAll('[data-filter-sev]').forEach(b=>b.classList.toggle('active',b===btn));
  apply();
});
apply();
</script>"""


def _href(rel: str) -> str:
    return quote(rel, safe="/:")


def render_summary_md(directory: Path, campaign: dict, notebook: dict, coverage: dict, findings: list[dict]) -> str:
    game = campaign["game"]
    confirmed = [f for f in findings if f["status"] == "confirmed"]
    hypotheses = [f for f in findings if f["status"] == "hypothesis"]
    issues = [f for f in confirmed if f["severity"] != "preserve"]
    preserves = [f for f in confirmed if f["severity"] == "preserve"]
    issues.sort(key=lambda f: (SEVERITY_RANK.get(f["severity"], 99), f["id"]))

    lines = [
        f"# Playtest Campaign — {game['title']}",
        "",
        f"- **Game**: `{game['slug']}` ({game['kind']}, {game.get('players', 1)}P)",
        f"- **Phase**: `{campaign.get('phase', 'cold-start')}` · **Updated**: {campaign.get('updated', '')}",
        f"- **Goal**: {campaign.get('goal', '')}",
        f"- **Coverage**: {coverage['sessions_total']} sessions, {coverage['total_steps']} steps "
        f"({coverage['total_play_seconds']}s active play), {coverage['unique_screens']} unique screens, "
        f"{len(coverage['controls_tried'])}/{len(PRIMARY_CONTROLS)} controls exercised "
        f"({coverage['control_coverage_pct']}%)"
        + (f", avg {coverage['avg_active_fps']} active FPS" if coverage.get("avg_active_fps") else ""),
        f"- **Audio**: {campaign_page.audio_notice(coverage)}",
        "",
    ]

    if issues:
        lines += ["## Confirmed Findings", ""]
        for f in issues:
            lines.append(f"### [{f['severity'].upper()}] {f['id']} ({f['category']}): {f['title']}")
            lines.append("")
            lines.append(f["summary"])
            if f.get("player_impact"):
                lines.append(f"- **Player impact**: {f['player_impact']}")
            if f.get("recommendation"):
                lines.append(f"- **Suggested fix**: {f['recommendation']}")
            if f.get("verification"):
                lines.append(f"- **How to verify**: {f['verification']}")
            if f.get("repro_inputs"):
                lines.append(f"- **Repro inputs**: `{' -> '.join(f['repro_inputs'])}`")
            if f.get("source_ref"):
                lines.append(f"- **Source**: `{f['source_ref']}`")
            if f.get("evidence_files"):
                ev = ", ".join(f"[{Path(p).name}]({p})" for p in f["evidence_files"])
                lines.append(f"- **Evidence**: {ev}")
            elif f.get("session") and f.get("frames"):
                frames_str = ", ".join(f"#{n}" for n in f["frames"])
                lines.append(f"- **Evidence**: session `{f['session']}` frames {frames_str}")
            lines.append("")
    else:
        lines += ["## Confirmed Findings", "", "_No confirmed defects recorded yet._", ""]

    if preserves:
        lines += ["## What Worked (Preserve)", ""]
        for f in preserves:
            lines.append(f"- **{f['id']} ({f['category']}) — {f['title']}**: {f['summary']}")
            if f.get("evidence_files"):
                ev = ", ".join(f"[{Path(p).name}]({p})" for p in f["evidence_files"])
                lines.append(f"  - Evidence: {ev}")
        lines.append("")

    if hypotheses:
        lines += ["## Open Hypotheses (Unconfirmed)", ""]
        for f in hypotheses:
            lines.append(f"- **{f['id']} [{f['severity']}/{f['category']}] — {f['title']}**: {f['summary']}")
        lines.append("")

    if coverage.get("runtime_errors"):
        lines += ["## Runtime Errors Observed", ""]
        for err in coverage["runtime_errors"]:
            lines.append(f"- `{err}`")
        lines.append("")

    lines += ["## Exploration & Coverage", ""]
    if notebook.get("explored"):
        lines.append("- **Areas & flows explored**: " + "; ".join(notebook["explored"]))
    if notebook.get("discovered_controls"):
        ctrls = ", ".join(f"`{k}` ({v})" for k, v in sorted(notebook["discovered_controls"].items()))
        lines.append(f"- **Discovered controls**: {ctrls}")
    if coverage["controls_untried"]:
        lines.append("- **Untried controls**: " + ", ".join(f"`{c}`" for c in coverage["controls_untried"]))
    if coverage.get("open_leads"):
        lines.append("- **Open leads**: " + "; ".join(f"{x['id']}: {x['text']}" for x in coverage["open_leads"]))
    lines.append("")

    if coverage["sessions"]:
        lines += [
            "## Sessions",
            "",
            "| Session | Mode | State | Steps | Play (s) | Unique screens | Active FPS | Errors | Report |",
            "|---|---|---|---:|---:|---:|---:|---:|---|",
        ]
        for s in coverage["sessions"]:
            fps = f"{s['active_fps']}" if s["active_fps"] is not None else "—"
            rep_rel = f"{s['path']}/report.html"
            rep_link = f"[report]({rep_rel})" if (directory / rep_rel).is_file() else "—"
            lines.append(
                f"| `{s['name']}` | {s['mode']} | {s['state']} | {s['steps']} | "
                f"{s['play_seconds']} | {s['unique_screens']} | {fps} | {s['runtime_errors']} | {rep_link} |"
            )
        lines.append("")

    return "\n".join(lines)


def _render_finding_card(directory: Path, f: dict, note: str = "") -> str:
    sev = f["severity"]
    cat = f["category"]
    status = f["status"]
    gallery_items = []
    for rel in f.get("evidence_files", []):
        p = Path(rel)
        if not p.is_absolute():
            exists = (directory / rel).is_file()
            href = _href(rel)
        else:
            exists = p.is_file()
            href = "file://" + quote(str(p))
        if exists and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            gallery_items.append(
                f'<a href="{href}"><img src="{href}" alt="{escape(p.name)}" loading="lazy">'
                f"<span>{escape(p.name)}</span></a>"
            )
    gallery_html = f'<div class="gallery">{"".join(gallery_items)}</div>' if gallery_items else ""

    meta = []
    if f.get("player_impact"):
        meta.append(f"<div><b>Player impact:</b> {escape(f['player_impact'])}</div>")
    if f.get("recommendation"):
        meta.append(f"<div><b>Suggested fix:</b> {escape(f['recommendation'])}</div>")
    if f.get("verification"):
        meta.append(f"<div><b>Verification:</b> {escape(f['verification'])}</div>")
    if f.get("repro_inputs"):
        meta.append(
            "<div><b>Repro inputs:</b> <code>"
            + escape(" -> ".join(f["repro_inputs"]))
            + "</code></div>"
        )
    if f.get("source_ref"):
        meta.append(f"<div><b>Source:</b> <code>{escape(f['source_ref'])}</code></div>")
    if note.strip():
        meta.append(f"<div>{escape(note.strip())}</div>")
    if f.get("session"):
        rep_rel = f"sessions/{f['session']}/report.html"
        if (directory / rep_rel).is_file():
            frames_txt = ", ".join(f"#{n}" for n in f.get("frames", []))
            suffix = f" ({frames_txt})" if frames_txt else ""
            meta.append(
                f'<div><b>Session:</b> <a href="{_href(rep_rel)}">{escape(f["session"])}</a>'
                f"{escape(suffix)}</div>"
            )

    meta_html = f'<div class="meta-list">{"".join(meta)}</div>' if meta else ""
    return (
        f'<article class="finding sev-{escape(sev)}" data-cat="{escape(cat)}" data-sev="{escape(sev)}">'
        f'<div class="badges">'
        f'<span class="badge b-{escape(sev)}">{escape(sev)}</span>'
        f'<span class="badge b-cat">{escape(cat)}</span>'
        f'<span class="badge b-status">{escape(status)}</span>'
        f'<small>{escape(f["id"])}</small>'
        f"</div>"
        f"<h3>{escape(f['title'])}</h3>"
        f"<p>{escape(f['summary'])}</p>"
        f"{gallery_html}{meta_html}</article>"
    )


def _sessions_table(directory: Path, coverage: dict) -> str:
    session_rows = []
    for s in coverage["sessions"]:
        rep_rel = f"{s['path']}/report.html"
        link = (
            f'<a href="{_href(rep_rel)}">Open trace</a>'
            if (directory / rep_rel).is_file()
            else '<span class="muted">No report</span>'
        )
        fps = f"{s['active_fps']} fps" if s["active_fps"] is not None else "—"
        branch = (
            f"from {Path(s['branched_from']['session']).name} #{s['branched_from']['until']}"
            if s.get("branched_from")
            else "fresh"
        )
        session_rows.append(
            f"<tr><td><b>{escape(s['name'])}</b><br><small>{escape(branch)}</small></td>"
            f"<td>{escape(str(s['mode']))}</td><td>{escape(str(s['state']))}</td>"
            f"<td>{s['steps']} ({s['play_seconds']}s)</td><td>{s['unique_screens']}</td>"
            f"<td>{escape(fps)}</td><td>{s['runtime_errors']}</td><td>{link}</td></tr>"
        )
    return (
        '<div class="scroll"><table><thead><tr><th>Session</th><th>Mode</th><th>State</th>'
        "<th>Steps</th><th>Unique screens</th><th>FPS</th><th>Errors</th><th>Viewer</th></tr></thead>"
        f'<tbody>{"".join(session_rows)}</tbody></table></div>'
        if session_rows
        else '<p class="muted">No playtest sessions recorded yet.</p>'
    )


@state.transaction
def render_campaign(directory: Path) -> dict:
    """Build summary.md, coverage.json, per-session report.html, and campaign index.html."""
    directory = directory.resolve()
    campaign, notebook, findings = load_campaign(directory)

    # Ensure every recorded session under sessions/ has an up-to-date offline report.html.
    sessions_root = directory / "sessions"
    if sessions_root.is_dir():
        for trace_file in sorted(sessions_root.rglob("trace.json")):
            sdir = trace_file.parent
            if not (sdir / "report.html").is_file():
                with contextlib.suppress(Exception):
                    render(sdir)

    coverage = compute_coverage(directory)
    if state.is_current(directory):
        facts = campaign_page.gather(directory, coverage)
        summary_path = directory / "summary.md"
        summary_path.write_text(campaign_page.markdown(directory, facts), encoding="utf-8")
        body, script = campaign_page.html_body(directory, facts, _render_finding_card)
        table = _sessions_table(directory, coverage)
        index_path = directory / "index.html"
        index_path.write_text(
            PAGE.substitute(
                title=escape(campaign["game"]["title"]),
                style=CAMPAIGN_STYLE + campaign_page.STYLE,
                body=f'{body}<section id="sessions"><h2>Sessions</h2>{table}</section>',
                script=script,
            ),
            encoding="utf-8",
        )
        return {
            "ok": True,
            "campaign": str(directory),
            "summary_md": str(summary_path),
            "index_html": str(index_path),
            "headline": facts["headline"],
            "coverage": coverage,
        }
    summary_md = render_summary_md(directory, campaign, notebook, coverage, findings)
    summary_path = directory / "summary.md"
    summary_path.write_text(summary_md, encoding="utf-8")

    game = campaign["game"]
    visible_findings = [f for f in findings if f["status"] != "dropped"]
    visible_findings.sort(key=lambda f: (SEVERITY_RANK.get(f["severity"], 99), f["id"]))

    kpis = [
        ("Sessions", str(coverage["sessions_total"])),
        ("Steps", str(coverage["total_steps"])),
        ("Play Time", f"{coverage['total_play_seconds']}s"),
        ("Unique Screens", str(coverage["unique_screens"])),
        ("Controls", f"{coverage['control_coverage_pct']}%"),
        ("Findings", str(len([f for f in visible_findings if f["severity"] != "preserve"]))),
        (
            "Active FPS",
            str(coverage["avg_active_fps"]) if coverage.get("avg_active_fps") is not None else "—",
        ),
        ("Errors", str(len(coverage["runtime_errors"]))),
    ]
    kpi_html = "".join(f'<div class="kpi"><b>{escape(v)}</b><span>{escape(k)}</span></div>' for k, v in kpis)

    sev_chips = ['<button class="chip active" data-filter-sev="all">All severities</button>'] + [
        f'<button class="chip" data-filter-sev="{s}">{s} ({coverage["findings_by_severity"].get(s, 0)})</button>'
        for s in SEVERITIES
        if coverage["findings_by_severity"].get(s, 0) > 0
    ]
    cat_chips = ['<button class="chip active" data-filter-cat="all">All lenses</button>'] + [
        f'<button class="chip" data-filter-cat="{c}">{c} ({coverage["findings_by_category"].get(c, 0)})</button>'
        for c in CATEGORIES
        if coverage["findings_by_category"].get(c, 0) > 0
    ]

    if visible_findings:
        findings_html = (
            f'<div class="filters">{"".join(sev_chips)}</div>'
            f'<div class="filters">{"".join(cat_chips)}</div>'
            '<p class="muted" id="shown-count"></p>'
            f'<div class="findings">{"".join(_render_finding_card(directory, f) for f in visible_findings)}</div>'
        )
    else:
        findings_html = '<p class="muted">No findings recorded yet. Use <code>./playtest campaign finding add</code> to log confirmed issues or highlights.</p>'

    discovered = notebook.get("discovered_controls", {})
    tried_set = set(coverage["controls_tried"])
    ctrl_pills = []
    for ctrl in PRIMARY_CONTROLS:
        used = ctrl in tried_set
        tip = discovered.get(ctrl, "")
        label = f"{ctrl}: {tip}" if tip else ctrl
        cls = "ctrl used" if used else "ctrl"
        ctrl_pills.append(f'<span class="{cls}" title="{escape(tip)}">{escape(label)}</span>')

    explored_html = ""
    if notebook.get("explored"):
        items = "".join(f"<li>{escape(x)}</li>" for x in notebook["explored"])
        explored_html = f"<h3>Explored flows &amp; areas</h3><ul>{items}</ul>"

    leads_html = ""
    if notebook.get("leads"):
        items = "".join(
            f"<li><b>{escape(x['id'])}</b> [{escape(x['status'])}] {escape(x['text'])}"
            + (f" — <i>{escape(x['note'])}</i>" if x.get("note") else "")
            + "</li>"
            for x in notebook["leads"]
        )
        leads_html = f"<h3>Investigation leads</h3><ul>{items}</ul>"

    err_html = ""
    if coverage["runtime_errors"]:
        items = "".join(f"<li><code>{escape(e)}</code></li>" for e in coverage["runtime_errors"])
        err_html = f'<h2>Runtime Errors</h2><div class="notice"><ul>{items}</ul></div>'

    sessions_html = _sessions_table(directory, coverage)

    body = (
        f'<header><span class="tag">Couchmix Playtest Campaign · {escape(campaign.get("phase", ""))}</span>'
        f'<nav><a href="#findings">Findings</a><a href="#coverage">Coverage</a>'
        f'<a href="#sessions">Sessions</a><a href="summary.md">summary.md</a></nav></header>'
        f"<h1>{escape(game['title'])}</h1>"
        f'<p class="muted">{escape(campaign.get("goal", ""))}</p>'
        f'<section class="kpis">{kpi_html}</section>'
        f'<p><b>Audio</b>: {escape(campaign_page.audio_notice(coverage))}</p>'
        f'<section id="findings"><h2>Findings &amp; Highlights</h2>{findings_html}</section>'
        f"{err_html}"
        f'<section id="coverage"><h2>Exploration &amp; Control Coverage</h2>'
        f'<div class="pad-grid">{"".join(ctrl_pills)}</div>'
        f"{explored_html}{leads_html}</section>"
        f'<section id="sessions"><h2>Recorded Sessions</h2>{sessions_html}</section>'
    )
    html = PAGE.substitute(
        title=escape(f"{game['title']} campaign"),
        style=CAMPAIGN_STYLE,
        body=body,
        script=FILTER_SCRIPT if visible_findings else "",
    )
    index_path = directory / "index.html"
    index_path.write_text(html, encoding="utf-8")
    return {
        "ok": True,
        "campaign": str(directory),
        "summary_md": str(summary_path),
        "index_html": str(index_path),
        "coverage": coverage,
    }
