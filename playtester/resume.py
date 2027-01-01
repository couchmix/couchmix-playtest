"""Return to a running game, or carry its save into a new recorded session."""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
from itertools import count
from pathlib import Path

from . import live, roster, runtime, state, virtual_clock
from .game import display_options, parse_resolution


def has_save(directory: Path, name: str) -> bool:
    """A game can leave empty save folders, or keep its progress in the shared profile."""
    root = directory.resolve() / "sessions"
    snapshot = root / name / "save-snapshot"
    if not snapshot.is_relative_to(root) or snapshot.resolve() != snapshot:
        return False
    try:
        return runtime.validate_save_tree(snapshot)
    except (ValueError, OSError):
        return False


def _on_line(root: Path, traces: dict, name: str, checkpoint: str | None) -> bool:
    """Follow save parents to the checkpoint, or to the start of an unpinned save line."""
    seen = set()
    while name != checkpoint:
        if name in seen or name not in traces:
            return False
        parent = traces[name].get("save_from")
        named = traces[name].get("snapshot") and not (parent and Path(parent).is_relative_to(root))
        if named or traces[name].get("branched_from"):
            # A named branch or replay is a detour. Explicitly loading its save
            # starts a new line, but cannot connect it to a pin before the fork.
            return checkpoint is None and bool(seen)
        seen.add(name)
        if not parent or not Path(parent).is_relative_to(root):
            return not checkpoint
        name = Path(parent).relative_to(root).as_posix()
        if name not in traces:
            name = name.removesuffix("/save-snapshot")
    return True


def _require_save(directory: Path, session: str) -> str:
    if Path(session).is_absolute() or ".." in Path(session).parts:
        raise ValueError("Choose a session name inside this campaign")
    slug = state.load(directory, "campaign", {})["game"]["slug"]
    name = state.session_name(directory, session)
    trace = state.read_trace(directory, name)
    if (
        trace.get("mode") != "live"
        or trace.get("game", {}).get("slug") != slug
        or trace.get("state") == "running"
        or trace.get("save_export", {}).get("clean") is False
        or not has_save(directory, name)
    ):
        raise ValueError(
            f"No usable {slug} save in {name}. Choose a stopped live session with save data"
        )
    return name


@state.transaction
def checkpoint(directory: Path, session: str, note: str) -> dict:
    """Keep this save and its descendants as the default across unrelated detours."""
    state.need_current(directory)
    name = _require_save(directory, session)
    if state.read_trace(directory, name).get("corrupt_save"):
        raise ValueError("A corrupt-save branch cannot be a checkpoint. Use --save-from explicitly")
    notebook = state.load(directory, "notebook", {})
    pin = {"session": name, "note": state.required(note, "where to pick up play")}
    notebook["checkpoint"] = pin
    state.save(directory, "notebook", notebook)
    return {"ok": True, "checkpoint": pin}


