"""Persistent interactive Couchmix playtest daemon for frontier agent campaigns.

Holds a single sandboxed Couchmix game open (frozen between turns via wlproxy +
SIGSTOP) so an autonomous agent can act, inspect screenshots and motion strips,
probe controls, branch from any recorded frame, and stop cleanly with full
provenance (controller trace, wlproxy FPS summary, and offline report.html).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from PIL import Image

from . import audio, lifecycle, roster, virtual_clock
from .batching import replay_groups, sample_label, stream
from .controls import AXES, BUTTONS, PAD_PROTOCOL
from .film import FILM_FPS, Watch, finish
from .film import strip as film_strip
from .game import FPS, ROOT, Game, Step, display_options, load_game, parse_resolution
from .report import render
from .runtime import launch, validate_save_tree
from .session import _extract_runtime_errors, replay_actions, source_id, visual_change, write_json
from .visuals import (
    SAME_SCREEN_HAMMING,
    ScreenClusters,
    crop_image,
    dhash,
    find_closest,
    hamming,
    make_contact_sheet,
    make_strip,
)

DEFAULT_IDLE_TIMEOUT = 1200.0
# Inputs repeated from another recording, by a branch or by an experiment.
REPLAYED = ("branch", "replay")
# An act reply lists every command briefly, and leaves these to `live status` and trace.json.
STEP_KEYS = ("frame_id", "input", "requested_input", "ticks", "change", "is_new_screen")
SESSION_KEYS = (
    "players",
    "pads_live",
    "stalled_drops",
    "audio",
    "virtual_clock",
    "clock_note",
    "disconnected_pads",
    "cap_height",
    "rumble",
    "corrupt_save",
    "assisted",
)
QUIET_KEYS = ("dhash", "closest_prior_frame", "closest_hamming", "unread_bytes", "loading_ticks")
PRIMARY_CONTROLS = (
    "a",
    "b",
    "x",
    "y",
    "start",
    "back",
    "rb",
    "lb",
    "rt",
    "lt",
    "ls-right",
    "ls-left",
    "ls-up",
    "ls-down",
    "rs-right",
    "rs-left",
    "rs-up",
    "rs-down",
    "right",
    "left",
    "up",
    "down",
)
PROBE_ORDER = (
    "a",
    "start",
    "b",
    "x",
    "y",
    "rb",
    "lb",
    "rt",
    "lt",
    "ls-right",
    "ls-left",
    "ls-up",
    "ls-down",
    "right",
    "left",
    "up",
    "down",
    "back",
)


def _socket_path(directory: Path) -> Path:
    digest = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:16]
    return Path(f"/tmp/cm-live-{digest}.sock")


def _base_control(name: str) -> str:
    return name.split("@", 1)[0]


def _controls_by_pad(frames: list[dict]) -> dict[str, set[str]]:
    used = {}
    for row in frames:
        if raw := row.get("input"):
            for pad, keys in Step.parse(raw.partition(":")[0] + ":1").pads:
                used.setdefault(str(pad), set()).update(_base_control(key) for key in keys)
    return used


def _controls_used(frames: list[dict]) -> set[str]:
    return set().union(*_controls_by_pad(frames).values())


def live_ticks(frames: list[dict], stages: set[str] | None = None) -> int:
    """Game time the agent actually played, leaving out boot and replayed inputs."""
    total = 0
    for before, row in pairwise(frames):
        if row.get("source") in REPLAYED or row.get("lifecycle"):
            continue
        if stages is not None and (row.get("stage_before") or "untagged") not in stages:
            continue
        total += row["ticks"] - before["ticks"]
    return total


class _LiveRecording:
    """Once a move is recorded its data is immutable. Encode and count it only once."""

    def __init__(self, directory: Path, trace: dict):
        self.path = directory / "trace.json"
        self.trace = trace
        self.controls: set[str] = set()
        self.controls_by_pad = {str(pad): set() for pad in trace.get("controller", {}).get("pads", [1])}
        self._ticks = 0
        self._screens = ScreenClusters()
        self._encoded = bytearray()

    def append(self, row: dict):
        rows = self.trace["frames"]
        novel = self._screens.add(row["dhash"])
        if row.get("sample"):
            row["is_new_screen"] = novel
        data = json.dumps(row, ensure_ascii=False, allow_nan=False).encode()
        if rows:
            self._ticks += live_ticks([rows[-1], row])
            self._encoded.extend(b",\n")
        self._encoded.extend(data)
        for pad, keys in _controls_by_pad([row]).items():
            self.controls_by_pad.setdefault(pad, set()).update(keys)
            self.controls.update(keys)
        rows.append(row)
        self.trace["budget"] = len(rows) - 1

    def save(self):
        # Keep a complete, atomically readable trace after each batch. Only the header
        # (watches, controller state, etc.) needs to be serialized again.
        header = {k: v for k, v in self.trace.items() if k != "frames"}
        prefix = json.dumps(header, ensure_ascii=False, allow_nan=False)[:-1]
        temp = self.path.with_suffix(f".json.{os.getpid()}.writing")
        with temp.open("wb") as handle:
            handle.write((prefix + ', "frames": [\n').encode())
            handle.write(self._encoded)
            handle.write(b"\n]}\n")
        temp.replace(self.path)

    def stats(self) -> dict:
        used = self.controls
        return {
            "total_steps": self.trace["budget"],
            "live_seconds": round(self._ticks / FPS, 1),
            "total_frames": len(self.trace["frames"]),
            "unique_screens": len(self._screens),
            "controls_tried": [c for c in PRIMARY_CONTROLS if c in used],
            "controls_tried_by_pad": {
                pad: sorted(keys) for pad, keys in self.controls_by_pad.items()
            },
            "controls_untried": [c for c in PRIMARY_CONTROLS if c not in used],
            "all_buttons_tried": sorted(used & set(BUTTONS)),
            "all_axes_tried": sorted(used & set(AXES)),
        }


def _send_rpc(sock_path: Path, payload: dict, timeout: float = 180.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(str(sock_path))
        conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = b""
        while b"\n" not in data:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    if not data:
        raise RuntimeError("Live playtest daemon closed the connection without a reply")
    return json.loads(data.split(b"\n", 1)[0].decode("utf-8"))


def _read_meta(directory: Path) -> dict:
    meta_path = directory.resolve() / "live.json"
    if not meta_path.is_file():
        raise ValueError(f"No live session metadata found at {meta_path}")
    return json.loads(meta_path.read_text())


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _save_burst(
    directory: Path,
    frame_id: int,
    label_prefix: str,
    burst_frames: list[tuple[float, Image.Image]],
) -> tuple[str | None, list[str]]:
    if len(burst_frames) <= 1:
        return None, []
    clip_dir = directory / "clips" / f"step-{frame_id:03}"
    clip_dir.mkdir(parents=True, exist_ok=True)
    saved_rel: list[str] = []
    strip_items: list[tuple[str, Image.Image]] = []
    for idx, (elapsed_s, img) in enumerate(burst_frames, 1):
        rel = f"clips/step-{frame_id:03}/{idx:02}.jpg"
        img.save(directory / rel, quality=88, subsampling=0)
        saved_rel.append(rel)
        strip_items.append((f"{idx}/{len(burst_frames)} · +{elapsed_s:.2f}s", img))
    strip_rel = f"clips/step-{frame_id:03}-strip.png"
    make_strip(
        strip_items,
        directory / strip_rel,
        title=f"#{frame_id:03} · {label_prefix}",
        columns=min(3, len(strip_items)),
    )
    return strip_rel, saved_rel


def resolve_seed(
    game: Game, save_from: Path | None = None, *, replay: dict | None = None
) -> tuple[Path | None, dict]:
    """Return the initial save tree and provenance, never a replay's final save."""
    seed, info, _ = _resolve_seed(game, save_from, replay)
    return seed, info


