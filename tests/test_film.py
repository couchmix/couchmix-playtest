"""Film timing, HUD watches, and clips. Uses drawn pictures, no game."""

import json
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from playtester.film import Filmer, Watch, _length, changed_fraction, cut, finish, read_index


def screen(hearts=3):
    image = Image.new("RGB", (960, 540), (20, 30, 40))
    draw = ImageDraw.Draw(image)
    for i in range(hearts):
        draw.rectangle([20 + i * 30, 20, 40 + i * 30, 40], fill=(230, 30, 40))
    return image


def test_watch_spec_is_checked():
    watch = Watch.parse("hp=20,20,100,40@0.2")
    assert watch.box == (20, 20, 100, 40) and watch.threshold == 0.2
    assert Watch.parse("hp=20,20,100,40@0.2:darker").only == "darker"
    for bad in ("hp=1,1,2,2:smaller", "hp", "hp=1,2,3", "hp=50,20,40,40", "hp=0,0,961,40", "hp=0,0,9,9@2", "=1,1,2,2"):
        with pytest.raises(ValueError):
            Watch.parse(bad)


def test_watch_ignores_changes_outside_its_box_and_catches_a_lost_heart(tmp_path):
    now = {"image": screen()}
    film = Filmer(tmp_path, lambda: now["image"].copy(), fps=40)
    try:
        film.watches["hp"] = Watch.parse("hp=20,20,100,40")
        film.begin(100, 1, screen(), watching=True)
        busy = screen()
        ImageDraw.Draw(busy).rectangle([300, 200, 900, 500], fill="white")
        now["image"] = busy
        assert not film.tripped.wait(0.2)
        now["image"] = screen(2)
        assert film.tripped.wait(1)
        film.end(screen(2))
        assert film.trip["name"] == "hp" and film.trip["tick"] > 100
        # The next action starts from the new screen, so the same loss doesn't fire twice.
        film.begin(200, 2, screen(2), watching=True)
        assert not film.tripped.wait(0.2)
        film.end(screen(2))
        assert film.trip is None
    finally:
        film.close()


def test_change_on_the_frozen_screen_is_reported(tmp_path):
    film = Filmer(tmp_path, screen, fps=1)
    try:
        film.watches["hp"] = Watch.parse("hp=20,20,100,40")
        film.begin(0, 1, screen(), watching=True)
        film.end(screen(1))
        assert film.trip["name"] == "hp"
        film.begin(0, 2, screen(), watching=False)
        film.end(screen(1))
        assert film.trip is None
    finally:
        film.close()


def test_a_lost_heart_ends_one_move_and_a_gained_one_none(tmp_path):
    film = Filmer(tmp_path, lambda: screen(1), fps=1)
    try:
        film.watches["hp"] = Watch.parse("hp=20,20,100,40:darker")

        def move(tick, before, after):
            film.begin(tick, tick, screen(before), watching=True)
            film.end(screen(after), tick + 10)
            return film.trip and film.trip["name"]

        # The heart is still shaking in the next move. A later loss counts again.
        assert [move(0, 3, 2), move(10, 2, 1), move(60, 1, 3), move(80, 3, 2)] == ["hp", None, None, "hp"]
        # A bar that drains over three short moves, each too small to count, still ends the third.
        film.watches = {"hp": Watch.parse("hp=20,20,110,40@0.5:darker")}
        film.forget()
        assert [move(200, 3, 2), move(210, 2, 1), move(220, 1, 0)] == [None, None, "hp"]
        # The same change spread over two seconds doesn't.
        assert [move(300, 3, 2), move(350, 2, 1), move(400, 1, 0)] == [None, None, None]
    finally:
        film.close()


def watched(tmp_path, *specs):
    """A camera driven by hand, so every picture lands on a chosen tick."""
    film = Filmer(tmp_path, screen, fps=1)
    film.pause()
    film.watches = {w.name: w for w in map(Watch.parse, specs)}

    def move(start, before, pictures):
        """Pictures are (tick, hearts or image). The last one is the frozen screen."""
        pictures = [(t, screen(p) if isinstance(p, int) else p) for t, p in pictures]
        film.trip = None
        film._streak = {}
        film._remember(screen(before) if isinstance(before, int) else before, start)
        for number, (tick, picture) in enumerate(pictures, 1):
            film._compare(picture, tick, final=number == len(pictures))
            if film.trip:
                return film.trip
        return None

    return film, move


