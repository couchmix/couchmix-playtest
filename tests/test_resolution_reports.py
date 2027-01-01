"""Each inspection keeps its own display size in mixed-resolution campaigns."""

from pathlib import Path

import pytest

from playtester import briefing, goals, report, state, verdicts
from playtester.campaign import init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json


@pytest.mark.parametrize("players", [1, 4])
def test_reports_identify_only_the_hd_session(tmp_path, pad_game_fixture, trial_factory, players):
    camp = tmp_path / "camp"
    init_campaign(pad_game_fixture.repo, camp)
    cases = {"legacy": None, "regular": [960, 540], "close look": [1920, 1080]}
    for name, size in cases.items():
        folder = trial_factory(f"camp/sessions/{name}", total=4, source="live", with_review=False)
        trace = state.read_trace(camp, name)
        trace["game"] = pad_game_fixture.serializable()
        if size:
            trace["runtime"] = {"resolution": size}
        if name == "close look":
            trace["controller"] = {"players": [{"kind": "guest"} for _ in range(players)]}
        write_json(folder / "trace.json", trace)
    goals.close(camp, "G01", "reached", at=["close look:3"])
    render_campaign(camp)
    coverage = state.load(camp, "coverage", {})
    sizes = {s["name"]: s["resolution"] for s in coverage["sessions"]}
    assert sizes == {**cases, "legacy": [960, 540]}
    assert "runtime" not in state.read_trace(camp, "legacy")
    for filename in ("summary.md", "index.html"):
        report = (camp / filename).read_text()
        assert "Inspection sessions" in report
        assert "close look · 1920×1080" in report and f"{players}P · complete" in report
        assert "sessions/close%20look/trace.json" in report
        assert "960×540" not in report
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    hd_line = next(line for line in packet.splitlines() if line.startswith("- `close look`"))
    assert "1920×1080" in hd_line and f"{players}P roster" in hd_line
    assert packet.count("1920×1080") == 1 and "960×540" not in packet


def test_report_explains_console_events_and_save_damage():
    row = {
        "source": "lifecycle",
        "input": "wait:12",
        "ticks": 12,
        "lifecycle": {"op": "suspend", "seconds": 3},
    }
    trace = {
        "runtime": {"backend": "couchmix", "resolution": [1920, 1080], "cap_height": 720},
        "corrupt_save": {"mode": "truncate"},
        "frames": [{"ticks": 0, "source": "boot"}, row],
    }
    summary = {"readback": "evdev", "unstable_intervals": 0, "verified_intervals": 1}
    for text in (
        report.input_evidence(summary, trace),
        "\n".join(verdicts._facts({"trial": trace})),
    ):
        assert "game capped at 720p" in text
        assert "assisted · damaged save (truncate)" in text
    assert "console suspend (3 s, clock advancing)" in report.phrase(row)


def test_legacy_campaign_has_no_inspection_section(tmp_path, game, trial_factory):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, rooms=["2"])
    trial_factory("camp/sessions/old", total=4, source="live", with_review=False)
    goals.close(camp, "G01", "reached", at=["old:3"])
    result = render_campaign(camp)
    assert briefing.next_step(camp)["last_session"]["resolution"] == [960, 540]
    assert result["coverage"]["sessions"][0]["resolution"] == [960, 540]
    for filename in ("summary.md", "index.html"):
        assert "Inspection sessions" not in (camp / filename).read_text()
    assert "display " not in Path(verdicts.packet(camp)["packet"]).read_text()


def test_hd_resolution_survives_a_handoff(tmp_path, game, trial_factory, monkeypatch):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)
    folder = trial_factory("camp/sessions/hd", total=4, source="live", with_review=False)
    trace = state.read_trace(camp, "hd")
    trace["runtime"] = {"resolution": [1920, 1080]}
    write_json(folder / "trace.json", trace)
    monkeypatch.setattr(briefing, "_running", lambda *args: ["hd"])
    handoff = briefing.next_step(camp)
    assert handoff["last_session"]["resolution"] == [1920, 1080]
    assert handoff["running_sessions"][0]["resolution"] == [1920, 1080]
