"""Synthetic stereo PCM verifies timing and channel boundaries without an audio device."""

import json
import math
import struct
import wave

import pytest

from playtester.audio_metrics import aggregate, measure
from playtester.game import FPS

RATE = 48000
PER_TICK = RATE // FPS


def write(path, pcm, *, rate=RATE, channels=2, width=2):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return path


def block(ticks, left=0, right=None):
    return struct.pack("<hh", left, left if right is None else right) * (ticks * PER_TICK)


def timeline(*moves):
    return [{"ticks": t, "stage_before": stage} for t, stage in moves]


def test_levels_count_both_channels_and_time_starts_at_zero(tmp_path):
    path = write(tmp_path / "audio.wav", block(30, 16384, 0))
    report = measure(path, [{"ticks": 0, "source": "boot"}, {"ticks": 30, "stage_before": "Play"}])
    assert report["captured"] and report["driver"] == "pulse-null-sink"
    assert report["sample_rate"] == 48000 and report["channels"] == 2
    assert report["transcript"] is None
    assert report["active_seconds"] == 0.5
    assert report["rms_dbfs"] == -9.03 and report["peak_dbfs"] == -6.02
    assert report["clip_count"] == report["discontinuity_count"] == 0
    assert list(report["by_stage"]) == ["play"]
    assert report["by_stage"]["play"]["rms_dbfs"] == report["rms_dbfs"]


def test_silent_gameplay_uses_elapsed_time_and_excludes_menu(tmp_path):
    pcm = block(6) + block(6, 32) + block(6, 33) + block(3)
    trace = timeline((6, "menu"), (12, "play"), (18, "combat"), (21, "play"))
    report = measure(write(tmp_path / "game.wav", pcm), trace)
    assert report["silent_play_fraction"] == 0.6
    assert report["silent_play_frames"] == 9 * PER_TICK
    assert report["play_frames"] == 15 * PER_TICK
    stages = report["by_stage"]
    assert stages["play"]["silent_play_fraction"] == 1
    assert stages["play"]["active_seconds"] == 0.15
    assert stages["combat"]["silent_play_fraction"] == 0
    assert stages["menu"]["silent_play_fraction"] is None
    assert stages["menu"]["peak_dbfs"] is None and stages["menu"]["rms_dbfs"] is None
    json.dumps(report, allow_nan=False)


def test_untagged_audio_and_adjacent_inputs(tmp_path):
    path = write(tmp_path / "game.wav", block(3) + block(3, 512))
    untagged = measure(path, [])
    assert untagged["silent_play_fraction"] is None
    assert untagged["by_stage"]["untagged"]["active_seconds"] == 0.1
    # Two inputs within the same analysis window must not change quiet time.
    assert measure(path, timeline((3, "play"), (6, " PLAY "))) == measure(
        path, timeline((6, "play"))
    )
    assert measure(path, timeline((6, "play")))["silent_play_fraction"] == 0


def test_near_clipping_counts_samples_without_comparing_left_to_right(tmp_path):
    pcm = block(6, 30934, -30934) + block(6, 30935, -30935)
    report = measure(write(tmp_path / "clip.wav", pcm), timeline((12, "play")))
    assert report["clip_count"] == 2 * 6 * PER_TICK
    assert report["peak_dbfs"] == -0.5
    assert report["discontinuity_count"] == 0


def test_discontinuities_cross_windows_and_stages_without_double_counting_stereo(tmp_path):
    pcm = block(6, 32767, 0) + block(6, -32768, 0) + block(1, 32767, -32768) + block(1, 32767, 0)
    report = measure(write(tmp_path / "jump.wav", pcm), timeline((12, "play"), (14, "result")))
    assert report["discontinuity_count"] == 3
    assert report["by_stage"]["play"]["discontinuity_count"] == 1
    assert report["by_stage"]["result"]["discontinuity_count"] == 2
    assert report["peak_dbfs"] == 0


@pytest.mark.parametrize("paused,unchanged", [(1000, True), (950, True), (600, False), (0, False)])
def test_pause_compares_only_adjacent_levels(tmp_path, paused, unchanged):
    pcm = block(45) + block(30, 1000) + block(30, paused) + block(45, 3000)
    trace = timeline((75, "combat"), (150, "pause"))
    report = measure(write(tmp_path / "game.wav", pcm), trace)
    assert report["pause_checks"] == 1 and report["pause_audio_leak"] is unchanged
    assert report["by_stage"]["pause"]["pause_audio_leak"] is unchanged
    assert report["by_stage"]["combat"]["pause_audio_leak"] is None


