"""Universal command line interface to the Couchmix playtester."""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import signal
import sys
from datetime import datetime
from pathlib import Path

from playtester import audio, campaign_cli, scope, virtual_clock
from playtester.anchors import rule_id, snapshot_rules, teach
from playtester.audit import evaluate
from playtester.campaign import (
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
from playtester.campaign_report import render_campaign
from playtester.comparison import check_summary, compare, vote_summary
from playtester.controls import PAD_PROTOCOL
from playtester.game import PROFILES, ROOT, discover_games, load_game
from playtester.live import (
    DEFAULT_IDLE_TIMEOUT,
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
from playtester.report import index, pair_page, render
from playtester.review import load_trace, review
from playtester.session import run, source_id, write_json
from playtester.sweep import sweep
from playtester.vision import INKLING, Vision


def destination():
    return ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def vision_args(p):
    p.add_argument("--model", default=INKLING, help="Local vision model identifier")
    p.add_argument(
        "--endpoint", help="Loopback OpenAI-compatible /v1 base URL (default: Lemonade Inkling)"
    )
    p.add_argument(
        "--seed", type=int, default=83, help="Model and timing seed, independent of game RNG"
    )


def location(p, *, build=True):
    p.add_argument(
        "--games-root",
        type=Path,
        default=ROOT.parent,
        help="Directory scanned for Couchmix games when passing slugs or 'all'",
    )
    p.add_argument("--game", help="Select one game slug in a multi-game couchmix.json")
    p.add_argument("--dir", dest="build_dir", type=Path, help="Subdirectory holding the built game")
    p.add_argument("--repo", type=Path, help="Explicit game directory or archive override")
    if not build:
        p.set_defaults(build=False)
        return
    p.add_argument(
        "--build",
        action="store_true",
        help="Run the game's couchmix-dev.json / package.json build command before playing",
    )


def campaign_options(ci, *, unattended=False):
    ci.add_argument("target", metavar="game", nargs="?", help="Couchmix game directory, .tar.gz archive, or slug")
    ci.add_argument("--out", type=Path, required=unattended, help="Campaign directory" if unattended else "Campaign directory (default: runs/campaigns/<slug>-<ts>)")
    ci.add_argument("--goal", help="Extra context for the player. Use a selector to limit scope.")
    ci.add_argument("--players", help="Default count or roster for campaign resume, e.g. p2,guest")
    ci.add_argument("--scope", choices=scope.SCOPES, help="Full by default. Selectors imply targeted.")
    ci.add_argument(
        "--level", "--levels", dest="levels", nargs="+", action="extend",
        help="Quoted names or IDs, e.g. 1 4 5 or 1,4,5. Put the game first for named lists.",
    )
    ci.add_argument("--room", dest="rooms", action="append", help="Room name or number (repeatable)")
    ci.add_argument("--mission", dest="missions", action="append", help="Mission name or number (repeatable)")
    ci.add_argument("--focus", action="append", help="Any specific test, e.g. 'Buy and equip a shield' (repeatable)")
    ci.add_argument(
        "--target", dest="targets", action="append", metavar="BOUNDARY",
        help="Discover and cover everything in a boundary, e.g. 'Every boss' (repeatable)",
    )
    ci.add_argument("--count", type=int, help="Play this many distinct units, starting from the first")
    ci.add_argument("--unit", help="Singular unit for --count, e.g. room or race (default level)")
    location(ci, build=not unattended)


def analysis_options(p):
    p.add_argument(
        "--rules", type=Path, default=PROFILES, help="Optional saved visual rules directory"
    )


def parser():
    root = argparse.ArgumentParser(
        prog="playtest",
        description="Universal zero-config playtester running games through Couchmix.",
    )
    subs = root.add_subparsers(dest="command", required=True)
    p = subs.add_parser("doctor", help="Check console dependencies and local agent login status")
    p.add_argument("--json", action="store_true", help="Print machine-readable diagnostics")

    p = subs.add_parser("list", help="Discover Couchmix games from couchmix.json manifests")
    location(p)

    p = subs.add_parser("run", help="Play any Couchmix game directory, archive, or slug")
    campaign_cli.runtime_options(p)
    campaign_cli.performance_options(p)
    p.add_argument("--resolution", choices=campaign_cli.RESOLUTION_CHOICES)
    p.add_argument(
        "games",
        nargs="+",
        help="Paths to Couchmix game directories or .tar.gz archives, slugs under --games-root, or 'all'",
    )
    p.add_argument(
        "--mode",
        choices=["discover", "guided", "idle", "manual"],
        default="discover",
        help="discover (default cold start), idle (neutral pad), manual (stdin), or guided (requires --controls)",
    )
    p.add_argument(
        "--resume",
        action="store_true",
        help="Resume an identical batch at trial boundaries. Requires --out.",
    )
    p.add_argument(
        "--steps", type=int, default=12, help="Decision budget per game (default: 12)"
    )
    p.add_argument("--repeat", type=int, default=1, help="Fresh runs per game, incrementing seed")
    p.add_argument("--brief", help="Optional custom player goal (defaults to couchmix.json blurb)")
    p.add_argument("--controls", help="Optional control notes for --mode guided")
    p.add_argument("--boot", type=int, help="Optional post-map settle time in 60 Hz ticks")
    p.add_argument(
        "--review",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Separate visual review (default on for discover/guided)",
    )
    p.add_argument("--sample", type=int, default=12, help="Max screens for model review")
    p.add_argument("--out", type=Path, help="New directory for this group of runs")
    location(p)
    vision_args(p)

    p = subs.add_parser("replay", help="Replay recorded Couchmix controller inputs on a fresh run")
    campaign_cli.runtime_options(p)
    p.add_argument("trial", type=Path)
    p.add_argument("target", nargs="?", help="Optional game directory, archive, or slug override")
    p.add_argument("--out", type=Path)
    location(p)

    p = subs.add_parser("sweep", help="Replay while varying a single command or hold duration")
    campaign_cli.runtime_options(p)
    p.add_argument("trial", type=Path)
    p.add_argument("target", nargs="?", help="Optional game directory, archive, or slug override")
    position = p.add_mutually_exclusive_group(required=True)
    position.add_argument(
        "--move", type=int, help="Screen number immediately after the selected input"
    )
    position.add_argument(
        "--next",
        dest="move",
        action="store_const",
        const=None,
        help="Try a new equal-duration command after the last recorded move",
    )
    variants = p.add_mutually_exclusive_group(required=True)
    variants.add_argument("--holds", type=int, nargs="+", help="Hold durations in ticks")
    variants.add_argument(
        "--commands", nargs="+", help="Commands with the same tick total as the original"
    )
    p.add_argument("--out", type=Path)
    location(p)

    p = subs.add_parser("review", help="Evaluate an existing trial in a fresh vision context")
    p.add_argument("trials", nargs="+", type=Path)
    p.add_argument("--sample", type=int, default=12)
    p.add_argument("--replace", action="store_true")
    vision_args(p)

    p = subs.add_parser("report", help="Rebuild an offline trial report or study index")
    analysis_options(p)
    p.add_argument("directory", type=Path)

    p = subs.add_parser(
        "anchor", help="Optional: record a checked region for visual matching"
    )
    p.add_argument("trial", type=Path)
    p.add_argument("check")
    p.add_argument("result", choices=["seen", "missed", "unknown", "cue"])
    p.add_argument(
        "--expected", nargs="+", help="Controls associated with a visible prompt, for cue only"
    )
    p.add_argument("frame", type=int)
    p.add_argument("--box", type=int, nargs=4, required=True, metavar=("X", "Y", "RIGHT", "BOTTOM"))
    p.add_argument("--note", required=True, help="Concrete visible evidence")
    p.add_argument("--tolerance", type=float, default=0.025)
    analysis_options(p)

    p = subs.add_parser("compare", help="Make a blinded prediction in both presentation orders")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sample", type=int, default=5, help="Frames per condition")
    vision_args(p)

    p = subs.add_parser(
        "audit", help="Measure check accuracy against labels of the same recordings"
    )
    p.add_argument("directory", type=Path)
    analysis_options(p)

    p = subs.add_parser("calibrate", help="Check recorded player responses against predictions")
    analysis_options(p)
    p.add_argument("directory", type=Path, help="A reviewed trial or comparison folder")

    # Persistent interactive live sessions for frontier agent campaigns.
    live_p = subs.add_parser("live", help="Interactive persistent Couchmix game session for AI agents")
    live_subs = live_p.add_subparsers(dest="live_cmd", required=True)

    ls = live_subs.add_parser("start", help="Launch a live frozen-between-turns Couchmix game")
    campaign_cli.runtime_options(ls)
    campaign_cli.performance_options(ls)
    ls.add_argument("target", help="Couchmix game directory, .tar.gz archive, or slug")
    ls.add_argument("--out", type=Path, help="Explicit session output directory")
    ls.add_argument("--campaign", type=Path, help="Campaign folder to create the session inside")
    ls.add_argument("--name", help="Session name under <campaign>/sessions/ (e.g. cold-start)")
    ls.add_argument("--replay-from", type=Path, help="Replay a session from its original starting save")
    ls.add_argument("--until", type=int, help="Replay frames 1..N from --replay-from before taking over live")
    ls.add_argument("--players", help="1–4 or profiles in pad order, e.g. p1,guest")
    ls.add_argument(
        "--resolution",
        choices=campaign_cli.RESOLUTION_CHOICES,
        help="Use 540p (default) or 1080p for inspection. Replays inherit the source resolution.",
    )
    ls.add_argument("--save-from", type=Path, help="Load a session or snapshot directory, overriding any inherited seed")
    ls.add_argument("--boot", type=int, help="Optional post-map settle time in 60 Hz ticks")
    ls.add_argument("--brief", help="Optional session brief")
    ls.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    location(ls)

    for name, help_text in (
        ("console", "Suspend and resume the game"),
        ("pad", "Disconnect or reconnect a controller"),
    ):
        event = live_subs.add_parser(name, help=help_text)
        event.add_argument("session", type=Path)
        if name == "console":
            event.add_argument("operation", choices=("suspend",))
        else:
            event.add_argument("operation", choices=("disconnect", "reconnect"))
            event.add_argument("pad", type=int, choices=range(1, 5))
            event.add_argument(
                "--with-suspend",
                action="store_true",
                default=None,
                help="Disconnect, open Home, then reconnect before resuming",
            )
        event.add_argument(
            "--seconds", type=float, help="Suspension duration in seconds (default 3)"
        )
        event.add_argument(
            "--pause-clock",
            action="store_true",
            default=None,
            help="Pause engine monotonic time during suspension",
        )

    la = live_subs.add_parser("act", help="Send one or more gamepad commands to a live session")
    la.add_argument("session", type=Path)
    la.add_argument("commands", nargs="+", help="Commands such as a:5:45, p2=x:6, p1=ls-left,p2=ls-right:30 or all=a:6:12")
    la.add_argument("--note", default="", help="Brief observation before this action")
    la.add_argument("--stage", help="Stage tag (menu, play, combat, dialogue, result, or access for prerequisites)")
    la.add_argument("--each", action="store_true", help="Freeze and capture each command exactly, and make a sheet")
    la.add_argument("--stop-on-change", action="store_true", help="Interrupt on a sharp scene change or popup")
    la.add_argument("--stop-on-stall", action="store_true", help="Interrupt if movement leaves the entire screen still")
    la.add_argument("--burst", type=int, default=1, help="Capture N frames across the action into a motion strip")

    lp = live_subs.add_parser("probe", help="Systematically probe controls to discover actions or escape stalls")
    lp.add_argument("session", type=Path)
    lp.add_argument("--pad", type=int, choices=range(1, 5), default=1)
    lp.add_argument("--controls", nargs="+", help="Specific controls to probe (default: untried primary controls)")
    lp.add_argument("--stage", help="Stage tag for each probe, e.g. access for prerequisites")
    lp.add_argument("--hold", type=int, default=6)
    lp.add_argument("--rest", type=int, default=24)
    lp.add_argument("--move-hold", type=int, default=20)
    lp.add_argument("--move-rest", type=int, default=10)
    lp.add_argument("--all", dest="test_all", action="store_true", help="Test every listed control without stopping on first change")

    lst = live_subs.add_parser("status", help="Inspect live session status and coverage")
    lst.add_argument("session", type=Path)

    lstop = live_subs.add_parser("stop", help="Cleanly stop a live session, save FPS stats, and render report.html")
    lstop.add_argument("session", type=Path)

    lw = live_subs.add_parser(
        "watch", help="End an action early when a HUD box changes, such as health"
    )
    lw.add_argument("session", type=Path)
    lw.add_argument(
        "boxes",
        nargs="*",
        help="name=left,top,right,bottom[@changed fraction] in pixels at the session resolution",
    )
    lw.add_argument("--clear", action="store_true", help="Remove the current boxes first")

    lau = live_subs.add_parser("audio", help="Export a WAV of active game time between two frames")
    lau.add_argument("session", type=Path)
    lau.add_argument("--from", dest="start", type=int, required=True)
    lau.add_argument("--to", dest="end", type=int, required=True)
    lau.add_argument("--out", type=Path)

    lsp = live_subs.add_parser("strip", help="Lay film between two frames out on one PNG")
    lsp.add_argument("session", type=Path)
    lsp.add_argument("--from", dest="start", type=int, required=True)
    lsp.add_argument("--to", dest="end", type=int, required=True)
    lsp.add_argument("--count", type=int, default=9, help="Pictures, up to 24")
    lsp.add_argument("--out", type=Path)

    lsh = live_subs.add_parser("sheet", help="Build a numbered contact sheet PNG from a session")
    lsh.add_argument("session", type=Path)
    lsh.add_argument("--frames", type=int, nargs="+", help="Specific frame IDs to include")
    lsh.add_argument("--novel", action="store_true", help="Include only visually distinct screens (by dHash)")
    lsh.add_argument("--columns", type=int, default=3)
    lsh.add_argument("--out", type=Path)

    lcr = live_subs.add_parser("crop", help="Crop and upscale a screenshot region for close-up QA")
    lcr.add_argument("source", type=Path)
    lcr.add_argument(
        "box",
        type=int,
        nargs=4,
        metavar="COORD",
        help="Left, top, right, bottom in source pixels. Exact screenshots use the session "
        "resolution. Film samples use 540p.",
    )
    lcr.add_argument("--scale", type=int, default=2)
    lcr.add_argument("--out", type=Path)

    # Persistent multi-phase playtest campaigns (Specular / Ephyra style for games).
    camp_p = subs.add_parser("campaign", help="Manage persistent multi-phase playtest campaigns")
    camp_subs = camp_p.add_subparsers(dest="camp_cmd", required=True)

    ci = camp_subs.add_parser("init", help="Initialize a new campaign workspace for any Couchmix game")
    campaign_options(ci)
    from playtester import autopilot

    auto = camp_subs.add_parser("autopilot", help="Run or resume a bounded, unattended campaign")
    campaign_options(auto, unattended=True)
    autopilot.options(auto)

    cn = camp_subs.add_parser("note", help="Update campaign notebook (phase, discovered controls, explored areas, leads)")
    cn.add_argument("campaign", type=Path)
    cn.add_argument("--phase", choices=PHASES)
    cn.add_argument("--control", action="append", help="Discovered control mapping as 'ctrl=effect' (repeatable)")
    cn.add_argument("--explored", action="append", help="Explored flow, mode, or area (repeatable)")
    cn.add_argument("--lead", action="append", help="Add an open exploration or critique lead (repeatable)")
    cn.add_argument("--close-lead", nargs=2, metavar=("ID", "STATUS"), help="Mark a lead tested/wontfix/open")
    cn.add_argument("--lead-note", default="", help="Resolution note for --close-lead")
    cn.add_argument("--note", help="Freeform timestamped notebook observation")

    cc = camp_subs.add_parser("coverage", help="Aggregate coverage, unique screens, controls, FPS, and errors across sessions")
    cc.add_argument("campaign", type=Path)

    cf = camp_subs.add_parser("finding", help="Add, update, or list structured campaign findings")
    cf.add_argument("campaign", type=Path)
    cf_subs = cf.add_subparsers(dest="finding_cmd", required=True)

    cfa = cf_subs.add_parser("add", help="Report a problem. Use campaign moment for highlights.")
    cfa.add_argument("--title", required=True)
    cfa.add_argument("--category", required=True, choices=CATEGORIES)
    cfa.add_argument("--severity", required=True, choices=SEVERITIES)
    cfa.add_argument("--summary", required=True)
    cfa.add_argument("--status", default="confirmed", choices=STATUSES)
    cfa.add_argument("--impact", default="")
    cfa.add_argument("--fix", default="")
    cfa.add_argument("--verify", default="")
    cfa.add_argument("--session", default="")
    cfa.add_argument("--frames", type=int, nargs="+")
    cfa.add_argument("--evidence", nargs="+")
    cfa.add_argument("--repro", nargs="+")
    cfa.add_argument("--source", default="")
    cfa.add_argument("--claim", default="", choices=["", *CLAIMS], help="For balance findings")
    cfa.add_argument("--challenge", default="", help="For balance: the challenge it is about")
    cfa.add_argument("--approach", default="", help="For dominant tactics, match three completed tries")
    cfa.add_argument("--lines", nargs="+", help="Script lines it is about, such as T0012")

    cfu = cf_subs.add_parser("update", help="Update an existing finding (e.g. confirm or drop a hypothesis)")
    cfu.add_argument("finding_id")
    cfu.add_argument("--title")
    cfu.add_argument("--category", choices=CATEGORIES)
    cfu.add_argument("--severity", choices=SEVERITIES)
    cfu.add_argument("--status", choices=STATUSES)
    cfu.add_argument("--summary")
    cfu.add_argument("--impact")
    cfu.add_argument("--fix")
    cfu.add_argument("--verify")
    cfu.add_argument("--evidence", nargs="+")
    cfu.add_argument("--drop-evidence", nargs="+", help="Detach files that turned out not to show it")
    cfu.add_argument("--repro", nargs="+")
    cfu.add_argument("--source")
    cfu.add_argument("--claim", choices=["", *CLAIMS])
    cfu.add_argument("--challenge")
    cfu.add_argument("--approach")
    cfu.add_argument("--lines", nargs="+")
    cfu.add_argument("--session")
    cfu.add_argument("--frames", type=int, nargs="+")

    cfl = cf_subs.add_parser("list", help="List findings in a campaign")
    cfl.add_argument("--category", choices=CATEGORIES)
    cfl.add_argument("--severity", choices=SEVERITIES)
    cfl.add_argument("--status", choices=STATUSES)

    campaign_cli.add_parsers(camp_subs)

    cc = camp_subs.add_parser("calibrate", help="Summarize human responses to predicted moments")
    cc.add_argument("campaigns", type=Path, nargs="+", metavar="CAMPAIGN")

    cr = camp_subs.add_parser("report", help="Render summary.md and interactive offline index.html for a campaign")
    cr.add_argument("campaign", type=Path)

    p = subs.add_parser("mcp", help="Run the stdio MCP server for agentic playtesting")
    p.add_argument("--campaign", type=Path, help="Pin tools to this existing campaign")
    p.add_argument("--role", choices=("blind-player", "player", "reviewer"), help="Restrict tools by role")
    p.add_argument("--telemetry-log", type=Path, help="Append call results outside campaigns (PLAYTEST_TELEMETRY_LOG)")
    return root


def load(target, args):
    chosen = args.repo if getattr(args, "repo", None) else target
    return load_game(
        chosen,
        games_root=args.games_root,
        slug=getattr(args, "game", None),
        build_dir=getattr(args, "build_dir", None),
        brief=getattr(args, "brief", None),
        controls=getattr(args, "controls", None),
        boot=getattr(args, "boot", None),
        build=getattr(args, "build", False),
    )


def load_for_trace(trace, args):
    """Resolve the game to replay/sweep without requiring any profile file."""
    override = getattr(args, "target", None) or getattr(args, "repo", None)
    game_info = trace["game"]
    slug = getattr(args, "game", None) or game_info["slug"]
    if override:
        return load_game(
            override,
            games_root=args.games_root,
            slug=slug,
            build_dir=getattr(args, "build_dir", None),
            build=getattr(args, "build", False),
        )
    for key in ("archive", "repo", "app_root"):
        candidate = game_info.get(key)
        if candidate and Path(candidate).exists():
            return load_game(
                candidate,
                games_root=args.games_root,
                slug=slug,
                build_dir=getattr(args, "build_dir", None),
                build=getattr(args, "build", False),
            )
    return load_game(
        slug,
        games_root=args.games_root,
        slug=slug,
        build_dir=getattr(args, "build_dir", None),
        build=getattr(args, "build", False),
    )


def schedule(games, args):
    """Plan each trial with deterministic seed increments per repeat."""
    for i in range(args.repeat):
        for game in games:
            root = Path(f"trial-{i + 1:02}") if args.repeat > 1 else Path()
            yield game, args.mode, args.seed + i, root / game.slug


def remaining_trial(folder):
    """Find a completed attempt or a fresh folder under the exclusive batch lock."""
    candidate = folder
    attempt = 1
    while candidate.exists():
        if (candidate / "trace.json").is_file():
            trace = json.loads((candidate / "trace.json").read_text())
            if trace["state"] == "complete":
                load_trace(candidate)
                return candidate, True
            # A hard kill can bypass the recorder's finally block. The lock
            # establishes that the previous writer is gone. Leave any trace
            # referenced by an existing review intact, including its digest.
            if trace["state"] == "running" and not (candidate / "review.json").exists():
                trace["state"] = "interrupted"
                trace["error"] = "Previous process exited before finishing the recording."
                write_json(candidate / "trace.json", trace)
        attempt += 1
        candidate = folder.with_name(f"{folder.name}-attempt-{attempt:02}")
    return candidate, False


def run_batch(args):
    # Pin the effective clock mode so an environment change cannot silently
    # mix two timing policies in the same resumed batch.
    args.no_virtual_clock = not virtual_clock.enabled(args.no_virtual_clock)
    if args.games == ["all"]:
        discovered = discover_games(args.games_root)
        if not discovered:
            raise ValueError(f"No Couchmix games with couchmix.json found under {args.games_root}")
        targets = list(discovered)
    else:
        targets = args.games
    if args.repo and len(targets) != 1:
        raise ValueError("--repo only applies to a single game.")
    if not 1 <= args.repeat <= 100 or not 1 <= args.steps <= 1000 or not 4 <= args.sample <= 30:
        raise ValueError("Use 1–100 repetitions, 1–1000 decisions and 4–30 review frames")
    if args.mode == "guided" and not args.controls:
        raise ValueError("Guided mode requires --controls. Use --mode discover for zero-config play.")
    games = [load(target, args) for target in targets]
    if len({g.slug for g in games}) != len(games):
        raise ValueError("Choose distinct games.")
    directory = (args.out or destination()).resolve()
    if args.resume and (not args.out or not (directory / "batch.json").is_file()):
        raise ValueError("Use --resume with --out pointing to a recorded batch with batch.json")
    directory.mkdir(parents=True, exist_ok=args.resume)
    # A second writer must not turn an active trial into a duplicate attempt.
    with (directory / ".batch.lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"Batch is already active at {directory}") from exc
        plan = {
            "format": 1,
            "controller_protocol": PAD_PROTOCOL,
            "options": {
                k: v
                for k, v in vars(args).items()
                if k
                not in (
                    "resume",
                    "out",
                    "games_root",
                    "repo",
                    "games",
                    "command",
                    "build_dir",
                    "build",
                    "game",
                )
            },
            "games": [{"profile": g.serializable(), "source": source_id(g)} for g in games],
        }
        planfile = directory / "batch.json"
        if args.resume:
            if json.loads(planfile.read_text()) != json.loads(json.dumps(plan)):
                raise ValueError("Batch options or game build changed. Choose a fresh --out.")
        else:
            if PROFILES.is_dir():
                snapshot_rules(games, directory / "references")
            write_json(planfile, plan)
        snapshot = directory / "references"
        if snapshot.is_dir() and any(
            rule_id(g.slug, snapshot, g.device) != rule_id(g.slug, device=g.device) for g in games
        ):
            raise ValueError("The visual rules changed. Choose a fresh --out.")
        return play_batch(args, directory, games)


def play_batch(args, directory, games):
    failures = []
    print("Recording in", directory, flush=True)
    for game, mode, seed, relative in schedule(games, args):
        autonomous = mode in ("discover", "guided")
        review_after = autonomous if args.review is None else args.review
        folder, complete = remaining_trial(directory / relative)
        try:
            if not complete:
                player = Vision(args.model, args.endpoint, seed) if autonomous else None
                run(
                    game,
                    folder,
                    mode,
                    steps=args.steps,
                    seed=seed,
                    client=player,
                    no_audio=args.no_audio,
                    **{
                        k: v
                        for k in ("no_rumble", "cap_height", "performance_mode", "resolution")
                        if (v := getattr(args, k, None)) is not None and v is not False
                    },
                    no_virtual_clock=args.no_virtual_clock,
                )
            if review_after and not (folder / "review.json").is_file():
                print(f"{game.slug} · reviewing sampled screens", flush=True)
                review(folder, Vision(args.model, args.endpoint, seed), args.sample)
        except (RuntimeError, ValueError, KeyError, OSError) as exc:
            failures.append(game.slug)
            print(f"{game.slug} · {exc}", file=sys.stderr, flush=True)
        finally:
            if (folder / "trace.json").is_file():
                render(folder)
                print(folder / "report.html", flush=True)
    if any(directory.rglob("trace.json")):
        index(directory)
        print(directory / "index.html")
    return 1 if failures else 0


def main(argv=None):
    words = sys.argv[1:] if argv is None else list(argv)
    if words[:1] == ["campaign"]:
        words = ["campaign", *campaign_cli.normalize_order(words[1:])]
    args = parser().parse_args(words)
    if args.command == "doctor":
        from playtester import doctor

        return doctor.run(as_json=args.json)
    if args.command == "list":
        discovered = discover_games(args.games_root)
        if not discovered:
            print(f"No Couchmix games with couchmix.json found under {args.games_root}")
            return 1
        missing = False
        for slug in sorted(discovered):
            try:
                game = load(slug, args)
                print(f"{slug:20} {game.kind:8} {game.players}P  {game.entry}")
            except (ValueError, KeyError, OSError) as exc:
                missing = True
                print(f"{slug:20} unbuilt  {exc}")
        return int(missing)
    if args.command == "run":
        return run_batch(args)
    if args.command == "replay":
        trace = load_trace(args.trial)
        game = load_for_trace(trace, args)
        folder = (args.out or destination()).resolve()
        run(
            game,
            folder,
            "replay",
            replay=trace,
            no_audio=args.no_audio,
            **({"no_rumble": True} if args.no_rumble else {}),
            no_virtual_clock=args.no_virtual_clock,
        )
        render(folder)
        print(folder / "report.html")
    elif args.command == "sweep":
        trace = load_trace(args.trial)
        game = load_for_trace(trace, args)
        folder = (args.out or destination()).resolve()
        sweep(
            game,
            args.trial,
            folder,
            args.move,
            args.holds,
            commands=args.commands,
            no_audio=args.no_audio,
            **({"no_rumble": True} if args.no_rumble else {}),
            no_virtual_clock=args.no_virtual_clock,
        )
        print(folder / "index.html")
    elif args.command == "review":
        for folder in args.trials:
            review(
                folder,
                Vision(args.model, args.endpoint, args.seed),
                args.sample,
                replace=args.replace,
            )
            render(folder)
            print(folder.resolve() / "report.html", flush=True)
    elif args.command == "report":
        base = args.directory.resolve()
        if (base / "campaign.json").is_file():
            res = render_campaign(base)
            print(res["summary_md"])
            print(res["index_html"])
        elif (base / "comparison.json").is_file():
            pair_page(base)
            print(base / "comparison.html")
        elif (base / "trace.json").is_file():
            render(base, args.rules)
            print(base / "report.html")
        else:
            index(base, args.rules)
            print(base / "index.html")
    elif args.command == "anchor":
        teach(
            args.trial,
            args.check,
            args.frame,
            args.box,
            args.result,
            args.note,
            args.tolerance,
            base=args.rules,
            expected=args.expected or (),
        )
        render(args.trial, args.rules)
        print("Reference saved for", args.check)
    elif args.command == "compare":
        compare(args.a, args.b, args.out, Vision(args.model, args.endpoint, args.seed), args.sample)
        pair_page(args.out)
        print(args.out.resolve() / "comparison.html")
    elif args.command == "audit":
        report = evaluate(args.directory, args.rules)
        print(json.dumps({k: v for k, v in report.items() if k != "evidence"}, indent=2))
        print(args.directory.resolve() / "audit.json")
    elif args.command == "calibrate":
        folder = args.directory
        data = (
            vote_summary(folder)
            if (folder / "comparison.json").is_file()
            else check_summary(folder, args.rules)
        )
        print(json.dumps(data, indent=2, ensure_ascii=False))
    elif args.command == "live":
        return run_live_cmd(args)
    elif args.command == "campaign":
        return run_campaign_cmd(args)
    elif args.command == "mcp":
        from playtester.mcp_server import main as run_mcp_server

        run_mcp_server(args.campaign, args.role, args.telemetry_log)
    return 0


def _next_session_dir(campaign_dir: Path, name: str | None) -> Path:
    root = campaign_dir.resolve() / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    if name:
        return root / name
    i = 1
    while (root / f"session-{i:02}").exists():
        i += 1
    return root / f"session-{i:02}"


def run_live_cmd(args):
    cmd = args.live_cmd
    if cmd == "start":
        target = args.repo if getattr(args, "repo", None) else args.target
        build_now = args.build
        if args.out:
            out_dir = args.out
        elif args.campaign:
            out_dir = _next_session_dir(args.campaign, args.name)
        else:
            g = load(args.target, args)
            build_now = False
            out_dir = ROOT / "runs" / f"live-{g.slug}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        res = start_session(
            target,
            out_dir,
            games_root=args.games_root,
            slug=args.game,
            build_dir=args.build_dir,
            brief=args.brief,
            boot=args.boot,
            build=build_now,
            replay_from=args.replay_from,
            until=args.until,
            save_from=args.save_from,
            players=args.players,
            resolution=args.resolution,
            cap_height=args.cap_height,
            performance_mode=args.performance_mode,
            no_rumble=args.no_rumble,
            no_audio=args.no_audio,
            no_virtual_clock=args.no_virtual_clock,
            idle_timeout=args.idle_timeout,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd in ("console", "pad"):
        event = {
            k: v
            for k in ("seconds", "pause_clock", "pad", "with_suspend")
            if (v := getattr(args, k, None)) is not None
        }
        res = lifecycle_session(args.session, {"op": args.operation, **event})
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "act":
        res = act_session(
            args.session,
            args.commands,
            note=args.note,
            stage=args.stage,
            burst=args.burst,
            each=args.each,
            stop_on_change=args.stop_on_change,
            stop_on_stall=args.stop_on_stall,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "probe":
        res = probe_session(
            args.session,
            controls=args.controls,
            stage=args.stage,
            pad=args.pad,
            hold=args.hold,
            rest=args.rest,
            move_hold=args.move_hold,
            move_rest=args.move_rest,
            stop_on_change=not args.test_all,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "status":
        print(json.dumps(status_session(args.session), indent=2, ensure_ascii=False))
    elif cmd == "stop":
        print(json.dumps(stop_session(args.session), indent=2, ensure_ascii=False))
    elif cmd == "watch":
        res = watch_session(args.session, args.boxes, clear=args.clear)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "audio":
        res = audio.export(args.session, args.start, args.end, out_path=args.out)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "strip":
        res = strip_session(
            args.session, args.start, args.end, count=args.count, out_path=args.out
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "sheet":
        res = sheet_session(
            args.session,
            frames=args.frames,
            novel_only=args.novel,
            out_path=args.out,
            columns=args.columns,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "crop":
        res = crop_session(
            args.source,
            tuple(args.box),
            out_path=args.out,
            scale=args.scale,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def run_campaign_cmd(args):
    cmd = args.camp_cmd
    if cmd in campaign_cli.COMMANDS:
        print(json.dumps(campaign_cli.run(args), indent=2, ensure_ascii=False))
    elif cmd == "calibrate":
        from playtester.calibration import summarize

        print(json.dumps(summarize(args.campaigns), indent=2, ensure_ascii=False))
    elif cmd in ("init", "autopilot"):
        if args.repo and args.target is None:
            args.target = args.repo
        # A trailing positional game immediately after --levels is consumed by nargs="+".
        if args.target is None:
            if len(args.levels or []) < 2:
                raise ValueError(f"Specify a game with campaign {cmd} <game> [--levels ...]")
            args.target = args.levels.pop()
        levels = []
        for name in args.levels or []:
            if re.fullmatch(r"\d+(?:[-.]\d+)*(?:\s*,\s*\d+(?:[-.]\d+)*)+", name.strip()):
                levels.extend(part.strip() for part in name.split(","))
            else:
                levels.append(name)
        target = args.repo if getattr(args, "repo", None) else args.target
        build_now = args.build
        if args.out:
            out_dir = args.out
        else:
            g = load(args.target, args)
            build_now = False
            out_dir = (
                ROOT / "runs/campaigns" / f"{g.slug}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
        kwargs = {
            "goal": args.goal,
            "scope": args.scope,
            "players": args.players,
            "levels": levels or None,
            "rooms": args.rooms,
            "missions": args.missions,
            "focus": args.focus,
            "targets": args.targets,
            "count": args.count,
            "unit": args.unit,
            "games_root": args.games_root,
            "slug": args.game,
            "build_dir": args.build_dir,
            "build": build_now,
        }
        if cmd == "autopilot":
            from playtester import autopilot

            res = autopilot.run(args, target, out_dir, **kwargs)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res.get("dry_run") or res["done"] else 1
        res = init_campaign(target, out_dir, **kwargs)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "note":
        discovered = {}
        for item in args.control or ():
            if "=" not in item:
                raise ValueError(f"Use --control 'name=effect', got {item!r}")
            k, v = item.split("=", 1)
            discovered[k] = v
        close_lead = None
        if args.close_lead:
            close_lead = (args.close_lead[0], args.close_lead[1], args.lead_note)
        res = update_notebook(
            args.campaign,
            phase=args.phase,
            discovered_controls=discovered or None,
            explored=args.explored,
            add_leads=args.lead,
            close_lead=close_lead,
            note=args.note,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "coverage":
        print(json.dumps(compute_coverage(args.campaign), indent=2, ensure_ascii=False))
    elif cmd == "finding":
        fcmd = args.finding_cmd
        if fcmd == "add":
            res = add_finding(
                args.campaign,
                title=args.title,
                category=args.category,
                severity=args.severity,
                summary=args.summary,
                status=args.status,
                player_impact=args.impact,
                recommendation=args.fix,
                verification=args.verify,
                session=args.session,
                frames=args.frames,
                evidence_files=args.evidence,
                repro_inputs=args.repro,
                source_ref=args.source,
                claim=args.claim,
                approach=args.approach,
                challenge=args.challenge,
                lines=args.lines,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif fcmd == "update":
            res = update_finding(
                args.campaign,
                args.finding_id,
                title=args.title,
                category=args.category,
                severity=args.severity,
                status=args.status,
                summary=args.summary,
                player_impact=args.impact,
                recommendation=args.fix,
                verification=args.verify,
                evidence_files=args.evidence,
                repro_inputs=args.repro,
                source_ref=args.source,
                claim=args.claim,
                approach=args.approach,
                challenge=args.challenge,
                lines=args.lines,
                session=args.session,
                frames=args.frames,
                drop_evidence=args.drop_evidence,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif fcmd == "list":
            res = list_findings(
                args.campaign,
                category=args.category,
                severity=args.severity,
                status=args.status,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
    elif cmd == "report":
        res = render_campaign(args.campaign)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def terminate(signum, _frame):
    # Both interruptions clean up the private game, compositor and proxy. Preserve
    # which signal arrived in the trace so a stopped worker is distinguishable.
    raise KeyboardInterrupt(f"Received {signal.Signals(signum).name}")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, KeyError, RuntimeError, OSError, EOFError) as exc:
        sys.exit(str(exc))
