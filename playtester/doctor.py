"""Read-only installation checks. Never log agent account details or start a model."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .proxy import CONSOLE
from .runtime import SYSTEM_SITE

_REQUIRED = ("cc", "labwc", "grim", "wlr-randr", "bwrap")
_OPTIONAL = ("wlrctl", "zstd", "ffmpeg", "ffprobe", "pulseaudio", "parec")
_RENDER = Path("/dev/dri/renderD128")
_CONSOLE_FILES = (
    "setup/labwc/rc.xml",
    "input/couchmix_input.py",
    "input/virtualpad.py",
    "runner/jail.py",
    "runner/manifest.py",
    "runner/wayland.py",
)
# Confirm the read-only command exists first. Never fall back to interactive login.
_AUTH = {
    "claude": (["auth", "--help"], "status", ["auth", "status", "--json"]),
    "agy": (["help", "login"], "--status", ["login", "--status"]),
    "codex": (["login", "--help"], "status", ["login", "status"]),
}


def _probe(args):
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLICOLOR_FORCE")}
    return subprocess.run(
        args,
        env={**env, "NO_COLOR": "1"},
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=5,
    )


def _auth(name):
    exe = shutil.which(name)
    if not exe:
        return "missing"
    help_args, command, status_args = _AUTH[name]
    try:
        help_ = _probe([exe, *help_args])
        usage = help_.stdout + "\n" + help_.stderr
        if help_.returncode or not re.search(rf"(?m)^\s*{re.escape(command)}\s", usage):
            return "unsupported"
        status = _probe([exe, *status_args])
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "error"
    if name == "agy":  # login --status documents 0 for signed in and 1 otherwise.
        return {0: "ready", 1: "unauthenticated"}.get(status.returncode, "error")
    if name == "claude":
        try:
            data = json.loads(status.stdout)
        except ValueError:
            return "error"
        logged_in = data.get("loggedIn") if isinstance(data, dict) else None
        if logged_in is False:
            return "unauthenticated"
        if logged_in is True and status.returncode == 0:
            return "ready"
    else:
        text = status.stdout + "\n" + status.stderr
        if re.search(r"(?im)^not logged in\b", text):
            return "unauthenticated"
        if status.returncode == 0 and re.search(r"(?im)^logged in\b", text):
            return "ready"
    return "error"


def _seccomp():
    # Test the actual binding in this interpreter, including its shared libraries.
    code = "import sys; sys.path.append(sys.argv[1]); from seccomp import SyscallFilter"
    try:
        return _probe([sys.executable, "-I", "-c", code, SYSTEM_SITE]).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def check():
    """Only runtime prerequisites affect the exit status. Features are independent."""
    checks = {}

    def add(name, ready, hint):
        checks[name] = {"required": True, "status": "ready" if ready else "unavailable"}
        if not ready:
            checks[name]["hint"] = hint

    for name in (*_REQUIRED, *_OPTIONAL):
        binary = os.getenv("CC", name) if name == "cc" else name
        checks[name] = {
            "required": name in _REQUIRED,
            "status": "ready" if shutil.which(binary) else "missing",
        }
    add("python3-seccomp", _seccomp(), "Install python3-seccomp for the runtime interpreter.")
    add(
        "COUCHMIX_ROOT",
        all((CONSOLE / path).is_file() for path in _CONSOLE_FILES),
        f"Set COUCHMIX_ROOT to a console checkout. Checked {CONSOLE.parent}",
    )
    proxy = CONSOLE / "runner/couchmix-wlproxy"
    add("couchmix-wlproxy", proxy.is_file() and os.access(proxy, os.X_OK), f"Build {proxy}")
    add(
        str(_RENDER),
        _RENDER.is_char_device() and os.access(_RENDER, os.R_OK | os.W_OK),
        "Check GPU passthrough and render device permissions.",
    )
    for name in _AUTH:
        checks[name] = {"required": False, "status": _auth(name)}
    notes = ["Agent checks use local login status only. Model access and quota are untested."]
    if any(checks[name]["status"] != "ready" for name in ("pulseaudio", "parec")):
        notes.append(
            "Audio capture needs pulseaudio and parec. Add pulseaudio and pulseaudio-utils to "
            "the host halo-setup Dockerfile so they survive container restarts."
        )
    ok = all(c["status"] == "ready" for c in checks.values() if c["required"])
    return {"ok": ok, "checks": checks, "notes": notes}


def run(*, as_json=False):
    report = check()
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{'Check':23} {'Role':10} Status")
        for name, row in report["checks"].items():
            role = "required" if row["required"] else "optional"
            print(f"{name:23} {role:10} {row['status']:18} {row.get('hint', '')}".rstrip())
        print(*report["notes"], sep="\n")
    return int(not report["ok"])
