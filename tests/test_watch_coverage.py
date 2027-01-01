"""A watch pass must cover the live interval in every promised stream."""

import shutil
import subprocess
import wave
from unittest.mock import Mock

import pytest

from playtester import film, state, watcher
from playtester.audio import CHANNELS, RATE
from playtester.game import FPS
from playtester.session import write_json

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg and ffprobe required"
)


@pytest.fixture
def session(trial_factory):
    # Boot at tick zero, then twenty half-second live actions.
    folder = trial_factory("camp/sessions/run", total=21, source="live", with_review=False)
    trace = state.load(folder, "trace", {})
    write_json(folder.parents[1] / "campaign.json", {"format": 2, "game": trace["game"]})
    return folder


def record(session, *, video=10, audio=None):
    scene = f"testsrc2=s=96x54:r={film.FILM_FPS}:d={video}"
    inputs = ["-f", "lavfi", "-i", scene]
    if audio is not None:
        inputs += ["-f", "lavfi", "-i", f"sine=r={RATE}:d={audio}", "-ac", str(CHANNELS)]
    subprocess.run(
        ["ffmpeg", "-v", "error", *inputs, "-c:v", "libx264", session / "film.mp4"],
        check=True,
    )


def assert_rejected(session, out, **options):
    camp = session.parents[1]
    with pytest.raises(ValueError):
        watcher.prepare(camp, out_dir=out, **options)
    assert watcher.listing(camp)["passes"] == []
    assert not (camp / "watch").exists() or not any((camp / "watch").iterdir())
    assert not out.exists() or not any(out.iterdir())


@pytest.mark.parametrize("audio", [None, 10])
def test_short_video_cannot_be_padded_to_match_trace(session, tmp_path, audio):
    record(session, video=1, audio=audio)
    assert_rejected(session, tmp_path / "view")


def test_short_wav_cannot_fall_back_to_full_embedded_track(session, tmp_path):
    record(session, audio=10)
    with wave.open(str(session / "audio.wav"), "wb") as wav:
        wav.setparams((CHANNELS, 2, RATE, 0, "NONE", ""))
        wav.writeframes(bytes(RATE * CHANNELS * 2))
    assert_rejected(session, tmp_path / "view")


def test_short_embedded_audio_in_full_length_film(session, tmp_path):
    record(session, audio=1)
    assert_rejected(session, tmp_path / "view")


def test_live_cut_propagates_strict_audio(tmp_path, monkeypatch):
    (tmp_path / "film").mkdir()
    (tmp_path / "film/index.jsonl").write_text('{"n": 0, "tick": 0}\n')
    encode = Mock()
    monkeypatch.setattr(film, "_encode_mp4", encode)
    film.cut(tmp_path, 0, FPS, tmp_path / "clip.mp4", strict_audio=True)
    assert encode.call_args.kwargs["live"] and encode.call_args.kwargs["strict_audio"]


@pytest.mark.parametrize("extra_frames", [-2, 2])
def test_wrong_second_export_duration_discards_both_clips(
    session, tmp_path, monkeypatch, extra_frames
):
    record(session)
    cut = film.cut

    def wrong_second_cut(folder, start, end, out, **kwargs):
        if start:
            start -= extra_frames * FPS // film.FILM_FPS
        return cut(folder, start, end, out, **kwargs)

    monkeypatch.setattr(film, "cut", wrong_second_cut)
    assert_rejected(session, tmp_path / "view", chunk_seconds=5, overlap=0)


def test_video_only_accepts_subframe_rounding(session, tmp_path):
    record(session)
    trace = state.load(session, "trace", {})
    trace["frames"][-1]["ticks"] += 1
    write_json(session / "trace.json", trace)
    result = watcher.prepare(session.parents[1], out_dir=tmp_path / "view")
    assert result["pass"]["audio_clips"] == 0
    assert result["pass"]["seconds"] == round(10 + 1 / FPS, 3)
    assert (tmp_path / "view/clip-01.mp4").is_file()