HP = "hp=20,20,100,40:darker"


def test_a_blink_while_resting_does_not_hide_the_next_loss(tmp_path):
    film, move = watched(tmp_path, HP)
    assert move(0, 3, [(5, 2), (10, 2)])["tick"] == 10
    # Hearts blink off on the last resting picture, and once more right after the rest.
    assert move(10, 2, [(45, 2), (50, 0), (56, 0), (60, 2), (65, 2), (70, 2)]) is None
    assert move(70, 2, [(75, 1), (80, 1)])["tick"] == 80
    film.close()


def test_losses_around_the_edges_of_moves_count(tmp_path):
    film, move = watched(tmp_path, HP)
    # A heart gained and lost again within one move.
    assert move(0, 2, [(10, 3), (15, 3), (50, 3), (55, 2), (60, 2)])["tick"] == 60
    film.close()

    def bar(width):
        image = screen(0)
        ImageDraw.Draw(image).rectangle([20, 20, 20 + width, 40], fill=(230, 30, 40))
        return image

    film, move = watched(tmp_path / "bar", HP)
    # A bar drains 16% across the end of a long move, half on each side.
    assert move(0, bar(80), [(40, bar(80)), (45, bar(80)), (48, bar(73))]) is None
    assert move(48, bar(73), [(50, bar(66)), (55, bar(66))])["name"] == "hp"
    film.close()


def test_two_boxes_changing_together_are_both_reported(tmp_path):
    film, move = watched(tmp_path, "timer=20,20,40,40", HP)
    gone = screen(0)
    assert move(0, 3, [(45, 3), (50, gone), (55, gone)]) == {"name": "timer", "tick": 55, "changed": 1.0, "also": ["hp"]}
    film.close()


def test_a_failed_move_does_not_mute_the_retry(tmp_path):
    film, move = watched(tmp_path, HP)
    assert move(0, 3, [(10, 2), (15, 2)])
    film.drop()
    assert move(0, 3, [(10, 2), (15, 2)])
    film.close()


def test_darker_goes_by_eye_or_by_color():
    def flat(*color):
        return Image.new("RGB", (9, 9), color)

    lost = [((30, 220, 60), (200, 20, 20)), ((230, 30, 40), (60, 50, 80)), ((230, 30, 40), (40, 10, 10))]
    for before, after in lost:
        assert changed_fraction(flat(*before), flat(*after), "darker") == 1
    assert changed_fraction(flat(60, 50, 80), flat(230, 30, 40), "darker") == 0
    assert changed_fraction(flat(230, 30, 40), flat(255, 255, 255), "darker") == 0


def test_rounding_does_not_add_up_over_a_long_film():
    # Nine minutes of pictures five ticks apart used to end 0.2 s early.
    total = sum(float(_length(t, t + 5)) for t in range(0, 33000, 5))
    assert abs(total - 550) < 1e-4