def _resolve_seed(game: Game, save_from: Path | None, replay: dict | None):
    """Read the roster from the same metadata used to validate the starting save."""
    inherit = save_from is None and replay is not None
    if inherit and replay.get("save_from"):
        save_from = Path(replay["save_from"])
    if save_from is None:
        if inherit and (replay.get("snapshot") or replay.get("corrupt_save")):
            raise ValueError("Recording is missing its initial save. Supply --save-from explicitly")
        return None, {}, None
    if save_from.is_symlink():
        raise ValueError(f"Refusing a linked save directory: {save_from}")
    origin = save_from.resolve()
    info = {"save_from": str(origin)}
    if (origin / "snapshot.json").is_file() or (
        origin.parent.name == "snapshots" and (origin.parent.parent / "campaign.json").is_file()
    ):
        from .snapshots import validate

        data = validate(origin, game.slug)
        seed = origin
        saved_players = data.get("players")
        info["snapshot"] = data["name"]
        info["snapshot_source"] = {"session": data["session"], "frame": data["frame"]}
    else:
        session = (
            origin.parent
            if origin.name == "save-snapshot" and not (origin / "trace.json").is_file()
            else origin
        )
        trace = session / "trace.json"
        if trace.is_symlink():
            raise ValueError("Save session metadata cannot be a link")
        seed = origin
        if trace.is_file() or (session / "save-snapshot").is_dir():
            seed = session / "save-snapshot"
        data = json.loads(trace.read_text()) if trace.is_file() else {}
        saved_players = roster.signature(data) if data else None
        if data.get("state") == "running" or data.get("save_export", {}).get("clean") is False:
            raise ValueError(f"No clean save export from {session}. Stop the game cleanly first")
        for key in ("snapshot", "snapshot_source"):
            if key in data:
                info[key] = data[key]
        if not (seed / "save").is_dir() or not validate_save_tree(seed):
            raise ValueError(f"No usable save snapshot in {origin}. Supply --save-from explicitly")
    if data.get("corrupt_save"):
        info.update(corrupt_save=data["corrupt_save"], assisted=True)
    if inherit and replay.get("corrupt_save") != info.get("corrupt_save"):
        raise ValueError("Recording's corrupt save provenance changed")
    source = data.get("game")
    if source and (source.get("slug") != game.slug or source.get("device", game.device) != game.device):
        raise ValueError(f"Save at {origin} is for a different game or input device")
    if inherit and replay.get("snapshot") and info.get("snapshot") != replay["snapshot"]:
        raise ValueError("Recording's initial snapshot changed. Supply --save-from explicitly")
    return seed, info, saved_players