def plan(
    directory: Path,
    sessions: list[tuple[str, dict]],
    running: list[str],
    *,
    save_from: str | None = None,
    fresh: bool = False,
    players: int | str | None = None,
    resolution=None,
    cap_height=None,
) -> dict:
    """Use the same choice in the campaign briefing and at the point of launch."""
    if fresh and save_from is not None:
        raise ValueError("Choose either --fresh or --save-from")
    directory = directory.resolve()
    root = directory / "sessions"
    campaign = state.load(directory, "campaign", {})
    slug = campaign["game"]["slug"]
    traces = {
        name: trace
        for name, trace in sessions
        if trace.get("mode") == "live" and trace.get("game", {}).get("slug") == slug
    }

    # Session creation times only have second precision. Parallel players can tie.
    def recorded(name):
        path = root / name / "trace.json"
        return traces[name].get("created", ""), path.stat().st_mtime_ns

    # Corruption probes stay off the main route, even if the game repaired or
    # replaced its files. An explicit --save-from can still examine that result.
    clean = [name for name, trace in traces.items() if not trace.get("corrupt_save")]
    newest = sorted(clean, key=recorded, reverse=True)
    pin = (state.load(directory, "notebook", {}).get("checkpoint") or {}).get("session")
    if pin in traces and traces[pin].get("corrupt_save"):
        pin = None
    main = roster.signature(traces[pin]) if pin in traces else roster.default(campaign)
    requested = roster.parse(players, campaign["game"]) if players is not None else main
    size = parse_resolution(resolution) if resolution is not None else None
    active = [name for name in newest if name in running]
    if active:
        if fresh or save_from is not None:
            raise ValueError(f"Stop {', '.join(active)} with live stop before switching saves")
        matching = [name for name in active if roster.signature(traces[name]) == requested]
        if not matching:
            reason = (
                f"Different players in {', '.join(active)}. Use live act there, or live stop before "
                f"resuming with --players {roster.selector(requested)}."
            )
            if players is not None:
                raise ValueError(reason)
            return {"action": "choose", "session": None, "running": active, "reason": reason}
        active = matching
        if size is not None:
            matching = [
                name
                for name in active
                if parse_resolution((traces[name].get("runtime") or {}).get("resolution")) == size
            ]
            if not matching:
                raise ValueError(
                    f"No running session for these players at resolution {size[0]}x{size[1]}. "
                    f"Use live stop on {', '.join(active)} before changing resolution."
                )
            active = matching
        if cap_height is not None:
            matching = [
                name
                for name in active
                if (traces[name].get("runtime") or {}).get("cap_height") == cap_height
            ]
            if not matching:
                raise ValueError(
                    f"Use live stop on {', '.join(active)} before changing the render cap"
                )
            active = matching
        if len(active) > 1:
            on_line = [name for name in active if _on_line(root, traces, name, pin)]
            if len(on_line) != 1:
                return {
                    "action": "choose",
                    "session": None,
                    "running": active,
                    "reason": f"Multiple sessions running. Use live act on one of {', '.join(active)}.",
                }
            active = on_line
        return {"action": "attach", "session": active[0], "reason": "Continue the running game."}
    if fresh:
        return {"action": "fresh", "session": None, "reason": "A fresh start was requested."}
    if save_from is not None:
        name = _require_save(directory, save_from)
        return {"action": "save", "session": name, "reason": "Use the selected save."}

    if not pin and not sessions and not any(root.rglob("trace.json")):
        return {"action": "fresh", "session": None, "reason": "No sessions have been recorded."}
    for name in newest:
        if (
            roster.signature(traces[name]) == requested
            and traces[name].get("state") != "running"
            and traces[name].get("save_export", {}).get("clean") is not False
            and _on_line(root, traces, name, pin)
            and has_save(directory, name)
        ):
            line = f" on the save line from {pin}" if pin else ""
            return {
                "action": "save",
                "session": name,
                "reason": f"Latest usable save{line}. Verify progress on screen after loading.",
            }
    what = f" from checkpoint {pin}" if pin else ""
    return {
        "action": "choose",
        "session": None,
        "reason": f"No usable save{what}. Choose --save-from NAME, replay earlier inputs with "
        "live start --replay-from, or use --fresh to start over.",
    }


@state.transaction
def _clear_stop(directory: Path, stopped: dict | None):
    """A successful launch must not clear a newer stop recorded while it booted."""
    campaign = state.load(directory, "campaign", {})
    if campaign.get("phase") == "stopped-early" and campaign.get("stopped") == stopped:
        previous = campaign.get("stopped", {}).get("previous")
        phase = previous if previous in ("cold-start", "critique", "confirm") else "deep-explore"
        state.set_phase(directory, campaign, phase)
        campaign["updated"] = state.now()
        state.save(directory, "campaign", campaign)


def _running(root: Path, sessions: list[tuple[str, dict]], slug: str) -> dict:
    running = {}
    for name, trace in sessions:
        folder = root / name
        if (
            trace.get("state") == "running"
            and trace.get("game", {}).get("slug") == slug
            and (folder / "live.json").is_file()
        ):
            status = live.status_session(folder)
            if status.get("running"):
                if status.get("session") != str(folder) or status.get("game") != slug:
                    raise ValueError(f"The running game doesn't match session {name}")
                running[name] = status
    return running


