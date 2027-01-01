"""Exercise launch and audio options at the CLI and MCP boundaries without starting a game."""

import json
import wave
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

import cli
from playtester import audio, live, mcp_server, session, snapshots
from playtester.campaign import init_campaign
from playtester.game import FPS
from playtester.session import write_json


@pytest.mark.parametrize(("no_audio", "no_clock"), [(False, False), (True, False), (False, True)])
def test_batch_replay_and_each_sweep_variant(tmp_path, game, monkeypatch, no_audio, no_clock):
    launches = []

    def launch(game, directory, *, no_audio=False, no_virtual_clock=False):
        launches.append((no_audio, no_virtual_clock))
        return nullcontext(SimpleNamespace(
            step=lambda *a, **kw: Image.new("RGB", (960, 540)),
            clock_stats={"enabled": not no_virtual_clock},
        ))

    monkeypatch.setattr(session, "launch", launch)
    monkeypatch.setattr(cli, "load_game", lambda *a, **kw: game)
    flags = ["--no-audio"] if no_audio else []
    if no_clock:
        flags.append("--no-virtual-clock")
    batch = tmp_path / "batch"
    trial = str(batch / game.slug)
    assert cli.main(["run", game.slug, "--mode", "idle", "--out", str(batch), *flags]) == 0
    # Replay a trace from before virtual clocks and check the visible diagnostic.
    old = batch / game.slug / "trace.json"
    recording = json.loads(old.read_text())
    recording["runtime"].pop("virtual_clock")
    write_json(old, recording)
    assert cli.main(["replay", trial, "--out", str(tmp_path / "replay"), *flags]) == 0
    report = (tmp_path / "replay" / "report.html").read_text()
    assert ("Only the replay" in report) == (not no_clock)
    sweep = ["sweep", trial, "--next", "--commands", "left:3", "right:3"]
    assert cli.main([*sweep, "--out", str(tmp_path / "sweep"), *flags]) == 0
    assert launches == [(no_audio, no_clock)] * 4


@pytest.fixture
def campaign(tmp_path, game, trial_factory):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    trial = trial_factory("camp/sessions/start", total=2, source="live", with_review=False)
    save = trial / "save-snapshot/save"
    save.mkdir(parents=True)
    (save / "world").write_text("1")
    snapshots.capture(folder, "base", "start", "Start of level")
    return folder


@pytest.mark.parametrize(("no_audio", "no_clock"), [(False, False), (True, False), (False, True)])
def test_live_and_campaign_launch_config(
    campaign, game, tmp_path, monkeypatch, read, no_audio, no_clock
):
    class DaemonLaunch(Exception):
        pass

    # Stop after writing the real daemon config but before executing any subprocess.
    def launch(argv, **kwargs):
        assert read(argv[-1])["no_audio"] is no_audio
        assert read(argv[-1])["no_virtual_clock"] is no_clock
        raise DaemonLaunch

    monkeypatch.setattr(live, "subprocess", Mock(Popen=launch))
    flags = ["--no-audio"] if no_audio else []
    if no_clock:
        flags.append("--no-virtual-clock")
    options = {"no_audio": no_audio, "no_virtual_clock": no_clock}
    camp, target, out = str(campaign), str(game.repo), str(tmp_path / "live")
    resume = ["resume", camp, "--fresh", *flags]
    replay = ["reproduce", camp, "--session", "start", "--from", "0", "--to", "1"]
    for words in (
        ["live", "start", target, "--out", out, *flags],
        ["campaign", *resume],
        ["campaign", "branch", camp, "base", *flags],
        ["campaign", *replay, *flags],
    ):
        with pytest.raises(DaemonLaunch):
            cli.main(words)

    for tool, args in (
        ("live_start", {"target": target, "directory": out, **options}),
        ("campaign_command", {"args": resume}),
        ("campaign_branch", {"campaign": camp, "name": "base", **options}),
        (
            "campaign_reproduce",
            {"campaign": camp, "session": "start", "from": 0, "to": 1, **options},
        ),
    ):
        with pytest.raises(DaemonLaunch):
            mcp_server.dispatch_tool(tool, args)


