"""Blind evidence must precede its outcome, including across save branches."""

from pathlib import Path

import pytest

from playtester import briefing, craft, goals, impressions, resume, scope, state, story, verdicts
from playtester.campaign import compute_coverage, init_campaign, update_notebook
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    return folder


@pytest.fixture
def run(camp, trial_factory):
    folder = trial_factory("camp/sessions/one", total=16, source="live", with_review=False)
    original = state.read_trace(camp, "one")

    def show(count, *, source=None, stale=False, lifecycle=None, **changes):
        frames = [dict(f) for f in original["frames"][:count]]
        if source:
            frames[-1]["source"] = source
        if lifecycle:
            frames[-1].update(source="lifecycle", lifecycle=lifecycle, input="wait:12")
        if stale:
            frames[-1]["sample"] = {"step": count - 2}
        data = {**original, "frames": frames, "state": "running", **changes}
        write_json(folder / "trace.json", data)

    show(1)
    return show


def predict(camp, at="one:0", **kwargs):
    return impressions.expect(camp, at=at, subject="Arrow", expect=" Opens a map ", **kwargs)[
        "impression"
    ]


def resolve(camp, at="one:1", item="I01"):
    return impressions.observe(camp, item, at=at, saw="A timer started", clarity="surprising")[
        "impression"
    ]


def test_head_and_live_order_are_mandatory_and_history_is_immutable(camp, run):
    assert "expect" in impressions.missing(camp)[0]
    before = predict(camp, at="sessions/one:0")
    assert before["id"] == "I01" and before["expect_at"] == "one:0"
    assert before["expect"] == "Opens a map"
    assert not before["fresh_eyes"] and before["observer"] is None
    with pytest.raises(ValueError, match="strictly after"):
        resolve(camp, at="one:0")
    with pytest.raises(ValueError, match="frames"):
        resolve(camp)
    run(2, source="branch")
    with pytest.raises(ValueError, match="current frame"):
        predict(camp)
    with pytest.raises(ValueError, match="replayed"):
        resolve(camp)
    run(2, stale=True)
    with pytest.raises(ValueError, match="fresh picture"):
        predict(camp, at="one:1")
    with pytest.raises(ValueError, match="earlier image"):
        resolve(camp)
    run(2, state="complete")
    with pytest.raises(ValueError, match="running"):
        predict(camp, at="one:1")
    after = resolve(camp)
    assert after["status"] == "resolved" and after["observed_at"] == "one:1"
    assert all(after[k] == v for k, v in before.items() if k != "status")
    assert impressions.missing(camp) == []
    with pytest.raises(ValueError, match="already resolved"):
        resolve(camp)
    assert impressions.listing(camp)["by_clarity"] == {"surprising": 1}


def test_console_return_can_start_a_prediction_but_needs_a_later_live_result(camp, run):
    run(2, source="lifecycle")
    with pytest.raises(ValueError, match="fresh picture"):
        predict(camp, at="one:1")
    run(2, lifecycle={"op": "suspend"}, stale=True)
    with pytest.raises(ValueError, match="fresh picture"):
        predict(camp, at="one:1")
    run(2, lifecycle={"op": "suspend"})
    assert predict(camp, at="one:1")["expect_at"] == "one:1"
    run(3, lifecycle={"op": "disconnect", "pad": 1})
    with pytest.raises(ValueError, match="live play"):
        resolve(camp, at="one:2")
    run(4)
    assert resolve(camp, at="one:3")["status"] == "resolved"


@pytest.mark.parametrize("source", ["boot", "replay", "branch", "live"])
def test_running_head_accepts_current_live_game_only(camp, run, source):
    run(2, source=source, mode="manual")
    with pytest.raises(ValueError, match="live session"):
        predict(camp, at="one:1")
    run(2, source=source, game={"slug": "unrelated"})
    with pytest.raises(ValueError, match="live session"):
        predict(camp, at="one:1")
    count = 1 if source == "boot" else 2
    run(count, source=source)
    assert predict(camp, at=f"one:{count - 1}")["status"] == "open"


