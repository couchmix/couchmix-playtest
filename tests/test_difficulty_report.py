"""Timing probes describe a replay, independent of counted tries and completion."""

from pathlib import Path

import pytest

from playtester import attempts, briefing, craft, goals, scope, state, verdicts
from playtester.campaign import init_campaign, update_notebook
from playtester.campaign_report import render_campaign
from playtester.session import write_json

TITLE = "Execution timing margin (jittered replays)"


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, focus=["Reach the gate"])
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["run:6"])
    return folder


def _level(k, wins, lo, hi, *, contended=0, unchanged=0):
    return {
        "jitter": k,
        "wins": wins,
        "trials": 6,
        "rate": wins / 6,
        "ci": [lo, hi],
        "contended": contended,
        "unchanged": unchanged,
    }


@pytest.fixture
def measurement():
    return {
        "id": "D01",
        "session": "run",
        "attempt": "A01",
        "start": 0,
        "end": 6,
        "start_tick": 0,
        "end_tick": 180,
        "window": [1, 5],
        "mode": "both",
        "status": "measured",
        "success_box": [10, 15, 30, 35],
        "grace_ticks": 180,
        "control": {"success": False, "contended": False},
        "baseline": _level(0, 6, 0.6097, 1),
        "ladder": [
            _level(2, 5, 0.4365, 0.9699, contended=2, unchanged=1),
            _level(4, 3, 0.1876, 0.8124),
            _level(6, 0, 0, 0.3903),
        ],
        "hotspots": [{"tick": 135, "count": 4, "label": "HP <low> [bar](trap)"}],
        "loss_boxes": [{"name": "health", "box": [1, 2, 3, 4], "only": "darker"}],
        "sheet": "difficulty/D01/hotspots.png",
    }


def reports(folder):
    render_campaign(folder)
    return (folder / "summary.md").read_text(), (folder / "index.html").read_text()


def test_report_and_packet_keep_timing_evidence_separate_from_attempts(camp, measurement):
    attempts.add(camp, "Crossing", "win", "run", 0, 6, approach="Jump twice")
    gate, solo = briefing.gate(camp), attempts.assess(camp)
    removed = dict(measurement, id="D02", removed="Picked the wrong box")
    state.save(camp, "difficulty", [measurement, removed])
    md, html = reports(camp)
    review = verdicts.packet(camp)
    assert review["items"] == ["G01"]
    packet = Path(review["packet"]).read_text()
    assert "Non-blocking context" in packet and "No verdict needed" in packet
    for text in (md, html, packet):
        assert text.count(TITLE) == 1 and "D01" in text and "D02" not in text
        assert "open-loop" in text and "human recovery" in text and "12 FPS" in text
        assert "Do-nothing control failed as expected" in text
        assert "Success box 10, 15, 30, 35 from 2.00s to 6.00s" in text
        assert "Baseline" in text and "6/6" in text and "95% Wilson CI" in text
        assert "61%–100%" in text and "43.6%–97%" in text and "0%–39%" in text
        assert "±2 ticks" in text and "±4 ticks" in text and "±6 ticks" in text
        assert "83.3%" in text and "50%" in text and "0/6" in text
    for text in (md, html):
        assert text.index("Balance") < text.index("Not assessed (1 of 3 tries)") < text.index(TITLE)
        assert "D01 · A01 · run frames 0–6" in text
        assert "jitter window 1–5 (presses and releases)" in text
        assert "Contended" in text and "Unchanged inputs" in text
        assert "First loss signal" in text and "HP &lt;low&gt;" in text
        assert "near tick 135 (2.25s) · 4×" in text
    assert "[bar](trap)" not in md
    assert "| 5/6 | 83.3% | 43.6%–97% | 2 | 1 |" in md
    assert "<td>2</td><td>1</td>" in html
    sheet = measurement["sheet"]
    assert f"]({sheet})" in md and f'src="{sheet}"' in html and f'href="{sheet}"' in html
    assert f"](../{sheet})" in packet
    assert briefing.gate(camp) == gate and attempts.assess(camp) == solo


