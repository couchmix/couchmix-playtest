"""Inspection sessions use native pixels without changing how ordinary play starts."""

import json
from pathlib import Path

import pytest
from PIL import Image

import cli
from playtester import live, mcp_server, resume, snapshots, state
from playtester.campaign import init_campaign
from playtester.session import write_json


def launch(_target, directory, **options):
    return {
        "session": str(directory),
        "screen": str(directory / "screens/000.jpg"),
        "resolution": options.get("resolution"),
        "save_from": str(options.get("save_from")),
        "replay_from": str(options.get("replay_from")),
    }


def test_cli_and_mcp_keep_replay_resolution_implicit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "start_session", launch)
    monkeypatch.setattr(mcp_server, "start_session", launch)
    source = str(tmp_path / "original")
    out = str(tmp_path / "inspection")
    args = ["live", "start", "game", "--out", out, "--replay-from", source]
    mcp = {"target": "game", "directory": out, "replay_from": source}
    for value in (None, "540p", "1080p"):
        cli.main(args + (["--resolution", value] if value else []))
        result = json.loads(capsys.readouterr().out)
        assert result["resolution"] == value and result["replay_from"] == source
        options = {**mcp, "resolution": value} if value else mcp
        assert mcp_server.dispatch_tool("live_start", options) == result
    with pytest.raises(SystemExit):
        cli.parser().parse_args([*args, "--resolution", "720p"])


@pytest.fixture
def camp(tmp_path, game, trial_factory, monkeypatch):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    run = trial_factory("camp/sessions/start", total=2, source="live", with_review=False)
    save = run / "save-snapshot/save"
    save.mkdir(parents=True)
    (save / "world").write_text("3")
    snapshots.capture(folder, "base", "start", "The left path is open")
    monkeypatch.setattr(live, "start_session", launch)
    return folder


def test_every_branch_receives_the_inspection_size_and_original_save(camp, capsys):
    cli.main(["campaign", "branch", str(camp), "base", "--resolution", "1080p", "--count", "2"])
    branches = json.loads(capsys.readouterr().out)["branches"]
    assert len({row["session"] for row in branches}) == 2
    params = {"campaign": str(camp), "name": "base", "resolution": "1080p"}
    branches.extend(mcp_server.dispatch_tool("campaign_branch", params)["branches"])
    assert len(branches) == 3
    for branch in branches:
        assert branch["resolution"] == "1080p"
        assert Path(branch["save_from"]) == camp / "snapshots/base"
    assert snapshots.branch(camp, "base")["branches"][0]["resolution"] is None


def test_resume_and_branch_reject_unsupported_size_before_reserving_a_session(camp, capsys):
    for operation in (resume.resume, lambda c, **kw: snapshots.branch(c, "base", **kw)):
        with pytest.raises(ValueError, match="resolution"):
            operation(camp, resolution="720p")
    assert list((camp / "sessions").iterdir()) == [camp / "sessions/start"]
    cli.main(["campaign", "resume", str(camp), "--resolution", "1080p"])
    started = json.loads(capsys.readouterr().out)
    assert started["resolution"] == "1080p"
    assert Path(started["save_from"]) == camp / "sessions/start"
    call = {"args": ["resume", str(camp), "--fresh", "--resolution", "1080p"]}
    assert mcp_server.dispatch_tool("campaign_command", call)["resolution"] == "1080p"


def test_explicit_resolution_selects_the_matching_live_session(camp, monkeypatch):
    def active(name, size=None):
        path = camp / "sessions" / name
        path.mkdir()
        trace = state.read_trace(camp, "start")
        trace["state"] = "running"
        if size:
            trace["runtime"] = {"resolution": size}
        write_json(path / "trace.json", trace)
        write_json(
            path / "live.json",
            {
                "game": "fake",
                "running": True,
                "session": str(path),
                **({"resolution": size} if size else {}),
            },
        )
        return path

    monkeypatch.setattr(live, "status_session", lambda path: state.load(path, "live", {}))
    hd = active("high", [1920, 1080])
    assert resume.resume(camp)["session"] == str(hd)
    with pytest.raises(ValueError, match="resolution 960x540"):
        resume.resume(camp, resolution="540p")
    standard = active("legacy")
    assert resume.resume(camp, resolution="540p")["session"] == str(standard)
    assert resume.resume(camp, resolution="1080p")["session"] == str(hd)
    write_json(hd / "live.json", {**live.status_session(hd), "resolution": [960, 540]})
    with pytest.raises(ValueError, match="resolution"):
        resume.resume(camp, resolution="1080p")


def test_live_crop_help_explains_image_coordinates(capsys):
    with pytest.raises(SystemExit) as help_done:
        cli.parser().parse_args(["live", "crop", "--help"])
    assert help_done.value.code == 0
    message = " ".join(capsys.readouterr().out.split())
    assert "session resolution" in message and "Film samples use 540p" in message


def test_mcp_advertises_inspection_and_crops_using_session_pixels(tmp_path):
    tools = {tool["name"]: tool for tool in mcp_server.TOOLS}
    for name in ("campaign_branch", "live_start"):
        spec = tools[name]["inputSchema"]
        assert spec["properties"]["resolution"]["enum"] == ["540p", "1080p"]
        assert "resolution" not in spec["required"]
    for name in ("live_watch", "live_crop"):
        assert "session resolution" in tools[name]["description"]

    source = tmp_path / "screen.png"
    screenshot = Image.new("RGB", (1920, 1080))
    screenshot.putpixel((1919, 1079), (27, 115, 31))
    screenshot.save(source)
    result = mcp_server.dispatch_tool(
        "live_crop", {"source": str(source), "box": [1800, 1000, 1920, 1080], "scale": 1}
    )
    with Image.open(result["crop"]) as crop:
        assert crop.size == (120, 80)
        assert crop.getpixel((119, 79)) == (27, 115, 31)
