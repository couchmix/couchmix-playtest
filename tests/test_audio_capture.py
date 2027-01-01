"""The game clock excludes frozen decisions, startup, and shutdown."""

import json
import shutil
import sys
import tempfile
import threading
import wave
from pathlib import Path
from unittest.mock import Mock

import pytest

from playtester import audio, runtime
from playtester.game import FPS
from playtester.session import write_json

TICK = audio.BYTES_PER_TICK
FRAMES = [{"ticks": 0}, {"ticks": 6, "stage_before": "play"}, {"ticks": 10, "stage_before": "menu"}]


def test_only_committed_active_intervals_reach_the_wav(tmp_path):
    capture = audio.Capture(tmp_path)
    track = capture.track = audio.ActivePCM(capture.folder)
    track.feed(b"boot")
    track.begin(0)
    track.feed(b"\x03" * (TICK * 8))
    track.pause(6, tail=0)
    track.feed(b"discard while frozen")
    track.begin(6)
    track.feed(b"\x06" * (TICK * 3))
    track.pause(10, tail=0)
    track.feed(b"discard during shutdown")
    capture.close()
    rows = [json.loads(row) for row in track.index.read_text().splitlines()]
    assert [(r["start"], r["end"], r["offset"], r["bytes"]) for r in rows] == [
        (0, 6, 0, TICK * 6),
        (6, 10, TICK * 6, TICK * 4),
    ]
    expected = b"\x03" * (TICK * 6) + b"\x06" * (TICK * 3) + bytes(TICK)
    assert (capture.folder / "active.pcm").read_bytes() == expected
    write_json(tmp_path / "trace.json", {"frames": FRAMES})
    live = audio.export(tmp_path, 1, 2)
    metrics = audio.finish(tmp_path, capture, FRAMES)
    assert metrics["captured"] and metrics["active_seconds"] == pytest.approx(10 / FPS, abs=1e-6)
    with wave.open(str(tmp_path / "audio.wav")) as saved:
        assert saved.readframes(saved.getnframes()) == expected
    assert not (capture.folder / "active.pcm").exists()
    stopped = audio.export(tmp_path, 1, 2, out_path=tmp_path / "clips/stopped.wav")
    for clip in (live, stopped):
        with wave.open(clip["audio"]) as src:
            assert src.readframes(src.getnframes()) == expected[6 * TICK :]
    with pytest.raises(ValueError, match="separate"):
        audio.export(tmp_path, 0, 2, out_path=tmp_path / "audio.wav")


def test_drain_tail_and_discard_interrupted_action(tmp_path):
    track = audio.ActivePCM(tmp_path / "audio")
    track.begin(0)
    tail = threading.Timer(0.02, track.feed, args=(b"\x04" * TICK,))
    tail.start()
    track.pause(1, tail=1)
    tail.join()
    with pytest.raises(ValueError, match="timeline"):
        track.begin(3)
    track.begin(1)
    track.feed(b"uncommitted")
    track.close()
    assert (tmp_path / "audio/active.pcm").read_bytes() == b"\x04" * TICK


@pytest.mark.parametrize("tool", ["pulseaudio", "parec"])
def test_absent_audio_tools_leave_no_files(tmp_path, monkeypatch, tool):
    monkeypatch.setattr(audio.shutil, "which", lambda name: None if name == tool else name)
    assert audio.start(tmp_path, tmp_path) is None
    assert audio.finish(tmp_path, None, FRAMES) == {"captured": False, "driver": "dummy"}
    assert not (tmp_path / "audio").exists()
    write_json(tmp_path / "trace.json", {"frames": FRAMES})
    with pytest.raises(ValueError, match="No audio"):
        audio.export(tmp_path, 0, 1)
    with pytest.raises(ValueError, match="from"):
        audio.export(tmp_path, -1, 1)


