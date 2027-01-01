"""The CLI can serve a reel. The stdio tool must return after a single export."""

import json
from unittest.mock import Mock

import pytest

import cli
from playtester import reel, reel_export
from playtester.mcp_server import dispatch_tool


def test_reel_serves_only_in_the_foreground_cli(tmp_path, monkeypatch, capsys):
    serve = Mock(return_value={"ok": True, "stopped": True})
    monkeypatch.setattr(reel, "serve", serve)
    args = ["reel", str(tmp_path), "--by", "Jo", "--port", "8484", "--host", "127.0.0.1", "--lan"]
    assert cli.main(["campaign", *args]) == 0
    assert json.loads(capsys.readouterr().out) == serve.return_value
    with pytest.raises(ValueError, match="CLI"):
        dispatch_tool("campaign_command", {"args": args})
    serve.assert_called_once_with(tmp_path, host="127.0.0.1", by="Jo", port=8484, lan=True)


def test_reel_export_never_binds(tmp_path, monkeypatch, capsys):
    out = tmp_path / "reel.mp4"
    export = Mock(return_value={"ok": True, "path": str(out)})
    monkeypatch.setattr(reel_export, "export", export)
    monkeypatch.setattr(reel, "server", lambda *a, **kw: pytest.fail("unexpected server"))
    args = ["reel", str(tmp_path), "--export-mp4", str(out)]
    assert cli.main(["campaign", *args]) == 0
    assert json.loads(capsys.readouterr().out) == export.return_value
    export.assert_called_once_with(tmp_path, out)
    assert dispatch_tool("campaign_command", {"args": args}) == export.return_value
    assert export.call_count == 2
