import json
import signal
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image

import cli
from playtester.game import Step
from playtester.review import load_trace
from playtester.session import program_hash, write_json


def test_termination_cause_survives_into_partial_trial(tmp_path, game, monkeypatch):
    class Stopped:
        def step(self, command, boot=False):
            cli.terminate(signal.SIGTERM, None)

    @contextmanager
    def start(*args):
        yield Stopped()

    monkeypatch.setattr(cli, "load", lambda name, args: game)
    monkeypatch.setattr("playtester.session.launch", start)
    out = tmp_path / "stopped"
    with pytest.raises(KeyboardInterrupt, match="SIGTERM"):
        cli.main(["run", "fake", "--mode", "idle", "--steps", "2", "--out", str(out)])
    trial = load_trace(out / "fake", allow_unstarted=True)
    assert trial["state"] == "interrupted" and trial["error"] == "Received SIGTERM"
    assert "Received SIGTERM" in (out / "fake" / "report.html").read_text()


def test_schedule_repeats_increment_seed(game):
    args = cli.parser().parse_args(["run", "fake", "--mode", "discover", "--repeat", "2"])
    cases = list(cli.schedule([game], args))
    assert [(mode, seed, str(path)) for _, mode, seed, path in cases] == [
        ("discover", 83, "trial-01/fake"),
        ("discover", 84, "trial-02/fake"),
    ]


def test_source_id_excludes_gdignore_subdirectories(game):
    start = program_hash(game)
    ignored = game.app_root / "captures"
    ignored.mkdir()
    (ignored / ".gdignore").touch()
    (ignored / "unrelated.bin").write_text("ignored capture data")
    assert program_hash(game) == start


@pytest.mark.parametrize("prior_state", ["interrupted", "running"])
def test_batch_resume_and_partial_run(tmp_path, monkeypatch, game, prior_state):
    started = []

    class FakeRenderer:
        def step(self, command: Step, boot=False):
            return Image.new("RGB", (960, 540), "green" if command.keys else "navy")

    @contextmanager
    def start(game, directory):
        started.append(directory)
        yield FakeRenderer()

    monkeypatch.setattr(cli, "load", lambda name, args: game)
    monkeypatch.setattr("playtester.session.launch", start)
    monkeypatch.setattr(
        "playtester.session.decide", lambda *args: (Step.parse("x:10"), "play", "Go")
    )
    folder = tmp_path / "experiment"
    args = [
        "run",
        "fake",
        "--mode",
        "discover",
        "--repeat",
        "2",
        "--steps",
        "3",
        "--out",
        str(folder),
        "--no-review",
    ]
    assert cli.main(args) == 0
    assert [p.relative_to(folder) for p in started] == [
        Path("trial-01/fake"),
        Path("trial-02/fake"),
    ]
    assert (folder / "index.html").exists()
    with pytest.raises(FileExistsError):
        cli.main(args)
    assert cli.main([*args, "--resume"]) == 0
    assert len(started) == 2
    with pytest.raises(ValueError, match="changed"):
        cli.main([*args, "--resume", "--seed", "6"])
    with monkeypatch.context() as env:
        env.setenv("PLAYTEST_VIRTUAL_CLOCK", "0")
        with pytest.raises(ValueError, match="changed"):
            cli.main([*args, "--resume"])
    bad = folder / "trial-02/fake"
    trial = load_trace(bad)
    trial["state"] = prior_state
    write_json(bad / "trace.json", trial)
    assert cli.main([*args, "--resume"]) == 0
    assert len(started) == 3
    assert started[-1].name == "fake-attempt-02"
    prior = load_trace(bad)
    assert prior["state"] == "interrupted"
    assert prior["frames"] == trial["frames"]
    if prior_state == "running":
        assert "Previous process exited" in prior["error"]
    assert load_trace(started[-1])["state"] == "complete"
    assert cli.main([*args, "--resume"]) == 0
    assert len(started) == 3
    study = json.loads((folder / "study.json").read_text())
    assert sum(s["interrupted"] for s in study) == 1
    assert study[0]["recordings"] == ["trial-01/fake", "trial-02/fake-attempt-02", "trial-02/fake"]


def test_startup_failure_has_a_report_but_no_player_outcome(tmp_path, game, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda name, args: game)

    def fail(game, folder):
        (folder / "game.log").write_text("Couchmix launch started")
        raise TimeoutError("Waiting for <P1>")

    monkeypatch.setattr("playtester.session.launch", fail)
    batch = tmp_path / "timeout"
    folder = batch / "fake"
    assert cli.main(["run", "fake", "--mode", "idle", "--steps", "2", "--out", str(batch)]) == 1
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["controller"] is None and not summary["outcomes"]
    assert summary["startup_error"] == "Waiting for <P1>"
    report = (folder / "report.html").read_text()
    assert 'href="game.log"' in report and "Waiting for &lt;P1&gt;" in report
    assert "Startup interrupted before the first screen" in (batch / "index.html").read_text()
    group = json.loads((batch / "study.json").read_text())[0]
    assert group["total"] == group["interrupted"] == 1
    assert all(not any(counts.values()) for counts in group["checks"].values())
    assert not (folder / "blind.html").exists()
    with pytest.raises(ValueError, match="No usable frames"):
        load_trace(folder)
    t = json.loads((folder / "trace.json").read_text())
    t["state"] = "complete"
    write_json(folder / "trace.json", t)
    with pytest.raises(ValueError, match="No usable frames"):
        load_trace(folder, allow_unstarted=True)


