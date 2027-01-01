"""Check both streams of the delivered reel, including the timing of the joins."""

import json
import shutil
import subprocess
from array import array
from pathlib import Path

import pytest
from PIL import ImageDraw

from playtester import film, reel_export
from playtester.session import write_json

needs_media = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg and ffprobe required"
)


@pytest.fixture
def camp(tmp_path):
    directory = tmp_path / "private-campaign"
    (directory / "moments").mkdir(parents=True)
    write_json(directory / "campaign.json", {"format": 1})
    return directory


def moment(key):
    return {
        "id": key,
        "clip": f"moments/{key}.mp4",
        "title": f"The climb {key}",
        "question": "Would you go again?",
        "guess": "delight",
        "why": "private rationale",
        "answers": [{"by": "private name", "verdict": "fun"}],
        "session": "/private/session",
        "seconds": 99,
    }


def make_clip(camp, row, video, audio=None):
    # Older ledgers can omit the audio flag. Here it's deliberately wrong.
    row["has_audio"] = not audio
    inputs = ["-f", "lavfi", "-i", f"color={video}"]
    if audio:
        inputs += ["-f", "lavfi", "-i", audio]
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            *inputs,
            "-c:v",
            "libx264",
            "-metadata",
            f"title={camp}/private-session",
            "-metadata:s:v",
            "handler_name=private-session",
            camp / row["clip"],
        ],
        check=True,
    )


def probe(path, seconds):
    data = path.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")
    assert b"private" not in data
    streams = json.loads(
        subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path])
    )["streams"]
    video, audio = streams
    assert (video["codec_name"], video["pix_fmt"]) == ("h264", "yuv420p")
    assert (video["width"], video["height"]) == (960, 540)
    assert (audio["codec_name"], audio["sample_rate"], audio["channels"]) == ("aac", "48000", 2)
    for stream in streams:
        assert float(stream["start_time"]) == pytest.approx(0, abs=0.002)
        assert float(stream["duration"]) == pytest.approx(seconds, abs=0.002)
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a", "-ac", "1", "-f", "s16le", "-"]
    )
    return array("h", decoded)


@needs_media
def test_mixed_reel_keeps_order_and_sound_in_sync(camp, tmp_path, monkeypatch):
    rows = [moment("M09"), moment("M01"), moment("M03")]
    make_clip(camp, rows[0], "red:s=160x120:r=8:d=0.5")
    make_clip(camp, rows[1], "blue:s=160x90:r=24:d=0.75", "sine=d=0.25:r=44100,adelay=100")
    make_clip(camp, rows[2], "red:s=80x80:r=12:d=0.25", "sine=d=1:r=32000")
    write_json(camp / "moments.json", rows)
    original = {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()}
    drawn = []
    draw = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return draw(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    out = tmp_path / "share folder" / "recap.mp4"
    result = reel_export.export(camp, out)
    assert result == {"ok": True, "path": str(out), "clips": 3, "audio_clips": 2, "seconds": 6}
    assert all(path.read_bytes() == data for path, data in original.items())
    for row in rows:
        assert row["title"] in drawn and row["question"] in drawn
    assert all(s not in " ".join(drawn) for s in ("delight", "private", "fun"))

    # One pixel near the top of every frame distinguishes the dark slates from both clips.
    pixels = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            out,
            "-vf",
            "crop=2:2:480:32,scale=1:1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    colors = "".join(
        "R" if pixels[i] > 180 else "B" if pixels[i + 2] > 180 else "."
        for i in range(0, len(pixels), 3)
    )
    assert colors == "." * 18 + "R" * 6 + "." * 18 + "B" * 9 + "." * 18 + "R" * 3
    pcm = probe(out, 6)
    heard = [i / 48000 for i, value in enumerate(pcm) if abs(value) > 1000]
    # The first tone starts 100 ms into the blue clip, then silence fills the short track.
    assert heard[0] == pytest.approx(3.6, abs=0.01)
    assert max(t for t in heard if t < 5) == pytest.approx(3.85, abs=0.01)
    assert min(t for t in heard if t >= 5) == pytest.approx(5.75, abs=0.01)
    assert heard[-1] == pytest.approx(6, abs=0.01)


