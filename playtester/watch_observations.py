"""Map a blind watcher's film times to advisory leads and record their triage."""

from __future__ import annotations

import hashlib
import math
import re
import shutil
import subprocess
import tempfile
import wave
from itertools import pairwise
from pathlib import Path

from . import audio, film, review, state
from .game import FPS

KINDS = ("visual", "motion", "audio", "ui", "pacing", "comprehension", "highlight")
CONFIDENCES = ("low", "medium", "high")
RELATIONS = ("other-model", "fresh-agent")
_TARGETS = {"filed": "finding", "clipped": "moment", "duplicate": "of", "dismissed": "reason"}
RESOLUTIONS = tuple(_TARGETS)
_FIELDS = {"clip", "start_s", "end_s", "kind", "confidence", "summary"}


def media_digest(folder: Path) -> str:
    """Identify the actual recording used for export, including any WAV sidecar."""
    digest = hashlib.sha256()
    for name in ("film.mp4", "audio.wav"):
        path = folder / name
        if path.is_symlink():
            raise ValueError(f"Invalid watch recording path for {name}")
        if name == "audio.wav" and not path.exists():
            continue
        if not path.is_file():
            raise ValueError(f"Missing watch recording {name}")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _timeline(directory, watch):
    """Check the whole pass, even when the watcher returned an empty array."""
    folder = directory / "watch" / watch["id"]
    timeline = folder / "timeline.json"
    if not re.fullmatch(r"W[0-9]{2,}", watch["id"]) or timeline.resolve() != timeline:
        raise ValueError("Invalid watch timeline path")
    clips = state.load(folder, "timeline", {}).get("clips", {})
    if not clips or len(clips) != watch["clips"]:
        raise ValueError("Missing or incomplete watch timeline")
    frames, digests, media = {}, {}, {}
    for name, clip in clips.items():
        session = clip["session"]
        if not re.fullmatch(r"clip-[0-9]{2,}\.mp4", name) or session not in watch["sessions"]:
            raise ValueError("Invalid clip or session in watch timeline")
        if session not in frames:
            source = state.session_dir(directory, session)
            if (source / "trace.json").is_symlink():
                raise ValueError("Invalid watch trace path")
            trace = state.read_trace(directory, session)
            frames[session] = trace["frames"]
            digests[session] = review.digest(trace)
        if digests[session] != clip["trace_digest"]:
            raise ValueError(f"Trace for {session} changed since preparation. Prepare a new watch")
        if "media_digest" in clip:
            if session not in media:
                media[session] = media_digest(state.session_dir(directory, session))
            if media[session] != clip["media_digest"]:
                raise ValueError(
                    f"Recording for {session} changed since preparation. Prepare a new watch"
                )
        if not 0 <= clip["start_tick"] < clip["end_tick"] <= frames[session][-1]["ticks"]:
            raise ValueError(f"Invalid tick range for {name}")
    return folder, clips, frames


def frame_ids(frames, first, last):
    """Map a film window to live play and post-event frames, excluding replayed inputs."""
    return [
        row["id"]
        for before, row in pairwise(frames)
        if state.observed_frame(row) and max(first, before["ticks"]) < min(last, row["ticks"])
    ]


def _nearby(session, frames, first, last, findings, moments):
    """A finding cites discrete pictures. A moment covers an entire interval."""
    lo, hi = first - 3 * FPS, last + 3 * FPS

    def valid(i):
        return type(i) is int and 0 <= i < len(frames)

    ids = []
    for row in findings:
        if (row.get("session") or "").removeprefix("sessions/") == session and any(
            valid(i) and lo <= frames[i]["ticks"] <= hi for i in row.get("frames", [])
        ):
            ids.append(row["id"])
    for row in moments:
        if row.get("session") != session:
            continue
        a, b = row["start"], row["end"]
        if valid(a) and valid(b) and frames[a]["ticks"] <= hi and frames[b]["ticks"] >= lo:
            ids.append(row["id"])
    return ids


