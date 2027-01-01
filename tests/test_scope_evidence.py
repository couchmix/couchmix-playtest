"""Evidence for a route or player request must account for each distinct target."""

import json

import pytest

from playtester import attempts, goals, scope
from playtester.campaign import init_campaign


def record(camp, stages, *, cue=""):
    session = camp / "sessions" / "run"
    session.mkdir()
    frames = [{"id": 0, "source": "boot", "ticks": 0}]
    for i, stage in enumerate(stages, 1):
        frames.append(
            {
                "id": i,
                "source": "live",
                "input": "right:60",
                "ticks": 60 * i,
                "stage_before": stage,
                "cue": cue,
            }
        )
    trace = {"game": {"slug": "fake"}, "mode": "live", "frames": frames}
    (session / "trace.json").write_text(json.dumps(trace))


def test_rooms_need_a_new_play_frame_even_when_combining_prior_visits(tmp_path, game):
    camp = tmp_path / "rooms"
    init_campaign(game.repo, camp, rooms=["1", "2", "3"])
    record(camp, ["menu", "play", "menu", "play", "dialogue", "transition"])
    goals.close(camp, "G02", "reached", at=["run:1", "run:2"], reason="Found the key")
    for context in ("run:3", "run:6"):
        with pytest.raises(ValueError, match="different moment"):
            goals.close(camp, "G03", "reached", at=["sessions/run:2", context], reason="No exit")
    # The same map and doorway are useful context alongside new play in the next room.
    second = goals.close(
        camp, "G03", "reached", at=["run:1", "run:2", "run:4"], reason="Unlocked the gate"
    )
    assert second["goal"]["evidence"] == ["run:1", "run:2", "run:4"]
    with pytest.raises(ValueError, match="different moment"):
        goals.close(camp, "G04", "reached", at=["run:2", "run:4", "run:3"], reason="No exit")
    goals.close(camp, "G04", "reached", at=["run:4", "run:5"], reason="The guard talks")


@pytest.mark.parametrize("kind", ["side", "mode", "choice", "ending", "system"])
def test_route_peers_need_distinct_evidence_and_challenges(tmp_path, game, kind):
    camp = tmp_path / kind
    init_campaign(game.repo, camp, scope="full")
    record(camp, ["menu" if kind == "system" else "play", "boss", "play"])
    one, two, three = scope.add(camp, kind, ["A", "B", "C"])["added"]
    goals.close(camp, one["id"], "reached", at=["run:1"], challenge="First")
    with pytest.raises(ValueError, match="different moment"):
        goals.close(camp, two["id"], "reached", at=["run:1"])
    with pytest.raises(ValueError, match="already counts"):
        goals.close(camp, two["id"], "reached", at=["run:2"], challenge="FIRST")
    goals.close(camp, two["id"], "reached", at=["run:2"])
    with pytest.raises(ValueError, match="different moment"):
        goals.close(camp, three["id"], "reached", at=["run:1", "run:2"])
    goals.close(camp, three["id"], "reached", at=["run:1", "run:3"])
    # A single move can demonstrate different things, e.g. a character in a new mode.
    other = scope.add(camp, "choice" if kind != "choice" else "mode", ["D"])["added"][0]
    goals.close(camp, other["id"], "reached", at=["run:2"])


def test_menu_interactions_are_valid_for_focus_but_not_play(tmp_path, game):
    camp = tmp_path / "menus"
    init_campaign(game.repo, camp, focus=["Remap jump"], rooms=["7"])
    record(camp, [" Menu "])
    with pytest.raises(ValueError, match="--stage"):
        goals.close(camp, "G02", "reached", at=["run:1"], reason="Door appears on map")
    goals.close(camp, "G03", "reached", at=["run:1"], reason="Jump now uses B")


@pytest.mark.parametrize("stage,cue", [(None, ""), (None, "probe right"), ("boss", "")])
def test_custom_or_untagged_live_wins_can_complete_a_level(tmp_path, game, stage, cue):
    camp = tmp_path / "levels"
    init_campaign(game.repo, camp, levels=["4"])
    record(camp, [stage, stage], cue=cue)
    title = "24 Hours to Live"
    attempts.add(camp, title, "win", "run", 0, 2, approach="Race the clock")
    result = goals.close(camp, "G02", "reached", at=["run:2"], reason="Escaped on time")
    assert result["goal"]["challenge"] == title


def test_results_and_menus_alone_cannot_prove_a_win(tmp_path, game):
    camp = tmp_path / "level"
    init_campaign(game.repo, camp, levels=["4"])
    record(camp, ["menu", "result", "play"])
    attempts.add(camp, "Level 4", "win", "run", 0, 2, approach="Open the high scores")
    with pytest.raises(ValueError, match="live gameplay"):
        goals.close(camp, "G02", "reached", at=["run:2", "run:3"], reason="Top of the board")


@pytest.mark.parametrize("name", ["2-1", "Level 2-1", "3:10 to Yuma", "20,000 Leagues", "4 Falls"])
def test_titles_and_compound_ids_are_left_for_review(name):
    scope._check_name({"requested": "level", "text": "Level 4"}, name)


@pytest.mark.parametrize(
    "name", ["3", "3: The River", "Level 3", "LEVEL 3 Falls", "Level #3: River"]
)
def test_explicit_level_conflicts_still_fail(name):
    with pytest.raises(ValueError, match="doesn't match Level 4"):
        scope._check_name({"requested": "level", "text": "Level 4"}, name)
