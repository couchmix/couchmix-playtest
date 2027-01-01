"""Objective levels and timing checks for the active game audio in audio.wav."""

from __future__ import annotations

import math
import struct
import wave
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter, mul
from pathlib import Path

from .game import FPS

RATE = 48_000
CHANNELS = 2
WINDOW = RATE // 10  # 100 ms. Split at changes of stage, never at individual inputs.
FULL = 1 << 15
CLIP = math.ceil(FULL * 10 ** (-0.5 / 20))
QUIET_POWER = FULL**2 * 1e-6  # -60 dBFS
PLAY = ("play", "combat")


def _spans(frames, count):
    """Half-open PCM ranges. A stage tag describes the move ending at that tick."""
    if not frames:
        if count:
            yield "untagged", count
        return
    final = frames[-1].get("ticks")
    if type(final) is not int or final < 0:
        raise ValueError("Audio requires nonnegative integer frame ticks")
    expected = final * RATE // FPS
    if expected != count:
        raise ValueError(f"Expected {expected} PCM frames for {final} ticks, got {count}")
    previous = 0
    for row in frames:
        tick = row.get("ticks")
        if type(tick) is not int or not previous <= tick <= final:
            raise ValueError("Audio requires ordered, nonnegative integer frame ticks")
        if tick > previous:
            stage = row.get("stage_before") or ""
            if not isinstance(stage, str):
                raise ValueError("Expected a stage name in the audio timeline")
            yield stage.strip().casefold() or "untagged", (tick - previous) * RATE // FPS
        previous = tick


def _samples(wav, size):
    raw = wav.readframes(size)
    if len(raw) != size * CHANNELS * 2:
        raise ValueError("Truncated PCM data in audio.wav")
    return struct.unpack(f"<{size * CHANNELS}h", raw)


def _window(samples, last):
    """Count near-full-scale channel samples and full-scale jumps on either channel."""
    power = sum(map(mul, samples, samples))
    lo, hi = min(samples), max(samples)
    peak = max(-lo, hi)
    clips = sum(1 for s in samples if abs(s) >= CLIP) if peak >= CLIP else 0
    jumps = 0
    # Compare each channel with itself, including the boundary between windows.
    if last and (abs(samples[0] - last[0]) >= FULL - 1 or abs(samples[1] - last[1]) >= FULL - 1):
        jumps += 1
    if hi - lo >= FULL - 1:
        jumps += sum(
            1
            for i in range(2, len(samples), 2)
            if abs(samples[i] - samples[i - 2]) >= FULL - 1
            or abs(samples[i + 1] - samples[i - 1]) >= FULL - 1
        )
    return power, peak, clips, jumps, samples[-2:]


def _dbfs(mean_square):
    if not mean_square:
        return None
    db = round(10 * math.log10(mean_square / FULL**2), 2)
    return db or 0.0  # Avoid displaying negative zero for the top positive sample.


@dataclass
class _Stats:
    count: int = 0
    power: int = 0
    peak: int = 0
    clips: int = 0
    jumps: int = 0
    play: int = 0
    silent: int = 0
    pauses: int = 0
    unchanged: int = 0

    def add(self, stage, count, power, peak, clips, jumps):
        self.count += count
        self.power += power
        self.peak = max(self.peak, peak)
        self.clips += clips
        self.jumps += jumps
        if stage in PLAY:
            self.play += count
            if power < count * CHANNELS * QUIET_POWER:
                self.silent += count

    def summary(self):
        mean_square = self.power / (self.count * CHANNELS) if self.count else 0
        return {
            "active_seconds": round(self.count / RATE, 6),
            "rms_dbfs": _dbfs(mean_square),
            "peak_dbfs": _dbfs(self.peak**2),
            "clip_count": self.clips,
            "discontinuity_count": self.jumps,
            "play_frames": self.play,
            "silent_play_frames": self.silent,
            "silent_play_fraction": round(self.silent / self.play, 6) if self.play else None,
            "pause_checks": self.pauses,
            "pause_audio_leak": bool(self.unchanged) if self.pauses else None,
        }


def _mean_square(wav, length):
    power = 0
    for offset in range(0, length, WINDOW):
        samples = _samples(wav, min(WINDOW, length - offset))
        power += sum(map(mul, samples, samples))
    return power / (length * CHANNELS)


def _pause_check(wav, play_length, last_move, pause_length):
    """Compare up to half a second of gameplay with the first pause audio."""
    # stage_before covers the entire input including its rest. The last move can
    # already contain the paused mix. Prefer the gameplay leading up to that move.
    transition = wav.tell()
    skip = last_move if play_length - last_move >= WINDOW else 0
    before = min(play_length - skip, 5 * WINDOW)
    after = min(pause_length, 5 * WINDOW)
    if min(before, after) < WINDOW:
        return None
    # Keep this comparison independent of the fixed analysis windows and consecutive
    # sample pairs used for silence, clipping and discontinuity counts.
    wav.setpos(transition - skip - before)
    base = _mean_square(wav, before)
    wav.setpos(transition)
    if base < QUIET_POWER:
        return None
    paused = _mean_square(wav, after)
    wav.setpos(transition)
    # Within ±1 dB of the gameplay level. This can be intentional, e.g. menu music.
    return 10**-0.1 <= paused / base <= 10**0.1


