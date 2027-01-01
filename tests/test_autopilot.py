"""Exercise the actual CLI, process boundaries, checkpoints and campaign gate on synthetic data."""

import json
import shlex
import sys
from pathlib import Path

import pytest

import cli
from playtester import autopilot, briefing, film, goals, mcp_server, state, watcher

# This trusted test wrapper is allowed to write synthetic campaign ledgers. Deployed model
# adapters have no direct write access, only their role's MCP tools.
_FAKE = r"""
import json, os, shutil, sys
from pathlib import Path

tools, fixture, control = map(Path, sys.argv[1:])
sys.path.insert(0, str(tools))
from playtester import craft, goals, scope, state, verdicts
prompt = sys.stdin.read()
config = os.environ.get("PLAYTEST_MCP_CONFIG")
if not config:
    assert "campaign.json" not in prompt and str(control) not in prompt
    assert not any(k.startswith("PLAYTEST_") for k in os.environ)
    assert Path("packet.md").exists() and Path("clip-01.mp4").exists()
    assert Path.cwd().stat().st_mode & 0o077 == 0
    rows = [dict(clip="clip-01.mp4", kind="visual", start_s=31/12, end_s=33/12,
                 confidence="high", summary="Bright flash"),
            dict(clip="clip-01.mp4", kind="audio", start_s=6.75, end_s=7.15,
                 confidence="medium", summary="The tone stops")]
    if control.exists():
        rows = rows[:1]
    control.touch()
    Path("observations.json").write_text(json.dumps(rows))
    sys.exit()
args = json.loads(Path(config).read_text())["mcpServers"]["couchmix-playtest"]["args"]
camp, role = Path(args[2]), args[4]
assert not Path.cwd().is_relative_to(camp)
if role == "blind-player":
    assert not state.blind_ended(camp, state.load(camp, "campaign", {}))
    if "Check outstanding watch" in prompt:
        assert state.load(camp, "watch", {})["observations"]
    else:
        shutil.copytree(fixture, camp/"sessions"/"run")
        goals.close(camp, "G01", "reached", at=["run:3"])
        goals.close(camp, "G02", "reached", at=["run:7"], reason="Unlocked the blue switch")
elif role == "player":
    assert state.load(camp, "campaign", {})["phase"] == "critique"
    if "reopened goals" in prompt:
        goals.close(camp, "G02", "reached", at=["run:6"], reason="Reached with stronger evidence")
    else:
        craft.look(camp, "world", "Checked the switch", at=["run:5"], images=["sessions/run/screens/004.jpg"])
    scope.audit(camp, at=["run:8"], reason="Checked against requested room", absent={})
else:
    assert role == "reviewer" and "# Review packet" in prompt
    first = not state.load(camp, "reviews", [])
    for row in verdicts.waiting(camp):
        if row not in verdicts.waiting(camp):
            continue
        answer = "refuted" if first and row["id"] == "G02" else "upheld"
        verdicts.submit(camp, row["id"], answer, relation="fresh-agent",
                       reviewer="test", checked="Screens and strip", reason="Checked movement")
print(json.dumps({"ok": True, "role": role}))
"""


def args(game, tmp_path):
    return ["campaign", "autopilot", str(game.repo), "--out", str(tmp_path / "round")]


