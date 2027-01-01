"""Single-use agent processes. Only campaign actors get an MCP configuration."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .game import ROOT


@dataclass(frozen=True)
class Runner:
    name: str
    model: str = ""
    command: str = ""
    effort: str = "high"

    @property
    def label(self):
        return f"{self.name}/{self.model or 'default'}"

    def validate(self, *, viewer):
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError("Invalid runner effort")
        if self.name == "cmd":
            if not shlex.split(self.command):
                raise ValueError(
                    "cmd requires a trusted --player-cmd, --watcher-cmd or --reviewer-cmd"
                )
        elif self.name != "agy" and (self.name != "claude" or viewer):
            raise ValueError("Expected claude, agy or cmd for actors and agy or cmd for film")
        if not isinstance(self.model, str) or self.model.startswith("-"):
            raise ValueError("Invalid model name")


@dataclass(frozen=True)
class StageResult:
    ok: bool
    exit_code: int | None
    duration_s: float
    log_path: str
    telemetry_path: str | None
    summary: str


def _config(path, campaign, role, telemetry, deadline):
    if role not in ("blind-player", "player", "reviewer") or not campaign or not telemetry:
        raise ValueError("Campaign stages require a pinned campaign, role and external telemetry")
    server = {
        "command": str(ROOT / "playtest"),
        "env": {"PLAYTEST_SLICE_DEADLINE": str(deadline)},
        "args": [
            "mcp",
            "--campaign",
            str(campaign.resolve()),
            "--role",
            role,
            "--telemetry-log",
            str(telemetry.resolve()),
        ],
    }
    path.write_text(json.dumps({"mcpServers": {"couchmix-playtest": server}}))


def _agy_process(cwd, actor):
    """Hide startup servers. Only the actor's pinned MCP needs the game runtime."""
    if actor:
        profile = Path.home() / ".gemini/config"
        if not os.path.lexists(profile):
            return ["agy"]
        if profile.resolve() != profile or not profile.is_dir():
            raise ValueError("Cannot isolate the agy configuration directory")
        # Xwayland needs a socket directory owned by root or the mapped user.
        sockets = "/tmp/.X11-unix"
        args = ["bwrap", "--die-with-parent", "--dev-bind", "/", "/", "--tmpfs", str(profile)]
        if Path(sockets).is_dir():
            args.extend(["--tmpfs", sockets, "--chmod", "1777", sockets])
        return [*args, "--", "agy"]

    # Headless agy may allow reads outside its workspace. Start with an empty
    # filesystem so a path in the footage cannot point it to a campaign or game.
    executable = shutil.which("agy")
    if not executable:
        raise FileNotFoundError("agy not found")
    args = [
        "bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ]
    for path in ("/usr", "/etc", "/lib", "/lib64", "/bin"):
        if Path(path).exists():
            args.extend(["--ro-bind", path, path])
    login = Path.home() / ".gemini/antigravity-cli/antigravity-oauth-token"
    if login.is_file():
        args.extend(["--ro-bind", str(login), str(login)])
    return [
        *args,
        "--ro-bind",
        executable,
        "/opt/agy",
        "--bind",
        str(cwd),
        str(cwd),
        "--chdir",
        str(cwd),
        "--",
        "/opt/agy",
    ]


def _agy(cwd, config, prompt, model, effort):
    """Give agy a disposable main agent. Hide startup MCP servers, too."""
    from uuid import uuid4

    actor = config.exists()
    name = "stage-" + uuid4().hex
    agent = {
        "name": name,
        "description": "Single restricted playtest stage",
        "mainAgent": True,
        "subagent": False,
        "inheritCustomizations": False,
        "excludeDefaultComponents": True,
        "tools": [] if actor else ["read_file", "write_file"],
    }
    if actor:
        from .mcp_server import TOOLS, Access

        server = json.loads(config.read_text())["mcpServers"]["couchmix-playtest"]
        agent["mcpServers"] = [dict(name="couchmix-playtest", eager=True, **server)]
        deny = ["command(*)", "read_file(*)", "write_file(*)"]
        allow = ["mcp(couchmix-playtest/*)"]
        access = Access(role=server["args"][4])
        schemas = {t["name"]: t["inputSchema"] for t in TOOLS if access.visible(t["name"])}
        prompt = (
            "Use call_mcp_tool with ServerName couchmix-playtest and exact Arguments. "
            "These are the input schemas.\n"
            + json.dumps(schemas, separators=(",", ":"))
            + "\n"
            + prompt
        )
    else:
        deny = ["command(*)", "mcp(*)"]
        for root in (
            Path.home() / ".gemini",
            "/proc",
            "/etc",
            "/dev",
            "/usr",
            "/opt",
            "/lib",
            "/lib64",
            "/bin",
        ):
            deny.extend([f"read_file({root}/**)", f"write_file({root}/**)"])
        allow = [f"read_file({cwd}/packet.md)", f"write_file({cwd}/observations.json)"]
        allow.extend(f"read_file({clip})" for clip in cwd.glob("clip-*.mp4"))
        prompt = f"Use absolute paths in {cwd}. Read {cwd}/packet.md first.\n" + prompt
    settings = {
        "allowNonWorkspaceAccess": False,
        "trustedWorkspaces": [str(cwd)],
        "toolPermission": "request-review",
        "permissions": {"allow": allow, "deny": deny},
    }
    agents = cwd / ".agents" / "agents"
    agents.mkdir(parents=True)
    header = "\n".join(f"{k}: {json.dumps(v)}" for k, v in agent.items())
    (agents / f"{name}.md").write_text(
        f"---\n{header}\n---\n# System Prompt\nUse only the supplied tools for this task.\n"
    )
    return [
        *_agy_process(cwd, actor),
        "--agent",
        name,
        "--settings",
        json.dumps(settings),
        "--mode",
        "accept-edits",
        "--no-server",
        "--sandbox",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
        "--effort",
        effort,
        *model,
        "--input-format",
        "text",
    ], prompt


def _stop(process):
    # A CLI may already have exited, leaving MCP workers in its group.
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            process.poll()
            os.killpg(process.pid, 0)
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _execute(args, env, prompt, cwd, log, timeout):
    with log.open("ab") as output:
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=output,
            cwd=cwd,
            start_new_session=True,
            env=env,
        )
        try:
            process.communicate(prompt.encode(), timeout=timeout)
            return process.returncode
        except subprocess.TimeoutExpired:
            return None
        finally:
            _stop(process)


