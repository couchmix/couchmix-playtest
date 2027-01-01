"""Visual interrupts should cut a long input chain only on persistent evidence."""

import threading

import pytest
from PIL import Image, ImageChops, ImageDraw

from playtester.film import Filmer, Watch, read_index


def screen():
    return Image.new("RGB", (960, 540), "#183453")


@pytest.fixture
def camera(tmp_path):
    """Keep the worker asleep while we supply pictures at exact game ticks."""
    film = Filmer(tmp_path, screen)
    try:
        with film._changed:
            yield film
            film.pause()
    finally:
        film.close()


def test_no_interrupt_by_default_and_flags_last_one_action(camera):
    dark = screen()
    bright = Image.new("RGB", dark.size, "white")
    for change in (False, True, False):
        options = {"stop_on_change": True} if change else {}
        camera.begin(10, 1, dark, watching=False, moving=True, **options)
        camera._compare(bright, 15)
        assert not camera.tripped.is_set()
        camera._compare(bright, 20)
        if change:
            assert camera.trip == {"name": "screen-change", "tick": 20, "changed": 1.0}
            assert camera.tripped.is_set()
        else:
            for tick in range(25, 120, 5):
                camera._compare(bright, tick)
            assert camera.trip is None
        camera.end()


def test_flash_and_camera_pan_do_not_end_travel_but_a_popup_does(camera):
    scene = screen()
    draw = ImageDraw.Draw(scene)
    for x in range(0, 960, 120):
        draw.rectangle((x, 0, x + 59, 539), fill="white")
    camera.begin(0, 1, scene, watching=True, stop_on_change=True)
    camera._compare(Image.new("RGB", scene.size, "red"), 5)
    camera._compare(scene, 10)
    camera._compare(scene, 15)
    for n in range(1, 11):
        travel = ImageChops.offset(scene, n * 18, 0)
        camera._compare(travel, 15 + 5 * n)
    camera._compare(travel, 70)
    assert not camera.tripped.is_set()
    popup = travel.copy()
    ImageDraw.Draw(popup).rectangle((48, 400, 912, 520), fill="black")
    camera._compare(popup, 75)
    assert camera.trip is None
    camera.advance(77, 2, moving=False)
    camera._compare(popup, 80)
    assert camera.trip["name"] == "screen-change" and camera.trip["tick"] == 80


def test_animated_transition_may_take_several_samples_to_settle(camera):
    before = screen()
    camera.begin(0, 1, before, watching=False, stop_on_change=True)
    for tick, color in [(5, "red"), (10, "yellow"), (15, "white")]:
        camera._compare(Image.new("RGB", before.size, color), tick)
        assert camera.trip is None
    camera._compare(Image.new("RGB", before.size, "white"), 20)
    assert camera.trip["name"] == "screen-change"
    camera.end()
    # A long camera gap cannot confirm an earlier change.
    camera.begin(20, 2, before, watching=False, stop_on_change=True)
    camera._compare(Image.new("RGB", before.size, "red"), 25)
    camera._compare(Image.new("RGB", before.size, "red"), 90)
    assert camera.trip is None


@pytest.mark.parametrize("capture_tick", [20, 21])
def test_final_screen_can_confirm_an_in_flight_change_at_the_deadline(camera, capture_tick):
    before, after = screen(), Image.new("RGB", (960, 540), "white")
    camera.begin(0, 1, before, watching=False, stop_on_change=True)
    camera._compare(after, capture_tick)
    assert camera.trip is None
    camera.end(after, 20)
    assert camera.trip == {"name": "screen-change", "tick": 20, "changed": 1.0}


@pytest.mark.parametrize("continuation", [True, False])
def test_change_can_settle_across_freezes_only_within_the_same_act(camera, continuation):
    before, after = screen(), Image.new("RGB", (960, 540), "white")
    camera.begin(0, 1, before, watching=False, stop_on_change=True)
    camera.end(after, 20)
    assert camera.trip is None  # The first changed image alone could be a flash.
    camera.begin(
        20, 2, after, watching=False, stop_on_change=True, continue_screen_watch=continuation
    )
    camera._compare(after, 25)
    assert camera.tripped.is_set() == continuation
    if continuation:
        assert camera.trip["name"] == "screen-change"


