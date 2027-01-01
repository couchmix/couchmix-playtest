"""Replay a session from its initial save, outside the campaign's scored play."""

from __future__ import annotations

from contextlib import suppress
from itertools import count
from pathlib import Path

from PIL import Image

from . import live, roster, snapshots, state, virtual_clock
from .batching import sample_label
from .film import FILM_FPS, changed_fraction
from .game import FPS, Step, archive_path, parse_resolution
from .review import load_trace
from .session import write_json
from .visuals import SAME_SCREEN_HAMMING, dhash, hamming, make_contact_sheet


def _source(directory, finding, session, start, end):
    if finding:
        if session is not None or start is not None or end is not None:
            raise ValueError("Choose a finding or a session range")
        entry = state.pick(state.load(directory, "findings", []), finding, "finding")
        session = entry.get("session")
        cited = sorted(set(entry.get("frames", [])))
        if not session or not cited:
            raise ValueError(
                "This finding has no recorded play. Provide --session, --from and --to"
            )
        start, end = max(0, cited[0] - 1), cited[-1]
    else:
        cited = [end]
    if not session or type(start) is not int or type(end) is not int:
        raise ValueError("Give a finding ID or --session NAME --from BEFORE --to OUTCOME")
    folder = state.session_dir(directory, session)
    trace = load_trace(folder)
    campaign = state.load(directory, "campaign", {})
    if trace.get("mode") != "live" or trace["game"]["slug"] != campaign["game"]["slug"]:
        raise ValueError("Choose a live session of this campaign's game")
    frames = trace["frames"]
    if not 0 <= start < end < len(frames) or min(cited) < 0:
        raise ValueError(f"Use 0 <= from < to <= {len(frames) - 1}")
    return folder, trace, start, end, cited


def _groups(frames, end):
    """Retain continuous batches and the shared screen watch across --each moves."""
    first = 1
    while first <= end:
        config = frames[first].get("watch_config", {})
        last = first
        while last < end and (
            frames[last].get("sample")
            or (
                config.get("each")
                and frames[last + 1].get("watch_config", {}).get("first") == first
            )
        ):
            last += 1
        yield frames[first : last + 1], config
        first = last + 1


def _spec(watch):
    box = ",".join(map(str, watch["box"]))
    spec = f"{watch['name']}={box}@{watch['threshold']}"
    return spec + (f":{watch['only']}" if watch.get("only") else "")


def _events(rows):
    return [{"frame": row["id"], **event} for row in rows if (event := row.get("watch_event"))]


def _names(event):
    return {event["name"], *event.get("also", [])} if event else set()


def _early_watch(row, result):
    """The same watch may stop the same input up to one film sample earlier."""
    expected, observed = row.get("watch_event"), result.get("watch_event")
    if not expected or _names(expected) != _names(observed):
        return False
    old, new = Step.parse(row["input"]), Step.parse(result["input"])
    tolerance = FPS // FILM_FPS
    # A shortened command must be a prefix, including the release if it began.
    if (
        old.pads != new.pads
        or new.frames > old.frames
        or (new.rest and new.frames != old.frames)
        or not 0 < old.ticks - new.ticks <= tolerance
    ):
        return False
    if "tick" in expected and "tick" in observed:
        # Earlier watches can have shifted the replay clock. Compare elapsed
        # ticks within this command when both clocks are recorded.
        offset = 0
        if "ticks" in result and "ticks" in row:
            offset = (result["ticks"] - new.ticks) - (row["ticks"] - old.ticks)
        return abs(observed["tick"] - expected["tick"] - offset) <= tolerance
    return True


def _play(run, trace, end):
    active = (None, [])
    for group, config in _groups(trace["frames"], end):
        if event := group[0].get("lifecycle"):
            result = live.lifecycle_session(run, event)
            if result["frame_id"] != group[0]["id"] or len(group) != 1:
                return "Console event did not align with the recording"
            continue
        specs = [_spec(w) for w in config.get("watches", [])]
        setting = (config.get("revision") if specs else None, specs)
        if setting != active:
            live.watch_session(run, specs, clear=True)
            active = setting
        result = live.act_session(
            run,
            [row["input"] for row in group],
            stage=group[0].get("stage_before"),
            each=config.get("each", False),
            stop_on_change=config.get("stop_on_change", False),
            stop_on_stall=config.get("stop_on_stall", False),
        )
        last = group[-1]
        if (
            result.get("dropped_commands")
            or result["frame_id"] != last["id"]
            or (result["input"] != last["input"] and not _early_watch(last, result))
        ):
            return f"Watch interrupted the recorded input at frame {result['frame_id']}"
    return None