def test_capture_failure_does_not_publish_broken_audio(tmp_path):
    capture = audio.Capture(tmp_path)
    capture.track = audio.ActivePCM(capture.folder)
    capture.track.begin(0)
    capture.track.feed(b"\x03" * (TICK * 6))
    capture.track.pause(6)
    capture.error = "recorder disconnected"
    capture.begin(0)
    capture.pause(5)
    capture.close()
    result = audio.finish(tmp_path, capture, FRAMES)
    assert not result["captured"] and "disconnected" in result["error"]
    assert not (tmp_path / "audio.wav").exists()
    assert not (capture.folder / "active.pcm").exists()
    # A failed old recording may still have a readable partial file on disk.
    (capture.folder / "active.pcm").write_bytes(bytes(TICK * 6))
    write_json(tmp_path / "trace.json", {"frames": FRAMES, "runtime": {"audio": result}})
    with pytest.raises(ValueError, match="Audio capture failed"):
        audio.export(tmp_path, 0, 1)


def test_boot_only_session_removes_unneeded_raw_track(tmp_path):
    capture = audio.Capture(tmp_path)
    capture.track = audio.ActivePCM(capture.folder)
    capture.close()
    # A cancelled game launch stops here, before the driver sees a renderer.
    assert not (capture.folder / "active.pcm").exists()
    result = audio.finish(tmp_path, capture, FRAMES[:1])
    assert not result["captured"] and result["driver"] == "pulse-null-sink"
    assert not (capture.folder / "active.pcm").exists()


@pytest.mark.parametrize("error", [OSError, InterruptedError])
def test_cleanup_partial_start_and_respect_cancellation(tmp_path, monkeypatch, error):
    def fail(capture, rt, server, recorder):
        capture.socket = rt / "native"
        capture.socket.touch()
        raise error("startup")

    monkeypatch.setattr(audio.shutil, "which", lambda name: name)
    monkeypatch.setattr(audio.Capture, "_start", fail)
    if error is InterruptedError:
        with pytest.raises(InterruptedError, match="startup"):
            audio.start(tmp_path, tmp_path)
    else:
        assert audio.start(tmp_path, tmp_path) is None
    assert not (tmp_path / "native").exists()


def test_capture_outlives_game_even_when_save_export_fails(tmp_path, game, monkeypatch):
    renderer = runtime.CouchmixRuntime(
        game, tmp_path, tmp_path, Mock(), save_export=tmp_path / "export"
    )
    renderer.audio = Mock()
    renderer.proc = Mock(returncode=0)
    renderer.proc.poll.return_value = None
    renderer.proc.wait.side_effect = lambda timeout: renderer.audio.close.assert_not_called()
    renderer._export_saves = Mock(side_effect=ValueError("bad save"))
    monkeypatch.setattr(runtime.shutil, "which", lambda tool: None)
    with pytest.raises(ValueError, match="bad save"):
        renderer.close()
    renderer.proc.wait.assert_called_once()
    renderer.audio.close.assert_called_once()


def test_monitor_only_passes_whole_stereo_frames_across_split_reads(tmp_path, monkeypatch):
    capture = audio.Capture(tmp_path)
    capture.track = Mock()
    capture.recorder = Mock()
    pieces = iter([b"a", b"bcdef", b"gh", b""])
    monkeypatch.setattr(audio.os, "read", lambda fd, size: next(pieces))
    capture._drain()
    assert [c.args[0] for c in capture.track.feed.call_args_list] == [b"abcd", b"efgh"]
    assert "closed unexpectedly" in capture.error


@pytest.mark.runtime
@pytest.mark.skipif(
    sys.platform != "linux" or not all(shutil.which(cmd) for cmd in ("pulseaudio", "parec")),
    reason="PulseAudio not installed",
)
def test_private_monitor_drains_between_actions_and_reaps_both_children(tmp_path):
    with tempfile.TemporaryDirectory() as rt:
        capture = audio.start(tmp_path, Path(rt))
        assert capture
        try:
            capture.begin(0)
            assert not capture.error
            capture.pause(1)
            capture.begin(1)
            capture.pause(2)
        finally:
            capture.close()
        assert capture.server.poll() is not None
        assert capture.recorder.poll() is not None
        assert not capture.thread.is_alive()
        assert (tmp_path / "audio/active.pcm").stat().st_size == 2 * TICK
