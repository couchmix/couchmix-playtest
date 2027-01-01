"""Check the encoded streams and the location of an isolated noise burst."""

import json
import random
import shutil
import struct
import subprocess
import wave

import pytest
from PIL import Image

from playtester import film
from playtester.audio import BYTES_PER_TICK, CHANNELS, RATE
from playtester.game import FPS

needs_media = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg and ffprobe required"
)


def pictures(directory, ticks=120):
    folder = directory / "film"
    folder.mkdir()
    with (folder / "index.jsonl").open("w") as index:
        for n, tick in enumerate(range(0, ticks, 5)):
            Image.new("RGB", (96, 54), (tick, 60, 90)).save(folder / f"{n:06}.jpg")
            index.write(json.dumps({"n": n, "tick": tick, "step": 1}) + "\n")


def noise_burst(at, ticks=120):
    pcm = bytearray(BYTES_PER_TICK * ticks)
    noise = random.Random(123)
    for offset in range(at * BYTES_PER_TICK, (at + 4) * BYTES_PER_TICK, 4):
        value = noise.choice((-12000, 12000))
        struct.pack_into("<hh", pcm, offset, value, value)
    return pcm


def write_wav(directory, pcm):
    with wave.open(str(directory / "audio.wav"), "wb") as wav:
        wav.setparams((CHANNELS, 2, RATE, 0, "NONE", ""))
        wav.writeframes(pcm)


def probe(path):
    data = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]
    )
    return {row["codec_type"]: row for row in json.loads(data)["streams"]}


def check_sound(path, ticks, onset):
    assert film.has_audio(path)
    streams = probe(path)
    assert streams["video"]["codec_name"] == "h264"
    assert streams["audio"]["codec_name"] == "aac"
    assert int(streams["audio"]["sample_rate"]) == RATE
    assert streams["audio"]["channels"] == CHANNELS
    assert float(streams["video"]["duration"]) == pytest.approx(ticks / FPS, abs=1 / film.FILM_FPS)
    assert float(streams["audio"]["duration"]) == pytest.approx(ticks / FPS, abs=0.002)
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"]
    )
    heard = [i / RATE for i, (s,) in enumerate(struct.iter_unpack("<h", decoded)) if abs(s) > 4000]
    assert heard[0] == pytest.approx(onset / FPS, abs=0.01)
    assert heard[-1] == pytest.approx((onset + 4) / FPS, abs=0.01)


@needs_media
def test_live_and_stopped_cuts_seek_the_same_audio_ticks(tmp_path):
    pictures(tmp_path)
    (tmp_path / "audio").mkdir()
    raw = tmp_path / "audio/active.pcm"
    raw.write_bytes(noise_burst(43))
    # Tick 29 is inside a video frame. The sound must still begin exactly 14 ticks later.
    check_sound(film.cut(tmp_path, 29, 89, tmp_path / "live.mp4"), 60, 14)
    write_wav(tmp_path, raw.read_bytes())
    raw.write_bytes(noise_burst(65))
    check_sound(film.finish(tmp_path, 120), 120, 43)
    assert not list((tmp_path / "film").glob("*.jpg"))
    check_sound(film.cut(tmp_path, 29, 89, tmp_path / "moments/M01.mp4"), 60, 14)
    (tmp_path / "audio.wav").write_bytes(b"damaged")
    check_sound(film.cut(tmp_path, 29, 89, tmp_path / "recovered.mp4"), 60, 14)
    # Retain audio when only film.mp4 has been archived.
    (tmp_path / "audio.wav").unlink()
    check_sound(film.cut(tmp_path, 29, 89, tmp_path / "archived.mp4"), 60, 14)


@needs_media
def test_missing_or_incomplete_audio_does_not_change_silent_films(tmp_path):
    pictures(tmp_path)
    (tmp_path / "audio").mkdir()
    (tmp_path / "audio/active.pcm").write_bytes(bytes(100))
    early = film.cut(tmp_path, 29, 89, tmp_path / "live.mp4")
    stopped = film.finish(tmp_path, 120)
    later = film.cut(tmp_path, 29, 89, tmp_path / "cut.mp4")
    for path in (early, stopped, later):
        assert not film.has_audio(path)
        assert set(probe(path)) == {"video"}


@needs_media
def test_corrupt_soundtrack_keeps_a_playable_video(tmp_path, caplog):
    pictures(tmp_path)
    (tmp_path / "audio.wav").write_bytes(b"not a wave file")
    path = film.finish(tmp_path, 120)
    assert set(probe(path)) == {"video"}
    assert "Audio mux failed" in caplog.text
    assert not (tmp_path / ".film.writing.mp4").exists()


@needs_media
@pytest.mark.parametrize("ticks", [5, 6, 61])
def test_short_cut_inside_last_picture_keeps_requested_audio_duration(tmp_path, ticks):
    pictures(tmp_path, ticks=ticks)
    write_wav(tmp_path, bytes(BYTES_PER_TICK * ticks))
    made = film.finish(tmp_path, ticks)
    assert set(probe(made)) == {"video", "audio"}
    clipped = film.cut(tmp_path, ticks - 1, ticks, tmp_path / "last.mp4")
    streams = probe(clipped)
    assert int(streams["video"]["nb_frames"]) == 1
    assert float(streams["audio"]["duration"]) == pytest.approx(1 / FPS, abs=0.002)


def test_clip_audio_detection_handles_old_or_unavailable_files(tmp_path, monkeypatch):
    path = tmp_path / "missing.mp4"
    assert not film.has_audio(path)
    path.write_bytes(b"truncated")
    assert not film.has_audio(path)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert not film.has_audio(path)
