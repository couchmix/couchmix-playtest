"""Only full, live tries on a named save can count toward a challenge."""

from pathlib import Path

import pytest

from playtester import attempts, goals, scope, state, verdicts
from playtester.campaign import add_finding, init_campaign
from playtester.session import write_json


@pytest.fixture
def camp(game, tmp_path):
    directory = tmp_path / "camp"
    init_campaign(game.repo, directory)
    return directory


@pytest.fixture
def record(camp, trial_factory):
    def create(name, *, snapshot="harbor", saved=None, replay=None, source=("origin", 8)):
        folder = trial_factory(f"camp/sessions/{name}", source="live", with_review=False)
        trace = state.load(folder, "trace", {})
        if snapshot:
            trace["save_from"] = str(camp / "snapshots" / snapshot)
            trace["snapshot"] = snapshot
            trace["snapshot_source"] = {"session": source[0], "frame": source[1]}
        if saved:
            trace["save_from"] = str(camp / "sessions" / saved)
        if replay:
            parent, until = replay
            trace["branched_from"] = {"session": str(camp / "sessions" / parent), "until": until}
            for frame in trace["frames"][1 : until + 1]:
                frame["source"] = "branch"
        write_json(folder / "trace.json", trace)

    return create


def attempt(camp, name, outcome="win", start=2, **kwargs):
    return attempts.add(
        camp,
        "Ferry",
        outcome,
        name,
        start,
        8,
        approach="Steer around the rocks",
        cause="Hull damage" if outcome == "loss" else "",
        variant={"character": "River"},
        **kwargs,
    )["attempt"]


def test_assistance_follows_a_named_save_but_not_ordinary_continuations(camp, record):
    record("origin", snapshot=None)
    record("plain", snapshot=None, saved="origin")
    assert not attempt(camp, "plain")["assisted"]
    assert "snapshots" not in attempts.assess(camp)[0]

    record("side")
    record("later", saved="side")
    record("retry", saved="later", replay=("later", 1))
    for name in ("side", "later", "retry"):
        row = attempt(camp, name)
        assert row["snapshot"] == "harbor" and row["assisted"] and not row["from_start"]
    assessment = attempts.assess(camp)[0]
    assert assessment["wins"] == assessment["finished"] == 1
    assert assessment["assisted"] == 3
    assert assessment["snapshots"] == {"harbor": {"assisted": 3, "finished": 0}}
    assert not assessment["assessed"] and not assessment["comparable"]


def test_partial_runs_never_establish_losses_wins_or_difficulty(camp, record):
    for i, outcome in enumerate(("loss", "loss", "loss", "win", "score")):
        record(str(i))
        attempt(camp, str(i), outcome, score=20 if outcome == "score" else None)
    summary = attempts.assess(camp)[0]
    assert summary["assisted"] == 5 and not summary["finished"]
    assert summary["median_score"] is None and not summary["causes"] and not summary["variants"]
    with pytest.raises(ValueError, match="Fair losses recorded: 0"):
        goals.close(camp, "G03", "blocked", challenge="Ferry", reason="Stuck on the rocks")
    with pytest.raises(ValueError, match="unassisted failure"):
        goals.close(camp, "G03", "reached", at=["0:8"])
    course = scope.add(camp, "main", ["Ferry"])["added"][0]
    for name in ("3", "4"):
        with pytest.raises(ValueError, match="unassisted win or score"):
            goals.close(camp, course["id"], "reached", at=[f"{name}:8"])
    with pytest.raises(ValueError, match="more fair tries"):
        add_finding(
            camp,
            category="balance",
            severity="major",
            title="River cannot steer",
            summary="Hit the rocks every time",
            claim="difficulty",
            challenge="Ferry",
            session="0",
            frames=[8],
        )


def test_declared_fresh_starts_count_for_variants_and_are_reviewable(camp, record):
    record("origin", snapshot=None)
    record("practice")
    attempt(camp, "practice", "loss", start=0)
    for name in ("one", "two", "three"):
        record(name)
        row = attempt(camp, name, from_start=True)
        assert row["snapshot"] == "harbor" and row["from_start"] and not row["assisted"]
    summary = attempts.assess(camp)[0]
    assert summary["snapshots"] == {"harbor": {"assisted": 1, "finished": 3}}
    assert summary["comparable"] == ["character River"]
    assert summary["variants"]["character River"]["wins"] == summary["wins"] == 3
    course = scope.add(camp, "main", ["Ferry"])["added"][0]
    goals.close(camp, course["id"], "reached", at=["one:8"])
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    assert "named snapshot `harbor`" in packet and "assisted, excluded" in packet
    assert "counted, declared `--from-start`" in packet
    assert (
        "../sessions/one/screens/002.jpg" in packet and "../sessions/one/screens/008.jpg" in packet
    )
    assert "at boot" in packet


def test_from_start_cannot_override_mid_attempt_or_replayed_moves(camp, record):
    record("origin", snapshot=None)
    attempt(camp, "origin")
    record("mid", source=("origin", 4))
    assert attempt(camp, "mid", from_start=True)["assisted"]
    record("branch", replay=("origin", 4))
    assert attempt(camp, "branch", start=4, from_start=True)["assisted"]
    record("early", replay=("origin", 2))
    assert attempt(camp, "early", start=0, from_start=True)["assisted"]
    record("door", replay=("origin", 2))
    assert not attempt(camp, "door", start=2, from_start=True)["assisted"]


def test_a_reused_image_cannot_establish_a_fresh_start(camp, record):
    record("retry")
    folder = camp / "sessions/retry"
    trace = state.read_trace(camp, "retry")
    trace["frames"][2]["sample"] = {"step": 1, "tick": 25}
    write_json(folder / "trace.json", trace)
    assert attempt(camp, "retry", from_start=True)["assisted"]