def _reported_error(log):
    """Some CLIs exit zero but end their event stream with a failed result."""
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - (1 << 20)))
        for line in reversed(stream.read().splitlines()):
            if not line.startswith(b"{"):
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if row.get("type") == "result":
                return row.get("is_error") is True
            if row.get("event") == "result":
                result = row.get("result")
                return not isinstance(result, dict) or result.get("status") != "SUCCESS"
    return False


def run(
    runner: Runner,
    *,
    prompt: str,
    cwd: Path,
    log: Path,
    timeout: float,
    campaign: Path | None = None,
    role: str | None = None,
    telemetry: Path | None = None,
) -> StageResult:
    viewer = campaign is role is telemetry is None
    runner.validate(viewer=viewer)
    started = time.monotonic()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PLAYTEST_") and k not in {"PWD", "OLDPWD", "PYTHONPATH"}
    }
    model = ["--model", runner.model] if runner.model else []
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="actor-") as tmp:
        config = Path(tmp) / "mcp.json"
        if not viewer:
            _config(config, campaign, role, telemetry, started + timeout)
        if runner.name == "claude":
            args = [
                "claude",
                "-p",
                "--restricted",
                "--strict-mcp-config",
                "--mcp-config",
                str(config),
                "--tools",
                "Read",
                "--allowedTools",
                "mcp__couchmix-playtest",
                "--permission-mode",
                "dontAsk",
                "--no-session-persistence",
                "--output-format",
                "stream-json",
                "--verbose",
                *model,
            ]
        elif runner.name == "agy":
            args, prompt = _agy(cwd, config, prompt, model, runner.effort)
        else:
            args = shlex.split(runner.command)
            if not viewer:
                env["PLAYTEST_MCP_CONFIG"] = str(config)
        try:
            code = _execute(args, env, prompt, cwd, log, timeout)
            failed = code == 0 and runner.name != "cmd" and _reported_error(log)
            summary = "timed out" if code is None else f"exit {code}"
            if failed:
                summary = "runner reported failure"
        except OSError as exc:
            code, summary, failed = None, f"runner failed ({exc.strerror})", True
    return StageResult(
        code == 0 and not failed,
        code,
        round(time.monotonic() - started, 3),
        str(log),
        str(telemetry) if telemetry else None,
        summary,
    )
