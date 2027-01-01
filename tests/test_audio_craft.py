"""A listener's observations, a listening gap and a run without capture are distinct."""

import json
import shutil
import subprocess
import wave

import pytest

import cli
from playtester import briefing, craft, goals, scope, state
from playtester.campaign import init_campaign
from playtester.mcp_server import dispatch_tool
from playtester.session import write_json


def capture(folder):
    trace = state.load(folder, "trace", {})
    trace["runtime"] = {"audio": {"captured": True, "driver": "pulse-null-sink"}}
    write_json(folder / "trace.json", trace)


def wav(path):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 48000, 0, "NONE", ""))
        stream.writeframes(bytes(19200))
    return path


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)
    capture(trial_factory("campaign/sessions/new", source="live", with_review=False))
    trial_factory("campaign/sessions/old", source="live", with_review=False)
    return folder


def test_only_a_captured_live_session_requires_listening(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)
    assert not any("--unassessed-listener" in gap for gap in craft.missing(folder))
    trial_factory("campaign/sessions/old", source="live", with_review=False)
    capture(trial_factory("campaign/sessions/sweep", source="discover", with_review=False))
    newer = trial_factory("campaign/sessions/new", source="live", with_review=False)
    trace = state.load(newer, "trace", {})
    trace["runtime"] = {"audio": {"captured": False, "driver": "dummy"}}
    write_json(newer / "trace.json", trace)
    result = craft.look(folder, "world", "Shadows are aligned", at=["new:3"])
    assert "audio" not in result["remaining"]
    for kwargs in ({"at": ["old:4"]}, {"unassessed_listener": True}):
        with pytest.raises(ValueError, match="no captured audio"):
            craft.look(folder, "audio", "A note", **kwargs)
    capture(newer)
    gaps = briefing.gate(folder)["by_part"]["look"]
    assert any("--unassessed-listener" in gap for gap in gaps)
    assert "audio" in craft.look(folder, "hud", "Clear signs", at=["new:3"])["remaining"]


def test_deferral_is_explicit_not_absence_and_works_through_cli(camp, capsys):
    args = [
        "campaign",
        "look",
        str(camp),
        "audio",
        "--unassessed-listener",
        "--note",
        "No listener available to judge the clips",
    ]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    row = result["look"]
    assert row["unassessed_listener"] and not row["absent"]
    assert row["at"] == row["clips"] == row["images"] == []
    assert "audio" not in result["remaining"] and "world" in result["remaining"]
    assert not any("--unassessed-listener" in gap for gap in craft.missing(camp))


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({}, "--clip"),
        ({"absent": True}, "--absent"),
        ({"images": ["sessions/new/screens/003.jpg"]}, "--image"),
        ({"at": ["old:2"]}, "no captured audio"),
        ({"at": ["new:0"]}, "boot"),
        ({"at": ["new:4"], "unassessed_listener": True}, "just a note"),
        ({"clips": ["fake.wav"], "unassessed_listener": True}, "just a note"),
    ],
)
def test_cannot_substitute_unheard_evidence(camp, kwargs, message):
    with pytest.raises(ValueError, match=message):
        craft.look(camp, "audio", "A note", **kwargs)
    assert not state.load(camp, "looks", [])


def test_audio_only_flags_do_not_bypass_visual_checks(camp):
    with pytest.raises(ValueError, match="only for audio"):
        craft.look(camp, "motion", "No listener", unassessed_listener=True)
    with pytest.raises(ValueError, match="only for audio"):
        craft.look(camp, "hud", "Clear", at=["new:4"], clips=["fake.wav"])


def test_live_audio_citations_must_be_test_moves(camp):
    session = camp / "sessions/new"
    trace = state.load(session, "trace", {})
    trace["frames"][1]["stage_before"] = "access"
    trace["frames"][2]["source"] = "branch"
    write_json(session / "trace.json", trace)
    for frame in (1, 2):
        with pytest.raises(ValueError, match="access|replayed"):
            craft.look(camp, "audio", "Warm effects", at=[f"new:{frame}"])
    row = craft.look(camp, "audio", "Pause cuts the footsteps", at=["new:3", "sessions/new:4"])[
        "look"
    ]
    assert row["at"] == ["new:3", "new:4"] and not row["unassessed_listener"]