@pytest.mark.parametrize("stop", [None, "timed_out", "refuted", "incomplete"])
def test_cmd_game_to_report(game, trial_factory, tmp_path, monkeypatch, capsys, stop):
    fixture = trial_factory("fixture", source="live", total=22, with_review=False)
    (fixture / "film.mp4").write_bytes(b"video")
    monkeypatch.setattr(film, "_ffmpeg", lambda _, out: out.write_bytes(b"canary"))
    monkeypatch.setattr(film, "has_audio", lambda _: True)
    monkeypatch.setattr(film, "cut", lambda *a, **k: a[3].write_bytes(b"clip"))
    monkeypatch.setattr(film, "strip", lambda *a, **k: a[3].write_bytes(b"strip"))
    monkeypatch.setattr(watcher, "_check_media", lambda *a, **k: True)
    control = tmp_path / "viewed"
    cmd = shlex.join(
        [
            sys.executable,
            "-c",
            _FAKE,
            str(Path(__file__).resolve().parents[1]),
            str(fixture),
            str(control),
        ]
    )
    words = args(game, tmp_path) + ["--room", "7"]
    for actor in ("player", "reviewer", "watcher"):
        words.extend([f"--{actor}-runner", "cmd", f"--{actor}-cmd", cmd])
    run = autopilot._Pilot.actor

    def interrupt(self, stage, packet=""):
        if stage == "review":
            if stop == "timed_out":
                return autopilot.runners.StageResult(False, None, 0.2, "", None, "timed out")
            if stop == "incomplete":
                return autopilot.runners.StageResult(True, 0, 0.2, "", None, "exit 0")
            run(self, stage, packet)
            raise KeyboardInterrupt
        return run(self, stage, packet)

    if stop:
        with monkeypatch.context() as patch:
            patch.setattr(autopilot._Pilot, "actor", interrupt)
            if stop in ("timed_out", "incomplete"):
                assert cli.main(words) == 1
                assert (
                    state.load(tmp_path / "round.autopilot", "autopilot", {})["stage"] == "review"
                )
            else:
                with pytest.raises(KeyboardInterrupt):
                    cli.main(words)
        capsys.readouterr()
        words.append("--resume")
    code = cli.main(words)
    result = json.loads(capsys.readouterr().out)
    directory = Path(result["state_dir"])
    data = json.loads((directory / "autopilot.json").read_text())
    for row in data["history"]:
        assert row["ok"], Path(row["log_path"]).read_text()
    assert [r["stage"] for r in data["history"]] == [
        "blind_play",
        "canary",
        "watch",
        "followup",
        "critique",
        "review",
        "fixup",
        "rereview",
    ]
    assert code == 0 and result["done"]
    camp = tmp_path / "round"
    assert briefing.gate(camp)["done"] and state.load(camp, "campaign", {})["phase"] == "done"
    assert not (camp / "autopilot.json").exists()
    assert Path(result["summary_md"]).exists() and Path(result["index_html"]).exists()
    assert cli.main([*words, "--resume"]) == 0
    assert len(list((directory / "stages").iterdir())) == 8
    goals.close(camp, "G02", "open")
    with pytest.raises(ValueError, match="changed after completion"):
        cli.main([*words, "--resume"])


