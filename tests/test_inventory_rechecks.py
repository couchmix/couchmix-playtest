"""An inventory opinion belongs to the exact set of claims and leads checked."""

import hashlib
import json
from pathlib import Path

import pytest

from playtester import attempts, goals, scope, state, verdicts
from playtester.campaign import init_campaign, update_notebook


@pytest.fixture
def camp(tmp_path, game, trial_factory, first_impression):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["7"])
    first_impression(folder)
    trial_factory("campaign/sessions/a", source="live", total=15, with_review=False)
    goals.close(folder, "G02", "reached", at=["a:3"], reason="The switch opens the gate")
    scope.expand(folder)
    state.save(folder, "script", {"rows": []})
    main = scope.add(folder, "main", ["River"])["added"][0]
    ending = scope.add(folder, "ending", ["Harbor"])["added"][0]
    attempts.add(folder, "River", "win", "a", 0, 6, approach="Swim")
    goals.close(folder, main["id"], "reached", at=["a:6"])
    goals.close(folder, ending["id"], "reached", at=["a:13"])
    return folder


def audit(folder):
    return scope.audit(
        folder,
        at=["a:14"],
        reason="Compared map with route",
        absent={"side": "Linear", "choice": "Fixed", "system": "None", "mode": "Story only"},
    )["goal"]


def review(folder, item, verdict="upheld"):
    verdicts.submit(
        folder,
        item,
        verdict,
        reviewer="Reviewer",
        relation="fresh-agent",
        checked="Map, ending, switches",
        reason="Compared each play with the map",
    )


def audited(folder):
    return scope.summary(state.load(folder, "goals", []))["audited"]


def test_replaying_a_refuted_win_needs_fresh_inventory_review(camp):
    main = next(g for g in state.load(camp, "goals", []) if g.get("kind") == "main")
    first = audit(camp)
    review(camp, first["id"])
    review(camp, main["id"], "refuted")
    assert not audited(camp)
    attempts.add(camp, "River", "win", "a", 6, 12, approach="Row")
    goals.close(camp, main["id"], "reached", at=["a:12"])
    review(camp, main["id"])
    second = audit(camp)
    assert first["targets"] == second["targets"]
    assert second in verdicts.waiting(camp)


@pytest.mark.parametrize("refute", [True, False])
def test_original_requests_still_count_after_expansion(camp, refute):
    first = audit(camp)
    assert "Room 7 (reached)" in Path(verdicts.packet(camp)["packet"]).read_text()
    review(camp, first["id"])
    if refute:
        review(camp, "G02", "refuted")
    else:
        goals.close(camp, "G02", "open")
    assert not audited(camp)
    assert scope.pending(state.load(camp, "goals", []))[0]["id"] == "G02"
    with pytest.raises(ValueError, match="Finish all known"):
        audit(camp)
    goals.close(camp, "G02", "reached", at=["a:3"], reason="The switch only lowers the bridge")
    review(camp, "G02")
    assert audit(camp) in verdicts.waiting(camp)


def test_lead_discovery_dismissal_and_reopening(camp):
    review(camp, audit(camp)["id"])
    campaign = state.load(camp, "campaign", {})
    state.save(camp, "campaign", {**campaign, "phase": "done"})
    lead = "Investigate submerged doorway"
    result = update_notebook(camp, add_leads=[lead])
    assert not audited(camp) and result["phase"] != "done"
    with pytest.raises(ValueError, match="open lead L01"):
        audit(camp)
    with pytest.raises(ValueError, match="lead-note"):
        update_notebook(camp, close_lead=("L01", "wontfix", "  "))
    why = "Doorway is a reflection"
    update_notebook(camp, close_lead=("L01", "wontfix", why))
    item = audit(camp)
    assert item in verdicts.waiting(camp)
    packet = Path(verdicts.packet(camp)["packet"]).read_text()
    assert lead in packet and why in packet and "wontfix" in packet
    review(camp, item["id"])
    update_notebook(camp, note="At the docks", add_leads=[lead])
    assert audited(camp)
    update_notebook(camp, close_lead=("L01", "wontfix", "A painted wall"))
    assert not audited(camp)
    assert audit(camp) in verdicts.waiting(camp)
    update_notebook(camp, close_lead=("L01", "open", ""))
    assert not audited(camp)


def test_chapter_dismissals_only_need_explanation_on_expansion(tmp_path, game, first_impression):
    init_campaign(game.repo, tmp_path)
    campaign = state.load(tmp_path, "campaign", {})
    campaign.pop("scope")
    state.save(tmp_path, "campaign", campaign)
    state.save(tmp_path, "goals", goals.seed())
    update_notebook(tmp_path, add_leads=["Check gap"], close_lead=("L01", "wontfix", ""))
    scope.expand(tmp_path)
    first_impression(tmp_path)
    state.save(tmp_path, "script", {"rows": []})
    with pytest.raises(ValueError, match="lead-note"):
        audit(tmp_path)


def test_pre_scope_goal_fingerprints_are_stable():
    original = {
        "text": "Find bridge",
        "status": "reached",
        "reason": "",
        "evidence": ["a:1"],
        "attempts": None,
    }
    digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
    assert verdicts.fingerprint({"id": "G01", "key": "play", **original}) == digest


def test_pre_impression_targeted_audits_stay_current(tmp_path):
    original = {
        "looks": [{"surface": "hud", "note": "The timer is visible"}],
        "script": {"rows": []},
        "moments": [],
    }
    for name, value in original.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
    inventory = {"key": "inventory", "status": "reached", "critique_fingerprint": digest}
    assert scope.summary([inventory], tmp_path)["audited"]
