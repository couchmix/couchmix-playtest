"""Exercise actual process boundaries with disposable shims, without agent CLIs."""

import fcntl
import json
import shlex
import sys
import time
from pathlib import Path

import pytest

from playtester import autopilot_runners as adapters

_PROMPT = "Look at the clip.\nDo not expand $HOME."
_PROBE = """
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
config = os.environ.get("PLAYTEST_MCP_CONFIG")
if "--mcp-config" in args:
    config = args[args.index("--mcp-config") + 1]
Path("probe.json").write_text(json.dumps({
    "args": args, "input": sys.stdin.read(),
    "keys": [k for k in os.environ if k.startswith("PLAYTEST_")],
    "dirs": [os.environ.get(k, "") for k in ("PWD", "OLDPWD")],
    "path": config, "config": json.loads(Path(config).read_text()) if config else None,
}))
print(json.dumps({"type": "result", "is_error": False, "result": "verified"}))
"""


@pytest.fixture
def stage(tmp_path, monkeypatch):
    cwd = tmp_path / "work"
    cwd.mkdir(mode=0o700)
    log = tmp_path / "stage.jsonl"
    log.touch(mode=0o600)
    # Never fall through to installed tools, even when the shim has a bug.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("claude", "agy", "bwrap", "custom"):
        path = tmp_path / name
        path.write_text(f"#!{sys.executable}\n" + _PROBE)
        path.chmod(0o700)
    return {"cwd": cwd, "log": log, "prompt": _PROMPT, "timeout": 5}


@pytest.mark.parametrize("name,role", [("claude", "blind-player"), ("cmd", "reviewer")])
def test_role_is_pinned_in_private_ephemeral_config(stage, tmp_path, name, role):
    campaign = tmp_path / "test campaign"
    campaign.mkdir()
    telemetry = tmp_path / "calls.jsonl"
    runner = (
        adapters.Runner("claude", model="demo")
        if name == "claude"
        else adapters.Runner("cmd", command='custom "a b" $HOME')
    )
    result = adapters.run(runner, campaign=campaign, role=role, telemetry=telemetry, **stage)
    assert result.ok and result.exit_code == 0 and result.duration_s >= 0
    assert Path(result.log_path) == stage["log"] and "verified" in stage["log"].read_text()
    assert Path(result.telemetry_path) == telemetry
    probe = json.loads((stage["cwd"] / "probe.json").read_text())
    config = Path(probe["path"])
    assert not config.is_relative_to(stage["cwd"]) and not config.exists()
    servers = probe["config"]["mcpServers"]
    assert list(servers) == ["couchmix-playtest"]
    server = servers["couchmix-playtest"]
    deadline = float(server["env"]["PLAYTEST_SLICE_DEADLINE"])
    assert 0 < deadline - time.monotonic() <= stage["timeout"]
    assert Path(server["command"]).is_absolute() and Path(server["command"]).name == "playtest"
    args = server["args"]
    assert args[0] == "mcp"
    assert dict(zip(args[1::2], args[2::2], strict=True)) == {
        "--campaign": str(campaign),
        "--role": role,
        "--telemetry-log": str(telemetry),
    }
    args = probe["args"]
    if name == "cmd":
        assert args == ["a b", "$HOME"] and probe["input"].rstrip() == _PROMPT
    else:
        assert {"-p", "--restricted", "--strict-mcp-config", "--no-session-persistence"} <= set(
            args
        )
        assert args[args.index("--permission-mode") + 1] == "dontAsk"
        assert args[args.index("--model") + 1] == "demo"
        assert args[args.index("--allowedTools") + 1] == "mcp__couchmix-playtest"
        assert args[args.index("--tools") + 1] == "Read" and "Bash" not in " ".join(args)
        assert probe["input"].rstrip() == _PROMPT