def test_cross_session_order_handles_timestamp_ties_and_access(
    camp, run, trial_factory, monkeypatch
):
    now = "2027-01-01T00:00:01+00:00"
    monkeypatch.setattr(state, "now", lambda: now)

    def add(name, timestamp):
        folder = trial_factory("camp/sessions/" + name, source="live", with_review=False)
        t = state.read_trace(camp, name)
        t["created"] = timestamp
        t["frames"][1]["stage_before"] = "access"
        write_json(folder / "trace.json", t)

    add("existing", now)
    predict(camp)
    add("old", "2026-12-31T23:59:59+00:00")
    add("broken", None)
    for name in ("existing", "old", "broken"):
        with pytest.raises(ValueError, match="started after"):
            resolve(camp, name + ":1")
    add("new", now)
    assert resolve(camp, "sessions/new:1")["observed_at"] == "new:1"


@pytest.mark.parametrize("phase", ["critique", "confirm"])
def test_end_of_blind_play_survives_return_to_play(camp, run, phase):
    predict(camp)
    run(12)
    goals.close(camp, "G01", "reached", at=["one:3"])
    update_notebook(camp, phase=phase)
    stamp = state.load(camp, "campaign", {})["blind_ended"]
    resolve(camp)
    update_notebook(camp, phase="deep-explore")
    with pytest.raises(ValueError, match="Blind play ended"):
        predict(camp, "one:11")
    with pytest.raises(ValueError, match="observer"):
        predict(camp, "one:11", fresh_eyes=" ")
    fresh = predict(camp, "one:11", fresh_eyes="Scout")
    assert fresh["fresh_eyes"] and fresh["observer"] == "Scout"
    assert state.load(camp, "campaign", {})["blind_ended"] == stamp
    brief = briefing.next_step(camp)
    assert brief["impression_count"] == 2
    assert brief["open_impressions"] == [{"id": "I02", "subject": "Arrow", "expect_at": "one:11"}]
    assert any("I02" in m for m in briefing.gate(camp)["missing"])
    with pytest.raises(ValueError, match="I02"):
        scope.audit(camp, at=["one:3"], reason="Read every entry", absent={})


def test_script_stamps_legacy_critique_and_fresh_does_not_replace_original(camp, run):
    campaign = state.load(camp, "campaign", {})
    state.save(camp, "campaign", {**campaign, "phase": "critique"})
    story.extract(camp)
    assert state.load(camp, "campaign", {}).get("blind_ended")
    update_notebook(camp, phase="cold-start")
    with pytest.raises(ValueError, match="Blind play ended"):
        predict(camp)
    predict(camp, fresh_eyes="New player")
    run(2)
    resolve(camp)
    assert "without an original" in impressions.missing(camp)[0]
    assert briefing.end_early(camp, "Original play was not recorded")["ok"]
    assert not briefing.gate(camp)["done"]


def test_opening_an_impression_reopens_audited_full_and_changes_fingerprint(camp, run):
    initial = scope.critique_fingerprint(camp)
    goals = state.active_goals(camp)
    item = next(g for g in goals if g.get("key") == "inventory")
    item.update(status="reached", critique_fingerprint=initial)
    state.save(camp, "goals", goals)
    assert scope.summary(goals, camp)["audited"]
    predict(camp)
    fresh = scope.critique_fingerprint(camp)
    assert fresh != initial
    assert not scope.summary(goals, camp)["audited"]
    assert not scope.summary(state.active_goals(camp))["audited"]
    run(2)
    resolve(camp)
    assert scope.critique_fingerprint(camp) != fresh


def test_legacy_full_is_exempt_but_an_open_prediction_still_needs_resolution(camp, run):
    old = state.load(camp, "campaign", {})
    del old["require_blind_impression"]
    state.save(camp, "campaign", old)
    assert not impressions.missing(camp)
    predict(camp)
    assert len(impressions.missing(camp)) == 1
    run(2)
    resolve(camp)
    assert not impressions.missing(camp)


def test_targeted_expansion_enables_the_blind_goal(tmp_path, game):
    camp = tmp_path / "focused"
    init_campaign(game.repo, camp, rooms=["7"])
    assert not impressions.missing(camp)
    scope.expand(camp)
    assert "expect" in impressions.missing(camp)[0]


def review(folder, item, verdict):
    verdicts.submit(
        folder,
        item,
        verdict,
        reviewer="Second player",
        relation="fresh-agent",
        checked="The map and the overlay",
        reason="Compared the arrow with the route",
    )


