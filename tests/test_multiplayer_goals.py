"""Campaign evidence must distinguish solo play, real multiplayer and a broken join."""

import json
from pathlib import Path

import pytest

from playtester import attempts, briefing, goals, roster, scope, state, verdicts
from playtester.campaign import add_finding, init_campaign, update_finding
from playtester.campaign_report import render_campaign
from playtester.controls import PAD_PROTOCOL, State
from playtester.game import Step
from playtester.session import write_json

NOTE = "Each player joined, separate HUDs fit their corners at 57 FPS."


@pytest.fixture
def camp(tmp_path, pad_game_fixture):
    folder = tmp_path / "camp"
    init_campaign(pad_game_fixture.repo, folder)
    return folder


def record(camp, name, count, moves=None):
    game = state.load(camp, "campaign", {})["game"]
    tokens = roster.parse(count, game)
    pads = list(range(1, len(tokens) + 1))
    players = [
        {"slot": i, "kind": "guest" if p == "guest" else "profile", "id": roster.profile_id(p)}
        for i, p in enumerate(tokens)
    ]
    frames = [{"id": 0, "source": "boot", "ticks": 0, "file": "screens/000.jpg"}]
    if moves is None:
        moves = [f"p{p}={button}:60" for p, button in zip(pads, "abxy", strict=False)]
    for i, spec in enumerate(moves, 1):
        step = Step.parse(spec)
        segments = []
        for commands, duration in step.segments():
            by_pad = commands if isinstance(commands, dict) else {1: commands}
            reads = {}
            for pad in pads:
                buttons = by_pad.get(pad, ())
                controls = State.from_controls(buttons)
                report = controls.check({"buttons": buttons, "axes": [0] * 6}, None, duration)
                report.update(evdev_clients=1, delivered=True, unread_bytes=0, stalled_drops=0)
                reads[str(pad)] = report
            segments.append({"pads": reads, "frames": duration, "duration_ms": 1000})
        frames.append({
            "id": i, "source": "live", "ticks": frames[-1]["ticks"] + step.ticks,
            "file": f"screens/{i:03}.jpg", "input": str(step), "stage_before": "play",
            "controller": segments,
        })
    trace = {
        "game": game, "protocol": PAD_PROTOCOL, "mode": "live", "state": "complete",
        "frames": frames, "runtime": {"frame_summary": {"active_frames": 114, "active_ms": 2000}},
        "controller": {
            "players": players, "pads": pads, "pads_live": {str(p): True for p in pads},
            "stalled_drops": {str(p): 0 for p in pads},
        },
    }
    folder = camp / "sessions" / name
    folder.mkdir()
    write_json(folder / "trace.json", trace)
    return trace


def finding(camp, session, frames=(1,), **extra):
    return add_finding(
        camp, session=session, frames=list(frames), severity="major", title="Second pad ignored",
        summary="The second avatar never appears.", **{"category": "ui", **extra},
    )["finding"]


def review(camp, key, verdict="upheld", relation="fresh-agent"):
    verdicts.submit(
        camp, key, verdict, relation=relation, reviewer="Second reader", reason="Checked join",
        checked="Opened both screenshots", severity="major" if key.startswith("F") else None,
    )


def test_roster_is_validated_before_creating_workspace_and_preserved_on_expand(tmp_path, pad_game_fixture):
    folder = tmp_path / "targeted"
    with pytest.raises(ValueError):
        init_campaign(pad_game_fixture.repo, folder, players="p1,p1")
    assert not folder.exists()
    init_campaign(pad_game_fixture.repo, folder, players="guest,p2", rooms=["7"])
    assert state.load(folder, "campaign", {})["players"] == ["guest", "p2"]
    assert not any(g.get("key") == "multiplayer" for g in state.active_goals(folder))
    scope.expand(folder)
    assert state.load(folder, "campaign", {})["players"] == ["guest", "p2"]
    assert sum(g.get("key") == "multiplayer" for g in state.active_goals(folder)) == 1


