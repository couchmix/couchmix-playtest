"""A deliberately resumed replay branch can become the player's main save."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from playtester import briefing, live, resume, state
from playtester.campaign import init_campaign, update_notebook
from playtester.session import write_json


@pytest.fixture
def campaign(tmp_path, game):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)
    return folder


def _record(folder, world, **fields):
    snapshot = folder / "save-snapshot/save"
    snapshot.mkdir(parents=True)
    (snapshot / "progress").write_text(world)
    write_json(
        folder / "trace.json",
        {
            "mode": "live",
            "state": "complete",
            "created": f"2026-01-01T00:00:{folder.name[-2:]}+00:00",
            "game": {"slug": "fake"},
            **fields,
        },
    )


def test_explicit_save_after_a_replay_becomes_the_latest_progress(campaign, monkeypatch):
    root = campaign / "sessions"
    original, replay = root / "session-01", root / "session-02"
    _record(original, "World 1")
    _record(replay, "World 3", branched_from={"session": str(original), "until": 50})

    def latest():
        return resume.plan(campaign, state.sessions(campaign), [])["session"]

    def start(target, directory, *, save_from, **kwargs):
        _record(directory, "World 4", save_from=str(save_from))
        return {"ok": True, "session": str(directory), "loaded": save_from}

    monkeypatch.setattr(live, "start_session", start)
    assert latest() == "session-01"  # Merely replaying did not switch saves.
    assert resume.resume(campaign, save_from="session-02")["loaded"] == replay
    assert latest() == "session-03"
    assert resume.resume(campaign)["loaded"] == root / "session-03"
    assert latest() == "session-04"

    # Newer replays don't take over. Pinning the replay itself adopts its descendants.
    _record(root / "session-05", "World 2", branched_from={"session": str(original)})
    assert latest() == "session-04"
    resume.checkpoint(campaign, "session-01", "Stay on the original save")
    assert latest() == "session-01"
    resume.checkpoint(campaign, "session-02", "Follow the saved replay")
    assert latest() == "session-04"


def test_during_boot_campaign_updates_can_proceed_and_another_resume_attaches(
    campaign, monkeypatch
):
    booting, finish = Event(), Event()

    def start(target, directory, **kwargs):
        assert not booting.is_set(), "A second game started during boot"
        booting.set()
        assert finish.wait(5)
        _record(directory, "World 1", state="running")
        (directory / "live.json").write_text("{}")
        return {"ok": True, "session": str(directory)}

    def status(folder):
        return {"running": True, "session": str(folder), "game": "fake"}

    monkeypatch.setattr(live, "start_session", start)
    monkeypatch.setattr(live, "status_session", status)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(resume.resume, campaign)
        try:
            assert booting.wait(5)
            second = pool.submit(resume.resume, campaign)
            update = pool.submit(update_notebook, campaign, explored=["World 4"])
            assert update.result(timeout=2)["notebook"]["explored"] == ["World 4"]
        finally:
            finish.set()
        started, attached = first.result(), second.result()
    assert started["session"] == attached["session"]
    assert attached["resume"]["action"] == "attach"


def test_new_stop_during_boot_is_not_cleared(campaign, monkeypatch):
    briefing.end_early(campaign, reason="First pause")

    def start(target, directory, **kwargs):
        briefing.end_early(campaign, reason="Another stop during boot")
        return {"ok": True, "session": str(directory)}

    monkeypatch.setattr(live, "start_session", start)
    resume.resume(campaign)
    current = state.load(campaign, "campaign", {})
    assert current["phase"] == "stopped-early"
    assert current["stopped"]["reason"] == "Another stop during boot"
