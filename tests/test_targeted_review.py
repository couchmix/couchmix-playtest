"""A reviewer can reconstruct the request even when only the final audit is pending."""

from pathlib import Path

import pytest

from playtester import craft, goals, scope, state, verdicts
from playtester.campaign import init_campaign, update_notebook
from playtester.session import write_json


@pytest.fixture
def campaign(tmp_path, game, trial_factory):
    directory = tmp_path / "review"
    init_campaign(
        game.repo,
        directory,
        rooms=["7"],
        targets=["Every river crossing"],
        goal="Investigate signposting",
    )
    folder = trial_factory("review/sessions/run", source="live", with_review=False)
    trace = state.load(folder, "trace", {})
    for row in trace["frames"][:3]:
        row["stage_before"] = "access"
    write_json(folder / "trace.json", trace)
    goals.close(directory, "G01", "reached", at=["run:3"])
    goals.close(directory, "G02", "reached", at=["run:7"], reason="Unlocked the blue switch")
    scope.add(directory, "side", ["North ferry"], within="G03")
    goals.close(directory, "G05", "reached", at=["run:5"])
    goals.close(directory, "G03", "reached", at=["run:6"], reason="Checked every crossing")
    update_notebook(
        directory,
        phase="critique",
        add_leads=["Old bridge"],
        close_lead=("L01", "wontfix", "Only visible in a mural"),
    )
    craft.look(
        directory, "world", "Clips into hull", at=["run:5"], images=["sessions/run/screens/004.jpg"]
    )
    state.save(
        directory,
        "script",
        {
            "rows": [],
            "notes": [{"lines": ["T01"], "note": "Captain names two crossings"}],
            "stopped": "Only the mountain route remains",
        },
    )
    state.save(directory, "moments", [{"title": "Docking", "clip": "moments/M01.mp4"}])
    scope.audit(directory, at=["run:8"], reason="Checked signs against map", absent={})
    return directory


def review(directory, item, verdict="upheld"):
    verdicts.submit(
        directory,
        item,
        verdict,
        relation="fresh-agent",
        reviewer="Other",
        reason="Compared each route with the map",
        checked="Screens and strip",
    )


def test_review_boundary_survives_custom_goal_and_previous_verdicts(campaign):
    for item in ("G01", "G02", "G03", "G05"):
        review(campaign, item)
    packet = verdicts.packet(campaign)
    assert packet["items"] == ["G04"]
    text = Path(packet["packet"]).read_text()
    assert "Investigate signposting" in text and "Every river crossing" in text
    assert "Room 7" in text and "Unlocked the blue switch" in text
    assert "side within G03" in text and "North ferry" in text
    assert "../sessions/run/screens/005.jpg" in text
    assert "missing subtargets" in text and "unsupported exclusions" in text
    assert "dismissed leads" in text and "Only visible in a mural" in text
    assert "2 prerequisite moves" in text and "6 test moves (3.0s)" in text
    assert "--stage access" in text
    assert "Clips into hull" in text and "../sessions/run/screens/004.jpg" in text
    assert "../script.json" in text and "Captain names two crossings" in text
    assert "Only the mountain route remains" in text and "../moments/M01.mp4" in text


def test_refuting_a_discovered_target_reopens_only_its_boundary_and_inventory(campaign):
    text = Path(verdicts.packet(campaign)["packet"]).read_text()
    assert "Route: side within G03" in text
    for item in ("G02", "G03", "G04", "G05"):
        review(campaign, item)
    review(campaign, "G05", "refuted")
    rows = {g["id"]: g for g in state.load(campaign, "goals", [])}
    for name in ("G03", "G04", "G05"):
        assert rows[name]["status"] == "open" and "evidence" not in rows[name]
    assert rows["G02"]["status"] == "reached"
    assert state.load(campaign, "reviews", [])[-1]["claim"]["within"] == "G03"

    goals.close(campaign, "G05", "reached", at=["run:4"])
    goals.close(campaign, "G03", "reached", at=["run:6"], reason="Checked every crossing")
    scope.audit(campaign, at=["run:8"], reason="Checked signs against map", absent={})
    assert {"G03", "G04", "G05"} <= {item["id"] for item in verdicts.waiting(campaign)}
    review(campaign, "G05", "refuted")
    rows = {g["id"]: g for g in state.load(campaign, "goals", [])}
    assert rows["G03"]["status"] == rows["G04"]["status"] == "open"


@pytest.mark.parametrize("legacy", ["chapter", "targets"])
def test_old_packets_keep_their_original_review_requirements(campaign, legacy):
    metadata = state.load(campaign, "campaign", {})
    state.save(campaign, "campaign", {**metadata, "scope": legacy})
    state.save(campaign, "goals", state.load(campaign, "goals", [])[:2])
    text = Path(verdicts.packet(campaign)["packet"]).read_text()
    assert "Room 7" in text and "Requested boundaries" not in text
    assert "missing subtargets" not in text


@pytest.mark.parametrize("field", ["within", "members", "critique_fingerprint"])
def test_scoped_evidence_is_part_of_the_verdict(campaign, field):
    goal = next(g for g in state.load(campaign, "goals", []) if field in g)
    review(campaign, goal["id"])
    rounds = state.load(campaign, "reviews", [])
    assert verdicts.standing(goal, rounds)
    assert verdicts.standing({**goal, field: "changed"}, rounds) is None
