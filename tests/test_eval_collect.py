"""Smoke-run attribution uses only independently reviewed live play."""

import json
from pathlib import Path
from urllib.parse import quote

import pytest

from playtester import craft, eval_score, state, verdicts
from playtester.eval_collect import collect_campaign
from playtester.session import write_json


@pytest.fixture
def run(tmp_path, trial_factory, monkeypatch):
    monkeypatch.setattr(craft, "_has_soundtrack", lambda path: bool(path.stat().st_size))
    folder = trial_factory("camp/sessions/s1", total=5, source="live", with_review=False)
    campaign = tmp_path / "camp"
    trace = state.load(folder, "trace", {})
    trace["frames"][1]["source"] = "branch"
    trace["frames"][3]["sample"] = {"step": 2, "tick": 60}
    trace.update(source={"program_sha256": "bundle"}, runtime={"audio": {"captured": True}})
    write_json(folder / "trace.json", trace)
    for media in ("film.mp4", "audio.wav"):
        (folder / media).write_bytes(b"data")
    write_json(
        campaign / "campaign.json",
        {
            "format": 2,
            "game": trace["game"],
            "source": trace["source"],
            "created": "2027-01-01T00:00:00Z",
            "updated": "2027-01-01T00:02:07Z",
        },
    )
    return campaign


def test_only_standing_independent_reviews_and_real_screens(run):
    findings = [
        {
            "id": f"F{i:02}",
            "title": "A report",
            "summary": "On screen",
            "session": "s1",
            "frames": [0, 1, 2, 3, 4],
            "status": "confirmed",
            "seen_in_play": i != 4,
        }
        for i in range(1, 7)
    ]
    reviews = [
        {
            "item": f["id"],
            "verdict": "upheld",
            "relation": "fresh-agent",
            "fingerprint": verdicts.fingerprint(f),
        }
        for f in findings
    ]
    reviews[1]["relation"] = "self"
    findings[2]["summary"] = "A later edit"
    reviews[3]["verdict"] = "overstated"
    reviews[4]["verdict"] = "refuted"
    findings[4]["status"] = "dropped"
    reviews[5]["verdict"] = "unclear"
    write_json(run / "findings.json", findings)
    write_json(run / "reviews.json", reviews)
    for name, row in {
        "looks": {"id": "K01", "surface": "audio", "at": ["s1:3"]},
        "impressions": {"id": "I01", "expect_at": "s1:0", "observed_at": "s1:4"},
        "stress": {"id": "S01"},
        "watch": {"id": "WO01", "session": "s1", "approx_frames": [3]},
        "difficulty": {"id": "D01"},
    }.items():
        write_json(run / f"{name}.json", [row])
    result = collect_campaign(run, forbidden=[], program_sha256="bundle")
    assert not result["void"] and not result["issues"]
    assert [r["id"] for r in result["confirmed"]] == ["F01", "F04"]
    assert result["confirmed"][0]["evidence"] == ["s1:2", "s1:4"]
    assert not result["confirmed"][1]["evidence"]
    assert [r["verdict"] for r in result["unconfirmed"]] == [None, None, "unclear"]
    assert result["refuted"][0]["id"] == "F05"
    assert result["metrics"] == {
        "play_seconds": 1.5,
        "wall_seconds": 127,
        "sessions": 1,
        "frames": 3,
        "ledger_entries": 17,
        "entries_per_confirmed": 8.5,
        "validation_errors": None,
    }
    assert json.loads(json.dumps(result)) == result


def test_dropped_findings_count_as_entries_but_cannot_support_matches(run):
    findings = [
        {
            "id": f"F{i:02}",
            "title": "Discarded claim",
            "session": "s1",
            "frames": [2],
            "seen_in_play": True,
            "status": "dropped",
        }
        for i in range(1, 4)
    ]
    # The author dropped F01. An independent reviewer refuted the other two.
    reviews = [
        {
            "item": finding["id"],
            "verdict": "refuted",
            "relation": "other-model",
            "fingerprint": verdicts.fingerprint(finding),
        }
        for finding in findings[1:]
    ]
    findings[1]["title"] = "Edited after refutation"
    write_json(run / "findings.json", findings)
    write_json(run / "reviews.json", reviews)
    result = collect_campaign(run, forbidden=[])
    assert not result["void"]
    assert [row["id"] for row in result["dropped"]] == ["F01", "F02"]
    assert [row["id"] for row in result["refuted"]] == ["F03"]
    assert result["metrics"]["ledger_entries"] == 5
    assert not list(eval_score._observations(result))