def _validate_box(folder, trace, cited, box):
    width, height = parse_resolution((trace.get("runtime") or {}).get("resolution"))
    if box is None:
        return
    if (
        not isinstance(box, (list, tuple))
        or len(box) != 4
        or any(type(n) is not int for n in box)
        or not 0 <= box[0] < box[2] <= width
        or not 0 <= box[1] < box[3] <= height
    ):
        raise ValueError(f"Give a screen box as left top right bottom inside {width}x{height}")
    # Pillow pads crops outside the actual image with black, which could make
    # two bad crops appear identical. Film samples are never compared pixelwise.
    for n in cited:
        frame = trace["frames"][n]
        if not frame.get("sample"):
            with Image.open(folder / frame["file"]) as screen:
                if screen.size != (width, height):
                    raise ValueError(
                        f"Frame {n} is {screen.width}x{screen.height}, "
                        f"but the session recorded {width}x{height}"
                    )


def _screen(before, after, box=None):
    with Image.open(before) as a, Image.open(after) as b:
        left, right = a.convert("RGB"), b.convert("RGB")
    if left.size != right.size:
        return {"match": None, "reason": "Screen sizes differ"}
    if box:
        left, right = left.crop(box), right.crop(box)
    distance = hamming(dhash(left), dhash(right))
    # The layout hash alone cannot distinguish solid colors or a palette swap.
    changed = changed_fraction(left, right)
    return {
        "match": distance <= SAME_SCREEN_HAMMING and changed <= 0.08,
        "hamming": distance,
        "changed_fraction": round(changed, 5),
    }


def _pictures(folder, run, trace, replay, start, cited, box):
    frames, actual = trace["frames"], replay.get("frames", [])
    checkpoint = start
    while checkpoint and frames[checkpoint].get("sample"):
        checkpoint -= 1
    results, tiles = [], []
    for n in dict.fromkeys([checkpoint, *cited]):
        before = folder / frames[n]["file"]
        check = {"frame": n, "reference": str(before), "match": None}
        if n < len(actual):
            after = run / actual[n]["file"]
            check["replay"] = str(after)
            if label := sample_label(frames[n]) or sample_label(actual[n]):
                check["reason"] = f"Approximate timing ({label})"
            else:
                check.update(_screen(before, after, box if n in cited else None))
            if n in (checkpoint, cited[0], cited[-1]):
                tiles.extend([(f"Original #{n}", before), (f"Replay #{n}", after)])
        else:
            check["reason"] = "Replay did not reach the frame"
        results.append(check)
    if tiles:
        make_contact_sheet(tiles, run.parent / "comparison.png", columns=2, tile_width=640)
    return results[0], [row for row in results if row["frame"] in cited]


def _signal(expected, observed, *, known=True):
    if not known:
        status = "inconclusive"
    elif not expected:
        status = "new" if observed else "not observed"
    else:
        status = "matched" if expected == observed else "different"
    return {"status": status, "expected": expected, "observed": observed}


def _watch_names(events):
    return [(event["frame"], name) for event in events for name in sorted(_names(event))]


def _diagnose(folder, run, trace, replay, start, end, cited, box, interruption):
    reference, outcomes = _pictures(folder, run, trace, replay, start, cited, box)
    window = slice(start + 1, end + 1)
    before = trace["frames"][window]
    after = replay.get("frames", [])[window]
    complete = (
        len(before) == len(after)
        and not interruption
        and replay.get("state") == "complete"
        and replay.get("save_export", {}).get("clean") is not False
    )
    drift = reference["match"] is not True or not complete
    expected, observed = _events(before), _events(after)
    watch = _signal(
        _watch_names(expected),
        _watch_names(observed),
        known=not drift and (trace.get("watch_history") or not expected),
    )
    watch.update(expected=expected, observed=observed)

    def errors(rows):
        return sorted({error for row in rows for error in row.get("new_errors", [])})

    # Errors are collected only on a frozen screen. Ending mid-batch leaves
    # the source log unread until a later command, even if this replay froze.
    sampled_end = any(rows and rows[-1].get("sample") for rows in (before, after))
    error = _signal(errors(before), errors(after), known=not drift and not sampled_end)
    at_end = end == len(trace["frames"]) - 1
    # Old traces and shutdown messages may only have session-level attribution.
    # Show them separately rather than blaming a particular move for them.
    session_errors = _signal(
        sorted(trace.get("runtime_errors", [])),
        sorted(replay.get("runtime_errors", [])),
        known=not drift and at_end and "runtime_errors" in trace and "runtime_errors" in replay,
    )
    frame_errors = trace.get("frame_errors")
    # With per-frame logs, messages first seen at shutdown have no bearing
    # on earlier ranges. Old logs cannot narrow down when an error appeared.
    unattributed = (
        set(session_errors["expected"]) - set(errors(trace["frames"]))
        if at_end or not frame_errors
        else set()
    )
    if unattributed or (not frame_errors and session_errors["expected"]):
        error["unattributed"] = sorted(unattributed)
        if not error["expected"] or not frame_errors:
            error["status"] = "inconclusive"
    visual = "matched" if all(x["match"] for x in outcomes) else "different"
    if drift or any(x["match"] is None for x in outcomes):
        visual = "inconclusive"
    statuses = {visual, watch["status"], error["status"]} - {"not observed"}
    if session_errors["status"] in ("different", "new"):
        statuses.add(session_errors["status"])
    if drift or "inconclusive" in statuses:
        result = "inconclusive"
    elif len(statuses) == 1:
        result = statuses.pop()
    else:
        result = "mixed"
    return {
        "result": result,
        "drift": drift,
        "before": reference,
        "interruption": interruption
        or replay.get("error")
        or replay.get("save_export", {}).get("reason"),
        "timing_delta_ticks": after[-1]["ticks"] - before[-1]["ticks"]
        if len(after) == len(before)
        else None,
        "visual": {"status": visual, "box": box, "frames": outcomes},
        "watch": watch,
        "runtime_error": error,
        "session_errors": session_errors,
    }


