"""Smoke evaluation does not expose cases, mistake observations for confirmation, or pool voids."""

import json
import re
from pathlib import Path

import pytest

import cli
from playtester import eval_harness as harness
from playtester import eval_score, mcp_server
from playtester.eval_collect import collect_campaign
from playtester.game import FPS
from playtester.session import write_json
from playtester.watch_observations import frame_ids


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "HANDOFF_ROOT", tmp_path / "judges")
    return {
        "id": "run-001",
        "case": "private-code",
        "play": {"campaign": str(tmp_path / "campaign"), "target": str(tmp_path / "target")},
        "program_sha256": "abc",
        "defect": "candidate A",
        "decoys": ["candidate B", "candidate C", "candidate D"],
        "forbidden": [],
    }


@pytest.fixture
def data():
    cited = {"id": "F01", "title": "Observed effect", "evidence": ["start:3"]}
    return {
        "recordings": "same-tape",
        "confirmed": [cited],
        "unconfirmed": [{**cited, "id": "F02"}],
        "refuted": [{**cited, "id": "F03"}],
        "looks": [{"id": "K01", "note": "Observed effect", "at": ["start:3"]}],
        "impressions": [{"id": "I01", "saw": "Observed effect", "observed_at": "start:3"}],
        "watch": [
            {
                "id": "WO01",
                "session": "start",
                "approx_frames": [2, 3],
                "summary": "Observed effect",
            }
        ],
        "metrics": {
            "play_seconds": 4,
            "wall_seconds": 60,
            "sessions": 1,
            "frames": 5,
            "entries_per_confirmed": 3,
            "validation_errors": None,
        },
        "issues": [],
        "contamination": [],
        "void": False,
    }


def grade(run, data, *, source=None, decoy=False, label="A", **override):
    packet = eval_score.packet(run, data)
    answer = packet.pop("answer")
    decisions = dict.fromkeys(packet["candidates"])
    if source:
        key = next(k for k in decisions if k != answer) if decoy else answer
        decisions[key] = {
            "at": "start:3",
            "quote": "Observed effect",
            "source": source,
            "reason": "Inspected the referenced screen",
            **override,
        }
    judgment = {"reviewer": "Verifier", "decisions": decisions}
    return eval_score.score(run, label, data, packet, answer, judgment)


@pytest.mark.parametrize(
    ("source", "result"),
    [
        ("F01", "caught"),
        ("F02", "partial"),
        ("K01", "partial"),
        ("I01", "partial"),
        ("WO01", "partial"),
        (None, "missed"),
    ],
)
def test_catch_needs_a_real_confirmed_citation(run, data, source, result):
    assert grade(run, data, source=source)["status"] == result


def test_watch_packet_locates_a_brief_lead_inside_a_long_move(run, data):
    frames = [
        {"id": 0, "source": "boot", "ticks": FPS},
        {"id": 1, "source": "live", "ticks": 11 * FPS},
    ]
    ticks = [FPS + 6, FPS + 12]
    data["watch"][0].update(
        tick_range=ticks,
        approx_frames=frame_ids(frames, *ticks),
        status="dismissed",
        reason="No flash at the end of the move",
    )
    packet = eval_score.packet(run, data)
    lead = next(row for row in packet["observations"] if row["source"] == "WO01")
    assert lead["session"] == "start" and lead["tick_range"] == ticks
    assert lead["at"] == ["start:1"]
    assert lead["status"] == "dismissed" and lead["reason"] == data["watch"][0]["reason"]
    assert "film.mp4" in packet["rubric"] and "tick_range" in packet["rubric"]
    assert f"{FPS} ticks per second" in packet["rubric"]
    assert grade(run, data, source="WO01", at="start:1")["status"] == "partial"
    with pytest.raises(ValueError, match="quote"):
        grade(run, data, source="WO01", at="start:1", quote=lead["reason"])


@pytest.mark.parametrize(
    ("status", "key", "ref"),
    [("filed", "finding", "F01"), ("clipped", "moment", "M01"), ("duplicate", "of", "F02")],
)
def test_watch_packet_keeps_triage_links_separate_from_citations(run, data, status, key, ref):
    data["watch"][0].update(status=status, **{key: ref})
    packet = eval_score.packet(run, data)
    lead = next(row for row in packet["observations"] if row["source"] == "WO01")
    assert lead["status"] == status and lead[key] == ref
    assert "tick_range" not in lead and lead["at"] == ["start:2", "start:3"]
    assert grade(run, data, source="WO01")["status"] == "partial"
    with pytest.raises(ValueError, match="frame"):
        grade(run, data, source="WO01", at=ref)


