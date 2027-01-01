"""Command line for the parts of a campaign that keep the player playing and the report honest."""

from __future__ import annotations

import json
from pathlib import Path

from . import (
    attempts,
    briefing,
    craft,
    goals,
    impressions,
    moments,
    reproduce,
    resume,
    scope,
    snapshots,
    state,
    story,
    stress,
    verdicts,
    watcher,
)

COMMANDS = {
    "snapshot", "branch", "reproduce", "impression", "stress", "watch", "reel", "difficulty",
    "next", "resume", "expand", "checkpoint", "route", "gate", "end-early", "goal", "attempt", "look", "story", "review", "moment",
}  # fmt: skip
AT = "Where it shows, as session:frame (repeatable)"
RESOLUTION_CHOICES = ("540p", "1080p")
WATCH_ACTIONS = ("canary", "prepare", "list", "submit", "resolve")


def normalize_order(words):
    """Accept the standalone canary and older calls. Campaign-first order wins ties."""
    if len(words) >= 3:
        command, first, second = words[:3]
        actions = {
            "impression": ("expect", "observe", "list"),
            "stress": ("add", "list", "absent", "remove"),
            "watch": WATCH_ACTIONS if first == "canary" else (),
        }.get(command, ())
        if first in actions and second not in actions and not str(second).startswith("-"):
            return [command, second, first, *words[3:]]
    return words


def _pairs(items, *, kinds=False) -> dict[str, str]:
    out = {}
    for item in items or ():
        name, sep, value = item.partition("=")
        if not sep or not name.strip() or not value.strip():
            raise ValueError(f"Use name=value, got {item!r}")
        out[name.strip().casefold() if kinds else name.strip()] = value.strip()
    return out


def runtime_options(parser):
    parser.add_argument(
        "--no-rumble", action="store_true", help="Disable virtual controller force feedback"
    )
    parser.add_argument("--no-audio", action="store_true", help="Disable capture and use dummy audio")
    parser.add_argument(
        "--no-virtual-clock", action="store_true", help="Leave engine clocks running during pauses"
    )


def performance_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--performance-mode",
        action="store_true",
        help="Use the console's 720p game cap on 1080p output",
    )
    group.add_argument(
        "--cap-height",
        type=int,
        help="Limit game rendering below the output height (defaults to 1080p output)",
    )