@pytest.mark.parametrize("name", ["agy", "cmd"])
def test_cold_watcher_has_no_inherited_campaign_access(stage, name, monkeypatch):
    for key in ("PLAYTEST_MCP_CONFIG", "PLAYTEST_TELEMETRY_LOG", "PLAYTEST_OTHER", "PWD", "OLDPWD"):
        monkeypatch.setenv(key, "/hidden-campaign")
    runner = (
        adapters.Runner("agy", model="demo")
        if name == "agy"
        else adapters.Runner("cmd", command="custom")
    )
    result = adapters.run(runner, **stage)
    assert result.ok and not result.telemetry_path
    probe = json.loads((stage["cwd"] / "probe.json").read_text())
    assert not probe["keys"] and probe["config"] is None
    assert "hidden-campaign" not in str(probe)
    if name == "agy":
        args = probe["args"]
        assert {"--sandbox", "--no-server", "--disable-slash-commands", "--unshare-pid"} <= set(
            args
        )
        assert "--dev-bind" not in args and args.count("--bind") == 1
        assert args[args.index("--bind") + 1 : args.index("--bind") + 3] == [str(stage["cwd"])] * 2
        assert args[args.index("--model") + 1] == "demo"
        assert "--dangerously-skip-permissions" not in args
        assert args[args.index("--input-format") + 1] == "text"
        assert probe["input"].endswith(_PROMPT)
        policy = json.loads(args[args.index("--settings") + 1])
        assert not policy["allowNonWorkspaceAccess"]
        assert "mcp(*)" in policy["permissions"]["deny"]
        profile = next((stage["cwd"] / ".agents/agents").glob("*.md")).read_text()
        assert "inheritCustomizations: false" in profile and "mcpServers" not in profile


@pytest.mark.parametrize("role", ["player", "reviewer", "blind-player"])
def test_agy_actors_mask_global_servers_and_have_no_file_or_shell_tools(stage, tmp_path, role):
    config = tmp_path / ".gemini/config"
    config.mkdir(parents=True)
    stage["prompt"] = _PROMPT + "x" * 140_000
    result = adapters.run(
        adapters.Runner("agy"),
        **stage,
        campaign=tmp_path / "camp",
        telemetry=tmp_path / "events",
        role=role,
    )
    assert result.ok
    probe = json.loads((stage["cwd"] / "probe.json").read_text())
    args = probe["args"]
    assert args[args.index("--input-format") + 1] == "text"
    assert "campaign_next" in probe["input"] and probe["input"].endswith(stage["prompt"])
    assert args[args.index("--tmpfs") + 1] == str(config)
    name = args[args.index("--agent") + 1]
    profile = (stage["cwd"] / ".agents/agents" / f"{name}.md").read_text()
    assert "inheritCustomizations: false" in profile and "tools: []" in profile
    (server,) = json.loads(profile.split("mcpServers: ")[1].splitlines()[0])
    assert server["args"][4] == role and server["name"] == "couchmix-playtest"
    policy = json.loads(args[args.index("--settings") + 1])
    assert set(policy["permissions"]["deny"]) == {"command(*)", "read_file(*)", "write_file(*)"}


@pytest.mark.parametrize("payload", [None, {"status": "FAILED"}])
def test_failed_provider_result_with_zero_exit(stage, tmp_path, payload):
    shim = tmp_path / "bwrap"
    event = json.dumps({"event": "result", "result": payload})
    shim.write_text(f"#!{sys.executable}\nprint({event!r})")
    result = adapters.run(adapters.Runner("agy"), **stage)
    assert result.exit_code == 0 and not result.ok


@pytest.mark.parametrize("name,role", [("agy", "invalid"), ("cmd", None)])
def test_incomplete_or_unsupported_actor_never_starts(stage, tmp_path, name, role):
    (tmp_path / "camp").mkdir()
    runner = adapters.Runner(name, command="custom")
    with pytest.raises(ValueError):
        adapters.run(
            runner,
            campaign=tmp_path / "camp",
            role=role,
            telemetry=tmp_path / "calls.jsonl",
            **stage,
        )
    assert not (stage["cwd"] / "probe.json").exists()


def _script(code):
    return adapters.Runner("cmd", command=shlex.join([sys.executable, "-c", code]))


def test_wrapper_failure_is_returned_with_transcript(stage):
    result = adapters.run(_script('print("failed stage"); raise SystemExit(7)'), **stage)
    assert not result.ok and result.exit_code == 7
    assert "failed stage" in stage["log"].read_text()


def test_timeout_stops_descendants_even_if_leader_exits_first(stage):
    # The child outlives a SIGTERM to the leader. Its file lock survives until it dies.
    runner = _script("""
import fcntl, os, signal, time
if not os.fork():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open("lease", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write("ready")
        f.flush()
        time.sleep(10)
else:
    time.sleep(10)
""")
    stage["timeout"] = 0.75
    result = adapters.run(runner, **stage)
    assert not result.ok and result.duration_s < 9
    with (stage["cwd"] / "lease").open() as lease:
        assert lease.read() == "ready"
        deadline = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    pytest.fail("timed out runner left its child running")
                time.sleep(0.01)
