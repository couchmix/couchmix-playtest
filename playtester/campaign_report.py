"""Offline Markdown and interactive HTML reports for persistent playtest campaigns."""

from __future__ import annotations

import contextlib
from html import escape
from pathlib import Path
from urllib.parse import quote

from . import campaign_page, reel_page, state
from .campaign import (
    CATEGORIES,
    SEVERITIES,
    SEVERITY_RANK,
    compute_coverage,
    load_campaign,
)
from .live import PRIMARY_CONTROLS
from .report import ASSETS, PAGE, STYLE, ensure_viewer

CAMPAIGN_STYLE = STYLE + (ASSETS / "campaign.css").read_text(encoding="utf-8")
CAMPAIGN_SCRIPT = "<script>" + (ASSETS / "campaign.js").read_text(encoding="utf-8") + "</script>"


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


_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_VIDEO_EXTS = (".mp4", ".webm", ".mov")
_AUDIO_EXTS = (".wav", ".ogg", ".mp3", ".flac", ".m4a")
_INLINE_IMAGE_LIMIT = 6


def _evidence(directory: Path, files: list[str]) -> tuple[str, list[str]]:
    """Keep curated media ahead of session screens, with plain links for other files."""
    media_items = []
    curated_images = []
    screen_images = []
    other_files = []
    for rel in files:
        p = Path(rel)
        if not p.is_absolute():
            exists = (directory / rel).is_file()
            href = _href(rel)
        else:
            exists = p.is_file()
            href = "file://" + quote(str(p))
        if not exists:
            continue
        suffix = p.suffix.lower()
        name = escape(p.name)
        if suffix in _VIDEO_EXTS:
            media_items.append(
                f'<figure class="media-item">'
                f'<video controls playsinline preload="metadata" src="{href}" aria-label="{name}"></video>'
                f'<figcaption><a href="{href}">{name}</a></figcaption></figure>'
            )
        elif suffix in _AUDIO_EXTS:
            media_items.append(
                f'<figure class="media-item audio-item">'
                f'<audio controls preload="metadata" src="{href}"></audio>'
                f'<figcaption><a href="{href}">{name}</a></figcaption></figure>'
            )
        elif suffix in _IMAGE_EXTS:
            screen = not p.is_absolute() and p.match("sessions/*/screens/*")
            if screen and p.stem.isdecimal():
                name = f"{escape(p.parent.parent.name)} · Frame {int(p.stem)}"
            tile = (
                f'<a href="{href}"><img src="{href}" alt="{name}" loading="lazy">'
                f"<span>{name}</span></a>"
            )
            if screen:
                screen_images.append(tile)
            else:
                curated_images.append(tile)
        else:
            other_files.append(f'<a href="{href}">{name}</a>')

    media_html = f'<div class="evidence-media">{"".join(media_items)}</div>' if media_items else ""
    gallery_items = [*curated_images, *screen_images]
    if len(gallery_items) > _INLINE_IMAGE_LIMIT:
        shown = "".join(gallery_items[:_INLINE_IMAGE_LIMIT])
        hidden = "".join(gallery_items[_INLINE_IMAGE_LIMIT:])
        extra_count = len(gallery_items) - _INLINE_IMAGE_LIMIT
        gallery_html = (
            f'<div class="gallery">{shown}</div>'
            f'<details class="more-screens"><summary>Show {extra_count} more frames</summary>'
            f'<div class="gallery">{hidden}</div></details>'
        )
    elif gallery_items:
        gallery_html = f'<div class="gallery">{"".join(gallery_items)}</div>'
    else:
        gallery_html = ""

    evidence = ""
    if media_html or gallery_html:
        evidence = (
            f'<div class="evidence">{media_html}{gallery_html}'
            '<div class="pager" hidden>'
            '<button type="button" aria-label="Previous evidence">←</button>'
            '<output></output>'
            '<button type="button" aria-label="Next evidence">→</button>'
            '<button type="button">View all</button></div></div>'
        )

    return evidence, other_files


def _render_finding_card(directory: Path, f: dict, note: str = "") -> str:
    sev, cat, status = f["severity"], f["category"], f["status"]
    evidence, other_files = _evidence(directory, f.get("evidence_files", []))
    meta = []
    if other_files:
        meta.append(f'<div><b>Files</b>{", ".join(other_files)}</div>')
    for key, label in (
        ("player_impact", "Player impact"),
        ("recommendation", "Suggested fix"),
        ("verification", "Verification"),
    ):
        if f.get(key):
            meta.append(f"<div><b>{label}</b>{escape(f[key])}</div>")
    if f.get("repro_inputs"):
        inputs = escape(" → ".join(f["repro_inputs"]))
        meta.append(f"<div><b>Repro inputs</b><code>{inputs}</code></div>")
    if f.get("source_ref"):
        meta.append(f"<div><b>Source</b><code>{escape(f['source_ref'])}</code></div>")
    if f.get("session"):
        rep_rel = f"sessions/{f['session']}/report.html"
        if (directory / rep_rel).is_file():
            report = _href(rep_rel)
            frames = " ".join(
                f'<a href="{report}#frame-{int(n)}">#{int(n)}</a>' for n in f.get("frames", [])
            )
            meta.append(
                f'<div><b>Session</b><a href="{report}">{escape(f["session"])}</a> {frames}</div>'
            )

    details = ""
    if meta:
        label = "Suggested fix and details" if f.get("recommendation") else "Details"
        details = (
            f'<details><summary>{label}</summary><div class="meta-list">{"".join(meta)}</div></details>'
        )
    key = escape(f["id"])
    category = "UI" if cat == "ui" else cat.capitalize()
    context = f'<p class="muted">{escape(note)}</p>' if note else ""
    layout = " with-media" if evidence else ""
    return (
        f'<article id="{key}" class="finding{layout}" data-cat="{escape(cat)}" data-sev="{escape(sev)}">'
        f'<div class="finding-meta">'
        f'<a href="#{key}">{key}</a><strong>{escape(sev.capitalize())}</strong>'
        f'<span>{escape(category)}</span><span class="{escape(status)}">{escape(status.capitalize())}</span></div>'
        f"<h3>{escape(f['title'])}</h3>"
        f'{evidence}<div class="finding-text"><p>{escape(f["summary"])}</p>'
        f"{context}{details}</div></article>"
    )


