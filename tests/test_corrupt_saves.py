"""Damaged saves are isolated experiments and keep the same initial bytes on replay."""

from pathlib import Path

import pytest

from playtester import attempts, live, resume, snapshots, state
from playtester.campaign import init_campaign
from playtester.game import load_game
from playtester.session import write_json


def put(root, name, value=b"012345678"):
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(value)


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def camp(game, tmp_path, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    trial_factory("camp/sessions/main", source="live", with_review=False)
    return folder


def fake_start(target, folder, *, save_from, **options):
    seed, info = live.resolve_seed(load_game(target), save_from)
    assert seed == save_from
    return {"session": str(folder), "screen": str(folder / "screens/000.jpg"), **info}


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("truncate", b"0123"), ("garbage", b"\xff\xfeCORRUPT\x00"), ("empty", b"")],
)
def test_corrupt_web_branch_is_replayable_but_isolated(camp, game, monkeypatch, mode, expected):
    seed = camp / "sessions/main/save-snapshot"
    targets = ["save/kv/one.json", "shared/kv/flags", "profiles/playtest2/kv/checkpoint"]
    protected = [
        "save/webdata/Default/Preferences",
        "save/other",
        "save/.config/pulse/cookie",
        "shared/webdata/cookies",
        "profiles/playtest2/shader_cache/data",
    ]
    for file in targets + protected:
        put(seed, file)
    snapshots.capture(camp, "start", "main", "Before the fork")
    original = snapshots.resolve(camp, "start")
    before = contents(original)
    monkeypatch.setattr(live, "start_session", fake_start)
    branches = snapshots.branch(camp, "start", count=2, corrupt_save=mode)["branches"]
    assert branches[0]["save_from"] != branches[1]["save_from"]
    for branch in branches:
        damaged = Path(branch["save_from"])
        assert damaged.is_relative_to(Path(branch["session"]))
        assert branch["snapshot"] == "start" and branch["assisted"]
        assert branch["corrupt_save"] == {
            "mode": mode,
            "files": sorted(targets),
            "source_sha256": state.load(original, "snapshot", {})["sha256"],
        }
        for name in targets:
            assert (damaged / name).read_bytes() == expected
        for name in protected:
            assert (damaged / name).read_bytes() == before[name]
        replay_seed, info = live.resolve_seed(load_game(game.repo), replay=branch)
        assert replay_seed == damaged and info["corrupt_save"] == branch["corrupt_save"]
    put(Path(branches[0]["save_from"]), targets[0], b"edited")
    with pytest.raises(ValueError, match="changed"):
        live.resolve_seed(load_game(game.repo), replay=branches[0])
    assert (Path(branches[1]["save_from"]) / targets[0]).read_bytes() == expected
    assert snapshots.resolve(camp, "start") == original and contents(original) == before
    assert snapshots.branch(camp, "start")["branches"][0]["save_from"] == str(original)


def test_capped_snapshot_accepts_uncapped_branch_overrides(camp, monkeypatch):
    source = camp / "sessions/main"
    put(source / "save-snapshot", "save/kv/one.json")
    trace = state.read_trace(camp, "main")
    trace["runtime"] = {"resolution": [1920, 1080], "cap_height": 720}
    write_json(source / "trace.json", trace)
    snapshots.capture(camp, "start", "main", "Try different render settings")
    monkeypatch.setattr(live, "start_session", lambda *a, **kw: {**kw, "screen": "ok"})
    saved = snapshots.branch(camp, "start")["branches"][0]
    assert saved["resolution"] == (1920, 1080) and saved["cap_height"] == 720
    for output in ("540p", "1080p"):
        trial = snapshots.branch(camp, "start", resolution=output)["branches"][0]
        assert trial["resolution"] == output and trial.get("cap_height") is None


def test_native_progress_only_and_short_files(camp, monkeypatch):
    record = state.load(camp, "campaign", {})
    record["game"]["kind"] = "native"
    state.save(camp, "campaign", record)
    seed = camp / "sessions/main/save-snapshot"
    protected = [
        "save/.config/pulse/cookie",
        "save/app/logs/godot.log",
        "save/app/shader_cache/entry",
        "save/app/vulkan/blob",
        "save/.cache/index",
    ]
    for name in protected:
        put(seed, name)
    put(seed, "save/app/progress.cfg", b"AB")
    put(seed, "save/one", b"Z")
    put(seed, "save/blank", b"")
    monkeypatch.setattr(live, "start_session", fake_start)
    snapshots.capture(camp, "native", "main", "After the first save")
    branch = snapshots.branch(camp, "native", corrupt_save="truncate")["branches"][0]
    assert branch["corrupt_save"]["files"] == ["save/app/progress.cfg"]
    assert contents(Path(branch["save_from"]))["save/app/progress.cfg"] == b"A"


def test_no_change_never_launches_an_ordinary_branch(camp, monkeypatch):
    put(camp / "sessions/main/save-snapshot", "save/webdata/system.json")
    snapshots.capture(camp, "start", "main", "Before the fork")
    monkeypatch.setattr(live, "start_session", lambda *a, **kw: pytest.fail("Unexpected launch"))
    with pytest.raises(ValueError, match="No game save"):
        snapshots.branch(camp, "start", corrupt_save="empty")
    with pytest.raises(ValueError, match="corrupt-save"):
        snapshots.branch(camp, "start", corrupt_save="typo")
    assert not list((camp / "sessions").glob("session-*"))


def test_corruption_never_takes_over_or_counts_as_a_fair_try(camp, game, trial_factory):
    put(camp / "sessions/main/save-snapshot", "save/kv/data")
    run = trial_factory("camp/sessions/probe", source="live", with_review=False)
    put(run / "save-snapshot", "save/kv/data", b"")
    trace = state.load(run, "trace", {})
    trace["game"] = state.load(camp, "campaign", {})["game"]
    trace.update(created="2027-01-01", corrupt_save={"mode": "empty"}, assisted=True)
    write_json(run / "trace.json", trace)
    for active in ([], ["probe"], ["probe", "main"]):
        plan = resume.plan(camp, state.sessions(camp), active)
        assert plan["session"] == "main"
    assert resume.plan(camp, state.sessions(camp), [], save_from="probe")["session"] == "probe"
    with pytest.raises(ValueError, match="corrupt-save"):
        resume.checkpoint(camp, "probe", "Resume this run")
    row = attempts.add(camp, "Bridge", "win", "probe", 0, 8, approach="Jump", from_start=True)[
        "attempt"
    ]
    assert row["assisted"] and attempts.assess(camp)[0]["finished"] == 0
    game = load_game(game.repo)
    _, info = live.resolve_seed(game, run)
    assert info["corrupt_save"] == trace["corrupt_save"] and info["assisted"]
    snapshots.capture(camp, "again", "probe", "After the repair")
    _, info = live.resolve_seed(game, snapshots.resolve(camp, "again"))
    assert info["corrupt_save"] == trace["corrupt_save"] and info["assisted"]
