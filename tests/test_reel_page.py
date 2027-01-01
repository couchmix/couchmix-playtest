"""Exercise the data boundary between a campaign and the live voting page."""

import json

from playtester import moments, reel_page


def test_reel_reveals_only_this_persons_answers_and_no_local_paths():
    campaign = {
        "created": "stamp",
        "game": {"title": "Bells & whistles", "repo": "/private/game"},
        "goal": "Secret objective",
    }
    rows = [
        {
            "id": f"M{i:02}",
            "title": f"Tune <{i}>",
            "question": "Again? </script>",
            "guess": guess,
            "why": f"Because {i} </script>",
            "clip": f"/private/moments/M{i:02}.mp4",
            "preview": f"/private/moments/M{i:02}.png",
            "has_audio": i == 1,
            "answers": [{"by": name, "verdict": "fun", "comment": f"Note {i} </script>"}],
        }
        for i, (name, guess) in enumerate((("Bo", "delight"), ("Jo", "tedium")), 1)
    ]
    del rows[1]["preview"]
    rows[1]["answers"].append({"by": "", "verdict": "fun"})
    for by in ("", "BO"):
        page = reel_page.live_html(campaign, rows, by)
        assert "Bells &amp; whistles" in page and "Again? &lt;/script&gt;" in page
        assert "/private" not in page and "Secret objective" not in page
        assert 'poster="poster/M01"' in page and 'src="clip/M02"' in page
        assert page.count(' poster="') == 1
        assert '<video controls loop playsinline preload="metadata"' in page
        assert '<video controls loop muted playsinline preload="metadata"' in page
        assert "connect-src 'self'" in page and "api/answer" in page
        assert "answers.json" not in page and "What to Protect" in page
        assert page.count("</script>") == 2
        assert all(f">{v.capitalize()}</button>" in page for v in moments.ANSWERS)
        assert "Note 2" not in page and "tedium" not in page and "Because 2" not in page
        data = json.loads(page.split('id="facts">', 1)[1].split("</script>", 1)[0])
        assert data == {"campaign": "stamp", "progress": moments.progress(rows, by)}
        if by:
            assert 'value="BO" readonly' in page and "1 / 2 judged" in page
            assert "Note 1" in page and "delight" in page and "Because 1" in page
        else:
            assert 'value="" readonly' not in page and "0 / 2 judged" in page
            assert "Note 1" not in page and "delight" not in page and "Because 1" not in page
