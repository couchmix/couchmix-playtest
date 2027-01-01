"""Godot shader cache mounts are disposable and never followed into a save."""

from unittest.mock import Mock

import pytest

from playtester import runtime, snapshots
from playtester.campaign import init_campaign


def test_export_and_capture_skip_only_the_two_jail_cache_links(game, trial_factory, tmp_path):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)
    session = trial_factory("camp/sessions/godot", source="live", with_review=False)
    work = tmp_path / "work"
    data = work / "save/godot/app_userdata/game"
    data.mkdir(parents=True)
    (data / "progress").write_text("unlocked")
    for name in ("shader_cache", "vulkan"):
        (data / name).symlink_to(f"/var/cache/shaders/godot/{name}")
    dest = session / "save-snapshot"
    runner = runtime.CouchmixRuntime(game, session, work, Mock(), save_export=dest)
    runner.save_dir = work / "save"
    runner._export_saves()
    assert runtime.validate_save_tree(dest)
    assert [p.name for p in (dest / data.relative_to(work)).iterdir()] == ["progress"]
    snapshots.capture(camp, "gate", "godot", "Gate open")
    assert (
        snapshots.resolve(camp, "gate").joinpath(data.relative_to(work), "progress").read_text()
        == "unlocked"
    )


@pytest.mark.parametrize("target", ["/etc/passwd", "/var/cache/shaders/../../private", "other"])
def test_other_links_are_still_refused(tmp_path, target):
    data = tmp_path / "save"
    data.mkdir()
    (data / "vulkan").symlink_to(target)
    with pytest.raises(ValueError, match="link"):
        runtime.validate_save_tree(tmp_path, strip_shader_links=True)