def measure(path: Path, frames: list[dict]) -> dict:
    """Return active-time metrics for the whole WAV and per stage under by_stage.
    Levels are null for digital silence. Fractions and pause checks are null without evidence.
    """
    total = _Stats()
    stages = {}
    last = None
    play_length = last_move = 0
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, CHANNELS, 2):
            raise ValueError("Expected 48 kHz stereo signed 16-bit PCM")
        spans = _spans(frames, wav.getnframes())
        for stage, adjacent in groupby(spans, key=itemgetter(0)):
            part = stages.setdefault(stage, _Stats())
            remaining = 0
            for _, length in adjacent:
                remaining += length
                if stage in PLAY:
                    last_move = length
            if stage in ("menu", "pause") and play_length:
                unchanged = _pause_check(wav, play_length, last_move, remaining)
                if unchanged is not None:
                    for stats in (total, part):
                        stats.pauses += 1
                        stats.unchanged += unchanged
            play_length = play_length + remaining if stage in PLAY else 0
            while remaining:
                size = min(WINDOW, remaining)
                power, peak, clips, jumps, last = _window(_samples(wav, size), last)
                for stats in (total, part):
                    stats.add(stage, size, power, peak, clips, jumps)
                remaining -= size
    return {
        "captured": True,
        "driver": "pulse-null-sink",
        "sample_rate": RATE,
        "channels": CHANNELS,
        "transcript": None,
        **total.summary(),
        "by_stage": {stage: part.summary() for stage, part in stages.items()},
    }


def _combine(parts):
    """Weight mean square by elapsed time and silence by gameplay sample count."""
    timed = [p for p in parts if p.get("active_seconds") and "rms_dbfs" in p]
    seconds = sum(p["active_seconds"] for p in timed)
    power = sum(
        p["active_seconds"] * 10 ** (p["rms_dbfs"] / 10)
        for p in timed
        if p.get("rms_dbfs") is not None
    )
    play = sum(p.get("play_frames", 0) for p in parts)
    quiet = sum(p.get("silent_play_frames", 0) for p in parts)
    checks = sum(p.get("pause_checks", 0) for p in parts)
    return {
        "active_seconds": round(seconds, 6),
        "rms_dbfs": (round(10 * math.log10(power / seconds), 2) or 0.0) if power else None,
        "peak_dbfs": max(
            (p["peak_dbfs"] for p in parts if p.get("peak_dbfs") is not None), default=None
        ),
        "clip_count": sum(p.get("clip_count", 0) for p in parts),
        "discontinuity_count": sum(p.get("discontinuity_count", 0) for p in parts),
        "play_frames": play,
        "silent_play_frames": quiet,
        "silent_play_fraction": round(quiet / play, 6) if play else None,
        "pause_checks": checks,
        "pause_audio_leak": any(p.get("pause_audio_leak") for p in parts) if checks else None,
    }


def aggregate(sessions):
    captured = [s["audio"] for s in sessions if s.get("audio", {}).get("captured")]
    stages = {}
    for track in captured:
        for stage, part in track.get("by_stage", {}).items():
            stages.setdefault(stage, []).append(part)
    if not captured:
        return {"captured": False, "sessions": 0}
    return {
        "captured": True,
        "sessions": len(captured),
        **_combine(captured),
        "by_stage": {stage: _combine(parts) for stage, parts in stages.items()},
    }


def describe(track):
    """A signal check says nothing about the quality of the music, voices or effects."""
    if "active_seconds" not in track:
        return "No signal measurements recorded."

    def level(key):
        value = track.get(key)
        return f"{value:g} dBFS" if value is not None else "silent"

    quiet = track.get("silent_play_fraction")
    pause = {True: "possible", False: "none detected", None: "untested"}[
        track.get("pause_audio_leak")
    ]
    return " · ".join(
        [
            f"{track['active_seconds']:.2f}s",
            f"RMS {level('rms_dbfs')}",
            f"peak {level('peak_dbfs')}",
            f"{track['clip_count']} near-clipping samples",
            f"{track['discontinuity_count']} abrupt jumps",
            f"quiet play {quiet:.1%}" if quiet is not None else "no play windows",
            f"pause leak (advisory) {pause}",
        ]
    )


def listening(looks):
    rows = [r for r in looks if r.get("surface") == "audio"]
    heard = [
        r
        for r in rows
        if not r.get("unassessed_listener")
        and not r.get("absent")
        and (r.get("at") or r.get("clips"))
    ]
    if heard:
        return heard, "Listening notes"
    deferred = [r for r in rows if r.get("unassessed_listener")]
    if deferred:
        return deferred[-1:], "Captured, not listened to (no audio listener)"
    return [], "Captured, listening review pending"
