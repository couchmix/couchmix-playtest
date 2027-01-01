"""Blind observations are advisory. Derive all links and evidence from campaign data."""

import shutil
import subprocess
import wave

import pytest
from PIL import Image

from playtester import film, review, state
from playtester import watch_observations as watch
from playtester.game import FPS
from playtester.session import write_json

NOTE = {
    "clip": "clip-01.mp4",
    "start_s": 2.5,
    "end_s": 3,
    "kind": "motion",
    "confidence": "medium",
    "summary": "A brief change in direction",
}


@pytest.fixture
def camp(tmp_path):
    source = tmp_path / "sessions/play"
    source.mkdir(parents=True)
    write_json(tmp_path / "campaign.json", {"format": 2, "phase": "done"})
    trace = {
        "mode": "live",
        "state": "complete",
        "frames": [
            {"id": i, "source": kind, "ticks": i * FPS}
            for i, kind in enumerate(["boot", "branch", "branch"] + ["live"] * 10)
        ],
    }
    write_json(source / "trace.json", trace)
    (source / "film.mp4").touch()
    clip = {
        "session": "play",
        "start_tick": 2 * FPS,
        "end_tick": 11 * FPS,
        "trace_digest": review.digest(trace),
        "pause_seconds": [0, 2, 3.5, 7],
        "edge_pause_seconds": [-0.25, 9.25],
        "approx_frames": list(range(3, 12)),
        "has_audio": True,
    }
    prepared = {
        "id": "W01",
        "status": "prepared",
        "clips": 2,
        "seconds": 10,
        "audio_clips": 1,
        "sessions": ["play"],
    }
    private = tmp_path / "watch/W01"
    private.mkdir(parents=True)
    clips = {"clip-01.mp4": clip, "clip-02.mp4": dict(clip, has_audio=False)}
    write_json(private / "timeline.json", {"clips": clips})
    write_json(tmp_path / "watch.json", {"passes": [prepared], "observations": []})
    write_json(
        tmp_path / "findings.json",
        [
            {"id": "F01", "session": "play", "frames": [1, 9]},
            {"id": "F02", "session": "play", "frames": [8, 8]},
            {"id": "F03", "session": "elsewhere", "frames": [5]},
            {"id": "F04", "session": None, "lines": ["L01"]},
        ],
    )
    write_json(
        tmp_path / "moments.json",
        [
            {"id": "M01", "session": "play", "start": 1, "end": 10},
            {"id": "M02", "session": "play", "start": 9, "end": 11},
        ],
    )
    return tmp_path


def submit(camp, batch, watcher="Viewer", relation="fresh-agent", pass_id="W01"):
    return watch.submit(camp, pass_id, watcher=watcher, relation=relation, observations=batch)


@pytest.mark.parametrize("operation", ["submit", "resolve"])
def test_old_campaign_cannot_change_watch_ledger(camp, operation):
    if operation == "resolve":
        submit(camp, [NOTE])
    write_json(camp / "campaign.json", {"format": 1})
    original = (camp / "watch.json").read_bytes()
    with pytest.raises(ValueError, match="old format"):
        if operation == "submit":
            submit(camp, [NOTE])
        else:
            watch.resolve(camp, "WO01", status="filed", finding="F01")
    assert (camp / "watch.json").read_bytes() == original


def test_batch_is_approximate_and_nearby_is_only_a_hint(camp):
    result = submit(
        camp,
        [
            NOTE,
            dict(NOTE, kind="audio", start_s=0.1, end_s=0.25),
            dict(NOTE, kind="audio", start_s=8.75, end_s=9),
            dict(NOTE, kind="visual", confidence="low"),
            dict(NOTE, kind="motion", start_s=2.501, end_s=2.999),
            dict(NOTE, kind="highlight", start_s=0.99, end_s=1.01),
        ],
    )
    assert result["ok"]
    assert result["pass"]["status"] == "submitted"
    assert result["pass"]["watcher"] == "Viewer"
    assert result["pass"]["relation"] == "fresh-agent"
    batch = result["observations"]
    assert batch[0] == {
        **NOTE,
        "id": "WO01",
        "pass_id": "W01",
        "session": "play",
        "tick_range": [270, 300],
        "approx_frames": [5],
        "near_pause": True,
        "pause_count": 2,
        "nearby": ["F02", "M01"],
        "status": "open",
    }
    assert [r["pause_count"] for r in batch] == [2, 2, 1, 0, 0, 0]
    assert [r["near_pause"] for r in batch] == [True, True, True, False, False, False]
    assert batch[4]["nearby"] == ["M01"]  # 3.001s from F02, even after tick rounding
    assert batch[1]["approx_frames"] == [3]
    assert batch[2]["approx_frames"] == [11]
    assert batch[-1]["approx_frames"] == [3, 4]
    assert batch[-1]["tick_range"] == [179, 181]
    assert all(r["status"] == "open" and "strip" not in r for r in batch)
    assert state.load(camp, "watch", {})["observations"] == batch
    assert state.load(camp, "campaign", {})["phase"] == "done"
    with pytest.raises(ValueError, match="already"):
        submit(camp, [])


