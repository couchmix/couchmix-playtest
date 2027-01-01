"""Coverage and evidence in the two offline reports."""

import pytest

from playtester import scope, state, verdicts
from playtester.campaign import STOPPED, init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json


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


@pytest.mark.parametrize("kind", ["full", "targets", "targeted"])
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


def test_targeted_exclusion_does_not_claim_absence_throughout_the_game(tmp_path):
    goals = [
        {
            "id": "G01",
            "text": "Train",
            "kind": "system",
            "status": "not-applicable",
            "reason": "The requested stretch ends before the station.",
        },
    ]
    for text in _reports(tmp_path, "targeted", goals):
        assert "Not applicable" in text and "before the station" in text
        assert "Not in this game" not in text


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


def test_default_full_report_has_no_chapter_requirement(tmp_path, game):
    folder = tmp_path / "default"
    init_campaign(game.repo, folder)
    render_campaign(folder)
    for filename in ("summary.md", "index.html"):
        text = (folder / filename).read_text()
        assert "Full-game coverage" in text and "first chapter" not in text.lower()


def test_targeted_reports_keep_discoveries_and_prerequisite_play_separate(tmp_path, trial_factory):
    goals = [
        {"id": "G01", "key": "play", "text": "Real play", "status": "reached"},
        {"id": "G02", "requested": "boundary", "text": "Every boss", "status": "reached"},
        {"id": "G03", "requested": "room", "text": "Room 7", "status": "blocked"},
        {"id": "G04", "key": "inventory", "text": "Check the boundary", "status": "open"},
        {
            "id": "G05",
            "kind": "main",
            "within": "G02",
            "text": "Dragon",
            "status": "reached",
            "evidence": ["run:2"],
        },
        {
            "id": "G06",
            "kind": "side",
            "within": "G03",
            "text": "Hidden lever",
            "status": "blocked",
            "reason": "Missing key",
        },
        {
            "id": "G07",
            "kind": "main",
            "within": "G02",
            "text": "Hydra",
            "status": "reached",
            "after": "G05",
        },
    ]
    folder = trial_factory("sessions/run", total=6, source="live", with_review=False)
    trace = state.load(folder, "trace", {})
    trace["game"]["slug"] = "river"
    trace["frames"][1]["stage_before"] = "access"
    write_json(folder / "trace.json", trace)
    for text in _reports(tmp_path, "targeted", goals):
        assert "Targeted playtest" in text and "Full-game coverage" not in text
        assert "Reached 1 of 2 requested targets" in text
        assert "Reached 2 of 3 discovered route items" in text
        bosses = text.index("Discoveries within G02 · Every boss")
        room = text.index("Discoveries within G03 · Room 7")
        assert "Main path · Dragon" in text[bosses:room]
        assert "G07 (after G05) · Main path · Hydra" in text[bosses:room]
        assert "sessions/run/screens/002.jpg" in text[bosses:room]
        assert "Side content · Hidden lever" in text[room:] and "Missing key" in text[room:]
        assert "2 seconds within the requested targets (4 steps)" in text
        assert "Prerequisite play is counted separately (0.5 seconds, 1 step)" in text
        assert "inventory still needs checking" in text and "Endings" not in text
        assert "Not looked at" not in text and "Script" not in text
        assert "Balance" not in text and "For you to judge" not in text


@pytest.mark.parametrize("kind", ["full", "targeted"])
def test_inventory_approval_disappears_after_refutation(tmp_path, kind):
    goals = [
        {"id": "G01", "key": "inventory", "text": "Check the inventory", "status": "reached"},
    ]
    if kind == "targeted":
        goals[0]["critique_fingerprint"] = scope.critique_fingerprint(tmp_path)
        goals.append({"id": "G02", "text": "Room 3", "requested": "room", "status": "reached"})
    for text in _reports(tmp_path, kind, goals):
        assert "inventory awaits a second opinion" in text

    def review(verdict, reason):
        verdicts.submit(
            tmp_path,
            "G01",
            verdict,
            reviewer="Jo",
            relation="fresh-agent",
            checked="Compared the map and recorded play",
            reason=reason,
        )
        return _reports(tmp_path, kind, state.load(tmp_path, "goals", []))

    for text in review("upheld", "All visible exits covered"):
        assert "A second agent checked the inventory." in text
    for text in review("refuted", "The secret exit was missed"):
        assert "inventory still needs checking" in text and "The secret exit was missed" in text
        assert "A second agent checked the inventory." not in text


def test_changed_critique_reopens_inventory_without_rewriting_the_review(tmp_path):
    inventory = {
        "id": "G03",
        "key": "inventory",
        "text": "Check the room",
        "status": "reached",
        "critique_fingerprint": scope.critique_fingerprint(tmp_path),
        "reason": "Original check",
        "evidence": ["run:3"],
    }
    goals = [{"id": "G02", "text": "Room 3", "requested": "room", "status": "reached"}, inventory]
    _reports(tmp_path, "targeted", goals)
    verdicts.submit(
        tmp_path,
        "G03",
        "upheld",
        reviewer="Jo",
        relation="fresh-agent",
        checked="Map and exits",
        reason="All exits covered",
    )
    state.save(
        tmp_path,
        "looks",
        [{"surface": "hud", "note": "Another exit on the map", "at": ["run:4"], "absent": False}],
    )
    before = state.load(tmp_path, "goals", [])
    for text in _reports(tmp_path, "targeted", before):
        assert "inventory still needs checking" in text
        assert "Evidence changed since the last check" in text
        assert "A second agent checked the inventory" not in text and "Original check" not in text
    assert state.load(tmp_path, "goals", []) == before
