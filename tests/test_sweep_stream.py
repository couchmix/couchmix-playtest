"""A sweep compares exact screenshots on both sides of the changed command."""

from copy import deepcopy

import pytest

from playtester.batching import replay_groups
from playtester.sweep import alternatives, vary


def recording():
    return {
        "frames": [
            {"id": 0},
            {"id": 1, "input": "right:30", "sample": {"step": 1, "tick": 25}},
            {"id": 2, "input": "right:1", "sample": {"step": 1, "tick": 25}},
            {"id": 3, "input": "left:20:10", "sample": {"step": 3, "tick": 40}},
            {"id": 4, "input": "x:10", "sample": {"step": 4, "tick": 70}},
            {"id": 5, "input": "wait:5"},
        ]
    }


def boundaries(trial):
    rows = trial["frames"]
    return list(replay_groups([r["id"] for r in rows[1:]], rows))


def test_sweep_freezes_just_before_and_after_the_replacement(game):
    trial = recording()
    variants = alternatives(trial, game, 3, ["x:30", "wait:30"])
    variants.append(("hold", vary(trial, 3, 45)))
    for _, variant in variants:
        assert boundaries(variant) == [[1, 2], [3], [4, 5]]
        assert variant["frames"][2] == {"id": 2, "input": "right:1"}
        assert "sample" not in variant["frames"][3]
        for index in (0, 1, 4, 5):
            assert variant["frames"][index] == trial["frames"][index]
    assert trial == recording()


@pytest.mark.parametrize("clipped", [False, True])
def test_next_uses_the_last_exact_screen_even_when_the_recording_was_clipped(game, clipped):
    trial = recording()
    if clipped:
        trial["frames"].pop()
    before = deepcopy(trial)
    for _, variant in alternatives(trial, game, None, ["x:5", "wait:5"]):
        assert variant["frames"][:-2] == before["frames"][:-1]
        assert "sample" not in variant["frames"][-2]
        assert "sample" not in variant["frames"][-1]
    assert trial == before
