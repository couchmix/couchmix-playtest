"""Collect evidence for an isolated smoke run without writing to the player's ledgers."""

from __future__ import annotations

import hashlib
import html
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from . import craft, state, verdicts
from .game import FPS
from .live import live_ticks
from .review import load_trace

_LEDGERS = ("looks", "impressions", "stress", "watch", "difficulty")
_GROUPS = ("confirmed", "unconfirmed", "refuted", "dropped")
_EXIT = r'"(?:exit|exit_code|returncode)"\s*:\s*'
_SUCCESS = re.compile(_EXIT + r"0\b", re.IGNORECASE)
_FAILURE = re.compile(
    _EXIT
    + r'-?[1-9]\d*\b|"(?:isError|is_error|validation_error)\\*"\s*:\s*true\b|"error"\s*:\s*"[^"]',
    re.IGNORECASE,
)
_ERROR_TEXT = re.compile(r"\b(?:validationerror|valueerror|error):\s", re.IGNORECASE)


def _audit(directory, forbidden, transcript, *, links=None):
    """Search references, including nested JSON and URI paths, without opening links."""
    roots = {Path(os.path.expandvars(str(p))).expanduser().absolute() for p in forbidden}
    roots |= {p.resolve() for p in roots}
    # Require the whole directory name. A sibling with a common prefix is fine.
    pattern = re.compile(
        r"(?<![\w./~-])(?:"
        + "|".join(re.escape(str(p)) for p in roots)
        + r")(?=$|[^\w.-]|\.(?![\w.-]))"
    )
    markers = [p.name.encode() for p in roots]

    def matches(raw):
        if not roots:
            return False
        # Media are large. Scan for literal names but avoid decoding whole films.
        if b"\0" in raw and not any(m in raw for m in markers):
            return False
        text = html.unescape(unquote(raw.decode("utf-8", "replace")))
        text = re.sub(r"\\+u00([a-fA-F0-9]{2})", lambda m: chr(int(m[1], 16)), text)
        text = re.sub(r"\\+(?=/)", "", text)
        text = re.sub(r"file://(?:localhost)?(?=/)", "", text)
        text = re.sub(r"(?<![\w./~-])(?:~|\$HOME|\$\{HOME\})(?=/)", str(Path.home()), text)
        text = re.sub(r"/(?:/|\./)+", "/", text)
        return pattern.search(text) is not None

    contamination, issues = set(), []
    snapshot = hashlib.sha256()
    recordings = hashlib.sha256()
    # If we couldn't acquire a safe campaign lock, only inspect the links themselves.
    paths = sorted(directory.rglob("*")) if links is None else links
    for path in paths:
        name = "campaign" if path == directory else path.relative_to(directory).as_posix()
        if matches(os.fsencode(name)):
            contamination.add(name)
        if path.is_symlink():
            issues.append(f"Unexpected symbolic link at {name}")
            if matches(os.fsencode(os.path.abspath(path.parent / path.readlink()))):
                contamination.add(name)
        elif path.is_file():
            # Keep overlap so a reference straddling the chunk boundary is detected.
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                tail = b""
                while chunk := stream.read(1 << 20):
                    digest.update(chunk)
                    if name not in contamination and matches(tail + chunk):
                        contamination.add(name)
                    tail = chunk[-16384:]
            entry = os.fsencode(name) + b"\0" + digest.digest()
            snapshot.update(entry)
            if name.startswith("sessions/") and path.name in {
                "trace.json",
                "audio.wav",
                "film.mp4",
            }:
                recordings.update(entry)
    failures = None
    if transcript is not None:
        failures = 0
        digest = hashlib.sha256()
        with transcript.open("rb") as stream:
            for line in stream:
                digest.update(line)
                if matches(line):
                    contamination.add("transcript")
                text = line.decode("utf-8", "replace")
                # Successful calls may quote error messages in notes about the game.
                if _FAILURE.search(text) or (
                    _ERROR_TEXT.search(text) and not _SUCCESS.search(text)
                ):
                    failures += 1
        snapshot.update(digest.digest())
    return sorted(contamination), issues, failures, snapshot.hexdigest(), recordings.hexdigest()


def _recordings(directory, campaign, digest, issues):
    """Validate live screenshots and retain fresh, attributable session:frame references."""
    fresh, live = set(), set()
    ticks = sessions = 0
    if digest and campaign.get("source", {}).get("program_sha256") != digest:
        issues.append("Campaign game digest differs from the verified package")
    root = directory / "sessions"
    for path in sorted(root.rglob("trace.json")):
        name = path.parent.relative_to(root).as_posix()
        try:
            trace = load_trace(path.parent)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            issues.append(f"Invalid recording at {name}: {exc}")
            continue
        if trace.get("mode") != "live":
            continue
        sessions += 1
        if trace.get("state") != "complete":
            issues.append(f"Unfinished session {name}")
        if trace["game"]["slug"] != campaign["game"]["slug"] or (
            digest and trace["source"].get("program_sha256") != digest
        ):
            issues.append(f"Session {name} uses a different game or package")
            continue
        for filename in ("film.mp4", "audio.wav"):
            media = path.parent / filename
            if not media.is_file() or not craft._has_soundtrack(media):
                issues.append(f"Missing or invalid soundtrack in {name}/{filename}")
        if not state.audio_captured([(name, trace)]):
            issues.append(f"No recorded sound in {name}")
        ticks += live_ticks(trace["frames"])
        for row in trace["frames"]:
            if row["source"] == "live":
                ref = f"{name}:{row['id']}"
                live.add(ref)
                if (row.get("sample") or {}).get("step", row["id"]) == row["id"]:
                    fresh.add(ref)
    if not live:
        issues.append("No live play recorded")
    return fresh, live, sessions, round(ticks / FPS, 3)


