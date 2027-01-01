"""Timing trials perturb absolute controller edges without adding freezes."""

import random
from copy import deepcopy

import pytest

from playtester import roster, session
from playtester.batching import replay_groups
from playtester.difficulty_timing import variant
from playtester.game import Step


def recording(*commands, streamed=()):
    rows = [{"id": 0, "ticks": 0, "input": None}]
    for i, command in enumerate(commands, 1):
        tick = rows[-1]["ticks"] + Step.parse(command).ticks
        row = {"id": i, "ticks": tick, "input": command}
        if i in streamed:
            row["sample"] = {"step": i, "tick": tick}
        rows.append(row)
    return {
        "frames": rows,
        "snapshot": "nearby",
        "save_from": "/snapshots/nearby",
        "source": {"revision": "old"},
    }


def events(trace):
    result = []
    tick = 0
    for i, row in enumerate(trace["frames"][1:], 1):
        step = Step.parse(row["input"])
        if step.pads:
            result.append((tick, tick + step.frames, step.pads))
        tick += step.ticks
        assert (row["id"], row["ticks"]) == (i, tick)
    return result


@pytest.mark.parametrize("mode", ["press", "release", "both"])
def test_absolute_jitter_over_240_unconstrained_moves(mode):
    trace = recording("wait:20", *(["p1=ls-left@30+x,p2=up+a:20:16", "rt@80+b:18:17"] * 120))
    result = variant(trace, 0, 241, jitter=6, mode=mode, window=None, rng=random.Random(42))
    # Enough slack on every side to hit each independent seeded target exactly.
    rng = random.Random(42)
    expected = []
    for press, release, pads in events(trace):
        if mode != "release":
            press += rng.randint(-6, 6)
        if mode != "press":
            release += rng.randint(-6, 6)
        expected.append((press, release, pads))
    assert events(result) == expected
    assert result["frames"][-1]["ticks"] == trace["frames"][-1]["ticks"]


@pytest.mark.parametrize("mode", ["press", "release", "both"])
def test_clamps_dense_edges_and_step_limits_without_dropping_or_overlapping(mode):
    trace = recording(
        "a:1",
        "b:1",
        "x:1",
        "wait:1",
        "a:1:1",
        "a:1",
        "b:600:600",
        "wait:600:600",
        "left:600",
        "right:600",
        "x:1",
        "y:1",
    )
    original = events(trace)
    for seed in range(20):
        for jitter in (6, 1300):
            result = variant(
                trace, 0, 12, jitter=jitter, mode=mode, window=None, rng=random.Random(seed)
            )
            shifted = events(result)
            assert result["frames"][-1]["ticks"] == trace["frames"][-1]["ticks"]
            previous = 0
            for (p, r, chord), (press, release, pads) in zip(original, shifted, strict=True):
                assert chord == pads
                assert previous <= press < release
                assert abs(p - press) <= (0 if mode == "release" else jitter)
                assert abs(r - release) <= (0 if mode == "press" else jitter)
                previous = release
            assert shifted[3][1] < shifted[4][0]  # repeated taps stay distinct


def test_window_isolation_delayed_first_press_and_replay_groups(pad_game_fixture):
    trace = recording(
        "a:2",
        "x:3",
        "right:20:15",
        "p1=up+x,p2=ls-left@40:20:15",
        "up:3",
        "left:5",
        "a:8",
        streamed=(1, 3, 4, 5),
    )
    trace.update(game=pad_game_fixture.serializable(), controller=roster.controller(("p1", "p2")))
    before = deepcopy(trace)
    result = variant(trace, 1, 6, jitter=6, mode="both", window=(2, 4), rng=random.Random(5))
    assert trace == before
    rows = result["frames"]
    assert rows[:3] == trace["frames"][:3]
    assert rows[5]["ticks"] == trace["frames"][4]["ticks"]
    assert rows[6:] == [dict(row, id=row["id"] + 1) for row in trace["frames"][5:7]]
    actions = session.replay_actions(result, pad_game_fixture)
    assert [list(map(str, group)) for group in replay_groups(actions, rows)] == [
        ["a:2", "x:3"],
        ["wait:3", "right:15:22", "p1=up+x,p2=ls-left@40:14:16", "up:3", "left:5"],
    ]


