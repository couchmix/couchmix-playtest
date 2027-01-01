"""Offline execution-margin scoring on synthetic trial captures."""

import json

import pytest
from PIL import Image

from playtester import difficulty_eval, film

SIZE = (96, 54)
GOAL = (72, 36, 96, 54)


def save(path, picture):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Store exact pixels for the RGB boundary tests.
    if not isinstance(picture, Image.Image):
        picture = Image.new("RGB", SIZE, picture)
    picture.save(path, "PNG")
    return path


def recording(folder, frozen, samples=(), *, size=SIZE):
    rows = []
    for i, (tick, picture) in enumerate(frozen):
        row = {"id": i, "ticks": tick, "file": f"screens/{i:03}.jpg"}
        if picture is None:
            # A reused image at an unfrozen boundary. Never grade it a second time.
            row["sample"] = {"step": i - 1, "tick": 0}
        else:
            save(folder / row["file"], picture)
        rows.append(row)
    index = []
    for n, (step, tick, picture) in enumerate(samples):
        save(folder / f"film/{n:06}.jpg", picture)
        index.append(json.dumps({"n": n, "step": step, "tick": tick}))
    if index:
        (folder / "film/index.jsonl").write_text("\n".join(index))
    trace = {"frames": rows, "runtime": {"resolution": list(size)}}
    (folder / "trace.json").write_text(json.dumps(trace))
    return trace


def grade(folder, trace, **kwargs):
    options = {
        "start_tick": 0,
        "end_tick": 120,
        "grace_ticks": 10,
        "success_box": GOAL,
        "reference": save(folder / "reference.jpg", "black"),
        "loss_boxes": [],
    }
    return difficulty_eval.measure(folder, trace, **{**options, **kwargs})


def test_grades_only_selected_box_and_reports_first_match_and_lowest_error(tmp_path):
    earlier = Image.new("RGB", SIZE, "white")
    earlier.paste((22, 0, 0), GOAL)
    trace = recording(
        tmp_path,
        [(0, "black"), (120, "white"), (130, "black")],
        [(1, 59, "black"), (1, 60, earlier), (2, 129, "black")],
    )
    result = grade(tmp_path, trace)
    assert result["success"] and result["success_tick"] == 60
    assert result["samples"] == 4 and result["best_error"] == 0


@pytest.mark.parametrize("end_tick", [61, 120])
def test_short_attempt_start_only_anchors_the_loss_watch(tmp_path, end_tick):
    trace = recording(tmp_path, [(0, "white"), (60, "black"), (end_tick, "white")])
    result = grade(
        tmp_path,
        trace,
        start_tick=60,
        end_tick=end_tick,
        loss_boxes=[film.Watch.parse("life=0,0,8,8")],
    )
    assert not result["success"] and result["success_tick"] is None
    assert result["samples"] == result["best_error"] == 1
    assert result["loss_tick"] == end_tick


def test_grace_uses_both_film_and_frozen_screen_and_checks_mean_rgb(tmp_path):
    trace = recording(
        tmp_path,
        [(0, "black"), (120, (23, 0, 0)), (130, "black")],
        [(2, 126, "black")],
    )
    early = grade(tmp_path, trace, grace_ticks=0)
    assert not early["success"] and early["success_tick"] is None
    assert early["best_error"] == pytest.approx(23 / 765)
    assert grade(tmp_path, trace)["success_tick"] == 126
    frozen = tmp_path / "frozen"
    trace = recording(frozen, [(0, "black"), (120, "white"), (130, "black")])
    assert grade(frozen, trace)["success_tick"] == 130


def test_overshoot_borrowed_pictures_and_prefix_cannot_trigger_success(tmp_path):
    trace = recording(
        tmp_path,
        [(0, "black"), (65, "black"), (88, None), (120, "white")],
        [
            (2, 89, "black"),  # clock overran the step
            (3, 88, "black"),  # command just sent
            (3, 93, "white"),
            (3, 120, "black"),  # frozen screen is authoritative
        ],
    )
    result = grade(tmp_path, trace, start_tick=70)
    assert not result["success"] and result["samples"] == 2
    with pytest.raises(ValueError, match="No pictures"):
        grade(tmp_path, trace, end_tick=240)


