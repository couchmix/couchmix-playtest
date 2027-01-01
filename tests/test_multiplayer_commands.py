"""Multiplayer commands and per-pad evidence. No game runtime is needed."""

import hashlib
import os
import shutil
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from playtester import live, roster, session
from playtester.analysis import condition, responses
from playtester.anchors import guard_inputs
from playtester.comparison import QUESTIONS, compare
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


@pytest.mark.parametrize(("players", "limit"), [(1, 1), (2, 2), (3, 3), (4, 4), (8, 4)])
def test_all_pads_respects_manifest_and_local_limit(pad_game_fixture, players, limit):
    game = replace(pad_game_fixture, players=players)
    action = Step.parse("all=a:5")
    assert len(game.validate(action, pad_count=limit).pads) == limit
    for invalid in (0, True, limit + 1):
        with pytest.raises(ValueError, match="active pad"):
            game.validate(action, pad_count=invalid)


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


@pytest.mark.parametrize("recorder", [live, session])
def test_late_pad_opens_survive_interrupted_recording(
    recorder, trial, tmp_path, pad_game_fixture, monkeypatch
):
    folder, source = trial
    dest = tmp_path / "late"
    info = source["controller"]
    proxy = SimpleNamespace(
        pads_opened={"1": False, "2": False},
        pads_live={"1": False, "2": False},
        stalled_drops={"1": 0, "2": 0},
        axis_check=info["axis_check"],
    )
    renderer = SimpleNamespace(
        proxy=proxy,
        players=info["players"],
        seeded_profiles=info["seeded_profiles"],
        idle_ticks=0,
        burst_frames=[],
        film=None,
        readbacks=source["frames"][0]["controller"],
    )
    original = roster.controller(("p1", "guest"))
    roster.refresh(original, renderer)

    def fail(*_):
        recorded = load_trace(dest)["controller"]
        assert recorded["pads_opened"] == {"1": False, "2": True}
        assert recorded["pad_opened"] is True
        proxy.pads_opened["1"] = True
        proxy.stalled_drops["1"] += 1
        raise RuntimeError("Lost the window")

    def step(action, *, boot=False, **kwargs):
        if not boot:
            fail()
        proxy.pads_opened["2"] = proxy.pads_live["2"] = True
        with Image.open(folder / "screens/000.jpg") as screen:
            return screen.copy()

    renderer.step = step
    renderer.start_film = fail
    monkeypatch.setattr(recorder, "launch", lambda *a, **kw: nullcontext(renderer))
    monkeypatch.setattr(recorder, "source_id", lambda game: source["source"])
    with pytest.raises(RuntimeError, match="Lost the window"):
        if recorder is live:
            cfg = tmp_path / "live-config.json"
            write_json(
                cfg,
                {
                    "target": str(pad_game_fixture.repo),
                    "directory": str(dest),
                    "socket": str(tmp_path / "sock"),
                    "players": ["p1", "guest"],
                    "boot": pad_game_fixture.boot,
                },
            )
            monkeypatch.setattr(live.signal, "signal", lambda *args: None)
            live._serve(cfg)
        else:
            session.run(pad_game_fixture, dest, "replay", replay=source)
    interrupted = load_trace(dest)
    assert interrupted["state"] == "interrupted"
    assert interrupted["controller"]["pads_opened"] == {"1": True, "2": True}
    assert interrupted["controller"]["stalled_drops"]["1"] == 1
    assert not any(original["pads_live"].values())
    assert not any(original["pads_opened"].values())
    assert not any(original["stalled_drops"].values())


@pytest.mark.parametrize("change", ["none", "profile", "count"])
def test_comparison_accounts_for_rosters_in_both_orders(trial, tmp_path, change):
    a, trace = trial
    b = tmp_path / "second"
    write_json(a / "trace.json", trace)
    shutil.copytree(a, b)
    ctrl = trace["controller"]
    if change == "profile":
        ctrl["players"][1].update(kind="profile", id="playtest2")
        ctrl["requested_players"][1] = "p2"
    elif change == "count":
        ctrl["players"].append(
            {"slot": 2, "device": "/dev/input/event2", "kind": "guest", "id": None}
        )
        ctrl["requested_players"].append("guest")
        ctrl["pads"].append(3)
        for name in ("pads_opened", "pads_live", "axis_check", "stalled_drops"):
            ctrl[name]["3"] = ctrl[name]["2"]
        for row in trace["frames"]:
            for seg in row["controller"]:
                seg["pads"]["3"] = _state((), seg["frames"])
    write_json(b / "trace.json", trace)
    prompts = []

    def ask(system, *args, **kwargs):
        prompts.append(system)
        return {k: {"choice": "tie", "a": 1, "b": 1, "reason": "Same menu"} for k in QUESTIONS}

    out = tmp_path / "pair"
    doc = compare(a, b, out, SimpleNamespace(model="mock", ask=ask), sample=4)
    size = len(ctrl["pads"])
    assert f"A = 2, B = {size}" in prompts[0] and f"A = {size}, B = 2" in prompts[1]
    assert all("p1=,p2=" in system and "Omitted pads are neutral" in system for system in prompts)
    assert doc["rosters"] == {"A": ["p1", "guest"], "B": ctrl["requested_players"]}
    assert any("rosters differ" in w for w in doc["warnings"]) == (change != "none")
    assert ", ".join(ctrl["requested_players"]) in (out / "comparison.md").read_text()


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


def test_delivery_with_two_readers_preserves_backlog_and_validates_counts(trial):
    _, trace = trial
    row = trace["frames"][1]
    pad = row["controller"][0]["pads"]["2"]
    pad.update(evdev_clients=2, drained_clients=1, unread_bytes=768)
    check_controller(trace, row)
    for bad in (-1, 0, 2, 3, True, 1.0):
        pad["drained_clients"] = bad
        with pytest.raises(ValueError, match="readback"):
            check_controller(trace, row)
    pad.update(drained_clients=0, delivered=False)
    check_controller(trace, row)
    pad.update(unread_bytes=0)
    with pytest.raises(ValueError, match="readback"):
        check_controller(trace, row)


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
