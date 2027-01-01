"""A replay can corroborate recorded signals, but never earns coverage or confirms a finding."""

import json
import shutil
import tarfile
from pathlib import Path

import pytest
from PIL import Image

import cli
from playtester import live, reproduce, state
from playtester.campaign import add_finding, init_campaign
from playtester.campaign_report import render_campaign
from playtester.mcp_server import TOOLS, handle_message
from playtester.session import write_json


@pytest.fixture
def recorded(tmp_path, game, trial_factory):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, targets=["All gates"])
    folder = trial_factory("camp/sessions/visit", source="live", total=6, with_review=False)
    trace = state.load(folder, "trace", {})
    trace.update(
        watch_history=True,
        frame_errors=True,
        runtime_errors=["Setup", "Wrong gate"],
        source={"program_sha256": "original"},
    )
    frames = trace["frames"]
    frames[1]["sample"] = {"step": 1, "tick": 22}
    frames[2]["new_errors"] = ["Setup"]
    for n in (3, 4):
        frames[n]["watch_config"] = {
            "first": 3,
            "each": True,
            "stop_on_stall": True,
            "stop_on_change": True,
            "watches": [{"name": "hp", "box": [1, 2, 19, 20], "threshold": 0.2, "only": "darker"}],
        }
    frames[4]["watch_event"] = {"name": "hp", "also": ["mana"], "tick": 119}
    frames[4]["new_errors"] = ["Wrong gate"]
    write_json(folder / "trace.json", trace)
    add_finding(
        camp,
        title="Wrong gate",
        category="ui",
        severity="minor",
        summary="Gate never opened",
        session="visit",
        frames=[4, 3],
    )
    return camp, folder, trace


@pytest.fixture
def replay(recorded, monkeypatch):
    _camp, folder, trace = recorded
    calls = []

    def start(target, run, **kwargs):
        calls.append(("start", target, kwargs))
        shutil.copytree(folder, run)
        copied = state.load(run, "trace", {})
        copied["frames"] = copied["frames"][:1]
        write_json(run / "trace.json", copied)

    def act(run, commands, **opts):
        calls.append(("act", commands, opts))
        actual = state.load(run, "trace", {})
        pos = len(actual["frames"])
        actual["frames"].extend(trace["frames"][pos : pos + len(commands)])
        write_json(run / "trace.json", actual)
        return {"frame_id": pos + len(commands) - 1, "input": commands[-1]}

    def watch(run, specs, **opts):
        calls.append(("watch", specs, opts))

    monkeypatch.setattr(live, "start_session", start)
    monkeypatch.setattr(live, "act_session", act)
    monkeypatch.setattr(live, "watch_session", watch)
    monkeypatch.setattr(live, "stop_session", lambda run: calls.append(("stop",)))
    return calls


def test_finding_replays_prefix_once_and_preserves_watches(recorded, replay):
    camp, folder, trace = recorded
    original = (camp / "findings.json").read_bytes()
    info = reproduce.reproduce(camp, "f01")
    assert info["result"] == "matched" and not info["drift"]
    assert (info["from"], info["to"]) == (2, 4)
    assert info["watch"]["status"] == "matched"
    assert info["runtime_error"]["expected"] == ["Wrong gate"]
    assert info["session_errors"]["status"] == "inconclusive"
    assert [x["frame"] for x in info["visual"]["frames"]] == [3, 4]
    assert [c[0] for c in replay] == ["start", "act", "watch", "act", "stop"]
    assert replay[0][2]["replay_from"] == folder and replay[0][2]["until"] == 0
    assert replay[1][1] == [f["input"] for f in trace["frames"][1:3]]
    assert replay[2][1] == ["hp=1,2,19,20@0.2:darker"]
    assert replay[3][2]["each"] and replay[3][2]["stop_on_change"] and replay[3][2]["stop_on_stall"]
    assert json.loads(Path(info["diagnostics"]).read_text()) == info
    assert Path(info["sheet"]).is_file()
    assert (camp / "findings.json").read_bytes() == original
    assert [name for name, _ in state.sessions(camp)] == ["visit"]
    render_campaign(camp)
    assert "reproductions/R001/comparison.png" in (camp / "index.html").read_text()


