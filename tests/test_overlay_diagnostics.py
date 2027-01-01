"""Repeated overlays require both visual and live input evidence."""

from copy import deepcopy

import pytest

from playtester.diagnostics import scan


def trace(rows, *, start=0, rate=60):
    return {
        "mode": "live",
        "ticks_per_second": rate,
        "frames": [
            {
                "id": i,
                "source": "live",
                "ticks": ticks,
                "input": action,
                "stage_before": stage,
                "dhash": screen,
            }
            for i, (ticks, action, stage, screen) in enumerate(rows, start)
        ],
    }


def bits(n):
    return f"{(1 << n) - 1:032x}"


def visits(count=4):
    # Exactly 3 s per toggle and 45 s from the first opening to the fourth.
    # The first three visits change 28 bits each way. The fourth scene differs by 15.
    rows = []
    for i in range(count):
        t = 240 + 300 * i
        scene = bits(100 if i < 3 else 85)
        rows.extend(
            [
                (t, "right:240", "play", scene),
                (t + 30, "x:4:26", "play", bits(128)),
                (t + 60, "x:5:25", "menu", scene),
            ]
        )
    return trace(rows, rate=20)


def test_first_window_per_session_without_mutating_evidence():
    sessions = [("a", visits(5)), ("b", visits(3)), ("c", visits(4))]
    original = deepcopy(sessions)
    assert scan(iter(sessions)) == [
        {
            "kind": "repeated_overlay",
            "session": name,
            "frames": [1, 4, 7, 10],
            "seconds": 45.0,
            "control": "x",
        }
        for name in ("a", "c")
    ]
    assert sessions == original


def test_window_can_start_after_an_earlier_unrelated_opening():
    trial = visits(5)
    trial["frames"][1]["dhash"] = bits(32)
    assert scan([("a", trial)])[0]["frames"] == [4, 7, 10, 13]


@pytest.mark.parametrize("stage", ["menu", "pause", "map", "overlay", "inventory"])
def test_opening_or_return_tag_and_sampled_live_inputs_count(stage):
    trial = visits()
    rows = trial["frames"]
    rows[3]["stage_before"] = "combat"
    rows[4].update(stage_before=stage, sample={"step": 4, "tick": rows[4]["ticks"]})
    rows[5]["stage_before"] = "play"
    assert scan([("a", trial)])


@pytest.mark.parametrize(
    ("index", "change"),
    [
        (0, {"dhash": bits(101)}),  # Only 27 bits changed on opening.
        (2, {"dhash": bits(101)}),  # Only 27 bits changed on return.
        (2, {"dhash": bits(85)}),  # Returned 15 bits away from the original scene.
        (10, {"dhash": bits(113)}),  # Fourth opening differs by 15 bits.
        (2, {"ticks": 301}),  # One tick too long to return.
        (10, {"ticks": 1171}),  # One tick beyond the opening window.
        (4, {"dhash": "0" * 31}),
        (4, {"dhash": "z" * 32}),
        (5, {"stage_before": "play"}),
        (5, {"input": "b:5:25"}),
        (3, {"input": "wait:240"}),
        (3, {"input": "x:240"}),
        (3, {"stage_before": "menu"}),
    ],
)
def test_each_visit_and_gap_must_qualify(index, change):
    trial = visits()
    trial["frames"][index].update(change)
    assert not scan([("a", trial)])


def test_visual_tolerance_applies_to_returns_and_openings_but_requires_scene_change():
    trial = visits()
    rows = trial["frames"]
    rows[2]["dhash"] = bits(86)
    rows[10]["dhash"] = bits(114)
    assert scan([("a", trial)])
    rows[9]["dhash"] = rows[11]["dhash"] = bits(86)
    assert not scan([("a", trial)])


@pytest.mark.parametrize("control", ["wait:30", "b:30", None])
def test_four_visits_need_the_same_nonempty_control(control):
    trial = visits()
    trial["frames"][4]["input"] = trial["frames"][5]["input"] = control
    assert not scan([("a", trial)])


