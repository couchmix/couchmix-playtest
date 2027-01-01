"""Full-size screens, watch coordinates and bounded continuous recording."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from playtester import live, runtime, state
from playtester.film import FILM_SIZE, Filmer, Watch
from playtester.game import parse_resolution
from playtester.session import write_json

HD = (1920, 1080)
CORNER = "corner=1800,980,1920,1080"


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (None, FILM_SIZE),
        ("540p", FILM_SIZE),
        ("960x540", FILM_SIZE),
        ("1080p", HD),
        ("1920x1080", HD),
        (HD, HD),
        (list(HD), HD),
    ],
)
def test_presets(size, expected):
    assert parse_resolution(size) == expected


@pytest.mark.parametrize("bad", ["", "4k", "1080", (1920, 540), [960], {}, [1920.0, 1080], True])
def test_invalid_presets_do_not_launch(bad, tmp_path):
    with pytest.raises(ValueError, match="540p.*1080p"):
        live.start_session("unused", tmp_path / "new", resolution=bad)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(
    ("recorded", "override", "expected"),
    [
        (list(HD), None, HD),
        (list(HD), "540p", FILM_SIZE),
        (None, None, FILM_SIZE),
        (None, "1080p", HD),
    ],
)
def test_live_replay_pins_size_before_start(
    tmp_path, pad_game_fixture, monkeypatch, recorded, override, expected
):
    folder = tmp_path / "replay"
    source = tmp_path / "first"
    source.mkdir()
    trace = {"frames": [{"ticks": 0}], "game": pad_game_fixture.serializable()}
    if recorded:
        trace["runtime"] = {"resolution": recorded}
    write_json(source / "trace.json", trace)

    def start(argv, **kwargs):
        cfg = state.load(Path(argv[-1]).parent, ".live-config", {})
        assert cfg["resolution"] == list(expected)
        write_json(
            folder / "live.json",
            {
                "ready": True,
                "pid": 42,
                "game": "test",
                "title": "test",
                "kind": "web",
                "frame_id": 0,
                "screen": "000.jpg",
                "resolution": cfg["resolution"],
            },
        )

    monkeypatch.setattr(live.subprocess, "Popen", start)
    res = live.start_session(pad_game_fixture.repo, folder, replay_from=source, resolution=override)
    assert res["resolution"] == list(expected)


def test_watch_uses_native_pixels_but_film_remains_compact(tmp_path):
    with pytest.raises(ValueError, match="960x540"):
        Watch.parse(CORNER)
    with pytest.raises(ValueError, match="1920x1080"):
        Watch.parse("box=0,0,1921,1080", size=HD)
    still = Image.new("RGB", HD)
    changed = still.copy()
    changed.paste("white", (1800, 980, 1920, 1080))
    film = Filmer(tmp_path, changed.copy)
    try:
        film.watches["corner"] = Watch.parse(CORNER, size=HD)
        film.begin(0, 1, still, watching=True)
        assert film.tripped.wait(3)
        film.end(changed)
        assert film.trip["name"] == "corner"
    finally:
        film.close()
    with Image.open(tmp_path / "film/000000.jpg") as sample:
        assert sample.size == FILM_SIZE
    _, files = live._save_burst(tmp_path, 1, "wait", [(0, still), (1, changed)])
    assert len(files) == 2
    for name in files:
        with Image.open(tmp_path / name) as exact:
            assert exact.size == HD


def test_watch_client_checks_session_size_and_stopped_metadata(tmp_path, monkeypatch):
    socket = tmp_path / "sock"
    socket.touch()
    meta = {"socket": str(socket)}
    write_json(tmp_path / "live.json", meta)
    with pytest.raises(ValueError, match="960x540"):
        live.watch_session(tmp_path, [CORNER])
    assert live.status_session(tmp_path)["resolution"] == list(FILM_SIZE)
    write_json(tmp_path / "live.json", {**meta, "resolution": list(HD)})
    monkeypatch.setattr(live, "_send_rpc", lambda sock, req: {"ok": True, **req})
    assert live.watch_session(tmp_path, [CORNER])["specs"] == [CORNER]
    assert live.status_session(tmp_path)["resolution"] == list(HD)


def test_attaching_to_an_older_live_daemon(tmp_path, monkeypatch):
    socket = tmp_path / "sock"
    socket.touch()
    write_json(tmp_path / "live.json", {"socket": str(socket)})
    monkeypatch.setattr(live, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(live, "_send_rpc", lambda *a, **kw: {"ok": True, "running": True})
    status = live.status_session(tmp_path)
    assert status["running"] and status["resolution"] == list(FILM_SIZE)
    monkeypatch.setattr(live, "_send_rpc", lambda *a, **kw: {"ok": False})
    assert live.status_session(tmp_path) == {"ok": False}


def test_hd_crop_cannot_silently_clamp_to_a_film_sample(tmp_path):
    image = tmp_path / "film.jpg"
    Image.new("RGB", FILM_SIZE).save(image)
    with pytest.raises(ValueError, match="960x540"):
        live.crop_session(image, (1400, 400, 1600, 600))
    assert not list(tmp_path.glob("*.png"))


@pytest.mark.parametrize("size", [FILM_SIZE, HD])
def test_compositor_mode_and_pointer_center(pad_game_fixture, tmp_path, monkeypatch, size):
    config = tmp_path / "setup/labwc/rc.xml"
    config.parent.mkdir(parents=True)
    config.touch()
    monkeypatch.setattr(runtime, "CONSOLE", tmp_path)
    monkeypatch.setattr(runtime.shutil, "which", lambda name: name)
    commands = []

    def compositor(*args, env, **kwargs):
        (Path(env["XDG_RUNTIME_DIR"]) / "wayland-0").touch()

    monkeypatch.setattr(runtime.subprocess, "Popen", compositor)
    monkeypatch.setattr(runtime.subprocess, "run", lambda argv, **kw: commands.append(argv))
    renderer = runtime.CouchmixRuntime(pad_game_fixture, tmp_path, tmp_path, None, resolution=size)
    renderer._start_compositor()
    renderer._focus_game()
    w, h = size
    assert commands[0] == ["wlr-randr", "--output", "HEADLESS-1", "--custom-mode", f"{w}x{h}@60Hz"]
    assert commands[-1] == ["wlrctl", "pointer", "move", str(w // 2), str(h // 2)]


def test_native_capture_preserves_fine_detail(pad_game_fixture, tmp_path, monkeypatch):
    original = Image.new("RGB", HD)
    original.putpixel((1857, 979), (255, 255, 255))
    raw = BytesIO()
    original.save(raw, format="PPM")
    monkeypatch.setattr(
        runtime.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw.getvalue()),
    )
    renderer = runtime.CouchmixRuntime(pad_game_fixture, tmp_path, tmp_path, None, resolution=HD)
    captured = renderer._capture()
    assert captured.size == HD
    assert captured.getpixel((1857, 979)) == (255, 255, 255)
    assert captured.getpixel((1856, 979)) == (0, 0, 0)