def add_parsers(subs):
    p = subs.add_parser("next", help="Where the campaign stands and what to do next")
    p.add_argument("campaign", type=Path)

    p = subs.add_parser("resume", help="Reattach to the running game or start from a campaign save")
    runtime_options(p)
    performance_options(p)
    p.add_argument("campaign", type=Path)
    choice = p.add_mutually_exclusive_group()
    p.add_argument("--players", help="1–4 or a roster. Use --save-from or --fresh to change players")
    p.add_argument(
        "--resolution",
        choices=RESOLUTION_CHOICES,
        help="Launch at this resolution or attach to a matching session. New sessions default to 540p.",
    )
    choice.add_argument("--save-from", help="Name of a stopped session in this campaign")
    choice.add_argument("--fresh", action="store_true", help="Start a separate fresh run")

    p = subs.add_parser("snapshot", help="List named saves or stop a session and bookmark its save")
    p.add_argument("campaign", type=Path)
    p.add_argument("name", nargs="?", help="New snapshot name. Omit to list named saves.")
    p.add_argument("--session", help="Session name to stop and capture")
    p.add_argument("--note", help="What was saved and where to continue")

    p = subs.add_parser("branch", help="Start isolated live sessions from a named snapshot")
    runtime_options(p)
    performance_options(p)
    p.add_argument(
        "--corrupt-save",
        choices=snapshots.CORRUPT_MODES,
        help="Damage only the private save copy used by the new branch",
    )
    p.add_argument("campaign", type=Path)
    p.add_argument("name", help="Snapshot name")
    p.add_argument("--count", type=int, default=1, help="Number of parallel sessions")
    p.add_argument("--players", help="Override the snapshot roster with 1–4 or e.g. p2,guest")
    p.add_argument(
        "--resolution",
        choices=RESOLUTION_CHOICES,
        help="Select 540p or 1080p and clear the saved render cap unless a new cap is specified.",
    )

    p = subs.add_parser("reproduce", help="Replay a finding or range from its original save")
    runtime_options(p)
    p.add_argument("campaign", type=Path)
    p.add_argument("finding", nargs="?", help="Finding ID with cited session frames")
    p.add_argument("--session", help="Recorded session name for a range")
    p.add_argument(
        "--from", dest="start", type=int, help="Frame before the check. Earlier inputs still run."
    )
    p.add_argument("--to", dest="end", type=int, help="Outcome frame")
    p.add_argument(
        "--snapshot", help="Override the recording's starting save with this named snapshot"
    )
    p.add_argument("--target", help="Updated game repository or cart with the same slug")
    p.add_argument("--dir", dest="build_dir", type=Path, help="Unpacked build directory")
    p.add_argument(
        "--box",
        type=int,
        nargs=4,
        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
        help="Compare this part of the outcome in pixels at the recorded session resolution.",
    )

    p = subs.add_parser("checkpoint", help="Prefer this save and its descendants over detours")
    p.add_argument("campaign", type=Path)
    p.add_argument("session")
    p.add_argument("--note", required=True, help="Where progress stands and how to continue")

    p = subs.add_parser("expand", help="Keep existing play and extend the scope to the whole game")
    p.add_argument("campaign", type=Path)

    p = subs.add_parser("route", help="Map discoveries, check coverage or defer a target for retry")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    a = acts.add_parser("add", help="Add discoveries inside the campaign scope")
    a.add_argument("kind", choices=scope.KINDS)
    a.add_argument("names", nargs="+")
    a.add_argument("--after", help="Prerequisite route goal ID")
    a.add_argument("--within", help="Requested goal containing this discovery (e.g. G02)")
    a = acts.add_parser("defer", help="Try another target first, then retry this one")
    a.add_argument("goal")
    a.add_argument("--note", required=True)
    a = acts.add_parser("audit", help="Submit the complete inventory for independent review")
    a.add_argument("--at", action="append", required=True, help=AT)
    a.add_argument("--reason", required=True, help="How the inventory was checked for missing content")
    a.add_argument("--absent", action="append", help="kind=why for each absent kind (repeatable)")

    p = subs.add_parser("impression", help="Predict before acting and record the outcome later")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    a = acts.add_parser("expect", help="Record a prediction at the current live screen")
    a.add_argument("--at", required=True, metavar="SESSION:FRAME")
    a.add_argument("--subject", required=True, help="What you see on the screen")
    a.add_argument("--expect", required=True, help="What you think will happen")
    a.add_argument("--fresh-eyes", help="Label for a new observer without source or campaign notes")
    a = acts.add_parser("observe", help="Resolve a prediction using a later live move")
    a.add_argument("impression", help="Prediction ID, e.g. I01")
    a.add_argument("--at", required=True, metavar="SESSION:FRAME")
    a.add_argument("--saw", required=True, help="What actually happened")
    a.add_argument("--clarity", choices=impressions.CLARITIES, required=True)
    a.add_argument("--note", default="")
    a = acts.add_parser("list", help="Show predictions and outcomes")

    p = subs.add_parser("gate", help="List what still stops the campaign from being done")
    p.add_argument("campaign", type=Path)

    p = subs.add_parser("end-early", help="Stop without finishing. The report leads with the reason")
    p.add_argument("campaign", type=Path)
    p.add_argument("--reason", required=True)

    p = subs.add_parser("goal", help="Add, close or list goals")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("list")
    a = acts.add_parser("add", help="Add a goal specific to this game")
    a.add_argument("text")
    a = acts.add_parser("close", help="Mark a goal reached, not-applicable or blocked")
    a.add_argument("goal")
    a.add_argument("status", choices=goals.CLOSED)
    a.add_argument("--at", action="append", help=AT)
    a.add_argument("--reason", default="")
    a.add_argument("--finding", help="Defect preventing a route, requested target or multiplayer check, e.g. F01")
    a.add_argument("--challenge", default="", help="Challenge name for losses or counted units without an attempt")
    a = acts.add_parser("reopen")
    a.add_argument("goal")

    p = subs.add_parser("stress", help="Test mechanics, shortcuts and progression")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    a = acts.add_parser("add", help="Record a completed probe with what changed")
    a.add_argument("axis", choices=stress.AXES)
    a.add_argument("--what", required=True, help="What you tried")
    a.add_argument("--result", required=True, help="Observed outcome or comparison")
    a.add_argument("--attempt", action="append", help="Attempt ID, twice for a comparison")
    a.add_argument("--session", action="append", help="Instead of attempts, give one session per span")
    a.add_argument("--from", dest="starts", action="append", type=int, help="Frame before each span")
    a.add_argument("--to", dest="ends", action="append", type=int, help="Exact live end of each span")
    a.add_argument("--setup", action="append", help="For progression, name each setup in evidence order")
    a = acts.add_parser("absent", help="Explain why this game lacks a dimension")
    a.add_argument("axis", choices=stress.AXES)
    a.add_argument("--reason", required=True)
    a = acts.add_parser("list", help="Recorded probes and missing axes")
    a = acts.add_parser("remove", help="Take back a probe or absence")
    a.add_argument("probe")
    a.add_argument("--reason", required=True)

    p = subs.add_parser("attempt", help="Record tries at a challenge")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("list", help="Results per challenge and per variant")
    a = acts.add_parser("add")
    a.add_argument("challenge", help="Its name on screen, such as '1-1 Forest Crossing'")
    a.add_argument("--outcome", required=True, choices=attempts.OUTCOMES)
    a.add_argument("--session", required=True)
    a.add_argument("--from", dest="start", type=int, required=True, help="Frame before the first move")
    a.add_argument("--to", dest="end", type=int, required=True, help="Frame that shows how it ended")
    a.add_argument("--approach", required=True, help="How it was played, in a few words")
    a.add_argument("--variant", action="append", help="Such as character=Scout (repeatable)")
    a.add_argument("--cause", default="", help="For a loss: what caused it")
    a.add_argument("--hits", type=int, help="Hits taken, if you counted them")
    a.add_argument("--score", type=float, help="Score, distance or place, if the game gives one")
    a.add_argument(
        "--from-start",
        action="store_true",
        help="Attest that the entire challenge was played after the snapshot or replay",
    )
    a = acts.add_parser("remove", help="Take back a wrongly recorded attempt")
    a.add_argument("attempt")
    a.add_argument("--reason", required=True)

    p = subs.add_parser("look", help="Record what a close look at one part of the game showed")
    p.add_argument("campaign", type=Path)
    p.add_argument("surface", choices=list(craft.SURFACES))
    p.add_argument("--note", required=True, help="What you saw or heard, or why you could not assess it")
    p.add_argument("--at", action="append", help=AT)
    p.add_argument("--image", action="append", help="Strip, sheet or crop you judged from (repeatable)")
    p.add_argument("--clip", action="append", help="WAV or MP4 in this campaign you listened to (repeatable)")
    p.add_argument(
        "--unassessed-listener", action="store_true",
        help="Audio was captured but nobody could listen. Explain in --note.",
    )
    p.add_argument("--absent", action="store_true", help="This game doesn't have it")

    p = subs.add_parser("story", help="Read the game's text in order")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("extract", help="Number the player-facing text into script.md")
    acts.add_parser("status")
    a = acts.add_parser("read", help="Next unread lines")
    a.add_argument("--note", default="", help="What the previous batch showed")
    a.add_argument("--path", help="Only files starting with this path")
    a.add_argument("--repeat", action="store_true", help="Show the current batch again after a handoff")
    a = acts.add_parser("saw", help="Mark a line as seen on screen")
    a.add_argument("line")
    a.add_argument("--session", required=True)
    a.add_argument("--frame", type=int, required=True)
    a = acts.add_parser("stop", help="Leave the rest unread")
    batch = a.add_mutually_exclusive_group()
    batch.add_argument("--note", help="Acknowledge the final batch before stopping")
    batch.add_argument("--exclude-pending", action="store_true", help="Leave an unrelated batch unread")
    a.add_argument("--reason", required=True)

    p = subs.add_parser(
        "watch",
        help="Prepare a blind film watch and follow up on independent observations",
        usage="%(prog)s CAMPAIGN {prepare,list,submit,resolve} ...\n       %(prog)s canary OUT_DIR",
    )
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True, prog=f"{p.prog} CAMPAIGN")
    acts.add_parser("canary", prog=f"{p.prog} canary OUT_DIR", help="Generate a calibration clip")
    a = acts.add_parser("prepare", help="Export anonymous clips and a packet outside the campaign")
    a.add_argument("--session", action="extend", nargs="+", help="Session names (repeatable)")
    a.add_argument("--chunk-seconds", type=float, default=90, help="Seconds per clip (default 90)")
    a.add_argument("--overlap", type=float, default=5, help="Overlap in seconds (default 5)")
    a.add_argument("--out-dir", type=Path, help="Isolated output directory outside the campaign")
    acts.add_parser("list", help="Show passes, observations and resolutions")
    a = acts.add_parser("submit", help="Import a watcher's observations in one batch")
    a.add_argument("pass_id", help="Watch pass ID, e.g. W01")
    a.add_argument("--watcher", required=True, help="Independent model or agent name")
    a.add_argument("--relation", required=True, choices=watcher.RELATIONS)
    a.add_argument("--file", type=Path, required=True, help="JSON array of clip observations")
    a = acts.add_parser("resolve", help="Record what you verified about an observation")
    a.add_argument("observation", help="Observation ID, e.g. WO01")
    a.add_argument("--status", required=True, choices=watcher.RESOLUTIONS)
    target = a.add_mutually_exclusive_group(required=True)
    target.add_argument("--finding", help="Filed finding ID")
    target.add_argument("--moment", help="Clipped moment ID")
    target.add_argument("--of", help="Existing finding or moment ID for a duplicate")
    target.add_argument("--reason", help="Why the observation was dismissed")

    p = subs.add_parser("reel", help="Serve a voting reel or export a highlight movie")
    p.add_argument("campaign", type=Path)
    p.add_argument("--port", type=int, default=0, help="Local port (default chooses a free port)")
    p.add_argument("--host", default="127.0.0.1", help="Specific local IPv4 address")
    p.add_argument("--lan", action="store_true", help="Permit a non-loopback --host on a trusted LAN")
    p.add_argument("--by", default="", help="Set a single viewer's name")
    p.add_argument("--export-mp4", type=Path, help="Write a stitched movie and exit without serving")

    p = subs.add_parser("difficulty", help="Measure open-loop timing margin on a recorded win")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("list")
    a = acts.add_parser("remove")
    a.add_argument("study")
    a.add_argument("--reason", required=True)
    a = acts.add_parser("run", help="Replay the same inputs with timing offsets in ticks")
    src = a.add_mutually_exclusive_group(required=True)
    src.add_argument("--attempt", help="Winning attempt ID")
    src.add_argument("--session", help="Finished session containing the win")
    a.add_argument("--from", dest="start", type=int, help="Frame before the first input")
    a.add_argument("--to", dest="end", type=int, help="Frame showing success")
    a.add_argument("--success-box", type=int, nargs=4, required=True, metavar=("L", "T", "R", "B"))
    a.add_argument("--loss-box", dest="loss_boxes", action="append", metavar="NAME=L,T,R,B[:darker]")
    a.add_argument("--ladder", type=int, nargs="+", default=[2, 4, 6], help="Jitter sizes in ticks")
    a.add_argument("--trials", type=int, default=10, help="Replays per jitter size")
    a.add_argument("--baseline", type=int, default=10, help="Exact replays (at least 5)")
    a.add_argument("--grace-seconds", type=float, default=3.0)
    a.add_argument("--window", type=int, nargs=2, metavar=("F_START", "F_END"),
                   help="Perturb only inputs after F_START through F_END")
    a.add_argument("--mode", choices=("both", "press", "release"), default="both")
    a.add_argument("--max-prefix-seconds", type=float, default=30)
    a.add_argument("--allow-long-prefix", action="store_true")
    a.add_argument("--workers", type=int, default=1)
    a.add_argument("--seed", type=int, default=42)
    a.add_argument("--keep-runs", action="store_true", help="Retain replay traces and film")

    p = subs.add_parser("review", help="Have a second agent check the claims")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("packet", help="Write what the reviewer needs")
    acts.add_parser("list", help="Read verdicts and items still awaiting review")
    a = acts.add_parser("submit", help="Record one verdict")
    a.add_argument("item", help="A finding or goal, such as F01 or G03")
    a.add_argument("--reviewer", required=True)
    a.add_argument("--relation", required=True, choices=verdicts.RELATIONS)
    a.add_argument("--verdict", required=True, choices=verdicts.VERDICTS)
    a.add_argument("--severity", choices=list(verdicts.SEVERITY_GUIDE))
    a.add_argument("--checked", required=True)
    a.add_argument("--reason", required=True)

    p = subs.add_parser("moment", help="Pick film for a person to judge")
    p.add_argument("campaign", type=Path)
    acts = p.add_subparsers(dest="action", required=True)
    acts.add_parser("list")
    a = acts.add_parser("add", help="Cut a clip")
    a.add_argument("title")
    a.add_argument("--guess", required=True, choices=moments.GUESSES)
    a.add_argument("--session", required=True)
    a.add_argument("--from", dest="start", type=int, required=True)
    a.add_argument("--to", dest="end", type=int, required=True)
    a.add_argument("--why", required=True)
    a.add_argument("--question", required=True)
    a = acts.add_parser("answer", help="Store a person's answer")
    a.add_argument("moment")
    a.add_argument("verdict", choices=moments.ANSWERS)
    a.add_argument("--by", required=True)
    a.add_argument("--comment", default="")
    a = acts.add_parser("import", help="Read an answers file saved from the report")
    a.add_argument("file", type=Path)