@pytest.mark.parametrize(
    "reason", ["crash", "dropped", "drift", "approximate", "legacy", "unclean"]
)
def test_incomplete_ambiguous_or_old_evidence_never_confirms(recorded, replay, monkeypatch, reason):
    camp, folder, trace = recorded
    if reason in ("crash", "dropped"):

        def interrupted(*args, **kwargs):
            if reason == "crash":
                raise RuntimeError("Disconnected")
            return {"frame_id": 1, "input": "right:3", "dropped_commands": ["right:20"]}

        monkeypatch.setattr(live, "act_session", interrupted)
    elif reason == "legacy":
        trace.pop("watch_history")
        trace.pop("frame_errors")
    elif reason == "unclean":
        trace["save_export"] = {"clean": False, "reason": "Forced exit"}
    elif reason == "approximate":
        trace["frames"][4]["sample"] = {"step": 3, "tick": 80}
    else:

        def stop(run):
            Image.new("RGB", (960, 540), "white").save(run / "screens/002.jpg")
            replay.append(("stop",))

        monkeypatch.setattr(live, "stop_session", stop)
    write_json(folder / "trace.json", trace)
    info = reproduce.reproduce(camp, "F01")
    assert info["result"] == "inconclusive"
    assert replay[-1][0] == "stop"
    if reason == "legacy":
        assert info["watch"]["status"] == info["runtime_error"]["status"] == "inconclusive"
    elif reason == "approximate":
        assert info["visual"]["status"] == "inconclusive"
    else:
        assert info["drift"]


def test_crop_detects_an_outcome_hidden_by_a_similar_screen(recorded, replay, monkeypatch):
    camp, _, _ = recorded

    def stop(run):
        path = run / "screens/004.jpg"
        with Image.open(path) as file:
            image = file.convert("RGB")
        image.paste("red", (400, 200, 440, 240))
        image.save(path)

    monkeypatch.setattr(live, "stop_session", stop)
    info = reproduce.reproduce(camp, session="visit", start=3, end=4, box=[400, 200, 440, 240])
    assert info["before"]["match"] and info["visual"]["status"] == "different"
    assert info["result"] == "mixed"


@pytest.mark.parametrize("change", ["same", "altered", "smaller"])
def test_hd_reproduction_uses_source_pixels_and_restores_hd_watches(
    recorded, replay, monkeypatch, change
):
    camp, folder, trace = recorded
    box = [1860, 1000, 1920, 1080]
    trace["runtime"] = {"resolution": [1920, 1080]}
    for frame in trace["frames"]:
        if not frame.get("sample"):
            Image.new("RGB", (1920, 1080), "blue").save(folder / frame["file"])
        if watch := frame.get("watch_config"):
            watch["watches"][0]["box"] = box
    write_json(folder / "trace.json", trace)

    def stop(run):
        path = run / "screens/004.jpg"
        if change == "altered":
            image = Image.new("RGB", (1920, 1080), "blue")
            image.paste("red", box)
            image.save(path)
        elif change == "smaller":
            Image.new("RGB", (960, 540), "blue").save(path)

    monkeypatch.setattr(live, "stop_session", stop)
    result = reproduce.reproduce(camp, "F01", box=box)
    assert replay[0][2]["replay_from"] == folder
    assert replay[2][1] == ["hp=1860,1000,1920,1080@0.2:darker"]
    assert result["resolution"] == [1920, 1080]
    assert result["visual"]["box"] == box
    assert (
        result["visual"]["status"]
        == {
            "same": "matched",
            "altered": "different",
            "smaller": "inconclusive",
        }[change]
    )


def test_box_is_checked_before_reserving_or_launching_a_replay(recorded, replay):
    camp, folder, trace = recorded
    box = [1200, 720, 1920, 1080]
    with pytest.raises(ValueError, match="inside 960x540"):
        reproduce.reproduce(camp, "F01", box=box)  # Legacy trace, no runtime size.
    trace["runtime"] = {"resolution": [1920, 1080]}
    write_json(folder / "trace.json", trace)
    for bad in ([1200, 720, 1921, 1080], [0, 0, 960, 1081], [False, 0, 10, 10], [1, 2]):
        with pytest.raises(ValueError, match="inside 1920x1080"):
            reproduce.reproduce(camp, "F01", box=bad)
    # A trace claiming HD with 540p originals cannot match a crop of padded black.
    with pytest.raises(ValueError, match="Frame 3 is 960x540"):
        reproduce.reproduce(camp, "F01", box=box)
    trace["runtime"] = {"resolution": [1920, 540]}
    write_json(folder / "trace.json", trace)
    with pytest.raises(ValueError, match="resolution"):
        reproduce.reproduce(camp, "F01")
    assert not replay and not (camp / "reproductions").exists()


