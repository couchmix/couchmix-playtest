"""Persistent playtest campaign state: notebook, cross-session coverage, and findings ledger."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from PIL import Image

from . import audio_metrics, diagnostics, impressions, roster, state
from . import goals as goal_book
from . import scope as scopes
from .game import FPS, HEIGHT, WIDTH, load_game, parse_resolution
from .live import PRIMARY_CONTROLS, REPLAYED, _controls_by_pad
from .session import source_id, write_json
from .state import transaction
from .visuals import SAME_SCREEN_HAMMING, cluster_dhashes, dhash

PHASES = ("cold-start", "deep-explore", "critique", "confirm", "done")
# Set by campaign end-early, never by hand.
STOPPED = "stopped-early"
BLIND_STEPS = 10
CATEGORIES = ("graphics", "ui", "dialogue", "mission", "balance", "feel", "fun", "crash")
SEVERITIES = ("blocker", "major", "minor", "polish", "preserve")
STATUSES = ("hypothesis", "confirmed", "dropped")
CLAIMS = ("difficulty", "structure", "dominant")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _load_json(path: Path, default):
    if not path.is_file():
        return default
    return json.loads(path.read_text())


def init_campaign(
    target: str | Path,
    directory: Path,
    *,
    goal: str | None = None,
    scope: str | None = None,
    players: str | int | None = None,
    levels: list[str] | None = None,
    rooms: list[str] | None = None,
    missions: list[str] | None = None,
    focus: list[str] | None = None,
    targets: list[str] | None = None,
    count: int | None = None,
    unit: str | None = None,
    games_root: Path | None = None,
    slug: str | None = None,
    build_dir: Path | None = None,
    build: bool = False,
) -> dict:
    """Create a persistent multi-phase playtest campaign workspace for any Couchmix game."""
    directory = directory.resolve()
    if (directory / "campaign.json").exists():
        raise ValueError(f"Campaign already exists at {directory}")
    scope, requests = scopes.select(
        scope=scope, levels=levels, rooms=rooms, missions=missions, focus=focus,
        targets=targets, count=count, unit=unit,
    )
    game = load_game(
        target,
        games_root=games_root,
        slug=slug,
        build_dir=build_dir,
        build=build,
    )
    selected = roster.parse(players, game)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "sessions").mkdir(exist_ok=True)
    (directory / "evidence").mkdir(exist_ok=True)

    campaign = {
        "format": state.FORMAT,
        "scope": scope,
        **({"require_blind_impression": True} if scope == "full" else {}),
        "players": list(selected),
        "created": _now(),
        "updated": _now(),
        "phase": "cold-start",
        "target": str(target),
        "goal": goal or (
            scopes.FULL_GOAL if scope == "full"
            else "Explore everything within each requested target and verify its coverage."
        ),
        "game": game.serializable(),
        "source": source_id(game),
    }
    notebook = {
        "discovered_controls": {},
        "explored": [],
        "leads": [],
        "notes": [],
    }
    write_json(directory / "campaign.json", campaign)
    write_json(directory / "notebook.json", notebook)
    write_json(directory / "findings.json", [])
    rows = scopes.initial(goal_book.seed(), scope, requests, players=game.players)
    write_json(directory / "goals.json", rows)
    return {
        "ok": True,
        "campaign": str(directory),
        "game": game.slug,
        **(
            {"before_play": "Record a prediction with campaign impression CAMPAIGN expect before acting."}
            if scope == "full"
            else {}
        ),
        "title": game.title,
        "kind": game.kind,
        "phase": campaign["phase"],
        "goal": campaign["goal"],
        "scope": scope,
        "players": list(selected),
        "targets": [r["text"] for r in requests],
    }


def load_campaign(directory: Path) -> tuple[dict, dict, list[dict]]:
    directory = directory.resolve()
    cpath = directory / "campaign.json"
    if not cpath.is_file():
        raise ValueError(f"No campaign.json found in {directory}")
    campaign = json.loads(cpath.read_text())
    notebook = _load_json(
        directory / "notebook.json",
        {"discovered_controls": {}, "explored": [], "leads": [], "notes": []},
    )
    findings = _load_json(directory / "findings.json", [])
    return campaign, notebook, findings


def _check_phase(directory: Path, campaign: dict, phase: str):
    if campaign.get("format", 1) < state.FORMAT:
        return
    if phase in ("critique", "confirm"):
        rows = state.load(directory, "goals", [])
        live = sum(
            1 for _, t in state.sessions(directory) for r in t["frames"]
            if r.get("source") == "live" and not state.is_access(r)
        )
        # A small targeted interaction can be complete in fewer than ten moves.
        required = 1 if campaign.get("scope") == "targeted" else BLIND_STEPS
        if rows[0]["status"] != "reached" or live < required:
            raise ValueError(
                f"Play first. Critique opens once {rows[0]['id']} is reached and at least "
                f"{required} in-scope live moves are recorded ({live} so far)"
            )
        if (
            campaign.get("scope") == "full"
            and campaign.get("require_blind_impression")
            and not state.blind_ended(directory, campaign)
            and not impressions.has_original(directory)
        ):
            raise ValueError(
                "Record a blind first impression before entering critique "
                "(campaign impression CAMPAIGN expect)"
            )
    if phase == "done":
        from .briefing import gate

        left = gate(directory)["missing"]
        if left:
            raise ValueError(
                "Not done yet:\n- "
                + "\n- ".join(left)
                + "\nTo stop anyway, use campaign end-early --reason"
            )


@transaction
def update_notebook(
    directory: Path,
    *,
    phase: str | None = None,
    discovered_controls: dict[str, str] | None = None,
    explored: list[str] | None = None,
    add_leads: list[str] | None = None,
    close_lead: tuple[str, str, str] | None = None,
    note: str | None = None,
) -> dict:
    """Update persistent campaign working memory across agent turns."""
    directory = directory.resolve()
    campaign, notebook, _ = load_campaign(directory)
    audited = campaign.get("scope") in scopes.SCOPES
    previous_leads = scopes.lead_claims(notebook) if audited and (add_leads or close_lead) else None
    if phase is not None:
        if phase not in PHASES:
            raise ValueError(f"Invalid phase {phase!r}. Choose from: {', '.join(PHASES)}")
        _check_phase(directory, campaign, phase)
        state.set_phase(directory, campaign, phase)
    if discovered_controls:
        for k, v in discovered_controls.items():
            notebook["discovered_controls"][k.strip().lower()] = v.strip()
    if explored:
        for item in explored:
            clean = item.strip()
            if clean and clean not in notebook["explored"]:
                notebook["explored"].append(clean)
    if add_leads:
        existing_texts = {lead["text"] for lead in notebook["leads"]}
        for text in add_leads:
            clean = text.strip()
            if not clean or clean in existing_texts:
                continue
            lid = f"L{len(notebook['leads']) + 1:02}"
            notebook["leads"].append(
                {"id": lid, "text": clean, "status": "open", "note": "", "created": _now()}
            )
            existing_texts.add(clean)
    if close_lead:
        lid, status, resolution = close_lead
        if status not in ("open", "tested", "wontfix"):
            raise ValueError("Lead status must be open, tested, or wontfix")
        matched = next((x for x in notebook["leads"] if x["id"].upper() == lid.upper()), None)
        if not matched:
            raise ValueError(f"Unknown lead {lid!r}")
        if audited and status == "wontfix":
            resolution = state.required(
                resolution, f"a reason for dismissing {lid} with --lead-note"
            )
        if audited and matched["status"] != status:
            matched["note"] = ""
        matched["status"] = status
        if resolution:
            matched["note"] = resolution.strip()
    if note:
        notebook["notes"].append({"at": _now(), "text": note.strip()})
    changed = previous_leads is not None and previous_leads != scopes.lead_claims(notebook)
    if changed and phase == "done":
        raise ValueError("Check the inventory again after changing leads before marking it done")
    campaign["updated"] = _now()
    write_json(directory / "campaign.json", campaign)
    if changed:
        rows = state.load(directory, "goals", [])
        scopes.invalidate(rows)
        state.save(directory, "goals", rows)
        campaign = state.load(directory, "campaign", {})
    write_json(directory / "notebook.json", notebook)
    return {
        "ok": True,
        "campaign": str(directory),
        "phase": campaign["phase"],
        "notebook": notebook,
    }


def _session_traces(directory: Path) -> list[tuple[Path, dict]]:
    sessions_root = directory / "sessions"
    if not sessions_root.is_dir():
        return []
    found: list[tuple[Path, dict]] = []
    for trace_path in sorted(sessions_root.rglob("trace.json")):
        try:
            data = json.loads(trace_path.read_text())
        except (OSError, ValueError):
            continue
        found.append((trace_path.parent, data))
    return found


def session_inputs(trace: dict, played: list[dict]) -> dict:
    """Share session-level diagnostics between campaign coverage and external review."""
    controller = trace.get("controller") or {}
    players = roster.signature(trace)
    controls = _controls_by_pad(played)
    runtime = trace.get("runtime") or {}
    fs = runtime.get("frame_summary") or {}
    fps = None
    if fs.get("active_frames") and fs.get("active_ms"):
        fps = round(1000 * fs["active_frames"] / fs["active_ms"], 1)
    return {
        "players": len(players),
        "roster": list(players),
        "roster_requested_only": "players" not in controller and "requested_players" in controller,
        "pads_live": controller.get("pads_live", {}),
        "stalled_drops": controller.get("stalled_drops", {}),
        "controls_by_pad": {
            str(p): sorted(controls.get(str(p), ())) for p in range(1, len(players) + 1)
        },
        "active_fps": fps,
        "resolution": list(parse_resolution(runtime.get("resolution"))),
        "cap_height": runtime.get("cap_height"),
        "rumble": runtime.get("rumble"),
        "corrupt_save": trace.get("corrupt_save"),
        "lifecycle_events": sum("lifecycle" in row for row in trace.get("frames", [])),
        "audio": runtime.get("audio") or {"captured": False, "driver": "dummy"},
    }


def inspection_resolution(session: dict) -> str | None:
    """Highlight non-default display sizes without changing older reports."""
    width, height = session.get("resolution") or (WIDTH, HEIGHT)
    if session.get("cap_height"):
        return f"{width}×{height} · game capped at {session['cap_height']}p"
    if (width, height) != (WIDTH, HEIGHT):
        return f"{width}×{height}"
    return None


def compute_coverage(directory: Path, *, sessions=None, visuals=True, persist=True) -> dict:
    """Aggregate visual novelty, control coverage, play time, FPS, and findings across all sessions."""
    with state.locked(directory, read_only=not (visuals and persist)) as root:
        coverage = _coverage(root, sessions, visuals)
        if visuals and persist:
            write_json(root / "coverage.json", coverage)
        return coverage


def _coverage(directory, sessions, visuals):
    campaign, notebook, findings = load_campaign(directory)
    if campaign.get("format", 1) >= state.FORMAT:
        if sessions is None:
            sessions = state.sessions(directory)
        traces = [(directory / "sessions" / name, trace) for name, trace in sessions]
    else:
        traces = _session_traces(directory)

    all_hashes: list[str] = []
    all_controls: set[str] = set()
    all_errors: list[str] = []
    total_steps = 0
    total_ticks = 0
    access_steps = access_ticks = 0
    completed = 0
    fps_samples: list[float] = []
    session_rows = []
    by_stage: dict[str, int] = {}

    for sdir, trace in traces:
        frames = trace.get("frames", [])
        s_hashes: list[str] = []
        for row in frames if visuals else ():
            if state.is_access(row):
                continue
            h = row.get("dhash")
            if not h:
                fpath = sdir / row["file"]
                if fpath.is_file():
                    with Image.open(fpath) as img:
                        h = dhash(img)
            if h:
                s_hashes.append(h)
                all_hashes.append(h)
        # Access and replay both get the player into position. Only in-scope play
        # counts toward coverage. Retain the time spent reaching the requested area.
        played = []
        ticks = 0
        for before, row in pairwise(frames):
            if row.get("source") in REPLAYED or row.get("lifecycle"):
                continue
            duration = row["ticks"] - before["ticks"]
            if state.is_access(row):
                access_steps += 1
                access_ticks += duration
                continue
            played.append(row)
            ticks += duration
            stage = row.get("stage_before") or "untagged"
            by_stage[stage] = by_stage.get(stage, 0) + duration
        inputs = session_inputs(trace, played)
        used = set().union(*inputs["controls_by_pad"].values())
        all_controls.update(used)
        steps = len(played)
        total_steps += steps
        total_ticks += ticks
        if trace.get("state") == "complete":
            completed += 1
        errs = trace.get("runtime_errors") or []
        for e in errs:
            if e not in all_errors:
                all_errors.append(e)
        if inputs["active_fps"] is not None:
            fps_samples.append(inputs["active_fps"])
        rel = sdir.relative_to(directory).as_posix()
        session_rows.append(
            {
                "name": sdir.name,
                "path": rel,
                "mode": trace.get("mode"),
                "state": trace.get("state"),
                "steps": steps,
                "play_seconds": round(ticks / FPS, 1),
                "unique_screens": len(cluster_dhashes(s_hashes, SAME_SCREEN_HAMMING)),
                "controls_tried": len(used),
                "pad_opened": (trace.get("controller") or {}).get("pad_opened"),
                **inputs,
                "runtime_errors": len(errs),
                "branched_from": trace.get("branched_from"),
                "branch_drift": trace.get("branch_drift"),
                "save_from": trace.get("save_from"),
            }
        )

    unique_campaign = len(cluster_dhashes(all_hashes, SAME_SCREEN_HAMMING))
    tried = [c for c in PRIMARY_CONTROLS if c in all_controls]
    untried = [c for c in PRIMARY_CONTROLS if c not in all_controls]
    by_severity = dict.fromkeys(SEVERITIES, 0)
    by_category = dict.fromkeys(CATEGORIES, 0)
    by_status = dict.fromkeys(STATUSES, 0)
    for f in findings:
        by_severity[f["severity"]] = by_severity.get(f["severity"], 0) + 1
        by_category[f["category"]] = by_category.get(f["category"], 0) + 1
        by_status[f["status"]] = by_status.get(f["status"], 0) + 1

    open_leads = [lead for lead in notebook.get("leads", []) if lead.get("status") == "open"]
    coverage = {
        "campaign": str(directory),
        "game": campaign["game"]["slug"],
        "title": campaign["game"]["title"],
        "phase": campaign["phase"],
        "updated": _now(),
        "sessions_total": len(traces),
        "audio_captured": state.audio_captured(traces),
        "audio": audio_metrics.aggregate(session_rows),
        "diagnostics": diagnostics.scan(
            (path.relative_to(directory / "sessions").as_posix(), trace) for path, trace in traces
        ),
        "sessions_complete": completed,
        "total_steps": total_steps,
        "access_steps": access_steps,
        "access_seconds": round(access_ticks / FPS, 1),
        "total_play_seconds": round(total_ticks / FPS, 1),
        "seconds_by_stage": {
            k: round(v / FPS, 1) for k, v in sorted(by_stage.items(), key=lambda x: -x[1])
        },
        "unique_screens": unique_campaign,
        "controls_tried": tried,
        "controls_untried": untried,
        "control_coverage_pct": round(100.0 * len(tried) / len(PRIMARY_CONTROLS), 1),
        "avg_active_fps": round(sum(fps_samples) / len(fps_samples), 1) if fps_samples else None,
        "runtime_errors": all_errors,
        "explored_areas": notebook.get("explored", []),
        "discovered_controls": notebook.get("discovered_controls", {}),
        "open_leads": open_leads,
        "findings_by_severity": by_severity,
        "findings_by_category": by_category,
        "findings_by_status": by_status,
        "sessions": session_rows,
    }
    coverage["scope"] = campaign.get("scope", "chapter")
    if coverage["scope"] in scopes.SCOPES:
        rows = state.load(directory, "goals", [])
        coverage["route"] = scopes.summary(rows, directory)
        coverage["gaps"] = [
            f"Multiplayer blocked ({g['finding']}). {g['reason']}"
            for g in rows if g.get("key") == "multiplayer" and g["status"] == "blocked"
        ]
        coverage["gaps"] += [
            f"Blocked {g['id']} · {g['text']} ({g['finding']}). {g.get('reason', '')}".rstrip()
            for g in rows if scopes.is_target(g) and g["status"] == "blocked" and g.get("finding")
        ]
        if gap := campaign.get("blind_impression_gap"):
            coverage["gaps"].append(gap)
        advertised = campaign["game"].get("players", 1)
        maximum = roster.local_limit(advertised)
        if coverage["scope"] == "full" and advertised > maximum:
            coverage["gaps"].append(
                f"The game advertises {advertised} players. Local testing is limited to {maximum}."
            )
    if coverage["scope"] in ("targets", "targeted"):
        coverage["targets"] = [g for g in state.load(directory, "goals", []) if g.get("requested")]
    return coverage


def _normalize_evidence(directory: Path, paths: list[str] | None) -> list[str]:
    if not paths:
        return []
    out: list[str] = []
    for raw in paths:
        p = Path(raw)
        p = p.resolve() if p.is_absolute() else (directory / p).resolve()
        if not p.is_file():
            raise ValueError(f"Evidence file does not exist: {raw}")
        try:
            out.append(p.relative_to(directory).as_posix())
        except ValueError:
            out.append(str(p))
    return out


def _finding_rules(directory: Path, entry: dict):
    """What format 2 asks of a finding before a second agent sees it."""
    if entry["category"] == "fun" or entry["severity"] == "preserve":
        raise ValueError(
            "Whether it's fun is for a person to say. Mark the stretch with campaign moment CAMPAIGN add"
        )
    entry.pop("access_frames", None)
    entry.pop("interrupted_session", None)
    if entry["session"]:
        entry["session"] = state.session_name(directory, entry["session"])
        for frame in entry["frames"]:
            # A defect on the way to a target can be the reason the player never reached it.
            row = state.live_frame(
                directory, entry["session"], frame, allow_access=True, allow_lifecycle=True
            )
            if state.is_access(row):
                entry.setdefault("access_frames", []).append(frame)
    entry["seen_in_play"] = bool(entry["session"] and entry["frames"])
    # A game can exit before producing its first playable frame. Give the reviewer
    # the actual interruption and roster, without claiming an unseen screenshot.
    if entry["category"] == "crash" and entry["session"] and not entry["frames"]:
        trace = state.read_trace(directory, entry["session"])
        if error := goal_book.multiplayer_interruption(directory, trace):
            entry["interrupted_session"] = error
            path = f"sessions/{entry['session']}/trace.json"
            if path not in entry["evidence_files"]:
                entry["evidence_files"].append(path)
    known = {r["id"] for r in state.load(directory, "script", {}).get("rows", [])}
    unknown = [x for x in entry["lines"] if x not in known]
    if unknown:
        raise ValueError(f"Not in the script: {', '.join(unknown)}")
    if not (entry["seen_in_play"] or entry["lines"] or entry["source_ref"] or entry.get("interrupted_session")):
        raise ValueError("Cite live play (--session and --frames), script lines or a source line")
    if entry["claim"] != "dominant":
        if entry.get("approach"):
            raise ValueError("--approach belongs to a dominant balance claim")
        entry.pop("attempts", None)
        entry.pop("approach", None)
    if entry["category"] != "balance":
        if entry["claim"] or entry["challenge"]:
            raise ValueError("--claim and --challenge belong to balance findings")
        return
    if entry["claim"] not in CLAIMS:
        raise ValueError(
            "Say what kind of balance claim this is: --claim difficulty (how hard something is) "
            "--claim structure (a useless pickup or broken economy) or --claim dominant "
            "(a repeatable winning tactic)"
        )
    if entry["claim"] == "dominant":
        from .attempts import tactic_tries

        tries = tactic_tries(directory, entry)
        entry.update(approach=tries[0]["approach"], attempts=[row["id"] for row in tries])
    if entry["claim"] == "difficulty":
        from .attempts import assess

        parts = assess(directory, entry["challenge"]) if entry["challenge"] else []
        solo = next((part for part in parts if part["players"] == 1), None)
        session = entry["session"]
        if (session and len(roster.signature(state.read_trace(directory, session))) > 1) or (
            parts and (not solo or (not session and len(parts) > 1))
        ):
            raise ValueError(
                "One agent cannot judge multiplayer difficulty. Cite a solo session and solo "
                "attempts, or use --claim structure for a design problem"
            )
        if not solo or not solo["assessed"]:
            have = solo["verdict"] if solo else "no tries recorded"
            raise ValueError(
                f"Record more fair tries at that --challenge before judging its difficulty: {have}"
            )


def _link_screens(directory: Path, session: str, frames: list[int] | None, evidence: list[str]):
    """Add the screenshots of the named frames to a finding's evidence."""
    if not session:
        return
    sdir = directory / "sessions" / session
    if not sdir.is_dir():
        sdir = directory / session
    for fid in frames or []:
        candidate = sdir / f"screens/{int(fid):03}.jpg"
        if candidate.is_file():
            rel = candidate.resolve().relative_to(directory).as_posix()
            if rel not in evidence:
                evidence.append(rel)


