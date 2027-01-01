"""Server-assigned MCP permissions. Authorize parsed operations, never raw argv."""

from __future__ import annotations

import os
import tempfile
from collections import Counter
from pathlib import Path
from uuid import uuid4

from . import live, state

_REVIEW_TOOLS = {
    "campaign_next",
    "campaign_coverage",
    "campaign_finding_list",
    "campaign_command",
    "campaign_goal",
    "campaign_attempt",
    "live_status",
    "live_strip",
    "live_crop",
    "live_sheet",
    "live_audio",
}
_REVIEW_ACTIONS = {
    ("next", None),
    ("coverage", None),
    ("finding_list", None),
    ("review", "list"),
    ("review", "submit"),
    ("goal", "list"),
    ("attempt", "list"),
    ("stress", "list"),
    ("watch", "list"),
}
_EVIDENCE = ("sessions", "evidence", "moments", "watch")
_PREVIEWS = (*_EVIDENCE, "snapshots", "reproductions", "difficulty")
_EXPORTS = {"live_strip": ".png", "live_sheet": ".png", "live_crop": ".png", "live_audio": ".wav"}


def _many(value):
    return value if isinstance(value, list) else [value] if value else []


def _sample_aliases(folder):
    """Count only the numbered JPEGs batching.stream can share in a recording."""
    links = Counter()
    for name in ("screens", "film"):
        root = folder / name
        if not root.is_dir() or root.is_symlink():
            continue
        with os.scandir(root) as entries:
            for entry in entries:
                if (
                    entry.name.endswith(".jpg")
                    and entry.name.isascii()
                    and entry.name[:-4].isdecimal()
                    and entry.is_file(follow_symlinks=False)
                ):
                    info = entry.stat(follow_symlinks=False)
                    if info.st_nlink > 1:
                        links[info.st_dev, info.st_ino] += 1
    return links


def _inside(path: Path, *roots: Path, samples=None) -> Path:
    """Check the lexical path too. Never follow a link into a different recording."""
    absolute = path.absolute()
    if (
        ".." in absolute.parts
        or absolute.resolve() != absolute
        or not any(absolute != root and absolute.is_relative_to(root) for root in roots)
    ):
        raise ValueError(f"Path outside permitted campaign locations or through a link: {path}")
    if absolute.is_file() and (info := absolute.stat()).st_nlink > 1:
        # Intermediate frames can reuse a past screen or a film sample. Reject
        # links unless every name for this inode is local to this recording.
        folder = absolute.parent.parent
        if samples is None:
            samples = {}
        if absolute.parent.name in ("screens", "film") and (folder / "trace.json").is_file():
            if folder not in samples:
                samples[folder] = _sample_aliases(folder)
            if samples[folder][info.st_dev, info.st_ino] == info.st_nlink:
                return absolute
        raise ValueError(f"Linked file cannot be used as campaign evidence: {path}")
    return absolute


def _evidence(camp, path):
    return _inside(path, *(camp / name for name in _EVIDENCE))


def _output(path, suffix, *roots):
    path = _inside(path, *roots)
    if path.suffix.lower() != suffix or path.exists():
        raise ValueError(f"Choose an unused {suffix} path for exported evidence")
    return path


def _session(camp, path):
    directory = _inside(path, camp / "sessions")
    for name in (
        "live.json",
        "trace.json",
        "clips",
        "strips.json",
        "audio.wav",
        "audio/active.pcm",
        "film",
        "film.mp4",
        "film/index.jsonl",
        "screens",
        "save-snapshot",
    ):
        _inside(directory / name, directory)
    return directory


def _check_seed(camp, origin):
    if seed := state.load(origin, "trace", {}).get("save_from"):
        _inside(Path(seed), camp / "sessions", camp / "snapshots")


def _launch(camp, fields):
    """Only the operator can select a cart or override a build."""
    record = state.load(camp, "campaign", {})
    game = record.get("game", {})
    target = game.get("archive") or game.get("repo")
    build = None if game.get("archive") else game.get("app_root")
    if not target:
        raise ValueError("Campaign has no recorded game target")
    requested = fields.get("target")
    if (
        requested
        and requested != record.get("target")
        and Path(requested).resolve() != Path(target).resolve()
    ):
        raise ValueError("Use the campaign's recorded target")
    if fields.get("slug") and fields["slug"] != game.get("slug"):
        raise ValueError("Use the campaign's recorded slug")
    if fields.get("build_dir") and (
        not build or Path(fields["build_dir"]).resolve() != Path(build).resolve()
    ):
        raise ValueError("Use the campaign's recorded build directory")
    fields.update(target=target, build_dir=Path(build) if build else None)
    if "directory" in fields:
        fields["slug"] = game.get("slug")


