"""Save provenance, reliable exports and short-tail input replay."""

import os
import shutil
import signal
import subprocess
from unittest.mock import Mock, call

import pytest
from PIL import Image

from playtester import live, runtime, snapshots
from playtester.campaign import init_campaign
from playtester.proxy import CONSOLE
from playtester.review import load_trace
from playtester.session import write_json


def stopped(folder, game, **kwargs):
    save = folder / "save-snapshot" / "save"
    save.mkdir(parents=True)
    (save / "hud").write_text("unlocked")
    Image.new("RGB", (20, 10)).save(folder / "final.jpg")
    trace = {
        "mode": "live",
        "state": "complete",
        "game": game.serializable(),
        "frames": [{"file": "final.jpg", "id": 4, "ticks": 60}],
        **kwargs,
    }
    write_json(folder / "trace.json", trace)
    return trace


def test_seed_inheritance_override_and_lineage(tmp_path, pad_game_fixture):
    game = pad_game_fixture
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)
    start = camp / "sessions" / "gate"
    stopped(start, game)
    snapshots.capture(camp, "Gate", "gate", "Two paths ahead")
    snapshot = camp / "snapshots" / "Gate"
    path, origin = live.resolve_seed(game, snapshot)
    assert path == snapshot
    assert origin == {
        "save_from": str(snapshot),
        "snapshot": "Gate",
        "snapshot_source": {"session": "gate", "frame": 4},
    }
    branch = camp / "sessions" / "water"
    replay = stopped(branch, game, **origin)
    assert live.resolve_seed(game, replay=replay) == (snapshot, origin)
    for parent in [branch, branch / "save-snapshot"]:
        path, meta = live.resolve_seed(game, parent)
        assert path == branch / "save-snapshot"
        assert meta == {**origin, "save_from": str(parent)}
        assert live.resolve_seed(game, replay=meta) == (path, meta)
    (snapshot / "save" / "hud").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        live.resolve_seed(game, replay=replay)
    (snapshot / "snapshot.json").unlink()
    with pytest.raises(ValueError, match="named snapshot"):
        live.resolve_seed(game, snapshot)
    assert live.resolve_seed(game, start, replay=replay) == (
        start / "save-snapshot",
        {"save_from": str(start)},
    )
    assert live.resolve_seed(game, replay={}) == (None, {})


def test_missing_incompatible_and_unflushed_seeds_fail_before_start(tmp_path, pad_game_fixture):
    game = pad_game_fixture
    old = tmp_path / "old"
    stopped(old, game, save_from=str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="--save-from"):
        live.start_session(game.repo, tmp_path / "new", replay_from=old, until=0)
    assert not (tmp_path / "new").exists()
    for bad in ({"slug": "other"}, {"slug": game.slug, "device": "keyboard"}):
        write_json(old / "trace.json", {"game": bad})
        with pytest.raises(ValueError, match="different game or input device"):
            live.resolve_seed(game, old)
    for bad in ({"state": "running"}, {"save_export": {"clean": False}}):
        write_json(old / "trace.json", bad)
        with pytest.raises(ValueError, match="clean"):
            live.resolve_seed(game, old / "save-snapshot")


def test_safe_tree_rejects_links_and_special_files(tmp_path, game):
    save = tmp_path / "save"
    save.mkdir()
    assert not runtime.validate_save_tree(tmp_path)
    data = save / "level"
    data.write_text("two")
    assert runtime.validate_save_tree(tmp_path)
    shared = tmp_path / "shared"
    shared.symlink_to(save)
    with pytest.raises(ValueError, match="directory"):
        live.resolve_seed(game, tmp_path)
    shared.unlink()
    shared.mkdir()
    bad = shared / "bad"
    bad.symlink_to(data)
    with pytest.raises(ValueError, match="link"):
        runtime.validate_save_tree(tmp_path)
    bad.unlink()
    os.mkfifo(bad)
    with pytest.raises(ValueError, match="special file"):
        runtime.validate_save_tree(tmp_path)


