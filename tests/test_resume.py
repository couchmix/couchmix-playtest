"""Planning and resuming a long playtest without touching a real save."""

from pathlib import Path

import pytest

from playtester import live, resume, state
from playtester.campaign import init_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, monkeypatch):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)

    def start(target, directory, *, slug, build_dir, save_from):
        assert slug == game.slug
        assert directory.is_dir()
        return {
            "ok": True,
            "session": str(directory),
            "target": target,
            "build_dir": build_dir,
            "save_from": save_from,
        }

    monkeypatch.setattr(live, "start_session", start)
    return folder


def record(camp, name, *, saved=True, parent=None, slug="fake", **fields):
    folder = camp / "sessions" / name
    (folder / "save-snapshot/save").mkdir(parents=True)
    if saved:
        (folder / "save-snapshot/save/progress").write_text("Level 2")
    trace = {
        "mode": "live",
        "state": "complete",
        "created": f"2026-01-01T00:00:{len(state.sessions(camp)):02}+00:00",
        "game": {"slug": slug},
        **fields,
    }
    if parent:
        trace["save_from"] = str(camp / "sessions" / parent)
    write_json(folder / "trace.json", trace)
    return folder


def test_resume_uses_original_game_and_never_overwrites_a_session(camp, game):
    (camp / "sessions/session-01").mkdir()
    first = resume.resume(camp)
    assert first["resume"]["action"] == "fresh" and first["save_from"] is None
    assert first["target"] == str(game.repo) and first["build_dir"] == game.app_root
    assert Path(first["session"]).name == "session-02"
    campaign = state.load(camp, "campaign", {})
    campaign["game"]["archive"] = "/builds/fake.tar.gz"
    state.save(camp, "campaign", campaign)
    again = resume.resume(camp, fresh=True)
    assert again["target"] == "/builds/fake.tar.gz" and again["build_dir"] is None
    assert Path(again["session"]).name == "session-03"


def test_attach_even_if_a_newer_detour_has_a_save(camp, monkeypatch):
    active = record(camp, "active", state="running", saved=False)
    (active / "live.json").write_text("{}")
    record(camp, "detour")
    monkeypatch.setattr(
        live, "status_session", lambda d: {"session": str(d), "running": True, "game": "fake"}
    )
    result = resume.resume(camp)
    assert result["resume"]["action"] == "attach" and result["session"] == str(active)
    with pytest.raises(ValueError, match="live stop"):
        resume.resume(camp, fresh=True)
    with pytest.raises(ValueError, match="live stop"):
        resume.resume(camp, save_from="detour")
    assert not (camp / "sessions/session-01").exists()


def test_attach_by_cap_at_same_resolution(camp, monkeypatch):
    for name, cap in (("full", None), ("capped", 720)):
        folder = record(
            camp, name, state="running", runtime={"resolution": [1920, 1080], "cap_height": cap}
        )
        (folder / "live.json").write_text("{}")
    monkeypatch.setattr(
        live, "status_session", lambda d: {"session": str(d), "running": True, "game": "fake"}
    )
    assert resume.resume(camp, performance_mode=True)["resume"]["session"] == "capped"
    with pytest.raises(ValueError, match="render cap"):
        resume.resume(camp, cap_height=480)


def test_latest_usable_save_skips_experiments_and_invalid_snapshots(camp):
    record(camp, "old")
    shared = record(camp, "latest", saved=False, state="interrupted")
    (shared / "save-snapshot/shared").mkdir()
    (shared / "save-snapshot/shared/stage").write_text("2")
    record(camp, "other", slug="other-game")
    record(camp, "experiment", mode="sweep")
    record(camp, "missing", saved=False)
    record(camp, "stale-daemon", state="running")
    branch = record(camp, "branch", branched_from={"session": str(shared)})
    assert resume.resume(camp)["save_from"] == shared
    assert resume.resume(camp, save_from="sessions/branch")["save_from"] == branch
    for name in ("other", "experiment", "missing", "stale-daemon", "../elsewhere"):
        with pytest.raises(ValueError):
            resume.resume(camp, save_from=name)


def test_pin_follows_a_save_across_sessions_but_skips_restarts_and_branches(camp):
    record(camp, "main")
    record(camp, "second", parent="main")
    third = record(camp, "third", parent="second")
    record(camp, "replay", parent="main", branched_from={"session": str(third)})
    record(camp, "branch-child", parent="replay")
    other = record(camp, "alternate")
    result = resume.checkpoint(camp, "sessions/main", "Before boss")
    assert result["checkpoint"] == {"session": "main", "note": "Before boss"}
    assert resume.resume(camp, save_from="alternate")["save_from"] == other
    assert resume.resume(camp)["save_from"] == third
    state.save(camp, "notebook", {"checkpoint": {"session": "missing"}})
    with pytest.raises(ValueError, match="checkpoint missing"):
        resume.resume(camp)


def test_invalid_checkpoint_leaves_previous_choice_intact(camp):
    first = record(camp, "original")
    resume.checkpoint(camp, "original", "Keep our progress")
    record(camp, "empty", saved=False)
    record(camp, "other", slug="other-game")
    record(camp, "replay", mode="replay")
    record(camp, "ongoing", state="running")
    for name in ("empty", "other", "replay", "ongoing", str(first), "../outside"):
        with pytest.raises(ValueError):
            resume.checkpoint(camp, name, "Invalid choice")
    with pytest.raises(ValueError, match="pick up"):
        resume.checkpoint(camp, "original", "   ")
    notebook = state.load(camp, "notebook", {})
    assert notebook["checkpoint"] == {"session": "original", "note": "Keep our progress"}
    assert "notes" in notebook


def test_no_silent_reset_when_previous_play_left_no_save(camp):
    record(camp, "empty", saved=False)
    assert resume.plan(camp, state.sessions(camp), [])["action"] == "choose"
    with pytest.raises(ValueError, match="--fresh"):
        resume.resume(camp)
    assert resume.resume(camp, fresh=True)["save_from"] is None


def test_external_snapshot_links_are_not_copied(camp, tmp_path):
    source = record(camp, "linked")
    (source / "save-snapshot/save/link").symlink_to(tmp_path / "external")
    with pytest.raises(ValueError, match="No usable"):
        resume.resume(camp, save_from="linked")


def test_resume_only_clears_an_early_stop_after_success(camp):
    from playtester import briefing

    record(camp, "old", saved=False, frames=[])
    briefing.end_early(camp, reason="The game stopped saving")
    with pytest.raises(ValueError, match="--fresh"):
        resume.resume(camp)
    assert state.load(camp, "campaign", {})["phase"] == "stopped-early"
    resume.resume(camp, fresh=True)
    campaign = state.load(camp, "campaign", {})
    assert campaign["phase"] == "cold-start" and "stopped" not in campaign
