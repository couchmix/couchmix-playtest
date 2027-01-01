"""A session has one immutable roster, independent of the saves it starts from."""

import json
import shutil
from pathlib import Path

import pytest

from playtester import live, mcp_server, resume, roster, runtime, snapshots, state
from playtester.campaign import init_campaign
from playtester.proxy import CONSOLE
from playtester.review import load_trace
from playtester.session import write_json


@pytest.mark.parametrize(
    "selector", [True, False, 0, 5, "", "p0", "p1,", "p3,p3", "profile", "local", ["p1"]]
)
def test_invalid_selector(selector, pad_game_fixture):
    with pytest.raises(ValueError):
        roster.parse(selector, pad_game_fixture)


def test_selector_and_profiles(pad_game_fixture):
    game = pad_game_fixture
    assert roster.parse(3, game) == ("p1", "p2", "p3")
    assert roster.parse("P4, guest,guest", game.serializable()) == ("p4", "guest", "guest")
    local = {"players": 2}
    assert roster.parse("2", local) == ("local", "local")
    for value in ("guest", "p1", "3"):
        with pytest.raises(ValueError):
            roster.parse(value, local)


def test_single_primary_and_preserved_household(tmp_path, pad_game_fixture):
    _, _, session_type, _, _ = runtime._import_console()
    game = pad_game_fixture
    seed = None
    for i, selector in enumerate(("guest,p2", 1, "guest,guest", "p2,p1")):
        work = tmp_path / str(i)
        work.mkdir()
        out = tmp_path / f"export-{i}"
        instance = runtime.CouchmixRuntime(
            game,
            tmp_path,
            work,
            None,
            players=roster.parse(selector, game),
            save_seed=seed,
            save_export=out,
        )
        primary, opts = instance._prepare_saves(session_type)
        paths = opts["player_saves"]
        assert primary == [paths["playtest2"], paths["playtest"], None, paths["playtest2"]][i]
        assert set(paths) == set(roster.PROFILES)
        assert paths["playtest"] == str(work / "save")
        assert not (work / "profiles/playtest").exists()
        assert roster.signature({"controller": opts["session"]}) == roster.parse(selector, game)
        for pid, folder in paths.items():
            assert instance.seeded_profiles[pid] == (i > 0)
            save = Path(folder) / "level"
            if not i:
                save.write_text(pid)
            assert save.read_text() == pid
        if not i:
            (work / "shared" / "progress").write_text("shared")
        assert (work / "shared" / "progress").read_text() == "shared"
        instance._export_saves()
        seed = out


@pytest.mark.parametrize("linked", ["profiles", "profiles/playtest2", "profiles/playtest2/inside"])
def test_profile_links_fail_closed(tmp_path, linked):
    (tmp_path / "save").mkdir()
    link = tmp_path / linked
    link.parent.mkdir(exist_ok=True, parents=True)
    link.symlink_to(tmp_path / "save")
    with pytest.raises(ValueError):
        runtime.validate_save_tree(tmp_path)


def record(camp, game, name, players):
    folder = camp / "sessions" / name
    (folder / "save-snapshot/save").mkdir(parents=True)
    only = folder / "save-snapshot/profiles/playtest2/kv"
    only.mkdir(parents=True)
    (only / "progress").write_text("Level 5")
    (folder / "last.jpg").write_bytes(b"reference")
    trace = {
        "mode": "live",
        "game": game.serializable(),
        "state": "complete",
        "created": f"2026-12-31T00:00:{len(state.sessions(camp)):02}+00:00",
        "controller": {
            "players": [
                {
                    "slot": i,
                    "kind": "profile" if p != "guest" else "guest",
                    "id": roster.profile_id(p),
                }
                for i, p in enumerate(roster.parse(players, game))
            ]
        },
        "frames": [{"file": "last.jpg", "id": 0, "ticks": 0}],
    }
    write_json(folder / "trace.json", trace)
    return folder


