"""A verified game defect can end work on a target without earning coverage."""

from pathlib import Path

import pytest

from playtester import attempts, briefing, craft, goals, scope, state, verdicts
from playtester.campaign import add_finding, init_campaign, update_finding, update_notebook
from playtester.campaign_report import render_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, levels=["1"])
    trial_factory("camp/sessions/test", total=18, source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["test:3"])
    craft.look(folder, "world", "The gate stays shut after both switches light", at=["test:6"])
    add_finding(
        folder,
        title="The exit remains locked",
        summary="Both switches light but the gate never opens",
        category="mission",
        severity="blocker",
        session="test",
        frames=[5, 6],
    )
    return folder


def review(folder, item, verdict="upheld", *, relation="fresh-agent", severity="blocker"):
    verdicts.submit(
        folder,
        item,
        verdict,
        relation=relation,
        reviewer="Tester",
        checked="Compared both approaches to the exit",
        reason="Both switches stayed lit with the exit still shut",
        severity=severity if item == "F01" else None,
    )


def link(folder, goal="G02"):
    return goals.close(
        folder,
        goal,
        "blocked",
        finding="F01",
        reason="Tried both orders and searched for a second way out",
    )["goal"]


def audit(folder, **absent):
    return scope.audit(folder, at=["test:12"], reason="Checked both passages", absent=absent)


def test_target_needs_independent_reviews_of_defect_and_link(camp):
    item = link(camp)
    assert item["evidence"] == ["test:5", "test:6"]
    assert "review" in briefing.next_step(camp)["next"]
    assert "prevents this specific target" in Path(verdicts.packet(camp)["packet"]).read_text()
    for claim in ("G02", "F01"):
        review(camp, claim, relation="self")
    with pytest.raises(ValueError, match="independent"):
        audit(camp)
    review(camp, "F01")
    assert not goals.confirmed_block(camp, item)
    review(camp, "G02")
    assert goals.confirmed_block(camp, item)
    assert not briefing.next_step(camp)["next_target"]
    assert not briefing.gate(camp)["done"]
    audit(camp)
    review(camp, "G01")
    review(camp, "G03")
    assert briefing.gate(camp)["done"]
    update_notebook(camp, phase="done")
    result = render_campaign(camp)
    assert "Coverage gap" in result["headline"]
    assert result["coverage"]["targets"][0]["status"] == "blocked"
    for file in ("index.html", "summary.md"):
        text = (camp / file).read_text()
        assert "Reached 0 of 1" in text and "Blocked G02" in text and "F01" in text
    update_finding(camp, "F01", summary="One exit remains closed, another path is available")
    assert not briefing.gate(camp)["done"]
    assert state.load(camp, "campaign", {})["phase"] != "done"
    review(camp, "F01")
    assert not goals.confirmed_block(camp, item)
    assert briefing.next_step(camp)["next_target"]["id"] == "G02"
    assert not scope.summary(state.active_goals(camp), camp)["audited"]


@pytest.mark.parametrize(
    "verdict,severity",
    [
        ("upheld", "minor"),
        ("upheld", "major"),
        ("overstated", "blocker"),
        ("unclear", None),
        ("refuted", None),
    ],
)
def test_unconfirmed_or_downgraded_block_reopens_work(camp, verdict, severity):
    item = link(camp)
    review(camp, "G02")
    review(camp, "F01")
    assert goals.confirmed_block(camp, item)
    review(camp, "F01", verdict, severity=severity)
    assert not goals.confirmed_block(camp, item)
    assert goals.missing(camp)
    if verdict in ("upheld", "overstated", "refuted"):
        assert "Retry G02" in briefing.next_step(camp)["next"]
    with pytest.raises(ValueError, match="Finish all known"):
        audit(camp)


