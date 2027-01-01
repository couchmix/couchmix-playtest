import json
from pathlib import Path

import pytest

from playtester.controls import CONTROLS
from playtester.game import Game, Step
from playtester.review import digest
from playtester.session import write_json


@pytest.fixture
def game(tmp_path):
    repo = tmp_path / "fake"
    repo.mkdir()
    entry = repo / "index.html"
    entry.write_text("<!doctype html><body>test</body>\n")
    manifest_entry = {"title": "Local Trial", "entry": "index.html"}
    (repo / "couchmix.json").write_text(json.dumps({"games": {"fake": manifest_entry}}))
    return Game(
        slug="fake",
        title="Local Trial",
        repo=repo,
        app_root=repo,
        kind="web",
        entry=entry,
        manifest_entry=manifest_entry,
        keys=("up", "left", "right", "space", "enter", "x"),
        brief="Reach the water.",
        controls="Space jumps.",
        boot=36,
        intro=(Step.parse("enter:5:20"),),
        route=(Step.parse("right:25"), Step.parse("up:20")),
        checks={"start": "Blue lights appear.", "water": "Water is visible."},
        question="What would you try again?",
        device="keyboard",
    )


@pytest.fixture
def pad_game_fixture(tmp_path):
    repo = tmp_path / "padgame"
    repo.mkdir()
    entry = repo / "index.html"
    entry.write_text("<!doctype html><body>pad</body>\n")
    manifest_entry = {
        "title": "Pad Trial",
        "entry": "index.html",
        "players": 4,
        "multi_profile": True,
    }
    (repo / "couchmix.json").write_text(json.dumps({"games": {"padgame": manifest_entry}}))
    return Game(
        slug="padgame",
        title="Pad Trial",
        repo=repo,
        app_root=repo,
        kind="web",
        entry=entry,
        manifest_entry=manifest_entry,
        keys=CONTROLS,
        brief="Explore the game.",
        controls="",
        boot=30,
        checks={"start": "Gameplay starts.", "control": "Controls work.", "progress": "Advances."},
        question="What felt fun?",
        device="gamepad",
        multi_profile=True,
        players=4,
    )


@pytest.fixture
def trial_factory(tmp_path, game):
    from PIL import Image, ImageDraw

    def create(label="trial", total=9, source="discover", with_review=True):
        folder = tmp_path / label
        (folder / "screens").mkdir(parents=True)
        frames = []
        for i in range(total):
            img = Image.new("RGB", (960, 540), (8, 20, 35))
            draw = ImageDraw.Draw(img)
            if i >= 2:
                draw.rectangle((20, 10, 80, 50), fill="white")
            if i == total - 1:
                draw.rectangle((200, 50, 245, 80), fill="white")
            file = f"screens/{i:03}.jpg"
            img.save(folder / file, quality=90)
            frames.append(
                {
                    "id": i,
                    "file": file,
                    "source": "boot" if not i else source,
                    "input": None if not i else "right:20:10",
                    "ticks": i * 30,
                    "stage_before": "menu" if i <= 2 else "play",
                    "cue": "Visible <unsafe> label",
                    "loading_ticks": 0,
                    "change": 0.01,
                    "decision_seconds": 0.5,
                    "render_seconds": 0.6,
                }
            )
        trace = {
            "format": 1,
            "frames": frames,
            "state": "complete",
            "mode": source,
            "game": game.serializable(),
            "budget": total - 1,
            "model": "synthetic unit test",
            "seed": 12,
            "jitter": 0,
            "ticks_per_second": 60,
            "created": "2026-01-01",
            "source": {},
        }
        write_json(folder / "trace.json", trace)
        if with_review:
            write_json(
                folder / "review.json",
                {
                    "format": 1,
                    "model": "synthetic unit test",
                    "sample": list(range(total)),
                    "trace": digest(trace),
                    "state": "complete",
                    "checks": {
                        "start": {"result": "seen", "frame": 2, "evidence": "First light."},
                        "water": {
                            "result": "unknown",
                            "frame": total - 1,
                            "evidence": "Too little evidence.",
                        },
                    },
                    **{
                        name: {
                            "frames": [2, 3],
                            "observation": "Current <test>",
                            "test": "Check again.",
                        }
                        for name in ("fun", "difficulty", "usability")
                    },
                },
            )
        return folder

    return create


@pytest.fixture
def read():
    return lambda file: json.loads(Path(file).read_text())


@pytest.fixture
def first_impression():
    """Record a prediction at boot, then play a move and resolve it before critique."""
    from PIL import Image, ImageDraw

    from playtester import impressions, state

    def record(campaign):
        folder = campaign / "sessions" / "intro"
        (folder / "screens").mkdir(parents=True)
        trace = {
            "mode": "live",
            "state": "running",
            "created": state.now(),
            "game": state.load(campaign, "campaign", {})["game"],
            "frames": [],
        }

        def frame(source, x, **move):
            i = len(trace["frames"])
            name = f"screens/{i:03}.jpg"
            image = Image.new("RGB", (96, 54))
            ImageDraw.Draw(image).rectangle((x, 20, x + 8, 28), fill="white")
            image.save(folder / name)
            trace["frames"].append(
                {"id": i, "source": source, "file": name, "ticks": i * 30, **move}
            )
            write_json(folder / "trace.json", trace)

        frame("boot", 10)
        impressions.expect(
            campaign, at="intro:0", subject="White square", expect="Right moves the square"
        )
        frame("live", 40, input="right:30", stage_before="play")
        impressions.observe(
            campaign, "I01", at="intro:1", saw="The square moved right", clarity="clear"
        )
        trace["state"] = "complete"
        write_json(folder / "trace.json", trace)

    return record