def test_attempts_never_pool_rosters_or_use_idle_pads_for_difficulty_and_losses(camp):
    for i, count in enumerate(("guest,p2", 2, 2, 3, 4, 1, 1, 1)):
        moves = [f"{'a' if i % 2 else 'b'}:60", f"wait:{60 * (i + 1)}"]
        record(camp, str(i), count, moves)
        attempt = attempts.add(
            camp, "Tower", "loss" if i < 5 else "win", str(i), 0, 2,
            cause="wall", approach=f"door {i}", variant={"ship": "raft"},
        )["attempt"]
        if i == 0:
            assert attempt["players"] == 2 and attempt["roster"] == ["guest", "p2"]
        if i == 4:
            with pytest.raises(ValueError, match="solo"):
                goals.close(camp, "G03", "reached", at=["0:2"])
            with pytest.raises(ValueError, match="Fair losses recorded: 0"):
                goals.close(camp, "G02", "blocked", reason="Stuck here", challenge="Tower")
            with pytest.raises(ValueError, match="multiplayer difficulty"):
                finding(camp, "0", category="balance", claim="difficulty", challenge="Tower")
    parts = {row["players"]: row for row in attempts.assess(camp, "tower")}
    assert {p: r["finished"] for p, r in parts.items()} == {1: 3, 2: 3, 3: 1, 4: 1}
    assert parts[1]["assessed"] and parts[1]["median_win_seconds"] == 8
    assert not parts[2]["assessed"] and not parts[2]["comparable"]
    with pytest.raises(ValueError, match="multiplayer difficulty"):
        finding(camp, "1", category="balance", claim="difficulty", challenge="Tower")
    finding(camp, "1", category="balance", claim="structure", challenge="Tower")
    finding(camp, "6", category="balance", claim="difficulty", challenge="Tower")
    with pytest.raises(ValueError, match="multiplayer difficulty"):
        update_finding(camp, "F02", session="0")


def test_two_player_game_needs_one_real_unit_and_no_larger_session(tmp_path, pad_game_fixture):
    manifest = pad_game_fixture.repo / "couchmix.json"
    game = json.loads(manifest.read_text())
    game["games"]["padgame"]["players"] = 2
    write_json(manifest, game)
    camp = tmp_path / "duo"
    init_campaign(pad_game_fixture.repo, camp)
    record(camp, "duo", "guest,p2", ["a:60", "p2=b:60", "wait:20"])
    at = ["duo:1", "duo:2", "duo:3"]
    with pytest.raises(ValueError, match="advertises multiplayer"):
        goals.close(camp, "G07", "not-applicable", reason="No partners")
    with pytest.raises(ValueError, match="2P win or score"):
        goals.close(camp, "G07", "reached", at=at, reason=NOTE)
    attempts.add(camp, "Tower", "score", "duo", 0, 3, approach="Bank points", score=25)
    with pytest.raises(ValueError, match="2P win or score"):
        goals.close(camp, "G07", "reached", at=at[:2], reason=NOTE)
    with pytest.raises(ValueError, match="FPS"):
        goals.close(camp, "G07", "reached", at=at)
    row = goals.close(camp, "G07", "reached", at=at, reason=NOTE)["goal"]
    assert row["attempts"] == ["A01"]
    with pytest.raises(ValueError, match="Reopen"):
        attempts.remove(camp, "A01", "Mislabeled")
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    assert "2P roster `guest,p2`" in packet and "frame_summary 57 active FPS" in packet
    assert "P2 · pads_live=True, stalled_drops=0, controls tried: b" in packet


@pytest.mark.parametrize("expanded", [False, True])
def test_eight_player_manifest_uses_four_local_pads_and_discloses_limit(
    tmp_path, pad_game_fixture, expanded
):
    manifest = pad_game_fixture.repo / "couchmix.json"
    game = json.loads(manifest.read_text())
    game["games"]["padgame"]["players"] = 8
    write_json(manifest, game)
    camp = tmp_path / "large"
    init_campaign(pad_game_fixture.repo, camp, rooms=["7"] if expanded else [])
    if expanded:
        scope.expand(camp)
    goal = next(g for g in state.active_goals(camp) if g.get("key") == "multiplayer")
    assert "2P and 4P" in goal["text"]
    assert state.load(camp, "campaign", {})["game"]["players"] == 8
    with pytest.raises(ValueError, match="1–4"):
        record(camp, "too-many", 5)
    record(camp, "duo", 2)
    record(camp, "four", 4)
    attempts.add(camp, "Tower", "win", "duo", 0, 2, approach="Cover the exit")
    at = ["duo:1", "duo:2", "four:1", "four:2", "four:3", "four:4"]
    goals.close(camp, goal["id"], "reached", at=at, reason=NOTE)
    assert "Local testing is limited to 4" in render_campaign(camp)["headline"]
    goals.close(camp, goal["id"], "open")
    finding(camp, "four")
    blocked = goals.close(
        camp, goal["id"], "blocked", finding="F01", reason="Fourth player cannot join"
    )["goal"]
    assert not goals.confirmed_block(camp, blocked)
    review(camp, "F01")
    assert goals.confirmed_block(camp, blocked)


