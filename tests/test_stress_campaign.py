"""Stress evidence flows from real CLI and MCP arguments to independent review."""

from pathlib import Path

import pytest

import cli
from playtester import attempts, goals, scope, state, stress, verdicts
from playtester.campaign import add_finding, init_campaign, update_finding
from playtester.mcp_server import dispatch_tool
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    trial_factory("camp/sessions/run", total=32, source="live", with_review=False)
    return folder


def test_new_full_and_expanded_campaigns_only(camp, tmp_path, game):
    original = state.active_goals(camp)
    assert [g["key"] for g in original][-1] == "stress"
    state.save(camp, "goals", original[:-1])
    assert not any("stress" in line.casefold() for line in goals.missing(camp))
    assert state.active_goals(camp) == original[:-1]
    focused = tmp_path / "focused"
    init_campaign(game.repo, focused, focus=["Second course"])
    before = state.active_goals(focused)
    assert not any(g.get("key") == "stress" for g in before)
    scope.expand(focused)
    assert sum(g.get("key") == "stress" for g in state.active_goals(focused)) == 1
    assert {g["id"] for g in before} <= {g["id"] for g in state.active_goals(focused)}


def test_stress_to_review_and_back(camp):
    def run(*args):
        return dispatch_tool("campaign_command", {"args": list(args)})

    c = str(camp)
    close = ["goal", c, "close", "G07", "reached"]
    reason = ["--reason", "Could bypass the gate, but staying still failed. Filed F01."]
    with pytest.raises(ValueError, match="lazy"):
        run(*close, *reason, "--at", "run:3", "--at", "run:4")
    with pytest.raises(ValueError, match="each axis"):
        goals.close(camp, "G07", "not-applicable", reason="Nothing here")
    with pytest.raises(ValueError, match="summary"):
        run(*close)
    attempts.add(camp, "Course", "loss", "run", 2, 6, approach="Hold still", cause="Timer")
    run(
        "stress",
        c,
        "add",
        "lazy",
        "--attempt",
        "A01",
        "--what",
        "No input",
        "--result",
        "Timed out",
    )
    with pytest.raises(ValueError, match="S01"):
        attempts.remove(camp, "A01", "Recorded in error")
    run(
        "stress",
        c,
        "add",
        "shortcut",
        "--session",
        "run",
        "--from",
        "7",
        "--to",
        "10",
        "--what",
        "Skip a gate",
        "--result",
        "Reached the finish",
    )
    run("stress", c, "absent", "progression", "--reason", "Only a fixed kit")
    assert not run("stress", c, "list")["missing"]
    closed = run(*close, *reason)["goal"]
    assert closed["attempts"] == ["A01"] and closed["evidence"] == ["run:6", "run:10"]
    text = Path(verdicts.packet(camp)["packet"]).read_text()
    for part in ("S01", "S02", "S03", "A01", "Timed out", "Skip a gate", "Only a fixed kit"):
        assert part in text
    for frame in (2, 6, 7, 10):
        assert f"[run:{frame}]" in text
    verdicts.submit(
        camp,
        "G07",
        "refuted",
        reviewer="Lee",
        relation="fresh-agent",
        reason="There are alternate kits",
        checked="Opened the equipment menu",
    )
    assert "probes" not in state.pick(state.active_goals(camp), "G07", "goal")
    run("stress", c, "remove", "S03", "--reason", "Found another kit")
    run(
        "stress",
        c,
        "add",
        "progression",
        "--session",
        "run",
        "--from",
        "12",
        "--to",
        "15",
        "--setup",
        "Stock",
        "--session",
        "run",
        "--from",
        "16",
        "--to",
        "20",
        "--setup",
        "Light",
        "--what",
        "Change kit",
        "--result",
        "Finished faster",
    )
    changed = run(*close, *reason)["goal"]
    assert verdicts.fingerprint(closed) != verdicts.fingerprint(changed)
    text = Path(verdicts.packet(camp)["packet"]).read_text()
    assert all(s in text for s in ["Stock", "Light", "[run:12]", "[run:20]", "Earlier verdict"])


def test_explicit_exclusions_get_reviewed_even_without_frames(camp):
    for axis in stress.AXES:
        stress.absent(camp, axis, f"Free drawing has no {axis} challenge")
    goals.close(camp, "G07", "reached", reason="Drawing tools without objectives or upgrades")
    assert Path(verdicts.packet(camp)["packet"]).read_text().count("Free drawing has no") == 3


