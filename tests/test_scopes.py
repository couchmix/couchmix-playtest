"""Full and Targeted differ in what must be covered, with the same evidence and review path."""

import json
from pathlib import Path

import pytest

import cli
from playtester import attempts, briefing, craft, goals, moments, scope, state, story, verdicts
from playtester.campaign import compute_coverage, init_campaign, update_notebook
from playtester.campaign_report import render_campaign
from playtester.mcp_server import TOOLS, handle_message


def tool(name, **arguments):
    result = handle_message(
        {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )["result"]
    assert not result["isError"], result
    return json.loads(result["content"][0]["text"])


def uphold(folder, item):
    verdicts.submit(
        folder,
        item,
        "upheld",
        reviewer="Jo",
        relation="fresh-agent",
        checked="Compared each screen with the map",
        reason="All visible paths covered",
    )


def test_only_two_public_scopes_with_full_default(game, tmp_path, capsys):
    assert cli.main(["campaign", "init", str(game.repo), "--out", str(tmp_path / "cli")]) == 0
    assert json.loads(capsys.readouterr().out)["scope"] == "full"
    schema = next(t for t in TOOLS if t["name"] == "campaign_init")["inputSchema"]["properties"]
    assert schema["scope"]["enum"] == ["full", "targeted"]
    assert "targets" in schema
    directory = tmp_path / "mcp"
    assert tool("campaign_init", target=str(game.repo), directory=str(directory))["scope"] == "full"
    for folder in [tmp_path / "cli", directory]:
        assert [g["key"] for g in state.load(folder, "goals", [])] == [
            "play",
            "unit",
            "setback",
            "breadth",
            "save",
            "inventory",
            "stress",
        ]
        assert "chapter" not in json.dumps(briefing.next_step(folder)).lower()
        render_campaign(folder)
        assert "first chapter" not in (folder / "summary.md").read_text().lower()


@pytest.mark.parametrize(
    "request_text",
    [
        "First world",
        "First chapter",
        "Chapters 2–4",
        "Every boss",
        "Crafting",
        "Every dialogue branch in mission X",
    ],
)
def test_free_form_group_needs_playable_discoveries(game, tmp_path, trial_factory, request_text):
    folder = tmp_path / "camp"
    info = tool(
        "campaign_init", target=str(game.repo), directory=str(folder), targets=[request_text]
    )
    assert info["scope"] == "targeted" and info["targets"] == [request_text]
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["run:3"])
    assert "--within G02" in briefing.next_step(folder)["next"]
    with pytest.raises(ValueError, match="Discover"):
        goals.close(folder, "G02", "reached", at=["run:4"], reason="Visited the map")
    children = tool(
        "campaign_command",
        args=["route", str(folder), "add", "side", "A", "B", "--within", "G02"],
    )["added"]
    assert [g["within"] for g in children] == ["G02", "G02"]
    assert briefing.next_step(folder)["next_target"]["text"] == "A"
    goals.close(folder, children[0]["id"], "reached", at=["run:4"], reason="Found A")
    with pytest.raises(ValueError, match="Finish"):
        goals.close(folder, "G02", "reached", at=["run:4"], reason="Only visited A")
    goals.close(folder, children[1]["id"], "reached", at=["run:5"], reason="Found B")
    assert briefing.next_step(folder)["next_target"]["id"] == "G02"
    goals.close(folder, "G02", "reached", at=["run:5"], reason="Both items tested")
    assert set(briefing.gate(folder)["by_part"]["play"]) == set()
    assert not briefing.gate(folder)["done"]


