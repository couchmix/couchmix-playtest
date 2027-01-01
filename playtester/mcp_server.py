"""Stdio MCP server exposing Couchmix live playtest & campaign tools."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

from PIL import Image

from . import audio, campaign_cli, mcp_schema, mcp_typed, reproduce, scope, snapshots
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
    lifecycle_session,
    probe_session,
    sheet_session,
    start_session,
    status_session,
    stop_session,
    strip_session,
    watch_session,
)
from .mcp_policy import Access
from .mcp_telemetry import Telemetry

SERVER_INFO = {"name": "couchmix-playtest", "version": "1.0.0"}
PROTOCOL_VERSION = "2024-11-05"

# Keep legacy findings searchable. People judge highlights through moments.
FINDING_CATEGORIES = tuple(c for c in CATEGORIES if c != "fun")
FINDING_SEVERITIES = tuple(s for s in SEVERITIES if s != "preserve")

PLAYERS = mcp_typed.PLAYERS
RESOLUTION = mcp_typed.RESOLUTION

_TEXT = {"type": "string", "minLength": 1}
_TEXTS = {"type": "array", "items": _TEXT}
_FRAMES = {"type": "array", "items": {"type": "integer", "minimum": 0}}
_BOX = {**_FRAMES, "minItems": 4, "maxItems": 4}
_FINDING_FIELDS = {
    "campaign": _TEXT,
    "title": _TEXT,
    "category": {"type": "string", "enum": list(FINDING_CATEGORIES)},
    "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
    "status": {"type": "string", "enum": list(STATUSES)},
    "summary": _TEXT,
    "player_impact": {"type": "string"},
    "recommendation": {"type": "string"},
    "verification": {"type": "string"},
    "session": {"type": "string"},
    "frames": _FRAMES,
    "evidence_files": _TEXTS,
    "repro_inputs": _TEXTS,
    "source_ref": {"type": "string"},
    "claim": {"type": "string", "enum": ["", *CLAIMS]},
    "approach": {"type": "string", "description": "Dominant tactic used in three completed tries"},
    "challenge": {"type": "string"},
    "lines": _TEXTS,
}

TOOLS = [
    {
        "name": "campaign_init",
        "description": "Initialize a persistent playtest campaign workspace for any Couchmix game path, archive, or slug.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "players": PLAYERS,
                "target": _TEXT,
                "directory": _TEXT,
                "goal": {
                    "type": "string",
                    "description": "Extra context. Use selectors to limit scope.",
                },
                "scope": {
                    "type": "string",
                    "enum": list(scope.SCOPES),
                    "description": "Full by default. Selectors imply targeted.",
                },
                **dict.fromkeys(("levels", "rooms", "missions"), _TEXTS),
                "focus": {
                    **_TEXTS,
                    "description": "Specific checks such as buying a shield. Use targets for broader requests.",
                },
                "targets": {
                    **_TEXTS,
                    "description": "Boundaries to discover and fully cover, e.g. every boss, chapters 2–4, or crafting.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Test the first N distinct units",
                },
                "unit": {**_TEXT, "description": "Singular unit for count, default level"},
                "slug": _TEXT,
                "build_dir": _TEXT,
                "build": {"type": "boolean"},
            },
            "required": ["target", "directory"],
            "dependentRequired": {"unit": ["count"]},
        },
    },
    {
        "name": "campaign_snapshot",
        "description": "List named saves with campaign only. Give name, session and note to stop the session and capture its save.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": dict.fromkeys(("campaign", "name", "session", "note"), _TEXT),
            "required": ["campaign"],
            "dependentRequired": {
                "name": ["session", "note"],
                "session": ["name", "note"],
                "note": ["name", "session"],
            },
        },
    },
    {
        "name": "campaign_branch",
        "description": "Start independent live sessions from the same named save. Stop each when done.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "players": PLAYERS,
                **mcp_typed.DISPLAY,
                "corrupt_save": {"type": "string", "enum": list(snapshots.CORRUPT_MODES)},
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "campaign": _TEXT,
                "name": _TEXT,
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
            "additionalProperties": False,
            "properties": {
                **dict.fromkeys(
                    ("campaign", "finding", "session", "snapshot", "target", "build_dir"), _TEXT
                ),
                "no_rumble": {"type": "boolean"},
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "from": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Frame before the check. Earlier inputs still run.",
                },
                "to": {"type": "integer", "minimum": 1, "description": "Outcome frame"},
                "box": {
                    **_BOX,
                    "description": "Outcome crop [left, top, right, bottom] at the recorded session resolution.",
                },
            },
            "required": ["campaign"],
            "if": {"required": ["finding"]},
            "then": {
                "not": {"anyOf": [{"required": [key]} for key in ("session", "from", "to")]},
                "description": "Choose a finding or a session range (session, from, to).",
            },
            "else": {"required": ["session", "from", "to"]},
        },
    },
    {
        "name": "campaign_note",
        "description": "Update persistent campaign notebook: phase, discovered controls, explored areas, leads, or notes.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "campaign": _TEXT,
                "phase": {"type": "string", "enum": list(PHASES)},
                "discovered_controls": {
                    "type": "object",
                    "propertyNames": {**_TEXT, "pattern": r"\S"},
                    "additionalProperties": {**_TEXT, "pattern": r"\S"},
                },
                "explored": _TEXTS,
                "add_leads": _TEXTS,
                "close_lead": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "id": _TEXT,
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
            "additionalProperties": False,
            "properties": {"campaign": _TEXT},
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
            "additionalProperties": False,
            "properties": _FINDING_FIELDS,
            "required": ["campaign", "title", "category", "severity", "summary"],
        },
    },
    {
        "name": "campaign_finding_update",
        "description": "Update an existing finding's status (hypothesis/confirmed/dropped), severity, evidence, or fix.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_FINDING_FIELDS,
                "finding_id": _TEXT,
                "drop_evidence": _TEXTS,
            },
            "required": ["campaign", "finding_id"],
        },
    },
    {
        "name": "campaign_finding_list",
        "description": "List campaign findings filtered by optional category, severity, or status.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "campaign": _TEXT,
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
            "additionalProperties": False,
            "properties": {"campaign": _TEXT},
            "required": ["campaign"],
        },
    },
    {
        "name": "live_start",
        "description": "Start a frozen-between-turns Couchmix session and return its opening screen inline.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "players": PLAYERS,
                **mcp_typed.DISPLAY,
                "no_audio": {"type": "boolean"},
                "no_virtual_clock": {"type": "boolean"},
                "target": _TEXT,
                "directory": _TEXT,
                "slug": _TEXT,
                "build_dir": _TEXT,
                "replay_from": _TEXT,
                "until": {"type": "integer", "minimum": 0},
                "save_from": _TEXT,
                "boot": {"type": "integer", "minimum": 1, "maximum": 600},
                "idle_timeout": {"type": "number", "exclusiveMinimum": 0},
            },
            "required": ["target", "directory"],
            "dependentRequired": {"until": ["replay_from"]},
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
            "additionalProperties": False,
            "properties": {
                "session": _TEXT,
                "commands": {**_TEXTS, "minItems": 1},
                "note": {"type": "string"},
                "stage": {
                    **_TEXT,
                    "description": "Use access for prerequisite moves outside the requested test.",
                },
                "burst": {"type": "integer", "minimum": 1, "maximum": 12},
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
            "additionalProperties": False,
            "properties": {
                "pad": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
                "session": _TEXT,
                "controls": {**_TEXTS, "minItems": 1},
                "stage": {
                    **_TEXT,
                    "description": "Use access for probes outside the requested test.",
                },
                "hold": {"type": "integer", "minimum": 1, "maximum": 120},
                "rest": {"type": "integer", "minimum": 0, "maximum": 180},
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
            "additionalProperties": False,
            "properties": {"session": _TEXT},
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
            "additionalProperties": False,
            "properties": {
                "session": _TEXT,
                "boxes": _TEXTS,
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
            "additionalProperties": False,
            "properties": {
                "session": _TEXT,
                "from": {"type": "integer", "minimum": 0},
                "to": {"type": "integer", "minimum": 1},
                "out_path": _TEXT,
            },
            "required": ["session", "from", "to"],
        },
    },
    {
        "name": "live_strip",
        "description": "Lay the session's film between two frames out on one PNG, to judge motion, clipping and effects.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "session": _TEXT,
                "from": {"type": "integer", "minimum": 0},
                "to": {"type": "integer", "minimum": 1},
                "count": {"type": "integer", "minimum": 2, "maximum": 24},
                "out_path": _TEXT,
            },
            "required": ["session", "from", "to"],
        },
    },
    {
        "name": "campaign_command",
        "description": (
            "Prefer campaign_next, campaign_resume, campaign_goal, campaign_attempt, campaign_look "
            "and campaign_impression. Use this fallback with campaign CLI arguments for gate, "
            "checkpoint, expand, route, end-early, story, review, moment, watch, difficulty or stress. "
            "Use difficulty CAMPAIGN run --attempt A01 --success-box L T R B for timing margin, "
            "or difficulty CAMPAIGN list or remove ID --reason TEXT. "
            "Use reel CAMPAIGN --export-mp4 PATH for a movie. Start a voting server in the CLI. "
            "Use stress CAMPAIGN add lazy|shortcut|progression with --what and --result and "
            "attempt IDs or play spans. Use stress CAMPAIGN list for gaps. Use route CAMPAIGN add "
            "--within G02 for discoveries. For ambiguous decisions, use impression CAMPAIGN expect "
            "--at SESSION:FRAME --subject TEXT --expect TEXT. Reserve --fresh-eyes LABEL "
            "for a new observer with no prior context. After acting, use impression CAMPAIGN "
            "observe ID --at SESSION:FRAME --saw TEXT --clarity clear|surprising|unclear. "
            "Use impression CAMPAIGN list to check pending predictions. To resume at a specific "
            "resolution, use resume CAMPAIGN --resolution 540p or 1080p."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"args": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
            "required": ["args"],
        },
    },
    {
        "name": "live_stop",
        "description": "Cleanly stop a live Couchmix session, capture wlproxy FPS stats, save snapshot, and render report.html.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"session": _TEXT},
            "required": ["session"],
        },
    },
    {
        "name": "live_sheet",
        "description": "Build an annotated contact sheet PNG of all, novel, or selected frames from a session.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "session": _TEXT,
                "frames": {**_FRAMES, "minItems": 1},
                "novel_only": {"type": "boolean"},
                "columns": {"type": "integer", "minimum": 1},
                "out_path": _TEXT,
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
            "additionalProperties": False,
            "properties": {
                "source": _TEXT,
                "box": _BOX,
                "scale": {"type": "integer", "minimum": 1},
                "out_path": _TEXT,
            },
            "required": ["source", "box"],
        },
    },
]


for _tool, _actions in (("live_console", ["suspend"]), ("live_pad", ["disconnect", "reconnect"])):
    _pad = _tool == "live_pad"
    TOOLS.append(
        {
            "name": _tool,
            "description": (
                "Disconnect or reconnect a virtual pad. Use with_suspend on disconnect to reconnect on resume."
                if _pad
                else "Simulate console Home suspend and return, with real elapsed time by default."
            ),
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "session": _TEXT,
                    "action": {"type": "string", "enum": _actions},
                    "seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
                    "pause_clock": {"type": "boolean"},
                    **(
                        {
                            "pad": {"type": "integer", "minimum": 1, "maximum": 4},
                            "with_suspend": {"type": "boolean"},
                        }
                        if _pad
                        else {}
                    ),
                },
                "required": ["session", "action", *(["pad"] if _pad else [])],
            },
        }
    )
TOOLS.extend(mcp_typed.TOOLS)
TYPED = {tool["name"] for tool in mcp_typed.TOOLS}
VALIDATORS = mcp_schema.validators(TOOLS)


class _Parser(argparse.ArgumentParser):
    def print_help(self, file=None):
        # Keep argparse output off the JSON-RPC stream, including subparser help.
        raise ValueError(self.format_help())

    def error(self, message):
        # The default exits the process, which would take the whole server down.
        raise ValueError(message)

    def exit(self, status=0, message=None):
        raise ValueError(message or self.format_help())


def _campaign_arguments(words: list[str]):
    parser = _Parser(prog="campaign")
    campaign_cli.add_parsers(parser.add_subparsers(dest="camp_cmd", required=True))
    return parser.parse_args(campaign_cli.normalize_order(words))


def dispatch_tool(name: str, args: dict, access: Access | None = None) -> dict:
    mcp_schema.validate(VALIDATORS, name, args)
    access = access or Access()
    args = args.copy()
    options = _campaign_arguments(args["args"]) if name == "campaign_command" else None
    access.check(name, args, options)
    if options is not None:
        if (
            options.camp_cmd == "difficulty" and options.action == "run"
            and access.role and os.getenv("PLAYTEST_SLICE_DEADLINE")
        ):
            # Parallel timing replays must finish their worker teardown. They
            # cannot safely be killed at a model slice boundary.
            raise ValueError("Run difficulty measurements separately after unattended play")
        if options.camp_cmd == "reel" and options.export_mp4 is None:
            raise ValueError("Start the interactive reel from the CLI or use --export-mp4 here")
        return campaign_cli.run(options)
    if name in TYPED:
        return mcp_typed.dispatch(name, args)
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
            corrupt_save=args.get("corrupt_save"),
            **{k: args[k] for k in ("no_rumble", "cap_height", "performance_mode") if k in args},
            players=args.get("players"),
            resolution=args.get("resolution"),
            no_audio=bool(args.get("no_audio", False)),
            no_virtual_clock=bool(args.get("no_virtual_clock", False)),
        )
    if name == "campaign_reproduce":
        return reproduce.reproduce(
            Path(args["campaign"]),
            args.get("finding"),
            session=args.get("session"),
            start=args.get("from"),
            end=args.get("to"),
            snapshot=args.get("snapshot"),
            target=args.get("target"),
            build_dir=Path(args["build_dir"]) if args.get("build_dir") else None,
            box=args.get("box"),
            **({"no_rumble": True} if args.get("no_rumble") else {}),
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
        return compute_coverage(Path(args["campaign"]), persist=access.role != "reviewer")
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
            **{k: args[k] for k in ("no_rumble", "cap_height", "performance_mode") if k in args},
            no_audio=bool(args.get("no_audio", False)),
            no_virtual_clock=bool(args.get("no_virtual_clock", False)),
            replay_from=Path(args["replay_from"]) if args.get("replay_from") else None,
            until=args.get("until"),
            save_from=Path(args["save_from"]) if args.get("save_from") else None,
            boot=args.get("boot"),
            idle_timeout=float(args.get("idle_timeout", 1200.0)),
        )
    if name in ("live_console", "live_pad"):
        session = Path(args.pop("session"))
        return lifecycle_session(session, {"op": args.pop("action"), **args})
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


def _content(name: str, payload: dict, access: Access | None = None) -> list[dict]:
    """Keep the original JSON first. The preview never replaces the recorded evidence."""
    blocks = [{"type": "text", "text": json.dumps(payload, indent=2)}]
    if name in ("live_act", "live_probe"):
        key = next((k for k in ("sheet", "strip", "screen") if payload.get(k)), None)
    elif name in ("campaign_reproduce", "campaign_branch", "campaign_snapshot", "campaign_command"):
        key = "sheet" if payload.get("sheet") else "screen"
    elif name in ("live_start", "campaign_resume", "live_console", "live_pad"):
        key = "screen"
    elif name == "campaign_look":
        key = "image"
    else:
        key = {"live_strip": "strip", "live_sheet": "sheet", "live_crop": "crop"}.get(name)
    if not key or not payload.get(key):
        return blocks

    routine = key == "screen"
    try:
        if access:
            access.check_preview(Path(payload[key]))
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


def handle_message(msg: dict, access: Access | None = None, telemetry: Telemetry | None = None) -> dict | None:
    access = access or Access()
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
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
        tools = [tool for tool in TOOLS if access.visible(tool["name"])]
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools}}
    if method == "tools/call":
        started = time.perf_counter()
        error = None
        name = ""
        try:
            params = msg.get("params")
            if not isinstance(params, dict):
                raise TypeError("tools/call params must be an object")
            name = params.get("name", "")
            arguments = params.get("arguments", {})
            if telemetry and name == "campaign_init" and access.visible(name):
                mcp_schema.validate(VALIDATORS, name, arguments)
                # Don't create even an error log inside a valid init destination.
                if telemetry.path.is_relative_to(Path(arguments["directory"]).resolve()):
                    telemetry = None
                    raise ValueError("Telemetry log must be outside the campaign directory")
            payload = dispatch_tool(name, arguments, access)
            # A confined actor has no shell clock. Keep the countdown out of
            # stored campaign evidence and ordinary interactive tool replies.
            deadline = os.getenv("PLAYTEST_SLICE_DEADLINE")
            if deadline and access.role and isinstance(payload, dict):
                with suppress(ValueError, OverflowError):
                    left = max(0, int(float(deadline) - time.monotonic()))
                    payload = {**payload, "slice_seconds_left": left}
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": _content(name, payload, access),
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            # One bad call must not take the server down.
            error = str(exc)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": error})}],
                    "isError": True,
                },
            }
        finally:
            if telemetry:
                try:
                    telemetry.record(
                        role=access.role or "interactive", tool=name if isinstance(name, str) else "",
                        duration_ms=round((time.perf_counter() - started) * 1000, 3), error=error,
                    )
                except (ValueError, OSError) as exc:
                    # The tool may already have committed a mutation. Avoid inviting a retry.
                    print(f"MCP telemetry failed: {exc}", file=sys.stderr)
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main(campaign: Path | None = None, role: str | None = None, telemetry_log: Path | None = None):
    with closing(Access(campaign, role)) as access:
        log = telemetry_log or os.environ.get("PLAYTEST_TELEMETRY_LOG")
        telemetry = Telemetry(Path(log), access.campaign) if log else None
        _serve(access, telemetry)


def _serve(access, telemetry):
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
            reply = handle_message(msg, access, telemetry)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
