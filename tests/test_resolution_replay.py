"""Standalone gamepad replays preserve the live session's native screen coordinates."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from PIL import Image

from playtester import session, state


@pytest.mark.parametrize("size", [None, [960, 540], [1920, 1080]])
def test_standalone_replay_inherits_native_size(pad_game_fixture, tmp_path, monkeypatch, size):
    game = pad_game_fixture
    source = {
        "game": game.serializable(),
        "source": {},
        "ticks_per_second": 60,
        "frames": [{"input": None}, {"input": "a:6:10"}],
    }
    if size is not None:
        source["runtime"] = {"resolution": size}
    expected = size or [960, 540]
    calls = []

    def launch(game, directory, **options):
        calls.append(options)
        pixels = options.get("resolution", (960, 540))
        return nullcontext(SimpleNamespace(step=lambda *args, **kwargs: Image.new("RGB", pixels)))

    monkeypatch.setattr(session, "source_id", lambda game: {})
    monkeypatch.setattr(session, "launch", launch)
    folder = tmp_path / "replay"
    session.run(game, folder, "replay", replay=source)
    trace = state.load(folder, "trace", {})
    assert len(calls) == 1
    if expected == [1920, 1080]:
        assert calls[0]["resolution"] == tuple(expected)
    else:
        assert "resolution" not in calls[0]
    assert trace["runtime"]["resolution"] == expected
    for frame in trace["frames"]:
        with Image.open(folder / frame["file"]) as image:
            assert image.size == tuple(expected)


def test_invalid_standalone_replay_resolution_fails_before_launch(pad_game_fixture, tmp_path):
    folder = tmp_path / "replay"
    source = {
        "game": pad_game_fixture.serializable(),
        "ticks_per_second": 60,
        "frames": [{"input": None}],
        "runtime": {"resolution": [4000, 2000]},
    }
    with pytest.raises(ValueError, match="resolution"):
        session.run(pad_game_fixture, folder, "replay", replay=source)
    assert not folder.exists()