@pytest.mark.parametrize("continuation", [True, False])
def test_short_frozen_moves_accumulate_stall_time_only_within_one_act(camera, continuation):
    same = screen()
    for i in range(3):
        camera.begin(
            i * 20,
            i + 1,
            same,
            watching=False,
            stop_on_stall=True,
            moving=True,
            continue_screen_watch=continuation and i > 0,
        )
        for tick in range(i * 20, (i + 1) * 20, 5):
            camera._compare(same, tick)
        assert camera.trip is None
        camera.end(same, (i + 1) * 20)
    assert camera.tripped.is_set() == continuation
    if continuation:
        assert camera.trip == {"name": "stall", "tick": 60, "changed": 0.0}


def test_late_wait_picture_cannot_start_the_next_movement_stall(tmp_path, monkeypatch):
    same = screen()
    started = threading.Event()
    release = threading.Event()

    def capture():
        started.set()
        assert release.wait(2)
        return same

    film = Filmer(tmp_path, capture)
    # The old segment's wall clock ran one tick past its nominal end.
    monkeypatch.setattr(film, "_elapsed", lambda: 11)
    try:
        film.begin(0, 1, same, watching=False, stop_on_stall=True, moving=False)
        assert started.wait(2)
        film.advance(10, 2, moving=True)
        film.pause()
        release.set()
        with film._changed:
            assert film._changed.wait_for(lambda: not film._busy, timeout=2)
            assert film.samples() == [{"tick": 11, "step": 1, "n": 0}]
            for tick in range(16, 72, 5):
                film._compare(same, tick)
            assert film.trip is None
            film.end(same, 76)
            assert film.trip == {"name": "stall", "tick": 76, "changed": 0.0}
    finally:
        release.set()
        film.close()


def test_continuous_holds_count_but_waits_and_capture_gaps_reset_stalls(camera):
    same = screen()
    camera.begin(0, 1, same, watching=True, stop_on_stall=True, moving=True)
    for tick in range(0, 60, 5):
        camera._compare(same, tick)
    camera.advance(60, 1, moving=False)
    for tick in range(60, 150, 5):
        camera._compare(same, tick)
    camera.advance(150, 2, moving=True)
    camera._compare(same, 150)
    # A camera that missed an entire second cannot say the game stood still that long.
    for tick in range(210, 270, 5):
        if tick == 245:
            camera.advance(tick, 3, moving=True)
        camera._compare(same, tick)
    assert camera.trip is None
    camera._compare(same, 270)
    assert camera.trip == {"name": "stall", "tick": 270, "changed": 0.0}


def test_slow_travel_is_not_a_stall(camera):
    camera.begin(0, 1, screen(), watching=True, stop_on_stall=True, moving=True)
    for tick in range(0, 180, 5):
        image = screen()
        x = tick // 2
        ImageDraw.Draw(image).rectangle((x, 200, x + 36, 236), fill="white")
        camera._compare(image, tick)
    assert camera.trip is None


def test_hud_streak_crosses_command_boundary_and_has_priority(camera):
    before, after = screen(), Image.new("RGB", (960, 540), "red")
    camera.watches["health"] = Watch.parse("health=10,10,50,50")
    camera.begin(0, 6, before, watching=True, stop_on_change=True)
    camera._compare(after, 5)
    camera.advance(6, 7, moving=True)
    camera._compare(after, 10)
    assert camera.trip == {"name": "health", "tick": 10, "changed": 1.0}


def test_samples_belong_to_the_batch_and_keep_the_step_at_capture_start(tmp_path):
    started = threading.Event()
    release = threading.Event()

    def capture():
        started.set()
        assert release.wait(2)
        return screen()

    film = Filmer(tmp_path, capture, fps=40)
    try:
        film.begin(50, 3, None, watching=False)
        assert started.wait(2)
        film.advance(56, 4, moving=False)
        release.set()
        with film._changed:
            assert film._changed.wait_for(lambda: len(film.samples()) >= 2, timeout=2)
        film.end()
        samples = film.samples()
        assert samples == read_index(tmp_path)
        assert samples[0]["step"] == 3
        assert samples[1]["step"] == 4 and samples[1]["tick"] >= 56
        assert (tmp_path / "film/000001.jpg").is_file()
        samples[0]["step"] = 100
        assert film.samples()[0]["step"] == 3
        film.begin(80, 5, None, watching=False)
        with film._changed:
            assert film._changed.wait_for(lambda: bool(film.samples()), timeout=2)
        film.end()
        assert {r["step"] for r in film.samples()} == {5}
        assert len(read_index(tmp_path)) == len(samples) + len(film.samples())
    finally:
        release.set()
        film.close()