def _serve(config_path: Path):
    cfg = json.loads(config_path.read_text())
    directory = Path(cfg["directory"]).resolve()
    sock_path = Path(cfg["socket"])
    meta_path = directory / "live.json"
    idle_timeout = float(cfg.get("idle_timeout", DEFAULT_IDLE_TIMEOUT))

    game = load_game(
        cfg["target"],
        games_root=Path(cfg["games_root"]) if cfg.get("games_root") else None,
        slug=cfg.get("slug"),
        build_dir=Path(cfg["build_dir"]) if cfg.get("build_dir") else None,
        brief=cfg.get("brief"),
        controls=cfg.get("controls"),
        boot=cfg.get("boot"),
        build=False,
    )

    tokens = tuple(cfg["players"])
    resolution = cfg.get("resolution")
    replay_from = Path(cfg["replay_from"]).resolve() if cfg.get("replay_from") else None
    until = cfg.get("until")
    save_seed = Path(cfg["save_seed"]) if cfg.get("save_seed") else None
    branch_actions: list[Step] = []
    if replay_from:
        base_trace = json.loads((replay_from / "trace.json").read_text())
        if resolution is None:
            resolution = (base_trace.get("runtime") or {}).get("resolution")
        if base_trace["ticks_per_second"] != FPS:
            raise ValueError("Branch replay tick rate must match this runtime")
        game = replace(game, boot=base_trace["game"]["boot"])
        all_actions = replay_actions(base_trace, game)
        if until is not None:
            if not 0 <= int(until) <= len(all_actions):
                raise ValueError(f"--until must be between 0 and {len(all_actions)}")
            branch_actions = all_actions[: int(until)]
        else:
            branch_actions = all_actions

    size, cap_height = display_options(resolution, cfg.get("cap_height"))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "screens").mkdir(exist_ok=True)
    (directory / "clips").mkdir(exist_ok=True)

    trace: dict = {
        "format": 1,
        "protocol": PAD_PROTOCOL,
        "game": game.serializable(),
        "source": source_id(game),
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": "live",
        "model": "agent",
        "watch_history": True,
        "frame_errors": True,
        "seed": 0,
        "jitter": 0.0,
        "ticks_per_second": FPS,
        "budget": 0,
        "state": "running",
        "runtime": {
            "backend": "couchmix",
            "compositor": "labwc",
            "capture": "grim",
            "sandbox": "bwrap+seccomp+wlproxy",
            "kind": game.kind,
            "resolution": list(size),
            "cap_height": cap_height,
            "audio": {"captured": False, "driver": "dummy"},
        },
        "controller": roster.controller(tokens),
        "frames": [],
    }
    if replay_from:
        trace["branched_from"] = {
            "session": str(replay_from),
            "until": len(branch_actions),
        }
    for key in ("save_from", "snapshot", "snapshot_source", "corrupt_save", "assisted"):
        if key in cfg:
            trace[key] = cfg[key]
    recording = _LiveRecording(directory, trace)
    recording.save()

    rows = trace["frames"]
    seen_hashes: list[tuple[int, str]] = []
    seen_errors: set[str] = set()
    prev_thumb = None
    prev_hash: str | None = None
    elapsed = 0
    stuck_streak = 0
    stopping = False
    starting = True

    def handle_sig(_signum, _frame):
        nonlocal stopping
        if starting and not stopping:
            stopping = True
            # Abort blocked boot/replay promptly and unwind launch's cleanup stack.
            raise InterruptedError("Live startup cancelled")
        stopping = True

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    def session_status():
        controller = trace["controller"]
        return {
            "players": list(tokens),
            "resolution": list(size),
            "cap_height": cap_height,
            "disconnected_pads": sorted(getattr(renderer_ref, "disconnected_pads", ())),
            **{k: trace[k] for k in ("corrupt_save", "assisted") if k in trace},
            **({"rumble": trace["runtime"]["rumble"]} if "rumble" in trace["runtime"] else {}),
            "audio": trace["runtime"]["audio"],
            "virtual_clock": trace["runtime"].get("virtual_clock"),
            "clock_note": trace.get("clock_note"),
            **{k: controller[k] for k in ("pads_live", "stalled_drops") if k in controller},
        }

    def write_meta(**extra):
        payload = {
            "pid": os.getpid(),
            "socket": str(sock_path),
            "session": str(directory),
            "game": game.slug,
            "title": game.title,
            "kind": game.kind,
            "started": trace["created"],
            "frame_id": rows[-1]["id"] if rows else -1,
            "screen": str(directory / rows[-1]["file"]) if rows else None,
            **{k: trace[k] for k in ("save_from", "snapshot") if k in trace},
            **session_status(),
            **extra,
        }
        write_json(meta_path, payload)

    def record(
        renderer,
        action,
        source,
        image,
        readbacks,
        seconds,
        *,
        extra=0,
        virtual_ms=None,
        stage=None,
        cue="",
        sample=None,
        trip=None,
        watch_config=None,
        event=None,
        requested=None,
    ) -> dict:
        nonlocal prev_thumb, prev_hash, elapsed, stuck_streak
        row_id = len(rows)
        filename = f"screens/{row_id:03}.jpg"
        if source != "boot":
            elapsed += action.ticks
        if not sample:
            image.save(directory / filename, quality=92, subsampling=0)
        thumb = image.resize((64, 36), Image.Resampling.BOX)
        chg = visual_change(prev_thumb, thumb)
        h = dhash(image)
        closest_id, closest_dist = (None, None) if sample else find_closest(h, seen_hashes)
        is_new = closest_dist is None or closest_dist > SAME_SCREEN_HAMMING
        if source != "boot" and not sample:
            same_as_prev = prev_hash is not None and hamming(prev_hash, h) <= SAME_SCREEN_HAMMING
            if same_as_prev and (chg is None or chg < 0.008):
                stuck_streak += 1
            else:
                stuck_streak = 0

        strip_rel, burst_rel = _save_burst(
            directory, row_id, str(action), [] if sample else renderer.burst_frames
        )

        all_errors = [] if sample else _extract_runtime_errors(directory / "game.log")
        new_errors = [e for e in all_errors if e not in seen_errors]
        seen_errors.update(all_errors)

        row: dict = {
            "id": row_id,
            "file": filename,
            "sha256": hashlib.sha256((directory / filename).read_bytes()).hexdigest(),
            "dhash": h,
            "is_new_screen": is_new,
            "closest_prior_frame": closest_id,
            "closest_hamming": closest_dist,
            "source": source,
            "input": str(action) if source != "boot" else None,
            "ticks": elapsed,
            "loading_ticks": extra,
            "stage_before": stage,
            "cue": cue[:240],
            "change": chg,
            "render_seconds": round(seconds, 2),
            "decision_seconds": 0.0,
            "controller": readbacks,
        }
        if virtual_ms is not None:
            row["virtual_ms"] = virtual_ms
        if strip_rel:
            row["strip"] = strip_rel
            row["burst_files"] = burst_rel
        if sample:
            row["sample"] = sample
        if new_errors:
            row["new_errors"] = new_errors
        if watch_config:
            row["watch_config"] = watch_config
        if event:
            row["lifecycle"] = event
        if requested is not None:
            row["requested_input"] = str(requested)
        if getattr(renderer, "disconnected_pads", None):
            row["disconnected_pads"] = sorted(renderer.disconnected_pads)
        if trip:
            row["watch_event"] = trip
        recording.append(row)
        seen_hashes.append((row_id, h))
        # Stuck hints compare the two screens where the agent decided what to do.
        if not sample:
            prev_thumb = thumb
            prev_hash = h
        unread = 0
        if row["controller"]:
            unread = sum(p["unread_bytes"] for p in row["controller"][-1]["pads"].values())
        return {
            "frame_id": row_id,
            "screen": str(directory / filename),
            "strip": str(directory / strip_rel) if strip_rel else None,
            "input": row["input"],
            **{k: row[k] for k in ("requested_input", "lifecycle") if k in row},
            "ticks": elapsed,
            "change": chg,
            "dhash": h,
            "is_new_screen": row["is_new_screen"],
            **({"sample": sample} if sample else {}),
            "closest_prior_frame": closest_id,
            "closest_hamming": closest_dist,
            "stuck_streak": stuck_streak,
            "pad_opened": bool(getattr(renderer, "pad_opened", False)),
            "unread_bytes": unread,
            "new_errors": new_errors,
            "loading_ticks": extra,
            "watch_event": trip,
        }

    def refresh(renderer):
        roster.refresh(trace["controller"], renderer)
        if hasattr(renderer, "rumble_summary"):
            trace["runtime"].update(renderer.rumble_summary())

    def take(renderer, action, source, *, cue="", stage=None, event=None):
        """Boot and probes require the exact screen after every input."""
        before = time.monotonic()
        extra = renderer.idle_ticks
        image = renderer.step(action, boot=source == "boot", step_id=len(rows), tick=elapsed)
        info = record(
            renderer,
            action,
            source,
            image,
            renderer.readbacks,
            time.monotonic() - before,
            extra=renderer.idle_ticks - extra,
            virtual_ms=getattr(renderer, "last_virtual_ms", None),
            cue=cue,
            stage=stage,
            event=event,
        )
        refresh(renderer)
        recording.save()
        return info

    def act(
        renderer,
        actions,
        source,
        *,
        stage=None,
        note="",
        each=False,
        burst=1,
        stop_on_change=False,
        stop_on_stall=False,
    ):
        """One unfreeze and one trace flush per call, even with a long controller sequence.

        --each asks for a freeze per command instead. All modes retain per-command readbacks.
        """
        results = []
        watch_config = None
        requested = actions
        if getattr(renderer, "disconnected_pads", None):
            actions = [renderer.effective_step(a) for a in requested]
        if source == "live":
            watches = trace.get("watches", []) if stage != "menu" else []
            if watches or stop_on_change or stop_on_stall:
                watch_config = {
                    "watches": watches,
                    "stop_on_change": stop_on_change,
                    "stop_on_stall": stop_on_stall,
                    "each": each,
                    "first": len(rows),
                    "revision": trace.get("watch_revision", 0),
                }
        batches = ([a] for a in actions) if each else (actions,)
        try:
            for group in batches:
                final_group = len(results) + len(group) == len(actions)
                for move, image, sample in stream(
                    renderer,
                    directory,
                    group,
                    tick=elapsed,
                    step_id=len(rows),
                    burst=burst if final_group else 1,
                    watching=source == "live" and stage != "menu",
                    continue_screen_watch=each and bool(results),
                    stop_on_change=stop_on_change,
                    stop_on_stall=stop_on_stall,
                ):
                    info = record(
                        renderer,
                        move.action,
                        source,
                        image,
                        move.readbacks,
                        move.seconds,
                        virtual_ms=getattr(move, "virtual_ms", None),
                        stage=stage,
                        cue=note if not results else "",
                        sample=sample,
                        trip=None if sample else renderer.film.trip,
                        watch_config=watch_config,
                        requested=requested[len(results)]
                        if actions[len(results)] != requested[len(results)]
                        else None,
                    )
                    results.append(info)
                if results[-1]["watch_event"]:
                    break
        finally:
            refresh(renderer)
            recording.save()
        return results

    renderer_ref = None
    srv: socket.socket | None = None
    try:
        with launch(
            game,
            directory,
            players=tokens,
            resolution=size,
            **({"cap_height": cap_height} if cap_height is not None else {}),
            **({"no_rumble": True} if cfg.get("no_rumble") else {}),
            no_audio=cfg.get("no_audio", False),
            no_virtual_clock=cfg.get("no_virtual_clock", False),
            save_seed=save_seed,
            save_export=directory / "save-snapshot",
        ) as renderer:
            renderer_ref = renderer
            if getattr(renderer, "clock_stats", None):
                trace["runtime"]["virtual_clock"] = renderer.clock_stats
                if replay_from and (note := virtual_clock.replay_note(base_trace, trace)):
                    trace["clock_note"] = note
            if getattr(renderer, "audio", None):
                trace["runtime"]["audio"] = {"captured": False, "driver": "pulse-null-sink", "recording": True}
            web_rt = getattr(renderer, "web_runtime", None)
            if web_rt:
                trace["runtime"]["web_runtime"] = web_rt.name
                trace["source"] = source_id(game, web_rt)
            roster.refresh(trace["controller"], renderer)
            boot_info = take(renderer, Step((), game.boot), "boot")
            last_info = boot_info
            renderer.start_film(directory)
            if branch_actions:
                for group in replay_groups(branch_actions, base_trace["frames"]):
                    if event := base_trace["frames"][len(rows)].get("lifecycle"):
                        last_info = take(
                            renderer, group[0], "branch", event=renderer.lifecycle(event)
                        )
                    else:
                        last_info = act(renderer, group, "branch")[-1]
                # The game runs in real time, so a long replay can end up somewhere else.
                source = base_trace["frames"][len(branch_actions)]
                distance = (
                    hamming(source["dhash"], last_info["dhash"]) if source.get("dhash") else 0
                )
                if source.get("sample"):
                    # The original run didn't freeze here. Its picture cannot verify exact drift.
                    trace["branch_reference"] = sample_label(source)
                elif distance > SAME_SCREEN_HAMMING:
                    trace["branch_drift"] = {
                        "distance": distance,
                        "expected": str(replay_from / source["file"]),
                    }
            recording.save()

            if sock_path.exists():
                sock_path.unlink()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(4)
            srv.setblocking(False)
            starting = False

            write_meta(
                ready=True,
                stopped=False,
                pad_opened=bool(renderer.pad_opened),
                branch_drift=trace.get("branch_drift"),
                branch_reference=trace.get("branch_reference"),
                dhash=last_info["dhash"],
                stats=recording.stats(),
            )
            last_activity = time.monotonic()

            while not stopping:
                if time.monotonic() - last_activity > idle_timeout:
                    break
                ready_socks, _, _ = select.select([srv], [], [], 0.25)
                if not ready_socks:
                    if renderer.proc and renderer.proc.poll() is not None:
                        break
                    continue
                conn, _ = srv.accept()
                with conn:
                    conn.settimeout(5.0)
                    raw = b""
                    while b"\n" not in raw:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        raw += chunk
                    if not raw:
                        continue
                    try:
                        req = json.loads(raw.split(b"\n", 1)[0].decode("utf-8"))
                        cmd = req.get("cmd")
                        if cmd == "status":
                            alive = bool(renderer.proc and renderer.proc.poll() is None)
                            resp = {
                                "ok": True,
                                "running": alive,
                                "session": str(directory),
                                "game": game.slug,
                                "title": game.title,
                                "kind": game.kind,
                                **{k: trace[k] for k in ("save_from", "snapshot") if k in trace},
                                "frame_id": rows[-1]["id"],
                                "screen": str(directory / rows[-1]["file"]),
                                "dhash": rows[-1].get("dhash"),
                                "ticks": elapsed,
                                "stuck_streak": stuck_streak,
                                "pad_opened": bool(renderer.pad_opened),
                                "runtime_errors": _extract_runtime_errors(directory / "game.log"),
                                "stats": recording.stats(),
                            }
                        elif cmd == "lifecycle":
                            request = lifecycle.normalize(req.get("event"), len(tokens))
                            try:
                                event = renderer.lifecycle(request)
                                last = take(renderer, Step((), 12), "lifecycle", event=event)
                            except (RuntimeError, OSError) as exc:
                                trace["error"] = str(exc) or type(exc).__name__
                                stopping = True
                                raise
                            resp = {
                                "ok": True,
                                **last,
                                "stats": recording.stats(),
                                "runtime_errors": _extract_runtime_errors(directory / "game.log"),
                            }
                            write_meta(
                                ready=True,
                                stopped=False,
                                pad_opened=bool(renderer.pad_opened),
                                dhash=last["dhash"],
                                stats=resp["stats"],
                            )
                        elif cmd == "act":
                            raw_cmds = req.get("commands") or []
                            if not raw_cmds:
                                raise ValueError("Provide at least one command (e.g. a:5:45)")
                            parsed = [game.validate(Step.parse(c), pad_count=len(tokens)) for c in raw_cmds]
                            note = str(req.get("note") or "")
                            stage = req.get("stage")
                            burst = max(1, min(12, int(req.get("burst") or 1)))
                            try:
                                step_results = act(
                                    renderer,
                                    parsed,
                                    "live",
                                    stage=stage,
                                    note=note,
                                    each=bool(req.get("each")),
                                    burst=burst,
                                    stop_on_change=bool(req.get("stop_on_change")),
                                    stop_on_stall=bool(req.get("stop_on_stall")),
                                )
                            except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                                # Some inputs may have reached the game without a verified record.
                                # Never accept another command on that unknown state.
                                trace["error"] = str(exc) or type(exc).__name__
                                stopping = True
                                raise
                            last = step_results[-1]
                            stats = recording.stats()
                            resp = {
                                "ok": True,
                                "dropped_commands": [str(s) for s in parsed[len(step_results) :]],
                                **{k: v for k, v in last.items() if k not in QUIET_KEYS},
                                "steps": [
                                    {k: s[k] for k in (*STEP_KEYS, "sample") if k in s}
                                    for s in step_results
                                ],
                                "new_errors": list(
                                    dict.fromkeys(
                                        error
                                        for step in step_results
                                        for error in step["new_errors"]
                                    )
                                ),
                                "live_seconds": stats["live_seconds"],
                            }
                            write_meta(
                                ready=True,
                                stopped=False,
                                pad_opened=bool(renderer.pad_opened),
                                dhash=last["dhash"],
                                stats=stats,
                            )
                        elif cmd == "probe":
                            pad = req.get("pad", 1)
                            if type(pad) is not int or not 1 <= pad <= len(tokens):
                                raise ValueError(f"Choose a pad from 1 to {len(tokens)}")
                            if pad in getattr(renderer, "disconnected_pads", ()):
                                raise ValueError(f"Reconnect pad {pad} before probing controls")
                            req_ctrls = req.get("controls")
                            if req_ctrls:
                                probe_list = [str(c).lower() for c in req_ctrls]
                            else:
                                probe_list = [c for c in PROBE_ORDER if c not in recording.controls_by_pad[str(pad)]]
                                if not probe_list:
                                    probe_list = list(PROBE_ORDER[:9])
                            hold = max(1, min(120, int(req.get("hold") or 6)))
                            rest = max(0, min(180, int(req.get("rest", 24))))
                            move_hold = max(1, min(180, int(req.get("move_hold") or 20)))
                            move_rest = max(0, min(120, int(req.get("move_rest", 10))))
                            stop_on_change = bool(req.get("stop_on_change", True))
                            base_hash = rows[-1]["dhash"]
                            start_fid = rows[-1]["id"]
                            sheet_items: list[tuple[str, Path]] = [
                                (f"#{start_fid:03} before", directory / rows[-1]["file"])
                            ]
                            results = []
                            transitioned_ctrl = None
                            probes = []
                            for ctrl in probe_list:
                                is_dir = ctrl in AXES or ctrl in ("up", "down", "left", "right")
                                step = Step(
                                    pads=((pad, (ctrl,)),),
                                    frames=move_hold if is_dir else hold,
                                    rest=move_rest if is_dir else rest,
                                )
                                probes.append((ctrl, game.validate(step, pad_count=len(tokens))))
                            for ctrl, action in probes:
                                info = take(
                                    renderer, action, "live", cue=f"probe {ctrl}", stage=req.get("stage")
                                )
                                dist = hamming(base_hash, info["dhash"])
                                transitioned = dist > SAME_SCREEN_HAMMING or (
                                    info["change"] is not None and info["change"] >= 0.04
                                )
                                entry = {
                                    "control": ctrl,
                                    "input": str(action),
                                    "frame_id": info["frame_id"],
                                    "change": info["change"],
                                    "hamming_from_start": dist,
                                    "transitioned": transitioned,
                                    "screen": info["screen"],
                                }
                                results.append(entry)
                                tag = "CHANGED" if transitioned else f"d={dist}"
                                sheet_items.append(
                                    (f"#{info['frame_id']:03} {ctrl} ({tag})", Path(info["screen"]))
                                )
                                if transitioned and stop_on_change:
                                    transitioned_ctrl = ctrl
                                    break
                            end_fid = rows[-1]["id"]
                            sheet_path = directory / "clips" / f"probe-{start_fid:03}-{end_fid:03}.png"
                            make_contact_sheet(
                                sheet_items,
                                sheet_path,
                                title=f"Control probe #{start_fid:03} -> #{end_fid:03}",
                                columns=min(4, len(sheet_items)),
                            )
                            resp = {
                                "ok": True,
                                "session": str(directory),
                                "frame_id": end_fid,
                                "screen": str(directory / rows[-1]["file"]),
                                "pad": pad,
                                "sheet": str(sheet_path),
                                "transitioned_control": transitioned_ctrl,
                                "results": results,
                                "stats": recording.stats(),
                            }
                            write_meta(
                                ready=True,
                                stopped=False,
                                pad_opened=bool(renderer.pad_opened),
                                dhash=rows[-1]["dhash"],
                                stats=resp["stats"],
                            )
                        elif cmd == "watch":
                            watches = renderer.film.watches
                            parsed = [Watch.parse(s, size=size) for s in req.get("specs") or []]
                            if req.get("clear"):
                                watches.clear()
                            for item in parsed:
                                watches[item.name] = item
                            renderer.film.forget()
                            trace["watches"] = [w.serializable() for w in watches.values()]
                            trace["watch_revision"] = trace.get("watch_revision", 0) + 1
                            recording.save()
                            resp = {
                                "ok": True,
                                "session": str(directory),
                                "watches": trace["watches"],
                            }
                        elif cmd == "stop":
                            stopping = True
                            resp = {"ok": True, "stopping": True, "session": str(directory)}
                        else:
                            resp = {"ok": False, "error": f"Unknown command {cmd!r}"}
                    except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                        resp = {"ok": False, "error": str(exc) or type(exc).__name__}
                    if resp.get("ok") and cmd in ("status", "act", "probe", "lifecycle"):
                        resp.update(session_status())
                    last_activity = time.monotonic()
                    with contextlib.suppress(OSError):
                        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        trace["state"] = "interrupted" if trace.get("error") else "complete"
    except BaseException as exc:
        trace["state"] = "interrupted"
        trace["error"] = str(exc)[:500] or type(exc).__name__
        write_meta(ready=False, stopped=True, error=trace["error"])
        raise
    finally:
        if srv:
            with contextlib.suppress(OSError):
                srv.close()
        if sock_path.exists():
            with contextlib.suppress(OSError):
                sock_path.unlink()
        if renderer_ref is not None:
            refresh(renderer_ref)
        if renderer_ref and getattr(renderer_ref, "frame_summary", None):
            trace["runtime"]["frame_summary"] = renderer_ref.frame_summary
        if renderer_ref and getattr(renderer_ref, "save_status", None):
            trace["save_export"] = renderer_ref.save_status
        trace["runtime"]["audio"] = audio.finish(directory, getattr(renderer_ref, "audio", None), rows)
        trace["runtime_errors"] = _extract_runtime_errors(directory / "game.log")
        write_json(directory / "trace.json", trace)
        if renderer_ref and renderer_ref.film:
            trace["film"] = {"fps": FILM_FPS, "pictures": renderer_ref.film.count}
            if renderer_ref.film.error:
                trace["film"]["error"] = renderer_ref.film.error
            try:
                made = finish(directory, elapsed)
                trace["film"]["file"] = made.name if made else None
            except (RuntimeError, ValueError, OSError) as exc:
                # The separate pictures stay in place, so clips still work.
                trace["film"]["error"] = str(exc)[:300]
            write_json(directory / "trace.json", trace)
        if rows:
            with contextlib.suppress(Exception):
                render(directory)
        write_meta(
            ready=False,
            stopped=True,
            state=trace["state"],
            frame_summary=trace["runtime"].get("frame_summary"),
            runtime_errors=trace["runtime_errors"],
            save_export=trace.get("save_export"),
            stats=recording.stats(),
            report=str(directory / "report.html") if (directory / "report.html").is_file() else None,
        )