def reserve(root: Path) -> Path:
    if root.is_symlink():
        raise ValueError("Expected sessions inside this campaign")
    for index in count(1):
        destination = root / f"session-{index:02}"
        try:
            destination.mkdir(parents=True)
        except FileExistsError:
            continue
        return destination


def start(
    game: dict,
    destination: Path,
    save_from: Path | None,
    *,
    players=None,
    resolution=None,
    cap_height=None,
    no_rumble=False,
    no_audio=False,
    no_virtual_clock=False,
) -> dict:
    """Use the same build and isolated save handling for resumes and named branches."""
    return live.start_session(
        game.get("archive") or game["repo"],
        destination,
        slug=game["slug"],
        build_dir=None if game.get("archive") else Path(game["app_root"]),
        save_from=save_from,
        **({"players": players} if players is not None else {}),
        **({"resolution": resolution} if resolution is not None else {}),
        **({"cap_height": cap_height} if cap_height is not None else {}),
        **({"no_rumble": True} if no_rumble else {}),
        **({"no_audio": True} if no_audio else {}),
        **({"no_virtual_clock": True} if no_virtual_clock else {}),
    )


@contextmanager
def session_lock(directory: Path):
    """Serialize session selection, capture and startup, without blocking campaign notes."""
    with state.locked(directory) as folder:
        state.need_current(folder)
    # Another resume must see the daemon after startup. Notebook and report updates
    # can proceed while the game boots. Never wait for this lock under state.locked.
    with (folder / ".resume.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield folder


def resume(
    directory: Path,
    *,
    save_from: str | None = None,
    fresh: bool = False,
    players=None,
    resolution=None,
    cap_height=None,
    performance_mode=False,
    no_rumble=False,
    no_audio=False,
    no_virtual_clock=False,
) -> dict:
    """Reattach without sending input, or reserve and launch one new session."""
    if cap_height is not None or performance_mode:
        resolution, cap_height = display_options(resolution, cap_height, performance_mode)
    with session_lock(directory) as folder:
        with state.locked(folder):
            campaign = state.load(folder, "campaign", {})
            game = campaign["game"]
            root = folder / "sessions"
            if root.is_symlink():
                raise ValueError("Expected sessions inside this campaign")
            sessions = state.sessions(folder)
            running = _running(root, sessions, game["slug"])
            choice = plan(
                folder,
                sessions,
                list(running),
                save_from=save_from,
                fresh=fresh,
                players=players,
                resolution=resolution,
                cap_height=cap_height,
            )
            if choice["action"] == "choose":
                raise ValueError(choice["reason"])
            name = choice["session"]

        if choice["action"] == "attach":
            result = running[name]
            active = state.read_trace(folder, name).get("runtime") or {}
            if no_rumble and (active.get("rumble") or {}).get("enabled", True):
                raise ValueError(f"Stop {name} before changing rumble")
            if not virtual_clock.enabled(no_virtual_clock) and (active.get("virtual_clock") or {}).get("enabled"):
                raise ValueError(
                    f"This session uses a virtual clock. Stop {name} with live stop before resuming with --no-virtual-clock"
                )
            if no_audio and (active.get("audio") or {}).get("recording"):
                raise ValueError(
                    f"This session is recording audio. Stop {name} with live stop before resuming with --no-audio"
                )
            if (
                resolution is not None
                and "resolution" in result
                and (parse_resolution(result["resolution"]) != parse_resolution(resolution))
            ):
                raise ValueError(f"The running resolution doesn't match the recording for {name}")
        else:
            if (
                not name
                and players is None
                and roster.default(campaign) != roster.parse(None, game)
            ):
                players = roster.selector(roster.default(campaign))
            result = start(
                game,
                reserve(root),
                root / name if name else None,
                players=players,
                resolution=resolution,
                cap_height=cap_height,
                no_rumble=no_rumble,
                no_audio=no_audio,
                no_virtual_clock=no_virtual_clock,
            )
        if campaign.get("phase") == "stopped-early":
            _clear_stop(folder, campaign.get("stopped"))
        return {**result, "resume": choice}