def test_only_cited_isolated_reads_in_one_session_and_inside_the_unit_count(camp):
    record(camp, "duo", 2, ["a:60", "p2=b:60", "p1=a,p2=b:60", "a:60"])
    record(camp, "four", 4)
    record(camp, "other", 4)
    attempts.add(camp, "Tower", "win", "duo", 1, 4, approach="Turn left")
    max_pads = ["four:1", "four:2", "four:3", "four:4"]
    for two in (["duo:1", "duo:2", "duo:4"], ["duo:3", "duo:4"]):
        if "duo:1" in two:
            # P1 before the unit does not help if its actual end is a result screen.
            trace = state.read_trace(camp, "duo")
            trace["frames"][4]["stage_before"] = "result"
            write_json(camp / "sessions/duo/trace.json", trace)
        with pytest.raises(ValueError, match="same 2P attempt"):
            goals.close(camp, "G07", "reached", at=two + max_pads, reason=NOTE)
        trace["frames"][4]["stage_before"] = "play"
        write_json(camp / "sessions/duo/trace.json", trace)
    both = ["duo:2", "duo:4"]
    with pytest.raises(ValueError, match="one 4P session"):
        goals.close(camp, "G07", "reached", at=both + max_pads[:3] + ["other:4"], reason=NOTE)
    goals.close(camp, "G07", "reached", at=both + max_pads, reason=NOTE)


@pytest.mark.parametrize("defect", ["menu", "lobby", "untagged", "branch", "stale", "offline", "unread", "chord"])
def test_reject_nonplay_and_undelivered_max_pad_even_with_live_release(camp, defect):
    record(camp, "two", 2)
    final = "p1=x,p4=y:20:40" if defect == "chord" else "p4=y:20:40"
    trace = record(camp, "four", 4, ["a:60", "p2=b:60", "p3=x:60", final])
    row = trace["frames"][4]
    if defect in ("menu", "lobby", "untagged"):
        row["stage_before"] = None if defect == "untagged" else defect
    elif defect == "branch":
        row["source"] = "branch"
    elif defect == "stale":
        row["sample"] = {"step": 3}
    elif defect == "offline":
        trace["controller"]["pads_live"]["4"] = False
    elif defect == "unread":
        row["controller"][0]["pads"]["4"].update(unread_bytes=24, delivered=False)
    write_json(camp / "sessions/four/trace.json", trace)
    attempts.add(camp, "Tower", "win", "two", 0, 2, approach="Turn left")
    at = ["two:1", "two:2", "four:1", "four:2", "four:3", "four:4"]
    with pytest.raises(ValueError, match="4P session|replayed|earlier image"):
        goals.close(camp, "G07", "reached", at=at, reason=NOTE)


def test_block_needs_a_current_independent_finding_and_never_disappears_from_report(camp):
    record(camp, "alone", 1)
    record(camp, "two", 2)
    finding(camp, "alone")
    finding(camp, "two")
    block = {"reason": "Joining never completes"}
    with pytest.raises(ValueError, match="--finding"):
        goals.close(camp, "G07", "blocked", **block)
    with pytest.raises(ValueError, match="2P"):
        goals.close(camp, "G07", "blocked", finding="F01", **block)
    with pytest.raises(ValueError, match="only"):
        goals.close(camp, "G02", "blocked", finding="F02", **block)
    goal = goals.close(camp, "G07", "blocked", finding="f02", **block)["goal"]
    assert goal["finding"] == "F02" and goal["evidence"] == ["two:1"]
    review(camp, "G07")
    review(camp, "F02", relation="self")
    assert any("G07 is blocked" in line for line in goals.missing(camp))
    review(camp, "F02")
    assert not any("G07" in line for line in briefing.gate(camp)["missing"])
    report = render_campaign(camp)
    assert report["coverage"]["gaps"] and "Multiplayer blocked (F02)" in report["headline"]
    for path in ("summary.md", "index.html"):
        text = (camp / path).read_text()
        assert "Multiplayer blocked (F02)" in text and "Joining never completes" in text
    update_finding(camp, "F02", summary="Actually the game locks up")
    assert not goals.confirmed_block(camp, goal)
    review(camp, "F02")
    assert not goals.confirmed_block(camp, goal)
    linked = goals.close(camp, "G07", "blocked", finding="F02", **block)["goal"]
    assert goals.confirmed_block(camp, linked)
    assert "G07" in [r["id"] for r in verdicts.waiting(camp)]
    review(camp, "F02", verdict="refuted")
    assert not goals.confirmed_block(camp, linked)
    review(camp, "G07", verdict="refuted")
    assert "finding" not in state.pick(state.active_goals(camp), "G07", "goal")