def _cancel_start(proc):
    """Allow a timed-out launch to close its game, then reap any stuck subprocesses."""
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        proc.wait(timeout=25)
    except subprocess.TimeoutExpired:
        # The private compositor and game are separate process groups.
        from .runtime import _descendants, _import_console

        jail, *_ = _import_console()
        if proc.poll() is None:
            for pid in reversed(_descendants(proc.pid, jail.children)):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        proc.wait(timeout=5)


def start_session(
    target: str | Path,
    directory: Path,
    *,
    games_root: Path | None = None,
    slug: str | None = None,
    build_dir: Path | None = None,
    brief: str | None = None,
    controls: str | None = None,
    boot: int | None = None,
    build: bool = False,
    replay_from: Path | None = None,
    until: int | None = None,
    save_from: Path | None = None,
    players: int | str | None = None,
    resolution: str | tuple[int, int] | list[int] | None = None,
    cap_height: int | None = None,
    performance_mode: bool = False,
    no_rumble: bool = False,
    no_audio: bool = False,
    no_virtual_clock: bool = False,
    idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
) -> dict:
    """Launch a persistent frozen-between-turns Couchmix live session daemon."""
    directory = directory.resolve()
    if (directory / "trace.json").exists():
        raise ValueError(f"Session directory already contains a recording: {directory}")
    size, cap_height = display_options(resolution, cap_height, performance_mode)
    # Validate target (and optionally run build) synchronously so failures surface cleanly.
    game = load_game(
        target,
        games_root=games_root,
        slug=slug,
        build_dir=build_dir,
        brief=brief,
        controls=controls,
        boot=boot,
        build=build,
    )
    tokens = roster.parse(players, game)
    replay = None
    extra_time = 0
    if replay_from:
        replay = json.loads((replay_from / "trace.json").read_text())
        previous = replay.get("runtime") or {}
        size, cap_height = display_options(resolution, cap_height, recorded=previous)
        no_rumble = no_rumble or (previous.get("rumble") or {}).get("enabled") is False
        inherited = roster.signature(replay)
        if players is not None and tokens != inherited:
            raise ValueError("Replay must use the same players in the same order")
        tokens = roster.parse(roster.selector(inherited), game)
        rows = replay["frames"]
        # Pin the input boundary even if another player continues the source session.
        if until is None:
            until = len(rows) - 1
        if not 0 <= until < len(rows):
            raise ValueError(f"--until must be between 0 and {len(rows) - 1}")
        extra_time = 1.5 * rows[until]["ticks"] / FPS + 0.5 * until
        extra_time += sum(
            lifecycle.normalize(r["lifecycle"], len(tokens)).get("seconds", 0)
            for r in rows[1 : until + 1]
            if r.get("lifecycle")
        )
    seed, provenance, saved_players = _resolve_seed(game, save_from, replay)
    if not replay and players is None and saved_players:
        tokens = roster.parse(roster.selector(saved_players), game)
    directory.mkdir(parents=True, exist_ok=True)
    sock_path = _socket_path(directory)
    cfg_path = directory / ".live-config.json"
    cfg = {
        "target": str(game.archive or game.repo),
        "players": list(tokens),
        "resolution": list(size),
        "directory": str(directory),
        "cap_height": cap_height,
        "no_rumble": no_rumble,
        "no_audio": no_audio,
        "no_virtual_clock": no_virtual_clock,
        "socket": str(sock_path),
        "slug": game.slug,
        "build_dir": str(game.app_root) if not game.archive else None,
        "brief": brief,
        "controls": controls,
        "boot": boot,
        "replay_from": str(replay_from.resolve()) if replay_from else None,
        "until": until,
        "save_seed": str(seed) if seed else None,
        **provenance,
        "idle_timeout": idle_timeout,
    }
    write_json(cfg_path, cfg)

    daemon_log = directory / "daemon.log"
    with daemon_log.open("wb") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-m", "playtester.live", "--serve", str(cfg_path)],
            # MCP clients often launch the server from the game or a scratch directory.
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    meta_path = directory / "live.json"
    deadline = time.monotonic() + 120.0 + extra_time
    while time.monotonic() < deadline:
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text())
            except ValueError:
                meta = {}
            if meta.get("ready"):
                return {
                    "ok": True,
                    "session": str(directory),
                    "pid": meta["pid"],
                    "game": meta["game"],
                    "title": meta["title"],
                    "kind": meta["kind"],
                    "resolution": meta.get("resolution", list(size)),
                    "frame_id": meta["frame_id"],
                    "screen": meta["screen"],
                    "dhash": meta.get("dhash"),
                    "pad_opened": meta.get("pad_opened", False),
                    "branch_drift": meta.get("branch_drift"),
                    "branch_reference": meta.get("branch_reference"),
                    **{k: meta[k] for k in SESSION_KEYS if k in meta},
                    **provenance,
                    "stats": meta.get("stats", {}),
                }
            if meta.get("error"):
                raise RuntimeError(f"Live session failed to start: {meta['error']}")
        if proc.poll() is not None:
            detail = daemon_log.read_text(errors="replace")[-800:].strip()
            raise RuntimeError(
                f"Live session daemon exited early (code {proc.returncode}): {detail}"
            )
        time.sleep(0.15)
    _cancel_start(proc)
    raise TimeoutError(f"Timed out waiting for live Couchmix session in {directory}")


