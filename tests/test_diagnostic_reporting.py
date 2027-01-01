"""Advisories never create findings, leads, verdicts or gate requirements."""

from pathlib import Path

from playtester import briefing, goals, state, verdicts
from playtester.campaign import compute_coverage, init_campaign, update_notebook
from playtester.session import write_json


def test_overlay_prompts_only_in_critique_and_reviewer_context(tmp_path, game, trial_factory):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, rooms=["7"])
    run = trial_factory("camp/sessions/first", total=13, source="live", with_review=False)
    goals.close(camp, "G01", "reached", at=["first:4"])
    trace = state.read_trace(camp, "first")
    for i, scene in enumerate("0123"):
        before, opened, closed = trace["frames"][1 + 3 * i : 4 + 3 * i]
        before.update(stage_before="play", dhash=scene * 32)
        opened.update(stage_before="menu", input="x:30", dhash="f" * 32)
        closed.update(stage_before="play", input="x:30", dhash=scene * 32)
    write_json(run / "trace.json", trace)
    assert not briefing.next_step(camp)["advisories"]
    update_notebook(camp, phase="critique")
    before = briefing.gate(camp)
    notebook = (camp / "notebook.json").read_bytes()
    hits = compute_coverage(camp)["diagnostics"]
    assert len(hits) == 1 and hits[0]["frames"] == [2, 5, 8, 11]
    assert state.load(camp, "coverage", {})["diagnostics"] == hits
    step = briefing.next_step(camp)
    assert "Optional" in step["advisories"][0] and "2, 5, 8, 11" in step["advisories"][0]
    assert not step["open_leads"]
    review = verdicts.packet(camp)
    assert review["items"] == ["G01"]
    packet = Path(review["packet"]).read_text()
    assert "Non-blocking observations" in packet
    for frame_id in hits[0]["frames"]:
        assert f"../sessions/first/screens/{frame_id:03}.jpg" in packet
    assert (camp / "notebook.json").read_bytes() == notebook
    assert not state.load(camp, "findings", [])
    assert briefing.gate(camp) == before