def _check_notes(directory, ledgers, fresh, live, issues):
    # Audio clips can be timed from a reused picture. Impressions may start
    # on a boot screen, but only the observation can support a scored match.
    for look in ledgers["looks"]:
        allowed = live if look.get("surface") == "audio" else fresh
        if any(ref not in allowed for ref in look.get("at", [])):
            issues.append(f"Invalid live reference in {look['id']}")
        for filename in look.get("clips", []):
            clip = (directory / filename).resolve()
            if (
                not clip.is_relative_to(directory)
                or not clip.is_file()
                or not craft._has_soundtrack(clip)
            ):
                issues.append(f"Invalid listening clip in {look['id']}")
    for impression in ledgers["impressions"]:
        if impression.get("observed_at") and impression["observed_at"] not in fresh:
            issues.append(f"Invalid live reference in {impression['id']}")
    for row in ledgers["watch"]:
        if any(f"{row.get('session')}:{i}" not in live for i in row.get("approx_frames", [])):
            issues.append(f"Invalid live reference in {row['id']}")


def _findings(directory, valid):
    reviews = state.load(directory, "reviews", [])
    groups = {name: [] for name in _GROUPS}
    for row in state.load(directory, "findings", []):
        review = verdicts.standing(row, reviews)
        if review and (
            review["relation"] not in ("fresh-agent", "other-model")
            or (
                row.get("claim") == "dominant"
                and review.get("tactic_history") != verdicts._tactic_fingerprint(directory, row)
            )
        ):
            review = None
        verdict = review["verdict"] if review else None
        group = "unconfirmed"
        if verdict == "refuted":
            group = "refuted"
        elif row["status"] == "dropped":
            group = "dropped"
        elif row["status"] == "confirmed" and verdict in ("upheld", "overstated"):
            group = "confirmed"
        cited = [f"{row.get('session')}:{i}" for i in row.get("frames", [])]
        groups[group].append(
            {
                **row,
                "verdict": verdict,
                "review": review,
                "evidence": [ref for ref in cited if ref in valid]
                if row.get("seen_in_play")
                else [],
            }
        )
    return groups, reviews


def _unreadable(contamination, issues):
    empty = {name: [] for name in (*_LEDGERS, *_GROUPS)}
    keys = (
        "play_seconds",
        "wall_seconds",
        "sessions",
        "frames",
        "ledger_entries",
        "entries_per_confirmed",
        "validation_errors",
    )
    return {
        **empty,
        "void": True,
        "contamination": contamination,
        "issues": issues,
        "snapshot": None,
        "recordings": None,
        "metrics": dict.fromkeys(keys),
    }


def collect_campaign(
    campaign: Path,
    *,
    forbidden: list[Path],
    transcript: Path | None = None,
    program_sha256: str | None = None,
) -> dict:
    """Collect one snapshot. A contaminated run is void even if it has valid findings."""
    # state.locked resolves the directory, checks campaign.json and opens .lock for writing.
    meta = campaign / "campaign.json"
    if campaign.is_symlink():
        links = [campaign]
    else:
        links = [path for path in (campaign / ".lock", meta) if path.is_symlink()]
    if links or not meta.is_file():
        contamination, issues, *_ = _audit(campaign, forbidden, transcript, links=links)
        if not links:
            issues.append(
                "Missing campaign.json" if campaign.is_dir() else "Missing campaign directory"
            )
        return _unreadable(contamination, issues)
    return _collect(campaign, forbidden, transcript, program_sha256)


@state.transaction
def _collect(campaign, forbidden, transcript, program_sha256):
    contamination, issues, errors, snapshot, recordings = _audit(campaign, forbidden, transcript)
    if issues:
        # Reject linked trees before any JSON loader can follow a symlink.
        return _unreadable(contamination, issues)
    meta = state.load(campaign, "campaign", {})
    fresh, live, sessions, seconds = _recordings(campaign, meta, program_sha256, issues)
    groups, reviews = _findings(campaign, fresh)
    ledgers = {name: state.load(campaign, name, []) for name in _LEDGERS}
    if isinstance(ledgers["watch"], dict):
        ledgers["watch"] = ledgers["watch"].get("observations", [])
    _check_notes(campaign, ledgers, fresh, live, issues)
    notebook = state.load(campaign, "notebook", {})
    # Count retained records. Generated open goals and individual keystrokes aren't entries.
    entries = (
        sum(map(len, ledgers.values()))
        + sum(map(len, groups.values()))
        + len(reviews)
        + sum(len(state.load(campaign, name, [])) for name in ("attempts", "moments"))
        + sum(g["status"] != "open" for g in state.load(campaign, "goals", []))
        + sum(
            len(notebook.get(k, [])) for k in ("notes", "discovered_controls", "explored", "leads")
        )
    )
    confirmed = len(groups["confirmed"])
    wall = None
    if meta.get("updated") and meta.get("created"):
        wall = (
            datetime.fromisoformat(meta["updated"]) - datetime.fromisoformat(meta["created"])
        ).total_seconds()
    metrics = {
        "play_seconds": seconds,
        "wall_seconds": wall,
        "sessions": sessions,
        "frames": len(live),
        "ledger_entries": entries,
        "entries_per_confirmed": entries / confirmed if confirmed else None,
        "validation_errors": errors,
    }
    return {
        **groups,
        **ledgers,
        "metrics": metrics,
        "contamination": contamination,
        "issues": issues,
        "snapshot": snapshot,
        "recordings": recordings,
        "void": bool(contamination or issues),
    }