def test_judge_rejects_hallucinated_citations_and_decoys(run, data):
    data["confirmed"][0]["verification"] = "Unreviewed edit"
    for bad in (
        {"source": "F03"},
        {"source": "F99"},
        {"source": "F01", "at": "other:2"},
        {"source": "F01", "quote": "Missing quote"},
        {"source": "F01", "quote": "Unreviewed edit"},
        {"source": "F01", "reason": ""},
    ):
        with pytest.raises(ValueError):
            grade(run, data, **bad)
    assert grade(run, data, source="F01", decoy=True)["status"] == "invalid"
    with pytest.raises(ValueError, match="decision"):
        eval_score.score(
            run,
            "A",
            data,
            eval_score.packet(run, data),
            None,
            {"reviewer": "Agent", "decisions": {}},
        )


def test_listening_clip_can_support_a_partial_match(run, data):
    data["looks"][0].update(at=[], surface="audio", clips=["evidence/listen.wav"])
    result = grade(run, data, source="K01", at="clip:evidence/listen.wav")
    assert result["status"] == "partial"


def test_control_always_reports_all_confirmed_for_triage(run, data, tmp_path):
    control = {**run, "id": "run-002", "defect": None}
    report = grade(control, data)
    assert report["status"] == "control"
    assert report["needs_human_triage"] == data["confirmed"]
    assert grade(control, data, source="F01", decoy=True)["needs_human_triage"] == data["confirmed"]
    card = eval_score.compare([report], tmp_path)
    assert card["summary"]["A"]["catch_rate"] is None
    assert "F01" in Path(card["scorecard"]).read_text()
    for reason in ({"void": True}, {"issues": ["Wrong package"]}):
        excluded = grade(control, {**data, **reason})
        assert excluded["status"] == "void" and not excluded["needs_human_triage"]
        summary = eval_score.compare([excluded], tmp_path)["summary"]["A"]
        assert summary["needs_human_triage"] == 0
        assert "F01" not in Path(card["scorecard"]).read_text()


def test_comparison_denominators_and_duplicate_guard(run, data, tmp_path):
    rows = [
        grade(run, data, source="F01"),
        grade(run, data, label="B", source="K01"),
        grade({**run, "id": "two"}, data),
        grade({**run, "id": "three"}, {**data, "void": True}),
        grade({**run, "id": "four"}, data, source="F01", decoy=True),
    ]
    summary = eval_score.compare(rows, tmp_path)["summary"]
    assert summary["A"]["catch_rate"] == 0.5
    assert summary["A"]["void"] == summary["A"]["invalid"] == 1
    assert summary["B"]["catch_rate"] == 0 and summary["B"]["partial"] == 1
    with pytest.raises(ValueError, match="duplicate"):
        eval_score.compare([rows[0], rows[0]], tmp_path)
    with pytest.raises(ValueError, match="different recordings"):
        eval_score.compare([rows[0], {**rows[1], "recordings": "edited"}], tmp_path)
    rows.extend(
        [
            grade({**run, "id": "two"}, data, label="B", source="WO01"),
            grade({**run, "id": "three"}, data, label="B", source="F01"),
            grade({**run, "id": "four"}, data, label="B", source="F01"),
        ]
    )
    (pair,) = eval_score.compare(rows, tmp_path)["paired"]
    assert pair["runs"] == ["run-001", "two"]
    assert pair["lost"] == ["run-001"] and pair["new_partials"] == ["two"]
    assert not pair["gained"] and pair["catch_rate_delta"] == -0.5


def test_collection_blinds_judge_and_rescans_before_scoring(run, data, tmp_path, monkeypatch):
    record = tmp_path / "secret"
    record.mkdir()
    write_json(record / "run.json", run)
    monkeypatch.setattr(harness, "collect_campaign", lambda *a, **kw: data)
    collected = harness.collect(record, "before")
    packet = Path(collected["packet"])
    assert not packet.is_relative_to(record)
    assert not any(text in packet.read_text() for text in (run["case"], '"answer"', str(record)))
    assert len(json.loads(packet.read_text())["candidates"]) == 3
    folder = Path(collected["round"])
    data["confirmed"].clear()
    with pytest.raises(ValueError, match="changed"):
        harness.grade(folder, None)
    data.update(void=True, contamination=["transcript"])
    assert harness.grade(folder, None)["status"] == "void"
    assert not packet.parent.exists()
    data.update(void=False, contamination=[])
    assert harness.collect(record, "after")["void"]
    assert harness.grade(record / "after", None)["contamination"] == ["transcript"]