def act_session(
    directory: Path,
    commands: list[str],
    *,
    note: str = "",
    stage: str | None = None,
    burst: int = 1,
    each: bool = False,
    stop_on_change: bool = False,
    stop_on_stall: bool = False,
) -> dict:
    meta = _read_meta(directory)
    sock = Path(meta["socket"])
    if not sock.exists():
        raise RuntimeError(f"Live session at {directory} is not running")
    resp = _send_rpc(
        sock,
        {
            "cmd": "act",
            "commands": list(commands),
            "note": note,
            "stage": stage,
            "burst": burst,
            "each": each,
            "stop_on_change": stop_on_change,
            "stop_on_stall": stop_on_stall,
        },
        timeout=180.0 + sum(Step.parse(c).ticks for c in commands) / FPS,
    )
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error", "Live action failed"))
    if each:
        ids = [s["frame_id"] for s in resp["steps"]]
        out = directory / "clips" / f"each-{ids[0]:03}-{ids[-1]:03}.png"
        resp["sheet"] = sheet_session(directory, frames=ids, out_path=out)["sheet"]
    return resp


def probe_session(
    directory: Path,
    *,
    controls: list[str] | None = None,
    pad: int = 1,
    stage: str | None = None,
    hold: int = 6,
    rest: int = 24,
    move_hold: int = 20,
    move_rest: int = 10,
    stop_on_change: bool = True,
) -> dict:
    meta = _read_meta(directory)
    sock = Path(meta["socket"])
    if not sock.exists():
        raise RuntimeError(f"Live session at {directory} is not running")
    resp = _send_rpc(
        sock,
        {
            "cmd": "probe",
            "pad": pad,
            "controls": controls,
            "stage": stage,
            "hold": hold,
            "rest": rest,
            "move_hold": move_hold,
            "move_rest": move_rest,
            "stop_on_change": stop_on_change,
        },
        timeout=240.0,
    )
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error", "Control probe failed"))
    return resp