def test_new_attempt_invalidates_a_reviewed_dominant_tactic(run):
    tactic = {"challenge": "gate", "approach": "jump"}
    attempts = [{**tactic, "id": f"A{i:02}", "outcome": "win"} for i in range(1, 4)]
    finding = {
        **tactic,
        "id": "F01",
        "claim": "dominant",
        "attempts": [a["id"] for a in attempts],
        "session": "s1",
        "frames": [2],
        "seen_in_play": True,
        "status": "confirmed",
    }
    write_json(run / "attempts.json", attempts)
    write_json(run / "findings.json", [finding])
    review = {
        "item": finding["id"],
        "verdict": "upheld",
        "relation": "fresh-agent",
        "fingerprint": verdicts.fingerprint(finding),
        "tactic_history": verdicts._tactic_fingerprint(run, finding),
    }
    write_json(run / "reviews.json", [review])
    assert collect_campaign(run, forbidden=[])["confirmed"][0]["review"] == review
    attempts.append({**tactic, "id": "A04", "outcome": "loss"})
    write_json(run / "attempts.json", attempts)
    result = collect_campaign(run, forbidden=[])
    assert not result["void"] and not result["confirmed"]
    assert result["unconfirmed"][0]["review"] is None


def test_watch_ledger_counts_and_checks_observations_in_an_object(run):
    row = {"id": "WO01", "session": "s1", "approx_frames": [3], "summary": "Missed jump"}
    write_json(run / "watch.json", {"observations": [row], "version": 1})
    result = collect_campaign(run, forbidden=[])
    assert not result["void"]
    assert result["watch"] == [row]
    assert result["metrics"]["ledger_entries"] == 1
    row["approx_frames"] = [1]
    write_json(run / "watch.json", {"observations": [row]})
    assert collect_campaign(run, forbidden=[])["void"]


def test_reference_audit_handles_aliases_and_path_boundaries(run, tmp_path):
    root = Path.home() / "Code" / "sample-source"
    log = tmp_path / "calls.jsonl"
    log.write_text(
        '{"exit": 1, "error": "bad args"}\n{"result":{"isError": true}}\nValueError: bad\n'
    )
    (run / "allowed.txt").write_text(f"{root}-extra\n{root}.txt\n/elsewhere{root}/file")
    clean = collect_campaign(run, forbidden=[root], transcript=log)
    assert not clean["void"]
    assert clean["metrics"]["validation_errors"] == 3
    assert clean["metrics"]["entries_per_confirmed"] is None
    for name, target in {
        "tilde": "~/Code/sample-source",
        "escaped": str(root).replace("/", r"\/"),
        "uri": quote(root.as_uri(), safe=""),
        "unicode": str(root).replace("/", r"\u002f"),
        "hidden": "$HOME/Code/sample-source/notes",
    }.items():
        (run / f".{name}").write_text(f"read {target}\n")
    log.write_text('{"command": "cat $HOME/Code/sample-source/foo"}\n')
    dirty = collect_campaign(run, forbidden=[root], transcript=log)
    assert dirty["void"]
    assert dirty["contamination"] == [
        ".escaped",
        ".hidden",
        ".tilde",
        ".unicode",
        ".uri",
        "transcript",
    ]


def test_transcript_distinguishes_successful_notes_from_failures(run, tmp_path):
    log = tmp_path / "calls.jsonl"
    log.write_text(
        '{"exit_code": 0, "note": "Error: shown in a tooltip"}\n'
        '{"result": {"returncode": 0, "note": "ValueError: example"}}\n'
        '{"exit": -9}\n'
        '{"exit_code": 0, "result": {"isError": true}}\n'
        '{"validation_error": true}\n'
        '{"error": "invalid command"}\n'
        "ValidationError: missing input\n"
    )
    result = collect_campaign(run, forbidden=[], transcript=log)
    assert result["metrics"]["validation_errors"] == 5


