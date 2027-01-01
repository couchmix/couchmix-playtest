"""The viewer gets only anonymous clips. The operator can still ground observations."""

import shutil
import subprocess
import wave
from array import array
from pathlib import Path

import pytest

from playtester import film, state, watch_observations, watcher
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, trial_factory):
    session = trial_factory(
        "camp/sessions/private-tactic", total=12, source="live", with_review=False
    )
    folder = session.parents[1]
    trace = state.load(session, "trace", {})
    write_json(folder / "campaign.json", {"format": 2, "game": trace["game"], "phase": "done"})
    write_json(
        folder / "findings.json",
        [{"id": "F01", "title": "do not disclose", "session": "private-tactic", "frames": [5]}],
    )
    for row in trace["frames"][1:3]:
        row["source"] = "branch"
    for i in (3, 4):
        trace["frames"][i]["sample"] = {"step": i, "tick": i * 30}
    trace["frames"][6]["stage_before"] = "private label"
    write_json(session / "trace.json", trace)
    (session / "film.mp4").write_bytes(b"dummy")
    return folder


def test_listing_requires_a_current_campaign(tmp_path):
    with pytest.raises(ValueError, match="campaign.json"):
        watcher.listing(tmp_path)
    write_json(tmp_path / "campaign.json", {"format": 1})
    with pytest.raises(ValueError, match="old format"):
        watcher.listing(tmp_path)


def test_console_return_is_observable_but_does_not_establish_play(camp, tmp_path, monkeypatch):
    session = camp / "sessions/private-tactic"
    trace = state.load(session, "trace", {})
    rows = trace["frames"]
    event = rows[6]
    event.update(source="lifecycle", lifecycle={"op": "suspend"}, input="wait:12")
    event["ticks"] = rows[5]["ticks"] + 12
    write_json(session / "trace.json", trace)
    assert state.live_frame(camp, session.name, 6, allow_lifecycle=True) == event
    with pytest.raises(ValueError, match="live play"):
        state.live_frame(camp, session.name, 6)
    assert watch_observations.frame_ids(rows, rows[5]["ticks"], event["ticks"]) == [6]
    monkeypatch.setattr(film, "cut", lambda *a, **kw: a[3].write_bytes(b"clip"))
    monkeypatch.setattr(watcher, "_check_media", lambda *a, **kw: False)
    watcher.prepare(camp, out_dir=tmp_path / "good")
    event["source"] = "branch"
    write_json(session / "trace.json", trace)
    assert not watch_observations.frame_ids(rows, rows[5]["ticks"], event["ticks"])
    with pytest.raises(ValueError, match="prefix"):
        watcher.prepare(camp, out_dir=tmp_path / "bad")


def test_post_branch_console_event_is_included_in_film(camp, tmp_path, monkeypatch):
    session = camp / "sessions/private-tactic"
    trace = state.load(session, "trace", {})
    event = trace["frames"][3]
    event.pop("sample")
    event.update(source="lifecycle", lifecycle={"op": "suspend"}, input="wait:12", ticks=72)
    write_json(session / "trace.json", trace)
    cuts = []

    def cut(folder, first, last, out, **kwargs):
        cuts.append((first, last))
        out.write_bytes(b"video")

    monkeypatch.setattr(film, "cut", cut)
    monkeypatch.setattr(watcher, "_check_media", lambda *a, **kw: False)
    watcher.prepare(camp, out_dir=tmp_path / "out")
    assert cuts == [(60, 330)]


def test_export_is_blind_and_skips_replayed_inputs(camp, tmp_path, monkeypatch):
    cuts = []

    def cut(folder, first, last, out, *, strict_audio):
        assert strict_audio
        cuts.append((first, last))
        out.write_bytes(b"video")

    monkeypatch.setattr(film, "cut", cut)
    monkeypatch.setattr(watcher, "_check_media", lambda *a, **kw: False)
    out = tmp_path / "anonymous"
    result = watcher.prepare(
        camp, sessions=["private-tactic"] * 2, chunk_seconds=2, overlap=0.5, out_dir=out
    )
    assert cuts == [(60, 180), (150, 270), (240, 330)]
    assert result["pass"]["seconds"] == 4.5 and result["pass"]["exported_seconds"] == 5.5
    assert {p.name for p in out.iterdir()} == {
        "packet.md",
        "clip-01.mp4",
        "clip-02.mp4",
        "clip-03.mp4",
    }
    packet = Path(result["packet"]).read_text()
    assert "2 FPS" in packet and "12 FPS" in packet and "video only" in packet
    for leak in (
        str(camp),
        "private-tactic",
        "private label",
        "do not disclose",
        "findings.json",
        "stage_before",
        "F01",
    ):
        assert leak not in packet
    clips = state.load(camp / "watch/W01", "timeline", {})["clips"]
    first = clips["clip-01.mp4"]
    assert first["approx_frames"] == [3, 4, 5, 6]
    assert first["pause_seconds"] == [0, 1.5, 2]
    assert first["edge_pause_seconds"] == [-0.5, 2.5]
    assert watcher.listing(camp)["passes"] == [result["pass"]]
    assert state.load(camp, "campaign", {})["phase"] == "done"
    with pytest.raises(ValueError, match="empty"):
        watcher.prepare(camp, out_dir=out)
    assert len(watcher.listing(camp)["passes"]) == 1


