"""Evidence rules and mappings shared by new Full and Targeted campaigns."""

from pathlib import Path

import pytest

from playtester import briefing, craft, goals, scope, state, verdicts
from playtester.campaign import add_finding, init_campaign, update_finding
from playtester.campaign_report import render_campaign


def test_prerequisite_blocker_can_be_reported_but_cannot_prove_coverage(
    tmp_path, game, trial_factory
):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, levels=["5"])
    run = trial_factory("camp/sessions/run", source="live", with_review=False)
    trace = state.load(run, "trace", {})
    for row in trace["frames"]:
        row["stage_before"] = "access"
    state.save(run, "trace", trace)
    bug = add_finding(
        camp,
        title="Access to level 5 blocked",
        severity="blocker",
        category="crash",
        summary="The game froze when loading level 2",
        session="run",
        frames=[3],
    )["finding"]
    update_finding(camp, bug["id"], frames=[3, 4])
    assert "access prerequisite" in Path(verdicts.packet(camp)["packet"]).read_text()
    assert state.load(camp, "findings", [])[0]["access_frames"] == [3, 4]
    with pytest.raises(ValueError, match="access"):
        goals.close(camp, "G01", "reached", at=["run:3"])
    assert briefing.next_step(camp)["played_seconds"] == 0


def test_full_look_requires_live_evidence_and_native_full_has_no_parent(
    tmp_path, game, trial_factory
):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)
    run = trial_factory("camp/sessions/run", source="live", with_review=False)
    trace = state.load(run, "trace", {})
    trace["frames"][1]["source"] = "branch"
    trace["frames"][2]["sample"] = {"step": 1, "tick": 30}
    trace["frames"][3]["stage_before"] = "access"
    state.save(run, "trace", trace)
    for i in range(4):
        with pytest.raises(ValueError):
            craft.look(camp, "world", "Checked the bridge", at=[f"run:{i}"])
    assert not craft.seen(camp)
    with pytest.raises(ValueError, match="Omit"):
        scope.add(camp, "main", ["Bridge"], within="G02")


@pytest.mark.parametrize("unit", ["boundary", "focus"])
def test_counted_units_with_special_names_still_require_play(tmp_path, game, trial_factory, unit):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, count=2, unit=unit)
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(camp, "G01", "reached", at=["run:3"])
    assert "--within" not in briefing.next_step(camp)["next"]
    with pytest.raises(ValueError, match="actual play"):
        goals.close(camp, "G02", "reached", at=["run:1"], challenge="Town", reason="On the map")
    goals.close(camp, "G02", "reached", at=["run:4"], challenge="Town", reason="Crossed")


def test_expanded_review_keeps_links_to_upheld_children_and_script(tmp_path, game, trial_factory):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, targets=["All ferries"])
    trial_factory("camp/sessions/run", source="live", with_review=False)
    item = scope.add(camp, "side", ["North ferry"])["added"][0]
    goals.close(camp, item["id"], "reached", at=["run:3"], reason="Reached other side")
    verdicts.submit(
        camp,
        item["id"],
        "upheld",
        reviewer="Lee",
        relation="fresh-agent",
        checked="Inspected the boat",
        reason="Arrived at the dock",
    )
    scope.expand(camp)
    state.save(camp, "script", {"rows": []})
    goals.close(camp, "G02", "reached", at=["run:4"], reason="All ferries visited")
    task = verdicts.packet(camp)
    assert task["items"] == ["G02"]
    text = Path(task["packet"]).read_text()
    assert "North ferry" in text and "screens/003.jpg" in text and "../script.json" in text
    assert "Limit the inventory" not in text
    render_campaign(camp)
    assert "G04 · Side content · North ferry" not in (camp / "summary.md").read_text()