@needs_media
@pytest.mark.parametrize("sound", [False, True])
def test_single_moment_has_silent_intro_and_stereo_track(camp, sound):
    row = moment("M01")
    make_clip(camp, row, "red:s=96x54:r=12:d=0.08", "sine=d=0.08" if sound else None)
    del row["has_audio"]
    write_json(camp / "moments.json", [row])
    out = camp / "exports/reel.mp4"
    out.parent.mkdir()
    out.write_bytes(b"previous export")
    result = reel_export.export(camp, out)
    assert result["audio_clips"] == int(sound)
    pcm = probe(out, 1.5 + 1 / 12)
    assert not any(pcm[:70000])
    assert (max(pcm[72000:]) > 1000) == sound


def test_export_accepts_relative_output_and_symlinked_parent(camp, tmp_path, monkeypatch):
    def encode(directory, rows, stage):
        movie = stage / "reel.mp4"
        movie.write_bytes(b"movie")
        return movie, 1, 0

    monkeypatch.setattr(reel_export, "_encode", encode)
    write_json(camp / "moments.json", [moment("M01")])
    monkeypatch.chdir(camp)
    alias = camp / "share"
    alias.symlink_to(tmp_path)
    for out in (Path("../relative.mp4"), alias / "shared.mp4"):
        result = reel_export.export(camp, out)
        assert Path(result["path"]).samefile(tmp_path / out.name)
        assert out.read_bytes() == b"movie"


def test_refuses_empty_or_unsafe_inputs_and_output_collisions(camp, tmp_path):
    out = tmp_path / "reel.mp4"
    with pytest.raises(ValueError, match="No moments"):
        reel_export.export(camp, out)
    row = moment("M01")
    clip = camp / row["clip"]
    source = tmp_path / "private.mp4"
    source.write_bytes(b"original")
    write_json(camp / "moments.json", [{**row, "clip": "../private.mp4"}])
    with pytest.raises(ValueError, match="clip"):
        reel_export.export(camp, out)
    write_json(camp / "moments.json", [row])
    for link in (clip.symlink_to, clip.hardlink_to):
        link(source)
        with pytest.raises(ValueError, match="clip|linked"):
            reel_export.export(camp, out)
        clip.unlink()
    clip.write_bytes(b"moment")
    out.symlink_to(source)
    loop = tmp_path / "loop.mp4"
    loop.symlink_to(loop)
    for target in (out, loop, clip, camp / "sessions/a/film.mp4", camp / "moments.json"):
        with pytest.raises(ValueError, match="output"):
            reel_export.export(camp, target)
    for folder in ("moments", "sessions"):
        (camp / folder).mkdir(exist_ok=True)
        alias = tmp_path / folder
        alias.symlink_to(camp / folder)
        with pytest.raises(ValueError, match="output"):
            reel_export.export(camp, alias / "reel.mp4")
    assert source.read_bytes() == b"original" and clip.read_bytes() == b"moment"


def test_interrupted_or_unverified_export_keeps_previous_movie(camp, tmp_path, monkeypatch):
    row = moment("M01")
    write_json(camp / "moments.json", [row])
    (camp / row["clip"]).write_bytes(b"source")
    out = tmp_path / "reel.mp4"
    out.write_bytes(b"previous export")
    monkeypatch.setattr(reel_export, "_durations", lambda path: {"video": 1.0})

    def interrupt(source, movie):
        movie.write_bytes(b"partial")
        raise KeyboardInterrupt

    monkeypatch.setattr(film, "_ffmpeg", interrupt)
    with pytest.raises(KeyboardInterrupt):
        reel_export.export(camp, out)
    monkeypatch.setattr(film, "_ffmpeg", lambda source, movie: movie.write_bytes(b"incomplete"))
    with pytest.raises(RuntimeError, match="Incomplete"):
        reel_export.export(camp, out)
    assert out.read_bytes() == b"previous export"
    assert set(tmp_path.iterdir()) == {camp, out}


@needs_media
def test_full_range_recording_is_converted_to_limited_range(camp, tmp_path):
    row = moment("M01")
    make_clip(camp, row, "black:s=960x540:r=12:d=0.5,scale=out_range=pc,format=yuvj420p")
    write_json(camp / "moments.json", [row])
    out = tmp_path / "recap.mp4"
    reel_export.export(camp, out)
    probe(out, 2)
    # Check the luma itself, not just the container flag.
    pixel = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            "1.75",
            "-i",
            out,
            "-frames:v",
            "1",
            "-vf",
            "crop=2:2",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    assert pixel[0] == pytest.approx(16, abs=2)