def _sessions_table(directory: Path, coverage: dict) -> str:
    columns = ("Session", "Mode", "State", "Steps", "Unique screens", "FPS", "Errors", "Viewer")
    session_rows = []
    for s in coverage["sessions"]:
        rep_rel = f"{s['path']}/report.html"
        link = (
            f'<a href="{_href(rep_rel)}">Open trace</a>'
            if (directory / rep_rel).is_file()
            else '<span class="muted">No report</span>'
        )
        fps = f"{s['active_fps']} fps" if s["active_fps"] is not None else "—"
        origin = (
            f"from {Path(s['branched_from']['session']).name} #{s['branched_from']['until']}"
            if s.get("branched_from")
            else "fresh"
        )
        values = (
            f"<b>{escape(s['name'])}</b><br><small>{escape(origin)}</small>",
            escape(str(s["mode"])), escape(str(s["state"])),
            f"{s['steps']} ({s['play_seconds']}s)", s["unique_screens"],
            escape(fps), s["runtime_errors"], link,
        )
        cells = "".join(
            f'<td data-label="{label}">{value}</td>'
            for label, value in zip(columns, values, strict=True)
        )
        session_rows.append(f"<tr>{cells}</tr>")
    headings = "".join(f'<th scope="col">{label}</th>' for label in columns)
    return (
        f'<div class="scroll"><table><thead><tr>{headings}</tr></thead>'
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
            with contextlib.suppress(Exception):
                ensure_viewer(trace_file.parent)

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
                style=CAMPAIGN_STYLE + reel_page.STYLE,
                body=f'{body}<section id="sessions"><h2>Sessions</h2>{table}</section>',
                script=CAMPAIGN_SCRIPT + script,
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
        ("Steps", str(coverage["total_steps"])),
        ("Play time", f"{coverage['total_play_seconds']}s"),
        ("Unique screens", str(coverage["unique_screens"])),
        ("Controls", f"{coverage['control_coverage_pct']}%"),
        ("Problems", str(sum(f["severity"] != "preserve" for f in visible_findings))),
        (
            "Active FPS",
            str(coverage["avg_active_fps"]) if coverage.get("avg_active_fps") is not None else "—",
        ),
        ("Errors", str(len(coverage["runtime_errors"]))),
    ]
    metrics = "".join(f"<div><dt>{escape(k)}</dt><dd>{escape(v)}</dd></div>" for k, v in kpis)

    if visible_findings:
        filters = []
        for name, label, choices, counts in (
            ("sev", "severities", SEVERITIES, coverage["findings_by_severity"]),
            ("cat", "categories", CATEGORIES, coverage["findings_by_category"]),
        ):
            options = "".join(
                f'<option value="{key}">{key.capitalize()} ({counts[key]})</option>'
                for key in choices if counts.get(key)
            )
            filters.append(
                f'<select name="{name}" aria-label="Filter by {label}">'
                f'<option value="">All {label}</option>{options}</select>'
            )
        findings_html = (
            f'<div class="filters">{"".join(filters)}<output class="muted"></output></div>'
            + "".join(_render_finding_card(directory, f) for f in visible_findings)
        )
    else:
        findings_html = '<p class="muted">No findings recorded yet.</p>'

    discovered = notebook.get("discovered_controls", {})
    tried_set = set(coverage["controls_tried"])
    controls = []
    for ctrl in PRIMARY_CONTROLS:
        used = ctrl in tried_set
        tip = discovered.get(ctrl, "")
        label = f"{ctrl}: {tip}" if tip else ctrl
        cls = "ctrl used" if used else "ctrl"
        controls.append(f'<span class="{cls}" title="{escape(tip)}">{escape(label)}</span>')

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

    nav = campaign_page.section_nav([
        ("findings", "Findings", len(visible_findings)),
        ("coverage", "Coverage", None),
        ("sessions", "Sessions", coverage["sessions_total"]),
    ])
    phase = escape(campaign.get("phase", "").capitalize())
    body = (
        campaign_page.report_header(campaign)
        + f'<div class="line"><h1>{escape(game["title"])}</h1><span class="muted">{phase}</span></div>'
        f'<p>{escape(campaign.get("goal", ""))}</p>{nav}'
        f'<section id="findings"><h2>Findings &amp; Highlights</h2>{findings_html}</section>'
        f"{err_html}"
        f'<section id="coverage"><h2>Exploration and controls</h2><dl class="metrics">{metrics}</dl>'
        f'<p>{escape(campaign_page.audio_notice(coverage))}</p>'
        f'<div class="pad-grid">{"".join(controls)}</div>'
        f"{explored_html}{leads_html}</section>"
        f'<section id="sessions"><h2>Recorded Sessions</h2>{sessions_html}</section>'
    )
    html = PAGE.substitute(
        title=escape(f"{game['title']} campaign"),
        style=CAMPAIGN_STYLE,
        body=body,
        script=CAMPAIGN_SCRIPT,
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
