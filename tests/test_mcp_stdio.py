"""Exercise the public stdio entry point with multiple calls in one server process."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from playtester.campaign import init_campaign

PLAYTEST = Path(__file__).resolve().parents[1] / "playtest"


@pytest.fixture
def camp(tmp_path, game):
    directory = tmp_path / "camp"
    init_campaign(game.repo, directory)
    return directory


def serve(camp, calls, *options):
    if camp is not None:
        options = ("--campaign", camp, "--role", "blind-player", *options)
    messages = [
        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": params}
        for i, params in enumerate(calls)
    ]
    return subprocess.run(
        [PLAYTEST, "mcp", *options],
        input="".join(json.dumps(message) + "\n" for message in messages),
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )


def test_stdio_recovers_and_records_every_error_verbatim(camp, tmp_path, monkeypatch):
    log = tmp_path / "calls.ndjson"
    # Explicit flags take precedence over the environment.
    monkeypatch.setenv("PLAYTEST_TELEMETRY_LOG", str(camp / "ignored"))
    other = {"campaign": str(tmp_path)}
    proposed = {"directory": str(tmp_path)}
    failures = [
        (["malformed params"], "params"),
        ({"name": "campaign_next", "arguments": []}, "object"),
        (
            {"name": "campaign_command", "arguments": {"args": ["unknown-command"]}},
            "unknown-command",
        ),
        ({"name": "campaign_command", "arguments": {"args": ["resume", "--help"]}}, "--no-audio"),
        (
            {"name": "campaign_note", "arguments": {"campaign": str(camp), "phase": "critique"}},
            "blind-player",
        ),
        ({"name": "campaign_finding_list", "arguments": other}, "pinned"),
        # Neither a malformed nor a forbidden init can suppress logging by naming the log's parent.
        ({"name": "campaign_init", "arguments": proposed}, "target"),
        ({"name": "campaign_init", "arguments": {**proposed, "target": "unused"}}, "blind-player"),
    ]
    calls = [params for params, _ in failures]
    calls.append({"name": "campaign_finding_list", "arguments": {"campaign": str(camp)}})
    process = serve(camp, calls, "--telemetry-log", log)
    assert process.returncode == 0, process.stderr
    assert not (camp / "ignored").exists()
    # argparse help must stay in a single MCP error, never print to the protocol stream.
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(replies) == len(records) == len(calls)
    for i, (reply, row) in enumerate(zip(replies, records, strict=True)):
        assert reply["jsonrpc"] == "2.0" and reply["id"] == i
        result = reply["result"]
        payload = json.loads(result["content"][0]["text"])
        assert row["role"] == "blind-player" and row["duration_ms"] >= 0
        if isinstance(calls[i], dict):
            assert row["tool"] == calls[i]["name"]
        if i < len(failures):
            assert result["isError"] and not row["ok"]
            assert row["error"] == payload["error"]
            assert failures[i][1] in row["error"]
        else:
            assert not result["isError"] and row["ok"] and "error" not in row
            assert payload["findings"] == []


def test_stdio_uses_telemetry_environment_variable(camp, tmp_path, monkeypatch):
    log = tmp_path / "logs" / "calls.ndjson"
    monkeypatch.setenv("PLAYTEST_TELEMETRY_LOG", str(log))
    process = serve(camp, [{"name": "campaign_next", "arguments": {}}])
    assert process.returncode == 0, process.stderr
    row = json.loads(log.read_text())
    assert row["tool"] == "campaign_next" and not row["ok"] and "campaign" in row["error"]


def test_actor_countdown_is_ephemeral_and_optional(camp, monkeypatch):
    call = {"name": "campaign_next", "arguments": {"campaign": str(camp)}}

    def payload():
        result = json.loads(serve(camp, [call]).stdout)["result"]
        return json.loads(result["content"][0]["text"])

    monkeypatch.setenv("PLAYTEST_SLICE_DEADLINE", str(time.monotonic() + 60))
    assert 0 < payload()["slice_seconds_left"] <= 60
    monkeypatch.setenv("PLAYTEST_SLICE_DEADLINE", "bad")
    assert "slice_seconds_left" not in payload()
    monkeypatch.delenv("PLAYTEST_SLICE_DEADLINE")
    assert "slice_seconds_left" not in payload()
    assert all("slice_seconds_left" not in p.read_text() for p in camp.glob("*.json"))


def test_timing_batches_cannot_outlive_a_slice(camp, monkeypatch):
    args = [
        "difficulty",
        str(camp),
        "run",
        "--attempt",
        "A01",
        "--success-box",
        "1",
        "2",
        "10",
        "10",
    ]
    call = {"name": "campaign_command", "arguments": {"args": args}}
    monkeypatch.setenv("PLAYTEST_SLICE_DEADLINE", str(time.monotonic() + 60))
    result = json.loads(serve(camp, [call]).stdout)["result"]
    assert (
        result["isError"]
        and "Run difficulty measurements separately" in result["content"][0]["text"]
    )
    args[2:] = ["list"]
    assert not json.loads(serve(camp, [call]).stdout)["result"]["isError"]


def test_stdio_rejects_local_telemetry_at_startup_without_writing(camp, monkeypatch):
    log = camp / "logs" / "calls.ndjson"
    monkeypatch.setenv("PLAYTEST_TELEMETRY_LOG", str(log))
    before = {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()}
    process = serve(camp, [])
    assert process.returncode != 0 and "outside" in process.stderr
    assert not process.stdout and not log.parent.exists()
    assert {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("existing", [False, True])
def test_unpinned_init_cannot_create_a_campaign_around_the_log(tmp_path, game, existing):
    directory = tmp_path / "proposed"
    log = directory / "calls.ndjson"
    if existing:
        directory.mkdir()
        log.write_text('{"ok":true}\n')
    args = {"target": str(game.repo), "directory": str(directory)}
    calls = [{"name": "campaign_init", "arguments": args}]
    process = serve(None, calls, "--telemetry-log", log)
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)["result"]
    assert result["isError"] and "outside" in result["content"][0]["text"]
    if existing:
        assert list(directory.iterdir()) == [log] and log.read_text() == '{"ok":true}\n'
    else:
        assert not directory.exists()
