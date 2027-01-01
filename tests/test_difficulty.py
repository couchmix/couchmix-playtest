"""Batch timing experiments should never change the campaign's real play."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from PIL import Image

import cli
from playtester import campaign, difficulty, session, state
from playtester.mcp_server import dispatch_tool

BOX = (205, 55, 235, 75)


@pytest.fixture
def camp(tmp_path, trial_factory, game, monkeypatch):
    folder = tmp_path / "camp"
    campaign.init_campaign(game.repo, folder, focus=["Reach the gate"])
    live = trial_factory("camp/sessions/win", total=4, source="live", with_review=False)
    trace = state.load(live, "trace", {})
    trace.update(runtime={}, source={"program_sha256": session.program_hash(game)})
    session.write_json(live / "trace.json", trace)
    state.save(
        folder,
        "attempts",
        [
            {"id": "A01", "session": "win", "start": 0, "end": 3, "outcome": "win"},
            {"id": "A02", "session": "win", "start": 0, "end": 3, "outcome": "loss"},
        ],
    )
    monkeypatch.setattr(difficulty, "load_game", lambda *a, **kw: game)
    monkeypatch.delenv("PLAYTEST_VIRTUAL_CLOCK", raising=False)
    return folder


def test_stratified_seeds_and_intervals():
    schedule = difficulty._schedule([2, 4, 6], 10, 10, 42)
    assert schedule == difficulty._schedule([2, 4, 6], 10, 10, 42)
    assert schedule != difficulty._schedule([2, 4, 6], 10, 10, 43)
    assert len({seed for _, _, seed in schedule}) == 40
    sizes = [k for _, k, _ in schedule]
    assert sorted(sizes) == [0] * 10 + [2] * 10 + [4] * 10 + [6] * 10
    assert all(sizes[i : i + 4].count(0) == 1 for i in range(0, 40, 4))
    assert difficulty._wilson(0, 6) == pytest.approx([0, 0.390334288])
    assert difficulty._wilson(6, 6) == pytest.approx([0.609665712, 1])
    assert difficulty._wilson(12, 20) == pytest.approx([0.3865815, 0.7811935])


@pytest.mark.parametrize(
    ("slow", "timeouts", "contended"), [(5, 0, False), (6, 0, True), (0, 1, True), (None, 0, True)]
)
def test_frame_contention(slow, timeouts, contended):
    # The last bucket below the threshold is still fast enough.
    buckets = [] if slow is None else [0, 0, 0, 0, 100 - slow, slow, 0, 0, 0, 0]
    perf = difficulty._performance(
        {
            "runtime": {
                "frame_summary": {"active_frames": 100, "active_ms": 2000, "dt_buckets": buckets},
                "virtual_clock": {"stop_timeouts": timeouts},
            },
            "frames": [],
        }
    )
    assert perf["active_fps"] == 50
    assert perf["contended"] is contended


@pytest.mark.parametrize(
    ("options", "match"),
    [
        ({"baseline": 4}, "baseline"),
        ({"trials": 0}, "trial"),
        ({"ladder": [2, 2]}, "distinct"),
        ({"workers": 0}, "worker"),
        ({"grace_seconds": float("nan")}, "finite"),
        ({"max_prefix_seconds": -1}, "finite"),
        ({"window": (1, 4)}, "window"),
        ({"window": (1, 2), "max_prefix_seconds": 0.1}, "near a save"),
        ({"attempt": "A02"}, "winning"),
        ({"start": 0}, "Choose"),
        ({"attempt": None, "session": "win", "start": 0}, "--to"),
        ({"success_box": (0, 0, 1200, 900)}, "inside"),
        ({"loss_boxes": ["hp=0,0,10,10", "hp=1,1,2,2"]}, "distinct name"),
    ],
)
def test_preflight_runs_nothing(camp, options, match):
    with pytest.raises(ValueError, match=match):
        difficulty.run(camp, **{"attempt": "A01", "success_box": BOX, **options})
    assert not (camp / "difficulty").exists()


@pytest.mark.parametrize("window", [None, (1, 2)])
def test_console_event_rejected_before_control_or_baselines(camp, monkeypatch, window):
    folder = camp / "sessions/win"
    trace = state.read_trace(camp, "win")
    trace["frames"][2].update(
        source="lifecycle", lifecycle={"op": "suspend"}, input="wait:12", ticks=42
    )
    trace["frames"][3]["ticks"] = 72
    session.write_json(folder / "trace.json", trace)
    monkeypatch.setattr(difficulty, "_trial", lambda *a, **kw: pytest.fail("Launched a trial"))
    with pytest.raises(ValueError, match="without console events"):
        difficulty.run(camp, attempt="A01", success_box=BOX, window=window)
    assert not (camp / "difficulty").exists()


def test_changed_game_and_disabled_clock_rejected(camp, game, monkeypatch):
    monkeypatch.setenv("PLAYTEST_VIRTUAL_CLOCK", "0")
    with pytest.raises(ValueError, match="virtual clock"):
        difficulty.run(camp, attempt="A01", success_box=BOX)
    game.entry.write_text("updated")
    with pytest.raises(ValueError, match="build differs"):
        difficulty.run(camp, attempt="A01", success_box=BOX)


def test_bad_control_aborts_before_ladder(camp, monkeypatch, capsys):
    calls = []

    def trial(folder, game, replay, **kwargs):
        assert "7 replays" in capsys.readouterr().err
        calls.append(folder.name)
        assert [f["input"] for f in replay["frames"]] == [
            None,
            "right:20:10",
            "wait:20:10",
            "wait:20:10",
            "wait:180",
        ]
        folder.mkdir()
        return {"success": True}

    monkeypatch.setattr(difficulty, "_trial", trial)
    with pytest.raises(ValueError, match="tighter --success-box"):
        difficulty.run(
            camp,
            session="win",
            start=1,
            end=3,
            success_box=BOX,
            window=(2, 3),
            ladder=[2],
            baseline=5,
            trials=1,
            max_prefix_seconds=0,
            allow_long_prefix=True,
        )
    assert calls == ["control"]
    assert not list((camp / "difficulty").iterdir())
    assert not (camp / "difficulty.json").exists()


def test_replay_records_offline_film_even_without_sample_rows(game, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "replay"
    trace = {
        "game": game.serializable(),
        "source": {},
        "ticks_per_second": 60,
        "frames": [{"input": None}, {"input": "right:20:10"}],
    }
    picture = Image.new("RGB", (960, 540), "blue")

    class Renderer:
        def step(self, action, *, boot):
            assert boot
            return picture

        def start_film(self, path):
            assert path == folder
            self.film = SimpleNamespace(error=None, samples=list)

        def batch(self, actions, *, step_id, tick, watching):
            assert not watching and step_id == 1 and tick == 0
            return picture, [SimpleNamespace(action=actions[0], seconds=0.5, readbacks=[])]

    def launch(game, directory, *, no_audio):
        assert no_audio
        return nullcontext(Renderer())

    monkeypatch.setattr(session, "launch", launch)
    replay = session.run(
        game, folder, "replay", replay=trace, quiet=True, no_audio=True, record_film=True
    )
    assert replay["frames"][-1]["ticks"] == 30
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(("wins", "status"), [(3, "non-deterministic"), (4, "measured")])
def test_baseline_gates_interpretation_and_preserves_evidence(camp, monkeypatch, wins, status):
    schedule = difficulty._schedule([2], 3, 5, 42)
    victors = [name for name, k, _ in schedule if k == 0][:wins]
    calls = []

    def replay(game, folder, mode, *, replay, **opts):
        assert opts == {"record_film": True, "no_audio": True, "quiet": True}
        assert mode == "replay"
        calls.append(folder.name)
        folder.mkdir()
        return {
            **replay,
            "runtime": {"virtual_clock": {"enabled": True}},
        }

    def spots(trials, **opts):
        assert wins == 4 and len(trials) == 8
        assert opts["loss_boxes"][0].only == "darker"
        opts["out"].touch()
        return [{"tick": 50, "count": 1, "label": "hp"}]

    monkeypatch.setattr(session, "run", replay)
    monkeypatch.setattr(
        difficulty.difficulty_eval,
        "measure",
        lambda folder, *a, **kw: {"success": folder.name in victors},
    )
    monkeypatch.setattr(difficulty.difficulty_eval, "hotspots", spots)
    result = difficulty.run(
        camp,
        attempt="a01",
        success_box=BOX,
        ladder=[2],
        trials=3,
        workers=2,
        baseline=5,
        keep_runs=wins == 3,
        loss_boxes=["hp=5,5,90,20:darker"],
    )
    row = result["study"]
    assert calls[0] == "control" and len(calls) == 9
    assert row["status"] == status
    assert row["baseline"]["wins"] == wins
    assert row["attempt"] == "A01"
    assert row["sheet"] == ("difficulty/D01/hotspots.png" if wins == 4 else None)
    dest = camp / "difficulty/D01"
    assert (dest / "runs").exists() == (wins == 3)
    assert [r["id"] for r in state.load(dest, "trials", [])] == [
        "control",
        *(s[0] for s in schedule),
    ]
    assert [p.name for p in (camp / "sessions").iterdir()] == ["win"]
    assert difficulty.listing(camp)["studies"] == [row]
    difficulty.remove(camp, "D01", "Box looked too broad")
    assert not difficulty.listing(camp)["studies"]
    assert state.load(camp, "difficulty", [])[0]["removed"] == "Box looked too broad"


def test_abort_leaves_no_partial_result(camp, monkeypatch):
    def fail(folder, *a, **kw):
        folder.mkdir()
        if folder.name == "control":
            return {"success": False}
        raise RuntimeError("lost runtime")

    monkeypatch.setattr(difficulty, "_trial", fail)
    with pytest.raises(RuntimeError, match="lost runtime"):
        difficulty.run(camp, attempt="A01", success_box=BOX, trials=1, baseline=5)
    assert not list((camp / "difficulty").iterdir())
    assert difficulty.listing(camp)["studies"] == []


def test_campaign_cli_and_mcp_use_the_same_parameters(camp, monkeypatch, capsys):
    def fake(folder, **kwargs):
        assert folder == camp
        return kwargs

    monkeypatch.setattr(difficulty, "run", fake)
    args = [
        "difficulty",
        str(camp),
        "run",
        "--session",
        "win",
        "--from",
        "0",
        "--to",
        "3",
        "--success-box",
        *map(str, BOX),
        "--window",
        "1",
        "2",
        "--mode",
        "release",
        "--loss-box",
        "hp=5,5,90,20:darker",
        "--ladder",
        "2",
        "7",
        "--keep-runs",
    ]
    assert cli.main(["campaign", *args]) == 0
    data = json.loads(capsys.readouterr().out)
    assert dispatch_tool("campaign_command", {"args": args}) == data
    assert data["window"] == [1, 2] and data["mode"] == "release"
    assert data["baseline"] == data["trials"] == 10 and data["ladder"] == [2, 7]
    assert data["loss_boxes"] == ["hp=5,5,90,20:darker"]
    assert dispatch_tool("campaign_command", {"args": [*args[:2], "list"]})["studies"] == []


@pytest.mark.parametrize("change", ["session", "attempt"])
def test_replaced_source_during_batch_cannot_receive_results(camp, change, tmp_path):
    info, trace, _ = difficulty._source(camp, "A01", None, None, None)
    if change == "session":
        trace["seed"] += 1
        session.write_json(camp / "sessions/win/trace.json", trace)
    else:
        attempts = state.load(camp, "attempts", [])
        attempts[0]["end"] -= 1
        state.save(camp, "attempts", attempts)
    stage = tmp_path / "staged"
    stage.mkdir()
    with pytest.raises(ValueError, match=f"Source {change} changed"):
        difficulty._publish(camp, stage, info)
    assert stage.exists() and not difficulty.listing(camp)["studies"]


def test_wrong_input_with_same_duration_is_not_a_loss(camp, game, monkeypatch):
    info, trace, ref = difficulty._source(camp, "A01", None, None, None)
    info["grace_ticks"] = 0
    wrong = state.read_trace(camp, "win")
    wrong["runtime"]["virtual_clock"] = {"enabled": True}
    wrong["frames"][1]["input"] = "wait:30"
    monkeypatch.setattr(session, "run", lambda *a, **kw: wrong)
    with pytest.raises(RuntimeError, match="planned inputs"):
        difficulty._trial(camp / "trial", game, trace, reference=ref, boxes=[], info=info)


def test_invalid_mode_precedes_estimate_and_output(camp, capsys):
    with pytest.raises(ValueError, match="both, press or release"):
        difficulty.run(camp, attempt="A01", success_box=BOX, mode="hold")
    assert capsys.readouterr().err == ""
    assert not (camp / "difficulty").exists()


def test_parallel_failure_stops_new_games_before_first_trial_finishes(camp, monkeypatch):
    from threading import Event

    started, stopping, finished = Event(), Event(), Event()
    calls = []

    class Pool(difficulty.ThreadPoolExecutor):
        def shutdown(self, *args, **kwargs):
            stopping.set()
            super().shutdown(*args, **kwargs)

    def trial(folder, *args, **kwargs):
        calls.append(folder.name)
        if folder.name == "T001":
            started.set()
            assert stopping.wait(5)
            assert folder.parent.is_dir()
            finished.set()
        elif folder.name == "T002":
            assert started.wait(5)
            raise RuntimeError("second trial failed")
        return {"success": False}

    monkeypatch.setattr(difficulty, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(difficulty, "_trial", trial)
    with pytest.raises(RuntimeError, match="second trial failed"):
        difficulty.run(camp, attempt="A01", success_box=BOX, trials=1, baseline=5, workers=2)
    assert sorted(calls) == ["T001", "T002", "control"]
    assert finished.is_set()
    assert not list((camp / "difficulty").iterdir())
    assert difficulty.listing(camp)["studies"] == []


def test_replay_film_error_during_close_interrupts_trace(game, tmp_path, monkeypatch):
    from contextlib import contextmanager

    folder = tmp_path / "replay"
    replay = {
        "game": game.serializable(),
        "source": {},
        "ticks_per_second": 60,
        "frames": [{"input": None}],
    }

    class Renderer:
        def step(self, action, *, boot):
            return Image.new("RGB", (960, 540))

        def start_film(self, path):
            self.film = SimpleNamespace(error=None)

    @contextmanager
    def launch(*args, **kwargs):
        renderer = Renderer()
        yield renderer
        renderer.film.error = "last capture failed"

    monkeypatch.setattr(session, "launch", launch)
    with pytest.raises(RuntimeError, match="Replay film capture failed: last capture failed"):
        session.run(game, folder, "replay", replay=replay, record_film=True, quiet=True)
    trace = state.load(folder, "trace", {})
    assert trace["state"] == "interrupted"
    assert "last capture failed" in trace["error"]


def test_parallel_trials_save_schedule_order_when_second_finishes_first(camp, monkeypatch):
    from threading import Event

    third_started = Event()

    def trial(folder, *args, **kwargs):
        if folder.name == "T001":
            assert third_started.wait(5)
        elif folder.name == "T003":
            third_started.set()
        return {"success": False, "contended": False}

    monkeypatch.setattr(difficulty, "_trial", trial)
    difficulty.run(
        camp, attempt="A01", success_box=BOX, ladder=[2], trials=1, baseline=5, workers=2
    )
    rows = state.load(camp / "difficulty/D01", "trials", [])
    assert [r["id"] for r in rows] == ["control", "T001", "T002", "T003", "T004", "T005", "T006"]
