"""Measure open-loop input timing on a recorded win, outside scored play."""

from __future__ import annotations

import math
import random
import shutil
import sys
import tempfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
from pathlib import Path

from . import campaign, difficulty_eval, difficulty_timing, film, review, state, virtual_clock
from . import session as playback
from .game import FPS, Step, load_game, parse_resolution


def _wilson(wins, trials):
    """Two-sided 95% score interval for a binomial proportion."""
    z = 1.959963984540054
    p = wins / trials
    center = wins + z**2 / 2
    radius = z * math.sqrt(wins * (1 - p) + z**2 / 4)
    denom = trials + z**2
    return [max(0, (center - radius) / denom), min(1, (center + radius) / denom)]


def _summary(rows, jitter):
    group = [row for row in rows if row["jitter"] == jitter]
    wins, total = sum(r["success"] for r in group), len(group)
    return {
        "jitter": jitter,
        "wins": wins,
        "trials": total,
        "rate": wins / total,
        "ci": _wilson(wins, total),
        "contended": sum(r["contended"] for r in group),
        "unchanged": sum(r["unchanged"] for r in group),
        "unchanged_wins": sum(r["success"] and r["unchanged"] for r in group),
    }


def _schedule(ladder, trials, baseline, seed):
    """Randomize in advance, including the per-trial seed, independent of worker count."""
    rng = random.Random(seed)
    sizes = list(ladder) * trials
    rng.shuffle(sizes)
    # Stratify the exact replays across the run to sample early and late load.
    for i in reversed(range(baseline)):
        sizes.insert(
            rng.randint(
                i * len(ladder) * trials // baseline, (i + 1) * len(ladder) * trials // baseline
            ),
            0,
        )
    return [(f"T{i:03}", k, rng.getrandbits(64)) for i, k in enumerate(sizes, 1)]


def _performance(trace):
    runtime = trace["runtime"]
    buckets = runtime.get("frame_summary", {}).get("dt_buckets") or []
    slow = sum(buckets[5:]) / sum(buckets) if len(buckets) >= 6 and sum(buckets) else None
    fps = campaign.session_inputs(trace, trace["frames"][1:])["active_fps"]
    timeouts = runtime.get("virtual_clock", {}).get("stop_timeouts", 0)
    return {
        "active_fps": fps,
        "slow_fraction": slow,
        "stop_timeouts": timeouts,
        # Do not silently certify a run if the display instrumentation is missing.
        "contended": slow is None or slow > 0.05 or timeouts > 0,
    }


@state.transaction
def _source(directory, attempt, session, start, end):
    state.need_current(directory)
    if attempt is not None:
        if any(v is not None for v in (session, start, end)):
            raise ValueError("Choose --attempt or a session range")
        row = state.pick(state.load(directory, "attempts", []), attempt, "attempt")
        if row["outcome"] != "win":
            raise ValueError("Choose a winning attempt or a session range ending in success")
        attempt, session, start, end = row["id"], row["session"], row["start"], row["end"]
    if not session or type(start) is not int or type(end) is not int:
        raise ValueError("Give --attempt or --session NAME --from BEFORE --to OUTCOME")
    session = state.session_name(directory, session)
    folder = state.session_dir(directory, session)
    trace = review.load_trace(folder)
    frames = trace["frames"]
    game = trace["game"]
    if (
        trace["state"] != "complete"
        or trace["mode"] != "live"
        or game["slug"] != state.load(directory, "campaign", {})["game"]["slug"]
    ):
        raise ValueError("Choose a finished live session of this campaign's game")
    if not 0 <= start < end < len(frames):
        raise ValueError(f"Use 0 <= from < to <= {len(frames) - 1}")
    state.live_frame(directory, session, end)
    if any(state.is_access(f) for f in frames[start + 1 : end + 1]):
        raise ValueError("Choose a range after prerequisite access play")
    ticks = 0
    for frame in frames[1 : end + 1]:
        ticks += Step.parse(frame["input"]).ticks
        if frame["ticks"] != ticks:
            raise ValueError("Input lengths disagree with recorded ticks")
    info = {
        "attempt": attempt,
        "session": session,
        "start": start,
        "end": end,
        "start_tick": frames[start]["ticks"],
        "end_tick": ticks,
        "source_sha256": review.digest(trace),
        "snapshot": trace.get("snapshot"),
    }
    return info, trace, folder / frames[end]["file"]


def _game(trace):
    original = trace["game"]
    archive = original.get("archive")
    game = load_game(
        archive or original["repo"],
        slug=original["slug"],
        build_dir=None if archive else Path(original["app_root"]),
    )
    if playback.program_hash(game) != trace["source"].get("program_sha256"):
        raise ValueError("Game build differs from the recording. Record a win on this build first")
    if not virtual_clock.enabled():
        raise ValueError("Enable the virtual clock for timing measurements")
    return game