def validate_observation(item, clips):
    """Check field names, timing, and available modalities before using a viewer response."""
    if not isinstance(item, dict) or item.keys() != _FIELDS:
        raise ValueError("Give exactly clip, start_s, end_s, kind, confidence and summary")
    name, kind = item["clip"], item["kind"]
    if not isinstance(name, str) or name not in clips:
        raise ValueError(f"Unknown watch clip {name!r}")
    clip = clips[name]
    if kind not in KINDS or item["confidence"] not in CONFIDENCES:
        raise ValueError("Invalid observation kind or confidence")
    if kind == "audio" and not clip["has_audio"]:
        raise ValueError(f"{name} has no audio track")
    if not isinstance(item["summary"], str) or not item["summary"].strip():
        raise ValueError("Give a nonempty observation summary")
    start, end = item["start_s"], item["end_s"]
    offset, limit = clip["start_tick"], clip["end_tick"]
    duration = (limit - offset) / FPS
    if any(type(t) not in (float, int) for t in (start, end)) or not 0 <= start < end <= duration:
        raise ValueError(f"For {name} use 0 <= start_s < end_s <= {duration:g}")


def _ground(item, clips, traces, findings, moments):
    validate_observation(item, clips)
    name = item["clip"]
    clip = clips[name]
    kind, start, end = item["kind"], item["start_s"], item["end_s"]
    offset, limit = clip["start_tick"], clip["end_tick"]
    # Round out to the ticks touched, allowing for float error at exact tick boundaries.
    start_tick, end_tick = round(start * FPS, 9), round(end * FPS, 9)
    first = min(limit - 1, offset + math.floor(start_tick))
    last = min(limit, max(first + 1, offset + math.ceil(end_tick)))
    session = clip["session"]
    frames = traces[session]
    ids = frame_ids(frames, first, last)
    if not ids:
        raise ValueError(f"No live play in this interval of {name}")
    pauses = 0
    if kind in ("audio", "motion"):
        boundaries = clip["pause_seconds"] + clip.get("edge_pause_seconds", [])
        pauses = sum(
            start_tick - FPS / 2 <= round(t * FPS, 9) <= end_tick + FPS / 2 for t in boundaries
        )
    return {
        **item,
        "summary": item["summary"].strip(),
        "session": session,
        "approx_frames": ids,
        "tick_range": [first, last],
        "near_pause": bool(pauses),
        "pause_count": pauses,
        "nearby": _nearby(
            session, frames, offset + start_tick, offset + end_tick, findings, moments
        ),
        "status": "open",
    }


def _sound(source, dest, first, last):
    try:
        _extract_sound(source, dest, first, last)
    except (wave.Error, EOFError) as exc:
        raise ValueError("Invalid WAV in watch evidence") from exc


def _extract_sound(source, dest, first, last):
    # Match the source selected for the blind export, including archived films.
    if (source / "audio.wav").is_file():
        audio._clip_wav(source / "audio.wav", dest, first, last)
        return
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            str(first / FPS),
            "-i",
            str(source / "film.mp4"),
            "-map",
            "0:a:0",
            "-t",
            str((last - first) / FPS),
            "-c:a",
            "pcm_s16le",
            str(dest),
        ],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError("Could not extract the observed audio from the recording")
    with wave.open(str(dest), "rb") as sound:
        if (
            not sound.getnframes()
            or sound.getnframes() / sound.getframerate() + 0.025 < (last - first) / FPS
        ):
            raise ValueError("Incomplete audio clip in the observed interval")


def _evidence(directory, row, clip, stage, target):
    source = state.session_dir(directory, row["session"])
    if not (source / "film.mp4").is_file() or any(
        (source / name).is_symlink() for name in ("film.mp4", "audio.wav")
    ):
        raise ValueError("Missing or invalid recording for watch evidence")
    first, last = row["tick_range"]
    # A listener can place the end of a gap early. Keep the lead itself narrow
    # for pause checks, but give the reviewer time to hear the sound return.
    padding = 2 * FPS if row["kind"] == "audio" else FPS // 2
    first = max(clip["start_tick"], first - padding)
    last = min(clip["end_tick"], last + padding)
    row["evidence_ticks"] = [first, last]
    image = f"{row['id']}.png"
    film.strip(source, first, last, stage / image)
    row["strip"] = (target / image).relative_to(directory).as_posix()
    if row["kind"] == "audio":
        sound = f"{row['id']}.wav"
        _sound(source, stage / sound, first, last)
        row["audio"] = (target / sound).relative_to(directory).as_posix()


