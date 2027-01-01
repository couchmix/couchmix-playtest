"""No real /proc entries, live controllers or signals are involved."""

import signal
import sys
from types import SimpleNamespace

import pytest

from playtester import autopilot_cleanup as cleanup
from playtester import live
from playtester.session import write_json


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    camp = tmp_path / "run"
    proc = tmp_path / "proc"
    proc.mkdir()
    camp.mkdir()
    write_json(camp / "campaign.json", {"phase": "done"})
    monkeypatch.setattr(cleanup, "_PROC", proc)
    sent, closed = [], []
    ready = set()

    class Poll:
        def register(self, fd, mask):
            self.fd = fd

        def poll(self, ms):
            return [self.fd] if self.fd in ready else []

    monkeypatch.setattr(cleanup, "select", SimpleNamespace(poll=Poll, POLLIN=1))
    monkeypatch.setattr(
        cleanup,
        "signal",
        SimpleNamespace(
            SIGTERM=signal.SIGTERM, pidfd_send_signal=lambda fd, sig: sent.append((fd, sig))
        ),
    )
    monkeypatch.setattr(
        cleanup,
        "os",
        SimpleNamespace(
            pidfd_open=lambda pid: 1000 + pid,
            close=closed.append,
            fsencode=cleanup.os.fsencode,
        ),
    )

    def daemon(name, pid, *, parent=camp, root="sessions", boot=False):
        folder = parent / root / name
        folder.mkdir(parents=True)
        cfg = folder / ".live-config.json"
        write_json(cfg, {"directory": str(folder), "socket": str(live._socket_path(folder))})
        if not boot:
            write_json(
                folder / "live.json",
                {
                    "session": str(folder),
                    "socket": str(live._socket_path(folder)),
                    "pid": pid,
                },
            )
        log = folder / "daemon.log"
        log.touch()
        fake = proc / str(pid)
        (fake / "fd").mkdir(parents=True)
        (fake / "fd/1").symlink_to(log)
        (fake / "exe").symlink_to(sys.executable)
        (fake / "cwd").symlink_to(cleanup.ROOT)
        (fake / "cmdline").write_bytes(
            b"python\0-m\0playtester.live\0--serve\0" + bytes(cfg) + b"\0"
        )
        ready.add(1000 + pid)
        return folder, fake

    return camp, daemon, ready, sent, closed


def test_nested_sessions_and_interrupted_boot(sandbox, tmp_path):
    camp, daemon, _, sent, closed = sandbox
    a, _ = daemon("custom/level 2", 11)
    daemon("starting", 13, boot=True)
    b, _ = daemon("other", 14, parent=tmp_path / "run-secondary")
    nested = camp / "sessions/nested"
    nested.mkdir()
    write_json(nested / "campaign.json", {})
    daemon("other", 15, parent=nested)
    # Malformed and outdated stopped metadata cannot redirect a signal.
    write_json(
        a / "live.json",
        {"stopped": True, "session": str(b), "socket": str(live._socket_path(b)), "pid": 14},
    )
    (camp / "sessions/alias").symlink_to(b)
    assert cleanup.stop_sessions(camp) == ["custom/level 2", "starting"]
    assert sorted(sent) == [(1011, signal.SIGTERM), (1013, signal.SIGTERM)]
    assert sorted(closed) == [1011, 1013]


def test_interrupted_replay_uses_the_launchers_python(sandbox, tmp_path, monkeypatch):
    camp, daemon, _, sent, closed = sandbox
    project = tmp_path / "project"
    launcher = project / ".venv/bin/python"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    monkeypatch.setattr(cleanup, "ROOT", project)
    _, proc = daemon("R001/replay", 16, root="reproductions", boot=True)
    (proc / "exe").unlink()
    (proc / "exe").symlink_to(launcher)
    nested = camp / "reproductions/nested"
    nested.mkdir()
    write_json(nested / "campaign.json", {})
    daemon("R001/replay", 17, parent=nested, root="reproductions")
    daemon("other", 18, root="evidence")
    assert cleanup.stop_sessions(camp) == ["reproductions/R001/replay"]
    assert sent == [(1016, signal.SIGTERM)] and closed == [1016]


def test_dead_process_and_inherited_log_are_harmless(sandbox):
    camp, daemon, _, sent, closed = sandbox
    folder, dead = daemon("gone", 19)
    (dead / "cmdline").unlink()
    (folder / "live.json").write_text("stale")
    _, child = daemon("child", 20)
    (child / "cmdline").write_bytes(b"unrelated\0")
    assert cleanup.stop_sessions(camp) == []
    assert sent == [] and sorted(closed) == [1019, 1020]


@pytest.mark.parametrize("root", ["sessions", "reproductions"])
def test_reject_symlinked_root(sandbox, tmp_path, root):
    camp, daemon, _, sent, _ = sandbox
    other = tmp_path / "other"
    daemon("run", 21, parent=other, root=root)
    (camp / root).symlink_to(other / root)
    with pytest.raises(ValueError, match="unlinked"):
        cleanup.stop_sessions(camp)
    assert not sent


@pytest.mark.parametrize("kind", ["directory", "socket", "link", "cwd", "exe"])
def test_bad_owner_surfaces_error_after_stopping_siblings(sandbox, tmp_path, kind):
    camp, daemon, _, sent, _ = sandbox
    folder, proc = daemon("unsafe", 30)
    daemon("other", 31)
    cfg = folder / ".live-config.json"
    if kind == "link":
        cfg.rename(tmp_path / "outside")
        cfg.symlink_to(tmp_path / "outside")
    elif kind in ("cwd", "exe"):
        (proc / kind).unlink()
        (proc / kind).symlink_to(tmp_path)
    else:
        write_json(cfg, {kind: str(tmp_path)})
    with pytest.raises(RuntimeError, match="unsafe"):
        cleanup.stop_sessions(camp)
    assert sent == [(1031, signal.SIGTERM)]


def test_unresponsive_daemon_is_reported_and_handles_closed(sandbox):
    camp, daemon, ready, sent, closed = sandbox
    daemon("hung", 38)
    daemon("ok", 39)
    ready.remove(1038)
    with pytest.raises(RuntimeError, match="hung .*still running"):
        cleanup.stop_sessions(camp)
    assert len(sent) == 2 and sorted(closed) == [1038, 1039]