def _events(frames):
    """Compare physical pad changes, ignoring splits in waits and held chords."""
    previous = None
    for frame in frames[1:]:
        action = Step.parse(frame["input"])
        if action.pads:
            start = frame["ticks"] - action.ticks
            held = difficulty_timing.chord(action)
            if previous and previous[1] == start and previous[2] == held:
                previous = (previous[0], start + action.frames, held)
            else:
                if previous:
                    yield previous
                previous = (start, start + action.frames, held)
    if previous:
        yield previous


def _trial(folder, game, replay, *, reference, boxes, info):
    trace = playback.run(
        game, folder, "replay", replay=replay, no_audio=True, record_film=True, quiet=True
    )
    if trace["state"] != "complete" or trace.get("runtime_errors"):
        raise RuntimeError(f"Replay failed during measurement: {trace.get('runtime_errors')}")
    if not trace["runtime"].get("virtual_clock", {}).get("enabled"):
        raise RuntimeError("Replay did not use the virtual clock")
    if trace["source"]["program_sha256"] != replay["source"]["program_sha256"]:
        raise RuntimeError("Game build changed during measurement")
    if trace["frames"][-1]["ticks"] != info["end_tick"] + info["grace_ticks"]:
        raise RuntimeError("Replay stopped before the expected endpoint")
    if list(_events(trace["frames"])) != list(_events(replay["frames"])):
        raise RuntimeError("Replay did not execute the planned inputs")
    if trace["game"].get("device") == "gamepad":
        for row in trace["frames"]:
            review.check_controller(trace, row)
    return {
        **_performance(trace),
        **difficulty_eval.measure(
            folder,
            trace,
            start_tick=info["start_tick"],
            end_tick=info["end_tick"],
            grace_ticks=info["grace_ticks"],
            reference=reference,
            success_box=tuple(info["success_box"]),
            loss_boxes=boxes,
        ),
    }


@state.transaction
def _publish(directory, stage, info):
    # A study may run for minutes. Avoid attaching its evidence to a replaced
    # recording, or to a different attempt that reused an ID in the meantime.
    if review.digest(state.read_trace(directory, info["session"])) != info["source_sha256"]:
        raise ValueError("Source session changed during measurement")
    if info["attempt"]:
        attempt = state.pick(state.load(directory, "attempts", []), info["attempt"], "attempt")
        if attempt["outcome"] != "win" or any(
            info[k] != attempt[k] for k in ("session", "start", "end")
        ):
            raise ValueError("Source attempt changed during measurement")
    rows = state.load(directory, "difficulty", [])
    study = state.next_id(rows, "D")
    dest = directory / "difficulty" / study
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"Refusing to overwrite existing study directory {dest}")
    sheet = dest / "hotspots.png" if (stage / "hotspots.png").is_file() else None
    info.update(
        id=study, created=state.now(), sheet=str(sheet.relative_to(directory)) if sheet else None
    )
    stage.rename(dest)
    try:
        state.save(directory, "difficulty", [*rows, info])
    except BaseException:
        if not any(r["id"] == study for r in state.load(directory, "difficulty", [])):
            dest.rename(stage)
        raise
    return {"ok": True, "study": info, "sheet": str(sheet) if sheet else None}