@transaction
def add_finding(
    directory: Path,
    *,
    title: str,
    category: str,
    severity: str,
    summary: str,
    status: str = "confirmed",
    player_impact: str = "",
    recommendation: str = "",
    verification: str = "",
    session: str = "",
    frames: list[int] | None = None,
    evidence_files: list[str] | None = None,
    repro_inputs: list[str] | None = None,
    source_ref: str = "",
    claim: str = "",
    challenge: str = "",
    approach: str = "",
    lines: list[str] | None = None,
) -> dict:
    """Record a structured, evidence-linked finding in findings.json."""
    directory = directory.resolve()
    campaign, _, findings = load_campaign(directory)
    if category not in CATEGORIES:
        raise ValueError(f"Invalid category {category!r}. Choose from: {', '.join(CATEGORIES)}")
    if severity not in SEVERITIES:
        raise ValueError(f"Invalid severity {severity!r}. Choose from: {', '.join(SEVERITIES)}")
    if status not in STATUSES:
        raise ValueError(f"Invalid status {status!r}. Choose from: {', '.join(STATUSES)}")
    if not title.strip() or not summary.strip():
        raise ValueError("Finding requires both a non-empty title and summary")

    evidence = _normalize_evidence(directory, evidence_files)
    _link_screens(directory, session, frames, evidence)

    next_num = max((int(f["id"][1:]) for f in findings if f["id"][1:].isdigit()), default=0) + 1
    entry = {
        "id": f"F{next_num:02}",
        "title": title.strip(),
        "category": category,
        "severity": severity,
        "status": status,
        "summary": summary.strip(),
        "player_impact": player_impact.strip(),
        "recommendation": recommendation.strip(),
        "verification": verification.strip(),
        "session": session.strip(),
        "frames": [int(x) for x in (frames or [])],
        "evidence_files": evidence,
        "repro_inputs": [str(x).strip() for x in (repro_inputs or []) if str(x).strip()],
        "source_ref": source_ref.strip(),
        "created": _now(),
        "updated": _now(),
    }
    if campaign.get("format", 1) >= state.FORMAT:
        entry.update(
            status="hypothesis",
            author_severity=severity,
            claim=claim,
            challenge=challenge.strip(),
            approach=approach,
            lines=[x.upper() for x in lines or []],
        )
        _finding_rules(directory, entry)
    findings.append(entry)
    campaign["updated"] = _now()
    write_json(directory / "findings.json", findings)
    write_json(directory / "campaign.json", campaign)
    return {"ok": True, "finding": entry}