def test_forced_shutdown_is_never_a_clean_export(tmp_path, game, monkeypatch):
    dest = tmp_path / "save-snapshot"
    renderer = runtime.CouchmixRuntime(game, tmp_path, tmp_path, Mock(), save_export=dest)
    renderer.proc = Mock(returncode=0)
    renderer.proc.poll.return_value = None
    renderer.proc.wait.side_effect = [subprocess.TimeoutExpired("slow game", 8), 0]
    monkeypatch.setattr(runtime.shutil, "which", lambda _: None)
    monkeypatch.setattr(runtime, "_signal_tree", Mock())
    renderer.close()
    assert not dest.exists() and renderer.save_status["clean"] is False


@pytest.mark.runtime
def test_seeded_web_replay_preserves_personal_shared_and_browser_saves(tmp_path, pad_game_fixture):
    if (
        not all(shutil.which(c) for c in ("labwc", "grim", "wlr-randr", "wlrctl", "bwrap", "cc"))
        or not (CONSOLE / "input/couchmix_input.py").is_file()
        or not any(runtime.WEB_RUNTIME_CACHE.glob("web-runtime-*"))
    ):
        pytest.skip("Universal Couchmix stack + web runtime required")
    repo = pad_game_fixture.repo
    # Each launch reads the previous count from all three stores, then increments
    # them on disk. One launch too many or too few gives a different background.
    (repo / "index.html").write_text("""<!doctype html><body style="margin:0">
<script>
async function play() {
  const slot = window.couchmix.storage.forSlot(0), family = window.couchmix.storage.shared
  const a = Number(await slot.get('played') || 0), b = Number(await family.get('game') || 0)
  const c = Number(localStorage.getItem('last') || 0)
  await Promise.all([slot.set('played', ''+(a+1)), family.set('game', ''+(b+1))])
  localStorage.setItem('last', ''+(c+1))
  document.body.style.background = 'rgb('+(a*100)+','+(b*100)+','+(c*100+50)+')'
  function poll() {
    const pad = Array.from(navigator.getGamepads()).find(p => p && p.connected)
    if (pad?.buttons[0].pressed) console.error('Pressed A')
    else requestAnimationFrame(poll)
  }
  requestAnimationFrame(poll)
}
play()
</script></body>""")
    first, second, replay = (tmp_path / name for name in ("hub", "visit", "again"))
    live.start_session(repo, first, boot=30)
    assert live.stop_session(first)["save_export"]["clean"]
    live.start_session(repo, second, save_from=first, boot=30)
    try:
        live.watch_session(second, ["hud=1,1,10,10"])
        live.act_session(second, ["a:15:10", "wait:12"], each=True, stop_on_stall=True)
        live.watch_session(second, clear=True)
    finally:
        live.stop_session(second)
    source = load_trace(second)
    assert source["watch_history"] and not source["watches"]
    config = source["frames"][1]["watch_config"]
    assert config["watches"][0]["name"] == "hud"
    assert config["first"] == 1 and config["each"] and config["stop_on_stall"]
    assert source["frames"][2]["watch_config"] == config
    assert any("Pressed A" in line for line in source["frames"][1]["new_errors"])
    assert "new_errors" not in source["frames"][2]
    live.start_session(repo, replay, replay_from=second, until=2)
    live.stop_session(replay)
    result = load_trace(replay)
    assert result["save_from"] == str(first)
    assert result["frames"][-1]["id"] == 2
    assert all("watch_config" not in r for r in result["frames"])
    for directory in (second, replay):
        with Image.open(directory / "screens/002.jpg") as image:
            assert image.getpixel((330, 220)) == pytest.approx((100, 100, 150), abs=4)


def test_start_timeout_reaps_daemon_and_separate_process_groups(monkeypatch):
    proc = Mock(pid=101)
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("boot", 25), -9]
    jail = Mock()
    jail.children.side_effect = lambda pid: {101: [102], 102: [103]}.get(pid, [])
    monkeypatch.setattr(runtime, "_import_console", lambda: (jail,))
    kill = Mock()
    monkeypatch.setattr(live.os, "kill", kill)
    live._cancel_start(proc)
    proc.terminate.assert_called_once()
    assert kill.call_args_list == [call(pid, signal.SIGKILL) for pid in (103, 102, 101)]
    assert proc.wait.call_count == 2