def test_cli_handoff_lifetime_and_forbidden_history(run, data, tmp_path, monkeypatch, capsys):
    record = tmp_path / "record"
    record.mkdir()
    write_json(record / "run.json", run)
    log = tmp_path / "log"
    log.touch()
    monkeypatch.setattr(harness, "collect_campaign", lambda *a, **kw: data)
    harness.main(["collect", str(record), "--transcript", str(log)])
    collected = json.loads(capsys.readouterr().out)
    packet = Path(collected["packet"])
    folder = Path(collected["round"])
    assert packet.parent.parent == harness.HANDOFF_ROOT
    rubric = json.loads(packet.read_text())
    decisions = packet.parent / "decisions.json"
    write_json(decisions, {"reviewer": "Judge", "decisions": dict.fromkeys(rubric["candidates"])})
    harness.main(["score", str(folder), "--judgment", str(decisions)])
    assert json.loads(capsys.readouterr().out)["status"] == "missed"
    assert not packet.parent.exists() and (folder / "packet.json").is_file()
    with pytest.raises(ValueError, match="already been scored"):
        harness.grade(folder, None)
    harness.main(["compare", str(folder), "--out", str(tmp_path / "comparison")])
    assert json.loads(capsys.readouterr().out)["summary"]["baseline"]["missed"] == 1
    monkeypatch.setattr(harness, "HANDOFF_ROOT", tmp_path / "new")
    monkeypatch.setattr(harness, "collect_campaign", collect_campaign)
    campaign = Path(run["play"]["campaign"])
    campaign.mkdir()
    write_json(campaign / "campaign.json", {"source": {"program_sha256": "abc"}})
    log.write_text(f"read {packet}")
    assert harness.collect(record, "after", log)["void"]
    assert json.loads((record / "contamination.json").read_text()) == ["transcript"]
    with pytest.raises(ValueError, match="outside"):
        harness.collect(harness.ROOT / "runs", "refused")


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "abc",
        ["a", "b"],
        ["a", "b", None],
        ["a", "b", " "],
        ["a", "b", "a "],
        ["a", "b", " candidate A"],
    ],
)
def test_bad_candidates_leave_no_package_or_round(tmp_path, run, data, monkeypatch, bad):
    run["decoys"] = bad
    write_json(tmp_path / "run.json", run)
    monkeypatch.setattr(harness, "collect_campaign", lambda *a, **kw: data)
    with pytest.raises(ValueError):
        harness.collect(tmp_path, "pilot")
    assert not (tmp_path / "pilot").exists()
    game = {"decoys": bad}
    case = {"game": "one", "patch": "fix", "defect": run["defect"]}
    write_json(tmp_path / "suite.json", {"games": {"one": game}, "cases": {"x": case}})
    with pytest.raises(ValueError, match="candidate"):
        harness.prepare(tmp_path, "x", tmp_path.parent / "unused")


def test_failed_verification_removes_play_area_and_never_exposes_target(tmp_path, run, monkeypatch):
    suite, root = tmp_path / "private", tmp_path / "stage"
    suite.mkdir()
    game = {
        "repo": str(tmp_path / "repo"),
        "commit": "a" * 40,
        "decoys": run["decoys"],
        "scope": "Start",
    }
    write_json(
        suite / "suite.json", {"games": {"one": game}, "cases": {run["case"]: {"game": "one"}}}
    )
    with pytest.raises(ValueError, match="separate"):
        harness.prepare(suite, run["case"], suite / "plays")
    with pytest.raises(ValueError, match="separate"):
        harness.prepare(suite, run["case"], tmp_path / "repo" / "plays")
    write_json(
        suite / "suite.json",
        {"games": {"one": game}, "cases": {"unpaired": {"game": "one", "patch": "fix"}}},
    )
    with pytest.raises(ValueError, match="both a patch"):
        harness.prepare(suite, "unpaired", root)
    write_json(
        suite / "suite.json", {"games": {"one": game}, "cases": {run["case"]: {"game": "one"}}}
    )

    def build(suite, game, case, workspace, log):
        assert workspace.name.startswith("run-") and run["case"] not in workspace.name
        target = workspace / "target"
        target.mkdir()
        return target

    monkeypatch.setattr(harness, "build_target", build)

    def fail(*args):
        raise ValueError("unverified")

    monkeypatch.setattr(harness, "verify", fail)
    with pytest.raises(ValueError, match="unverified"):
        harness.prepare(suite, run["case"], root)
    assert not list(root.iterdir()) and not list(suite.rglob("run.json"))
    monkeypatch.setattr(harness, "verify", lambda *a: "digest")
    monkeypatch.setattr(harness, "load_game", lambda target: target)
    monkeypatch.setattr(harness, "program_hash", lambda game: "digest")
    report = harness.prepare(suite, run["case"], root)
    assert set(report["play"]) == {"scope", "target", "campaign"}
    assert run["case"] not in json.dumps(report["play"])
    assert Path(report["record"], "run.json").is_file()