def test_resume_cannot_disable_recording_on_an_existing_session(campaign, game, monkeypatch, read):
    folder = campaign / "sessions/start"
    trace = read(folder / "trace.json")
    trace.update(state="running", runtime={"audio": {"recording": True}, "virtual_clock": {"enabled": True}})
    write_json(folder / "trace.json", trace)
    write_json(folder / "live.json", {"game": game.slug, "running": True, "session": str(folder)})
    monkeypatch.setattr(live, "status_session", lambda path: read(path / "live.json"))
    with pytest.raises(ValueError, match="recording.*live stop"):
        cli.main(["campaign", "resume", str(campaign), "--no-audio"])
    with pytest.raises(ValueError, match="virtual clock.*live stop"):
        cli.main(["campaign", "resume", str(campaign), "--no-virtual-clock"])


def test_mcp_advertises_optional_opt_out_and_clip_range():
    schemas = {t["name"]: t["inputSchema"] for t in mcp_server.TOOLS}
    for name in ("live_start", "campaign_branch", "campaign_reproduce"):
        assert schemas[name]["properties"]["no_audio"]["type"] == "boolean"
        assert "no_audio" not in schemas[name]["required"]
        assert schemas[name]["properties"]["no_virtual_clock"]["type"] == "boolean"
    assert set(schemas["live_audio"]["required"]) == {"session", "from", "to"}
    assert schemas["live_audio"]["properties"]["out_path"]["type"] == "string"


def call_audio(folder, start, end, **options):
    args = {"session": str(folder), "from": start, "to": end, **options}
    request = {"id": 1, "method": "tools/call", "params": {"name": "live_audio", "arguments": args}}
    result = mcp_server.handle_message(request)["result"]
    payload = json.loads(result["content"][0]["text"])
    assert result["isError"] is (not payload["ok"])
    return payload


def test_cli_and_mcp_export_the_requested_ticks(tmp_path, capsys):
    write_json(tmp_path / "trace.json", {"frames": [{"ticks": t} for t in (0, 2, 5, 6)]})
    tick = audio.BYTES_PER_TICK
    expected = b"\x03" * (3 * tick)
    track = audio.ActivePCM(tmp_path / "audio")
    track.begin(0)
    track.feed(b"\x01" * (2 * tick) + expected + b"\x07" * tick)
    track.pause(6)
    track.close()

    args = ["live", "audio", str(tmp_path), "--from", "1", "--to", "2"]
    cli_path, mcp_path = str(tmp_path / "cli.wav"), str(tmp_path / "mcp.wav")
    assert cli.main([*args, "--out", cli_path]) == 0
    cli_result = json.loads(capsys.readouterr().out)
    mcp_result = call_audio(tmp_path, 1, 2, out_path=mcp_path)
    for clip, path in ((cli_result, cli_path), (mcp_result, mcp_path)):
        assert clip == {"ok": True, "from": 1, "to": 2, "seconds": 3 / FPS, "audio": path}
        with wave.open(path) as wav:
            assert wav.readframes(wav.getnframes()) == expected


@pytest.mark.parametrize(
    ("end", "capture", "error"),
    [
        (1, None, "No audio"),
        (2, None, "from"),
        (1, b"", "Invalid session WAV"),
        (1, b"malformed WAV file", "Invalid session WAV"),
    ],
)
def test_cli_and_mcp_report_clip_errors(tmp_path, end, capture, error):
    write_json(tmp_path / "trace.json", {"frames": [{"ticks": 0}, {"ticks": 2}]})
    if capture is not None:
        (tmp_path / "audio.wav").write_bytes(capture)
    with pytest.raises(ValueError, match=error):
        cli.main(["live", "audio", str(tmp_path), "--from", "0", "--to", str(end)])
    result = call_audio(tmp_path, 0, end)
    assert not result["ok"] and error in result["error"]
