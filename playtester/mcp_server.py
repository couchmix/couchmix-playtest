"""Zero-dependency stdio MCP server exposing Couchmix live playtest & campaign tools."""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
from pathlib import Path

from PIL import Image

from . import audio, campaign_cli, reproduce, scope, snapshots
from .campaign import (
    CATEGORIES,
    CLAIMS,
    PHASES,
    SEVERITIES,
    STATUSES,
    add_finding,
    compute_coverage,
    init_campaign,
    list_findings,
    update_finding,
    update_notebook,
)
from .campaign_report import render_campaign
from .live import (
    act_session,
    crop_session,
    probe_session,
    sheet_session,
    start_session,
    status_session,
    stop_session,
    strip_session,
    watch_session,
)

SERVER_INFO = {"name": "couchmix-playtest", "version": "1.0.0"}
PROTOCOL_VERSION = "2024-11-05"

# Keep legacy findings searchable. People judge highlights through moments.
FINDING_CATEGORIES = tuple(c for c in CATEGORIES if c != "fun")
FINDING_SEVERITIES = tuple(s for s in SEVERITIES if s != "preserve")

PLAYERS = {
    "description": "Controller count or profiles in pad order, e.g. p2,guest. Only multi-profile games accept names.",
    "oneOf": [{"type": "integer", "minimum": 1, "maximum": 4}, {"type": "string"}],
}

RESOLUTION = {
    "type": "string",
    "enum": list(campaign_cli.RESOLUTION_CHOICES),
    "description": "Use 540p (default) or 1080p for close inspection. Replays inherit the source resolution.",
}