def test_no_implicit_resume_or_wrong_options(tmp_path, game, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda name, args: game)
    with pytest.raises(ValueError, match="batch.json"):
        cli.main(["run", "fake", "--out", str(tmp_path), "--resume"])
    with pytest.raises(ValueError, match="controls"):
        cli.main(["run", "fake", "--mode", "guided"])
    with pytest.raises(ValueError, match="distinct"):
        cli.main(["run", "fake", "fake"])


def test_equal_time_replacements_have_a_single_effect(game, trial_factory):
    from playtester.sweep import alternatives

    trial = load_trace(trial_factory())
    variants = alternatives(trial, game, 3, ["x:5:25", "wait:30", "left:30"])
    assert [label for label, _ in variants] == ["option-01", "option-02", "option-03"]
    for _, version in variants:
        assert Step.parse(version["frames"][3]["input"]).ticks == 30
        assert [
            v["id"] for v, old in zip(version["frames"], trial["frames"], strict=True) if v != old
        ] == [3]
    with pytest.raises(ValueError, match="30 ticks"):
        alternatives(trial, game, 3, ["x:25", "wait:30"])
    with pytest.raises(ValueError, match="controller"):
        alternatives(trial, game, 3, ["w:30", "wait:30"])
    with pytest.raises(ValueError, match="distinct"):
        alternatives(trial, game, 3, ["x:30:0", "x:30"])


def test_saved_rules_keep_previous_analysis(game, trial_factory, tmp_path, read):
    from playtester.anchors import rule_id, snapshot_rules, teach
    from playtester.report import render

    p = trial_factory(with_review=False)
    old = tmp_path / "first"
    old.mkdir()
    saved = tmp_path / "saved"
    teach(p, "start", 2, [0, 0, 100, 60], "seen", "Opening", base=old)
    snapshot_rules([game], saved, old)
    assert rule_id("fake", saved) == rule_id("fake", old)
    (old / "fake.anchors.json").unlink()
    assert rule_id("fake", saved) != rule_id("fake", old)
    assert render(p, old)[1] is None
    assert render(p, saved)[1]["checks"]["start"]["result"] == "seen"
    assert read(p / "summary.json")["rules_sha256"] == rule_id("fake", saved)
    assert cli.main(["report", str(p), "--rules", str(saved)]) == 0


def test_in_batch_program_change_is_reported(tmp_path, trial_factory):
    from playtester.report import index

    trial_factory()
    write_json(
        tmp_path / "batch.json",
        {"games": [{"profile": {"slug": "fake"}, "source": {"revision": "new"}}]},
    )
    index(tmp_path)
    assert "between planning and launch" in (tmp_path / "index.html").read_text()


def test_next_move_extends_a_recording_without_editing_it(
    tmp_path, game, trial_factory, monkeypatch
):
    from playtester.sweep import alternatives

    original = trial_factory()
    before = load_trace(original)
    options = alternatives(before, game, None, ["left:42", "right:32:10"])
    for _, choice in options:
        assert choice["frames"][:-1] == before["frames"]
    assert options[0][1]["frames"][-1]["input"] == "left:42"
    with pytest.raises(ValueError, match="42 ticks"):
        alternatives(before, game, None, ["left:42", "right:43"])

    class Fixture:
        def step(self, command, boot=False):
            return Image.new("RGB", (960, 540), "blue" if "left" in command.keys else "green")

    @contextmanager
    def start(*args):
        yield Fixture()

    monkeypatch.setattr(cli, "load_for_trace", lambda *args: game)
    monkeypatch.setattr("playtester.session.launch", start)
    out = tmp_path / "next"
    args = ["sweep", str(original), "--next", "--out", str(out)]
    with pytest.raises(ValueError, match="--commands"):
        cli.main([*args, "--holds", "4", "10"])
    assert cli.main([*args, "--commands", "left:42", "right:42"]) == 0
    study = json.loads((out / "sweep.json").read_text())
    assert study["move"] == len(before["frames"]) and study["original"] is None
    assert "next move" in (out / "index.html").read_text()
    assert load_trace(original) == before
    for i, key in enumerate(("left", "right"), 1):
        t = load_trace(out / f"option-{i:02}")
        assert t["frames"][-1]["input"] == f"{key}:42"
        assert t["frames"][-1]["ticks"] == before["frames"][-1]["ticks"] + 42
