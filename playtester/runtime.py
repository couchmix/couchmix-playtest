"""Universal Couchmix runtime.

Launches any Couchmix game (native or web, regardless of engine) exclusively
through Couchmix's own console stack: manifest validation, bubblewrap + seccomp
jail, Wayland security context + couchmix-wlproxy, Couchmix's web runtime (for
web games), labwc headless compositor, grim screenshot capture, and
couchmix-input's dev_input sockets.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageStat

from . import audio, lifecycle, roster, virtual_clock
from .film import Filmer
from .game import FPS, HEIGHT, WIDTH, Game, Step, parse_resolution
from .proxy import CONSOLE, RUNTIME, Proxy, awaiting_read

WEB_RUNTIME_CACHE = Path.home() / ".cache/couchmix/runtimes/web"
SYSTEM_SITE = "/usr/lib/python3/dist-packages"
DEFAULT_SETTLE_MAX_S = 20.0


def _import_console():
    """Import Couchmix's console modules (and system python3-seccomp if in a venv)."""
    if SYSTEM_SITE not in sys.path and Path(SYSTEM_SITE).is_dir():
        sys.path.append(SYSTEM_SITE)
    console_str = str(CONSOLE)
    if console_str not in sys.path:
        sys.path.insert(0, console_str)
    from library import github, web_runtime
    from runner import jail, manifest
    from supervisor.sessions import Session

    return jail, manifest, Session, github, web_runtime


def ensure_web_runtime() -> Path:
    """Return Couchmix's pinned web runtime, installing and verifying it on demand."""
    _, _, _, github, web_runtime = _import_console()
    existing = web_runtime.installed(WEB_RUNTIME_CACHE)
    if existing:
        return existing
    WEB_RUNTIME_CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="couchmix-webrt-meta-") as meta:
        client = github.GitHub(Path(meta))
        return web_runtime.ensure(WEB_RUNTIME_CACHE, client)


def _extra_lib_dir() -> Path | None:
    """Provide libsdl2 for couchmix-web's pads helper when not installed on the host."""
    lib = RUNTIME / "lib"
    if (lib / "libSDL2-2.0.so.0").is_file():
        return lib.resolve()
    return None


def _descendants(root_pid: int, children_fn, *, stop=False) -> list[int]:
    out = []
    stack = [root_pid]
    seen = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        out.append(pid)
        if stop:
            # Helpers can start their own process groups. Stop each parent
            # before walking its children, including those born on workers.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGSTOP)
        stack.extend(children_fn(pid))
        # Linux reports children per task. The jail helper reads the leader.
        root = f"/proc/{pid}/task"
        with contextlib.suppress(OSError):
            for tid in os.listdir(root):
                if tid != str(pid):
                    with contextlib.suppress(OSError), open(f"{root}/{tid}/children") as children:
                        stack.extend(int(child) for child in children.read().split())
    return out


def _signal_tree(root_pid: int, sig: int, children_fn, *, pids=None) -> list[int]:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(root_pid, sig)
    if sig == signal.SIGSTOP:
        return _descendants(root_pid, children_fn, stop=True)
    if pids is None:
        pids = _descendants(root_pid, children_fn)
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)
    return pids


def _wait_tree_stopped(root_pid, children_fn, pids, deadline):
    # SIGSTOP is asynchronous. A worker can fork after its children were
    # listed. Recheck the tree once all known parents have actually stopped.
    while (remaining := deadline - time.monotonic()) > 0:
        if not virtual_clock.wait_stopped(pids, timeout=remaining):
            return False
        observed = _descendants(root_pid, children_fn, stop=True)
        if set(observed).issubset(pids):
            return time.monotonic() <= deadline
        pids = observed
    return False


def _source_files(app_root: Path, man_bytes: bytes) -> dict[str, str | bytes]:
    """Build Couchmix's manifest inventory, resolving internal symlinks safely."""
    files: dict[str, str | bytes] = {"couchmix.json": man_bytes}
    for path in app_root.rglob("*"):
        if path.name in (".git", "__pycache__", ".DS_Store"):
            continue
        if path.is_symlink():
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if not resolved.is_relative_to(app_root) or not resolved.is_file():
                continue
            rel = path.relative_to(app_root).as_posix()
            if rel != "couchmix.json":
                files[rel] = str(resolved)
        elif path.is_file():
            rel = path.relative_to(app_root).as_posix()
            if rel != "couchmix.json":
                files[rel] = str(path)
    return files