TOOLS = [
    {
        "name": "campaign_init",
        "description": "Initialize a persistent playtest campaign workspace for any Couchmix game path, archive, or slug.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "players": PLAYERS,
                "target": {"type": "string"},
                "directory": {"type": "string"},
                "goal": {"type": "string", "description": "Extra context. Use selectors to limit scope."},
                "scope": {
                    "type": "string",
                    "enum": list(scope.SCOPES),
                    "description": "Full by default. Selectors imply targeted.",
                },
                **{k: {"type": "array", "items": {"type": "string"}} for k in ("levels", "rooms", "missions")},
                "focus": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific checks such as buying a shield. Use targets for broader requests.",
                },
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Boundaries to discover and fully cover, e.g. every boss, chapters 2–4, or crafting.",
                },
                "count": {"type": "integer", "minimum": 1, "description": "Test the first N distinct units"},
                "unit": {"type": "string", "description": "Singular unit for count, default level"},
                "slug": {"type": "string"},
                "build_dir": {"type": "string"},
                "build": {"type": "boolean"},
            },
            "required": ["target", "directory"],
        },
    },
    {
        "name": "campaign_snapshot",
        "description": "List named saves with campaign only. Give name, session and note to stop the session and capture its save.",
        "inputSchema": {
            "type": "object",
            "properties": {
                key: {"type": "string"} for key in ("campaign", "name", "session", "note")
            },
            "required": ["campaign"],
        },
    },
    {
        "name": "campaign_branch",
        "description": "Start independent live sessions from the same named save. Stop each when done.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "players": PLAYERS,
                "resolution": RESOLUTION,
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "campaign": {"type": "string"},
                "name": {"type": "string"},
                "count": {"type": "integer", "minimum": 1, "default": 1},
            },
            "required": ["campaign", "name"],
        },
    },
    {
        "name": "campaign_reproduce",
        "description": (
            "Give finding or session + from + to. Replay from the original save. Optionally supply a named snapshot "
            "or updated game path/cart. Compare screens, watches and runtime errors, without scoring play."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **{
                    key: {"type": "string"}
                    for key in ("campaign", "finding", "session", "snapshot", "target", "build_dir")
                },
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "from": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Frame before the check. Earlier inputs still run.",
                },
                "to": {"type": "integer", "minimum": 1, "description": "Outcome frame"},
                "box": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Outcome crop [left, top, right, bottom] at the recorded session resolution.",
                },
            },
            "required": ["campaign"],
        },
    },
    {
        "name": "campaign_note",
        "description": "Update persistent campaign notebook: phase, discovered controls, explored areas, leads, or notes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "phase": {"type": "string", "enum": list(PHASES)},
                "discovered_controls": {"type": "object", "additionalProperties": {"type": "string"}},
                "explored": {"type": "array", "items": {"type": "string"}},
                "add_leads": {"type": "array", "items": {"type": "string"}},
                "close_lead": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "status": {"type": "string", "enum": ["open", "tested", "wontfix"]},
                        "note": {"type": "string"},
                    },
                    "required": ["id", "status"],
                },
                "note": {"type": "string"},
            },
            "required": ["campaign"],
        },
    },
    {
        "name": "campaign_coverage",
        "description": "Compute cross-session visual novelty, control coverage, play time, FPS, errors, and open leads.",
        "inputSchema": {
            "type": "object",
            "properties": {"campaign": {"type": "string"}},
            "required": ["campaign"],
        },
    },
    {
        "name": "campaign_finding_add",
        "description": (
            "Log a problem with evidence. Use campaign moment CAMPAIGN add for highlights "
            "so a person can judge them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "title": {"type": "string"},
                "category": {"type": "string", "enum": list(FINDING_CATEGORIES)},
                "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
                "status": {"type": "string", "enum": list(STATUSES)},
                "summary": {"type": "string"},
                "player_impact": {"type": "string"},
                "recommendation": {"type": "string"},
                "verification": {"type": "string"},
                "session": {"type": "string"},
                "frames": {"type": "array", "items": {"type": "integer"}},
                "evidence_files": {"type": "array", "items": {"type": "string"}},
                "repro_inputs": {"type": "array", "items": {"type": "string"}},
                "source_ref": {"type": "string"},
                "claim": {"type": "string", "enum": ["", *CLAIMS]},
                "approach": {"type": "string", "description": "Dominant tactic used in three completed tries"},
                "challenge": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["campaign", "title", "category", "severity", "summary"],
        },
    },
    {
        "name": "campaign_finding_update",
        "description": "Update an existing finding's status (hypothesis/confirmed/dropped), severity, evidence, or fix.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "finding_id": {"type": "string"},
                "status": {"type": "string", "enum": list(STATUSES)},
                "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
                "category": {"type": "string", "enum": list(FINDING_CATEGORIES)},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "player_impact": {"type": "string"},
                "recommendation": {"type": "string"},
                "verification": {"type": "string"},
                "evidence_files": {"type": "array", "items": {"type": "string"}},
                "repro_inputs": {"type": "array", "items": {"type": "string"}},
                "source_ref": {"type": "string"},
                "claim": {"type": "string", "enum": ["", *CLAIMS]},
                "approach": {"type": "string"},
                "challenge": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "string"}},
                "session": {"type": "string"},
                "frames": {"type": "array", "items": {"type": "integer"}},
                "drop_evidence": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["campaign", "finding_id"],
        },
    },
    {
        "name": "campaign_finding_list",
        "description": "List campaign findings filtered by optional category, severity, or status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "severity": {"type": "string", "enum": list(SEVERITIES)},
                "status": {"type": "string", "enum": list(STATUSES)},
            },
            "required": ["campaign"],
        },
    },
    {
        "name": "campaign_report",
        "description": "Generate summary.md and interactive offline index.html for a campaign.",
        "inputSchema": {
            "type": "object",
            "properties": {"campaign": {"type": "string"}},
            "required": ["campaign"],
        },
    },
    {
        "name": "live_start",
        "description": "Start a frozen-between-turns Couchmix session and return its opening screen inline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "players": PLAYERS,
                "resolution": RESOLUTION,
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "target": {"type": "string"},
                "directory": {"type": "string"},
                "slug": {"type": "string"},
                "build_dir": {"type": "string"},
                "replay_from": {"type": "string"},
                "until": {"type": "integer"},
                "save_from": {"type": "string"},
                "boot": {"type": "integer"},
                "idle_timeout": {"type": "number"},
            },
            "required": ["target", "directory"],
        },
    },
    {
        "name": "live_act",
        "description": (
            "Send gamepad commands (a:5:45, p2=x:6, p1=ls-left,p2=ls-right:48, all=a:6:12) and see the final screen "
            "inline. Use each for a contact sheet or burst for a motion strip."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "commands": {"type": "array", "items": {"type": "string"}},
                "note": {"type": "string"},
                "stage": {"type": "string", "description": "Use access for prerequisite moves outside the requested test."},
                "burst": {"type": "integer"},
                "each": {"type": "boolean"},
                "stop_on_change": {
                    "type": "boolean",
                    "default": False,
                    "description": "Stop on a sharp screen change.",
                },
                "stop_on_stall": {
                    "type": "boolean",
                    "default": False,
                    "description": "Stop on sustained lack of motion across the entire screen.",
                },
            },
            "required": ["session", "commands"],
        },
    },
    {
        "name": "live_probe",
        "description": "Systematically test untried or specified gamepad controls to discover mechanics or break out of a stall.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pad": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
                "session": {"type": "string"},
                "controls": {"type": "array", "items": {"type": "string"}},
                "stage": {"type": "string", "description": "Use access for probes outside the requested test."},
                "hold": {"type": "integer"},
                "rest": {"type": "integer"},
                "stop_on_change": {"type": "boolean"},
            },
            "required": ["session"],
        },
    },
    {
        "name": "live_status",
        "description": "Check live session status, frame count, unique screens, controls tried/untried, and errors.",
        "inputSchema": {
            "type": "object",
            "properties": {"session": {"type": "string"}},
            "required": ["session"],
        },
    },
    {
        "name": "live_watch",
        "description": (
            "Mark HUD boxes (name=left,top,right,bottom) in pixels at the session resolution. "
            "An action ends early when a box changes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "boxes": {"type": "array", "items": {"type": "string"}},
                "clear": {"type": "boolean"},
            },
            "required": ["session"],
        },
    },
    {
        "name": "live_audio",
        "description": "Export a WAV between two frame numbers for direct listening. Excludes frozen time.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "from": {"type": "integer"},
                "to": {"type": "integer"},
                "out_path": {"type": "string"},
            },
            "required": ["session", "from", "to"],
        },
    },
    {
        "name": "live_strip",
        "description": "Lay the session's film between two frames out on one PNG, to judge motion, clipping and effects.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "from": {"type": "integer"},
                "to": {"type": "integer"},
                "count": {"type": "integer"},
                "out_path": {"type": "string"},
            },
            "required": ["session", "from", "to"],
        },
    },
    {
        "name": "campaign_command",
        "description": (
            "Run next, gate, resume, checkpoint, expand, route, end-early, goal, attempt, look, "
            "story, review, moment, watch, difficulty, stress or impression with campaign CLI arguments. "
            "Use difficulty CAMPAIGN run --attempt A01 --success-box L T R B for timing margin, "
            "or difficulty CAMPAIGN list or remove ID --reason TEXT. "
            "Use reel CAMPAIGN --export-mp4 PATH for a movie. Start a voting server in the CLI. "
            "Use stress CAMPAIGN add lazy|shortcut|progression with --what and --result and "
            "attempt IDs or play spans. Use stress CAMPAIGN list for gaps. Use route CAMPAIGN add "
            "--within G02 for discoveries. Before acting, use impression CAMPAIGN expect "
            "--at SESSION:FRAME --subject TEXT --expect TEXT. Reserve --fresh-eyes LABEL "
            "for a new observer with no prior context. After acting, use impression CAMPAIGN "
            "observe ID --at SESSION:FRAME --saw TEXT --clarity clear|surprising|unclear. "
            "Use impression CAMPAIGN list to check pending predictions. To resume at a specific "
            "resolution, use resume CAMPAIGN --resolution 540p or 1080p."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"args": {"type": "array", "items": {"type": "string"}}},
            "required": ["args"],
        },
    },
    {
        "name": "live_stop",
        "description": "Cleanly stop a live Couchmix session, capture wlproxy FPS stats, save snapshot, and render report.html.",
        "inputSchema": {
            "type": "object",
            "properties": {"session": {"type": "string"}},
            "required": ["session"],
        },
    },
    {
        "name": "live_sheet",
        "description": "Build an annotated contact sheet PNG of all, novel, or selected frames from a session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string"},
                "frames": {"type": "array", "items": {"type": "integer"}},
                "novel_only": {"type": "boolean"},
                "columns": {"type": "integer"},
                "out_path": {"type": "string"},
            },
            "required": ["session"],
        },
    },
    {
        "name": "live_crop",
        "description": (
            "Crop [left, top, right, bottom] in source pixels. Exact screenshots use the session "
            "resolution. Film samples use 540p. Ignore preview scaling."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "scale": {"type": "integer"},
                "out_path": {"type": "string"},
            },
            "required": ["source", "box"],
        },
    },
]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # The default exits the process, which would take the whole server down.
        raise ValueError(message)

    def exit(self, status=0, message=None):
        raise ValueError(message or self.format_help())