def test_resume_keeps_detours_separate_and_snapshot_covers_secondary(tmp_path, pad_game_fixture):
    game = pad_game_fixture
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)
    record(camp, game, "solo", 1)
    record(camp, game, "coop", 2)
    guest = record(camp, game, "guest", "guest,p2")
    sessions = state.sessions(camp)
    assert resume.plan(camp, sessions, [])["session"] == "solo"
    assert resume.plan(camp, sessions, [], players=2)["session"] == "coop"
    assert resume.plan(camp, sessions, [], save_from="guest")["session"] == "guest"
    assert resume.plan(camp, sessions, ["guest"])["action"] == "choose"
    with pytest.raises(ValueError, match="Different players"):
        resume.plan(camp, sessions, ["guest"], players=2)
    assert resume.plan(camp, sessions, ["guest", "solo"])["session"] == "solo"
    resume.checkpoint(camp, "guest", "Save the guest detour")
    assert resume.plan(camp, sessions, [])["session"] == "guest"
    snapshots.capture(camp, "gate", "guest", "Level 5")
    restored = snapshots.resolve(camp, "gate")
    assert snapshots.list_snapshots(camp)[0]["players"] == ["guest", "p2"]
    (restored / "profiles/playtest2/kv/progress").write_text("tampered")
    with pytest.raises(ValueError, match="changed"):
        snapshots.resolve(camp, "gate")
    with pytest.raises(ValueError, match="same players"):
        live.start_session(game.repo, camp / "other", players="p2,guest", replay_from=guest)


def test_mcp_and_targeted_resume_forward_rosters(tmp_path, pad_game_fixture, monkeypatch):
    game = pad_game_fixture
    camp = tmp_path / "camp"
    call = mcp_server.dispatch_tool
    args = {"target": str(game.repo), "directory": str(camp), "players": "guest,p4"}
    call("campaign_init", {**args, "rooms": ["7"]})
    monkeypatch.setattr(live, "start_session", lambda *_, **kw: kw)
    assert call("campaign_command", {"args": ["resume", str(camp)]})["players"] == "guest,p4"
    assert (
        call("campaign_command", {"args": ["resume", str(camp), "--players", "2"]})["players"]
        == "2"
    )
    monkeypatch.setattr(mcp_server, "start_session", lambda *_, **kw: kw)
    monkeypatch.setattr(mcp_server, "probe_session", lambda *_, **kw: kw)
    assert call("live_start", args)["players"] == "guest,p4"
    assert call("live_probe", {"session": str(camp), "pad": 3})["pad"] == 3
    monkeypatch.setattr(snapshots, "branch", lambda *_, **kw: kw)
    assert (
        call("campaign_branch", {"campaign": str(camp), "name": "gate", "players": 4})["players"]
        == 4
    )


@pytest.mark.runtime
def test_web_multiple_pads_probes_and_replay(tmp_path, pad_game_fixture):
    if (
        not all(shutil.which(c) for c in ("labwc", "grim", "wlr-randr", "wlrctl", "bwrap", "cc"))
        or not (CONSOLE / "input/couchmix_input.py").is_file()
        or not any(runtime.WEB_RUNTIME_CACHE.glob("web-runtime-*"))
    ):
        pytest.skip("Couchmix runtime required")
    repo = pad_game_fixture.repo
    (repo / "web-build").mkdir()
    (
        repo / "web-build/index.html"
    ).write_text("""<!doctype html><body style="background:#173"><script>
function poll(){
  const p = navigator.getGamepads()
  if (p[0]?.buttons[0].pressed && p[1]?.buttons[0].pressed) console.error('both held')
  else requestAnimationFrame(poll)
}
poll()
</script>""")
    first = tmp_path / "first"
    result = live.start_session(
        repo, first, build_dir=repo / "web-build", boot=30, players="guest,p4"
    )
    try:
        assert result["pads_live"] == {"1": True, "2": True}
        with pytest.raises(RuntimeError, match="not active"):
            live.act_session(first, ["a:10", "p3=x:5"])
        assert live.status_session(first)["frame_id"] == 0
        live.act_session(first, ["x:6:10"])
        probe = live.probe_session(first, pad=2, controls=["b"], rest=0)
        assert probe["stats"]["controls_tried_by_pad"] == {"1": ["x"], "2": ["b"]}
        live.act_session(first, ["all=a:18:12"])
    finally:
        live.stop_session(first)
    trace = load_trace(first)
    assert trace["frames"][2]["input"] == "p2=b:6"
    assert trace["frames"][3]["input"] == "p1=a,p2=a:18:12"
    assert "both held" in json.dumps(trace["runtime_errors"])
    replay = tmp_path / "replay"
    result = live.start_session(repo, replay, build_dir=repo / "web-build", replay_from=first)
    try:
        assert result["players"] == ["guest", "p4"]
    finally:
        live.stop_session(replay)
    assert roster.signature(load_trace(replay)) == ("guest", "p4")
