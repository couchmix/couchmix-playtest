"""Multiplayer commands and per-pad evidence. No game runtime is needed."""

import hashlib
import os
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from playtester import roster
from playtester.analysis import condition, responses
from playtester.anchors import guard_inputs
from playtester.controls import AXIS_CHECK, PAD_PROTOCOL, State
from playtester.game import Step
from playtester.report import controller_summary, pad_readout, render
from playtester.review import (
    COUCHMIX_FILES,
    check_controller,
    check_device,
    digest,
    load_trace,
    screens,
)
from playtester.session import write_json
from playtester.sweep import alternatives, vary


def test_parse_multiplayer(pad_game_fixture):
    assert Step.parse("p1=A:5") == Step(("a",), 5)
    assert str(Step.parse("P1=X:4")) == "x:4"
    assert Step.parse("wait:8").pads == ()
    assert list(Step.parse("wait:8").segments()) == [((), 8)]
    action = Step.parse("p2=ls-right+a,p1=ls-left+x:30:15")
    assert str(action) == "p1=ls-left+x,p2=ls-right+a:30:15"
    assert list(action.segments()) == [
        ({1: ("ls-left", "x"), 2: ("ls-right", "a")}, 30),
        ((), 15),
    ]
    assert replace(action, frames=20, rest=0) == Step.parse("p1=ls-left+x,p2=ls-right+a:20")
    for step in (action, Step.parse("p2=up:12"), Step.parse("all=rt:10")):
        with pytest.raises(ValueError, match="pads"):
            _ = step.keys
    pending = Step.parse("all=rt:50:10")
    assert pending.ticks == 60 and str(pending) == "all=rt:50:10"
    with pytest.raises(ValueError, match="unexpanded"):
        list(pending.segments())
    assert str(pad_game_fixture.validate(pending)) == "rt:50:10"
    expanded = pad_game_fixture.validate(pending, pad_count=4)
    assert str(expanded) == "p1=rt,p2=rt,p3=rt,p4=rt:50:10"
    assert expanded == Step.parse(str(expanded))


@pytest.mark.parametrize(
    "bad",
    [
        "p0=a",
        "p5=a",
        "p01=up",
        "p3=a",
        "p2=",
        "p2=wait",
        "p1=a,p1=b",
        "a,p2=b",
        "p1=a,b",
        "all=a,p2=b",
        "p2=a,all=b",
        "all=a,all=b",
        "p2=rt+rt@25",
        "p2=left+right",
        "p2=x+x",
        "p2=esc",
        "all=up+down",
        "p2=a+b+x+y+rt+lb",
    ],
)
def test_reject_bad_commands(pad_game_fixture, bad):
    with pytest.raises(ValueError):
        pad_game_fixture.validate(Step.parse(f"{bad}:15"), pad_count=2)


def _state(keys, frames):
    requested = State.from_controls(keys)
    return {
        "frames": frames,
        "buttons": list(requested.buttons),
        "axes": list(requested.axes),
        "received_buttons": list(requested.buttons),
        "received_axes": [v / (32768 if v < 0 else 32767) for v in requested.axes],
        "evdev_clients": 1,
        "unread_bytes": 0,
        "stalled_drops": 0,
        "delivered": True,
    }


@pytest.fixture
def trial(trial_factory, pad_game_fixture):
    folder = trial_factory(total=4, with_review=False)
    trace = load_trace(folder)
    trace.update(
        protocol=PAD_PROTOCOL,
        runtime={"backend": "couchmix"},
        game=pad_game_fixture.serializable(),
        controller=roster.controller(("p1", "guest")),
        source={"controller": dict.fromkeys((*COUCHMIX_FILES, "pad_host.py"), "c" * 64)},
    )
    keys = ("1", "2")
    trace["controller"].update(
        players=[
            {"slot": 0, "device": "/dev/input/event0", "kind": "profile", "id": "playtest"},
            {"slot": 1, "device": "/dev/input/event1", "kind": "guest", "id": None},
        ],
        seeded_profiles=dict.fromkeys(roster.PROFILES, False),
        pads_live=dict.fromkeys(keys, True),
        pads_opened=dict.fromkeys(keys, True),
        pad_opened=True,
        stalled_drops=dict.fromkeys(keys, 0),
        axis_check={key: [_state(names, 0) for names in AXIS_CHECK] for key in keys},
    )
    for row, spec in zip(
        trace["frames"],
        (None, "p2=a:20:10", "p1=ls-left,p2=ls-right:30", "ls-left:30"),
        strict=True,
    ):
        row["sha256"] = hashlib.sha256((folder / row["file"]).read_bytes()).hexdigest()
        row["input"] = spec
        action = Step.parse(spec) if spec else Step((), trace["game"]["boot"])
        row["controller"] = []
        for names, frames in action.segments():
            commands = names if isinstance(names, dict) else {1: names}
            row["controller"].append(
                {
                    "duration_ms": frames * 1000 / 60,
                    "frames": frames,
                    "pads": {k: _state(commands.get(int(k), ()), frames) for k in keys},
                }
            )
    return folder, trace