def test_baseline_is_exact_and_independent_and_wait_only_windows_do_not_move():
    trace = recording("x:20", "wait:6:4", "wait:20", "p1=a:3:0", streamed=(1, 2))
    for jitter in (0, 6):
        result = variant(
            trace, 0, 4, jitter=jitter, mode="both", window=(1, 3), rng=random.Random(1)
        )
        assert result == trace
        result["source"]["revision"] = "new"
        result["frames"][1]["sample"]["tick"] = 1
        assert trace["source"]["revision"] == "old"
        assert trace["frames"][1]["sample"]["tick"] == 20


def test_control_silences_whole_attempt_and_grace_begins_at_nominal_end():
    trace = recording(
        "start:15",
        "a:600:600",
        "wait:6:4",
        "p1=up,p2=a:3",
        "left:1:1",
        "x:2",
        streamed=(1, 3),
    )
    for control in (True, False):
        result = variant(
            trace,
            1,
            5,
            jitter=0,
            mode="both",
            window=(2, 3),
            rng=random.Random(5),
            control=control,
            grace_ticks=1301,
        )
        rows = result["frames"]
        assert rows[:2] == trace["frames"][:2]
        assert [r["ticks"] for r in rows[:6]] == [r["ticks"] for r in trace["frames"][:6]]
        assert [r.get("sample") for r in rows[:6]] == [r.get("sample") for r in trace["frames"][:6]]
        if control:
            assert events(result) == events(trace)[:1]
        else:
            assert rows[:6] == trace["frames"][:6]
        assert rows[-1]["ticks"] == trace["frames"][5]["ticks"] + 1301
        assert all(not Step.parse(row["input"]).pads for row in rows[6:])
        assert all(row.get("sample") for row in rows[6:-1]) and not rows[-1].get("sample")


def test_console_return_can_precede_a_timing_window_but_cannot_be_retimed():
    trace = recording("wait:12", "a:12:8")
    trace["frames"][1].update(source="lifecycle", lifecycle={"op": "suspend"})
    with pytest.raises(ValueError, match="without console events"):
        variant(trace, 0, 2, jitter=2, mode="both", window=(0, 1), rng=random.Random(1))
    result = variant(trace, 0, 2, jitter=2, mode="both", window=(1, 2), rng=random.Random(1))
    assert result["frames"][1] == trace["frames"][1]


@pytest.mark.parametrize("window", [(0, 2), (1, 1), (2, 1), (2, 4)])
def test_window_must_be_nonempty_and_within_attempt(window):
    trace = recording("a:1", "b:2", "x:3", "y:4")
    with pytest.raises(ValueError, match="window"):
        variant(trace, 1, 3, jitter=2, mode="both", window=window, rng=random.Random(1))


class Extreme:
    def __init__(self, early=False):
        self.early = early
        self.draws = 0

    def randint(self, low, high):
        self.draws += 1
        return low if self.early else high


def physical(trace):
    from playtester.difficulty import _events

    events(trace)  # Check cumulative tick accounting, including inserted commands.
    return list(_events(trace["frames"]))


@pytest.mark.parametrize("mode", ["press", "release", "both"])
@pytest.mark.parametrize("second", ["right+a:20", "p1=right+a,p2=left:20"])
def test_running_jump_preserves_each_pad_across_add_and_remove(mode, second):
    run = "p1=right,p2=left" if "p2" in second else "right"
    trace = recording(f"{run}:30", second, f"{run}:20:10", streamed=(1, 2))
    held = physical(trace)[0][2]
    pressed = 30 + (6 if mode != "release" else 0)
    released = 50 + (6 if mode != "press" else 0)
    shifted = variant(trace, 0, 3, jitter=6, mode=mode, window=None, rng=Extreme())
    assert physical(shifted) == [
        (6 if mode != "release" else 0, pressed, held),
        (pressed, released, held | {"a"}),
        (released, 70 if mode == "press" else 76, held),
    ]