def test_transcript_counts_streamed_and_nested_tool_errors_once_per_line(run, tmp_path):
    log = tmp_path / "stream.jsonl"
    lines = [
        {"type": "tool_result", "is_error": True},
        {"result": json.dumps({"is_error": True}, separators=(",", ":"))},
        {"exit": 1, "is_error": True, "isError": True},
        {"is_error": False},
        {"result": json.dumps({"is_error": False})},
        {"type": "result", "error": None},
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in lines))
    result = collect_campaign(run, forbidden=[], transcript=log)
    assert result["metrics"]["validation_errors"] == 3


def test_contaminated_recording_is_still_hashed_to_the_end(run, tmp_path):
    private = tmp_path / "private"
    film = run / "sessions/s1/film.mp4"
    film.write_bytes(str(private).encode() + b"\n" + bytes(1 << 20))
    before = collect_campaign(run, forbidden=[private])
    with film.open("ab") as stream:
        stream.write(b"new ending")
    after = collect_campaign(run, forbidden=[private])
    assert before["contamination"] == after["contamination"] == ["sessions/s1/film.mp4"]
    assert before["snapshot"] != after["snapshot"]
    assert before["recordings"] != after["recordings"]


@pytest.mark.parametrize(
    ("name", "redirect"),
    [
        ("campaign", True),
        ("campaign.json", True),
        (".lock", True),
        ("campaign", False),
        ("campaign.json", False),
    ],
)
def test_unreadable_campaign_is_audited_before_locking(run, tmp_path, monkeypatch, name, redirect):
    target = tmp_path / "private"
    if name == "campaign":
        run.rename(target)
        (target / "note").write_text(str(target))
        path = run
    else:
        path = run / name
        path.unlink(missing_ok=True)
    if redirect:
        path.symlink_to(target)
    transcript = tmp_path / "calls.jsonl"
    transcript.write_text(f"read {target}/notes\n")

    def unexpected_lock(directory):
        pytest.fail(f"Attempted to lock {directory}")

    monkeypatch.setattr(state, "locked", unexpected_lock)
    result = collect_campaign(run, forbidden=[target], transcript=transcript)
    assert result["void"] and result["issues"]
    assert result["snapshot"] is result["recordings"] is None
    assert result["contamination"] == ([name, "transcript"] if redirect else ["transcript"])
    assert not result["dropped"]
    assert result["metrics"]["ledger_entries"] is None


def test_linked_campaign_files_are_rejected_before_reading(run, tmp_path):
    external = tmp_path / "private"
    external.write_text("invalid JSON")
    (run / "reviews.json").symlink_to(external)
    result = collect_campaign(run, forbidden=[external])
    assert result["contamination"] == ["reviews.json"] and result["void"]
    assert result["issues"] and result["metrics"]["wall_seconds"] is None


def test_integrity_issues_block_unverifiable_play(run):
    folder = run / "sessions/s1"
    before = collect_campaign(run, forbidden=[])
    (folder / "audio.wav").write_bytes(b"edit")
    changed = collect_campaign(run, forbidden=[])
    assert changed["snapshot"] != before["snapshot"]
    assert changed["recordings"] != before["recordings"]
    write_json(run / "looks.json", [{"id": "K02", "surface": "audio", "clips": ["../outside"]}])
    assert collect_campaign(run, forbidden=[])["void"]
    (folder / "audio.wav").unlink()
    (folder / "film.mp4").unlink()
    write_json(run / "looks.json", [{"id": "K01", "at": ["s1:3"]}])
    write_json(run / "impressions.json", [{"id": "I01", "observed_at": "s1:1"}])
    result = collect_campaign(run, forbidden=[])
    assert result["void"]
    issues = result["issues"]
    assert all(
        any(key in error for error in issues) for key in ("K01", "I01", "audio.wav", "film.mp4")
    )
    assert any(
        "package" in i
        for i in collect_campaign(run, forbidden=[], program_sha256="other")["issues"]
    )
    (folder / "screens/002.jpg").unlink()
    assert any("Invalid recording" in i for i in collect_campaign(run, forbidden=[])["issues"])
    (folder / "trace.json").unlink()
    assert "No live play recorded" in collect_campaign(run, forbidden=[])["issues"]