def _extract_archive(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:*") as tar:
        tar.extractall(dest, filter="data")
    if (dest / "couchmix.json").is_file():
        return dest
    children = [p for p in dest.iterdir() if p.is_dir()]
    if len(children) == 1 and (children[0] / "couchmix.json").is_file():
        return children[0]
    raise RuntimeError(f"Archive {archive} does not contain a root couchmix.json")


def save_parts(root: Path) -> list[Path]:
    """The only durable trees. Keep the historical save/shared order for old hashes."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Expected a save directory, not a link or missing path: {root}")
    parts = [root / "save"]
    shared = root / "shared"
    if shared.exists() or shared.is_symlink():
        parts.append(shared)
    profiles = root / "profiles"
    if profiles.is_symlink() or (profiles.exists() and not profiles.is_dir()):
        raise ValueError("Expected a regular profiles directory, not a link or file")
    if profiles.is_dir():
        for path in sorted(profiles.iterdir()):
            if path.name not in roster.PROFILES[1:]:
                raise ValueError(f"Unknown household profile: {path.name}")
            parts.append(path)
    for path in parts:
        if path.is_symlink() or not path.is_dir():
            raise ValueError(f"Expected a regular save directory: {path}")
    return parts


def copy_saves(root: Path, destination: Path):
    validate_save_tree(root)
    for part in save_parts(root):
        shutil.copytree(part, destination / part.relative_to(root), symlinks=True)
    validate_save_tree(destination)


def validate_save_tree(root: Path, *, strip_shader_links=False) -> bool:
    """Check the game-writable directories without following links. Return whether populated."""
    populated = False
    pending = save_parts(root)
    while pending:
        folder = pending.pop()
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"Expected a regular save directory: {folder}")
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    populated = True
                elif strip_shader_links and entry.is_symlink():
                    # Godot launchers link their two caches into the jail. Drop only
                    # those raw targets in the disposable tree after the game exits.
                    target = Path(os.readlink(entry.path))
                    if entry.name not in ("shader_cache", "vulkan") or target != Path(
                        "/var/cache/shaders/godot", entry.name
                    ):
                        raise ValueError(f"Save contains a link or special file: {entry.path}")
                    os.unlink(entry.path)
                else:
                    raise ValueError(f"Save contains a link or special file: {entry.path}")
    return populated


@dataclass
class ExecutedStep:
    """One command as delivered, including any early stop during its hold or release."""

    action: Step
    readbacks: list[dict]
    seconds: float
    virtual_ms: float = 0.0


def _moving(keys: tuple[str, ...] | dict[int, tuple[str, ...]]) -> bool:
    if isinstance(keys, dict):
        return any(_moving(chord) for chord in keys.values())
    return any(
        key.partition("@")[0].split("-")[-1] in ("left", "right", "up", "down") for key in keys
    )


def _isolate_input(argv: list[str]):
    """Keep the jail's private /dev but omit the console's physical controller clones."""
    # Jail uses --dir on development hosts and --dev-bind on consoles. Binding
    # event0 alone over the latter would leave the other real pads visible.
    for i in range(argv.index("--remount-ro")):
        if argv[i] == "--dev-bind" and argv[i + 2] == "/dev/input":
            argv[i : i + 3] = ["--dir", "/dev/input"]
            break


class CouchmixRuntime:
    """Runs any Couchmix game in Couchmix's sandboxed Wayland + input stack."""

    def __init__(
        self,
        game: Game,
        directory: Path,
        work: Path,
        proxy: Proxy,
        *,
        players: tuple[str, ...] | None = None,
        save_seed: Path | None = None,
        save_export: Path | None = None,
        resolution: tuple[int, int] = (WIDTH, HEIGHT),
        cap_height: int | None = None,
        no_audio: bool = False,
        no_rumble: bool = False,
        no_virtual_clock: bool = False,
    ):
        self.game = game
        self.no_audio = no_audio
        self.cap_height = cap_height
        self.no_rumble = no_rumble
        self._final_rumble: dict | None = None
        self.audio: audio.Capture | None = None
        self.clock: virtual_clock.VirtualClock | None = None
        self.clock_stats = {
            "enabled": virtual_clock.enabled(no_virtual_clock),
            "frozen_ms": 0.0,
            "stop_wait_ms": 0.0,
            "stop_timeouts": 0,
            "pauses": 0,
            "clocks": ["monotonic", "monotonic_raw", "boottime"],
            "caveat": (
                "frozen_ms measures process stop time, including suspends where engine clocks advance. "
                "Date.now(), CLOCK_REALTIME and display refresh can differ from nominal ticks / 60."
            ),
        }
        self._frozen_at = None
        self.last_virtual_ms = None
        self.width, self.height = parse_resolution(resolution)
        self.directory = directory
        self.work = work
        self.proxy = proxy
        self.save_seed = save_seed
        self.save_export = save_export
        self.save_status = {"clean": False, "reason": "The session did not finish exporting saves"}
        self.tokens = players if players is not None else roster.parse(None, game)
        self.players = []
        self.seeded_profiles = {}
        self.log = directory / "game.log"
        self.labwc_log = work / "labwc.log"
        self.labwc: subprocess.Popen | None = None
        self.proc: subprocess.Popen | None = None
        self.jail = None
        self.notify = None
        self.children_fn = None
        self.wl_env: dict[str, str] = {}
        self.web_runtime: Path | None = None
        self.frozen = False
        self.ticks = 0
        self.idle_ticks = 0
        self.readbacks: list[dict] = []
        self.burst_frames: list[tuple[float, Image.Image]] = []
        self.film: Filmer | None = None
        # What was really held, which is shorter than the request when a watch fires.
        self.last_action: Step | None = None
        self.last_image: Image.Image | None = None
        self.frame_summary: dict | None = None

    @property
    def pad_opened(self):
        return any(self.proxy.pads_opened.values())

    @property
    def disconnected_pads(self) -> frozenset[int]:
        pads = getattr(self.proxy, "disconnected_pads", None)
        return frozenset(pads) if isinstance(pads, set | frozenset) else frozenset()

    def effective_step(self, step: Step) -> Step:
        """Expand all= and validate every requested chord before silencing absent pads."""
        step = self.game.validate(step, pad_count=len(self.tokens))
        lost = self.disconnected_pads
        if not lost:
            return step
        return replace(step, pads=tuple(item for item in step.pads if item[0] not in lost))

    def _rumble_control(self, command: bytes):
        control = getattr(self.proxy, "rumble_control", None)
        if control and not self.no_rumble:
            control(command)

    def rumble_summary(self) -> dict:
        if self._final_rumble is not None:
            return self._final_rumble
        summarize = getattr(self.proxy, "rumble_summary", None)
        report = summarize() if summarize else None
        if isinstance(report, dict):
            return report
        return {
            "rumble": {"enabled": not self.no_rumble, "available": False},
            "rumble_events": [],
        }

    def _start_compositor(self):
        for tool in ("labwc", "grim", "wlr-randr", "bwrap"):
            if not shutil.which(tool):
                raise RuntimeError(f"Couchmix universal runtime requires {tool} on PATH")
        rc = CONSOLE / "setup/labwc/rc.xml"
        if not rc.is_file():
            raise RuntimeError(f"Missing Couchmix labwc config at {rc}")
        rt = self.work / "xdg-runtime"
        rt.mkdir(mode=0o700)
        cfg = self.work / "labwc-cfg"
        cfg.mkdir()
        shutil.copy(rc, cfg / "rc.xml")
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "LANG",
                "LC_ALL",
                "LC_CTYPE",
                "VK_DRIVER_FILES",
                "DRI_PRIME",
                "VK_ICD_FILENAMES",
            }
        }
        env.update(
            HOME=str(self.work / "compositor-home"),
            XDG_RUNTIME_DIR=str(rt),
            XDG_CONFIG_HOME=str(cfg),
            WLR_BACKENDS="headless",
            WLR_LIBINPUT_NO_DEVICES="1",
        )
        Path(env["HOME"]).mkdir()
        logf = self.labwc_log.open("wb")
        try:
            self.labwc = subprocess.Popen(
                ["labwc", "-C", str(cfg)],
                cwd=self.work,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            logf.close()
        wsock = rt / "wayland-0"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if wsock.exists():
                break
            if self.labwc.poll() is not None:
                detail = self.labwc_log.read_text(errors="replace")[-500:]
                raise RuntimeError(f"labwc exited early: {detail}")
            time.sleep(0.05)
        if not wsock.exists():
            raise TimeoutError("Timed out waiting for headless labwc Wayland socket")
        self.wl_env = {**env, "WAYLAND_DISPLAY": "wayland-0"}
        subprocess.run(
            [
                "wlr-randr", "--output", "HEADLESS-1", "--custom-mode",
                f"{self.width}x{self.height}@60Hz",
            ],
            env=self.wl_env,
            check=True,
            capture_output=True,
            text=True,
        )

    def _prepare_saves(self, session_type):
        if self.save_seed:
            copy_saves(self.save_seed, self.work)
        primary = self.work / "save"
        primary.mkdir(exist_ok=True)
        if not self.game.multi_profile:
            self.players = [
                {"slot": slot, "pad": slot + 1, "kind": "local"}
                for slot in range(len(self.tokens))
            ]
            return str(primary), {}

        # A guest has a controller but no durable personal save. The first real
        # profile owns /save, which must alias that same household member's path.
        household = []
        paths = {}
        for i, pid in enumerate(roster.PROFILES):
            household.append({"id": pid, "name": f"Player {i + 1}", "avatar": i})
            path = primary if i == 0 else self.work / "profiles" / pid
            path.mkdir(parents=True, exist_ok=True)
            paths[pid] = str(path)
            self.seeded_profiles[pid] = any(p.is_file() for p in path.rglob("*"))
        shared = self.work / "shared"
        shared.mkdir(exist_ok=True)
        request = [
            {"slot": i, "profile": roster.profile_id(token)}
            for i, token in enumerate(self.tokens)
        ]
        session = session_type(request, {}, household, roster.PROFILES[0], self.game.players)
        snapshot = session.snapshot()
        self.players = snapshot["players"]
        return paths.get(session.primary), {
            "session": snapshot, "player_saves": paths, "shared_save_dir": str(shared)
        }

    def start(self):
        jail_mod, manifest_mod, Session, _, _ = _import_console()
        self.children_fn = jail_mod.children
        self._start_compositor()
        if not self.no_audio:
            self.audio = audio.start(self.directory, Path(self.wl_env["XDG_RUNTIME_DIR"]))

        app_root = self.game.app_root
        if self.game.archive:
            app_root = _extract_archive(self.game.archive, self.work / "unpacked")
        app_root = app_root.resolve()

        man_bytes = json.dumps(
            {"games": {self.game.slug: self.game.manifest_entry}}, ensure_ascii=False
        ).encode("utf-8")
        man = manifest_mod.load_tree(
            app_root,
            title=self.game.title,
            source_files=_source_files(app_root, man_bytes),
        )
        if man.arch == "web":
            self.web_runtime = ensure_web_runtime()

        save_dir, opts = self._prepare_saves(Session)
        xdg_cache = self.work / "cache"
        xdg_cache.mkdir()
        # Persist only GPU shader caches across runs, mirroring Couchmix consoles.
        key = hashlib.sha256(f"{self.game.slug}:{app_root}".encode()).hexdigest()[:16]
        shared_cache = Path.home() / ".cache/couchmix-playtest/shaders" / f"{self.game.slug}-{key}"
        shared_cache.mkdir(parents=True, exist_ok=True)

        environ = {**os.environ, **self.wl_env}
        # A host or CI audio override can silently divert SDL2 or SDL3 away from
        # the session's socket, even when the monitor itself works normally.
        environ.pop("SDL_AUDIODRIVER", None)
        environ.pop("SDL_AUDIO_DRIVER", None)
        self.jail = jail_mod.Jail(
            str(app_root),
            save_dir,
            man,
            fullscreen=True,
            environ=environ,
            cache_dir=str(xdg_cache) if save_dir else None,
            shared_cache_dir=str(shared_cache),
            data_dir=str(self.work / "data"),
            web_runtime=str(self.web_runtime) if self.web_runtime else None,
            allow_software_gpu=False,
            cap_height=self.cap_height,
            **opts,
        )
        argv, fds = self.jail.build()

        # Mount /app cleanly with the standalone single-game couchmix.json and
        # resolved internal symlinks so repo trees work identically to packed installs.
        man_file = self.work / "couchmix.json"
        man_file.write_bytes(man_bytes)
        idx = argv.index("/app") - 2
        app_binds = ["--dir", "/app", "--ro-bind", str(man_file), "/app/couchmix.json"]
        for item in sorted(app_root.iterdir()):
            if item.name == "couchmix.json":
                continue
            target = item.resolve() if item.is_symlink() else item
            if item.is_symlink() and not target.is_relative_to(app_root):
                continue
            if target.exists():
                app_binds += ["--ro-bind", str(target), f"/app/{item.name}"]
        argv[idx : idx + 3] = app_binds

        _isolate_input(argv)
        ro_idx = argv.index("--remount-ro")
        pad_dir = "/run/couchmix/pad"
        ipc = self.proxy.ipc
        pad_binds = ["--ro-bind", str(self.proxy.shim_path), f"{pad_dir}/libpad_shim.so"]
        if self.clock_stats["enabled"]:
            clock_path = self.work / "clock"
            self.clock = virtual_clock.VirtualClock(clock_path)
            pad_binds += [
                "--ro-bind", str(clock_path), f"{pad_dir}/clock",
                "--setenv", "PLAYTEST_CLOCK", f"{pad_dir}/clock",
            ]
        for slot in range(self.proxy.pad_count):
            pad_binds += [
                "--ro-bind", str(self.work / f"event{slot}"), f"/dev/input/event{slot}",
                "--ro-bind", str(ipc / f"pad{slot}.meta"), f"{pad_dir}/pad{slot}.meta",
                "--bind", str(ipc / f"evdev{slot}.sock"), f"{pad_dir}/evdev{slot}.sock",
            ]
        extra_lib = _extra_lib_dir()
        if extra_lib:
            pad_binds += ["--ro-bind", str(extra_lib), "/run/couchmix/pad/libs"]
            for k in range(len(argv) - 2):
                if argv[k] == "--setenv" and argv[k + 1] == "LD_LIBRARY_PATH":
                    argv[k + 2] += ":/run/couchmix/pad/libs:/run/couchmix/pad/libs/pulseaudio"
        argv[ro_idx:ro_idx] = pad_binds

        sep = argv.index("--")
        argv[sep:sep] = [
            "--setenv",
            "LD_PRELOAD",
            "/run/couchmix/pad/libpad_shim.so",
            "--setenv",
            "PLAYTEST_PAD_DIR",
            pad_dir,
            "--setenv",
            "PLAYTEST_PAD_COUNT",
            str(self.proxy.pad_count),
            "--setenv",
            *(
                ["PULSE_SERVER", f"unix:/run/user/{os.getuid()}/pulse/native"]
                if self.audio else ["SDL_AUDIODRIVER", "dummy"]
            ),
        ]

        logf = self.log.open("wb")
        try:
            self.proc = subprocess.Popen(
                argv,
                cwd=self.work,
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=subprocess.STDOUT,
                pass_fds=fds,
                start_new_session=True,
            )
        finally:
            logf.close()
            self.jail.close()
        self.jail.start_network()

        self.notify = self.jail.proxy.take_notification()
        self._wait_for_map(timeout=60.0)
        self._focus_game()
        self.proxy.wait_for_client(timeout=3.0)
        self.proxy.check_axes()

    def _focus_game(self):
        if shutil.which("wlrctl"):
            subprocess.run(
                ["wlrctl", "toplevel", "focus", "app_id:couchmix-game"],
                env=self.wl_env,
                check=False,
                capture_output=True,
            )
            subprocess.run(
                ["wlrctl", "pointer", "move", str(self.width // 2), str(self.height // 2)],
                env=self.wl_env,
                check=False,
                capture_output=True,
            )

    def _wait_for_map(self, timeout: float):
        deadline = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"Game exited (code {self.proc.returncode}) before rendering a frame. See {self.log}"
                )
            remaining = min(0.2, deadline - time.monotonic())
            if remaining > 0 and select.select([self.notify], [], [], remaining)[0]:
                chunk = os.read(self.notify.fileno(), 4096)
                if not chunk:
                    break
                buf += chunk
                if b"M\n" in buf:
                    return
        raise TimeoutError(f"Game did not map a Wayland window within {timeout:.0f} s. See {self.log}")

    def _ensure_alive(self):
        if self.proc and self.proc.poll() is not None:
            raise RuntimeError(
                f"Game exited unexpectedly (code {self.proc.returncode}) during play. See {self.log}"
            )

    def _freeze(self):
        if self.frozen or not self.proc:
            return
        if self.jail and self.jail.proxy:
            self.jail.proxy.set_frozen(True)
        started = time.monotonic()
        pids = _signal_tree(self.proc.pid, signal.SIGSTOP, self.children_fn)
        self.frozen = True
        if self.clock:
            if _wait_tree_stopped(self.proc.pid, self.children_fn, pids, started + 0.025):
                self.clock.freeze()
            else:
                # A live reader may already have observed time during this
                # pause. Subtracting it would send that clock backwards.
                self.clock_stats["stop_timeouts"] += 1
        self._frozen_at = time.monotonic()
        self._rumble_control(b"F\n")
        self.clock_stats["stop_wait_ms"] = round(
            self.clock_stats["stop_wait_ms"] + 1000 * (self._frozen_at - started), 3
        )
        self.clock_stats["pauses"] += 1
        return self._frozen_at

    def _unfreeze(self):
        if not self.frozen or not self.proc:
            return
        # Discover helpers while time is still stopped. Walking /proc after
        # SIGCONT would spend part of the first input holding the old state.
        pids = _descendants(self.proc.pid, self.children_fn)
        self._rumble_control(b"U\n")
        if self.clock:
            self.clock.resume()
        resumed_at = time.monotonic()
        if self._frozen_at is not None:
            self.clock_stats["frozen_ms"] = round(
                self.clock_stats["frozen_ms"] + 1000 * (resumed_at - self._frozen_at), 3
            )
            self._frozen_at = None
        _signal_tree(self.proc.pid, signal.SIGCONT, self.children_fn, pids=pids)
        if self.jail and self.jail.proxy:
            self.jail.proxy.set_frozen(False)
        self.frozen = False
        return resumed_at

    def _toplevel(self, action: str) -> bool | None:
        """Headless labwc has no launcher. Command success cannot prove engine focus events."""
        if not shutil.which("wlrctl"):
            return None
        try:
            result = subprocess.run(
                ["wlrctl", "toplevel", action, "app_id:couchmix-game"],
                env=self.wl_env,
                check=False,
                capture_output=True,
                timeout=1.0,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False
        return result.returncode == 0

    def lifecycle(self, event: dict) -> dict:
        """Apply a console probe between turns. The caller runs a neutral step to resume."""
        request = lifecycle.normalize(event, len(self.tokens))
        if not self.proc or not self.frozen:
            raise RuntimeError("Console probes require a frozen, running session")
        self._ensure_alive()
        paused = self.clock is not None and self.clock.paused is not None
        if request.get("pause_clock") and not paused:
            raise ValueError(
                "Paused-clock suspend needs an enabled, successfully frozen virtual clock"
            )

        op = request["op"]
        if op == "disconnect":
            self.proxy.disconnect(request["pad"])
        elif op == "reconnect":
            self.proxy.reconnect(request["pad"])

        observed = {}
        if op == "suspend" or request.get("with_suspend"):
            # The ordinary turn boundary already froze wlproxy and SIGSTOPped
            # the tree. Keep it stopped until the caller's recorded wait.
            self.proxy.release_all()
            self._rumble_control(b"M\n")
            observed["minimize_requested"] = self._toplevel("minimize")
            try:
                # Expose exactly the requested gap to engine clocks. Exclude
                # agent think time on both sides; if the stop handshake failed,
                # leave clocks running rather than risking a backwards step.
                advance = paused and not request["pause_clock"]
                if advance:
                    self.clock.resume()
                start = time.monotonic()
                try:
                    self._sleep_alive(request["seconds"])
                finally:
                    if advance:
                        self.clock.freeze()
                observed["elapsed_ms"] = round((time.monotonic() - start) * 1000, 3)
                observed["clock_paused"] = request["pause_clock"]
                if request.get("with_suspend"):
                    self.proxy.reconnect(request["pad"])
            finally:
                # The supervisor restores game focus before SIGCONT.
                observed["focus_requested"] = self._toplevel("focus")

        observed["disconnected_pads"] = sorted(self.disconnected_pads)
        return {**request, "observed": observed}

    def _capture(self) -> Image.Image:
        result = subprocess.run(
            ["grim", "-t", "ppm", "-"],
            env=self.wl_env,
            check=False,
            capture_output=True,
            timeout=10,
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip() or "grim failed"
            raise RuntimeError(f"Screen capture failed: {detail}")
        with Image.open(BytesIO(result.stdout)) as img:
            rgb = img.convert("RGB")
            if rgb.size != (self.width, self.height):
                rgb = rgb.resize((self.width, self.height), Image.Resampling.LANCZOS)
            return rgb

    @staticmethod
    def _is_blank(image: Image.Image) -> bool:
        stat = ImageStat.Stat(image)
        return max(stat.mean) < 2.0 and max(stat.stddev) < 2.0

    def _sleep_alive(self, seconds: float):
        deadline = time.monotonic() + seconds
        while True:
            self._ensure_alive()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    def _wait_evdev_drain(self, deadline: float):
        """Wait for a reader on each connected pad to drain its boot events."""
        while time.monotonic() < deadline:
            self._ensure_alive()
            status = self.proxy.evdev_state()
            if not awaiting_read(status):
                return
            time.sleep(0.2)

    def start_film(self, directory: Path):
        self.film = Filmer(directory, self._capture)

    def step(
        self,
        action: Step,
        *,
        boot: bool = False,
        burst: int = 1,
        step_id: int = 0,
        tick: int = 0,
        watching: bool = False,
        stop_on_change: bool = False,
        stop_on_stall: bool = False,
    ) -> Image.Image:
        """Hold one input, then freeze. A watch can end the action early."""
        final, _ = self.batch(
            [action],
            boot=boot,
            burst=burst,
            step_id=step_id,
            tick=tick,
            watching=watching,
            stop_on_change=stop_on_change,
            stop_on_stall=stop_on_stall,
        )
        return final

    def _hold(
        self,
        action: Step,
        *,
        film: Filmer | None,
        tick: int,
        step_id: int,
        first: bool,
        origin: float,
        first_tick: int,
        burst: int,
    ) -> ExecutedStep | None:
        """Send and verify a command while the game and the film continue running."""
        total_s = action.ticks / FPS
        capture_at = [total_s * i / burst for i in range(1, burst)] if total_s > 0.05 else []
        next_cap = 0
        held: list[int] = []
        readbacks = []
        started = time.monotonic()
        for keys, frames in action.segments():
            if film and (not first or held):
                if film.tripped.is_set():
                    break
                film.advance(tick, step_id, moving=_moving(keys))
                # A watch can fire while advance waits for an in-flight comparison.
                if film.tripped.is_set():
                    break
            seg_start = time.monotonic()
            state = self.proxy.send(keys)
            # Verification and capture take time while the game is running.
            # Charge it to this batch instead of extending every following hold.
            deadline = origin + (tick - first_tick + frames) / FPS
            # Don't send a tap or release back-to-back when a slow readback
            # consumed its time slot. Recover on later, longer holds. Allow
            # sub-millisecond scheduler jitter on consecutive one-tick inputs.
            lateness = time.monotonic() + 1 / FPS - deadline
            if lateness > 0.001:
                deadline += lateness
            while True:
                self._ensure_alive()
                now = time.monotonic()
                remaining = deadline - now
                if remaining <= 0:
                    break
                elapsed = now - started
                sleep_for = min(0.05, remaining)
                if next_cap < len(capture_at):
                    until_cap = capture_at[next_cap] - elapsed
                    if until_cap <= 0 and not (film and film.tripped.is_set()):
                        with contextlib.suppress(RuntimeError):
                            self.burst_frames.append((round(elapsed, 2), self._capture()))
                        next_cap += 1
                        continue
                    sleep_for = min(sleep_for, max(0.005, until_cap))
                if film:
                    if film.tripped.wait(sleep_for):
                        frames = max(1, min(frames, round((time.monotonic() - seg_start) * FPS)))
                        break
                else:
                    time.sleep(sleep_for)
            held.append(frames)
            evidence = self.proxy.verify(state, frames)
            if lateness > 0.001:
                evidence["late_ms"] = round(1000 * lateness, 2)
            evidence["duration_ms"] = round((time.monotonic() - seg_start) * 1000, 1)
            readbacks.append(evidence)
            self.ticks += frames
            tick += frames
        if not held:
            return None
        actual = replace(action, frames=held[0], rest=held[1] if len(held) > 1 else 0)
        return ExecutedStep(actual, readbacks, time.monotonic() - started)

    def batch(
        self,
        actions: list[Step],
        *,
        step_id: int,
        tick: int,
        watching: bool,
        burst: int = 1,
        stop_on_change: bool = False,
        stop_on_stall: bool = False,
        continue_screen_watch: bool = False,
        boot: bool = False,
    ) -> tuple[Image.Image, list[ExecutedStep]]:
        """Play a continuous sequence at game speed, freezing only at the end or a watch."""
        if not actions or (boot and len(actions) != 1):
            raise ValueError("A batch needs at least one command, and boot takes exactly one")
        actions = [self.effective_step(action) for action in actions]
        burst = max(1, min(12, int(burst)))
        film = None if boot else self.film
        self.burst_frames = []
        self.readbacks = []
        self.last_action = None
        executed: list[ExecutedStep] = []
        sound = None if boot else self.audio
        first_tick = tick
        try:
            if sound:
                sound.begin(tick)
            resumed_at = self._unfreeze()
            if boot:
                # Wait until non-blank content appears and any attached game drains
                # its opening controller probe (clearing static boot splash screens).
                wait_start = time.monotonic()
                settle_deadline = wait_start + DEFAULT_SETTLE_MAX_S
                while time.monotonic() < settle_deadline:
                    self._ensure_alive()
                    if not self._is_blank(self._capture()):
                        break
                    time.sleep(0.25)
                self._wait_evdev_drain(settle_deadline)
                extra_s = max(0.0, time.monotonic() - wait_start)
                if extra_s >= 0.5:
                    self.idle_ticks += round(extra_s * FPS)
            if film:
                film.begin(
                    tick,
                    step_id,
                    self.last_image,
                    watching,
                    stop_on_change=stop_on_change,
                    stop_on_stall=stop_on_stall,
                    moving=_moving(next(actions[0].segments())[0]),
                    continue_screen_watch=continue_screen_watch,
                )
            origin = time.monotonic() if boot or resumed_at is None else resumed_at
            previous = origin
            for index, action in enumerate(actions):
                step = self._hold(
                    action,
                    film=film,
                    tick=tick,
                    step_id=step_id + index,
                    first=index == 0,
                    origin=origin,
                    first_tick=first_tick,
                    burst=burst if index == len(actions) - 1 else 1,
                )
                if step is None:
                    break
                now = time.monotonic()
                step.virtual_ms = (now - previous) * 1000
                previous = now
                executed.append(step)
                tick += step.action.ticks
                if film and film.tripped.is_set():
                    break
            ended = time.monotonic()
            self.last_action = executed[-1].action
            self.readbacks = executed[-1].readbacks
            if boot:
                post_start = time.monotonic()
                self._wait_evdev_drain(post_start + 5.0)
                post_s = max(0.0, time.monotonic() - post_start)
                if post_s >= 0.5:
                    self.idle_ticks += round(post_s * FPS)
            if film:
                film.pause()
            frozen_at = self._freeze()
            # Count the final live interval but exclude frozen screenshot and encoding time.
            executed[-1].virtual_ms += ((frozen_at or time.monotonic()) - previous) * 1000
            for step in executed:
                step.virtual_ms = round(step.virtual_ms, 3)
            self.last_virtual_ms = executed[-1].virtual_ms
            # Allow labwc one compositor refresh to finish presenting the last committed buffer.
            time.sleep(0.03)
            final = self._capture()
            if film:
                film.end(final, tick)
            if sound:
                sound.pause(tick)
        except BaseException:
            # An error must not leave the game running while the agent thinks, or a late picture behind.
            if film:
                film.drop()
            self._freeze()
            if sound:
                sound.pause(first_tick)
            raise
        executed[-1].seconds += time.monotonic() - ended
        self.last_image = final
        if burst > 1 and len(executed) == len(actions):
            self.burst_frames.append((round(executed[-1].seconds, 2), final))
        return final, executed

    def _drain_frame_summary(self):
        if not self.notify:
            return
        buf = b""
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            if not select.select([self.notify], [], [], 0.05)[0]:
                break
            chunk = os.read(self.notify.fileno(), 4096)
            if not chunk:
                break
            buf += chunk
        for line in buf.splitlines():
            if line.startswith(b"P "):
                with contextlib.suppress(ValueError):
                    self.frame_summary = json.loads(line[2:])

    def close(self):
        try:
            if self.film:
                self.film.close()
            forced = False
            if self.proc:
                # Window-close and save-flush activity is outside the recorded run.
                self._final_rumble = self.rumble_summary()
                self._unfreeze()
                if self.proc.poll() is None:
                    if shutil.which("wlrctl"):
                        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                            subprocess.run(
                                ["wlrctl", "toplevel", "close", "app_id:couchmix-game"],
                                env=self.wl_env,
                                check=False,
                                capture_output=True,
                                timeout=1.0,
                            )
                    try:
                        # The web runtime drains outstanding storage requests on window close.
                        self.proc.wait(timeout=8.0 if self.save_export else 2.0)
                    except subprocess.TimeoutExpired:
                        forced = True
                        _signal_tree(self.proc.pid, signal.SIGTERM, self.children_fn)
                        try:
                            self.proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            _signal_tree(self.proc.pid, signal.SIGKILL, self.children_fn)
                            self.proc.wait(timeout=5.0)
            if self.jail:
                self.jail.release()
                self.jail = None
            self._drain_frame_summary()
            if self.save_export:
                if forced or not self.proc or self.proc.returncode != 0:
                    self.save_status["reason"] = "Game did not exit cleanly. Save flush unconfirmed"
                else:
                    self._export_saves()
                    self.save_status = {"clean": True}
        finally:
            if self.clock:
                self.clock.close()
                self.clock = None
            # The game still needs its audio driver while flushing saves and
            # shutting down. The monitor discards everything after the last tick.
            if self.audio:
                self.audio.close()
            if self.notify:
                with contextlib.suppress(OSError):
                    self.notify.close()
                self.notify = None
            if self.jail:
                self.jail.release()
                self.jail = None
            if self.labwc:
                if self.labwc.poll() is None:
                    self.labwc.terminate()
                    try:
                        self.labwc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        self.labwc.kill()
                        self.labwc.wait()
                self.labwc = None

    def _export_saves(self):
        """Only publish a complete, validated copy after the game has stopped writing."""
        validate_save_tree(self.work, strip_shader_links=True)
        dest = self.save_export
        if dest.exists() or dest.is_symlink():
            raise ValueError(f"Save export already exists: {dest}")
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            stage = Path(temp) / "export"
            copy_saves(self.work, stage)
            stage.rename(dest)


@contextlib.contextmanager
def launch(
    game: Game,
    directory: Path,
    *,
    players: tuple[str, ...] | None = None,
    save_seed: Path | None = None,
    save_export: Path | None = None,
    resolution: tuple[int, int] = (WIDTH, HEIGHT),
    cap_height: int | None = None,
    no_audio: bool = False,
    no_rumble: bool = False,
    no_virtual_clock: bool = False,
):
    with (
        tempfile.TemporaryDirectory(prefix="couchmix-playtest-") as tmp,
        contextlib.ExitStack() as stack,
    ):
        work = Path(tmp)
        if players is None:
            players = roster.parse(None, game)
        elif roster.parse(roster.selector(players), game) != players:
            raise ValueError('Roster does not match the game')
        proxy = Proxy(directory, work, pad_count=len(players), no_rumble=no_rumble)
        stack.callback(proxy.close)
        proxy.start(game.kind)
        renderer = CouchmixRuntime(
            game,
            directory,
            work,
            proxy,
            players=players,
            save_seed=save_seed,
            save_export=save_export,
            resolution=resolution,
            cap_height=cap_height,
            no_audio=no_audio,
            no_rumble=no_rumble,
            no_virtual_clock=no_virtual_clock,
        )
        stack.callback(renderer.close)
        renderer.start()
        yield renderer