def save_watch(directory, data, *, stage=None, target=None):
    """Publish a private timeline or evidence directory and its ledger under the campaign lock."""
    # state.save publishes the ledger before updating the campaign timestamp.
    # Roll both the ledger and evidence back if that second write fails.
    ledger = directory / "watch.json"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        backup = Path(tmp) / "watch.json"
        if ledger.is_symlink():
            raise ValueError("Invalid watch ledger path")
        if ledger.exists():
            shutil.copyfile(ledger, backup)
        if stage:
            if target.resolve() != target or not target.is_relative_to(directory / "watch"):
                raise ValueError("Invalid watch output path")
            if target.exists():
                raise ValueError(f"Watch output already exists at {target}")
            stage.rename(target)
        try:
            state.save(directory, "watch", data)
        except BaseException:
            if backup.exists():
                backup.replace(ledger)
            else:
                ledger.unlink(missing_ok=True)
            if stage:
                target.rename(stage)
            raise


@state.transaction
def skip_prepared(directory: Path, pass_id: str):
    """Retire a discarded export unless its submission already committed."""
    data = state.load(directory, "watch", {})
    watch = state.pick(data.get("passes", []), pass_id, "watch pass")
    if watch["status"] == "prepared":
        watch["status"] = "skipped"
        save_watch(directory, data)


@state.transaction
def submit(directory: Path, pass_id: str, *, watcher, relation, observations) -> dict:
    """Accept one complete JSON array from an independent watcher."""
    state.need_current(directory)
    if relation not in RELATIONS:
        raise ValueError("Use an independent watcher with relation other-model or fresh-agent")
    if not isinstance(watcher, str) or not watcher.strip():
        raise ValueError("Identify the watcher")
    if type(observations) is not list:
        raise ValueError("Submit a JSON array of observations")
    data = state.load(directory, "watch", {})
    watch = state.pick(data.get("passes", []), pass_id, "watch pass")
    if watch["status"] == "skipped":
        raise ValueError(f"Watch pass {pass_id} was skipped. Prepare a new watch")
    if watch["status"] != "prepared":
        raise ValueError(f"Watch pass {pass_id} has already been submitted")
    folder, clips, frames = _timeline(directory, watch)
    findings = state.load(directory, "findings", [])
    moments = state.load(directory, "moments", [])
    rows = data["observations"]
    number = max((int(row["id"][2:]) for row in rows), default=0)
    batch = []
    for i, item in enumerate(observations, number + 1):
        row = _ground(item, clips, frames, findings, moments)
        row.update(id=f"WO{i:02}", pass_id=watch["id"])
        batch.append(row)
    rows.extend(batch)
    watch.update(watcher=watcher.strip(), relation=relation, status="submitted")
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        stage, target = Path(tmp) / "evidence", folder / "evidence"
        for row in batch:
            if row["confidence"] == "high":
                stage.mkdir(exist_ok=True)
                _evidence(directory, row, clips[row["clip"]], stage, target)
        save_watch(directory, data, stage=stage if stage.exists() else None, target=target)
    return {"ok": True, "pass": watch, "observations": batch}


@state.transaction
def resolve(
    directory: Path, observation_id: str, *, status, finding=None, moment=None, of=None, reason=None
) -> dict:
    """Record exactly one disposition without changing the linked finding or moment."""
    state.need_current(directory)
    data = state.load(directory, "watch", {})
    row = state.pick(data.get("observations", []), observation_id, "watch observation")
    if row["status"] != "open":
        raise ValueError(f"Watch observation {observation_id} is already resolved")
    if status not in RESOLUTIONS:
        raise ValueError("Use filed, clipped, duplicate or dismissed")
    key = _TARGETS[status]
    args = {"finding": finding, "moment": moment, "of": of, "reason": reason}
    value = args.pop(key)
    if not isinstance(value, str) or not value.strip() or any(v is not None for v in args.values()):
        raise ValueError(f"Use only --{key} with --status {status}")
    value = value.strip()
    if key != "reason":
        links = []
        if key in ("finding", "of"):
            links.extend(state.load(directory, "findings", []))
        if key in ("moment", "of"):
            links.extend(state.load(directory, "moments", []))
        picked = state.pick(links, value, "finding or moment" if key == "of" else key)
        if picked.get("status") == "dropped":
            raise ValueError(f"{value} was dropped. Cite an active finding or dismiss with --reason")
        value = picked["id"]
    row.update(status=status, **{key: value})
    save_watch(directory, data)
    return {"ok": True, "observation": row}