def _campaign_arguments(words: list[str]):
    parser = _Parser(prog="campaign")
    campaign_cli.add_parsers(parser.add_subparsers(dest="camp_cmd", required=True))
    return parser.parse_args(campaign_cli.normalize_order(words))


def dispatch_tool(name: str, args: dict) -> dict:
    if name == "campaign_init":
        return init_campaign(
            args["target"],
            Path(args["directory"]),
            goal=args.get("goal"),
            players=args.get("players"),
            **{k: args.get(k) for k in ("scope", "levels", "rooms", "missions", "focus", "targets", "count", "unit")},
            slug=args.get("slug"),
            build_dir=Path(args["build_dir"]) if args.get("build_dir") else None,
            build=bool(args.get("build", False)),
        )
    if name == "campaign_snapshot":
        return campaign_cli.snapshot(
            Path(args["campaign"]).resolve(), args.get("name"), args.get("session"), args.get("note")
        )
    if name == "campaign_branch":
        return snapshots.branch(
            Path(args["campaign"]),
            args["name"],
            count=args.get("count", 1),
            players=args.get("players"),
            resolution=args.get("resolution"),
            no_audio=bool(args.get("no_audio", False)),
            no_virtual_clock=bool(args.get("no_virtual_clock", False)),
        )
    if name == "campaign_reproduce":
        return reproduce.reproduce(
            Path(args["campaign"]), args.get("finding"), session=args.get("session"),
            start=args.get("from"), end=args.get("to"), snapshot=args.get("snapshot"),
            target=args.get("target"), build_dir=Path(args["build_dir"]) if args.get("build_dir") else None,
            box=args.get("box"),
            no_audio=bool(args.get("no_audio", False)),
            no_virtual_clock=bool(args.get("no_virtual_clock", False)),
        )
    if name == "campaign_note":
        close = args.get("close_lead")
        close_tuple = (close["id"], close["status"], close.get("note", "")) if close else None
        return update_notebook(
            Path(args["campaign"]),
            phase=args.get("phase"),
            discovered_controls=args.get("discovered_controls"),
            explored=args.get("explored"),
            add_leads=args.get("add_leads"),
            close_lead=close_tuple,
            note=args.get("note"),
        )
    if name == "campaign_coverage":
        return compute_coverage(Path(args["campaign"]))
    if name == "campaign_finding_add":
        return add_finding(
            Path(args["campaign"]),
            title=args["title"],
            category=args["category"],
            severity=args["severity"],
            status=args.get("status", "confirmed"),
            summary=args["summary"],
            player_impact=args.get("player_impact", ""),
            recommendation=args.get("recommendation", ""),
            verification=args.get("verification", ""),
            session=args.get("session", ""),
            frames=args.get("frames"),
            evidence_files=args.get("evidence_files"),
            repro_inputs=args.get("repro_inputs"),
            source_ref=args.get("source_ref", ""),
            claim=args.get("claim", ""),
            approach=args.get("approach", ""),
            challenge=args.get("challenge", ""),
            lines=args.get("lines"),
        )
    if name == "campaign_finding_update":
        return update_finding(
            Path(args["campaign"]),
            args["finding_id"],
            title=args.get("title"),
            category=args.get("category"),
            severity=args.get("severity"),
            status=args.get("status"),
            summary=args.get("summary"),
            player_impact=args.get("player_impact"),
            recommendation=args.get("recommendation"),
            verification=args.get("verification"),
            evidence_files=args.get("evidence_files"),
            repro_inputs=args.get("repro_inputs"),
            source_ref=args.get("source_ref"),
            **{k: args.get(k) for k in ("claim", "challenge", "approach", "lines", "session", "frames", "drop_evidence")},
        )
    if name == "campaign_finding_list":
        return {
            "ok": True,
            "findings": list_findings(
                Path(args["campaign"]),
                category=args.get("category"),
                severity=args.get("severity"),
                status=args.get("status"),
            ),
        }
    if name == "campaign_report":
        return render_campaign(Path(args["campaign"]))
    if name == "live_start":
        return start_session(
            args["target"],
            Path(args["directory"]),
            slug=args.get("slug"),
            build_dir=Path(args["build_dir"]) if args.get("build_dir") else None,
            players=args.get("players"),
            resolution=args.get("resolution"),
            no_audio=bool(args.get("no_audio", False)),
            no_virtual_clock=bool(args.get("no_virtual_clock", False)),
            replay_from=Path(args["replay_from"]) if args.get("replay_from") else None,
            until=args.get("until"),
            save_from=Path(args["save_from"]) if args.get("save_from") else None,
            boot=args.get("boot"),
            idle_timeout=float(args.get("idle_timeout", 1200.0)),
        )
    if name == "live_act":
        return act_session(
            Path(args["session"]),
            args["commands"],
            note=args.get("note", ""),
            stage=args.get("stage"),
            burst=int(args.get("burst", 1)),
            each=bool(args.get("each", False)),
            stop_on_change=bool(args.get("stop_on_change", False)),
            stop_on_stall=bool(args.get("stop_on_stall", False)),
        )
    if name == "live_probe":
        return probe_session(
            Path(args["session"]),
            controls=args.get("controls"),
            stage=args.get("stage"),
            pad=args.get("pad", 1),
            hold=int(args.get("hold", 6)),
            rest=int(args.get("rest", 24)),
            stop_on_change=bool(args.get("stop_on_change", True)),
        )
    if name == "live_status":
        return status_session(Path(args["session"]))
    if name == "live_watch":
        return watch_session(
            Path(args["session"]), args.get("boxes"), clear=bool(args.get("clear", False))
        )
    if name == "live_audio":
        return audio.export(
            Path(args["session"]), int(args["from"]), int(args["to"]),
            out_path=Path(args["out_path"]) if args.get("out_path") else None,
        )
    if name == "live_strip":
        return strip_session(
            Path(args["session"]),
            int(args["from"]),
            int(args["to"]),
            count=int(args.get("count", 9)),
            out_path=Path(args["out_path"]) if args.get("out_path") else None,
        )
    if name == "campaign_command":
        options = _campaign_arguments(args["args"])
        if options.camp_cmd == "reel" and options.export_mp4 is None:
            raise ValueError("Start the interactive reel from the CLI or use --export-mp4 here")
        return campaign_cli.run(options)
    if name == "live_stop":
        return stop_session(Path(args["session"]))
    if name == "live_sheet":
        return sheet_session(
            Path(args["session"]),
            frames=args.get("frames"),
            novel_only=bool(args.get("novel_only", False)),
            out_path=Path(args["out_path"]) if args.get("out_path") else None,
            columns=int(args.get("columns", 3)),
        )
    if name == "live_crop":
        box = tuple(int(v) for v in args["box"])
        if len(box) != 4:
            raise ValueError("box must have 4 integers [left, top, right, bottom]")
        return crop_session(
            Path(args["source"]),
            box,
            out_path=Path(args["out_path"]) if args.get("out_path") else None,
            scale=int(args.get("scale", 2)),
        )
    raise ValueError(f"Unknown tool {name!r}")


