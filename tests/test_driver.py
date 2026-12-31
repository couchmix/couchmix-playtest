import json
import random
import shutil
import tarfile
from contextlib import contextmanager

import pytest
from PIL import Image

from playtester.controls import CONTROLS
from playtester.game import DEFAULT_CHECKS, Step, discover_games, load_game
from playtester.player import decide
from playtester.review import load_trace
from playtester.session import jittered, replay_actions, run
from playtester.vision import InferenceError, Vision, local_url


@pytest.mark.parametrize(
    "spec",
    [
        "z:0",
        "space:601",
        "up:3:-1",
        "up+up:3",
        "F11:12",
        "a:3:1:1",
        "wait",
        "right+s:1.5",
        ";echo:1",
    ],
)
def test_reject_commands(spec):
    with pytest.raises(ValueError):
        Step.parse(spec)


def test_input_timing(game):
    step = Step.parse("Up+X:24:6")
    assert str(step) == "up+x:24:6" and step.ticks == 30
    assert list(step.segments()) == [(("up", "x"), 24), ((), 6)]
    assert str(Step.parse("wait:90")) == "wait:90"
    with pytest.raises(ValueError):
        game.validate(Step.parse("a:15"))
    assert jittered(step, 0.5, random.Random(7)) == jittered(step, 0.5, random.Random(7))
    for short in ("wait:10", "enter:5:45"):
        action = Step.parse(short)
        assert jittered(action, 0.25, random.Random(7)) == action


def test_zero_config_discovery_and_manifest_boundaries(tmp_path):
    # Standalone web game directly from couchmix.json — no profile file anywhere.
    web_dir = tmp_path / "harbor"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<!doctype html><body>hi</body>")
    (web_dir / "couchmix.json").write_text(
        json.dumps(
            {
                "games": {
                    "harbor": {
                        "title": "Harbor",
                        "description": "Sail across the bay.",
                        "entry": "index.html",
                        "players": 2,
                        "multi_profile": True,
                    }
                }
            }
        )
    )
    assert discover_games(tmp_path) == {"harbor": web_dir}
    loaded = load_game(web_dir)
    assert loaded.slug == "harbor"
    assert loaded.title == "Harbor"
    assert loaded.kind == "web"
    assert loaded.device == "gamepad"
    assert loaded.keys == CONTROLS
    assert loaded.multi_profile is True
    assert loaded.checks == DEFAULT_CHECKS
    assert "Sail across the bay." in loaded.brief
    assert load_game("harbor", games_root=tmp_path).entry == loaded.entry

    # npm/Vite web game auto-resolves dist/ when package.json is present.
    vite_dir = tmp_path / "vite-game"
    (vite_dir / "dist").mkdir(parents=True)
    (vite_dir / "package.json").write_text('{"name":"vite-game"}')
    (vite_dir / "index.html").write_text("source")
    (vite_dir / "dist/index.html").write_text("built")
    (vite_dir / "couchmix.json").write_text(
        json.dumps({"games": {"vite-game": {"entry": "index.html"}}})
    )
    vite = load_game(vite_dir)
    assert vite.app_root == (vite_dir / "dist").resolve()
    assert vite.entry == (vite_dir / "dist/index.html").resolve()

    # Multi-game repository with native subdir path.
    multi = tmp_path / "bundle"
    (multi / "games/alpha/bin").mkdir(parents=True)
    (multi / "games/beta").mkdir(parents=True)
    exe = multi / "games/alpha/bin/alpha"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    (multi / "games/beta/index.html").write_text("beta")
    (multi / "couchmix.json").write_text(
        json.dumps(
            {
                "games": {
                    "alpha": {"path": "games/alpha", "exec": ["bin/alpha"]},
                    "beta": {"path": "games/beta", "entry": "index.html"},
                }
            }
        )
    )
    with pytest.raises(ValueError, match="multiple games"):
        load_game(multi)
    assert load_game(multi, slug="alpha").kind == "native"
    assert load_game(multi / "games/beta").slug == "beta"

    # Reject path traversal in manifest entry.
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "couchmix.json").write_text(
        json.dumps({"games": {"evil": {"entry": "../harbor/index.html"}}})
    )
    with pytest.raises(ValueError, match="Missing web entry"):
        load_game(evil)

    # Support packed Couchmix .tar.gz release archive directly.
    archive = tmp_path / "harbor-web.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(web_dir / "couchmix.json", arcname="couchmix.json")
        tar.add(web_dir / "index.html", arcname="index.html")
    packed = load_game(archive)
    assert packed.slug == "harbor" and packed.archive == archive.resolve() and packed.kind == "web"


@pytest.mark.parametrize(
    "bad",
    [
        "http://example.com",
        "file:///tmp/",
        "http://127.0.0.1.evil/",
        "http://user:pass@localhost/",
        "https://localhost/path?outside=1",
    ],
)
def test_remote_endpoints_refused(bad):
    with pytest.raises(ValueError):
        local_url(bad)