@pytest.mark.parametrize(
    "batch",
    [
        None,
        {},
        [None],
        [{"clip": "clip-01.mp4"}],
        [dict(NOTE, status="dismissed")],
        [dict(NOTE, kind="other")],
        [dict(NOTE, kind="audio", clip="clip-02.mp4")],
        [dict(NOTE, confidence=1)],
        [dict(NOTE, clip="../film.mp4")],
        [dict(NOTE, clip=["clip-01.mp4"])],
        [dict(NOTE, summary=" ")],
        [dict(NOTE, summary=123)],
        [dict(NOTE, start_s=True)],
        [dict(NOTE, start_s="1")],
        [dict(NOTE, start_s=-0.1)],
        [dict(NOTE, start_s=float("nan"))],
        [dict(NOTE, start_s=3)],
        [dict(NOTE, end_s=float("inf"))],
        [dict(NOTE, end_s=9.01)],
        [dict(NOTE, confidence="high"), dict(NOTE, end_s=0)],
    ],
)
def test_invalid_submission_never_publishes_partial_batch(camp, batch):
    original = (camp / "watch.json").read_bytes()
    with pytest.raises(ValueError):
        submit(camp, batch)
    assert (camp / "watch.json").read_bytes() == original
    assert not (camp / "watch/W01/evidence").exists()


def test_no_leads_still_requires_an_independent_watcher_and_current_recording(camp):
    for args in ({"relation": "self"}, {"watcher": " "}, {"pass_id": "../other"}):
        with pytest.raises(ValueError):
            submit(camp, [], **args)
    path = camp / "sessions/play/trace.json"
    trace = state.read_trace(camp, "play")
    write_json(path, dict(trace, updated=True))
    with pytest.raises(ValueError, match="changed"):
        submit(camp, [])
    write_json(path, trace)
    result = submit(camp, [], relation="other-model")
    assert result["pass"]["status"] == "submitted" and result["observations"] == []


def test_observation_ids_continue_across_passes(camp):
    submit(camp, [NOTE])
    data = state.load(camp, "watch", {})
    data["passes"].append(dict(data["passes"][0], id="W02", status="prepared"))
    shutil.copytree(camp / "watch/W01", camp / "watch/W02")
    write_json(camp / "watch.json", data)
    (row,) = submit(camp, [NOTE], pass_id="w02")["observations"]
    assert row["id"] == "WO02" and row["pass_id"] == "W02"


@pytest.mark.parametrize("status,field", [("filed", "finding"), ("duplicate", "of")])
def test_triage_rejects_a_finding_dropped_since_submission(camp, status, field):
    submit(camp, [NOTE])
    write_json(camp / "findings.json", [{"id": "F02", "status": "dropped"}])
    with pytest.raises(ValueError, match="dropped"):
        watch.resolve(camp, "WO01", status=status, **{field: "F02"})
    assert state.load(camp, "watch", {})["observations"][0]["status"] == "open"


def test_triage_checks_disposition_and_references(camp):
    submit(camp, [NOTE] * 5)
    for args in (
        {"status": "open"},
        {"status": "filed", "finding": "M01"},
        {"status": "filed", "finding": "F99"},
        {"status": "filed", "finding": "F01", "reason": "extra"},
        {"status": "clipped", "moment": "F01"},
        {"status": "duplicate", "of": "WO02"},
        {"status": "dismissed"},
        {"status": "dismissed", "reason": " "},
    ):
        with pytest.raises(ValueError):
            watch.resolve(camp, "WO01", **args)
    for i, (status, field, value) in enumerate(
        [
            ("filed", "finding", "F01"),
            ("clipped", "moment", "M01"),
            ("duplicate", "of", "F02"),
            ("duplicate", "of", "M02"),
            ("dismissed", "reason", "Matches a recording pause"),
        ],
        1,
    ):
        result = watch.resolve(camp, f"WO{i:02}", status=status, **{field: value})
        assert result["ok"] and result["observation"][field] == value
        assert result["observation"]["status"] == status
    with pytest.raises(ValueError, match="already"):
        watch.resolve(camp, "WO01", status="clipped", moment="M01")
    assert state.load(camp, "campaign", {})["phase"] == "done"