def _reserve(directory):
    root = directory / "reproductions"
    if root.is_symlink():
        raise ValueError("Keep reproduction evidence inside this campaign")
    for n in count(1):
        folder = root / f"R{n:03}"
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            continue
        return folder


@state.transaction
def _index(directory, result):
    history = state.load(directory, "reproductions", [])
    summary = {
        k: result[k]
        for k in (
            "id",
            "created",
            "finding",
            "session",
            "from",
            "to",
            "snapshot",
            "result",
            "drift",
            "build_changed",
        )
    }
    summary.update({k: result[k]["status"] for k in ("visual", "watch", "runtime_error")})
    summary["comparison"] = bool(result.get("sheet"))
    history.append(summary)
    state.save(directory, "reproductions", history)


def reproduce(
    directory: Path,
    finding: str | None = None,
    *,
    session: str | None = None,
    start: int | None = None,
    end: int | None = None,
    snapshot: str | None = None,
    target: str | None = None,
    build_dir: Path | None = None,
    box: list[int] | None = None,
    no_audio: bool = False,
    no_rumble: bool = False,
    no_virtual_clock: bool = False,
) -> dict:
    """Replay only this session. The requested range is the observation window, not a seek."""
    directory = directory.resolve()
    folder, trace, start, end, cited = _source(directory, finding, session, start, end)
    _validate_box(folder, trace, cited, box)
    game = trace["game"]
    seed = snapshots.resolve(directory, snapshot) if snapshot is not None else None
    if not target and not build_dir and not game.get("archive"):
        build_dir = Path(game["app_root"])
    target = target or game.get("archive") or game["repo"]
    if build_dir is not None:
        archive_path(target, build_dir)  # Validate before reserving a reproduction ID.
    output = _reserve(directory)
    run = output / "replay"
    # Reuse live's validated boot, save inheritance, and controller path. Start at
    # zero so we can restore watches before the inputs which originally fired them.
    started = False
    try:
        live.start_session(
            target,
            run,
            slug=game["slug"],
            build_dir=build_dir,
            replay_from=folder,
            until=0,
            save_from=seed,
            **({"no_audio": True} if no_audio else {}),
            **({"no_rumble": True} if no_rumble else {}),
            **({"no_virtual_clock": True} if no_virtual_clock else {}),
        )
        started = True
        interruption = _play(run, trace, end)
    except (OSError, RuntimeError) as exc:
        # If the updated game crashed during boot, keep its errors and diagnostics.
        # Invalid arguments and missing saves still fail before a recording exists.
        if not (run / "trace.json").is_file():
            raise
        interruption = str(exc)
    finally:
        if started or (run / "live.json").is_file():
            live.stop_session(run)
        elif not run.exists():
            with suppress(OSError):
                output.rmdir()
    replay = load_trace(run, allow_unstarted=True)
    checks = _diagnose(folder, run, trace, replay, start, end, cited, box, interruption)
    old = trace.get("source", {}).get("program_sha256")
    new = replay.get("source", {}).get("program_sha256")
    result = {
        "ok": True,
        "id": output.name,
        "created": state.now(),
        "finding": finding.upper() if finding else None,
        "session": folder.relative_to(directory / "sessions").as_posix(),
        "from": start,
        "to": end,
        "tail_seconds": round(trace["frames"][end]["ticks"] / FPS, 2),
        "resolution": list(parse_resolution((trace.get("runtime") or {}).get("resolution"))),
        "cap_height": (trace.get("runtime") or {}).get("cap_height"),
        "players": list(roster.signature(trace)),
        "snapshot": replay.get("snapshot"),
        "save_from": replay.get("save_from"),
        "target": str(target),
        "original_source": trace.get("source"),
        "replay_source": replay.get("source"),
        "build_changed": old != new if old and new else None,
        "recording": str(run),
        "diagnostics": str(output / "result.json"),
        "note": "Screen similarity is a clue. Inspect the evidence before confirming a finding.",
        **checks,
    }
    if (output / "comparison.png").is_file():
        result["sheet"] = str(output / "comparison.png")
    if note := virtual_clock.replay_note(trace, replay):
        result["clock_note"] = note
    write_json(output / "result.json", result)
    _index(directory, result)
    return result
