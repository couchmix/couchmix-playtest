"""Synthetic operator rounds for private triage and independent cohort comparisons."""

import json
from pathlib import Path

import pytest

import cli
from playtester import eval_harness, eval_score, eval_triage, mcp_server
from playtester.session import write_json


def row(run, status="control", *, label="A", case="sample", findings=(), **metrics):
    return {
        "run": run,
        "recordings": f"digest-{run}",
        "label": label,
        "case": case,
        "status": status,
        "control": status == "control",
        "needs_human_triage": [
            {
                "id": key,
                "title": f"Observation {key}",
                "evidence": ["start:3"],
                "evidence_files": ["evidence/detail.png"],
                "verdict": "upheld",
            }
            for key in findings
        ],
        "metrics": {
            "sessions": 1,
            "frames": 4,
            "play_seconds": 4,
            "wall_seconds": 10,
            "entries_per_confirmed": None,
            "validation_errors": None,
            **metrics,
        },
    }


def mark(path, run, finding="F01", verdict="false_positive"):
    eval_triage.mark(
        path,
        run=run,
        label="A",
        finding=finding,
        verdict=verdict,
        by="Fixture",
        note="Checked frame 3",
    )


def test_triage_is_operator_only(capsys):
    assert "triage" not in cli.parser().format_help().lower()
    listing = mcp_server.handle_message({"id": 1, "method": "tools/list"})["result"]
    assert "triage" not in json.dumps(listing).lower()
    result = mcp_server.handle_message(
        {
            "id": 2,
            "method": "tools/call",
            "params": {"name": "campaign_command", "arguments": {"args": ["triage", "list"]}},
        }
    )
    assert result["result"]["isError"]
    assert not capsys.readouterr().out


def test_operator_lists_evidence_and_updates_just_one_round(tmp_path, capsys):
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    write_json(campaign / "campaign.json", {"format": 2})
    run = tmp_path / "run-1"
    ledger = tmp_path / "private/triage.json"
    for label in ("A", "B"):
        folder = run / label
        folder.mkdir(parents=True)
        write_json(folder / "score.json", row(run.name, label=label, findings=["F01"]))
    write_json(
        run / "run.json", {"id": run.name, "defect": None, "play": {"campaign": str(campaign)}}
    )
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}

    def command(*words):
        eval_harness.main([str(word) for word in words])
        return json.loads(capsys.readouterr().out)

    args = ("triage", "list", run / "A", run / "B", "--triage", ledger)
    pending = command(*args)
    assert pending["pending"] == 2 and not ledger.exists()
    first = pending["items"][0]
    assert first["at"] == ["start:3"] and first["review"] == "upheld"
    assert first["campaign"] == str(campaign)
    assert first["evidence_files"] == [str(campaign / "evidence/detail.png")]
    for verdict in ("false_positive", "real_preexisting"):
        command(
            "triage",
            "mark",
            ledger,
            "--run",
            run.name,
            "--round",
            "A",
            "--finding",
            "F01",
            "--verdict",
            verdict,
            "--by",
            "Fixture",
            "--note",
            "Checked frame 3",
        )
        result = command(*args)
        assert result["pending"] == 1
        current, other = result["items"]
        assert current["judgment"]["verdict"] == verdict
        assert current["judgment"]["by"] == "Fixture"
        assert other["judgment"] is None
    assert len(json.loads(ledger.read_text())["marks"]) == 1
    card = command(
        "compare", run / "A", run / "B", "--out", tmp_path / "results", "--triage", ledger
    )
    assert card["summary"]["A"]["clean"]["precision"] == 1
    assert card["summary"]["B"]["clean"]["precision"] is None
    assert {p: p.read_bytes() for p in before} == before


def test_missing_or_incomplete_run_is_not_a_clean_round(tmp_path):
    folder = tmp_path / "A"
    folder.mkdir()
    write_json(folder / "score.json", row("one"))
    for metadata in (None, {"id": "one"}, {"id": "one", "play": {}}):
        if metadata:
            write_json(tmp_path / "run.json", metadata)
        with pytest.raises(ValueError, match="Score does not match clean round"):
            eval_triage.listing([folder])