@pytest.mark.parametrize("fail_at", ["strip", "save"])
def test_failed_evidence_or_ledger_write_can_be_retried(camp, monkeypatch, fail_at):
    def strip(source, start, end, out):
        assert source == camp / "sessions/play" and (start, end) == (240, 330)
        out.write_bytes(b"strip")
        if fail_at == "strip" and out.stem == "WO02":
            raise OSError("strip failed")

    def bad_save(directory, name, data):
        write_json(directory / f"{name}.json", data)
        raise OSError("save failed")

    monkeypatch.setattr(film, "strip", strip)
    batch = [dict(NOTE, confidence="high")] * 2
    with monkeypatch.context() as patch:
        patch.setattr(state, "save", bad_save)
        with pytest.raises(OSError, match=f"{fail_at} failed"):
            submit(camp, batch)
    assert state.load(camp, "watch", {})["passes"][0]["status"] == "prepared"
    assert [p.name for p in (camp / "watch/W01").iterdir()] == ["timeline.json"]
    fail_at = None
    row = submit(camp, batch)["observations"][1]
    assert (camp / row["strip"]).read_bytes() == b"strip" and "audio" not in row


@pytest.mark.parametrize("data", [b"", b"not a WAV file"])
def test_corrupt_wav_reports_invalid_evidence(tmp_path, data):
    (tmp_path / "audio.wav").write_bytes(data)
    with pytest.raises(ValueError, match="WAV"):
        watch._sound(tmp_path, tmp_path / "excerpt.wav", 0, FPS)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
@pytest.mark.parametrize("sidecar", [True, False])
def test_high_audio_evidence_from_wav_or_archived_film(camp, sidecar):
    source = camp / "sessions/play"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=96x54:r=12:d=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=400:duration=12:sample_rate=48000",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(source / "film.mp4"),
        ],
        check=True,
    )
    if sidecar:
        with wave.open(str(source / "audio.wav"), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            wav.writeframes(b"\x00\x00" * 48000 * 4 + b"\x01\x00" * 48000 * 8)
    note = dict(NOTE, kind="audio", confidence="high")
    (row,) = submit(camp, [note])["observations"]
    assert row["tick_range"] == [270, 300] and row["evidence_ticks"] == [150, 420]
    assert row["strip"] == "watch/W01/evidence/WO01.png"
    assert row["audio"] == "watch/W01/evidence/WO01.wav"
    with Image.open(camp / row["strip"]) as image:
        image.verify()
    with wave.open(str(camp / row["audio"]), "rb") as wav:
        assert wav.getnframes() == 216000
        samples = wav.readframes(216000)
        assert any(samples)
        if sidecar:
            assert samples == b"\x00\x00" * 72000 + b"\x01\x00" * 144000


def test_listening_context_stays_inside_clip_without_widening_pause_checks(camp, monkeypatch):
    def extract(source, dest, first, last):
        dest.write_text(f"{first} {last}")

    monkeypatch.setattr(watch, "_sound", extract)
    monkeypatch.setattr(
        film, "strip", lambda source, first, last, dest: extract(source, dest, first, last)
    )
    note = dict(NOTE, kind="audio", confidence="high")
    rows = submit(
        camp,
        [dict(note, start_s=1, end_s=1.1), dict(note, start_s=8, end_s=8.1)],
    )["observations"]
    for row, ticks in zip(rows, ([120, 306], [480, 660]), strict=True):
        assert not row["near_pause"] and row["evidence_ticks"] == ticks
        for key in ("audio", "strip"):
            assert (camp / row[key]).read_text() == f"{ticks[0]} {ticks[1]}"


@pytest.mark.parametrize("file", ["film.mp4", "audio.wav"])
def test_media_changed_after_export(camp, file):
    source = camp / "sessions/play"
    private = camp / "watch/W01"
    timeline = state.load(private, "timeline", {})
    fingerprint = watch.media_digest(source)
    for clip in timeline["clips"].values():
        clip["media_digest"] = fingerprint
    write_json(private / "timeline.json", timeline)
    (source / file).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Recording.*changed"):
        submit(camp, [])
    assert state.load(camp, "watch", {})["passes"][0]["status"] == "prepared"


def test_failed_initial_save_rolls_back_timeline(tmp_path, monkeypatch):
    def fail(directory, name, data):
        write_json(directory / f"{name}.json", data)
        raise OSError("timestamp write failed")

    write_json(tmp_path / "campaign.json", {"phase": "done"})
    monkeypatch.setattr(state, "save", fail)
    stage = tmp_path / "watch/tmp"
    stage.mkdir(parents=True)
    target = tmp_path / "watch/W01"
    with state.locked(tmp_path), pytest.raises(OSError, match="timestamp"):
        watch.save_watch(tmp_path, {"passes": []}, stage=stage, target=target)
    assert stage.exists() and not target.exists()
    assert not (tmp_path / "watch.json").exists()


def test_pause_at_exact_half_second_with_decimal_timestamps(camp):
    private = camp / "watch/W01"
    timeline = state.load(private, "timeline", {})
    timeline["clips"]["clip-01.mp4"]["pause_seconds"] = [0.6]
    write_json(private / "timeline.json", timeline)
    (row,) = submit(camp, [dict(NOTE, start_s=1.1, end_s=1.2)])["observations"]
    assert row["pause_count"] == 1