def lifecycle_session(directory: Path, event: dict) -> dict:
    meta = _read_meta(directory)
    request = lifecycle.normalize(event, len(meta.get("players") or [1]))
    result = _send_rpc(
        Path(meta["socket"]),
        {"cmd": "lifecycle", "event": request},
        timeout=180 + request.get("seconds", 0),
    )
    if not result.get("ok"):
        raise RuntimeError(result.get("error", "Console event failed"))
    return result


def watch_session(directory: Path, specs: list[str] | None = None, *, clear: bool = False) -> dict:
    """Mark screen boxes (usually health or lives) whose change should end an action early."""
    meta = _read_meta(directory)
    size = parse_resolution(meta.get("resolution"))
    for spec in specs or ():
        Watch.parse(spec, size=size)
    sock = Path(meta["socket"])
    if not sock.exists():
        raise RuntimeError(f"Live session at {directory} is not running")
    resp = _send_rpc(sock, {"cmd": "watch", "specs": list(specs or ()), "clear": clear})
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error", "Could not set watches"))
    return resp


def status_session(directory: Path) -> dict:
    meta = _read_meta(directory)
    sock = Path(meta["socket"])
    if sock.exists() and _pid_alive(meta.get("pid")):
        try:
            result = _send_rpc(sock, {"cmd": "status"}, timeout=15.0)
            if result.get("ok") and "resolution" not in result:
                result["resolution"] = list(parse_resolution(meta.get("resolution")))
            return result
        except OSError:
            pass
    return {
        "ok": True,
        "running": False,
        "session": str(directory.resolve()),
        "game": meta.get("game"),
        "title": meta.get("title"),
        "state": meta.get("state", "stopped"),
        "resolution": list(parse_resolution(meta.get("resolution"))),
        **{k: meta[k] for k in ("save_from", "snapshot", *SESSION_KEYS) if k in meta},
        "frame_id": meta.get("frame_id"),
        "screen": meta.get("screen"),
        "frame_summary": meta.get("frame_summary"),
        "runtime_errors": meta.get("runtime_errors", []),
        "save_export": meta.get("save_export"),
        "stats": meta.get("stats", {}),
        "report": meta.get("report"),
    }


