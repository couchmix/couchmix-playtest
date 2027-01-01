"""An isolated watcher sees the same blind prompt for calibration and gameplay."""

from stat import S_IMODE

import pytest

from playtester import autopilot_watch as cold
from playtester import briefing, film, state, watcher
from playtester.campaign import init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json

_VISUAL = {
    "clip": "clip-01.mp4",
    "kind": "ui",
    "confidence": "medium",
    "start_s": 31 / 12,
    "end_s": 33 / 12,
    "summary": "The bar disappears briefly.",
}
_AUDIO = dict(_VISUAL, kind="audio", start_s=6.25, end_s=6.65, summary="A break in the tone.")


@pytest.fixture
def camp(tmp_path, monkeypatch, game, trial_factory):
    root = tmp_path / "identifying-name"
    init_campaign(game.repo, root, focus=["Inspect the indicator"])
    session = trial_factory(
        "identifying-name/sessions/private-session", source="live", total=2, with_review=False
    )
    trace = state.load(session, "trace", {})
    trace["frames"][1]["ticks"] = 600
    write_json(session / "trace.json", trace)
    (session / "film.mp4").write_bytes(b"original")
    monkeypatch.setattr(film, "_ffmpeg", lambda args, out: out.write_bytes(b"dummy"))
    monkeypatch.setattr(film, "has_audio", lambda _: True)
    monkeypatch.setattr(film, "cut", lambda *a, **k: a[3].write_bytes(b"dummy"))
    monkeypatch.setattr(watcher, "_check_media", lambda *a, **k: True)
    return root


def submit(camp, run):
    return cold.watch(camp, run, viewer="tester", relation="fresh-agent")


def test_private_fresh_exports_and_one_grounded_pass(camp, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(camp))
    calls = []

    def run(folder, prompt):
        assert not folder.is_relative_to(camp)
        assert S_IMODE(folder.stat().st_mode) == 0o700
        assert {p.name for p in folder.iterdir()} == {"packet.md", "clip-01.mp4"}
        assert "at least 2 FPS" in prompt and "short clips at 12 FPS" in prompt
        packet = (folder / "packet.md").read_text()
        for forbidden in ("6.25", "hud_seconds", "private-session", camp.name, "W01", "mcp"):
            assert forbidden not in prompt + packet
        calls.append((folder, prompt))
        write_json(
            folder / "observations.json", [_VISUAL, _AUDIO] if len(calls) == 1 else [_VISUAL]
        )

    assert cold.calibrate(run) == {"ok": True, "visual": True, "audio": True}
    assert not (camp / "watch.json").exists()
    result = submit(camp, run)
    assert calls[0][1] == calls[1][1] and calls[0][0] != calls[1][0]
    assert not any(path.exists() for path, _ in calls)
    assert result["pass"]["status"] == "submitted"
    (row,) = result["observations"]
    assert row["status"] == "open" and row["session"] == "private-session"
    assert row["tick_range"] == [155, 165] and row["approx_frames"] == [1]
    assert watcher.listing(camp)["observations"] == [row]


@pytest.mark.parametrize(
    "frames,offset,visual,audio",
    [
        (-1, -0.5, True, True),
        (1, 0.5, True, True),
        (2, 0.501, False, False),
        (-2, 0, False, True),
        (0, -0.501, True, False),
    ],
)
def test_both_tolerances(camp, frames, offset, visual, audio):
    def run(folder, prompt):
        rows = []
        for item, change in ((_VISUAL, frames / 12), (_AUDIO, offset)):
            rows.append({**item, **{key: item[key] + change for key in ("start_s", "end_s")}})
        write_json(folder / "observations.json", rows)

    assert cold.calibrate(run) == {"ok": visual and audio, "visual": visual, "audio": audio}


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [_AUDIO],
        [dict(_VISUAL, end_s=9), _AUDIO],
        [_VISUAL, dict(_AUDIO, start_s=5)],
        [dict(_VISUAL, kind="audio"), dict(_AUDIO, kind="motion")],
    ],
)
def test_unmatched_intervals_and_wrong_modalities_fail(camp, rows):
    assert not cold.calibrate(lambda folder, _: write_json(folder / "observations.json", rows))[
        "ok"
    ]


def test_empty_pass_and_malformed_batch_are_distinct(camp):
    assert (
        submit(camp, lambda folder, _: write_json(folder / "observations.json", []))["pass"][
            "status"
        ]
        == "submitted"
    )

    def run(folder, prompt):
        write_json(folder / "observations.json", [_AUDIO, dict(_VISUAL, clip="elsewhere.mp4")])

    for call in (cold.calibrate, lambda run: submit(camp, run)):
        with pytest.raises(ValueError, match="Unknown watch clip"):
            call(run)
    data = watcher.listing(camp)
    assert data["observations"] == []
    assert [p["status"] for p in data["passes"]] == ["submitted", "skipped"]


@pytest.mark.parametrize("failure", ["missing", "symlink", "hardlink", "malformed", "cancel"])
def test_cannot_submit_bad_or_partial_output(camp, failure):
    seen = []

    def run(folder, prompt):
        seen.append(folder)
        path = folder / "observations.json"
        if failure == "symlink":
            path.symlink_to(camp / "campaign.json")
        if failure == "hardlink":
            (folder / "linked").write_text("[]")
            path.hardlink_to(folder / "linked")
        if failure == "malformed":
            path.write_text("{}")
        if failure == "cancel":
            path.write_text("[]")
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt if failure == "cancel" else ValueError):
        submit(camp, run)
    assert not seen[0].exists()
    data = watcher.listing(camp)
    assert data["passes"][0]["status"] == "skipped" and not data["observations"]


def test_timeout_is_disclosed_without_viewer_details_or_changing_gate(camp):
    before = briefing.gate(camp)

    def timeout(folder, prompt):
        raise TimeoutError(f"Private viewer log at {folder}")

    with pytest.raises(TimeoutError):
        submit(camp, timeout)
    assert briefing.gate(camp) == before
    render_campaign(camp)
    for name in ("watch.json", "summary.md", "index.html"):
        text = (camp / name).read_text()
        assert "Private viewer" not in text and "/tmp/film-" not in text
        if name != "watch.json":
            assert "W01 · skipped" in text and "No submission received" in text
            assert "Awaiting submission" not in text
    with pytest.raises(ValueError, match="skipped"):
        watcher.submit(camp, "W01", watcher="tester", relation="fresh-agent", observations=[])


def test_interrupt_after_commit_preserves_submission_and_manual_export(camp, tmp_path, monkeypatch):
    watcher.prepare(camp, out_dir=tmp_path / "manual")
    publish = watcher.submit

    def interrupt(*args, **kwargs):
        publish(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(watcher, "submit", interrupt)
    with pytest.raises(KeyboardInterrupt):
        submit(camp, lambda folder, _: write_json(folder / "observations.json", [_VISUAL]))
    data = watcher.listing(camp)
    assert [p["status"] for p in data["passes"]] == ["prepared", "submitted"]
    assert [row["pass_id"] for row in data["observations"]] == ["W02"]