def test_open_sibling_and_non_route_goals_are_never_excused(camp):
    link(camp)
    for key in ("F01", "G02"):
        review(camp, key)
    sibling = scope.add(camp, "side", ["Garden"], within="G02")["added"][0]
    assert briefing.next_step(camp)["next_target"]["id"] == sibling["id"]
    with pytest.raises(ValueError, match="Finish all known"):
        audit(camp)
    with pytest.raises(ValueError, match="only"):
        link(camp, "G01")
    with pytest.raises(ValueError, match="only"):
        goals.close(camp, "G02", "reached", finding="F01")
    with pytest.raises(ValueError, match="losses"):
        goals.close(camp, "G02", "blocked", reason="Too hard")
    src = add_finding(
        camp,
        title="Possible lock",
        summary="The conditions look wrong",
        severity="blocker",
        category="mission",
        source_ref="level:10",
    )["finding"]
    with pytest.raises(ValueError, match="live"):
        goals.close(camp, sibling["id"], "blocked", finding=src["id"], reason="Appears to stop")


def test_dependency_behind_verified_block_needs_its_own_review(camp):
    door = scope.add(camp, "side", ["Door"])["added"][0]["id"]
    exit_id = scope.add(camp, "ending", ["Exit"], after=door)["added"][0]["id"]
    # Exercise the short handoff used for large games.
    scope.add(camp, "side", [f"Passage {n}" for n in range(17)], after=exit_id)
    link(camp, door)
    review(camp, "F01")
    assert briefing.next_step(camp)["next_target"]["id"] == door
    review(camp, door)
    brief = briefing.next_step(camp)
    assert brief["next_target"]["id"] == exit_id
    assert "other ways" in brief["next"]
    assert any(g["id"] == exit_id for g in brief["goals"])
    with pytest.raises(ValueError, match=f"Resolve {door}"):
        goals.close(camp, exit_id, "reached", at=["test:7"])
    link(camp, exit_id)
    assert "campaign review" in briefing.next_step(camp)["next"]
    review(camp, exit_id)
    assert briefing.next_step(camp)["next_target"]["after"] == exit_id
    review(camp, "F01", severity="minor")
    assert briefing.next_step(camp)["next_target"]["id"] == door


def test_access_frames_can_document_a_block_but_never_reach_the_target(camp):
    trace = state.read_trace(camp, "test")
    trace["frames"][5]["stage_before"] = "access"
    write_json(camp / "sessions/test/trace.json", trace)
    evidence = link(camp)["evidence"]
    explicit = goals.close(
        camp, "G02", "blocked", finding="F01", at=evidence, reason="Both routes stop here"
    )
    assert explicit["goal"]["evidence"] == evidence
    with pytest.raises(ValueError, match="access"):
        goals.close(camp, "G02", "reached", at=evidence, reason="Reached the gate")


def test_confirmed_full_ending_stays_a_gap_with_its_own_count(camp, first_impression):
    first_impression(camp)
    attempts.add(camp, "Level 1", "win", "test", 2, 7, approach="Use the shallow ford")
    goals.close(camp, "G02", "reached", at=["test:7"], reason="Crossed")
    scope.expand(camp)
    state.save(camp, "script", {"rows": []})
    main = scope.add(camp, "main", ["River"])["added"][0]
    ending = scope.add(camp, "ending", ["Exit"])["added"][0]
    goals.close(camp, main["id"], "reached", at=["test:7"])
    link(camp, ending["id"])
    review(camp, "F01")
    review(camp, ending["id"])
    absent = dict.fromkeys(("side", "mode", "choice", "system"), "Linear story")
    with pytest.raises(ValueError, match="absent"):
        audit(camp, ending="No ending", **absent)
    audit(camp, **absent)
    result = render_campaign(camp)
    counts = result["coverage"]["route"]["counts"]["ending"]
    assert counts["blocked"] == 1 and counts["reached"] == 0
    assert "Coverage gap" in result["headline"]
    assert not briefing.gate(camp)["done"]
