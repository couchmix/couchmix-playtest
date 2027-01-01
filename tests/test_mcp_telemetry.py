import json
import os
from datetime import UTC, datetime

import pytest

from playtester.mcp_telemetry import Telemetry


def test_log_is_lazy_and_appends_full_errors(tmp_path):
    path = tmp_path / "logs" / "calls.ndjson"
    log = Telemetry(path)
    assert not path.parent.exists()
    error = 'usage: command\nerror: unknown "option"\n' + "x" * 16000 + " → end\ud800"
    log.record(role="player", tool="campaign_command", duration_ms=0.5, error=error)
    Telemetry(path).record(role="reviewer", tool="campaign_next", duration_ms=42.5)
    failure, success = map(json.loads, path.read_text().splitlines())
    for row in (failure, success):
        assert datetime.fromisoformat(row.pop("at")).tzinfo == UTC
    assert failure == {
        "role": "player",
        "tool": "campaign_command",
        "duration_ms": 0.5,
        "ok": False,
        "error": error,
    }
    assert success == {
        "role": "reviewer",
        "tool": "campaign_next",
        "duration_ms": 42.5,
        "ok": True,
    }


def test_unmarked_campaign_and_init_alias_are_excluded(tmp_path):
    root = tmp_path / "camp"
    path = root / "logs" / "calls"
    with pytest.raises(ValueError, match="outside"):
        Telemetry(path, root)
    assert not root.exists()

    log = Telemetry(path)
    log.record(role="player", tool="campaign_next", duration_ms=1)
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    with pytest.raises(ValueError, match="outside"):
        log.check(alias)
    Telemetry(tmp_path / "camp-sibling" / "calls", root)


def test_unpinned_log_checks_every_ancestor_on_each_append(tmp_path):
    path = tmp_path / "camp" / "sessions" / "one" / "log"
    log = Telemetry(path)
    (tmp_path / "camp").mkdir()
    (tmp_path / "camp" / "campaign.json").write_text("{}")
    with pytest.raises(ValueError, match="outside"):
        log.record(role="player", tool="unknown", duration_ms=1, error="oops")
    with pytest.raises(ValueError, match="outside"):
        Telemetry(path)
    assert not (tmp_path / "camp" / "sessions").exists()


def test_parent_references_cannot_hide_a_link_or_enter_a_campaign(tmp_path):
    root = tmp_path / "camp"
    subdir = root / "nested"
    subdir.mkdir(parents=True)
    (root / "campaign.json").write_text("{}")
    alias = tmp_path / "alias"
    alias.symlink_to(subdir)
    for parent in (subdir, alias):
        with pytest.raises(ValueError, match="Telemetry"):
            Telemetry(parent / ".." / "log")
    Telemetry(root / ".." / "log", root)


@pytest.mark.parametrize("kind", ["parent", "symlink", "dangling", "hardlink", "fifo", "directory"])
def test_linked_or_special_destinations_cannot_redirect_writes(tmp_path, kind):
    root = tmp_path / "camp"
    root.mkdir()
    victim = root / "evidence"
    victim.write_text("original")
    path = tmp_path / "logs" / "evidence"
    log = Telemetry(path)
    if kind == "parent":
        path.parent.symlink_to(root)
    else:
        path.parent.mkdir()
        if kind == "symlink":
            path.symlink_to(victim)
        elif kind == "dangling":
            path.symlink_to(root / "new")
        elif kind == "hardlink":
            path.hardlink_to(victim)
        elif kind == "fifo":
            os.mkfifo(path)
        else:
            path.mkdir()
    with pytest.raises(ValueError, match="Telemetry"):
        Telemetry(path)
    with pytest.raises(ValueError, match="Telemetry"):
        log.record(role="player", tool="campaign_next", duration_ms=1)
    assert victim.read_text() == "original"
    assert not (root / "new").exists()
