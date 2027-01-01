"""Regression checks for long live sessions."""

import json

from playtester.live import PRIMARY_CONTROLS, _LiveRecording
from playtester.visuals import cluster_dhashes, find_closest


def test_representative_screens_differ_from_nearest_frames():
    # B is close to A and C, but C is too far from A. Only A and C represent clusters.
    a, b, c = "0", "3fff", "7fff"
    assert cluster_dhashes([a, "", b, c, b]) == [a, c]
    assert cluster_dhashes([a, b, c], threshold=0) == [a, b, c]
    assert find_closest(c, [(0, a), (1, b)]) == (1, 1)
    assert find_closest(c, [(0, a), (1, c), (2, c)]) == (1, 0)


def test_running_snapshot_tracks_moves_and_metadata(tmp_path):
    trace = {"budget": 0, "frames": [], "game": {"title": "雪"}}
    recording = _LiveRecording(tmp_path, trace)
    path = tmp_path / "trace.json"
    recording.save()
    assert json.loads(path.read_text()) == trace
    for source, move, tick, h in (
        ("boot", None, 0, "0"),
        ("branch", "b:60", 60, "3fff"),
        ("live", "ls-right@50+a:45", 105, "7fff"),
        ("live", "wait:15", 120, "0"),
    ):
        recording.append({"source": source, "input": move, "ticks": tick, "dhash": h, "cue": "↗\n"})
        recording.save()
        assert json.loads(path.read_text()) == trace
    trace["watches"] = [{"name": "♥"}]
    recording.save()
    assert json.loads(path.read_text()) == trace
    assert recording.stats() == {
        "total_steps": 3,
        "live_seconds": 1.0,
        "total_frames": 4,
        "unique_screens": 2,
        "controls_tried_by_pad": {"1": ["a", "b", "ls-right"]},
        "controls_tried": ["a", "b", "ls-right"],
        "controls_untried": [c for c in PRIMARY_CONTROLS if c not in {"a", "b", "ls-right"}],
        "all_buttons_tried": ["a", "b"],
        "all_axes_tried": ["ls-right"],
    }


def test_thousands_of_moves_do_not_require_rescanning_history(tmp_path):
    class NoScan(list):
        def __iter__(self):
            raise AssertionError("Walked the entire frame history")

    recording = _LiveRecording(tmp_path, {"frames": NoScan(), "budget": 0})
    for i in range(5001):
        recording.append({"ticks": i * 6, "dhash": "ab", "input": "a:6"})
        assert recording.stats()["total_steps"] == i
    recording.save()
    assert recording.stats()["live_seconds"] == 500
    assert len(json.loads((tmp_path / "trace.json").read_text())["frames"]) == 5001