def test_verified_multiplayer_trace_and_report(trial, pad_game_fixture):
    folder, trace = trial
    assert trace["protocol"] == 6
    trace["frames"][1]["controller"][0]["pads"]["2"].update(evdev_clients=0, delivered=False)
    write_json(folder / "trace.json", trace)
    loaded = load_trace(folder)
    assert digest(loaded) == digest(trace)
    assert "delivery unconfirmed for P2" in screens(folder, loaded, [0, 1])[1][0]
    summary = controller_summary(loaded)
    assert summary["undelivered"] == {"1": 0, "2": 1}
    assert summary["verified_intervals"] == 5 and summary["verified_states"] == 10
    assert pad_readout(loaded["frames"][1], 2)["buttons"] == "A"
    render(folder)
    page = (folder / "report.html").read_text()
    assert 'id="pad2"' in page and "P2 · guest" in page
    assert "Active inputs without confirmed delivery · 1" in page
    assert responses(loaded, {"start": {"result": "seen", "frame": 0}})["start"]["frame"] == 1
    assert vary(trace, 1, 12)["frames"][1]["input"] == "p2=a:12:10"
    cases = alternatives(trace, pad_game_fixture, 1, ["all=b:30", "p2=x:30"])
    assert cases[0][1]["frames"][1]["input"] == "p1=b,p2=b:30"
    with pytest.raises(ValueError, match="distinct"):
        alternatives(trace, pad_game_fixture, 1, ["all=b:30", "p1=b,p2=b:30"])
    base = folder / "rules"
    (base / "gamepad").mkdir(parents=True)
    write_json(base / "gamepad/padgame.rules.json", {"control": ["a"]})
    result = {"checks": {"control": {"result": "seen", "frame": 1}}, "conflicts": []}
    guard_inputs(loaded, result, base)
    assert not result["conflicts"]


def test_condition_accounts_for_ordered_profiles(trial):
    _, trace = trial
    other = deepcopy(trace)
    other["controller"]["players"][1].update(id="playtest2", kind="profile")
    with pytest.raises(ValueError, match="requested roster"):
        check_device(other)
    other["controller"]["requested_players"] = ["p1", "p2"]
    check_device(other)
    assert condition(trace) != condition(other)
    other["game"]["multi_profile"] = False
    other["controller"].update(
        requested_players=["local", "local"],
        players=[{"slot": i, "pad": i + 1, "kind": "local"} for i in range(2)],
        seeded_profiles={},
    )
    check_device(other)


def test_trace_requires_consistent_pad_and_player_metadata(trial):
    _, trace = trial
    for change in [
        lambda t: t["source"]["controller"].pop("pad_host.py"),
        lambda t: t["controller"].update(pads=[1, 3]),
        lambda t: t["controller"]["players"][1].update(id="playtest", kind="profile"),
        lambda t: t["controller"]["players"][1].update(device="/dev/input/event0"),
        lambda t: t["controller"]["seeded_profiles"].pop("playtest"),
        lambda t: t["controller"]["pads_live"].pop("2"),
        lambda t: t["controller"]["stalled_drops"].update({"2": -1}),
        lambda t: t["controller"]["axis_check"]["2"].pop(),
        lambda t: t["controller"]["axis_check"]["2"][0].update(received_axes=[0] * 6),
    ]:
        changed = deepcopy(trace)
        change(changed)
        with pytest.raises(ValueError, match="controller"):
            check_device(changed)


def test_every_segment_needs_all_pads_and_delivery_evidence(trial):
    _, trace = trial
    for change in [
        lambda r: r.update(input="all=a:20:10"),
        lambda r: r.update(input="p3=a:20:10"),
        lambda r: r["controller"].pop(),
        lambda r: r["controller"][0].update(duration_ms=float("nan")),
        lambda r: r["controller"][0].update(frames=21),
        lambda r: r["controller"][0]["pads"].pop("1"),
        lambda r: r["controller"][0]["pads"].update({"3": _state((), 20)}),
        lambda r: r["controller"][0]["pads"]["1"].update(received_buttons=["x"]),
        lambda r: r["controller"][0]["pads"]["2"].update(delivered=False),
        lambda r: r["controller"][0]["pads"]["2"].update(evdev_clients=0),
        lambda r: r["controller"][0]["pads"]["2"].update(unread_bytes=1),
        lambda r: r["controller"][1]["pads"]["2"].update(received_buttons=["a"]),
    ]:
        changed = deepcopy(trace["frames"][1])
        change(changed)
        with pytest.raises(ValueError, match="readback"):
            check_controller(trace, changed)


@pytest.mark.runtime
def test_multiplayer_report_shows_each_pad(trial):
    from playwright.sync_api import sync_playwright

    folder, trace = trial
    trace["frames"][1]["controller"][0]["pads"]["2"].update(unread_bytes=24, delivered=False)
    write_json(folder / "trace.json", trace)
    render(folder)
    with sync_playwright() as pw:
        if not Path(os.getenv("CHROMIUM") or pw.chromium.executable_path).exists():
            pytest.skip("Install Chromium")
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), headless=True)
        page = browser.new_page(offline=True, viewport={"width": 360, "height": 740})
        for report in ("report.html", "blind.html"):
            page.goto((folder / report).as_uri() + "#frame-1")
            assert page.locator("#pad strong").text_content() == "P1 received · Neutral"
            assert page.locator("#pad2 strong").text_content() == "P2 delivery unconfirmed · A"
            page.locator("#next").click()
            for pad, x in (("#pad", "-100%"), ("#pad2", "100%")):
                axis = page.locator(pad + " .axis").first
                assert axis.get_attribute("aria-label") == f"LS · X {x} · Y 0%"
                assert page.locator(pad).evaluate("e => e.scrollWidth <= e.clientWidth")
        browser.close()
