"""Universal zero-config Couchmix game discovery and controller commands."""

from __future__ import annotations

import json
import os
import re
import string
import subprocess
import tarfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import roster
from .controls import CONTROLS, State, control

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "profiles"  # Optional rules dir; not required for universal playtesting.
WIDTH, HEIGHT = 960, 540
RESOLUTIONS = {
    "540p": (WIDTH, HEIGHT),
    "960x540": (WIDTH, HEIGHT),
    "1080p": (1920, 1080),
    "1920x1080": (1920, 1080),
}
FPS = 60
DEFAULT_BOOT = 90
DEFAULT_QUESTION = (
    "What felt immediately fun or engaging, and what felt confusing or frustrating?"
)
DEFAULT_CHECKS = {
    "start": "Interactive gameplay begins past title, splash, or setup menus.",
    "control": "Controller inputs produce a clear, visible player response on screen.",
    "progress": "The player interacts with the game world, performs a meaningful action, or advances beyond the initial play state.",
}
# Legacy keyboard labels retained only so historical protocol 1-2 traces remain readable.
LABELS = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "esc": "Escape",
    "space": "Space",
    "enter": "Enter",
    "tab": "Tab",
    "backspace": "Backspace",
    "shift": "Shift",
    **{c: c.upper() for c in string.ascii_lowercase + string.digits},
}


def parse_resolution(value: str | tuple[int, int] | list[int] | None = None) -> tuple[int, int]:
    """Accept a preset or a recorded pixel size. Older sessions were always 540p."""
    if value is None:
        return WIDTH, HEIGHT
    if isinstance(value, str):
        if size := RESOLUTIONS.get(value.lower().strip()):
            return size
    elif (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(type(n) is int for n in value)
        and tuple(value) in RESOLUTIONS.values()
    ):
        return value[0], value[1]
    raise ValueError("Choose resolution 540p (960x540) or 1080p (1920x1080)")


def display_options(resolution=None, cap_height=None, performance_mode=False, *, recorded=None):
    """Resolve console output and the smaller game surface independently."""
    previous = recorded or {}
    if performance_mode:
        if cap_height not in (None, 720):
            raise ValueError("Performance mode uses a 720 pixel cap")
        cap_height = 720
    # Choosing an output explicitly also lets an operator remove a recorded cap.
    if resolution is None:
        resolution = previous.get("resolution")
        if cap_height is None:
            cap_height = previous.get("cap_height")
        elif resolution is None or (
            type(cap_height) is int and cap_height >= parse_resolution(resolution)[1]
        ):
            resolution = "1080p"
    size = parse_resolution(resolution)
    if cap_height is not None and (
        type(cap_height) is not int or not 120 <= cap_height <= 4320 or cap_height >= size[1]
    ):
        raise ValueError(
            f"Use a cap height between 120 and 4320 below the {size[1]}p output height"
        )
    return size, cap_height


