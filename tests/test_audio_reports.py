"""Keep recorded signal, listening evidence and missing sound distinct in both reports."""

import wave
from pathlib import Path

import pytest

from playtester import audio_metrics, campaign_page, craft, goals, state, verdicts
from playtester.campaign import compute_coverage, init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    trial_factory("camp/sessions/old", source="live", with_review=False)
    for name, frames, sample in (("loud", 5, 16384), ("quiet", 9, 0)):
        session = trial_factory(
            f"camp/sessions/{name}", total=frames, source="live", with_review=False
        )
        trace = state.read_trace(folder, name)
        path = session / "audio.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", ""))
            wav.writeframes(sample.to_bytes(2, "little") * 48000 * (frames - 1))
        trace["runtime"] = {"audio": audio_metrics.measure(path, trace["frames"])}
        write_json(session / "trace.json", trace)
    goals.close(folder, "G01", "reached", at=["loud:3"])
    return folder


def test_mixed_coverage_weights_signal_by_duration_and_silence_by_play(camp):
    coverage = compute_coverage(camp)
    track = coverage["audio"]
    assert coverage["audio_captured"] and coverage["sessions_total"] == 3
    assert track["sessions"] == 2 and track["active_seconds"] == 6
    assert track["rms_dbfs"] == pytest.approx(-10.79, abs=0.01)
    assert track["peak_dbfs"] == -6.02
    assert track["silent_play_fraction"] == 0.75
    assert track["by_stage"]["play"]["rms_dbfs"] == -12.04
    assert track["by_stage"]["menu"]["silent_play_fraction"] is None
    assert track["by_stage"]["menu"]["active_seconds"] == 2


def publications(folder):
    render_campaign(folder)
    packet = Path(verdicts.packet(folder)["packet"])
    return [
        (folder / "index.html").read_text(),
        (folder / "summary.md").read_text(),
        packet.read_text(),
    ]


def test_listening_gap_is_explicit_until_replaced_with_evidence(camp):
    for report in publications(camp):
        assert "listening review pending" in report
        assert "RMS -6.02 dBFS" in report and "quiet play 100.0%" in report
        assert "sessions/loud/audio.wav" in report and "sessions/old/audio.wav" not in report
    craft.look(camp, "audio", "Cannot play recordings here", unassessed_listener=True)
    for report in publications(camp):
        assert "Captured, not listened to (no audio listener)" in report
        assert "Cannot play recordings here" in report
    craft.look(
        camp, "audio", "Steady tone throughout", clips=["sessions/loud/audio.wav"], at=["loud:3"]
    )
    (camp / "sessions/quiet/audio.wav").unlink()
    for report in publications(camp):
        assert "Listening notes" in report and "Steady tone throughout" in report
        assert "sessions/loud/screens/003.jpg" in report
        assert (
            "Cannot play recordings here" not in report and "sessions/quiet/audio.wav" not in report
        )
    assert state.load(camp, "looks", [])[0]["unassessed_listener"]


def test_recording_and_boot_only_are_distinct_from_dummy(tmp_path, game, trial_factory):
    folder = tmp_path / "new"
    init_campaign(game.repo, folder)
    session = trial_factory("new/sessions/fresh", source="live", with_review=False)
    trace = state.read_trace(folder, "fresh")
    track = {"captured": False, "driver": "pulse-null-sink", "recording": True}
    trace["runtime"] = {"audio": track}
    write_json(session / "trace.json", trace)
    with pytest.raises(ValueError, match="live stop"):
        craft.look(folder, "audio", "Nobody listening", unassessed_listener=True)
    track.pop("recording")
    write_json(session / "trace.json", trace)
    for text in (
        campaign_page.audio_notice(compute_coverage(folder)),
        " ".join(verdicts._facts({"fresh": trace})),
    ):
        assert "No active game audio" in text and "dummy" not in text


def test_failed_capture_is_disclosed_alongside_working_capture(camp):
    trace = state.read_trace(camp, "old")
    trace["runtime"] = {"audio": {"captured": False, "error": "monitor failed"}}
    write_json(camp / "sessions/old/trace.json", trace)
    for report in publications(camp):
        assert "capture failed" in report.lower() and "RMS -6.02 dBFS" in report


def test_playback_uses_the_soundtrack_of_each_clip():
    moment = {
        "id": "M01",
        "title": "Bell",
        "guess": "unsure",
        "clip": "bell.mp4",
        "question": "Clear?",
        "why": "",
        "answers": [],
    }
    assert "<video controls loop muted playsinline" in campaign_page._moment(moment)
    assert "<video controls loop playsinline" in campaign_page._moment(
        {**moment, "has_audio": True}
    )
