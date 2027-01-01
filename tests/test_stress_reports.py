"""Stress probes remain visible even without a dedicated campaign goal."""

import pytest

from playtester import attempts, state, stress
from playtester.campaign import init_campaign
from playtester.campaign_report import render_campaign


def reports(folder):
    render_campaign(folder)
    return (folder / "summary.md").read_text(), (folder / "index.html").read_text()


@pytest.mark.parametrize("targeted", [True, False])
def test_stress_reports_link_each_span_and_escape_observations(
    tmp_path, game, trial_factory, targeted
):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["1"] if targeted else [])
    has_goal = any(g.get("key") == "stress" for g in state.active_goals(folder))
    assert has_goal != targeted
    for session, start in (("first run", 2), ("retry", 3)):
        trial_factory(f"campaign/sessions/{session}", source="live", with_review=False)
        attempts.add(folder, "Course", "win", session, start, start + 4, approach="Sprint")
    stress.add(
        folder,
        "progression",
        attempts=["A01", "A02"],
        setups=["Base <A>", "Light & fast"],
        what="Compare [boots](trap)",
        result="Saved <two> seconds",
    )
    stress.add(
        folder,
        "shortcut",
        sessions=["retry"],
        starts=[5],
        ends=[8],
        what="Cut the corner",
        result="The finish still counted",
    )
    stress.add(folder, "lazy", attempts=["A01"], what="Hold sprint", result="Won without a turn")

    md, html = reports(folder)
    for report in (md, html):
        assert report.count("Stress tests") == 1
        assert "S01 · progression" in report and "Saved &lt;two&gt; seconds" in report
        assert "Base &lt;A&gt; · A01" in report and "Light &amp; fast · A02" in report
        assert "S02 · shortcut" in report and "Cut the corner" in report
        assert "The finish still counted" in report
        assert "S03 · lazy" in report and "Won without a turn" in report
    assert "[boots](trap)" not in md and "Compare [boots](trap)" in html
    for session, start, end in (("first run", 2, 6), ("retry", 3, 7), ("retry", 5, 8)):
        for label, frame in (("Start", start), ("End", end)):
            path = f"sessions/{session.replace(' ', '%20')}/screens/{frame:03}.jpg"
            text = f"{label} · {session}:{frame}"
            assert f"{text}]({path})" in md
            assert f'href="{path}"' in html and f"{text}</a>" in html


def test_absence_alone_explains_the_gap_without_screen_links(tmp_path, game):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["1"])
    stress.absent(folder, "progression", "Only the <standard> kit is available")
    md, html = reports(folder)
    for report in (md, html):
        assert "Stress tests" in report and "S01 · progression" in report
        assert "Absent · Only the &lt;standard&gt; kit is available" in report
    assert "kit is available\n" in md and "kit is available</li>" in html


def test_legacy_report_omits_missing_or_empty_stress_ledger(tmp_path, game):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)
    state.save(folder, "goals", [g for g in state.active_goals(folder) if g.get("key") != "stress"])
    legacy = reports(folder)
    assert all("Stress tests" not in report for report in legacy)
    state.save(folder, "stress", [])
    assert reports(folder) == legacy