def test_ledger_must_stay_private(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    monkeypatch.setattr(eval_triage, "ROOT", checkout)
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    write_json(campaign / "campaign.json", {})
    alias = tmp_path / "alias"
    alias.symlink_to(campaign, target_is_directory=True)
    for root in (checkout, campaign, alias):
        with pytest.raises(ValueError, match="outside"):
            mark(root / "nested/triage.json", "first")
        assert not (root / "nested").exists()


def test_invalid_ledger_is_never_clobbered(tmp_path):
    ledger = tmp_path / "triage.json"
    mark(ledger, "sample")
    data = json.loads(ledger.read_text())
    for bad in (data["marks"][0], None, {"verdict": "false_positive"}):
        write_json(ledger, {**data, "marks": [*data["marks"], bad]})
        before = ledger.read_bytes()
        with pytest.raises(ValueError):
            mark(ledger, "sample")
        assert ledger.read_bytes() == before


def test_clean_precision_and_fp_use_different_denominators(tmp_path):
    rows = [
        row("checked", findings=["F01", "F02"]),
        row("partial", findings=["F01", "F02"]),
        row("empty"),
        {**row("void"), "status": "void"},
    ]
    ledger = tmp_path / "triage.json"
    mark(ledger, "checked")
    mark(ledger, "checked", "F02", "real_preexisting")
    mark(ledger, "partial")
    result = eval_score.compare(rows, tmp_path, triage_path=ledger)
    counts = result["summary"]["A"]["clean"]
    assert counts["runs"] == 3 and counts["fully_triaged_runs"] == 2
    assert counts["untriaged"] == 1 and counts["false_positive"] == 2
    assert counts["real_preexisting"] == 1 and counts["precision"] == pytest.approx(1 / 3)
    assert counts["precision_wilson_95"] == pytest.approx([0.06149194, 0.79234040])
    # The partly judged control contributes one judgment to precision. Its incomplete
    # false positive count cannot be pooled with the two fully classified runs.
    assert counts["false_positives_per_clean_run"] == 0.5
    text = Path(result["scorecard"]).read_text()
    assert "partial / A / F02" in text and "checked / A / F01" not in text
    pending = eval_score.compare(rows[:2], tmp_path)["summary"]["A"]["clean"]
    assert pending["untriaged"] == 4
    assert (
        pending["precision"]
        is pending["precision_wilson_95"]
        is pending["false_positives_per_clean_run"]
        is None
    )


def test_categories_intervals_and_medians_include_legacy_rounds(tmp_path):
    rows = [
        {
            **row("one", "caught", entries_per_confirmed=8, validation_errors=0),
            "category": "visual",
        },
        {**row("two", "partial", play_seconds=6, validation_errors=4), "category": "visual"},
        {**row("excluded", "invalid", validation_errors=999), "category": "visual"},
        row("legacy", "missed", wall_seconds=0),
    ]
    summary = eval_score.compare(rows, tmp_path)["summary"]["A"]
    assert summary["categories"]["uncategorized"]["missed"] == 1
    visual = summary["categories"]["visual"]
    assert visual["eligible"] == 2 and visual["catch_rate"] == 0.5
    assert visual["catch_rate_wilson_95"] == pytest.approx([0.09453121, 0.90546879])
    assert visual["median"] == {
        "play_wall_ratio": 0.5,
        "entries_per_confirmed": 8,
        "validation_errors": 2,
    }
    assert summary["median"] == visual["median"]


def test_cohort_comparison_excludes_paired_runs_and_nonshared_cases(tmp_path):
    rows = [
        row("shared", "missed"),
        row("shared", "caught", label="B"),
        row("first", "caught"),
        row("second", "partial", label="B"),
        row("extra", "missed", case="other"),
        row("invalid", "invalid", label="B", case="other"),
    ]
    card = eval_score.compare(rows, tmp_path)
    (pair,) = card["paired"]
    assert pair["runs"] == pair["gained"] == ["shared"]
    (cohort,) = card["cohorts"]
    assert cohort["cases"] == ["sample"]
    left, right = cohort["groups"]["A"], cohort["groups"]["B"]
    assert left["eligible"] == right["eligible"] == 1
    assert left["caught"] == 1 and right["partial"] == 1
    assert "Unpaired" in Path(card["scorecard"]).read_text()
    assert eval_score.compare(rows[:2], tmp_path)["cohorts"] == []
    with pytest.raises(ValueError, match="different recordings"):
        eval_score.compare([rows[0], {**rows[1], "recordings": "changed"}], tmp_path)


def test_cohort_preserves_exclusions_and_clean_evidence_with_invalid_judging(tmp_path):
    rows = [
        {**row("one", findings=["F01"]), "status": "invalid"},
        row("two", label="B"),
        {**row("void"), "status": "void"},
        row("three", "caught", case="other", wall_seconds=-5),
        row("four", "invalid", case="other"),
        row("five", "missed", case="other", label="B"),
    ]
    report = eval_score.compare(rows, tmp_path)
    (cohort,) = report["cohorts"]
    assert cohort["cases"] == ["other", "sample"]
    result = cohort["groups"]["A"]
    assert result == report["summary"]["A"]
    assert result["invalid"] == 2 and result["void"] == 1
    assert result["eligible"] == 1 and result["catch_rate"] == 1
    assert result["clean"]["runs"] == result["clean"]["untriaged"] == 1
    assert result["median"]["play_wall_ratio"] is None


def test_distinct_runs_never_form_pairs_and_unknown_digests_are_not_proof(tmp_path):
    missing = [{**row("same", "missed", label=label), "recordings": None} for label in ("A", "B")]
    report = eval_score.compare(missing, tmp_path)
    assert report["paired"] == [] and report["cohorts"] == []
    runs = [row("one", "caught"), row("two", "missed", label="B")]
    report = eval_score.compare(runs, tmp_path)
    assert not report["paired"] and report["cohorts"][0]["cases"] == ["sample"]


def test_private_category_is_joined_for_aggregate_only(tmp_path, capsys):
    record = tmp_path / "private"
    folder = record / "A"
    folder.mkdir(parents=True)
    write_json(record / "run.json", {"id": "r", "case": "sample", "category": "audio"})
    write_json(folder / "score.json", row("r", "caught"))
    out = tmp_path / "report"
    eval_harness.main(["compare", str(folder), "--out", str(out)])
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["A"]["categories"]["audio"]["caught"] == 1
    assert "category" not in json.loads((out / "scorecard.json").read_text())["rounds"][0]
    (out / "campaign.json").write_text("{}")
    with pytest.raises(SystemExit):
        eval_harness.main(["compare", str(folder), "--out", str(out)])