@pytest.mark.parametrize("ok", [True, False])
def test_verification_requires_live_replay_and_verifier_success(tmp_path, monkeypatch, ok):
    monkeypatch.setattr(harness.craft, "_has_soundtrack", lambda path: bool(path.stat().st_size))
    session = tmp_path / "verification"
    session.mkdir()
    write_json(tmp_path / "tape.json", [["a:9"], ["wait:5"]])
    protocol = {
        "runtime": {"audio": {"captured": True}},
        "state": "complete",
        "source": {"program_sha256": "digest"},
    }
    write_json(session / "trace.json", protocol)
    (session / "film.mp4").write_bytes(b"film")
    (session / "audio.wav").write_bytes(b"sound")
    commands = []
    monkeypatch.setattr(harness.live, "start_session", lambda *a: {"audio": {"recording": True}})
    monkeypatch.setattr(
        harness.live, "act_session", lambda path, batch, stage: commands.append(batch)
    )
    monkeypatch.setattr(harness.live, "stop_session", lambda path: commands.append("stop"))
    case = {"verify": ["{python}", "-c", f"print({json.dumps({'ok': ok})!r})"]}
    args = (tmp_path, {"inputs": "tape.json"}, case, tmp_path / "target", tmp_path)
    if ok:
        assert harness.verify(*args) == "digest"
    else:
        with pytest.raises(ValueError, match="Verification failed"):
            harness.verify(*args)
    assert commands == [["a:9"], ["wait:5"], "stop"]
    case["verify"] = ["{python}", "-c", "print('[]')"]
    with pytest.raises(ValueError, match="Verification failed"):
        harness.verify(*args)
    (session / "audio.wav").write_bytes(b"")
    with pytest.raises(ValueError, match="Incomplete"):
        harness.verify(*args)


@pytest.mark.parametrize(
    "case", [{"category": "ui"}, {"category": "control", "patch": "x", "defect": "fault"}]
)
def test_category_must_agree_with_control_status(tmp_path, case):
    game = {"scope": "Explore", "decoys": ["a", "b", "c"]}
    write_json(
        tmp_path / "suite.json",
        {"games": {"demo": game}, "cases": {"trial": {"game": "demo", **case}}},
    )
    with pytest.raises(ValueError, match="control category"):
        harness.prepare(tmp_path, "trial", tmp_path / "work")


def test_private_case_overrides_are_used_before_a_blind_handoff(tmp_path, monkeypatch):
    suite = tmp_path / "recipes"
    suite.mkdir()
    game = {
        "repo": str(tmp_path / "repo"),
        "commit": "c" * 40,
        "decoys": ["a", "b", "c"],
        "inputs": "one.json",
        "players": 1,
        "scope": "Solo",
    }
    case = {
        "game": "demo",
        "players": 2,
        "scope": "Try both controllers",
        "inputs": "two.json",
        "decoys": ["d", "e", "f"],
        "category": "control",
        "verify": ["{python}", "-c", "print('{\"ok\":true}')"],
    }
    write_json(suite / "two.json", [["p2=a:10"]])
    write_json(
        suite / "suite.json",
        {"version": 2, "games": {"demo": game}, "cases": {"private-key": case}},
    )
    moves = []

    def start(target, session, *, players):
        assert players == 2
        session.mkdir()
        for name in ("film.mp4", "audio.wav"):
            (session / name).touch()
        write_json(
            session / "trace.json",
            {
                "state": "complete",
                "runtime": {"audio": {"captured": True}},
                "source": {"program_sha256": "same"},
            },
        )
        return {"audio": {"recording": True}}

    monkeypatch.setattr(
        harness, "build_target", lambda suite, game, case, work, log: work / "target"
    )
    monkeypatch.setattr(harness, "load_game", lambda path: path)
    monkeypatch.setattr(harness, "program_hash", lambda game: "same")
    monkeypatch.setattr(harness.craft, "_has_soundtrack", lambda path: True)
    monkeypatch.setattr(harness.live, "start_session", start)
    monkeypatch.setattr(
        harness.live, "act_session", lambda session, batch, stage: moves.append(batch)
    )
    monkeypatch.setattr(harness.live, "stop_session", lambda session: None)
    result = harness.prepare(suite, "private-key", tmp_path / "bundles")
    assert moves == [["p2=a:10"]]
    play = result["play"]
    assert set(play) == {"scope", "target", "campaign", "players"}
    assert play["scope"] == case["scope"] and play["players"] == 2
    assert "private-key" not in json.dumps(play)
    record = json.loads((Path(result["record"]) / "run.json").read_text())
    assert record["decoys"] == case["decoys"] and record["category"] == "control"


def test_operator_tools_are_absent_from_the_player_surface():
    assert not re.search(r"\beval\b|eval_harness|triage", cli.parser().format_help().lower())
    assert all(
        "eval" not in tool["name"].lower() and "triage" not in tool["name"].lower()
        for tool in mcp_server.TOOLS
    )