@dataclass(frozen=True, init=False)
class Step:
    """A timed chord. Omitted pads are neutral. Pad 0 is a pending all= request."""

    pads: tuple[tuple[int, tuple[str, ...]], ...]
    frames: int
    rest: int

    def __init__(self, keys=(), frames=0, rest=0, *, pads=()):
        # Keep the positional P1 constructor. dataclasses.replace uses pads=.
        if keys and pads:
            raise ValueError("Use either P1 keys or explicit pads")
        if keys:
            pads = ((1, keys),)
        by_pad = {}
        for pad, names in pads:
            if type(pad) is not int or not 0 <= pad <= 4 or pad in by_pad:
                raise ValueError(f"Unknown or repeated pad {pad!r}")
            names = tuple(names)
            if (
                not 1 <= len(names) <= 5
                or len(set(names)) != len(names)
                or any(k not in LABELS and not control(k) for k in names)
            ):
                raise ValueError(f"Unknown or repeated controls {names}")
            by_pad[pad] = names
        if 0 in by_pad and len(by_pad) != 1:
            raise ValueError("Use all= on its own")
        if type(frames) is not int or not 1 <= frames <= 600:
            raise ValueError("Hold must be 1–600 frames")
        if type(rest) is not int or not 0 <= rest <= 600:
            raise ValueError("Release must be 0–600 frames")
        object.__setattr__(self, "pads", tuple(sorted(by_pad.items())))
        object.__setattr__(self, "frames", frames)
        object.__setattr__(self, "rest", rest)

    @classmethod
    def parse(cls, spec: str) -> Step:
        # p1=ls-right+x,p2=a:23:5 holds both pads, then releases every pad.
        pieces = spec.lower().split(":")
        if len(pieces) not in (2, 3):
            raise ValueError(f"Use controls:hold[:release], got {spec!r}")
        chord = pieces[0]
        frames, rest = int(pieces[1]), int(pieces[2]) if len(pieces) == 3 else 0
        if "=" not in chord and "," not in chord:
            return cls(() if chord == "wait" else tuple(chord.split("+")), frames, rest)
        pads = []
        for part in chord.split(","):
            target, sep, names = part.partition("=")
            if not sep or not re.fullmatch(r"p[1-4]|all", target):
                raise ValueError(f"Use p1= through p4=, or all= alone, got {part!r}")
            pads.append((0 if target == "all" else int(target[1]), names.split("+")))
        return cls(frames=frames, rest=rest, pads=pads)

    @property
    def keys(self) -> tuple[str, ...]:
        if self.pads and self.pads[-1][0] != 1:
            raise ValueError("Use Step.pads for multi-pad or unexpanded all= commands")
        return self.pads[0][1] if self.pads else ()

    @property
    def chord(self) -> tuple[str, ...]:
        """Order-independent button identities for analysis, retaining P1 labels."""
        return tuple(
            key if pad == 1 else f"p{pad}={key}"
            for pad, keys in self.pads
            for key in sorted(keys)
        )

    @property
    def ticks(self):
        return self.frames + self.rest

    def segments(self):
        if self.pads and self.pads[-1][0] > 1:
            yield dict(self.pads), self.frames
        else:
            yield self.keys, self.frames
        if self.rest:
            yield (), self.rest

    def __str__(self):
        if self.pads and self.pads[-1][0] != 1:
            names = ",".join(
                ("all=" if pad == 0 else f"p{pad}=") + "+".join(keys)
                for pad, keys in self.pads
            )
        else:
            names = "+".join(self.keys) or "wait"
        return f"{names}:{self.frames}" + (f":{self.rest}" if self.rest else "")


@dataclass(frozen=True)
class Game:
    slug: str
    title: str
    repo: Path
    app_root: Path
    kind: str  # "native" or "web" (Couchmix's two universal package formats)
    entry: Path
    manifest_entry: dict = field(default_factory=dict)
    keys: tuple[str, ...] = CONTROLS
    brief: str = ""
    controls: str = ""
    boot: int = DEFAULT_BOOT
    intro: tuple[Step, ...] = ()
    route: tuple[Step, ...] = ()
    checks: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CHECKS))
    question: str = DEFAULT_QUESTION
    device: str = "gamepad"
    multi_profile: bool = False
    players: int = 1
    description: str = ""
    archive: Path | None = None

    @property
    def engine(self) -> str:
        return self.kind

    def validate(self, action: Step, *, pad_count=1) -> Step:
        if self.device == "gamepad":
            limit = roster.local_limit(self.players)
            if type(pad_count) is not int or not 1 <= pad_count <= limit:
                raise ValueError(
                    "Use one active pad" if limit == 1 else f"Use 1–{limit} active pads"
                )
            if action.pads and action.pads[0][0] == 0:
                action = Step(
                    frames=action.frames,
                    rest=action.rest,
                    pads=((i, action.pads[0][1]) for i in range(1, pad_count + 1)),
                )
            for pad, keys in action.pads:
                if pad > pad_count:
                    raise ValueError(f"P{pad} is not active in this {pad_count}-pad session")
                State.from_controls(keys)
        elif set(action.keys) - set(self.keys):
            raise ValueError(f"Keys {action.keys} not on {self.slug} controller")
        return action

    def serializable(self):
        data = asdict(self)
        data.update(
            repo=str(self.repo),
            app_root=str(self.app_root),
            entry=str(self.entry),
            archive=str(self.archive) if self.archive else None,
            intro=list(map(str, self.intro)),
            route=list(map(str, self.route)),
        )
        return data


def default_brief(title: str, description: str = "") -> str:
    base = (
        "Start a game, figure out how to play from what is on screen, "
        "try interesting mechanics, and get as far as you can."
    )
    blurb = " ".join(description.split())[:280]
    return f"{base} Game description: {blurb}" if blurb else base


def _read_manifest_games(manifest_path: Path) -> dict[str, dict]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    games = raw.get("games")
    if not isinstance(games, dict) or not games:
        raise ValueError(f"{manifest_path} must contain a non-empty 'games' object")
    out: dict[str, dict] = {}
    for key, value in games.items():
        slug = key.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", slug) or not isinstance(value, dict):
            raise ValueError(f"Invalid game entry {key!r} in {manifest_path}")
        out[slug] = value
    return out