def test_dominant_requires_one_completed_tactic_across_three_tries(camp):
    trace = state.read_trace(camp, "run")
    write_json(camp / "sessions/run/trace.json", {**trace, "snapshot": "at-course"})
    data = {
        "title": "One input wins",
        "summary": "Keep turning left",
        "severity": "minor",
        "category": "balance",
        "session": "run",
        "frames": [6],
        "challenge": "Course",
    }
    ordinary = add_finding(camp, **data, claim="structure")["finding"]
    assert "attempts" not in ordinary
    for i, (challenge, tactic, outcome) in enumerate(
        [
            ("Course", "Hold left", "win"),
            ("Course", "Hold left", "loss"),
            ("Course", "Hold right", "win"),
            ("Course", "Hold left", "abandoned"),
            ("Different", "Hold left", "win"),
        ]
    ):
        attempts.add(
            camp,
            challenge,
            outcome,
            "run",
            2 + i * 4,
            6 + i * 4,
            approach=tactic,
            cause="Timeout" if outcome == "loss" else "",
        )
    with pytest.raises(ValueError, match="3 completed"):
        update_finding(camp, ordinary["id"], claim="dominant")
    with pytest.raises(ValueError, match="approach"):
        add_finding(camp, **data, claim="dominant", approach="Hold right")
    attempts.add(camp, "Course", "win", "run", 22, 26, approach="HOLD   LEFT")
    assert not attempts.assess(camp, "Course")[0]["assessed"]
    entry = dispatch_tool(
        "campaign_finding_add",
        {
            "campaign": str(camp),
            **data,
            "claim": "dominant",
            "approach": "hold left",
        },
    )["finding"]
    assert entry["attempts"] == ["A01", "A02", "A06"]
    with pytest.raises(ValueError, match="finding"):
        attempts.remove(camp, "A01", "Miscounted")
    attempts.add(
        camp,
        "Course",
        "loss",
        "run",
        26,
        30,
        approach="Hold left",
        cause="Missed turn",
        variant={"tires": "soft"},
    )
    text = Path(verdicts.packet(camp)["packet"]).read_text().split("## F02")[-1]
    assert all(s in text for s in ("A01", "A02", "A06", "loss", "[run:2]", "[run:26]", "assisted"))
    assert all(
        s in text
        for s in ("A04", "abandoned", "A07", "after the claim", "tires=soft", "Missed turn")
    )
    assert "A03" not in text and "A05" not in text and attempts.CAVEAT in text
    verdicts.submit(
        camp,
        "F02",
        "overstated",
        reviewer="Jo",
        relation="fresh-agent",
        severity="minor",
        checked="All four completed tries",
        reason="It only worked twice",
    )
    assert "F02" not in [i["id"] for i in verdicts.waiting(camp)]
    attempts.remove(camp, "A07", "Recorded against the wrong kit")
    assert "F02" in [i["id"] for i in verdicts.waiting(camp)]
    revised = update_finding(camp, entry["id"], claim="structure")["finding"]
    assert "attempts" not in revised and "approach" not in revised
    attempts.remove(camp, "A01", "Miscounted")


@pytest.mark.parametrize("name", ["impression", "stress"])
def test_command_order_preserves_old_calls_and_campaign_names(camp, name, capsys):
    for args in ([name, str(camp), "list"], [name, "list", str(camp)]):
        assert cli.main(["campaign", *args]) == 0
        assert dispatch_tool("campaign_command", {"args": args})["ok"]
    parsed = cli.parser().parse_args(["campaign", name, "list", "list"])
    assert parsed.campaign == Path("list") and parsed.action == "list"


def test_three_losses_cannot_establish_a_winning_tactic(camp):
    for start in (2, 6, 10):
        attempts.add(
            camp,
            "Course",
            "loss",
            "run",
            start,
            start + 4,
            approach="Stay still",
            cause="Time expired",
        )
    with pytest.raises(ValueError, match="win or score"):
        add_finding(
            camp,
            title="Can stand still",
            category="balance",
            severity="major",
            summary="Standing still wins",
            session="run",
            frames=[6],
            claim="dominant",
            challenge="Course",
        )


def test_dominant_multiplayer_tries_do_not_count_toward_solo(camp, trial_factory):
    seeded = scope.initial(goals.seed(), "full", [], players=2)
    assert [(g["id"], g["key"]) for g in seeded[-2:]] == [("G07", "multiplayer"), ("G08", "stress")]
    folder = trial_factory("camp/sessions/cooperative", total=18, source="live", with_review=False)
    trace = state.read_trace(camp, "cooperative")
    trace["controller"] = {"players": [{"kind": "local"}, {"kind": "local"}]}
    write_json(folder / "trace.json", trace)
    for session in ("run", "cooperative"):
        for start in (2, 6):
            attempts.add(camp, "Course", "win", session, start, start + 4, approach="Stay still")

    def file(session):
        return add_finding(
            camp,
            title="Win without moving",
            category="balance",
            severity="major",
            summary="Standing still wins",
            session=session,
            frames=[6],
            claim="dominant",
            challenge="Course",
        )

    with pytest.raises(ValueError, match="3 completed"):
        file("run")
    attempts.add(camp, "Course", "win", "cooperative", 10, 14, approach="Stay still")
    assert file("cooperative")["finding"]["attempts"] == ["A03", "A04", "A05"]
    with pytest.raises(ValueError, match="3 completed"):
        file("run")


def test_old_action_first_commands_accept_arguments_and_options(camp):
    def run(*words):
        return dispatch_tool("campaign_command", {"args": list(words)})

    c = str(camp)
    path = camp / "sessions/run/trace.json"
    trace = state.read_trace(camp, "run")
    write_json(path, {**trace, "state": "running", "frames": trace["frames"][:1]})
    run(
        "impression", "expect", c, "--at", "run:0", "--subject", "Arrow", "--expect", "Start a race"
    )
    write_json(path, trace)
    run(
        "impression",
        "observe",
        c,
        "I01",
        "--at",
        "run:1",
        "--saw",
        "Began a race",
        "--clarity",
        "clear",
    )
    run("stress", "absent", c, "progression", "--reason", "Fixed roster and route")
    run("stress", "remove", c, "S01", "--reason", "Found the options screen")
    run(
        "stress",
        "add",
        c,
        "shortcut",
        "--session",
        "run",
        "--from",
        "2",
        "--to",
        "6",
        "--what",
        "Cut the corner",
        "--result",
        "Reset to start",
    )
    assert run("stress", c, "list")["missing"] == ["lazy", "progression"]
