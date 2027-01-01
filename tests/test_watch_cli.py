"""Check film watch commands at the shared CLI and MCP boundary."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import cli
from playtester import campaign_cli
from playtester.mcp_server import dispatch_tool


@pytest.fixture
def watcher(monkeypatch):
    api = Mock()
    for method in ("canary", "prepare", "listing", "submit", "resolve"):
        monkeypatch.setattr(campaign_cli.watcher, method, getattr(api, method))
    return api


def command(*words):
    return dispatch_tool("campaign_command", {"args": ["watch", *words]})


def test_standalone_canary_and_campaign_named_canary(tmp_path, watcher, capsys):
    out = tmp_path / "calibration"
    watcher.canary.return_value = {"ok": True, "out_dir": str(out)}
    assert cli.main(["campaign", "watch", "canary", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == watcher.canary.return_value
    watcher.canary.assert_called_once_with(out)
    assert command("canary", str(out)) == watcher.canary.return_value
    command("canary", "list")
    watcher.listing.assert_called_once_with(Path("canary").resolve())


def test_prepare_all_or_selected_sessions(tmp_path, watcher):
    camp, out = tmp_path / "camp", tmp_path / "blind"
    command(str(camp), "prepare")
    watcher.prepare.assert_called_once_with(
        camp, sessions=None, chunk_seconds=90, overlap=5, out_dir=None
    )
    sessions = ["--session", "a", "b", "--session", "c"]
    duration = ["--chunk-seconds", "15.5", "--overlap", "0.5"]
    command(str(camp), "prepare", *sessions, *duration, "--out-dir", str(out))
    watcher.prepare.assert_called_with(
        camp, sessions=["a", "b", "c"], chunk_seconds=15.5, overlap=0.5, out_dir=out
    )


@pytest.mark.parametrize("relation", ["other-model", "fresh-agent"])
def test_submit_one_batch(tmp_path, watcher, relation, capsys):
    file = tmp_path / "observations.json"
    observations = [
        {
            "clip": "clip-01.mp4",
            "start_s": 2,
            "end_s": 3.5,
            "kind": "highlight",
            "confidence": "high",
            "summary": "A playful roll across the finish line",
        }
    ]
    file.write_text(json.dumps(observations))
    watcher.submit.return_value = {"ok": True, "observations": observations}
    args = ["campaign", "watch", str(tmp_path), "submit", "W02", "--watcher", "viewer"]
    assert cli.main([*args, "--relation", relation, "--file", str(file)]) == 0
    watcher.submit.assert_called_once_with(
        tmp_path, "W02", watcher="viewer", relation=relation, observations=observations
    )
    assert json.loads(capsys.readouterr().out) == watcher.submit.return_value


def test_submit_rejects_self_and_non_array(tmp_path, game):
    camp = tmp_path / "camp"
    cli.init_campaign(game.repo, camp)
    file = tmp_path / "observations.json"
    file.write_text('{"observations": []}')
    args = [str(camp), "submit", "W01", "--watcher", "me", "--file", str(file), "--relation"]
    with pytest.raises(ValueError, match="self"):
        command(*args, "self")
    with pytest.raises(ValueError, match="JSON array"):
        command(*args, "fresh-agent")
    assert command(str(camp), "list")["observations"] == []


@pytest.mark.parametrize(
    ("status", "option", "value"),
    [
        ("filed", "finding", "F02"),
        ("clipped", "moment", "M01"),
        ("duplicate", "of", "F03"),
        ("duplicate", "of", "M02"),
        ("dismissed", "reason", "Consistent with a capture pause"),
    ],
)
def test_resolve(tmp_path, watcher, status, option, value):
    command(str(tmp_path), "resolve", "WO03", "--status", status, "--" + option, value)
    details = dict.fromkeys(("finding", "moment", "of", "reason"))
    details[option] = value
    watcher.resolve.assert_called_once_with(tmp_path, "WO03", status=status, **details)