def _locate_manifest(start: Path) -> tuple[Path, dict[str, dict]]:
    """Find couchmix.json at start or an enclosing project/git root."""
    start = start.resolve()
    if (start / "couchmix.json").is_file():
        return start, _read_manifest_games(start / "couchmix.json")
    home = Path.home().resolve()
    for parent in start.parents:
        if (parent / "couchmix.json").is_file():
            return parent, _read_manifest_games(parent / "couchmix.json")
        if (parent / ".git").exists() or parent == home:
            break
    raise ValueError(f"No couchmix.json found at or above {start}")


def _select_slug(start: Path, repo: Path, games: dict[str, dict], slug: str | None) -> str:
    if slug is not None:
        key = slug.lower()
        if key not in games:
            raise ValueError(
                f"Game {slug!r} not in {repo / 'couchmix.json'}. Choose from: {', '.join(games)}"
            )
        return key
    if len(games) == 1:
        return next(iter(games))
    matches = []
    for name, item in games.items():
        folder = (repo / item.get("path", ".")).resolve()
        if start == folder or folder in start.parents:
            matches.append(name)
    if len(matches) == 1:
        return matches[0]
    raise ValueError(
        f"{repo / 'couchmix.json'} defines multiple games ({', '.join(games)}). "
        "Pass --game <slug> to select one."
    )


def _run_build(base: Path, kind: str):
    dev_cfg = base / "couchmix-dev.json"
    cmd = None
    if dev_cfg.is_file():
        data = json.loads(dev_cfg.read_text(encoding="utf-8-sig"))
        cmd = data.get("build")
    elif kind == "web" and (base / "package.json").is_file():
        pkg = json.loads((base / "package.json").read_text(encoding="utf-8-sig"))
        if isinstance(pkg.get("scripts"), dict) and "build" in pkg["scripts"]:
            cmd = "npm run build"
    if not cmd:
        return
    env = dict(os.environ, COUCHMIX_BUILD_PROFILE="dev", COUCHMIX_ARCH=_host_arch())
    subprocess.run(cmd, shell=isinstance(cmd, str), cwd=base, env=env, check=True)


def _host_arch() -> str:
    import platform

    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return "amd64"


def _load_archive(
    archive: Path,
    *,
    slug: str | None = None,
    brief: str | None = None,
    controls: str | None = None,
    boot: int | None = None,
) -> Game:
    archive = archive.resolve()
    with tarfile.open(archive, "r:*") as tar:
        candidates = [
            m
            for m in tar.getmembers()
            if m.isfile() and Path(m.name).name == "couchmix.json" and len(Path(m.name).parts) <= 2
        ]
        if not candidates:
            raise ValueError(f"No root couchmix.json found inside {archive}")
        member = min(candidates, key=lambda m: len(Path(m.name).parts))
        data = json.loads(tar.extractfile(member).read().decode("utf-8-sig"))
    games = data.get("games")
    if not isinstance(games, dict) or not games:
        raise ValueError(f"Invalid couchmix.json inside {archive}")
    chosen = _select_slug(archive.parent, archive.parent, {k.lower(): v for k, v in games.items()}, slug)
    item = {k.lower(): v for k, v in games.items()}[chosen]
    standalone = {k: v for k, v in item.items() if k != "path"}
    kind = "web" if "entry" in standalone else "native"
    title = standalone.get("title", chosen)
    desc = standalone.get("description", "")
    boot_ticks = DEFAULT_BOOT if boot is None else boot
    Step((), boot_ticks)
    return Game(
        slug=chosen,
        title=title,
        repo=archive,
        app_root=archive,
        kind=kind,
        entry=archive,
        manifest_entry=standalone,
        keys=CONTROLS,
        brief=brief if brief is not None else default_brief(title, desc),
        controls=controls or "",
        boot=boot_ticks,
        checks=dict(DEFAULT_CHECKS),
        question=DEFAULT_QUESTION,
        device="gamepad",
        multi_profile=bool(standalone.get("multi_profile", False)),
        players=int(standalone.get("players", 1)),
        description=desc,
        archive=archive,
    )


def discover_games(games_root: Path) -> dict[str, Path]:
    """Find every Couchmix game declared in couchmix.json under games_root."""
    root = games_root.expanduser().resolve()
    found: dict[str, Path] = {}
    if not root.is_dir():
        return found
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        manifest_file = child / "couchmix.json"
        if not manifest_file.is_file():
            continue
        try:
            games = _read_manifest_games(manifest_file)
        except (OSError, ValueError):
            continue
        for slug in games:
            found.setdefault(slug, child)
    return found