def stop_session(directory: Path) -> dict:
    meta = _read_meta(directory)
    sock = Path(meta["socket"])
    pid = meta.get("pid")
    if sock.exists():
        with contextlib.suppress(OSError):
            _send_rpc(sock, {"cmd": "stop"}, timeout=15.0)
    # Encoding the film of a long session takes a while. Killing it would lose the film.
    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        # An exited daemon still looks alive to the process that started it, so go by its last word.
        if _read_meta(directory).get("stopped") or not _pid_alive(pid):
            break
        time.sleep(0.15)
    if _pid_alive(pid) and not _read_meta(directory).get("stopped"):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        time.sleep(0.5)
    return status_session(directory)


def sheet_session(
    directory: Path,
    *,
    frames: list[int] | None = None,
    novel_only: bool = False,
    out_path: Path | None = None,
    columns: int = 3,
) -> dict:
    """Build a contact sheet PNG from any recorded session (running or stopped)."""
    directory = directory.resolve()
    trace = json.loads((directory / "trace.json").read_text())
    rows = trace.get("frames", [])
    if not rows:
        raise ValueError(f"No frames recorded in {directory}")
    if frames is not None:
        wanted = set(frames)
        selected = [r for r in rows if r["id"] in wanted]
    elif novel_only:
        selected = []
        clusters = ScreenClusters()
        for r in rows:
            h = r.get("dhash")
            if not h:
                with Image.open(directory / r["file"]) as img:
                    h = dhash(img)
            if clusters.add(h):
                selected.append(r)
    else:
        selected = rows
    if not selected:
        raise ValueError("No matching frames selected for contact sheet")
    items = [
        (f"#{r['id']:03} {sample_label(r)} {r.get('input') or 'boot'}", directory / r["file"])
        for r in selected
    ]
    dest = out_path or (directory / "clips" / f"sheet-{selected[0]['id']:03}-{selected[-1]['id']:03}.png")
    make_contact_sheet(
        items,
        dest,
        title=f"{trace['game']['title']} · {directory.name} ({len(selected)} screens)",
        columns=columns,
    )
    return {
        "ok": True,
        "sheet": str(dest.resolve()),
        "frames": [r["id"] for r in selected],
        "count": len(selected),
    }