@pytest.mark.parametrize("mode", ["press", "release", "both"])
def test_narrow_window_carries_held_direction_and_locks_suffix(mode):
    trace = recording("right:30", "right+a:20", "right:20:10", streamed=(1, 2))
    for early in (True, False):
        shifted = variant(trace, 0, 3, jitter=6, mode=mode, window=(1, 2), rng=Extreme(early))
        pressed = 30 if early or mode == "release" else 36
        assert physical(shifted) == [
            (0, pressed, {"right"}),
            (pressed, 50, {"right", "a"}),
            (50, 70, {"right"}),
        ]
        assert shifted["frames"][1] == trace["frames"][1]
        assert shifted["frames"][-1]["input"] == trace["frames"][-1]["input"]
        assert all(r.get("sample") for r in shifted["frames"][1:-1])
    # A removal at the left edge must keep the old chord until the new release.
    shifted = variant(trace, 0, 3, jitter=6, mode=mode, window=(2, 3), rng=Extreme())
    assert physical(shifted)[1][1] == (50 if mode == "press" else 56)


@pytest.mark.parametrize("mode", ["press", "release", "both"])
@pytest.mark.parametrize(
    ("before", "after"), [("right+a", "right+b"), ("ls-right@30", "ls-right@70")]
)
def test_analog_and_mixed_changes_move_as_one_in_both_mode(mode, before, after):
    trace = recording(f"{before}:30", f"{after}:30:20")
    for early in (True, False):
        shifted = variant(trace, 0, 2, jitter=6, mode=mode, window=None, rng=Extreme(early))
        first, second = physical(shifted)
        expected = 30 + (-6 if early else 6) if mode == "both" else 30
        assert first[1] == second[0] == expected


def test_identical_split_is_passive_even_with_different_order_and_full_analog_spelling():
    trace = recording("a+lt:30", "lt@100+a:30", "lt+a:30")
    assert physical(trace) == physical(recording("lt+a:90"))
    assert physical(trace) != physical(recording("a+lt:30:1", "a+lt:59"))
    rng = Extreme()
    result = variant(trace, 0, 3, jitter=6, mode="both", window=(1, 2), rng=rng)
    assert rng.draws == 0 and result == trace
    variant(trace, 0, 3, jitter=6, mode="both", window=None, rng=rng)
    assert rng.draws == 2  # One physical press and one release.


@pytest.mark.parametrize("before", ["a:42:12", "wait:54", "wait:49:5"])
def test_first_press_borrows_only_streamed_neutral_time(before):
    trace = recording(before, "a:30:12", "a:54:30", streamed=(1, 2))
    saved = deepcopy(trace)
    for early in (True, False):
        shifted = variant(trace, 0, 3, jitter=6, mode="press", window=(1, 2), rng=Extreme(early))
        taps = physical(shifted)
        assert taps[:-2] == physical(trace)[:-2]
        assert taps[-2] == (48 if early else 60, 84, {"a"})
        assert taps[-1] == (96, 150, {"a"})
        assert trace == saved
    for source, start in [(trace, 1), (recording(before, "a:30:12", "a:54:30"), 0)]:
        shifted = variant(
            source, start, 3, jitter=6, mode="press", window=(1, 2), rng=Extreme(True)
        )
        assert shifted["frames"][:2] == source["frames"][:2]
        assert physical(shifted)[-2][0] == 54


def test_extreme_early_draw_preserves_a_neutral_tick_and_keeps_holds_inside_window():
    trace = recording("a:12:16", "a:30", "a+x:20", "a:20:10", streamed=(1, 2, 3))
    shifted = variant(trace, 0, 4, jitter=600, mode="both", window=(1, 4), rng=Extreme(True))
    taps = physical(shifted)
    assert taps[0] == (0, 12, {"a"})
    assert taps[1] == (13, 29, {"a"})
    assert taps[2][0] == 29 and taps[3][0] > 29