def test_crash_before_first_live_picture_still_requires_trace_evidence(camp):
    trace = record(camp, "broken", 4, [])
    with pytest.raises(ValueError, match="Cite live"):
        finding(camp, "broken", frames=[], category="crash")
    trace.update(state="interrupted", error="Game exited on startup")
    write_json(camp / "sessions/broken/trace.json", trace)
    entry = finding(camp, "broken", frames=[], category="crash")
    assert "sessions/broken/trace.json" in entry["evidence_files"]
    goal = goals.close(camp, "G07", "blocked", finding="F01", reason="Crash on startup")["goal"]
    assert "Game exited on startup" in Path(verdicts.packet(camp)["packet"]).read_text()
    review(camp, "F01")
    assert goals.confirmed_block(camp, goal)


def test_failure_before_renderer_launch_retains_requested_players(camp, monkeypatch):
    from playtester import live

    folder = camp / "sessions/broken"
    cfg = camp / "cfg.json"
    write_json(cfg, {
        "target": state.load(camp, "campaign", {})["target"],
        "directory": str(folder), "socket": str(camp / "socket"), "players": ["guest", "p2"],
    })

    def failed_launch(*args, **kwargs):
        raise RuntimeError("Quit before boot")

    monkeypatch.setattr(live, "launch", failed_launch)
    monkeypatch.setattr(live.signal, "signal", lambda *args: None)
    with pytest.raises(RuntimeError, match="Quit before boot"):
        live._serve(cfg)
    trace = state.read_trace(camp, "broken")
    assert trace["state"] == "interrupted" and not trace["frames"]
    assert "players" not in trace["controller"]
    entry = finding(camp, "broken", frames=[], category="crash")
    assert entry["interrupted_session"] == "Quit before boot"
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    assert "requested players only" in packet and "guest,p2" in packet
    goal = goals.close(camp, "G07", "blocked", finding="F01", reason="Startup crash")["goal"]
    review(camp, "F01")
    assert goals.confirmed_block(camp, goal)
    trace["error"] = "Different diagnostic"
    write_json(folder / "trace.json", trace)
    assert not goals.confirmed_block(camp, goal)


def test_completed_full_campaign_reopens_on_a_changed_blocker(camp, monkeypatch, first_impression):
    from playtester import craft, moments, story
    from playtester.campaign import update_notebook

    first_impression(camp)
    # Stand in for the other independent checks to exercise the actual completion gate.
    for module in (craft, moments, story):
        monkeypatch.setattr(module, "missing", lambda path: [])
    for kind in ("main", "ending"):
        scope.add(camp, kind, [kind.title()])
    rows = state.active_goals(camp)
    for goal in rows:
        if goal.get("key") != "multiplayer":
            goal["status"] = "reached"
    state.save(camp, "goals", rows)
    for goal in rows:
        if goal["status"] == "reached":
            review(camp, goal["id"])
    record(camp, "duo", 2)
    finding(camp, "duo")
    goals.close(camp, "G07", "blocked", finding="F01", reason="No way to join")
    review(camp, "F01")
    assert not briefing.gate(camp)["done"]
    review(camp, "G07")
    assert briefing.gate(camp)["done"]
    update_notebook(camp, phase="done")
    review(camp, "G07")
    assert state.load(camp, "campaign", {})["phase"] == "done"
    assert "Coverage gap" in render_campaign(camp)["headline"]
    update_finding(camp, "F01", summary="Correction after another attempt")
    assert state.load(camp, "campaign", {})["phase"] != "done"
    assert not briefing.gate(camp)["done"]
