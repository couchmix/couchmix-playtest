"""Capture only after save flush, then fork without disturbing the ordinary save line."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from playtester import live, resume, snapshots, state
from playtester.campaign import init_campaign, update_notebook
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    directory = tmp_path / "camp"
    init_campaign(game.repo, directory)
    run = trial_factory("camp/sessions/run", source="live", with_review=False)
    seed = run / "save-snapshot"
    (seed / "save").mkdir(parents=True)
    (seed / "save/world").write_text("3")
    (seed / "shared/flags").mkdir(parents=True)
    (seed / "shared/flags/unlocked").write_text("blue")
    return directory


def amend(session, **kwargs):
    trace = state.load(session, "trace", {})
    trace.update(kwargs)
    write_json(session / "trace.json", trace)


def test_stopped_legacy_export_is_copied_once_with_reference_and_parent(camp):
    run = camp / "sessions/run"
    assert snapshots.list_snapshots(camp) == []
    first = snapshots.capture(camp, "harbor", "sessions/run", "The ferry is ready")
    seed = snapshots.resolve(camp, "harbor")
    assert Path(first["screen"]) == camp / first["snapshot"]["screen"]
    assert Path(first["screen"]).read_bytes() == (run / "screens/008.jpg").read_bytes()
    assert first["snapshot"]["frame"] == 8 and first["snapshot"]["session"] == "run"
    assert first["snapshot"]["parent"] is None
    (run / "save-snapshot/save/world").write_text("4")
    (run / "save-snapshot/shared/flags/unlocked").write_text("red")
    assert (seed / "save/world").read_text() == "3"
    assert (seed / "shared/flags/unlocked").read_text() == "blue"
    with pytest.raises(ValueError, match="already exists"):
        snapshots.capture(camp, "harbor", "run", "Replace it")
    amend(run, snapshot="harbor", save_from=str(seed))
    second = snapshots.capture(camp, "island", "run", "Reached land")
    assert second["snapshot"]["parent"] == "harbor"
    assert snapshots.list_snapshots(camp) == [first["snapshot"], second["snapshot"]]
    (seed / "save/world").write_text("tampered")
    with pytest.raises(ValueError, match="changed"):
        snapshots.branch(camp, "harbor")
    assert snapshots.resolve(camp, "island").is_dir()


def test_running_save_waits_for_shutdown_and_uses_the_last_frame(camp, monkeypatch):
    run = camp / "sessions/run"
    (run / "save-snapshot/save/world").unlink()
    amend(run, state="running")
    monkeypatch.setattr(
        live,
        "status_session",
        lambda p: {
            "session": str(p),
            "game": "fake",
            "running": True,
        },
    )

    def stop(folder):
        assert folder == run and not snapshots.list_snapshots(camp)
        (run / "save-snapshot/shared/flags/unlocked").write_text("flushed")
        frames = state.read_trace(camp, "run")["frames"][:-1]
        amend(run, state="complete", save_export={"clean": True}, frames=frames)

    monkeypatch.setattr(live, "stop_session", stop)
    result = snapshots.capture(camp, "bridge", "run", "Reached bridge")
    assert result["snapshot"]["frame"] == 7
    assert (snapshots.resolve(camp, "bridge") / "shared/flags/unlocked").read_text() == "flushed"


@pytest.mark.parametrize("name", ["", ".", "..", "/tmp/hub", "../hub", "base/child", "a" * 81])
def test_invalid_name_cannot_stop_the_player(camp, name):
    amend(camp / "sessions/run", state="running")
    with pytest.raises(ValueError, match="letters"):
        snapshots.capture(camp, name, "run", "Choose a ship")
    assert not snapshots.list_snapshots(camp)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "sweep"},
        {"game": {"slug": "other"}},
        {"state": "interrupted"},
        {"save_export": {"clean": False}},
        {"frames": []},
        {"frames": [{"id": 8, "file": "../run/screens/008.jpg"}]},
    ],
)
def test_incomplete_or_unrelated_exports_are_rejected(camp, kwargs):
    amend(camp / "sessions/run", **kwargs)
    with pytest.raises(ValueError):
        snapshots.capture(camp, "harbor", "run", "Choose a ship")
    assert snapshots.list_snapshots(camp) == []


def test_capture_rejects_links_and_empty_saves_without_publication(camp, tmp_path):
    seed = camp / "sessions/run/save-snapshot"
    (seed / "save/world").unlink()
    (seed / "shared/flags/unlocked").unlink()
    with pytest.raises(ValueError, match="No saved data"):
        snapshots.capture(camp, "hub", "run", "Game loaded")
    (seed / "save/link").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="link"):
        snapshots.capture(camp, "hub", "run", "Game loaded")
    assert list((camp / "snapshots").iterdir()) == []
    (camp / "snapshots/hub").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="link"):
        snapshots.resolve(camp, "hub")


def test_failed_copy_is_never_published(camp, monkeypatch):
    def copy(*args, **kwargs):
        assert snapshots.list_snapshots(camp) == []
        raise OSError("No space")

    monkeypatch.setattr(snapshots.shutil, "copytree", copy)
    with pytest.raises(OSError, match="No space"):
        snapshots.capture(camp, "hub", "run", "Game loaded")
    assert list((camp / "snapshots").iterdir()) == []


def test_concurrent_captures_cannot_overwrite(camp):
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(snapshots.capture, camp, "hub", "run", note) for note in ("first", "second")
        ]
    assert sum(job.exception() is None for job in jobs) == 1
    assert any("already exists" in str(job.exception()) for job in jobs)
    assert len(snapshots.list_snapshots(camp)) == 1


def test_parallel_branches_can_be_addressed_without_stealing_main_progress(camp, monkeypatch):
    snapshots.capture(camp, "harbor", "run", "Choose a ship")
    seed = snapshots.resolve(camp, "harbor")
    booting = Barrier(2, timeout=5)

    def start(target, folder, *, save_from, **kwargs):
        assert save_from == seed
        booting.wait()
        update_notebook(camp, note=f"Starting {folder.name}")
        amend(
            folder,
            mode="live",
            game={"slug": "fake"},
            state="running",
            snapshot="harbor",
            save_from=str(save_from),
            created="2027-01-01",
        )
        return {"session": str(folder), "screen": str(folder / "screens/000.jpg")}

    monkeypatch.setattr(live, "start_session", start)
    result = snapshots.branch(camp, "harbor", count=2)
    assert result["screen"] == result["branches"][0]["screen"]
    assert len(state.load(camp, "notebook", {})["notes"]) == 2
    folders = [Path(b["session"]) for b in result["branches"]]
    names = [folder.name for folder in folders]
    assert len(set(names)) == 2
    sessions = state.sessions(camp)
    choice = resume.plan(camp, sessions, names)
    assert choice["action"] == "choose" and set(choice["running"]) == set(names)
    assert resume.plan(camp, sessions, ["run", *names])["session"] == "run"
    for folder in folders:
        amend(folder, state="complete")
        (folder / "save-snapshot/save").mkdir(parents=True)
        (folder / "save-snapshot/save/world").write_text("4")
    sessions = state.sessions(camp)
    assert resume.plan(camp, sessions, [])["session"] == "run"
    resume.checkpoint(camp, names[1], "Follow the second route")
    assert resume.plan(camp, sessions, [])["session"] == names[1]


def test_failed_launch_stops_siblings(camp, monkeypatch):
    snapshots.capture(camp, "harbor", "run", "Choose a ship")
    stopped = []

    def start(target, folder, **kwargs):
        if folder.name.endswith("01"):
            raise RuntimeError("Failed to boot")
        write_json(folder / "trace.json", {"state": "complete", "frames": [{"id": 0}]})
        return {"session": str(folder), "screen": "ready.jpg"}

    monkeypatch.setattr(live, "start_session", start)
    monkeypatch.setattr(live, "stop_session", stopped.append)
    for count in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="positive integer"):
            snapshots.branch(camp, "harbor", count=count)
    with pytest.raises(RuntimeError, match="Failed to boot"):
        snapshots.branch(camp, "harbor", count=2)
    assert stopped == [camp / "sessions/session-02"]
    assert not list((camp / "sessions").glob("session-*"))
    assert len(list((camp / "failed-branches").glob("*/session-02/trace.json"))) == 1
    assert (snapshots.resolve(camp, "harbor") / "save/world").read_text() == "3"


def test_linked_session_and_edited_reference_are_rejected(camp):
    run = camp / "sessions/run"
    (camp / "sessions/other").symlink_to(run)
    with pytest.raises(ValueError, match="link"):
        snapshots.capture(camp, "harbor", "other", "Check bridge")
    frames = state.read_trace(camp, "run")["frames"]
    frames[-1]["sha256"] = "1234"
    amend(run, frames=frames)
    with pytest.raises(ValueError, match="screenshot"):
        snapshots.capture(camp, "harbor", "run", "Check bridge")
    assert not snapshots.list_snapshots(camp)


def test_changes_to_snapshot_lineage_cannot_be_used_for_a_branch(camp):
    snapshots.capture(camp, "bridge", "run", "Two paths")
    folder = snapshots.resolve(camp, "bridge")
    meta = state.load(folder, "snapshot", {})
    write_json(folder / "snapshot.json", {**meta, "frame": 20})
    with pytest.raises(ValueError, match="changed"):
        snapshots.resolve(camp, "bridge")
    write_json(folder / "snapshot.json", ["invalid"])
    assert not snapshots.list_snapshots(camp)
    with pytest.raises(ValueError, match="Invalid snapshot"):
        snapshots.resolve(camp, "bridge")