@transaction
def update_finding(
    directory: Path,
    finding_id: str,
    *,
    title: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    summary: str | None = None,
    player_impact: str | None = None,
    recommendation: str | None = None,
    verification: str | None = None,
    evidence_files: list[str] | None = None,
    repro_inputs: list[str] | None = None,
    source_ref: str | None = None,
    claim: str | None = None,
    challenge: str | None = None,
    approach: str | None = None,
    lines: list[str] | None = None,
    session: str | None = None,
    frames: list[int] | None = None,
    drop_evidence: list[str] | None = None,
) -> dict:
    directory = directory.resolve()
    campaign, _, findings = load_campaign(directory)
    target = next((f for f in findings if f["id"].upper() == finding_id.upper()), None)
    if not target:
        raise ValueError(f"Unknown finding {finding_id!r}")
    current = campaign.get("format", 1) >= state.FORMAT
    if current and status == "confirmed":
        raise ValueError("Only a second agent's review confirms a finding (campaign review)")
    if current and status == "hypothesis" and target["status"] == "confirmed":
        raise ValueError(f"{target['reviewed_by']} confirmed this. Change the finding to send it back to review")
    if current and severity is not None and target["status"] == "confirmed":
        raise ValueError(
            f"{target['reviewed_by']} set this severity. If new evidence changes it, add the "
            "evidence and ask for another review"
        )
    if not current and any(x is not None for x in (claim, challenge, approach, lines)):
        raise ValueError("Campaigns in the old format have no claims or script lines")
    if category is not None:
        if category not in CATEGORIES:
            raise ValueError(f"Invalid category {category!r}")
        target["category"] = category
    if severity is not None:
        if severity not in SEVERITIES:
            raise ValueError(f"Invalid severity {severity!r}")
        target["severity"] = severity
        if current:
            target["author_severity"] = severity
    if status is not None:
        if status not in STATUSES:
            raise ValueError(f"Invalid status {status!r}")
        target["status"] = status
    if title is not None:
        target["title"] = title.strip()
    if summary is not None:
        target["summary"] = summary.strip()
    if player_impact is not None:
        target["player_impact"] = player_impact.strip()
    if recommendation is not None:
        target["recommendation"] = recommendation.strip()
    if verification is not None:
        target["verification"] = verification.strip()
    for raw in drop_evidence or []:
        path = (directory / raw).resolve()
        rel = path.relative_to(directory).as_posix() if path.is_relative_to(directory) else str(path)
        if rel not in target["evidence_files"]:
            raise ValueError(f"{rel} isn't attached. Attached: {', '.join(target['evidence_files']) or 'nothing'}")
        target["evidence_files"].remove(rel)
    if evidence_files:
        for rel in _normalize_evidence(directory, evidence_files):
            if rel not in target["evidence_files"]:
                target["evidence_files"].append(rel)
    if repro_inputs is not None:
        target["repro_inputs"] = [str(x).strip() for x in repro_inputs if str(x).strip()]
    if source_ref is not None:
        target["source_ref"] = source_ref.strip()
    if session is not None:
        target["session"] = session.strip()
    if frames is not None:
        target["frames"] = [int(x) for x in frames]
    if current:
        from .verdicts import standing

        if claim is not None:
            target["claim"] = claim
            if claim != "dominant":
                target.pop("approach", None)
        if approach is not None:
            target["approach"] = approach
        if challenge is not None:
            target["challenge"] = challenge.strip()
        if lines is not None:
            target["lines"] = [x.upper() for x in lines]
        _finding_rules(directory, target)
        if session is not None or frames is not None:
            _link_screens(directory, target["session"], target["frames"], target["evidence_files"])
        # A verdict only covers the text and evidence it was given for. Undoing an edit restores it.
        verdict = standing(target, state.load(directory, "reviews", []))
        if target["status"] != "dropped":
            good = verdict is not None and verdict["verdict"] in ("upheld", "overstated")
            target["status"] = "confirmed" if good else "hypothesis"
            if good:
                target["severity"] = verdict["severity"]
                target["author_severity"] = verdict["author_severity"]
    target["updated"] = _now()
    state.save(directory, "findings", findings)
    return {"ok": True, "finding": target}


def list_findings(
    directory: Path,
    *,
    category: str | None = None,
    severity: str | None = None,
    status: str | None = None,
) -> list[dict]:
    _, _, findings = load_campaign(directory)
    out = []
    for f in findings:
        if category and f["category"] != category:
            continue
        if severity and f["severity"] != severity:
            continue
        if status and f["status"] != status:
            continue
        out.append(f)
    out.sort(key=lambda f: (SEVERITY_RANK.get(f["severity"], 99), f["id"]))
    return out
