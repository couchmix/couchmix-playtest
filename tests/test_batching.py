"""Command IDs, saved pictures and replay boundaries survive streaming and missing frames."""

import json
from types import SimpleNamespace

import pytest
from PIL import Image

from playtester import batching, review, state
from playtester.game import Step
from playtester.report import phrase
from playtester.runtime import ExecutedStep


def test_regroup_for_replay_and_branch_in_the_middle():
    commands = list("abcde")
    frames = [{}, {"sample": {"step": 0}}, {}, {}, {"sample": {"step": 4}}, {}]
    assert list(batching.replay_groups(commands, frames)) == [["a", "b"], ["c"], ["d", "e"]]
    assert list(batching.replay_groups(commands[:1], frames)) == [["a"]]
    assert list(batching.replay_groups(commands[:3], [{}] * 4)) == [["a"], ["b"], ["c"]]
    assert list(batching.replay_groups([], [{}])) == []


@pytest.mark.parametrize("copy", [True, False])
def test_short_moves_never_borrow_future_frames(tmp_path, monkeypatch, copy):
    screens = tmp_path / "screens"
    film = tmp_path / "film"
    screens.mkdir()
    film.mkdir()
    if copy:

        def cross_device(*args):
            raise OSError("Cannot hard link")

        monkeypatch.setattr(batching.os, "link", cross_device)
    before = screens / "009.jpg"
    Image.new("RGB", (960, 540), "black").save(before)
    samples = [
        {"n": 2, "tick": 60, "step": 10},  # at the instant input began
        {"n": 3, "tick": 70, "step": 10},  # late capture before the next clock reset
        {"n": 4, "tick": 64, "step": 11},
        {"n": 5, "tick": 66, "step": 11},  # too late for command 11
        {"n": 6, "tick": 67, "step": 13},
    ]
    for row in samples:
        Image.new("RGB", (960, 540), (row["n"] * 30, 0, 0)).save(film / f"{row['n']:06}.jpg")
    final = Image.new("RGB", (960, 540), "blue")
    commands = [Step((), length) for length in (1, 4, 1, 8)]
    runner = SimpleNamespace(
        film=SimpleNamespace(folder=film, samples=lambda: samples),
        batch=lambda actions, **opts: (final, [ExecutedStep(a, [], 0.0) for a in actions]),
    )
    results = list(batching.stream(runner, tmp_path, commands, step_id=10, tick=60))
    # The overshoot at tick 70 must not hide the following command's valid tick 64.
    assert [s for _, _, s in results] == [{"tick": 60, "step": 9}, samples[2], samples[2], None]
    assert results[-1][1] is final and not (screens / "013.jpg").exists()
    assert (screens / "010.jpg").read_bytes() == before.read_bytes()
    picture = film / "000004.jpg"
    data = picture.read_bytes()
    picture.unlink()
    for name in ("011.jpg", "012.jpg"):
        assert (screens / name).read_bytes() == data
        with Image.open(screens / name) as img:
            assert img.size == (960, 540)


def test_reports_label_samples_and_reused_images_cannot_support_claims(tmp_path):
    folder = tmp_path / "sessions" / "start"
    folder.mkdir(parents=True)
    rows = [
        {"id": 0, "source": "boot", "input": None, "file": "000.jpg", "ticks": 0},
        {
            "id": 1,
            "source": "live",
            "input": "a:6",
            "file": "001.jpg",
            "ticks": 6,
            "sample": {"step": 1, "tick": 5},
        },
        {
            "id": 2,
            "source": "live",
            "input": "a:1",
            "file": "002.jpg",
            "ticks": 7,
            "sample": {"step": 1, "tick": 5},
        },
    ]
    trace = {"frames": rows}
    (folder / "trace.json").write_text(json.dumps(trace))
    labels = [text for text, _ in review.screens(folder, trace, [0, 1, 2])]
    assert "film at tick 5 of 6" in labels[1] and "prior image at tick 5" in labels[2]
    assert "prior image" in phrase(rows[2])
    assert state.live_frame(tmp_path, "start", 1) == rows[1]
    with pytest.raises(ValueError, match="earlier image"):
        state.live_frame(tmp_path, "start", 2)
    assert state.live_frame(tmp_path, "start", 2, timing_only=True)["ticks"] == 7
