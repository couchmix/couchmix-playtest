"""Coverage and evidence in the two offline reports."""

import pytest

from playtester import state
from playtester.campaign import STOPPED
from playtester.campaign_report import render_campaign


def _reports(folder, kind, goals, phase="deep-explore"):
    campaign = {
        "format": state.FORMAT,
        "game": {"title": "River", "slug": "river"},
        "scope": kind,
        "phase": phase,
    }
    if phase == STOPPED:
        campaign["stopped"] = {"reason": "The bridge is out", "missing": ["Old task"]}
    state.save(folder, "goals", goals)
    # Simulate stale metadata even when a normal goal edit would have reopened the campaign.
    state.save(folder, "campaign", campaign)
    render_campaign(folder)
    return (folder / "summary.md").read_text(), (folder / "index.html").read_text()


def test_full_report_groups_known_targets_and_links_evidence(tmp_path):
    goals = [
        {"id": "G01", "text": "Check the map", "key": "inventory", "status": "open"},
        {
            "id": "G02",
            "text": "Rapids",
            "kind": "main",
            "status": "reached",
            "evidence": ["run a:1020"],
        },
        {
            "id": "G03",
            "text": "Falls",
            "kind": "main",
            "status": "open",
            "after": "G02",
            "defer": "Steer <left>",
        },
        {"id": "G04", "text": "Cave", "kind": "side", "status": "blocked", "reason": "Missing key"},
        {"id": "G05", "text": "Old ending", "kind": "ending", "status": "not-applicable"},
    ]
    md, html = _reports(tmp_path, "full", goals)
    for text in (md, html):
        assert "Full-game coverage" in text and "Reached 1 of 3 known targets" in text
        assert "inventory still needs checking" in text
        assert "Main path · 1 reached · 1 open" in text
        assert "Side content · 1 blocked" in text and "Missing key" in text
        assert "Endings · 1 excluded" in text
        assert "G03 (after G02)" in text and "Retry plan" in text
        assert "sessions/run%20a/screens/1020.jpg" in text
    assert "Steer &lt;left&gt;" in html and "<left>" not in html
    goals[0]["status"] = "reached"
    assert "inventory awaits a second opinion" in _reports(tmp_path, "full", goals)[0]


@pytest.mark.parametrize("kind", ["full", "targets"])
@pytest.mark.parametrize("phase", [STOPPED, "done"])
def test_full_and_targeted_reports_recheck_the_gate(tmp_path, kind, phase):
    reopened = {"id": "G01", "text": "Check new evidence", "key": "play", "status": "open"}
    for text in _reports(tmp_path, kind, [reopened], phase):
        assert "G01 is open" in text and "Old task" not in text
        assert "Finished." not in text


def test_chapter_report_rechecks_stale_finished_metadata(tmp_path):
    reopened = {"id": "G01", "text": "Check evidence", "key": "play", "status": "open"}
    for text in _reports(tmp_path, "chapter", [reopened], "done"):
        assert "G01 is open" in text and "Finished." not in text


def test_targeted_reports_show_requested_content_and_only_assessed_surfaces(tmp_path):
    goals = [
        {"id": "G01", "text": "Real play", "key": "play", "status": "reached"},
        {
            "id": "G02",
            "text": "Distinct level 1 of 2",
            "requested": "level",
            "challenge": "River delta",
            "status": "reached",
            "reason": "The boat docks.",
        },
        {"id": "G03", "text": "Distinct level 2 of 2", "requested": "level", "status": "blocked"},
    ]
    state.save(tmp_path, "looks", [{"surface": "hud", "note": "Readable timer"}])
    for text in _reports(tmp_path, "targets", goals):
        assert "Targeted playtest" in text and "Reached 1 of 2 requested targets" in text
        assert "River delta" in text and "The boat docks." in text and "Blocked" in text
        assert "Readable timer" in text and "Not looked at" not in text
        assert "Script" not in text and "Balance" not in text and "For you to judge" not in text
        assert "#judge" not in text and "#balance" not in text


def test_blocked_target_links_the_recorded_loss_without_changing_the_goal(tmp_path):
    goal = {
        "id": "G01",
        "text": "Room 3",
        "requested": "room",
        "status": "blocked",
        "attempts": ["A01"],
    }
    loss = {
        "id": "A01",
        "session": "trial",
        "end": 52,
        "challenge": "The dam",
        "outcome": "loss",
        "cause": "Swept away",
        "assisted": False,
        "variant": {},
        "hits": None,
        "score": None,
    }
    state.save(tmp_path, "attempts", [loss])
    for text in _reports(tmp_path, "targets", [goal]):
        assert "Room 3 — The dam" in text and "sessions/trial/screens/052.jpg" in text
        assert "Balance" in text and "Swept away" in text
    assert state.load(tmp_path, "goals", []) == [goal]
