"""Optional MCP call log, kept outside all campaign evidence."""

import json
import os
import stat
from contextlib import ExitStack, suppress
from pathlib import Path

from . import state


def _stat(directory, name):
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Telemetry log must be a regular file without symbolic or hard links")


class Telemetry:
    def __init__(self, path: Path, campaign: Path | None = None):
        path = Path(path).expanduser().absolute()
        if ".." in path.parts and any(parent.is_symlink() for parent in path.parents):
            raise ValueError("Telemetry log directories cannot be symbolic links")
        self.path = Path(os.path.abspath(path))
        if not self.path.name or self.path.name == "campaign.json":
            raise ValueError("Choose a telemetry log filename other than campaign.json")
        self.check(campaign)

    def check(self, campaign: Path | None = None):
        """Check even a proposed campaign root, before init creates its marker."""
        if campaign is not None and self.path.is_relative_to(campaign.resolve()):
            raise ValueError("Telemetry log must be outside the campaign directory")
        self._validate_or_append()

    def record(self, *, role: str, tool: str, duration_ms: float, error: str | None = None):
        row = {
            "at": state.now(),
            "role": role,
            "tool": tool,
            "ok": error is None,
            "duration_ms": duration_ms,
        }
        if error is not None:
            row["error"] = error
        self._validate_or_append(json.dumps(row) + "\n")

    def _validate_or_append(self, line: str | None = None):
        # Walk from / using directory descriptors so a changed link cannot redirect
        # either mkdir or the append. With no line, validate without creating anything.
        with ExitStack() as stack:
            directory = None
            flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
            for part in self.path.parent.parts:
                try:
                    directory = os.open(part, flags, dir_fd=directory)
                except NotADirectoryError as exc:
                    raise ValueError("Telemetry log needs directories without symlinks") from exc
                except FileNotFoundError:
                    if line is None:
                        return
                    with suppress(FileExistsError):
                        os.mkdir(part, 0o700, dir_fd=directory)
                    directory = os.open(part, flags, dir_fd=directory)
                stack.callback(os.close, directory)
                if _stat(directory, "campaign.json"):
                    raise ValueError("Telemetry log must be outside all campaign directories")

            name = self.path.name
            if info := _stat(directory, name):
                _check_file(info)
            if line is not None:
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(name, flags, 0o600, dir_fd=directory)
                with os.fdopen(fd, "a", encoding="utf-8") as stream:
                    _check_file(os.fstat(fd))
                    stream.write(line)