def archive_path(target: str | Path, build_dir: Path | None = None) -> Path | None:
    """Detect a packed cart and reject an unpacked override before launching."""
    path = Path(target).expanduser()
    named = path.name.endswith((".tar.gz", ".tgz", ".tar")) and not path.is_dir()
    packed = path.is_file() and (named or tarfile.is_tarfile(path))
    if build_dir is not None and (named or packed):
        raise ValueError("Choose a cart or an unpacked build directory (--dir)")
    return path if packed else None


def load_game(
    target: str | Path,
    *,
    games_root: Path | None = None,
    slug: str | None = None,
    build_dir: Path | None = None,
    brief: str | None = None,
    controls: str | None = None,
    boot: int | None = None,
    build: bool = False,
) -> Game:
    """Resolve any Couchmix game path, archive, or slug with zero game-specific config."""
    raw = Path(target).expanduser()
    if archive := archive_path(raw, build_dir):
        return _load_archive(archive, slug=slug, brief=brief, controls=controls, boot=boot)

    if raw.is_dir():
        start = raw.resolve()
        repo, games = _locate_manifest(start)
        chosen = _select_slug(start, repo, games, slug)
    else:
        root = (games_root or ROOT.parent).expanduser().resolve()
        discovered = discover_games(root)
        key = str(target).lower()
        if key not in discovered:
            available = ", ".join(sorted(discovered)) or "(none found)"
            raise ValueError(
                f"Unknown Couchmix game {str(target)!r}. Pass a path to any Couchmix game "
                f"directory or .tar.gz archive, or pick a discovered game under {root}: {available}"
            )
        repo = discovered[key]
        games = _read_manifest_games(repo / "couchmix.json")
        chosen = key

    item = games[chosen]
    rel_path = item.get("path", ".")
    base = (repo / rel_path).resolve()
    if not base.is_relative_to(repo) or not base.is_dir():
        raise ValueError(f"Invalid game folder {rel_path!r} in {repo / 'couchmix.json'}")

    if "entry" in item and "exec" in item:
        raise ValueError(f"{chosen} sets both 'entry' and 'exec' in {repo / 'couchmix.json'}")
    if "entry" not in item and "exec" not in item:
        raise ValueError(f"{chosen} must set 'entry' or 'exec' in {repo / 'couchmix.json'}")

    kind = "web" if "entry" in item else "native"
    if build:
        _run_build(base, kind)

    if kind == "web":
        if build_dir is not None:
            app_root = (build_dir if build_dir.is_absolute() else base / build_dir).resolve()
        elif (base / "package.json").is_file() and (base / "dist" / item["entry"]).is_file():
            app_root = (base / "dist").resolve()
        else:
            app_root = base
        entry = (app_root / item["entry"]).resolve()
        if not entry.is_relative_to(app_root) or not entry.is_file():
            hint = " Build it first (or pass --build / --dir)." if (base / "package.json").is_file() else ""
            raise ValueError(f"Missing web entry {entry}.{hint}")
    else:
        app_root = (
            (build_dir if build_dir.is_absolute() else base / build_dir).resolve()
            if build_dir is not None
            else base
        )
        exe = item["exec"]
        if not isinstance(exe, list) or not exe or not isinstance(exe[0], str):
            raise ValueError(f"Invalid 'exec' in {repo / 'couchmix.json'} for {chosen}")
        entry = (app_root / exe[0]).resolve()
        if not entry.is_relative_to(app_root) or not entry.is_file():
            hint = " Build it first (or pass --build)." if (base / "couchmix-dev.json").is_file() else ""
            raise ValueError(f"Missing native executable {entry}.{hint}")

    standalone = {k: v for k, v in item.items() if k != "path"}
    title = standalone.get("title", chosen)
    desc = standalone.get("description", "")
    boot_ticks = DEFAULT_BOOT if boot is None else boot
    Step((), boot_ticks)
    return Game(
        slug=chosen,
        title=title,
        repo=repo,
        app_root=app_root,
        kind=kind,
        entry=entry,
        manifest_entry=standalone,
        keys=CONTROLS,
        brief=brief if brief is not None else default_brief(title, desc),
        controls=controls or "",
        boot=boot_ticks,
        checks=dict(DEFAULT_CHECKS),
        question=DEFAULT_QUESTION,
        device="gamepad",
        multi_profile=bool(standalone.get("multi_profile", False)),
        players=int(standalone.get("players", 1)),
        description=desc,
    )
