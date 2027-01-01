"""A goal's thumbnail and review describe the recorded claim, without changing it."""

import pytest

from playtester import attempts, briefing, goals, state, verdicts
from playtester.campaign import init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json


@pytest.fixture
def campaign(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, levels=['<A> "test"'])
    trial_factory("campaign/sessions/run a", source="live", with_review=False)
    return folder


def reports(folder):
    render_campaign(folder)
    return (folder / "summary.md").read_text(), (folder / "index.html").read_text()


def review(folder, reviewer, checked, *, relation="fresh-agent", verdict="upheld"):
    verdicts.submit(
        folder,
        "G01",
        verdict,
        reviewer=reviewer,
        relation=relation,
        checked=checked,
        reason="Compared the cited frames",
    )


def test_thumbnail_links_attempt_end_and_preserves_every_citation(campaign):
    trace = state.read_trace(campaign, "run a")
    trace["frames"][5]["stage_before"] = "menu"
    write_json(campaign / "sessions/run a/trace.json", trace)
    attempts.add(campaign, "Trial", "win", "run a", 0, 5, approach="Move right")
    places = ["run a:3", "run a:5", "run a:7", "run a:1"]
    goals.close(campaign, "G02", "reached", at=places, reason="Finished the trial")
    before = state.active_goals(campaign)
    md, html = reports(campaign)
    assert html.count("<img ") == 1 and "<img " not in md
    href = "sessions/run%20a/screens/005.jpg"
    assert f'<a href="{href}"><img src="{href}"' in html
    assert 'alt="Screen for Level &lt;A&gt; &quot;test&quot; at run a:5"' in html
    assert 'loading="lazy"' in html and "Frame · run a:5" in html
    for place in places:
        href = f"sessions/run%20a/screens/{state.place(place)[1]:03}.jpg"
        assert f'<a href="{href}">{place}</a>' in html and f"[{place}]({href})" in md
    assert state.active_goals(campaign) == before


def test_last_live_picture_wins_over_menu_sample_or_missing_screen(campaign):
    session = campaign / "sessions/run a"
    trace = state.read_trace(campaign, "run a")
    trace["frames"][6]["sample"] = {"step": 6, "tick": 175}
    write_json(session / "trace.json", trace)
    goals.close(campaign, "G01", "reached", at=[f"run a:{n}" for n in (3, 4, 6, 1, 7)])
    (session / "screens/007.jpg").unlink()
    html = reports(campaign)[1]
    assert html.count("<img ") == 1 and '<img src="sessions/run%20a/screens/004.jpg"' in html
    goals.close(campaign, "G01", "reached", at=["run a:6"])
    assert "Film sample · run a:6" in reports(campaign)[1]


def test_no_preview_for_reused_images_replays_or_unverified_blocks(campaign):
    trace = state.read_trace(campaign, "run a")
    trace["frames"][4]["sample"] = {"step": 3, "tick": 90}
    trace["frames"][5]["source"] = "branch"
    trace["frames"][6]["stage_before"] = "access"
    write_json(campaign / "sessions/run a/trace.json", trace)
    blocked = {
        "id": "G01",
        "text": "Exit",
        "status": "blocked",
        "finding": "F01",
        "kind": "main",
        "evidence": ["run a:3"],
    }
    reached = {
        "id": "G02",
        "text": "Start",
        "status": "reached",
        "evidence": ["run a:0", "run a:4", "run a:5", "run a:6"],
    }
    state.save(campaign, "goals", [blocked, reached])
    review(campaign, "Jo", "Previous block check")
    md, html = reports(campaign)
    assert "<img " not in html
    for text in (md, html):
        assert "Previous block check" not in text and "run a:3" in text


def test_legacy_goals_with_no_usable_screen_keep_their_gate_and_links(campaign):
    metadata = state.load(campaign, "campaign", {})
    state.save(campaign, "campaign", {**metadata, "scope": "targets", "phase": "done"})
    row = {"id": "G01", "text": "First move", "status": "reached", "evidence": ["old:4"]}
    state.save(campaign, "goals", [row])
    review(campaign, "Earlier", "Earlier screenshot")
    review(campaign, "Current", "Original session trace")
    before = briefing.gate(campaign)
    md, html = reports(campaign)
    assert before["done"] and briefing.gate(campaign) == before
    assert "<img " not in html
    for text in (md, html):
        assert "Finished. Claims checked by Current." in text and "Earlier" not in text
        assert "sessions/old/screens/004.jpg" in text


def test_only_current_independent_check_is_quoted_and_escaped(campaign):
    goals.close(campaign, "G01", "reached", at=["run a:3"])
    review(campaign, "First", "Old check")
    review(campaign, "Jo <A>", "Opened [trace](trap) & <screen>", relation="other-model")
    review(campaign, "Player", "My own check", relation="self")
    md, html = reports(campaign)
    for text in (md, html):
        assert "Old check" not in text and "My own check" not in text
        assert "Checked by Jo &lt;A&gt;" in text and "&amp; &lt;screen&gt;" in text
        assert (
            text.index("run a:3")
            < text.index("Checked by Jo")
            < text.index("Problems", text.index("run a:3"))
        )
    assert r"\[trace\](trap)" in md and "[trace](trap)" in html


@pytest.mark.parametrize("change", ["self", "unclear", "amended", "refuted"])
def test_unverified_and_obsolete_claims_show_no_approval(campaign, change):
    goals.close(campaign, "G01", "reached", at=["run a:3"])
    review(campaign, "Jo", "Original check", relation="self" if change == "self" else "fresh-agent")
    if change == "amended":
        goals.close(campaign, "G01", "reached", at=["run a:4"])
    elif change in ("unclear", "refuted"):
        review(campaign, "Lee", "Later check", verdict=change)
    md, html = reports(campaign)
    for text in (md, html):
        assert (
            "Checked by" not in text and "Original check" not in text and "Later check" not in text
        )
        if change != "refuted":
            assert "Not checked by a second agent yet" in text
    if change == "refuted":
        assert "<img " not in html