def snapshot(camp, name=None, session=None, note=None):
    if name is None and session is None and note is None:
        state.need_current(camp)
        return {"ok": True, "snapshots": snapshots.list_snapshots(camp)}
    if not name or not session or not note:
        raise ValueError("Give a snapshot name, --session and --note, or omit all three to list")
    return snapshots.capture(camp, name, session, note)


def run(args) -> dict:
    camp, command = args.campaign.resolve(), args.camp_cmd
    action = getattr(args, "action", None)
    if command == "difficulty":
        from . import difficulty

        if action == "list":
            return difficulty.listing(camp)
        if action == "remove":
            return difficulty.remove(camp, args.study, args.reason)
        return difficulty.run(
            camp, attempt=args.attempt, session=args.session, start=args.start, end=args.end,
            success_box=args.success_box, loss_boxes=args.loss_boxes, ladder=args.ladder,
            trials=args.trials, baseline=args.baseline, grace_seconds=args.grace_seconds,
            window=args.window, mode=args.mode, max_prefix_seconds=args.max_prefix_seconds,
            allow_long_prefix=args.allow_long_prefix, workers=args.workers, seed=args.seed,
            keep_runs=args.keep_runs,
        )
    if command == "reel":
        if args.export_mp4 is not None:
            from . import reel_export

            return reel_export.export(camp, args.export_mp4)
        from . import reel

        return reel.serve(camp, host=args.host, port=args.port, lan=args.lan, by=args.by)
    if command == "next":
        return briefing.next_step(camp)
    if command == "resume":
        return resume.resume(
            camp,
            save_from=args.save_from,
            fresh=args.fresh,
            players=args.players,
            resolution=args.resolution,
            cap_height=args.cap_height,
            performance_mode=args.performance_mode,
            no_rumble=args.no_rumble,
            no_audio=args.no_audio,
            no_virtual_clock=args.no_virtual_clock,
        )
    if command == "snapshot":
        return snapshot(camp, args.name, args.session, args.note)
    if command == "branch":
        return snapshots.branch(
            camp,
            args.name,
            count=args.count,
            players=args.players,
            resolution=args.resolution,
            cap_height=args.cap_height,
            performance_mode=args.performance_mode,
            no_rumble=args.no_rumble,
            corrupt_save=args.corrupt_save,
            no_audio=args.no_audio,
            no_virtual_clock=args.no_virtual_clock,
        )
    if command == "reproduce":
        return reproduce.reproduce(
            camp,
            args.finding,
            session=args.session,
            start=args.start,
            end=args.end,
            snapshot=args.snapshot,
            target=args.target,
            build_dir=args.build_dir,
            box=args.box,
            no_rumble=args.no_rumble,
            no_audio=args.no_audio,
            no_virtual_clock=args.no_virtual_clock,
        )
    if command == "checkpoint":
        return resume.checkpoint(camp, args.session, args.note)
    if command == "expand":
        return scope.expand(camp)
    if command == "stress":
        if action == "list":
            return stress.listing(camp)
        if action == "absent":
            return stress.absent(camp, args.axis, args.reason)
        if action == "remove":
            return stress.remove(camp, args.probe, args.reason)
        return stress.add(
            camp, args.axis, what=args.what, result=args.result,
            attempts=args.attempt or (), sessions=args.session or (),
            starts=args.starts or (), ends=args.ends or (), setups=args.setup or (),
        )
    if command == "impression":
        if action == "expect":
            return impressions.expect(
                camp, at=args.at, subject=args.subject, expect=args.expect, fresh_eyes=args.fresh_eyes
            )
        if action == "observe":
            return impressions.observe(
                camp, args.impression, at=args.at, saw=args.saw, clarity=args.clarity, note=args.note
            )
        return impressions.listing(camp)
    if command == "route":
        if action == "add":
            return scope.add(camp, args.kind, args.names, after=args.after, within=args.within)
        if action == "defer":
            return scope.defer(camp, args.goal, args.note)
        return scope.audit(camp, at=args.at, reason=args.reason, absent=_pairs(args.absent, kinds=True))
    if command == "gate":
        return briefing.gate(camp)
    if command == "end-early":
        return briefing.end_early(camp, args.reason)
    if command == "goal":
        if action == "add":
            return goals.add(camp, args.text)
        if action == "close":
            return goals.close(
                camp, args.goal, args.status, at=args.at, reason=args.reason, challenge=args.challenge, finding=args.finding
            )
        if action == "reopen":
            return goals.close(camp, args.goal, "open")
        return {"ok": True, "goals": state.active_goals(camp)}
    if command == "attempt":
        if action == "add":
            return attempts.add(
                camp,
                args.challenge,
                args.outcome,
                args.session,
                args.start,
                args.end,
                approach=args.approach,
                variant=_pairs(args.variant),
                cause=args.cause,
                hits=args.hits,
                score=args.score,
                from_start=args.from_start,
            )
        if action == "remove":
            return attempts.remove(camp, args.attempt, args.reason)
        return {
            "ok": True,
            "attempts": state.load(camp, "attempts", []),
            "assessment": attempts.assess(camp),
        }
    if command == "look":
        return craft.look(
            camp, args.surface, args.note, at=args.at, images=args.image, absent=args.absent,
            clips=args.clip, unassessed_listener=args.unassessed_listener,
        )
    if command == "story":
        if action == "extract":
            return story.extract(camp)
        if action == "read":
            return story.read(camp, note=args.note, path=args.path, repeat=args.repeat)
        if action == "saw":
            return story.saw(camp, args.line, args.session, args.frame)
        if action == "stop":
            return story.stop(camp, args.reason, note=args.note, exclude_pending=args.exclude_pending)
        return {"ok": True, **story.status(camp)}
    if command == "watch":
        if action == "canary":
            return watcher.canary(camp)
        if action == "prepare":
            return watcher.prepare(
                camp,
                sessions=args.session,
                chunk_seconds=args.chunk_seconds,
                overlap=args.overlap,
                out_dir=args.out_dir,
            )
        if action == "list":
            return watcher.listing(camp)
        if action == "submit":
            observations = json.loads(args.file.read_text(encoding="utf-8"))
            return watcher.submit(
                camp,
                args.pass_id,
                watcher=args.watcher,
                relation=args.relation,
                observations=observations,
            )
        return watcher.resolve(
            camp,
            args.observation,
            status=args.status,
            finding=args.finding,
            moment=args.moment,
            of=args.of,
            reason=args.reason,
        )
    if command == "review":
        if action == "list":
            state.need_current(camp)
            return {"ok": True, "reviews": state.load(camp, "reviews", []),
                    "pending": [r["id"] for r in verdicts.waiting(camp)]}
        if action == "packet":
            return verdicts.packet(camp)
        return verdicts.submit(
            camp,
            args.item,
            args.verdict,
            reviewer=args.reviewer,
            relation=args.relation,
            checked=args.checked,
            reason=args.reason,
            severity=args.severity,
        )
    if action == "add":
        return moments.add(
            camp,
            args.title,
            args.guess,
            args.session,
            args.start,
            args.end,
            why=args.why,
            question=args.question,
        )
    if action == "answer":
        return moments.answer(camp, args.moment, args.verdict, by=args.by, comment=args.comment)
    if action == "import":
        return moments.load_answers(camp, args.file)
    return {"ok": True, "moments": state.load(camp, "moments", [])}