def test_mixed_boundaries_stay_separate_even_after_expansion(tmp_path, game, capsys):
    folder = tmp_path / "camp"
    assert (
        cli.main(
            [
                "campaign",
                "init",
                str(game.repo),
                "--out",
                str(folder),
                "--scope",
                "targeted",
                "--target",
                "Chapters 2–4",
                "--target",
                "Every boss",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["targets"] == ["Chapters 2–4", "Every boss"]
    with pytest.raises(ValueError, match="--within"):
        scope.add(folder, "main", ["Tower"])
    with pytest.raises(ValueError, match="--within"):
        scope.add(folder, "main", ["Tower"], within="G01")
    chapters = scope.add(folder, "main", ["Two", "Three", "Four"], within="G02")["added"]
    assert all(g["within"] == "G02" for g in chapters)
    scope.expand(folder)
    scope.add(folder, "main", ["Dragon"], within="G03")
    assert scope.add(folder, "ending", ["Harbor"])["added"]
    rows = state.load(folder, "goals", [])
    assert sum(g.get("key") == "inventory" for g in rows) == 1
    assert not any(g.get("key") == "chapter" for g in rows)
    assert {g.get("within") for g in rows} == {None, "G02", "G03"}


def test_targeted_audit_and_independent_review_stay_inside_boundary(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, targets=["Crafting"])
    run = trial_factory("camp/sessions/run", total=14, source="live", with_review=False)
    trace = state.load(run, "trace", {})
    for row in trace["frames"][1:6]:
        row.update(stage_before="access", input="x:30")
    state.save(run, "trace", trace)
    cov = compute_coverage(folder)
    assert cov["access_steps"] == 5 and cov["access_seconds"] == 2.5
    assert cov["total_steps"] == 8 and cov["total_play_seconds"] == 4
    assert cov["seconds_by_stage"] == {"play": 4}
    assert "x" not in cov["controls_tried"]
    with pytest.raises(ValueError, match="access"):
        goals.close(folder, "G01", "reached", at=["run:2"])
    with pytest.raises(ValueError, match="access"):
        attempts.add(folder, "Loom", "win", "run", 0, 8, approach="Start outside town")
    with pytest.raises(ValueError, match="access"):
        moments.add(folder, "Rope making", "unsure", "run", 0, 8, why="Knots", question="How?")
    with pytest.raises(ValueError, match="access"):
        craft.look(folder, "world", "Walked to town", at=["run:4"])
    goals.close(folder, "G01", "reached", at=["run:6"])
    child = scope.add(folder, "system", ["Braid a rope"])["added"][0]
    goals.close(folder, child["id"], "reached", at=["run:8"], reason="Reeds became rope")
    goals.close(folder, "G02", "reached", at=["run:8"], reason="All listed recipes crafted")
    check = {"at": ["run:9"], "reason": "Checked the recipe book and material costs", "absent": {}}
    with pytest.raises(ValueError, match="campaign look"):
        scope.audit(folder, **check)
    look = craft.look(folder, "hud", "Ingredients decrement at the loom", at=["run:8"])
    assert not look["remaining"]
    update_notebook(folder, phase="critique", add_leads=["Failed crafting"])
    with pytest.raises(ValueError, match="open lead"):
        scope.audit(folder, **check)
    update_notebook(folder, close_lead=("L01", "tested", "Needles required"))
    with pytest.raises(ValueError, match="access"):
        scope.audit(folder, **{**check, "at": ["run:4"]})
    audit = scope.audit(folder, **check)["goal"]
    assert not briefing.gate(folder)["done"]
    for item in verdicts.packet(folder)["items"]:
        if item != audit["id"]:
            uphold(folder, item)
    assert not briefing.gate(folder)["done"]
    uphold(folder, audit["id"])
    assert briefing.gate(folder)["done"]
    update_notebook(folder, phase="done")
    assert "Finished" in render_campaign(folder)["headline"]
    craft.look(folder, "hud", "A hidden recipe appeared", at=["run:10"])
    assert not briefing.gate(folder)["done"]
    assert not compute_coverage(folder)["route"]["audited"]
    brief = briefing.next_step(folder)
    assert brief["phase"] != "done"
    assert next(g for g in brief["goals"] if g["id"] == audit["id"])["status"] == "open"
    with pytest.raises(ValueError, match="open"):
        uphold(folder, audit["id"])
    scope.audit(folder, **check)
    assert [g["id"] for g in verdicts.waiting(folder)] == [audit["id"]]
    uphold(folder, audit["id"])
    scope.add(folder, "system", ["Reclaim materials"])
    assert {r["id"] for r in state.load(folder, "goals", []) if r["status"] == "open"} >= {
        "G02",
        audit["id"],
    }
    assert not briefing.gate(folder)["done"]


def test_targeted_script_only_needs_relevant_text(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, focus=["Speak to the ferryman"])
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["run:3"])
    goals.close(folder, "G02", "reached", at=["run:4"], reason="Said hello")
    update_notebook(folder, phase="critique")
    craft.look(folder, "words", "Greeting is clear", at=["run:4"])
    state.save(
        folder,
        "script",
        {
            "rows": [
                {
                    "id": "T01",
                    "path": "other",
                    "text": "Town",
                    "kind": "line",
                    "read": False,
                    "seen": [],
                    "flags": [],
                }
            ],
        },
    )
    check = {"at": ["run:5"], "reason": "Checked both greeting options", "absent": {}}
    with pytest.raises(ValueError, match="script"):
        scope.audit(folder, **check)
    story.stop(folder, "Remaining lines are from the town outside this conversation")
    assert scope.audit(folder, **check)["ok"]
    scope.expand(folder)
    assert briefing.gate(folder)["by_part"]["story"]
    assert "town outside" in Path(folder / "script.json").read_text()


def test_large_queue_keeps_the_request_with_its_discoveries(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, targets=["Every dialogue branch in mission X"])
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["run:3"])
    scope.add(folder, "side", [f"Reply {i}" for i in range(40)])
    brief = briefing.next_step(folder)
    assert len(brief["goals"]) < 20
    parent = brief["next_target"]["within"]
    visible = {goal["id"]: goal["text"] for goal in brief["goals"]}
    assert visible[parent] == "Every dialogue branch in mission X"


@pytest.mark.parametrize("legacy", ["chapter", "targets"])
def test_new_campaigns_reject_legacy_scope_names(game, tmp_path, legacy):
    with pytest.raises(ValueError, match="full, targeted"):
        init_campaign(game.repo, tmp_path / "new", scope=legacy)


def test_first_three_levels_and_level_three_are_distinct(game, tmp_path):
    counted = tool("campaign_init", target=str(game.repo), directory=str(tmp_path / "count"), count=3)
    named = tool("campaign_init", target=str(game.repo), directory=str(tmp_path / "named"), levels=["3"])
    assert counted["scope"] == named["scope"] == "targeted"
    assert counted["targets"] == [f"Distinct level {i} of 3" for i in (1, 2, 3)]
    assert named["targets"] == ["Level 3"]
