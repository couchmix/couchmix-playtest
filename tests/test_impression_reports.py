"""Offline reports separate predictions, agent guesses and human verdicts."""

from playtester import moments, state
from playtester.campaign import init_campaign
from playtester.campaign_report import render_campaign
from playtester.session import write_json


def reports(folder):
    render_campaign(folder)
    return (folder / "summary.md").read_text(), (folder / "index.html").read_text()


def test_impressions_keep_both_screens_and_distinguish_fresh_eyes(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder)
    for name in ("first run", "retry"):
        trial_factory(f"campaign/sessions/{name}", total=3, source="live", with_review=False)
    first = {
        "id": "I01",
        "subject": "Blue light",
        "fresh_eyes": False,
        "observer": None,
        "expect": "It starts the clock",
        "expect_at": "first run:0",
        "status": "resolved",
        "saw": "Timer began",
        "clarity": "clear",
        "observed_at": "first run:1",
    }
    second = {
        **first,
        "id": "I02",
        "subject": "Sign <right>",
        "fresh_eyes": True,
        "observer": "Scout <A>",
        "expect": "Go to [exit](trap)",
        "saw": "No visible change",
        "note": "Tried twice",
        "clarity": "unclear",
        "observed_at": "retry:2",
    }
    third = {
        "id": "I03",
        "expect_at": "retry:2",
        "fresh_eyes": False,
        "subject": "Next icon",
        "expect": "Restores time",
        "status": "open",
    }
    rows = [first, second, third, {**first, "id": "I04", "clarity": "surprising"}]
    state.save(folder, "impressions", rows)
    md, html = reports(folder)
    for report in (md, html):
        assert "First impressions" in report
        assert report.index("I02") < report.index("I01")
        assert report.index("I04") < report.index("I01")
        assert "Blind · Blue light" in report and "Fresh eyes · Scout &lt;A&gt;" in report
        assert "No visible change" in report and "Tried twice" in report
        assert "Sign &lt;right&gt;" in report and "awaiting observation" in report
        assert "Before · first run:0" in report and "After · retry:2" in report
        assert "sessions/first%20run/screens/000.jpg" in report
        assert "sessions/retry/screens/002.jpg" in report
        assert "Audio" in report and "Not assessed" in report and "SDL_AUDIODRIVER=dummy" in report
    assert "[exit](trap)" not in md
    assert state.load(folder, "impressions", []) == rows


def test_only_human_fun_answers_highlight_a_clip_and_dissent_stays_visible(tmp_path, game):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["1"])
    clips = [
        {
            "id": f"M{i:02}",
            "guess": guess,
            "clip": f"moments/M{i:02}.mp4",
            "title": title,
            "seconds": 4,
            "why": f"Watch landing <{i}>",
            "preview": f"moments/M{i:02}.png",
            "question": "Would you play again?",
            "answers": [],
        }
        for i, (guess, title) in enumerate(
            [("delight", "Big splash"), ("tedium", "Slow <turn>"), ("unsure", "Rain")], 1
        )
    ]
    state.save(folder, "moments", clips)
    for report in reports(folder):
        assert "What to Protect" not in report and "First impressions" not in report
        assert "Agent guess" not in report and "Watch landing" not in report
        assert all(guess not in report.lower() for guess in moments.GUESSES)
        assert "Audio" in report and "Not assessed" in report
    page = (folder / "index.html").read_text()
    assert 'poster="moments/M01.png"' in page and "0 / 3 judged" in page
    assert "answers.json" in page and "api/answer" not in page
    answers = {
        "campaign": state.load(folder, "campaign", {})["created"],
        "by": "Lee",
        "answers": [
            {"id": "M01", "verdict": "fine"},
            {"id": "M02", "verdict": "fun", "comment": "Loved the <suspense>"},
        ],
    }
    file = tmp_path / "answers.json"
    write_json(file, answers)
    moments.load_answers(folder, file)
    moments.answer(folder, "M02", "dull", by="Bo")
    md, html = reports(folder)
    for report in (md, html):
        start = report.index("What to Protect (Human-Confirmed)")
        highlight = report[start : report.index("Targeted playtest")]
        assert "Slow &lt;turn&gt;" in highlight and "Big splash" not in highlight
        assert "Lee: fun" in highlight and "Loved the &lt;suspense&gt;" in highlight
        assert "Bo: dull" in highlight
        assert "Agent guessed delight" in report and "Agent guessed tedium" in report
        assert "Watch landing &lt;2&gt;" in report
        assert "Watch landing &lt;3&gt;" not in report and "unsure" not in report.lower()
    assert "2 / 3 judged" in html
    assert "](moments/M02.mp4)" in md
    assert 'href="#moment-M02"' in html and 'id="moment-M02"' in html
    moments.answer(folder, "M02", "fine", by="Lee")
    for report in reports(folder):
        assert "What to Protect" not in report


def test_captured_audio_does_not_report_dummy_audio(tmp_path, game, trial_factory):
    folder = tmp_path / "campaign"
    init_campaign(game.repo, folder, rooms=["2"])
    trial_factory("campaign/sessions/legacy", total=2, source="live", with_review=False)
    session = trial_factory("campaign/sessions/new", total=2, source="live", with_review=False)
    trace = state.load(session, "trace", {})
    trace["runtime"] = {"audio": {"captured": True, "driver": "pulse-null-sink"}}
    write_json(session / "trace.json", trace)
    for report in reports(folder):
        assert "headless dummy audio" not in report
    assert state.load(folder, "coverage", {})["audio_captured"] is True