def test_unstable_session_only_measurement_warns_even_without_a_ladder(camp, measurement):
    measurement.update(
        attempt=None,
        status="non-deterministic",
        control={"success": False, "contended": True},
        baseline=_level(0, 3, 0.1876, 0.8124),
        mode="press",
        ladder=[],
        hotspots=[],
        sheet=None,
        loss_boxes=[],
    )
    state.save(camp, "difficulty", [measurement])
    md, html = reports(camp)
    assert "## Balance" in md and 'href="#balance"' in html
    for text in (md, html):
        assert "Not assessed. No tries were recorded." in text
        assert "D01 · run frames" in text and "1–5 (presses)" in text
    for text in (md, html, Path(verdicts.packet(camp)["packet"]).read_text()):
        assert "non-deterministic" in text and "cannot isolate" in text
        assert "3/6" in text and "18.8%–81.2%" in text
        assert "failed as expected (contended)" in text
        assert "hotspots.png" not in text and "±2 ticks" not in text


def test_session_divergence_is_distinct_from_observed_loss(camp, measurement):
    measurement.update(attempt=None, mode="release", loss_boxes=[])
    state.save(camp, "difficulty", [measurement])
    for text in reports(camp):
        assert "1–5 (releases)" in text
        assert "Visual divergence from surviving replays" in text
        assert "First loss signal" not in text


def test_short_success_window_starts_after_the_opening_picture(camp, measurement):
    measurement.update(start_tick=60, end_tick=120, grace_ticks=0)
    state.save(camp, "difficulty", [measurement])
    for text in (*reports(camp), Path(verdicts.packet(camp)["packet"]).read_text()):
        assert "Success box 10, 15, 30, 35 from 1.02s to 2.00s" in text


@pytest.mark.parametrize("unchanged_wins", [1, 2])
def test_visual_comparison_needs_a_survivor_with_changed_inputs(camp, measurement, unchanged_wins):
    measurement.update(
        ladder=[
            dict(_level(2, 2, 0.0968, 0.7, unchanged=2), unchanged_wins=unchanged_wins),
            _level(4, 0, 0, 0.3903),
        ],
        loss_boxes=[],
        hotspots=[],
        sheet=None,
    )
    state.save(camp, "difficulty", [measurement])
    for text in reports(camp):
        assert "Visual divergence uses only trials with changed inputs." in text
        if unchanged_wins == 2:
            assert "No replay with changed inputs survived for comparison." in text
        else:
            assert "No failure signal could be located" in text


def test_unchanged_trials_cannot_establish_timing_margin(camp, measurement):
    measurement.update(ladder=[_level(1, 6, 0.6097, 1, unchanged=6)], hotspots=[], sheet=None)
    state.save(camp, "difficulty", [measurement])
    for text in (*reports(camp), Path(verdicts.packet(camp)["packet"]).read_text()):
        assert "±1 tick (~17 ms)" in text
        assert "timing margin remains unknown" in text


def test_missing_survivors_leave_a_finished_campaign_complete(camp, measurement):
    goals.close(camp, "G02", "reached", at=["run:7"], reason="Arrived at the gate")
    update_notebook(camp, phase="critique")
    craft.look(camp, "hud", "The sign names this gate", at=["run:7"])
    scope.audit(camp, at=["run:8"], reason="Checked the gate and sign", absent={})
    for item in verdicts.packet(camp)["items"]:
        verdicts.submit(
            camp,
            item,
            "upheld",
            reviewer="Jo",
            relation="fresh-agent",
            checked="Reviewed the gate sign",
            reason="The sign identifies the gate",
        )
    update_notebook(camp, phase="done")
    before = briefing.gate(camp)
    assert before["done"]
    measurement.update(
        attempt=None, ladder=[_level(6, 0, 0, 0.3903)], loss_boxes=[], hotspots=[], sheet=None
    )
    state.save(camp, "difficulty", [measurement])
    for text in reports(camp):
        assert "No jittered replay survived for comparison." in text
        assert "Finished. Claims checked by Jo." in text
    assert briefing.gate(camp) == before and not verdicts.packet(camp)["packet"]


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_reports_unchanged_for_missing_empty_and_removed_measurements(camp, version):
    state.save(camp, "campaign", {**state.load(camp, "campaign", {}), "format": version})
    before = reports(camp)
    assert all(TITLE not in text for text in before)
    for rows in ([], [{"id": "D01", "removed": "Wrong route"}]):
        write_json(camp / "difficulty.json", rows)
        assert reports(camp) == before
        if version == 2:
            assert TITLE not in Path(verdicts.packet(camp)["packet"]).read_text()
