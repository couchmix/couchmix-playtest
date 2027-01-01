"""Reproducible trial records. One action and the resulting picture per row."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import subprocess
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from . import audio, lifecycle, roster, virtual_clock
from .batching import replay_groups, stream
from .controls import PAD_PROTOCOL
from .game import FPS, HEIGHT, WIDTH, Game, Step, display_options
from .player import decide
from .proxy import fingerprint
from .runtime import launch

# Hash files up to 64 MiB in full; for giant packed assets hash size + head/tail
# slices so source_id stays fast on multi-GB games while still detecting edits.
FULL_HASH_LIMIT = 64 << 20
SLICE_BYTES = 1 << 20


def write_json(path: Path, data):
    temp = path.with_suffix(f"{path.suffix}.{os.getpid()}.writing")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    temp.replace(path)


def _hash_file(path: Path) -> bytes:
    size = path.stat().st_size
    if size <= FULL_HASH_LIMIT:
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").digest()
    h = hashlib.sha256()
    h.update(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(SLICE_BYTES))
        f.seek(size // 2)
        h.update(f.read(SLICE_BYTES))
        f.seek(max(0, size - SLICE_BYTES))
        h.update(f.read(SLICE_BYTES))
    return h.digest()


def program_hash(game: Game) -> str:
    """Engine-agnostic fingerprint of the Couchmix game bundle being played."""
    if game.archive:
        return _hash_file(game.archive).hex()
    h = hashlib.sha256()
    h.update(json.dumps(game.manifest_entry, sort_keys=True, ensure_ascii=False).encode())
    h.update(b"\0")
    root = game.app_root.resolve()
    for parent, names, files in os.walk(root):
        if ".gdignore" in files and Path(parent) != root:
            names.clear()
            continue
        names[:] = sorted(n for n in names if not n.startswith(".") and n != "node_modules")
        for name in sorted(files):
            if name.startswith(".") or name == "couchmix-dev.json":
                continue
            path = Path(parent) / name
            target = path.resolve() if path.is_symlink() else path
            if not target.is_relative_to(root) or not target.is_file():
                continue
            h.update(os.fsencode(path.relative_to(root)))
            h.update(b"\0")
            h.update(_hash_file(target))
    return h.hexdigest()


def source_id(game: Game, web_runtime: Path | None = None) -> dict:
    """A revision plus a content hash for the game bundle and Couchmix runtime."""

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(game.repo), *args], stderr=subprocess.DEVNULL, timeout=30
        )

    result: dict = {
        "entry_sha256": _hash_file(game.entry).hex(),
        "program_sha256": program_hash(game),
    }
    if game.device == "gamepad":
        result["controller"] = fingerprint(game.kind, web_runtime)
    if game.repo.is_dir():
        try:
            result["revision"] = git("rev-parse", "HEAD").decode().strip()
            status = git("status", "--porcelain")
            result["dirty"] = bool(status)
        except (OSError, subprocess.SubprocessError):
            pass
    return result


def visual_change(before, after):
    # Mean absolute difference in a low-resolution thumbnail. Background
    # animation can also move this value. Treat it as a navigation aid only.
    if before is None:
        return None
    diff = ImageChops.difference(before, after)
    return round(sum(ImageStat.Stat(diff).mean) / 3 / 255, 5)


def jittered(action, ratio, rng):
    if not ratio or not action.pads or action.frames < 10:
        return action
    length = round(action.frames * rng.uniform(1 - ratio, 1 + ratio))
    return replace(action, frames=max(1, min(600, length)))


def replay_actions(trace: dict, game: Game):
    if trace["game"]["slug"] != game.slug:
        raise ValueError("Cannot replay inputs from a different game")
    if trace["game"].get("device", "keyboard") != game.device:
        raise ValueError("Replay must use the same input device as the recording")
    count = len(roster.signature(trace))
    actions = []
    for i, row in enumerate(trace["frames"][1:], 1):
        action = game.validate(Step.parse(row["input"]), pad_count=count)
        if "lifecycle" in row or row.get("source") == "lifecycle":
            lifecycle.normalize(row.get("lifecycle"), count)
            if action != Step((), 12) or row.get("sample") or trace["frames"][i - 1].get("sample"):
                raise ValueError("Lifecycle events require a separate neutral settling step")
        actions.append(action)
    return actions


def _extract_runtime_errors(log_path: Path) -> list[str]:
    """Pull genuine game/runtime errors while skipping harmless container bus/ALSA noise."""
    if not log_path.is_file():
        return []
    messages = []
    for line in log_path.read_text(errors="replace").splitlines():
        if (
            line.startswith(
                (
                    "SCRIPT ERROR:",
                    "PAGE ERROR:",
                    "[couchmix-web] Error:",
                    "Error occurred in handler for 'couchmix:",
                )
            )
            or (line.startswith("ERROR:") and "ERR_CANT_OPEN" not in line)
            or (line.startswith("[error] ") and "dbus/" not in line)
        ):
            messages.append(line[:300])
    return list(dict.fromkeys(messages))[:5]


def run(
    game: Game,
    directory: Path,
    mode: str,
    *,
    steps=12,
    seed=1,
    jitter=0.0,
    client=None,
    replay=None,
    no_audio=False,
    no_rumble=False,
    cap_height=None,
    performance_mode=False,
    resolution=None,
    no_virtual_clock=False,
    record_film=False,
    quiet=False,
):
    if not 1 <= steps <= 1000 or not 0 <= jitter <= 0.5:
        raise ValueError("Use 1–1000 decisions and jitter between 0 and 0.5")
    if jitter and mode != "route":
        raise ValueError("Timing jitter is for scripted routes only")
    if mode in ("discover", "guided") and not client:
        raise ValueError("A vision client is required for autonomous play")
    if mode == "guided" and not game.controls:
        raise ValueError("Guided mode requires --controls (use discover mode for zero-config play)")
    rng = random.Random(seed)
    tokens = roster.parse(None, game)
    previous = (replay.get("runtime") or {}) if mode == "replay" else {}
    resolution, cap_height = display_options(
        resolution, cap_height, performance_mode, recorded=previous
    )
    launch_options = {"no_audio": True} if no_audio else {}
    if resolution != (WIDTH, HEIGHT):
        launch_options["resolution"] = resolution
    if cap_height is not None:
        launch_options["cap_height"] = cap_height
    if no_rumble or (previous.get("rumble") or {}).get("enabled") is False:
        launch_options["no_rumble"] = True
    if no_virtual_clock:
        launch_options["no_virtual_clock"] = True
    provenance = {}
    if mode == "replay":
        if replay["ticks_per_second"] != FPS:
            raise ValueError("Replay tick rate must match this runtime")
        game = replace(game, boot=replay["game"]["boot"])
        actions = replay_actions(replay, game)
        tokens = roster.parse(roster.selector(roster.signature(replay)), game)
        if tokens != roster.parse(None, game):
            launch_options["players"] = tokens
        if replay.get("save_from") or replay.get("snapshot") or replay.get("corrupt_save"):
            # Standalone replays and sweeps start from the same save as live branches.
            from .live import resolve_seed

            launch_options["save_seed"], provenance = resolve_seed(game, replay=replay)
    elif mode == "route":
        if not game.route:
            raise ValueError(f"No scripted route for {game.slug}")
        actions = list(game.intro) + [jittered(a, jitter, rng) for a in game.route]
    elif mode == "idle":
        if game.route:
            actions = list(game.intro) + [Step((), a.frames, a.rest) for a in game.route]
        else:
            actions = [Step((), FPS) for _ in range(steps)]
    elif mode in ("guided", "discover", "manual"):
        actions = list(game.intro) if mode == "guided" else []
    else:
        raise ValueError(f"Unknown mode {mode}")

    directory.mkdir(parents=True, exist_ok=False)
    (directory / "screens").mkdir()
    trace = {
        "format": 1,
        "protocol": PAD_PROTOCOL if game.device == "gamepad" else 2,
        "game": game.serializable(),
        "source": source_id(game),
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "model": client.model if mode in ("discover", "guided") else None,
        "seed": seed,
        "jitter": jitter,
        "ticks_per_second": FPS,
        "budget": steps if mode in ("discover", "guided", "manual") else len(actions),
        "state": "running",
        "runtime": {
            "backend": "couchmix",
            "compositor": "labwc",
            "capture": "grim",
            "sandbox": "bwrap+seccomp+wlproxy",
            "kind": game.kind,
            "resolution": list(resolution),
            "cap_height": cap_height,
            "audio": {"captured": False, "driver": "dummy"},
        },
        "frames": [],
    }
    if game.device == "gamepad":
        trace["controller"] = roster.controller(tokens)
    if mode == "replay":
        trace["baseline_source"] = replay["source"]
        trace.update(provenance)
    rows = trace["frames"]
    write_json(directory / "trace.json", trace)
    prev = None
    elapsed = 0
    renderer_ref = None

    def save_trace():
        if game.device == "gamepad" and getattr(renderer_ref, "proxy", None):
            roster.refresh(trace["controller"], renderer_ref)
        write_json(directory / "trace.json", trace)

    def take(
        renderer, action, source, stage=None, cue="", thinking=0.0, *, streamed=None, event=None
    ):
        nonlocal prev, elapsed
        row_id = len(rows)
        filename = f"screens/{row_id:03}.jpg"
        if streamed:
            move, image, sample = streamed
            seconds, readbacks, extra = move.seconds, move.readbacks, 0
        else:
            sample = None
            before = time.monotonic()
            extra = getattr(renderer, "idle_ticks", 0)
            if source == "boot":
                try:
                    image = renderer.step(action, boot=True)
                except TypeError:
                    image = renderer.step(action)
            else:
                image = renderer.step(action, tick=elapsed) if getattr(renderer, "audio", None) else renderer.step(action)
            extra = getattr(renderer, "idle_ticks", 0) - extra
            seconds = time.monotonic() - before
            readbacks = getattr(renderer, "readbacks", [])
        if source != "boot":
            elapsed += action.ticks
        if not sample:
            image.save(directory / filename, quality=92, subsampling=0)
        thumb = image.resize((64, 36), Image.Resampling.BOX)
        row = {
            "id": row_id,
            "file": filename,
            "sha256": hashlib.sha256((directory / filename).read_bytes()).hexdigest(),
            "source": source,
            "input": str(action) if source != "boot" else None,
            "ticks": elapsed,
            "loading_ticks": extra,
            "stage_before": stage,
            "cue": cue,
            "change": visual_change(prev, thumb),
            "render_seconds": round(seconds, 2),
            "decision_seconds": round(thinking, 2),
        }
        ms = (
            getattr(move, "virtual_ms", None)
            if streamed
            else getattr(renderer, "last_virtual_ms", None)
        )
        if ms is not None:
            row["virtual_ms"] = ms
        if game.device == "gamepad":
            row["controller"] = readbacks
        if sample:
            row["sample"] = sample
        if event:
            row["lifecycle"] = event
        if getattr(renderer, "disconnected_pads", None):
            row["disconnected_pads"] = sorted(renderer.disconnected_pads)
        rows.append(row)
        prev = thumb
        if not sample:
            save_trace()
        if not quiet:
            print(f"{game.slug} #{row_id:02} {source:8} {action!s:19} {cue}", flush=True)

    try:
        with contextlib.ExitStack() as resources, launch(game, directory, **launch_options) as renderer:
            renderer_ref = renderer
            if getattr(renderer, "clock_stats", None):
                trace["runtime"]["virtual_clock"] = renderer.clock_stats
                if mode == "replay" and (note := virtual_clock.replay_note(replay, trace)):
                    trace["clock_note"] = note
            web_rt = getattr(renderer, "web_runtime", None)
            if web_rt:
                trace["runtime"]["web_runtime"] = web_rt.name
                trace["source"] = source_id(game, web_rt)
            take(renderer, Step((), game.boot), "boot")
            if mode == "replay" and (record_film or any(r.get("sample") for r in replay["frames"])):
                # Offline scoring needs the whole film, even for a single long hold.
                # Ordinary replays keep just the selected pictures after the camera closes.
                target = directory
                if not record_film:
                    target = Path(resources.enter_context(tempfile.TemporaryDirectory(dir=directory)))
                renderer.start_film(target)
                for group in replay_groups(actions, replay["frames"]):
                    event = replay["frames"][len(rows)].get("lifecycle")
                    observed = renderer.lifecycle(event) if event else None
                    for result in stream(
                        renderer, directory, group, step_id=len(rows), tick=elapsed, watching=False
                    ):
                        take(renderer, result[0].action, mode, streamed=result, event=observed)
            else:
                for i, action in enumerate(actions):
                    source = "setup" if mode != "replay" and i < len(game.intro) else mode
                    event = replay["frames"][i + 1].get("lifecycle") if mode == "replay" else None
                    observed = renderer.lifecycle(event) if event else None
                    if getattr(renderer, "disconnected_pads", None):
                        action = renderer.effective_step(action)
                    take(renderer, action, source, event=observed)
            if mode in ("guided", "discover", "manual"):
                for _ in range(steps):
                    previous = directory / rows[-1]["file"]
                    start = time.monotonic()
                    if mode == "manual":
                        print(f"Screen {previous}", flush=True)
                        while True:
                            try:
                                raw = input("controls:hold[:release] or done > ").strip()
                                if raw == "done":
                                    break
                                action = game.validate(Step.parse(raw))
                                break
                            except ValueError as exc:
                                print(exc, flush=True)
                        if raw == "done":
                            break
                        stage, cue = None, ""
                    else:
                        action, stage, cue = decide(client, game, rows, previous, mode == "guided")
                    take(renderer, action, mode, stage, cue, time.monotonic() - start)
        # The last capture can fail while the renderer joins the film thread.
        if mode == "replay" and record_film and renderer.film.error:
            raise RuntimeError(f"Replay film capture failed: {renderer.film.error}")
        trace["state"] = "complete"
    except BaseException as exc:
        trace["state"] = "interrupted"
        trace["error"] = str(exc)[:500] or type(exc).__name__
        raise
    finally:
        trace["runtime"]["audio"] = audio.finish(directory, getattr(renderer_ref, "audio", None), rows)
        if renderer_ref and getattr(renderer_ref, "frame_summary", None):
            trace["runtime"]["frame_summary"] = renderer_ref.frame_summary
        if renderer_ref and hasattr(renderer_ref, "rumble_summary"):
            trace["runtime"].update(renderer_ref.rumble_summary())
        if game.device == "gamepad":
            trace["runtime_errors"] = _extract_runtime_errors(directory / "game.log")
        save_trace()
    return trace
