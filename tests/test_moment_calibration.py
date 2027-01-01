"""Human calibration counts current votes and leaves the original evidence untouched."""

import json

import pytest

import cli
from playtester import calibration, moments
from playtester.session import write_json


def _campaign(path, *guesses):
    path.mkdir()
    write_json(path / "campaign.json", {"format": 2, "phase": "done"})
    if guesses:
        rows = [
            {"id": f"M{i:02}", "guess": guess, "answers": []} for i, guess in enumerate(guesses, 1)
        ]
        write_json(path / "moments.json", rows)
    return path


def _snapshot(root):
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


def test_no_votes_preserves_unjudged_moments_and_missing_ledger(tmp_path, capsys):
    first = _campaign(tmp_path / "first", "delight", "tedium")
    empty = _campaign(tmp_path / "empty")
    before = _snapshot(tmp_path)
    assert cli.main(["campaign", "calibrate", str(first), str(empty)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["message"] == "0 of 2 moments judged by a human yet"
    assert report["votes"] == report["judged"] == 0
    assert report["by_via"] == {"reel": 0, "import": 0, "cli": 0}
    for guess in moments.GUESSES:
        assert report["matrix"][guess] == dict.fromkeys(moments.ANSWERS, 0)
        assert report["wilson_95"][guess] == dict.fromkeys(moments.ANSWERS)
    assert _snapshot(tmp_path) == before


def test_multi_campaign_votes_and_provenance_are_counted_once(tmp_path, capsys):
    first = _campaign(tmp_path / "first", "delight", "tedium", "unsure")
    second = _campaign(tmp_path / "second", "delight", "unsure")
    moments.answer(first, "M01", "dull", by="Sam", via="cli")
    moments.answer(first, "M01", "fun", by="SAM", via="reel")
    moments.answer(first, "M01", "fine", by="Jo", via="import")
    moments.answer(first, "M02", "annoying", by="Sam")
    moments.answer(second, "M01", "fun", by="Sam", via="reel")
    moments.answer(second, "M02", "dull", by="Jo", via="import")
    alias = tmp_path / "alias"
    alias.symlink_to(first, target_is_directory=True)
    before = _snapshot(tmp_path)
    assert cli.main(["campaign", "calibrate", str(first), str(second), str(first), str(alias)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["moments"] == 5 and report["judged"] == 4 and report["votes"] == 5
    assert report["by_via"] == {"reel": 2, "import": 2, "cli": 1}
    assert report["matrix"] == {
        "delight": {"fun": 2, "fine": 1, "dull": 0, "annoying": 0},
        "tedium": {"fun": 0, "fine": 0, "dull": 0, "annoying": 1},
        "unsure": {"fun": 0, "fine": 0, "dull": 1, "annoying": 0},
    }
    # Three votes on two predicted delights. Intervals use votes within this row.
    assert report["wilson_95"]["delight"]["fun"] == pytest.approx([0.2076596, 0.9385081])
    assert _snapshot(tmp_path) == before


def test_wilson_empty_and_boundary_observations():
    assert calibration.wilson(0, 0) is None
    assert calibration.wilson(0, 1) == pytest.approx([0, 0.7934507])
    assert calibration.wilson(1, 1) == pytest.approx([0.2065493, 1])


@pytest.mark.parametrize("missing", ["guess", "verdict"])
def test_incomplete_vote_identifies_moment(tmp_path, missing):
    camp = _campaign(tmp_path / "bad")
    answer = {"verdict": "fine"}
    row = {"id": "M07", "guess": "unsure", "answers": [answer]}
    del (row if missing == "guess" else answer)[missing]
    write_json(camp / "moments.json", [row])
    with pytest.raises(ValueError, match="moment M07"):
        calibration.summarize([camp])


def test_legacy_answer_without_provenance(tmp_path):
    camp = _campaign(tmp_path / "legacy")
    row = {"id": "M01", "guess": "unsure", "answers": [{"verdict": "fine", "by": "Jo"}]}
    write_json(camp / "moments.json", [row])
    before = _snapshot(camp)
    assert calibration.summarize([camp])["by_via"] == {
        "cli": 0,
        "reel": 0,
        "import": 0,
        "unknown": 1,
    }
    assert _snapshot(camp) == before