@pytest.fixture
def legacy_done(tmp_path, game, trial_factory):
    """A completed Targeted campaign from before the timestamp existed, without a script."""
    folder = tmp_path / "legacy"
    init_campaign(game.repo, folder, focus=["Check the map"])
    trial_factory("legacy/sessions/old", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["old:3"])
    goals.close(folder, "G02", "reached", at=["old:4"], reason="The map opens")
    craft.look(folder, "hud", "The path is highlighted", at=["old:4"])
    scope.audit(folder, at=["old:4"], reason="Checked the route overlay", absent={})
    for item in verdicts.packet(folder)["items"]:
        review(folder, item, "upheld")
    update_notebook(folder, phase="done")
    saved = state.load(folder, "campaign", {})
    saved.pop("blind_ended", None)
    write_json(folder / "campaign.json", saved)
    assert not (folder / "script.json").exists()
    return folder


def test_expansion_after_critique_reports_a_gap_without_faking_an_impression(
    legacy_done, trial_factory
):
    camp = legacy_done
    scope.expand(camp)
    saved = state.load(camp, "campaign", {})
    assert saved["blind_ended"] and not saved.get("require_blind_impression")
    gap = saved["blind_impression_gap"]
    assert gap in compute_coverage(camp)["gaps"]
    assert not impressions.missing(camp)

    folder = trial_factory("legacy/sessions/one", source="live", with_review=False)
    trace = state.read_trace(camp, "one")
    write_json(folder / "trace.json", {**trace, "state": "running", "frames": trace["frames"][:1]})
    with pytest.raises(ValueError, match="Blind play ended"):
        predict(camp)
    predict(camp, fresh_eyes="Another player")
    assert "I01" in impressions.missing(camp)[0]
    write_json(folder / "trace.json", trace)
    resolve(camp)
    assert not impressions.missing(camp)
    task = goals.add(camp, "Open the map again")["goal"]
    goals.close(camp, task["id"], "reached", at=["one:4"])
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    assert gap in packet and "Fresh-eyes snap-checks" in packet
    assert gap in compute_coverage(camp)["gaps"]


@pytest.mark.parametrize("previous", ["critique", "confirm", "done"])
@pytest.mark.parametrize("transition", ["note", "resume"])
def test_resuming_a_legacy_stop_keeps_blind_play_closed(
    camp, run, monkeypatch, previous, transition
):
    saved = state.load(camp, "campaign", {})
    del saved["require_blind_impression"]
    saved.update(phase="stopped-early", stopped={"previous": previous, "reason": "Out of time"})
    write_json(camp / "campaign.json", saved)
    with pytest.raises(ValueError, match="Blind play ended"):
        predict(camp)
    if transition == "resume":
        monkeypatch.setattr(resume, "start", lambda *a, **kw: {"ok": True})
        resume.resume(camp, fresh=True)
        assert state.load(camp, "campaign", {})["blind_ended"]
    update_notebook(camp, phase="deep-explore")
    saved = state.load(camp, "campaign", {})
    assert saved["blind_ended"] and "stopped" not in saved
    with pytest.raises(ValueError, match="Blind play ended"):
        predict(camp)


def test_refuting_a_legacy_claim_reopens_play_but_keeps_the_blind_lock(legacy_done):
    review(legacy_done, "G02", "refuted")
    saved = state.load(legacy_done, "campaign", {})
    assert saved["phase"] == "deep-explore" and saved["blind_ended"]


@pytest.mark.parametrize("phase", ["critique", "confirm"])
def test_full_requires_an_original_prediction_before_leaving_blind_play(camp, run, phase):
    predict(camp, fresh_eyes="Second player")
    run(12)
    resolve(camp)
    goals.close(camp, "G01", "reached", at=["one:3"])
    with pytest.raises(ValueError, match="impression CAMPAIGN expect"):
        update_notebook(camp, phase=phase)
    assert not state.load(camp, "campaign", {}).get("blind_ended")
    predict(camp, "one:11")
    update_notebook(camp, phase=phase)
    assert state.load(camp, "campaign", {})["blind_ended"]
    run(13)
    resolve(camp, "one:12", "I02")
    assert not impressions.missing(camp)


def test_full_briefing_collects_moments_before_auditing_their_fingerprint(camp, run, monkeypatch):
    predict(camp)
    run(12)
    resolve(camp)
    goals.close(camp, "G01", "reached", at=["one:3"])
    update_notebook(camp, phase="critique")
    for part in (goals, craft, story):
        monkeypatch.setattr(part, "missing", lambda directory: [])
    brief = briefing.next_step(camp)
    assert brief["missing"]["inventory"] and brief["missing"]["moments"]
    assert brief["next"] == brief["missing"]["moments"][0]
