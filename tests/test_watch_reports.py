"""Backseat notes are evidence and optional leads, never a completion requirement."""

from pathlib import Path

import pytest

from playtester import briefing, craft, goals, scope, state, verdicts
from playtester.campaign import init_campaign, update_notebook
from playtester.campaign_report import render_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, focus=["Visit the station"])
    trial_factory("camp/sessions/run", source="live", with_review=False)
    goals.close(folder, "G01", "reached", at=["run:3"])
    goals.close(folder, "G02", "reached", at=["run:4"], reason="Reached the station")
    update_notebook(folder, phase="critique")
    craft.look(folder, "hud", "The sign names the stop", at=["run:4"])
    return folder


@pytest.fixture
def watch():
    export = {
        "sessions": ["run"],
        "clips": 2,
        "seconds": 3.75,
        "exported_seconds": 4.75,
        "audio_clips": 1,
    }
    entry = dict(export, id="W01", status="submitted", watcher="Eye <A>", relation="other-model")
    note = {
        "pass_id": "W01",
        "clip": "clip-01.mp4",
        "start_s": 1.25,
        "end_s": 1.5,
        "kind": "visual",
        "confidence": "medium",
        "summary": "Check [sign](trap) <again>",
        "session": "run",
        "approx_frames": [3, 4],
        "tick_range": [75, 90],
        "near_pause": False,
        "pause_count": 0,
        "nearby": [],
    }
    return {
        "passes": [
            entry,
            dict(export, id="W02", status="prepared", audio_clips=0, skipped={"retry": "No film"}),
            dict(entry, id="W03", relation="fresh-agent", watcher="Guest"),
        ],
        "observations": [
            dict(
                note,
                id="WO01",
                status="open",
                kind="audio",
                confidence="high",
                near_pause=True,
                pause_count=2,
                nearby=["F01", "M02"],
                strip="watch/W01/evidence/WO01.png",
                audio="watch/W01/evidence/WO01.wav",
                evidence_ticks=[0, 210],
            ),
            dict(note, id="WO02", status="filed", finding="F08"),
            dict(note, id="WO03", status="clipped", moment="M07"),
            dict(note, id="WO04", status="duplicate", of="F03"),
            dict(note, id="WO05", status="dismissed", reason="Corresponds to <arrival>"),
        ],
    }


def test_optional_watch_leads_survive_audit_and_completion(camp, watch):
    before = briefing.gate(camp)
    task = briefing.next_step(camp)["next"]
    state.save(camp, "watch", watch)
    step = briefing.next_step(camp)
    assert step["next"] == task and not step["open_leads"]
    assert briefing.gate(camp) == before
    (lead,) = step["advisories"]
    assert "Optional before audit" in lead and "resolve WO01" in lead
    assert "Check [sign]" in lead and "near pause" in lead and "nearby F01, M02" in lead
    scope.audit(camp, at=["run:5"], reason="Compared the stop and destination", absent={})
    for item in verdicts.packet(camp)["items"]:
        verdicts.submit(
            camp,
            item,
            "upheld",
            reviewer="Jo",
            relation="fresh-agent",
            checked="Read the sign",
            reason="Destination matches",
        )
    update_notebook(camp, phase="done")
    assert briefing.gate(camp)["done"]
    assert not verdicts.packet(camp)["packet"]
    assert render_campaign(camp)["headline"] == "Finished. Claims checked by Jo."
    assert "before audit" not in briefing.next_step(camp)["advisories"][0]
    assert state.load(camp, "watch", {}) == watch


def test_passes_triage_and_evidence_match_in_packet_and_reports(camp, watch):
    state.save(camp, "watch", watch)
    review = verdicts.packet(camp)
    assert review["items"] == ["G01", "G02"]
    packet = Path(review["packet"]).read_text()
    assert "### Backseat film watch" in packet and "need no verdict" in packet
    render_campaign(camp)
    md = (camp / "summary.md").read_text()
    html = (camp / "index.html").read_text()
    for text in (packet, md, html):
        assert text.count("Backseat film watch") == 1
        assert "W01 · submitted" in text and "other-model" in text
        assert "3.75s of unique footage" in text and "2 clips (1 with audio)" in text
        assert "5 observations, 1 open" in text
        assert "WO01 · W01 · audio · high confidence · open" in text
        assert "clip-01.mp4 1.25–1.5s" in text
        assert "run film 1.25–1.50s (approximate ±1–2 s, ticks 75–90)" in text
        assert "Overlapping moves 3, 4. Screenshots can be later." in text
        assert "Extract covers film 0.00–3.50s" in text
        assert "sessions/run/film.mp4" in text
        assert text.count("near pause") == 1 and "2 within ±0.5 s" in text
        assert "nearby F01, M02 (timing alone cannot establish coverage)" in text
        for status in ("filed as F08", "clipped as M07", "duplicate of F03", "dismissed"):
            assert status in text
        prepared, submitted = text.split("W02 · prepared")[1].split("W03 · submitted")
        assert "0 with audio" in prepared and "Awaiting submission" in prepared
        assert "Skipped retry (No film)" in prepared
        assert "Guest (fresh-agent)" in submitted and "0 observations" in submitted
    for text in (md, html):
        assert "Eye &lt;A&gt;" in text and "&lt;again&gt;" in text
        assert "Corresponds to &lt;arrival&gt;" in text
    assert "[sign](trap)" not in md
    assert "    “Check [sign](trap) <again>”" in packet
    for ext in ("png", "wav"):
        path = f"watch/W01/evidence/WO01.{ext}"
        assert f"]({path})" in md and f'href="{path}"' in html and f"](../{path})" in packet


@pytest.mark.parametrize("version", [1, 2])
def test_old_campaign_has_no_watch_section_with_missing_or_empty_ledger(camp, version):
    state.save(camp, "campaign", {**state.load(camp, "campaign", {}), "format": version})
    if version == 2:
        assert "Backseat film watch" not in Path(verdicts.packet(camp)["packet"]).read_text()
    render_campaign(camp)
    paths = (camp / "summary.md", camp / "index.html")
    before = [path.read_text() for path in paths]
    assert all("Backseat film watch" not in text for text in before)
    write_json(camp / "watch.json", {"passes": [], "observations": []})
    render_campaign(camp)
    assert [path.read_text() for path in paths] == before