def test_dry_run_selectors_no_writes(game, tmp_path, capsys):
    words = args(game, tmp_path)
    for selection in (
        ["--levels", "1,4,5"],
        ["--room", "7"],
        ["--mission", "Dock"],
        ["--count", "4"],
        ["--scope", "full"],
    ):
        assert cli.main([*words, *selection, "--dry-run"]) == 0
        assert json.loads(capsys.readouterr().out)["scope"] == (
            "full" if "full" in selection else "targeted"
        )
    assert not (tmp_path / "round").exists()
    assert not (tmp_path / "round.autopilot").exists()
    assert cli.main(["campaign", "autopilot", "--repo", *words[2:], "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["scope"] == "full"
    with pytest.raises(ValueError):
        cli.main([*words, "--state-dir", str(tmp_path / "round" / "logs")])
    with pytest.raises(ValueError):
        cli.main([*words, "--max-wall-minutes", "nan"])


def test_interrupt_resume_and_exhaustion(game, tmp_path, monkeypatch, capsys):
    words = [
        *args(game, tmp_path),
        "--room",
        "7",
        "--skip-watch",
        "--player-runner",
        "cmd",
        "--player-cmd",
        "false",
        "--max-slices",
        "2",
    ]
    stops = []
    monkeypatch.setattr(autopilot.autopilot_cleanup, "stop_sessions", stops.append)

    def signal(*a, **kw):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(autopilot.runners, "run", signal)
        with pytest.raises(KeyboardInterrupt):
            cli.main(words)
    assert len(stops) >= 2
    resume = [*args(game, tmp_path), "--resume"]
    with pytest.raises(ValueError, match="cmd requires"):
        cli.main(resume)
    assert cli.main([*resume, "--dry-run", "--player-cmd", "false"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["watcher"] is None and plan["player"] == "cmd/default"
    with pytest.raises(ValueError, match="scope"):
        cli.main([*words, "--resume", "--room", "8"])
    assert cli.main([*resume, "--player-cmd", "false"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["missing"] and result["failures"] == ["blind_play"] * 2
    assert len(list((tmp_path / "round.autopilot/stages").iterdir())) == 3
    assert state.load(tmp_path / "round", "campaign", {})["phase"] == "stopped-early"
    game.entry.write_text("Changed game")
    with pytest.raises(ValueError, match="mismatch"):
        cli.main([*words, "--resume"])


def test_autopilot_is_never_an_mcp_command():
    with pytest.raises(ValueError, match="invalid choice"):
        mcp_server.dispatch_tool("campaign_command", {"args": ["autopilot", "game"]})


def test_finished_partial_resume_preserves_checkpoint_and_report(tmp_path, game):
    words = args(game, tmp_path)
    assert cli.main([*words, "--max-wall-minutes", "1e-12"]) == 1
    checkpoint = tmp_path / "round.autopilot/autopilot.json"
    data = json.loads(checkpoint.read_text())
    data["stage"] = "finish"
    checkpoint.write_text(json.dumps(data))

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(ValueError, match="campaign next"):
        cli.main([*words, "--resume", "--max-wall-minutes", "1"])
    assert snapshot() == before


def test_no_watch_or_critique_before_blind_gate(game, tmp_path, trial_factory, monkeypatch):
    words = [*args(game, tmp_path), "--max-slices", "1"]

    def play(self, stage, packet=""):
        assert stage == "blind_play"
        trial_factory("round/sessions/run", source="live", total=3, with_review=False)
        return autopilot.runners.StageResult(True, 0, 1, "", None, "exit 0")

    monkeypatch.setattr(autopilot._Pilot, "actor", play)
    monkeypatch.setattr(autopilot._Pilot, "watch", lambda self: pytest.fail("Premature watch"))
    for options in ([], ["--resume"]):
        assert cli.main([*words, *options]) == 1
        data = state.load(tmp_path / "round.autopilot", "autopilot", {})
        assert data["stage"] == "blind_play" and data["slices"] == 1
        assert "watch_start" not in data


def test_init_failure_and_cleanup_failure(game, tmp_path, monkeypatch):
    words = args(game, tmp_path)

    def fail(*a, **kw):
        raise RuntimeError("Init failed")

    with monkeypatch.context() as patch:
        patch.setattr(autopilot.campaign, "init_campaign", fail)
        with pytest.raises(RuntimeError, match="Init failed"):
            cli.main(words)
    assert not list((tmp_path / "round.autopilot").iterdir())
    calls = []

    def cleanup(camp):
        calls.append(camp)
        raise RuntimeError("Shutdown failed")

    monkeypatch.setattr(autopilot.autopilot_cleanup, "stop_sessions", cleanup)
    with pytest.raises(RuntimeError, match="Shutdown failed"):
        cli.main(words)
    assert calls == [tmp_path / "round"]


def test_independence_considers_earlier_players_and_implicit_models(tmp_path):
    runner = autopilot.runners.Runner
    args = cli.parser().parse_args(
        ["campaign", "autopilot", "demo", "--out", "out", "--max-wall-minutes", "1"]
    )
    data = {"elapsed": 0}
    pilot = autopilot._Pilot(args, tmp_path, tmp_path, data, runner("claude"), None, None)
    assert pilot.relation(runner("claude", "A")) == "fresh-agent"
    data["players_used"] = {"claude/A": ["claude", "A"], "claude/B": ["claude", "B"]}
    assert pilot.relation(runner("claude", "A")) == "fresh-agent"
    assert pilot.relation(runner("claude")) == "fresh-agent"
    assert pilot.relation(runner("claude", "C")) == "other-model"


def test_failed_calibration_is_disclosed_and_cached_per_viewer(monkeypatch, tmp_path):
    viewer = autopilot.runners.Runner("agy", model="test")
    actor = autopilot.runners.Runner("claude")
    data = {"canaries": {}, "elapsed": 0, "stage": "watch"}
    args = cli.parser().parse_args(
        ["campaign", "autopilot", "demo", "--out", "out", "--max-wall-minutes", "1"]
    )
    log = []

    def fail(run):
        log.append(1)
        raise ValueError("No audio")

    monkeypatch.setattr(autopilot.film, "calibrate", fail)
    monkeypatch.setattr(autopilot.film, "watch", lambda *a, **k: pytest.fail("Uncalibrated viewer"))
    with autopilot.paths.locked(tmp_path / "private", resume=False):
        pilot = autopilot._Pilot(
            args, tmp_path / "camp", tmp_path / "private", data, actor, actor, viewer
        )

        def expired(run):
            raise TimeoutError("Wall budget exhausted")

        with monkeypatch.context() as patch:
            patch.setattr(autopilot.film, "calibrate", expired)
            with pytest.raises(TimeoutError, match="Wall budget"):
                pilot.watch()
        assert data["stage"] == "watch" and data["canaries"] == {}
        assert pilot.watch() == "critique" and "No audio" in data["watch"]
        assert pilot.watch() == "critique" and "skipped" in data["watch"]
        assert log == [1]
        pilot.watcher = autopilot.runners.Runner("agy", model="second")
        assert pilot.watch() == "critique" and log == [1, 1]
        pilot.watcher = autopilot.runners.Runner("agy", model="second", effort="xhigh")
        assert pilot.watch() == "critique" and len(log) == 3
        for command in ("first-wrapper", "second-wrapper"):
            pilot.watcher = autopilot.runners.Runner("cmd", command=command)
            assert pilot.watch() == "critique"
        assert len(log) == 5 and "wrapper" not in json.dumps(data)


def test_wall_limit_prevents_launch_then_resume_retains_scope(game, tmp_path, monkeypatch, capsys):
    words = [
        *args(game, tmp_path),
        "--count",
        "2",
        "--skip-watch",
        "--max-wall-minutes",
        "1e-12",
        "--player-runner",
        "cmd",
        "--player-cmd",
        "false",
        "--max-slices",
        "1",
    ]
    with monkeypatch.context() as patch:
        patch.setattr(autopilot.runners, "run", lambda *a, **k: pytest.fail("Over budget"))
        assert cli.main(words) == 1
    partial = json.loads(capsys.readouterr().out)
    assert partial["missing"] and partial["slices"] == 0
    assert "wall budget" in state.load(tmp_path / "round", "campaign", {})["stopped"]["reason"]
    assert (
        cli.main(
            [*args(game, tmp_path), "--resume", "--max-wall-minutes", "1", "--player-cmd", "false"]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["slices"] == 1
    assert state.load(tmp_path / "round", "campaign", {})["scope"] == "targeted"


def test_resume_does_not_resubmit_a_committed_film_pass(tmp_path):
    camp = tmp_path / "camp"
    camp.mkdir()
    (camp / "watch.json").write_text(
        json.dumps(
            {"passes": [{"id": "W01", "status": "submitted"}], "observations": [{"pass_id": "W01"}]}
        )
    )
    args = cli.parser().parse_args(
        ["campaign", "autopilot", "demo", "--out", "out", "--max-wall-minutes", "1"]
    )
    data = {"elapsed": 0, "watch_start": 0}
    pilot = autopilot._Pilot(args, camp, tmp_path / "private", data, None, None, None)
    assert pilot.watch() == "followup" and data["watch"] == "submitted 1 observations"


def test_unfinished_work_gets_one_repair_round(tmp_path, game):
    camp = tmp_path / "incomplete"
    autopilot.campaign.init_campaign(game.repo, camp, rooms=["7"])
    args = cli.parser().parse_args(
        ["campaign", "autopilot", "demo", "--out", "out", "--max-wall-minutes", "1"]
    )
    with autopilot.paths.locked(tmp_path / "private", resume=False):
        pilot = autopilot._Pilot(args, camp, tmp_path / "private", {"elapsed": 0}, None, None, None)
        assert pilot.review("review") == "fixup"
        assert pilot.review("rereview") == "finish"