def test_vision_has_no_walkthrough_or_previous_caption(game, tmp_path):
    class Stub:
        def ask(self, system, task, screens, schema, **kwargs):
            prompt = system + task + str(screens)
            assert game.controls not in prompt
            assert "Do this" not in prompt
            assert "Blue lights appear." not in prompt
            assert game.brief in prompt and "enter:5:35" in prompt
            return {"stage": "menu", "keys": ["enter"], "hold": 5, "rest": 45, "cue": "Start"}

    result = decide(
        Stub(),
        game,
        [{"id": 1, "input": "enter:5:35", "cue": "Do this"}],
        tmp_path / "1.jpg",
        False,
    )
    assert str(result[0]) == "enter:5:45"


def test_invalid_model_action_is_never_played(game, tmp_path):
    class Bad:
        def ask(self, *args, **kwargs):
            return {"stage": "play", "cue": "go", "keys": ["delete"], "hold": 5, "rest": 0}

    with pytest.raises(InferenceError, match="valid move"):
        decide(Bad(), game, [], tmp_path / "test.jpg", True)


def test_router_refreshes_private_worker_address(monkeypatch):
    calls = []

    def send(url, body=None):
        calls.append(url)
        if url.endswith("health"):
            return {
                "all_models_loaded": [
                    {
                        "model_name": "Inkling-2-Mini-Q8_0",
                        "backend_url": f"http://127.0.0.1:{8001 + len(calls)}/v1",
                    }
                ]
            }
        if url.endswith("/props"):
            return {"media_marker": "<image>", "chat_template": "<|message_model|>"}
        if url.endswith("/completion"):
            assert not body["cache_prompt"]
            return {"content": '{"ok":true}'}
        return {}

    monkeypatch.setattr("playtester.vision.send", send)
    c = Vision()
    for _ in range(2):
        assert c.ask("system", "task", [], {"properties": {"ok": {}}})["ok"]
    assert len({url for url in calls if url.endswith("completion")}) == 2
    assert sum(url.endswith("/load") for url in calls) == 2


def test_recorder_replay_and_failure_cleanup(game, tmp_path, monkeypatch):
    record = []

    class Renderer:
        def step(self, action, boot=False):
            record.append(action)
            return Image.new("RGB", (32, 16), "yellow")

    @contextmanager
    def mock(*_):
        try:
            yield Renderer()
        finally:
            record.append("closed")

    monkeypatch.setattr("playtester.session.launch", mock)
    folder = tmp_path / "record"
    trace = run(game, folder, "route")
    assert [f["source"] for f in trace["frames"]] == ["boot", "setup", "route", "route"]
    assert record == [Step((), 36), *game.intro, *game.route, "closed"]
    assert replay_actions(trace, game) == list(game.intro + game.route)
    assert load_trace(folder)["frames"][-1]["ticks"] == 70
    with pytest.raises(FileExistsError):
        run(game, folder, "route")

    idle = run(game, tmp_path / "idle", "idle")
    assert [row["input"] for row in idle["frames"]] == [None, "enter:5:20", "wait:25", "wait:20"]
    assert [row["ticks"] for row in idle["frames"]] == [row["ticks"] for row in trace["frames"]]
    assert [row["source"] for row in idle["frames"]] == ["boot", "setup", "idle", "idle"]

    # Zero-config idle mode works even with no route or intro.
    from dataclasses import replace

    bare = replace(game, intro=(), route=())
    bare_idle = run(bare, tmp_path / "bare-idle", "idle", steps=3)
    assert [row["input"] for row in bare_idle["frames"]] == [None, "wait:60", "wait:60", "wait:60"]

    def fail(*_):
        raise InferenceError("unavailable")

    monkeypatch.setattr("playtester.session.decide", fail)
    with pytest.raises(InferenceError):
        run(game, tmp_path / "partial", "discover", client=Vision())
    partial = load_trace(tmp_path / "partial")
    assert partial["state"] == "interrupted" and len(partial["frames"]) == 1
    assert record[-1] == "closed"


def test_reject_image_path_substitution(trial_factory, read, tmp_path):
    folder = trial_factory()
    t = read(folder / "trace.json")
    t["frames"][0]["file"] = "../../private.jpg"
    (folder / "trace.json").write_text(json.dumps(t))
    with pytest.raises(ValueError):
        load_trace(folder)
    t["frames"][0]["file"] = "screens/000.jpg"
    (folder / "trace.json").write_text(json.dumps(t))
    dest = folder / t["frames"][0]["file"]
    shutil.move(dest, tmp_path / "other.jpg")
    dest.symlink_to(tmp_path / "other.jpg")
    with pytest.raises(ValueError):
        load_trace(folder)