@pytest.mark.parametrize(
    "size,overlap", [(0, 0), (1, 1), (1, 2), (1, -1), (float("nan"), 0), (3, float("inf"))]
)
def test_invalid_chunk_settings(camp, size, overlap):
    with pytest.raises(ValueError):
        watcher.prepare(camp, chunk_seconds=size, overlap=overlap)
    assert not (camp / "watch").exists()


def test_no_leaks_or_partial_pass_on_failure(camp, tmp_path, monkeypatch):
    link = tmp_path / "linked"
    link.symlink_to(camp)
    with pytest.raises(ValueError, match="outside"):
        watcher.prepare(camp, out_dir=link / "revealing")
    assert not (camp / "revealing").exists()
    out = tmp_path / "safe"

    def cut(folder, first, last, clip, **kwargs):
        clip.write_bytes(b"movie")
        if first == 180:
            raise RuntimeError("cut failed")

    monkeypatch.setattr(watcher, "_check_media", lambda *a, **kw: False)
    monkeypatch.setattr(film, "cut", cut)
    with pytest.raises(RuntimeError, match="cut failed"):
        watcher.prepare(camp, out_dir=out, chunk_seconds=2, overlap=0)
    assert not list(out.iterdir()) and not (camp / "watch.json").exists()

    def fail(*args):
        raise OSError("write failed")

    monkeypatch.setattr(state, "save", fail)
    with pytest.raises(OSError, match="write failed"):
        watcher.prepare(camp, out_dir=out)
    assert not (camp / "watch/W01").exists() and not list(out.iterdir())
    assert not (camp / "watch.json").exists()


def test_interrupted_ffmpeg_leaves_no_partial_clip(tmp_path, monkeypatch):
    def interrupt(command, **kwargs):
        Path(command[-1]).write_bytes(b"partial")
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess, "run", interrupt)
    with pytest.raises(KeyboardInterrupt):
        watcher.canary(tmp_path)
    assert not any(tmp_path.iterdir())


def test_selection_must_be_finished_and_have_play(camp):
    session = camp / "sessions/private-tactic"
    trace = state.load(session, "trace", {})
    trace["state"] = "running"
    write_json(session / "trace.json", trace)
    with pytest.raises(ValueError, match="requested"):
        watcher.prepare(camp, sessions=[session.name])
    with pytest.raises(ValueError, match="No completed"):
        watcher.prepare(camp)
    trace["state"] = "complete"
    for f in trace["frames"][1:]:
        f["source"] = "replay"
    write_json(session / "trace.json", trace)
    with pytest.raises(ValueError, match="No live actions"):
        watcher.prepare(camp, sessions=[session.name])


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg required"
)
def test_calibration_and_real_film_pass(camp, tmp_path):
    result = watcher.canary(tmp_path / "anonymous")
    src = Path(result["out_dir"]) / "clip-01.mp4"
    rubric = Path(result["packet"]).read_text()
    assert "6.25" not in rubric and "flicker" not in rubric
    cmd = ["ffmpeg", "-v", "error", "-i", str(src)]
    levels = subprocess.check_output(
        [
            *cmd,
            "-an",
            "-vf",
            "crop=64:16:62:44,scale=1:1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ]
    )
    assert len(levels) == 120
    assert [i for i, b in enumerate(levels) if b < 70] == [31, 32]
    samples = array(
        "h", subprocess.check_output([*cmd, "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"])
    )
    quiet = [i for i in range(1000) if max(map(abs, samples[i * 480 : i * 480 + 480])) < 60]
    assert quiet[0] == pytest.approx(625, abs=1) and len(quiet) == pytest.approx(40, abs=1)
    folder = camp / "sessions/private-tactic"
    trace = state.load(folder, "trace", {})
    for i, row in enumerate(trace["frames"]):
        row["ticks"] = i * 54
    write_json(folder / "trace.json", trace)
    subprocess.run(
        [*cmd, "-c", "copy", "-metadata", "title=private-tactic", "-y", str(folder / "film.mp4")],
        check=True,
    )
    out = tmp_path / "view"
    result = watcher.prepare(camp, out_dir=out)
    assert result["pass"]["audio_clips"] == 1
    assert b"private-tactic" not in (out / "clip-01.mp4").read_bytes()
    with pytest.raises(ValueError, match="end_s"):
        watcher.submit(
            camp,
            "W01",
            watcher="Viewer",
            relation="other-model",
            observations=[
                {
                    "clip": "clip-01.mp4",
                    "kind": "audio",
                    "start_s": 8,
                    "end_s": 9,
                    "confidence": "high",
                    "summary": "Discontinuity",
                }
            ],
        )
    batch = [
        {
            "clip": "clip-01.mp4",
            "kind": "audio",
            "start_s": 4.45,
            "end_s": 4.85,
            "confidence": "high",
            "summary": "Tone cuts out",
        }
    ]
    row = watcher.submit(camp, "W01", watcher="Viewer", relation="other-model", observations=batch)[
        "observations"
    ][0]
    assert row["tick_range"] == [375, 399] and row["approx_frames"] == [7, 8]
    assert (camp / row["strip"]).is_file()
    with wave.open(str(camp / row["audio"])) as wav:
        assert wav.getnframes() / wav.getframerate() == pytest.approx(4.4, abs=0.02)
    assert (
        watcher.resolve(camp, "WO01", status="dismissed", reason="Calibration signal")[
            "observation"
        ]["status"]
        == "dismissed"
    )