def test_hd_box_cannot_confirm_a_downscaled_film_sample(recorded, replay):
    camp, folder, trace = recorded
    trace["runtime"] = {"resolution": [1920, 1080]}
    Image.new("RGB", (1920, 1080)).save(folder / "screens/000.jpg")
    write_json(folder / "trace.json", trace)
    result = reproduce.reproduce(camp, session="visit", start=0, end=1, box=[960, 540, 1920, 1080])
    assert result["visual"]["status"] == "inconclusive"
    assert "Approximate timing" in result["visual"]["frames"][0]["reason"]


def test_mcp_and_cli_reject_ambiguous_or_missing_sources(recorded, replay):
    camp, folder, trace = recorded
    names = {t["name"] for t in TOOLS}
    assert {"campaign_snapshot", "campaign_branch", "campaign_reproduce"} <= names
    response = handle_message(
        {
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "campaign_reproduce",
                "arguments": {"campaign": str(camp), "finding": "F01", "session": "visit"},
            },
        }
    )
    assert response["result"]["isError"]
    for params in [
        {"session": "visit", "start": -1, "end": 4},
        {"session": "visit", "start": 1, "end": 6},
        {"session": "../elsewhere", "start": 0, "end": 2},
        {"finding": "F01", "snapshot": "../outside"},
        {"finding": "F01", "box": [2, 0, 1, 1]},
    ]:
        with pytest.raises(ValueError):
            reproduce.reproduce(camp, **params)
    state.save(camp, "findings", [{"id": "F02", "session": None, "frames": []}])
    with pytest.raises(ValueError, match="no recorded play"):
        reproduce.reproduce(camp, "F02")
    trace["game"]["slug"] = "different"
    write_json(folder / "trace.json", trace)
    with pytest.raises(ValueError, match="this campaign"):
        reproduce.reproduce(camp, session="visit", start=2, end=4)
    assert not replay