def test_clips_must_have_audio_and_stay_inside_the_campaign(camp):
    real = wav(camp / "evidence/recording.wav")
    broken = camp / "evidence/broken.wav"
    broken.write_bytes(real.read_bytes()[:-4])
    wrong = wav(camp / "sessions/old/audio.wav")
    external = wav(camp.parent / "external.wav")
    link = camp / "evidence/outside.wav"
    link.symlink_to(external)
    bad_video = camp / "evidence/broken.mp4"
    bad_video.write_bytes(b"not an mp4")
    for path in (broken, link, external, wrong, bad_video, camp / "sessions/new/screens/003.jpg"):
        with pytest.raises(ValueError, match="clip|WAV|outside"):
            craft.look(camp, "audio", "Test audio", clips=[str(path)])
    args = ["look", str(camp), "audio", "--clip", str(real), "--note", "No audible music"]
    result = dispatch_tool("campaign_command", {"args": args})
    row = result["look"]
    assert row["clips"] == ["evidence/recording.wav"] and not row["unassessed_listener"]
    assert not row["at"] and "audio" not in result["remaining"]


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="Needs media tools"
)
def test_mp4_clip_requires_a_real_audio_track(camp):
    for soundtrack in (False, True):
        path = camp / f"evidence/sample-{soundtrack}.mp4"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=size=32x32"]
        if soundtrack:
            cmd += ["-f", "lavfi", "-i", "anullsrc"]
        subprocess.run([*cmd, "-t", "0.2", str(path)], check=True)
        if soundtrack:
            assert craft.look(camp, "audio", "The entire clip is silent", clips=[path])["look"][
                "clips"
            ]
        else:
            with pytest.raises(ValueError, match="recorded audio"):
                craft.look(camp, "audio", "The entire clip is silent", clips=[path])


def test_targeted_visual_and_audio_checks_are_independent(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["7"])
    capture(trial_factory("campaign/sessions/run", source="live", with_review=False))
    goals.close(folder, "G01", "reached", at=["run:3"])
    goals.close(folder, "G02", "reached", at=["run:7"], reason="Opened the gate")
    check = {"at": ["run:8"], "reason": "Checked the route", "absent": {}}
    craft.look(folder, "audio", "No listener", unassessed_listener=True)
    assert len(craft.missing(folder)) == 1
    with pytest.raises(ValueError, match="Inspect the requested content"):
        scope.audit(folder, **check)
    craft.look(folder, "world", "Paving clearly marks the path", at=["run:4"])
    assert not craft.missing(folder)
    scope.audit(folder, **check)
    assert scope.summary(state.active_goals(folder), folder)["audited"]
    craft.look(folder, "audio", "Soft footsteps", at=["run:5"])
    assert not scope.summary(state.active_goals(folder), folder)["audited"]
    assert not craft.missing(folder)


def test_audio_alone_cannot_replace_the_targeted_visual_pass(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["7"])
    capture(trial_factory("campaign/sessions/run", source="live", with_review=False))
    state.save(
        folder, "looks", [{"id": "K01", "surface": "audio", "absent": True, "note": "No music"}]
    )
    assert craft.audio_missing(folder)
    result = craft.look(folder, "audio", "The chime starts on contact", at=["run:4"])
    assert not craft.audio_missing(folder)
    assert len(result["remaining"]) == 1 and "Inspect the requested" in result["remaining"][0]


def test_targeted_visual_pass_cannot_stand_in_for_listening(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["7"])
    capture(trial_factory("campaign/sessions/run", source="live", with_review=False))
    goals.close(folder, "G01", "reached", at=["run:3"])
    goals.close(folder, "G02", "reached", at=["run:7"], reason="Opened the gate")
    outcome = craft.look(folder, "hud", "Timer near the exit", at=["run:4"])
    assert "--unassessed-listener" in outcome["remaining"][0]
    with pytest.raises(ValueError, match="--unassessed-listener"):
        scope.audit(folder, at=["run:8"], reason="Checked the room", absent={})
