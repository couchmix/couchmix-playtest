"""A shareable cut of the questions and footage, in campaign order."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw

from . import film, moments, state, visuals
from .audio import RATE
from .film import FILM_FPS, FILM_SIZE

SLATE_FRAMES = round(1.5 * FILM_FPS)
# Only open local MP4s, even if a playlist has been renamed to look like a clip.
MP4 = ["-protocol_whitelist", "file", "-f", "mov"]


def _slate(path: Path, title: str, question: str, number: int, total: int):
    image = Image.new("RGB", FILM_SIZE, "#0d2026")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 78, 880, 83), fill="#29454d")
    draw.rectangle((80, 78, 80 + 800 * number / total, 83), fill="#66e5bb")
    draw.text((80, 106), f"MOMENT {number} / {total}", fill="#66e5bb", font=visuals._font(22))
    for text, y, size, lines, color in (
        (title, 175, 44, 2, "#ffffff"),
        (question, 310, 32, 3, "#c7e4e4"),
    ):
        font = visuals._font(size)
        width = int(800 / font.getlength("M"))
        wrapped = textwrap.wrap(" ".join(text.split()), width, max_lines=lines, placeholder="…")
        draw.multiline_text((80, y), "\n".join(wrapped), fill=color, font=font, spacing=10)
    image.save(path)


def _durations(path: Path) -> dict[str, float]:
    command = [
        "ffprobe",
        "-v",
        "error",
        *MP4,
        "-show_entries",
        "stream=codec_type,duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        raw = subprocess.check_output(command, stderr=subprocess.PIPE, timeout=15)
        tracks = {}
        for stream in json.loads(raw)["streams"]:
            tracks.setdefault(stream["codec_type"], float(stream.get("duration", 0)))
        if tracks["video"] <= 0 or not math.isfinite(tracks["video"]):
            raise ValueError
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as exc:
        raise ValueError(f"Cannot read video in {path.name} with ffprobe") from exc
    return tracks


def _audio(index: int, frames: int, sound: bool) -> str:
    # Each segment has exactly as many samples as its video, including the last AAC
    # packet's partial frame. Otherwise errors accumulate at subsequent joins.
    samples = frames * RATE // FILM_FPS
    source = f"anullsrc=r={RATE}:cl=stereo"
    if sound:
        source = f"[{index}:a:0]aresample={RATE}:first_pts=0,aformat=channel_layouts=stereo,apad"
    return f"{source},atrim=end_sample={samples}[a{index}]"


def _encode(directory, rows, stage):
    inputs, filters = [], []
    total_frames = audio_clips = 0
    for i, row in enumerate(rows):
        clip = moments.media_path(directory, row)
        tracks = _durations(clip)
        frames = max(1, round(tracks["video"] * FILM_FPS))
        audio_clips += "audio" in tracks
        total_frames += SLATE_FRAMES + frames

        slate = stage / f"{i}.png"
        _slate(slate, row["title"], row["question"], i + 1, len(rows))
        s, v = 2 * i, 2 * i + 1
        inputs += ["-framerate", str(FILM_FPS), "-threads", "1", "-i", str(slate)]
        inputs += [*MP4, "-threads", "1", "-i", str(clip)]
        filters += [
            (
                f"[{s}:v:0]tpad=stop_mode=clone:stop={SLATE_FRAMES - 1},"
                f"scale=out_range=tv,format=yuv420p,setsar=1[v{s}]"
            ),
            _audio(s, SLATE_FRAMES, False),
            (
                f"[{v}:v:0]setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=0.1,"
                f"fps={FILM_FPS},trim=end_frame={frames},"
                "scale=960:540:force_original_aspect_ratio=decrease:force_divisible_by=2:out_range=tv,"
                f"pad=960:540:(ow-iw)/2:(oh-ih)/2,format=yuv420p,setsar=1[v{v}]"
            ),
            _audio(v, frames, "audio" in tracks),
        ]

    # Encode audio once across all joins, avoiding per-clip AAC priming gaps.
    count = 2 * len(rows)
    pairs = "".join(f"[v{i}][a{i}]" for i in range(count))
    filters.append(f"{pairs}concat=n={count}:v=1:a=1[video][audio]")
    movie = stage / "reel.mp4"
    film._ffmpeg(
        [
            "-xerror",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[video]",
            "-map",
            "[audio]",
            "-map_metadata",
            "-1",
            "-map_metadata:s",
            "-1",
            "-map_chapters",
            "-1",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
        ],
        movie,
    )
    seconds = total_frames / FILM_FPS
    tracks = _durations(movie)
    if any(abs(tracks.get(kind, 0) - seconds) > 0.002 for kind in ("audio", "video")):
        raise RuntimeError("Incomplete reel or audio out of sync")
    return movie, seconds, audio_clips


@state.transaction
def export(directory: Path, out: Path) -> dict:
    """Publish only a complete, checked reel. Never write over campaign footage."""
    raw = Path(out).expanduser()
    # Follow directory aliases and .. before checking reserved media folders.
    # Do not follow the leaf, including a broken or self-referencing link.
    out = raw.parent.resolve() / raw.name
    if out.suffix.lower() != ".mp4" or out.is_symlink():
        raise ValueError("Choose an unlinked .mp4 output path")
    if any(out.is_relative_to(directory / folder) for folder in ("moments", "sessions")):
        raise ValueError("Choose an output outside campaign moments and sessions")
    if out.exists() and (not out.is_file() or out.stat().st_nlink != 1):
        raise ValueError("Cannot replace a linked or special file")
    ledger = directory / "moments.json"
    if ledger.is_symlink() or (ledger.exists() and ledger.stat().st_nlink != 1):
        raise ValueError("Cannot export a linked moments file")
    rows = state.load(directory, "moments", [])
    if not rows:
        raise ValueError("No moments to export")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".reel-") as tmp:
        movie, seconds, audio_clips = _encode(directory, rows, Path(tmp))
        movie.replace(out)
    return {
        "ok": True,
        "path": str(out),
        "clips": len(rows),
        "audio_clips": audio_clips,
        "seconds": round(seconds, 3),
    }