class Access:
    def __init__(self, campaign: Path | None = None, role: str | None = None):
        self.campaign = Path(campaign).resolve() if campaign is not None else None
        if self.campaign and not (self.campaign / "campaign.json").is_file():
            raise ValueError("Pin MCP to an existing campaign with campaign.json")
        if role not in (None, "blind-player", "player", "reviewer"):
            raise ValueError(f"Unknown MCP role: {role}")
        self.role = role
        self._scratch = None
        self._scratch_root = None

    def close(self):
        if self._scratch:
            self._scratch.cleanup()
            self._scratch = self._scratch_root = None

    def _check_blind(self, camp):
        # Resuming a stop or reopening a goal may restore a prior critique phase.
        if self.role == "blind-player" and state.blind_ended(
            camp, state.load(camp, "campaign", {})
        ):
            raise ValueError("Blind play has already ended in this campaign. Hand off to a player.")

    def visible(self, name):
        if self.role == "reviewer":
            return name in _REVIEW_TOOLS
        return name != "campaign_init" or (self.campaign is None and self.role is None)

    def _root(self, path):
        if self.campaign:
            return self.campaign
        for parent in path.absolute().parents:
            if (parent / "campaign.json").is_file():
                return parent.resolve()
        raise ValueError("Use live paths in an existing campaign or pin one with --campaign")

    def check_preview(self, path, *, generated=True):
        if not self.campaign and not self.role:
            return
        if self._scratch_root and path.is_relative_to(self._scratch_root):
            _inside(path, self._scratch_root)
        else:
            camp = self._root(path)
            self._check_blind(camp)
            # Tool-generated comparison pictures may be shown inline. Caller-supplied
            # paths for crop and attachments stay within the normal evidence roots.
            roots = _PREVIEWS if generated else _EVIDENCE
            _inside(path, *(camp / name for name in roots))

    def check(self, name, args, options):
        if not self.visible(name):
            raise ValueError(f"{name} is unavailable to {self.role or 'a pinned campaign'}")
        if name.startswith("live_"):
            if self.campaign or self.role:
                self._live(name, args)
            return
        fields = vars(options) if options else args
        command = fields.get("camp_cmd", name.removeprefix("campaign_"))
        action = fields.get("action")
        if command == "moment" and action in ("answer", "import"):
            raise ValueError("Only humans can vote. Use the CLI outside MCP.")
        if self.role == "reviewer" and (command, action) not in _REVIEW_ACTIONS:
            raise ValueError("A reviewer may only inspect evidence and submit a review")
        if self.role in ("player", "blind-player") and (command, action) == ("review", "submit"):
            raise ValueError("A player cannot submit their own review")
        if self.role == "blind-player" and (
            command == "story" or fields.get("phase") in ("critique", "confirm", "done")
        ):
            raise ValueError("A blind-player must hand off before critique or story inspection")
        if not self.campaign and not self.role:
            return
        camp = Path(fields["campaign"]).resolve()
        if self.campaign and self.campaign != camp:
            raise ValueError("Use the pinned campaign directory")
        if not (camp / "campaign.json").is_file():
            raise ValueError("Use an existing campaign directory")
        self._check_blind(camp)
        for key in ("image", "clip", "evidence_files", "drop_evidence"):
            for value in _many(fields.get(key)):
                _evidence(camp, camp / value)
        sessions = _many(fields.get("session")) + _many(fields.get("save_from"))
        sessions += [place.rsplit(":", 1)[0] for place in _many(fields.get("at"))]
        if command == "reproduce":
            _launch(camp, fields)
            if finding := fields.get("finding"):
                entry = state.pick(state.load(camp, "findings", []), finding, "finding")
                sessions += _many(entry.get("session"))
        for session in sessions:
            if session != session.strip() or Path(session).is_absolute():
                raise ValueError("Use a session name in this campaign")
            origin = _session(camp, camp / "sessions" / session.removeprefix("sessions/"))
            if command == "reproduce" and not fields.get("snapshot"):
                _check_seed(camp, origin)
        if command == "watch":
            if action == "canary" or fields.get("out_dir"):
                raise ValueError("Choose external watch directories outside campaign-scoped MCP")
            if action == "submit":
                _evidence(camp, fields["file"])
        if command == "reel" and fields.get("export_mp4"):
            fields["export_mp4"] = _output(
                fields["export_mp4"].expanduser(), ".mp4", camp / "evidence"
            )

    def _live(self, name, args):
        path = Path(args.get("source") or args.get("directory") or args["session"])
        roots = []
        if name == "live_crop":
            self.check_preview(path, generated=False)
            if self.role != "reviewer":
                roots.append(self._root(path) / "evidence")
        else:
            camp = self._root(path)
            self._check_blind(camp)
            folder = _session(camp, path)
            roots.extend((camp / "evidence", folder / "clips"))
            if name not in _EXPORTS and name != "live_start":
                meta = state.load(folder, "live", {})
                if meta.get("socket") and Path(meta["socket"]) != live._socket_path(folder):
                    raise ValueError("Live metadata points to a different session")
            if name == "live_start":
                _launch(camp, args)
                if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
                    raise ValueError("Start a new live session in an empty directory")
                for key in ("save_from", "replay_from"):
                    if value := args.get(key):
                        origin = _session(camp, Path(value))
                        if key == "replay_from" and not args.get("save_from"):
                            _check_seed(camp, origin)
            if name == "live_sheet":
                samples = {}
                for row in state.load(folder, "trace", {}).get("frames", []):
                    _inside(folder / row["file"], folder, samples=samples)
        if name in _EXPORTS:
            suffix = _EXPORTS[name]
            if self.role == "reviewer":
                if args.get("out_path"):
                    raise ValueError("Reviewer previews are temporary. Omit out_path.")
                if self._scratch is None:
                    base = Path(tempfile.gettempdir()).resolve()
                    if any((p / "campaign.json").exists() for p in (base, *base.parents)):
                        base = Path("/tmp")
                    self._scratch = tempfile.TemporaryDirectory(
                        prefix="playtest-inspect-", dir=base
                    )
                    self._scratch_root = Path(self._scratch.name).resolve()
                dest = self._scratch_root / f"{uuid4().hex}{suffix}"
            else:
                path = (
                    Path(args["out_path"])
                    if args.get("out_path")
                    else roots[-1] / f"{name}-{uuid4().hex}{suffix}"
                )
                dest = _output(path, suffix, *roots)
            args["out_path"] = str(dest)