def strip_session(
    directory: Path,
    start: int,
    end: int,
    *,
    count: int = 9,
    out_path: Path | None = None,
) -> dict:
    """Lay out film from frame `start` to frame `end`, so motion can be judged from one picture."""
    directory = directory.resolve()
    rows = json.loads((directory / "trace.json").read_text())["frames"]
    if not 0 <= start < end < len(rows):
        raise ValueError(f"Use 0 <= from < to <= {len(rows) - 1}")
    out = out_path or directory / "clips" / f"strip-{start:03}-{end:03}.png"
    inputs = " ".join(r["input"] or "" for r in rows[start + 1 : end + 1])
    title = f"{directory.name} #{start:03}-#{end:03} {inputs}"
    film_strip(directory, rows[start]["ticks"], rows[end]["ticks"], out, count=count, title=title)
    camp = next((p for p in directory.parents if (p / "campaign.json").is_file()), None)
    if camp and not out.resolve().is_relative_to(camp):
        return {"ok": True, "strip": str(out.resolve()), "from": start, "to": end}
    # Campaigns check that motion was judged from real film, whatever the file is called.
    log = directory / "strips.json"
    made = json.loads(log.read_text()) if log.is_file() else {}
    made[hashlib.sha256(out.read_bytes()).hexdigest()] = [start, end]
    write_json(log, made)
    return {"ok": True, "strip": str(out.resolve()), "from": start, "to": end}


def crop_session(
    source: Path,
    box: tuple[int, int, int, int],
    *,
    out_path: Path | None = None,
    scale: int = 2,
) -> dict:
    source = source.resolve()
    if not source.is_file():
        raise ValueError(f"Image not found: {source}")
    l, t, r, b = box
    dest = out_path or source.with_name(f"{source.stem}-crop-{l}_{t}_{r}_{b}.png")
    crop_image(source, box, dest, scale=scale)
    return {"ok": True, "crop": str(dest.resolve()), "box": [l, t, r, b], "scale": scale}


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(prog="playtester.live")
    p.add_argument("--serve", type=Path, required=True)
    args = p.parse_args(argv)
    _serve(args.serve)


if __name__ == "__main__":
    main()