@pytest.mark.parametrize("paused,unchanged", [(1000, True), (0, False), (250, False)])
def test_last_play_move_can_already_contain_paused_audio(tmp_path, paused, unchanged):
    # Three moves then Start with a long rest. All four are tagged as gameplay.
    pcm = block(45, 4000) + block(35, 1000) + block(75, paused)
    path = write(tmp_path / "mix.wav", pcm)
    trace = timeline((45, "play"), (55, "play"), (75, "play"), (125, "play"), (155, "menu"))
    trace[3]["input"] = "start:5:45"
    report = measure(path, trace)
    assert report["pause_checks"] == 1 and report["pause_audio_leak"] is unchanged
    assert report["by_stage"]["menu"]["pause_audio_leak"] is unchanged

    # Introducing the move boundaries must not retag the rest, change sample
    # pair continuity or move the 100 ms silence windows.
    single = measure(path, timeline((125, "play"), (155, "menu")))
    for metrics in (single, report):
        for row in (metrics, *metrics["by_stage"].values()):
            row.pop("pause_checks")
            row.pop("pause_audio_leak")
    assert report == single


def test_pause_can_use_contiguous_combat_before_a_play_transition(tmp_path):
    path = write(tmp_path / "mix.wav", block(6, 1000) + block(80, 250))
    trace = timeline((6, "combat"), (56, "play"), (86, "pause"))
    assert measure(path, trace)["pause_audio_leak"] is False


def test_too_little_prior_play_falls_back_to_the_last_move(tmp_path):
    pcm = block(40, 1000) + block(6) + block(5, 1000) + block(80, 250)
    trace = timeline((40, "play"), (46, "result"), (51, "play"), (101, "play"), (131, "pause"))
    report = measure(write(tmp_path / "mix.wav", pcm), trace)
    assert report["pause_audio_leak"] is True


def test_aggregate_avoids_negative_zero_from_nearly_full_scale_audio():
    rows = [
        {"captured": True, "active_seconds": n, "rms_dbfs": db} for n, db in [(9, 0), (1, -0.01)]
    ]
    rms = aggregate([{"audio": row} for row in rows])["rms_dbfs"]
    assert rms == 0.0 and math.copysign(1, rms) == 1


def test_pause_requires_audible_gameplay_immediately_before_it(tmp_path):
    pcm = block(6) + block(12, 512) + block(2, 512) + block(6, 512)
    trace = timeline((6, "play"), (12, "menu"), (18, "result"), (20, "play"), (26, "pause"))
    report = measure(write(tmp_path / "game.wav", pcm), trace)
    assert report["pause_checks"] == 0 and report["pause_audio_leak"] is None


def test_one_unchanged_menu_transition_among_several_is_an_advisory(tmp_path):
    pcm = block(6, 512) + block(6) + block(12, 512)
    trace = timeline((6, "play"), (12, "menu"), (18, "play"), (24, "menu"))
    report = measure(write(tmp_path / "game.wav", pcm), trace)
    assert report["pause_checks"] == 2 and report["pause_audio_leak"] is True
    assert report["by_stage"]["menu"]["pause_checks"] == 2


@pytest.mark.parametrize("options", [{"channels": 1}, {"rate": 44100}, {"width": 1}])
def test_bad_formats(tmp_path, options):
    path = write(tmp_path / "bad.wav", block(6), **options)
    with pytest.raises(ValueError, match="48 kHz"):
        measure(path, [])


@pytest.mark.parametrize("ticks", [[3], [12], [-1, 6], [4, 3, 6], [True, 6], [6.0]])
def test_misaligned_or_invalid_ticks(tmp_path, ticks):
    path = write(tmp_path / "bad.wav", block(6))
    with pytest.raises(ValueError, match="ticks"):
        measure(path, [{"ticks": n} for n in ticks])


def test_truncated_recording(tmp_path):
    path = write(tmp_path / "bad.wav", block(6))
    path.write_bytes(path.read_bytes()[:-4])
    with pytest.raises(ValueError, match="Truncated"):
        measure(path, timeline((6, "play")))


def test_constant_memory_reads_even_for_one_long_move(tmp_path, monkeypatch):
    path = write(tmp_path / "game.wav", block(10 * FPS, 1200, -2000))
    read = wave.Wave_read.readframes

    def bounded(wav, count):
        assert 0 < count <= RATE // 10
        return read(wav, count)

    monkeypatch.setattr(wave.Wave_read, "readframes", bounded)
    report = measure(path, timeline((8 * FPS, "play"), (9 * FPS, "play"), (10 * FPS, "menu")))
    assert report["active_seconds"] == 10