def run(
    directory: Path,
    *,
    attempt=None,
    session=None,
    start=None,
    end=None,
    success_box,
    loss_boxes=None,
    ladder=(2, 4, 6),
    trials=10,
    baseline=10,
    grace_seconds=3.0,
    window=None,
    mode="both",
    max_prefix_seconds=30,
    allow_long_prefix=False,
    workers=1,
    seed=42,
    keep_runs=False,
):
    """Only the short source lookup and final publication take the campaign lock."""
    directory = directory.resolve()
    if baseline < 5 or trials < 1 or workers < 1:
        raise ValueError("Use at least 5 baseline runs, 1 trial per level and 1 worker")
    if not ladder or min(ladder) < 1 or len(set(ladder)) != len(ladder):
        raise ValueError("Use distinct positive tick sizes for --ladder")
    if mode not in ("both", "press", "release"):
        raise ValueError("Choose both, press or release for timing jitter")
    if not all(math.isfinite(s) and s >= 0 for s in (max_prefix_seconds, grace_seconds)):
        raise ValueError("Give finite nonnegative prefix and grace durations")
    info, trace, reference = _source(directory, attempt, session, start, end)
    start, end = info["start"], info["end"]
    window = tuple(window) if window is not None else (start, end)
    if len(window) != 2 or not start <= window[0] < window[1] <= end:
        raise ValueError("Use a nonempty --window of frame IDs within the selected range")
    prefix = trace["frames"][window[0]]["ticks"] / FPS
    if prefix > max_prefix_seconds and not allow_long_prefix:
        raise ValueError(
            f"Replaying {prefix:.1f}s before the window exceeds --max-prefix-seconds "
            f"{max_prefix_seconds:g}. Start near a save or use --allow-long-prefix"
        )
    size = parse_resolution((trace.get("runtime") or {}).get("resolution"))
    target = film.Watch.parse("win=" + ",".join(map(str, success_box)), size=size)
    boxes = [film.Watch.parse(spec, size=size) for spec in loss_boxes or ()]
    if len({box.name for box in boxes}) != len(boxes):
        raise ValueError("Give each loss box a distinct name")
    game = _game(trace)
    grace = round(grace_seconds * FPS)
    total = 1 + baseline + len(ladder) * trials
    duration = total * (trace["game"]["boot"] + info["end_tick"] + grace) / FPS
    print(
        f"{total} replays, including one control. Estimated total {duration:.1f}s "
        f"({duration / 60:.1f} min) of game time plus startup and capture. "
        f"Using {workers} worker(s).",
        file=sys.stderr,
        flush=True,
    )

    info.update(
        window=list(window),
        mode=mode,
        seed=seed,
        workers=workers,
        keep_runs=keep_runs,
        grace_ticks=grace,
        success_box=list(target.box),
        loss_boxes=[box.serializable() for box in boxes],
        program_sha256=trace["source"]["program_sha256"],
    )
    root = directory / "difficulty"
    if root.is_symlink():
        raise ValueError("Refusing a linked difficulty directory")
    root.mkdir(exist_ok=True)
    original = list(_events(trace["frames"][: end + 1]))
    with tempfile.TemporaryDirectory(dir=root, prefix=".batch-") as scratch:
        stage = Path(scratch) / "study"
        runs = stage / "runs"
        runs.mkdir(parents=True)

        def play(spec):
            name, jitter, trial_seed = spec
            replay = difficulty_timing.variant(
                trace,
                start,
                end,
                jitter=jitter,
                mode=mode,
                window=window,
                rng=random.Random(trial_seed),
                control=name == "control",
                grace_ticks=grace,
            )
            result = _trial(runs / name, game, replay, reference=reference, boxes=boxes, info=info)
            return {
                "id": name,
                "jitter": jitter,
                "seed": trial_seed,
                "unchanged": bool(jitter and list(_events(replay["frames"])) == original),
                **result,
            }

        control = play(("control", 0, seed))
        if control["success"]:
            raise ValueError(
                "Success box did not distinguish winning inputs from doing nothing "
                "— choose a tighter --success-box"
            )
        schedule = _schedule(ladder, trials, baseline, seed)
        if workers == 1:
            rows = [play(spec) for spec in schedule]
        else:
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                # Check all finished trials before launching replacements. A slow
                # earlier trial must not hide a failure or change the saved order.
                rows = [None] * len(schedule)
                jobs = enumerate(schedule)
                pending = {pool.submit(play, spec): i for i, spec in islice(jobs, workers)}
                while pending:
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in done:
                        rows[pending.pop(future)] = future.result()
                    for i, spec in islice(jobs, len(done)):
                        pending[pool.submit(play, spec)] = i
            finally:
                # Let in-flight renderers shut down before cleaning their files.
                # An interrupted batch must not start the remaining games.
                pool.shutdown(wait=True, cancel_futures=True)
        exact = _summary(rows, 0)
        reliable = exact["rate"] >= 0.80
        spots = []
        if reliable:
            spots = difficulty_eval.hotspots(
                [(r, runs / r["id"]) for r in rows],
                start_tick=info["start_tick"],
                end_tick=info["end_tick"] + grace,
                loss_boxes=boxes,
                out=stage / "hotspots.png",
            )
        info.update(
            control=control,
            baseline=exact,
            ladder=[_summary(rows, k) for k in ladder],
            hotspots=spots,
            status="measured" if reliable else "non-deterministic",
        )
        playback.write_json(stage / "trials.json", [control, *rows])
        if not keep_runs:
            shutil.rmtree(runs)
        return _publish(directory, stage, info)


@state.transaction
def listing(directory):
    return {
        "ok": True,
        "studies": [s for s in state.load(directory, "difficulty", []) if not s.get("removed")],
    }


@state.transaction
def remove(directory, study, reason):
    rows = state.load(directory, "difficulty", [])
    row = state.pick(rows, study, "study")
    if row.get("removed"):
        raise ValueError(f"{study} was already removed")
    row["removed"] = state.required(reason, "a reason")
    state.save(directory, "difficulty", rows)
    return {"ok": True, "removed": row["id"]}