@pytest.mark.parametrize("index", [3, 4, 5])
def test_missing_hash_cannot_support_a_visit(index):
    trial = visits()
    del trial["frames"][index]["dhash"]
    assert not scan([("a", trial)])


@pytest.mark.parametrize("interruption", [{"source": "replay"}, {"stage_before": "access"}])
@pytest.mark.parametrize("index", [4, 6])
def test_cannot_skip_access_or_replay_within_or_between_visits(interruption, index):
    trial = visits()
    rows = trial["frames"]
    rows.insert(index, {**rows[index], **interruption, "ticks": rows[index]["ticks"] - 1})
    for i, row in enumerate(rows):
        row["id"] = i
    assert not scan([("a", trial)])


def test_recorded_live_windows_with_controls_renamed():
    # Retain only the measured ticks, stage tags, input timing and 128-bit hashes.
    moving = trace(
        [
            (4013, "right:192", "play", "107efeffff0c00001b07030f0000ffff"),
            (4026, "x:4:9", "menu", "09591b1f1f1f1c004c8dcd8fc040c77f"),
            (4039, "x:5:8", "play", "307efeffff1a00001b07070f0000ffff"),
            (4232, "right:193", "play", "007efeffff0e00001b2313070000ffff"),
            (4574, "up:342", "play", "387afffafefe40001f3d7f37001bfbff"),
            (4586, "x:5:7", "menu", "09591b1f1f1f1c004c8dcd8fc040c77f"),
            (4599, "x:5:8", "play", "387afff8fefe00001f3d7737001bffff"),
            (4810, "left:211", "play", "387efef8f8f870001b2f7f1f000effff"),
            (5146, "up:336", "play", "187cffffffe000001b3d3507001cffff"),
            (5430, "right:284", "play", "1c3cfeffffe008001b1931070018ffef"),
            (5444, "x:5:9", "menu", "09591b1f1f1f1c004c8dcd8fc040c77f"),
            (5457, "x:5:8", "play", "1c3cfeffffe02c001b1931270018ffef"),
            (5696, "left:239", "play", "043cfefffffc20000323771f0000cfff"),
            (6012, "up:316", "play", "fcf0e2fe7e7626023a791b113ce1d9fe"),
            (6025, "x:5:8", "menu", "09591b1f1f1f1c004c8dcd8fc041c77f"),
            (6037, "x:4:8", "play", "fcf0e1fe723622023a7919191ce1dbfd"),
        ],
        start=37,
    )
    # The four returns were sampled during continuous input.
    for step, tick in [(39, 4036), (43, 4595), (48, 5454), (52, 6035)]:
        moving["frames"][step - 37]["sample"] = {"step": step, "tick": tick}
    navigation = trace(
        [
            (975, "b:5:90", "menu", "ffef17fffff120002071389ee800ffff"),
            (1025, "right:5:45", "menu", "ffff1f7ff3f8100062033c8ee00c6fff"),
            (1075, "right:5:45", "menu", "ffef0dfffff108002261398ef0007ff7"),
            (1125, "right:5:45", "menu", "ffff0f5ffff0000032253a86f0046ffb"),
            (1175, "right:5:45", "menu", "ffef17fffff120006031389ee800ffff"),
            (1300, "b:5:120", "menu", "f9000efecc0000704c57633bf900ff07"),
            (1365, "x:5:60", "menu", "fb010efecc0000704c57e55cf900ff07"),
            (1430, "x:5:60", "menu", "fb1b1c1c7f0000e04c0e0e78fb01ff1f"),
            (1495, "x:5:60", "menu", "fb030efecc0000704c57e55cfb01ff07"),
        ],
        start=19,
    )
    assert scan([("one", navigation), ("two", moving)]) == [
        {
            "kind": "repeated_overlay",
            "session": "two",
            "frames": [38, 42, 47, 51],
            "seconds": 33.3,
            "control": "x",
        }
    ]