def test_explicit_snapshot_override_and_cli_listing(recorded, replay, capsys):
    camp, folder, _ = recorded
    save = folder / "save-snapshot/save"
    save.mkdir(parents=True)
    (save / "gate").write_text("open")
    assert (
        cli.main(
            [
                "campaign",
                "snapshot",
                str(camp),
                "gate",
                "--session",
                "visit",
                "--note",
                "Gate opened",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["campaign", "snapshot", str(camp)]) == 0
    assert json.loads(capsys.readouterr().out)["snapshots"][0]["name"] == "gate"
    assert cli.main(["campaign", "reproduce", str(camp), "F01", "--snapshot", "gate"]) == 0
    assert replay[0][2]["save_from"] == camp / "snapshots/gate"


def test_updated_build_failing_at_boot_keeps_its_diagnostics(recorded, monkeypatch):
    camp, _, trace = recorded

    def crash(target, run, **kwargs):
        run.mkdir()
        write_json(
            run / "trace.json",
            {
                **trace,
                "frames": [],
                "state": "interrupted",
                "runtime_errors": ["Script failed at boot"],
            },
        )
        raise RuntimeError("Game quit during startup")

    monkeypatch.setattr(live, "start_session", crash)
    info = reproduce.reproduce(camp, "F01")
    assert info["result"] == "inconclusive"
    assert "quit during startup" in info["interruption"]
    assert info["session_errors"]["observed"] == ["Script failed at boot"]
    assert "sheet" not in info and Path(info["diagnostics"]).is_file()


def test_unattributed_error_cannot_be_confirmed_by_the_last_screen(recorded, replay):
    camp, folder, trace = recorded
    trace["runtime_errors"].append("Shutdown crash")
    write_json(folder / "trace.json", trace)
    info = reproduce.reproduce(camp, session="visit", start=4, end=5)
    assert info["runtime_error"]["unattributed"] == ["Shutdown crash"]
    assert info["result"] == "inconclusive"


def test_exit_error_does_not_contaminate_an_earlier_window(recorded, replay):
    camp, folder, trace = recorded
    trace["runtime_errors"].append("Shutdown crash")
    write_json(folder / "trace.json", trace)
    info = reproduce.reproduce(camp, session="visit", start=2, end=3)
    assert info["result"] == "matched"
    assert info["runtime_error"]["status"] == "not observed"
    assert "unattributed" not in info["runtime_error"]
    assert info["session_errors"]["status"] == "inconclusive"


@pytest.mark.parametrize("source_state", ["running", "interrupted"])
def test_missing_session_log_cannot_establish_a_new_error(
    recorded, replay, monkeypatch, source_state
):
    camp, folder, trace = recorded
    trace["state"] = source_state
    trace.pop("runtime_errors")
    write_json(folder / "trace.json", trace)

    def stop(run):
        actual = state.load(run, "trace", {})
        actual.update(state="complete", runtime_errors=["On shutdown"])
        write_json(run / "trace.json", actual)

    monkeypatch.setattr(live, "stop_session", stop)
    info = reproduce.reproduce(camp, session="visit", start=4, end=5)
    assert info["session_errors"]["observed"] == ["On shutdown"]
    assert info["session_errors"]["status"] == "inconclusive"
    assert info["runtime_error"]["status"] == "not observed"
    assert info["result"] == "matched"


def test_error_at_an_intermediate_film_sample_is_unattributed(recorded, replay, monkeypatch):
    camp, _, _ = recorded

    def stop(run):
        # Freezing at move 1 makes a log line visible that the original
        # continuous batch did not collect until move 2.
        actual = state.load(run, "trace", {})
        row = actual["frames"][-1]
        row.pop("sample")
        row["new_errors"] = ["Setup"]
        write_json(run / "trace.json", actual)

    monkeypatch.setattr(live, "stop_session", stop)
    info = reproduce.reproduce(camp, session="visit", start=0, end=1)
    assert info["runtime_error"]["observed"] == ["Setup"]
    assert info["runtime_error"]["status"] == "inconclusive"
    assert info["result"] == "inconclusive"


@pytest.mark.parametrize("end", [4, 5])
def test_repeat_watch_can_interrupt_a_few_ticks_early(recorded, replay, monkeypatch, end):
    camp, _, _ = recorded
    act = live.act_session

    def early(run, commands, **opts):
        response = act(run, commands, **opts)
        frame = response["frame_id"]
        if frame >= 4:
            actual = state.load(run, "trace", {})
            row = actual["frames"][frame]
            row["ticks"] -= 3
            if frame == 4:
                # The two co-firing watches returned in the other order.
                event = {"name": "mana", "also": ["hp"], "tick": 116}
                row.update(input="right:20:7", watch_event=event)
                response.update(input=row["input"], watch_event=event, ticks=row["ticks"])
            write_json(run / "trace.json", actual)
        return response

    monkeypatch.setattr(live, "act_session", early)
    info = reproduce.reproduce(camp, session="visit", start=2, end=end)
    assert info["result"] == info["watch"]["status"] == "matched"
    assert info["timing_delta_ticks"] == -3
    assert info["visual"]["frames"][-1]["frame"] == end
    assert not info["interruption"]


@pytest.mark.parametrize(
    "change",
    [
        {"watch_event": None},
        {"watch_event": {"name": "hp"}},
        {"watch_event": {"name": "hp", "also": ["gold"]}},
        {"watch_event": {"name": "hp", "also": ["mana"], "tick": 60}},
        {"dropped_commands": ["a:5"]},
        {"frame_id": 3},
        {"input": "right:20:4"},
        {"input": "right:20:11"},
        {"input": "right:19:9"},
        {"input": "right:28"},
        {"input": "left:20:8"},
    ],
)
def test_watch_exception_preserves_divergence_checks(recorded, replay, monkeypatch, change):
    camp, _, trace = recorded
    act = live.act_session

    def diverged(run, commands, **opts):
        response = act(run, commands, **opts)
        if response["frame_id"] == 4:
            response.update(input="right:20:8", watch_event=trace["frames"][4]["watch_event"])
            response.update(change)
        return response

    monkeypatch.setattr(live, "act_session", diverged)
    info = reproduce.reproduce(camp, session="visit", start=2, end=4)
    assert info["result"] == "inconclusive" and info["drift"]
    assert "Watch interrupted" in info["interruption"]


@pytest.mark.parametrize("suffix", [".tar.gz", ".tgz", ".tar", ".cart"])
def test_live_and_reproduce_reject_cart_with_build_dir(recorded, tmp_path, suffix):
    camp, _, _ = recorded
    cart = tmp_path / f"game{suffix}"
    with tarfile.open(cart, "w" if suffix == ".tar" else "w:gz"):
        pass
    build = tmp_path / "build"
    build.mkdir()
    with pytest.raises(ValueError, match="--dir"):
        live.start_session(cart, tmp_path / "run", build_dir=build)
    with pytest.raises(ValueError, match="--dir"):
        reproduce.reproduce(camp, "F01", target=str(cart), build_dir=build)
    assert not (camp / "reproductions").exists()
    assert not (tmp_path / "run").exists()