def test_changed_fraction():
    assert changed_fraction(screen(), screen()) == 0
    assert changed_fraction(Image.new("RGB", (9, 9)), Image.new("RGB", (9, 9), "white")) == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_film_time_is_game_time(tmp_path):
    film = Filmer(tmp_path, screen, fps=30)
    for step, tick in ((1, 0), (2, 60)):
        film.begin(tick, step, None, watching=False)
        time.sleep(0.3)
        film.end()
        time.sleep(0.2)  # The agent is thinking. No film.
    film.close()
    rows = read_index(tmp_path)
    assert {r["step"] for r in rows} == {1, 2}
    assert len(rows) < 26

    def seconds(path):
        out = subprocess.check_output(
            ["ffmpeg", "-i", str(path), "-map", "0:v", "-f", "null", "-progress", "-", "-"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return int([x for x in out.splitlines() if x.startswith("frame=")][-1][6:]) / 12

    early = cut(tmp_path, 30, 90, tmp_path / "running.mp4")
    assert seconds(early) == pytest.approx(1, abs=0.17)
    made = finish(tmp_path, 120)
    assert seconds(made) == pytest.approx(2, abs=0.17)
    assert not list((tmp_path / "film").glob("*.jpg"))
    assert seconds(cut(tmp_path, 30, 90, tmp_path / "stopped.mp4")) == pytest.approx(1, abs=0.17)
    with pytest.raises(ValueError):
        cut(tmp_path, 90, 90, tmp_path / "none.mp4")


def test_partial_index_line_is_skipped(tmp_path):
    (tmp_path / "film").mkdir()
    (tmp_path / "film/index.jsonl").write_text(json.dumps({"n": 0, "tick": 0, "step": 1}) + '\n{"n": 1')
    assert len(read_index(tmp_path)) == 1


def test_a_failing_camera_is_recorded_and_does_not_hang(tmp_path):
    def broken():
        raise ValueError("truncated ppm")

    film = Filmer(tmp_path, broken, fps=40)
    try:
        for step in (1, 2):
            film.begin(step * 60, step, None, watching=False)
            time.sleep(0.05)
            began = time.monotonic()
            film.end()
            assert time.monotonic() - began < 0.5
        assert film.error == "truncated ppm" and film._thread.is_alive()
    finally:
        film.close()


def test_stopping_right_after_starting_does_not_stall(tmp_path):
    film = Filmer(tmp_path, screen, fps=40)
    try:
        began = time.monotonic()
        for step in range(60):
            film.begin(step, step, None, watching=False)
            film.end()
        assert time.monotonic() - began < 3
    finally:
        film.close()


def test_a_late_picture_does_not_count_for_the_next_action(tmp_path):
    slow = {"wait": 2.3, "image": screen(1)}

    def capture():
        image, pause = slow["image"], slow["wait"]
        slow.update(wait=0, image=screen(3))
        time.sleep(pause)
        return image

    film = Filmer(tmp_path, capture, fps=40)
    try:
        film.watches["hp"] = Watch.parse("hp=20,20,100,40")
        film.begin(0, 1, screen(3), watching=True)
        time.sleep(0.05)
        film.end()
        film.begin(60, 2, screen(3), watching=True)
        assert not film.tripped.wait(0.6)
        film.end(screen(3), 70)
        assert {r["step"] for r in read_index(tmp_path)} == {2}
    finally:
        film.close()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_awkward_folders_and_the_last_picture(tmp_path):
    folder = tmp_path / "it's a game"
    film = Filmer(folder, screen, fps=30)
    film.begin(0, 1, None, watching=False)
    time.sleep(0.2)
    film.end()
    film.close()
    finish(folder, 120)
    assert cut(folder, 117, 120, tmp_path / "tail.mp4").stat().st_size > 1000


@pytest.mark.parametrize("fails", ["validate", "boot", "send", "last picture"])
def test_an_error_leaves_the_game_frozen_and_no_late_picture(tmp_path, fails):
    from playtester.game import Step
    from playtester.runtime import CouchmixRuntime

    def broken(*_args, **_kwargs):
        time.sleep(0.05)
        raise RuntimeError("went away")

    def slow():
        time.sleep(0.3)
        return screen()

    runtime = object.__new__(CouchmixRuntime)
    runtime.audio = None
    runtime.tokens = ("local",)
    runtime.game = SimpleNamespace(validate=broken if fails == "validate" else lambda action, **_: action)
    runtime.proxy = SimpleNamespace(
        pads_opened={"1": True},
        send=broken if fails == "send" else lambda _keys: None,
        verify=lambda _state, _frames: {"pads": {"1": {"evdev_clients": 1}}},
    )
    runtime.last_image, runtime.ticks, runtime.frozen = None, 0, True
    runtime._ensure_alive = lambda: None
    runtime._capture = broken
    runtime._unfreeze = lambda: setattr(runtime, "frozen", False)
    runtime._freeze = lambda: setattr(runtime, "frozen", True)
    film = runtime.film = Filmer(tmp_path, slow, fps=40)
    try:
        with pytest.raises(RuntimeError, match="went away"):
            runtime.step(Step(("a",), 5), boot=fails == "boot", step_id=1, watching=True)
        assert runtime.frozen and not film._rolling
        time.sleep(0.4)
        assert read_index(tmp_path) == [] and not list((tmp_path / "film").glob("*.jpg"))
    finally:
        film.close()


def test_closing_during_a_slow_picture_drops_it(tmp_path):
    def slow():
        time.sleep(3.4)
        return screen()

    film = Filmer(tmp_path, slow, fps=40)
    film.begin(0, 1, None, watching=False)
    time.sleep(0.05)
    film.close()
    film._thread.join(2)
    assert film.error is None and not list((tmp_path / "film").glob("*.jpg"))
