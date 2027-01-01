import json
import subprocess
from pathlib import Path

import pytest

import cli
from playtester import doctor


def test_doctor_cli_passes_output_format_and_exit_status(monkeypatch):
    def check(*, as_json):
        return int(as_json)

    monkeypatch.setattr(doctor, "run", check)
    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--json"]) == 1


@pytest.fixture
def installed(monkeypatch, tmp_path):
    monkeypatch.setenv("CLICOLOR_FORCE", "1")
    monkeypatch.setenv("FORCE_COLOR", "1")
    for name in (*doctor._CONSOLE_FILES, "runner/couchmix-wlproxy"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    path.chmod(0o755)
    monkeypatch.setattr(doctor, "CONSOLE", tmp_path)
    monkeypatch.setattr(doctor, "_RENDER", Path("/dev/null"))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: name)
    calls = []
    results = {
        ("auth", "--help"): (0, "  status [options]  Show status", ""),
        ("auth", "status", "--json"): (0, '{"loggedIn":true, "email":"private"}', "warning"),
        ("help", "login"): (0, "  --status  Check status", ""),
        ("login", "--status"): (0, "private", ""),
        ("login", "--help"): (0, "", "  status  Show login status"),
        ("login", "status"): (0, "", "Logged in with private"),
    }

    def run(args, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] <= 5 and kwargs["capture_output"]
        assert not kwargs.get("shell")
        assert kwargs["env"]["NO_COLOR"] == "1"
        assert not {"FORCE_COLOR", "CLICOLOR_FORCE"} & kwargs["env"].keys()
        if args[0] == doctor.sys.executable:
            assert args[1:3] == ["-I", "-c"] and "seccomp" in args[3]
            return subprocess.CompletedProcess(args, 0)
        calls.append(args)
        return subprocess.CompletedProcess(args, *results[tuple(args[1:])])

    monkeypatch.setattr(doctor.subprocess, "run", run)
    return calls, results


def test_healthy_and_private(installed, capsys):
    assert doctor.run(as_json=True) == 0
    output = capsys.readouterr().out
    assert "private" not in output
    report = json.loads(output)
    assert report["ok"] and all(r["status"] == "ready" for r in report["checks"].values())
    assert [cmd for cmd in installed[0] if "help" not in " ".join(cmd)] == [
        ["claude", "auth", "status", "--json"],
        ["agy", "login", "--status"],
        ["codex", "login", "status"],
    ]
    assert doctor.run() == 0
    output = capsys.readouterr().out
    assert "private" not in output and "optional" in output and "required" in output


def test_missing_tools(installed, monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda _: None)
    assert doctor.run(as_json=True) == 1
    report = json.loads(capsys.readouterr().out)
    assert not installed[0]
    assert report["checks"]["labwc"] == {"required": True, "status": "missing"}
    for name in ("agy", "pulseaudio", "parec", "ffmpeg"):
        assert report["checks"][name] == {"required": False, "status": "missing"}
    assert "halo-setup Dockerfile" in report["notes"][-1]
    assert "pulseaudio-utils" in report["notes"][-1]


def test_local_prerequisites(installed, tmp_path, monkeypatch):
    (tmp_path / "runner/couchmix-wlproxy").chmod(0o644)
    (tmp_path / "runner/jail.py").unlink()
    monkeypatch.setattr(doctor, "_RENDER", tmp_path / "missing")
    monkeypatch.setattr(doctor, "_seccomp", lambda: False)
    report = doctor.check()
    assert not report["ok"]
    for name in ("COUCHMIX_ROOT", "couchmix-wlproxy", "python3-seccomp", str(doctor._RENDER)):
        assert report["checks"][name]["status"] == "unavailable"


def test_signed_out_is_optional(installed):
    results = installed[1]
    results["auth", "status", "--json"] = (1, '{"loggedIn":false}', "")
    results["login", "--status"] = (1, "", "")
    results["login", "status"] = (1, "", "Not logged in")
    report = doctor.check()
    assert report["ok"]
    for name in ("claude", "agy", "codex"):
        assert report["checks"][name]["status"] == "unauthenticated"


def test_no_interactive_fallback(installed):
    calls, results = installed
    results["help", "login"] = (0, "Usage: agy login\nSign in now", "")
    assert doctor._auth("agy") == "unsupported"
    assert calls == [["agy", "help", "login"]]


def test_unrecognized_output(installed):
    results = installed[1]
    results["auth", "status", "--json"] = (0, '{"loggedIn":"false"}', "")
    results["login", "--status"] = (2, "", "")
    results["login", "status"] = (0, "Usage: codex login", "")
    assert all(doctor._auth(name) == "error" for name in ("claude", "agy", "codex"))


@pytest.mark.parametrize(
    "error, expected", [(OSError(), "error"), (subprocess.TimeoutExpired([], 5), "timeout")]
)
def test_probe_failure(installed, monkeypatch, error, expected):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(doctor.subprocess, "run", fail)
    report = doctor.check()
    assert report["checks"]["claude"]["status"] == expected
    assert report["checks"]["python3-seccomp"]["status"] == "unavailable"