@pytest.mark.parametrize("small_reference", [True, False])
def test_1080p_coordinates_on_half_size_film_and_frozen_screen(tmp_path, small_reference):
    native = (1920, 1080)
    goal = (1600, 900, 1780, 1010)
    watch = film.Watch.parse("hp=1800,1000,1920,1080:darker", size=native)
    victory = Image.new("RGB", native, "black")
    victory.paste("red", goal)
    half = Image.new("RGB", film.FILM_SIZE, "black")
    half.paste("red", tuple(v // 2 for v in goal))
    trace = recording(
        tmp_path,
        [(0, Image.new("RGB", native, "white")), (120, victory)],
        [(1, 110, half)],
        size=native,
    )
    result = grade(
        tmp_path,
        trace,
        reference=save(tmp_path / "victory.png", half if small_reference else victory),
        success_box=goal,
        loss_boxes=[watch],
    )
    assert result["success_tick"] == result["loss_tick"] == 110
    assert result["loss_name"] == "hp" and result["best_error"] == 0


def test_loss_ignores_prefix_and_flash_and_reports_onset_even_with_two_watches(tmp_path):
    watches = [film.Watch.parse(f"{box}@0.6:darker") for box in ("life=0,0,8,8", "hp=8,0,16,8")]

    def hud(life, hp):
        image = Image.new("RGB", SIZE, "black")
        for watch, level in zip(watches, (life, hp), strict=True):
            image.paste((level,) * 3, watch.box)
        return image

    trace = recording(
        tmp_path,
        [(0, "white"), (60, hud(255, 0)), (120, hud(0, 0))],
        [
            (1, 45, "black"),
            (2, 65, hud(255, 255)),  # refill
            (2, 70, hud(0, 255)),  # flash
            (2, 75, hud(255, 255)),
            (2, 115, hud(255, 0)),  # confirmed at 120 when life also changes
        ],
    )
    result = grade(tmp_path, trace, start_tick=60, loss_boxes=watches)
    assert result["success"]
    assert (result["loss_tick"], result["loss_name"]) == (115, "hp")


def trial(folder, name, pictures, *, success=False, jitter=2, **extra):
    directory = folder / name
    recording(directory, [(0, "black"), *pictures])
    return {"id": name, "success": success, "jitter": jitter, **extra}, directory


def spots(trials, out, watches=()):
    return difficulty_eval.hotspots(
        trials, start_tick=0, end_tick=120, loss_boxes=list(watches), out=out
    )


def test_per_tick_jittered_survivor_envelope_and_ranked_first_departures(tmp_path):
    # The first failed image is between two successful camera positions. That
    # same image leaves their range only later, despite matching the baseline.
    trials = [
        trial(tmp_path, "exact", [(30, "gray")], jitter=0, success=True),
        trial(tmp_path, "unchanged-win", [(30, "gray")], unchanged=True, success=True),
        trial(tmp_path, "unchanged-loss", [(30, "gray")], unchanged=True),
        trial(tmp_path, "a", [(10, "white"), (30, "black"), (70, "black")], success=True),
        trial(tmp_path, "b", [(10, "black"), (32, "black"), (70, "black")], success=True),
        trial(tmp_path, "c", [(10, "gray"), (30, "gray"), (70, "gray")]),
        trial(tmp_path, "d", [(10, "gray"), (33, "gray"), (70, "gray")]),
        trial(tmp_path, "e", [(10, "gray"), (30, "black"), (70, "gray")]),
        trial(tmp_path, "control", [(30, "white")], jitter=0),
        trial(tmp_path, "unaligned", [(90, "white")]),
    ]
    out = tmp_path / "study/hotspots.png"
    results = spots(trials, out)
    assert [(r["tick"], r["count"]) for r in results] == [(30, 2), (70, 1)]
    with Image.open(out) as sheet:
        assert sheet.format == "PNG"
        assert sheet.getpixel((100, 100)) == (0, 0, 0)
        assert sheet.getpixel((700, 100)) == (128, 128, 128)


def test_no_visual_comparison_to_baseline_alone_or_noise(tmp_path):
    noise = Image.new("RGB", SIZE, "black")
    noise.putpixel((3, 3), (255, 255, 255))
    small = Image.new("RGB", SIZE, "black")
    small.paste("white", (8, 9, 16, 18))
    trials = [
        trial(tmp_path, "baseline", [(10, "black"), (20, "black")], success=True, jitter=0),
        trial(tmp_path, "failed", [(10, noise), (20, small)]),
    ]
    out = tmp_path / "sheet.png"
    assert spots(trials, out) == [] and not out.exists()
    trials.append(trial(tmp_path, "unchanged", [(20, "black")], success=True, unchanged=True))
    assert spots(trials, out) == [] and not out.exists()
    trials.append(trial(tmp_path, "won", [(10, "black"), (20, "black")], success=True))
    assert spots(trials, out)[0]["tick"] == 20


def test_adjacent_ticks_reuse_survivor_thumbnails_in_large_studies(tmp_path, monkeypatch):
    trials = [trial(tmp_path, f"T{i:03}", [(10, "black")], success=True) for i in range(65)]
    trials.append(trial(tmp_path, "failure", [(10, "black"), (11, "black")]))
    opened = []
    original = Image.open

    def track_open(path):
        opened.append(path)
        return original(path)

    monkeypatch.setattr(Image, "open", track_open)
    assert spots(trials, tmp_path / "sheet.png") == []
    assert len(opened) == len(set(opened)) == 67


def test_contact_sheet_keeps_tick_count_and_signal(tmp_path, monkeypatch):
    trials = [trial(tmp_path, "T001", [(12345, "black")], success=True)]
    trials.extend(trial(tmp_path, f"T{i:03}", [(12345, "white")]) for i in range(2, 12))
    captions = []

    def capture(items, out, **kwargs):
        captions.extend(label for label, _ in items)

    monkeypatch.setattr(difficulty_eval, "make_contact_sheet", capture)
    difficulty_eval.hotspots(
        trials, start_tick=0, end_tick=12345, loss_boxes=[], out=tmp_path / "sheet.png"
    )
    assert len(captions[1]) <= 52
    assert "tick 12345 · 10× · outside range" in captions[1]


def test_loss_boxes_use_measured_signal_only_and_can_illustrate_with_a_baseline(tmp_path):
    watches = [film.Watch.parse("life=0,0,8,8")]
    trials = [
        trial(tmp_path, "exact", [(30, "white")], success=True, jitter=0),
        trial(tmp_path, "hit", [(30, "black")], loss_tick=30, loss_name="life"),
        trial(tmp_path, "unexplained", [(30, "black")]),
    ]
    out = tmp_path / "hotspots.png"
    assert spots(trials, out, watches) == [{"tick": 30, "count": 1, "label": "life"}]
    assert out.is_file()