def _content(name: str, payload: dict) -> list[dict]:
    """Keep the original JSON first. The preview never replaces the recorded evidence."""
    blocks = [{"type": "text", "text": json.dumps(payload, indent=2)}]
    if name in ("live_act", "live_probe"):
        key = next((k for k in ("sheet", "strip", "screen") if payload.get(k)), None)
    elif name in ("campaign_reproduce", "campaign_branch", "campaign_snapshot", "campaign_command"):
        key = "sheet" if payload.get("sheet") else "screen"
    elif name == "live_start":
        key = "screen"
    else:
        key = {"live_strip": "strip", "live_sheet": "sheet", "live_crop": "crop"}.get(name)
    if not key or not payload.get(key):
        return blocks

    routine = key == "screen"
    try:
        with Image.open(payload[key]) as image:
            image.thumbnail((640, 360) if routine else (2048, 2048), Image.Resampling.LANCZOS)
            data = io.BytesIO()
            image.convert("RGB").save(
                data, format="JPEG", quality=82 if routine else 90, subsampling=2 if routine else 0
            )
        encoded = base64.b64encode(data.getbuffer()).decode("ascii")
        blocks.append({"type": "image", "mimeType": "image/jpeg", "data": encoded})
    except (OSError, ValueError, Image.DecompressionBombError):
        # Input has already landed. A missing or unreadable preview must not invite a retry.
        pass
    return blocks


def handle_message(msg: dict) -> dict | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            payload = dispatch_tool(name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": _content(name, payload),
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            # One bad call must not take the server down.
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            }
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            reply = handle_message(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
