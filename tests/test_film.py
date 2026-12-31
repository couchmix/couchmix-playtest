"""Film timing, HUD watches, and clips. Uses drawn pictures, no game."""

import json
import shutil
import subprocess
import time

import pytest
from PIL import Image, ImageDraw

from playtester.film import Filmer, Watch, changed_fraction, cut, finish, read_index


def screen(hearts=3):
    image = Image.new("RGB", (960, 540), (20, 30, 40))
    draw = ImageDraw.Draw(image)
    for i in range(hearts):
        draw.rectangle([20 + i * 30, 20, 40 + i * 30, 40], fill=(230, 30, 40))
    return image


def test_watch_spec_is_checked():
    watch = Watch.parse("hp=20,20,100,40@0.2")
    assert watch.box == (20, 20, 100, 40) and watch.threshold == 0.2
    for bad in ("hp", "hp=1,2,3", "hp=50,20,40,40", "hp=0,0,961,40", "hp=0,0,9,9@2", "=1,1,2,2"):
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
