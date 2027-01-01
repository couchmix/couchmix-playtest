"""Check universal Couchmix P1 controller delivery across native and web runtimes."""

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from playtester.analysis import condition
from playtester.anchors import anchor_path, includes, rule_id, snapshot_rules
from playtester.controls import AXIS_CHECK, CONTROLS, PAD_PROTOCOL, State
from playtester.game import Step, load_game
from playtester.player import decide
from playtester.proxy import CONSOLE, RUNTIME, Proxy
from playtester.review import check_controller, check_device, digest, load_review, load_trace
from playtester.runtime import WEB_RUNTIME_CACHE, launch
from playtester.session import replay_actions, run, write_json


def pad_game(game):
    return replace(
        game,
        keys=CONTROLS,
        device="gamepad",
        multi_profile=True,
        intro=(),
        route=(Step.parse("a:6:4"), Step.parse("ls-right@50+rt:15:5")),
    )


@pytest.mark.parametrize(
    "chord",
    [
        "guide",
        "left+right",
        "up+down",
        "ls-left+ls-right",
        "ls-up@0",
        "rt@101",
        "rt@25+rt",
        "rs-right+rs-right@25",
        "rt@-5",
        "rb@50",
        "esc",
        "ls-up@",
        "w",
    ],
)
def test_reject_unsafe_and_contradictory_controls(game, chord):
    with pytest.raises(ValueError):
        pad_game(game).validate(Step.parse(chord + ":12"))


def test_analog_range_and_holds(game):
    action = pad_game(game).validate(Step.parse("ls-left+ls-up+rs-down@25+rt@75+x:60:4"))
    assert str(action) == "ls-left+ls-up+rs-down@25+rt@75+x:60:4"
    state = State.from_controls(action.keys)
    assert state.buttons == ("x",)
    assert state.axes == (-23170, -23170, 0, 8192, 0, 24575)
    assert includes(action.keys, ["rt"]) and not includes(action.keys, ["rt@25"])
    assert State.from_controls(("left",)).axes == (0,) * 6
    assert State.from_controls(("ls-left",)).axes == (-32768, 0, 0, 0, 0, 0)
    assert list(action.segments())[-1] == ((), 4)


def test_free_player_gets_layout_without_answers(game, tmp_path):
    class Player:
        calls = 0

        def ask(self, system, task, frames, schema, **kwargs):
            self.calls += 1
            assert "P1 gamepad" in system and "keyboard" not in system
            assert game.controls not in system and "Blue lights" not in task
            assert "controls" in schema["properties"] and "keys" not in schema["properties"]
            chord = ["up", "down"] if self.calls == 1 else ["a", "ls-right@50"]
            return {"stage": "play", "controls": chord, "hold": 36, "rest": 0, "cue": "arrow"}

    client = Player()
    action, _, _ = decide(client, pad_game(game), [], tmp_path / "unused.jpg", False)
    assert str(action) == "a+ls-right@50:36" and client.calls == 2


def test_old_traces_and_screen_rules_stay_separate(game, trial_factory, tmp_path):
    trial = load_trace(trial_factory())
    trial["game"].pop("device", None)
    pad = pad_game(game)
    with pytest.raises(ValueError, match="same input device"):
        replay_actions(trial, pad)
    changed = {**trial, "game": {**trial["game"], "device": "gamepad"}}
    assert condition(changed) != condition(trial)
    base = tmp_path / "profiles"
    (base / "gamepad").mkdir(parents=True)
    anchor_path(trial, base).write_text("[]")
    (base / "gamepad/fake.rules.json").write_text('{"start":["a"]}')
    assert anchor_path(trial, base) != anchor_path(changed, base)
    snapshot = tmp_path / "saved"
    snapshot_rules([pad], snapshot, base)
    assert rule_id("fake", base) != rule_id("fake", base, "gamepad")
    assert rule_id("fake", snapshot, "gamepad") == rule_id("fake", base, "gamepad")
    assert not anchor_path(trial, snapshot).exists()


def couchmix_metadata():
    """Pre-multiplayer protocol, retained verbatim for the legacy validation path."""
    axis_check = []
    for names in AXIS_CHECK:
        s = State.from_controls(names)
        axis_check.append(
            {
                "frames": 0,
                "buttons": list(s.buttons),
                "axes": list(s.axes),
                "received_buttons": list(s.buttons),
                "received_axes": [v / (32768 if v < 0 else 32767) for v in s.axes],
                "evdev_clients": 1,
                "unread_bytes": 0,
            }
        )
    return {
        "protocol": 5,
        "runtime": {"backend": "couchmix", "compositor": "labwc", "capture": "grim"},
        "controller": {
            "service": "couchmix-input",
            "command": "dev_input",
            "pad": 1,
            "readback": "couchmix evdev",
            "pad_opened": True,
            "axis_check": axis_check,
        },
        "source": {
            "controller": dict.fromkeys(
                (
                    "couchmix_input.py",
                    "virtualpad.py",
                    "jail.py",
                    "manifest.py",
                    "wayland.py",
                    "couchmix-wlproxy",
                    "pad_shim.c",
                ),
                "a" * 64,
            )
        },
    }


def test_p1_evidence_validation_universal_and_legacy():
    trace = {**couchmix_metadata(), "game": {"kind": "native", "device": "gamepad"}}
    check_device(trace)
    trace["controller"]["pad"] = 2
    with pytest.raises(ValueError, match="P1"):
        check_device(trace)
    trace["controller"]["pad"] = 1
    trace["runtime"]["backend"] = "other"
    with pytest.raises(ValueError, match="P1"):
        check_device(trace)
    trace["runtime"]["backend"] = "couchmix"
    del trace["source"]["controller"]["couchmix-wlproxy"]
    with pytest.raises(ValueError, match="fingerprint"):
        check_device(trace)

    # Legacy protocol 3 traces remain readable.
    legacy = {
        "protocol": 3,
        "controller": {
            "service": "couchmix-input",
            "command": "dev_input",
            "pad": 1,
            "readback": "Godot Input",
        },
        "source": {"controller": {"couchmix_input.py": "a" * 64, "virtualpad.py": "b" * 64}},
        "game": {"engine": "godot", "device": "gamepad"},
    }
    check_device(legacy)


def test_dropped_release_is_not_valid_evidence():
    row = {
        "id": 1,
        "input": "a:5:2",
        "controller": [
            {
                "buttons": ["a"],
                "axes": [0] * 6,
                "received_buttons": ["a"],
                "received_axes": [0.0] * 6,
                "evdev_clients": 1,
                "frames": 5,
            }
        ],
    }
    trace = {"protocol": 5, "game": {"kind": "native"}}
    with pytest.raises(ValueError, match="readback"):
        check_controller(trace, row)
    row["controller"].append({**row["controller"][0], "frames": 2, "buttons": []})
    with pytest.raises(ValueError, match="readback"):
        check_controller(trace, row)
    row["controller"][1]["received_buttons"] = []
    check_controller(trace, row)
    del row["controller"][0]["evdev_clients"]
    with pytest.raises(ValueError, match="readback"):
        check_controller(trace, row)


def test_shutdown_messages_are_separate_from_gameplay():
    from playtester.report import split_messages

    error = "SCRIPT ERROR: Invalid type"
    cleanup = "ERROR: 34 resources still in use at exit (run with --verbose for details)."
    assert split_messages({"runtime_errors": [cleanup, error]}) == ([error], [cleanup])


def test_no_keyboard_fallback_if_proxy_is_missing(game, tmp_path, monkeypatch):
    def fail(self, kind):
        raise RuntimeError("pad missing")

    monkeypatch.setattr(Proxy, "start", fail)
    with pytest.raises(RuntimeError, match="pad missing"), launch(pad_game(game), tmp_path):
        pytest.fail("Game started without a controller")


@pytest.fixture
def couchmix_stack():
    required = ("labwc", "grim", "wlr-randr", "bwrap", "cc")
    if not all(shutil.which(cmd) for cmd in required) or not (
        CONSOLE / "input/couchmix_input.py"
    ).is_file():
        pytest.skip("Universal Couchmix stack (labwc, grim, wlr-randr, bwrap, COUCHMIX_ROOT) needed")


@pytest.mark.runtime
def test_universal_couchmix_web_game_controls_and_freeze(couchmix_stack, tmp_path):
    """Any Couchmix web game runs through real couchmix-web + Jail + labwc + grim + couchmix-input."""
    if not any(WEB_RUNTIME_CACHE.glob("web-runtime-*")):
        pytest.skip("Run ./setup-controller to install the Couchmix web runtime")
    repo = tmp_path / "webpad"
    repo.mkdir()
    (repo / "couchmix.json").write_text(
        json.dumps(
            {
                "games": {
                    "webpad": {
                        "title": "Web Pad Test",
                        "entry": "index.html",
                        "players": 4,
                        "multi_profile": True,
                    }
                }
            }
        )
    )
    # Minimal WebGL2 + Gamepad API web game: blue neutral, green when A held, red when RT > 0.4.
    (repo / "index.html").write_text("""<!doctype html><body style="margin:0;overflow:hidden">
<canvas id="c" width="960" height="540" style="width:100vw;height:100vh;display:block"></canvas>
<script>
const gl = document.getElementById('c').getContext('webgl2');
function draw() {
  const pad = Array.from(navigator.getGamepads()).find(p => p && p.connected);
  let r = 0.0, g = 0.0, b = 1.0;
  if (pad) {
    if (pad.buttons[0] && pad.buttons[0].pressed) { r = 0; g = 1; b = 0; }
    else if (pad.buttons[7] && pad.buttons[7].value > 0.4) { r = 1; g = 0; b = 0; }
    else if (pad.axes[0] > 0.4) { r = 1; g = 1; b = 0; }
  }
  gl.clearColor(r, g, b, 1);
  gl.clear(gl.COLOR_BUFFER_BIT);
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script></body>""")
    g = load_game(repo, boot=30)
    out = tmp_path / "trial"
    with launch(g, tmp_path) as r:
        assert r.pad_opened
        neutral = r.step(Step.parse("wait:20"), boot=True)
        assert neutral.getpixel((480, 270))[2] > 200
        held_a = r.step(Step.parse("a:18"))
        assert held_a.getpixel((480, 270))[1] > 200
        held_rt = r.step(Step.parse("rt@75:18"))
        assert held_rt.getpixel((480, 270))[0] > 200 and held_rt.getpixel((480, 270))[1] < 50
        held_stick = r.step(Step.parse("ls-right@75:18"))
        px = held_stick.getpixel((480, 270))
        assert px[0] > 200 and px[1] > 200 and px[2] < 50
        released = r.step(Step.parse("wait:15"))
        assert released.getpixel((480, 270))[2] > 200

    # Also verify full session recording + trace validation.
    run(g, out, "idle", steps=1)
    trace = load_trace(out)
    assert trace["protocol"] == PAD_PROTOCOL
    assert trace["runtime"]["backend"] == "couchmix"
    assert trace["controller"]["pad_opened"] is True
    assert len(trace["controller"]["axis_check"]["1"]) == 2


@pytest.mark.runtime
def test_universal_couchmix_native_sdl2_game_zero_config(couchmix_stack, tmp_path):
    """A pure C + SDL2 + GLES2 Couchmix game (not Godot, not Web) runs with zero config."""
    sdl_inc = RUNTIME / "usr/include"
    sdl_lib = RUNTIME / "lib"
    if not (sdl_lib / "libSDL2-2.0.so.0").is_file() or not (sdl_inc / "SDL2/SDL.h").is_file():
        pytest.skip("SDL2 headers/libs in .venv/controller needed for native C/SDL2 fixture")
    src = tmp_path / "game.c"
    src.write_text(r"""
#include <GLES2/gl2.h>
#include <SDL2/SDL.h>
#include <stdbool.h>

int main(void) {
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) < 0) return 1;
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
    SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2);
    SDL_Window *win = SDL_CreateWindow("SDL2 Pad", 0, 0, 960, 540,
        SDL_WINDOW_OPENGL | SDL_WINDOW_FULLSCREEN_DESKTOP);
    if (!win) return 2;
    SDL_GLContext ctx = SDL_GL_CreateContext(win);
    if (!ctx) return 3;
    SDL_GameController *gc = NULL;
    bool running = true;
    while (running) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev)) {
            if (ev.type == SDL_QUIT) running = false;
            else if (ev.type == SDL_CONTROLLERDEVICEADDED && !gc)
                gc = SDL_GameControllerOpen(ev.cdevice.which);
        }
        float r = 0.0f, g = 0.0f, b = 1.0f;
        if (gc) {
            if (SDL_GameControllerGetButton(gc, SDL_CONTROLLER_BUTTON_A)) { r = 0; g = 1; b = 0; }
            else if (SDL_GameControllerGetAxis(gc, SDL_CONTROLLER_AXIS_TRIGGERRIGHT) > 12000) { r = 1; g = 0; b = 0; }
            else if (SDL_GameControllerGetAxis(gc, SDL_CONTROLLER_AXIS_LEFTX) > 12000) { r = 1; g = 1; b = 0; }
        }
        glClearColor(r, g, b, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        SDL_GL_SwapWindow(win);
        SDL_Delay(16);
    }
    SDL_Quit();
    return 0;
}
""")
    repo = tmp_path / "native-sdl"
    (repo / "bin").mkdir(parents=True)
    arch = subprocess.check_output(["cc", "-print-multiarch"], text=True).strip()
    subprocess.run(
        [
            "cc",
            "-O2",
            str(src),
            "-I",
            str(sdl_inc),
            "-I",
            str(sdl_inc / arch),
            "-L",
            str(sdl_lib),
            f"-Wl,-rpath-link,{sdl_lib}:{sdl_lib}/pulseaudio",
            "-lSDL2",
            "-lGLESv2",
            "-o",
            str(repo / "bin/game"),
        ],
        check=True,
    )
    (repo / "couchmix.json").write_text(
        json.dumps({"games": {"native-sdl": {"title": "Native SDL2", "exec": ["bin/game"]}}})
    )
    g = load_game(repo, boot=20)
    assert g.kind == "native"
    with launch(g, tmp_path) as r:
        assert r.pad_opened
        im0 = r.step(Step.parse("wait:15"), boot=True)
        assert im0.getpixel((480, 270))[2] > 200
        im_a = r.step(Step.parse("a:15"))
        assert im_a.getpixel((480, 270))[1] > 200
        im_rt = r.step(Step.parse("rt@75:15"))
        assert im_rt.getpixel((480, 270))[0] > 200 and im_rt.getpixel((480, 270))[1] < 50
        im_ls = r.step(Step.parse("ls-right@75:15"))
        px = im_ls.getpixel((480, 270))
        assert px[0] > 200 and px[1] > 200 and px[2] < 50


def test_repeated_menu_input_counts_edges_not_holds():
    from playtester.analysis import opening_repeats

    rows = [
        {"id": n, "input": command, "source": "discover"}
        for n, command in enumerate(
            ["a:5:5", "y:5:30", "y:5:45", "y:100", "y:5:45", "wait:12", "y:5:45", "a:5:25"], 1
        )
    ]
    assert opening_repeats(rows, 8) == [{"controls": ("y",), "frames": [2, 3, 4, 7]}]
    assert opening_repeats(rows, 4) == []
    assert not opening_repeats([{**r, "source": "setup"} for r in rows], 8)


def _write_protocol_5(modern):
    t = load_trace(modern)
    t["game"]["device"] = "gamepad"
    t["game"]["keys"] = CONTROLS
    t.update(couchmix_metadata())
    for i, row in enumerate(t["frames"]):
        row["sha256"] = hashlib.sha256((modern / row["file"]).read_bytes()).hexdigest()
        row["input"] = [None, "right:5:10", "a+ls-up+rs-right@50+rt@25:5:10", "a:5:10"][i]
        command = Step.parse(row["input"]) if i else Step((), t["game"]["boot"])
        row["ticks"] = i * 15
        row["controller"] = []
        for controls, n in command.segments():
            state = State.from_controls(controls)
            row["controller"].append(
                {
                    "frames": n,
                    "buttons": state.buttons,
                    "received_buttons": state.buttons,
                    "axes": state.axes,
                    "received_axes": [v / (32768 if v < 0 else 32767) for v in state.axes],
                    "evdev_clients": 1,
                    "unread_bytes": 0,
                }
            )
    write_json(modern / "trace.json", t)
    return digest(t)


def test_protocol_5_review_digest_survives_loading(trial_factory):
    folder = trial_factory(total=4)
    original = _write_protocol_5(folder)
    review = folder / "review.json"
    data = json.loads(review.read_text())
    write_json(review, {**data, "trace": original})
    trace = load_trace(folder)
    assert digest(trace) == original
    assert load_review(folder, trace)["trace"] == original
    assert "pads" not in trace["controller"]


@pytest.mark.runtime
def test_index_defaults_to_controller_and_can_show_history(trial_factory, tmp_path):
    from playwright.sync_api import sync_playwright

    from playtester.report import index

    legacy = trial_factory("legacy", total=3, with_review=False)
    modern = trial_factory("modern", total=3, with_review=False)
    t = load_trace(legacy)
    t["game"].pop("device", None)
    write_json(legacy / "trace.json", t)
    _write_protocol_5(modern)
    index(tmp_path)
    with sync_playwright() as pw:
        if not Path(os.getenv("CHROMIUM") or pw.chromium.executable_path).exists():
            pytest.skip("Install Chromium")
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), headless=True)
        page = browser.new_page(offline=True)
        page.goto((tmp_path / "index.html").as_uri())
        assert page.locator("#device").input_value() == "gamepad"
        assert page.locator("#count").inner_text() == "1 complete · 5 pad states verified"
        assert page.locator(".tile:visible").count() == 1
        assert "couchmix p1" in page.locator(".tile:visible").inner_text().lower()
        page.locator("#device").select_option("keyboard")
        assert page.locator("#count").inner_text() == "1 complete"
        page.locator("#device").select_option("")
        assert page.locator(".tile:visible").count() == 2
        for report in ("report.html", "blind.html"):
            page.set_viewport_size({"width": 360, "height": 740})
            page.goto((modern / report).as_uri() + "#frame-0")
            assert "Neutral" in page.locator("#pad strong").text_content()
            page.locator("#next").click()
            assert "D-pad →" in page.locator("#pad strong").text_content()
            page.locator("#next").click()
            assert page.locator("#pad strong").text_content() == "P1 received · A"
            assert page.locator(".timing").text_content() == "5 ticks then 10 neutral"
            assert page.locator(".axis span").all_text_contents() == ["LS 100%", "RS 50%"]
            assert page.locator(".triggers span").all_text_contents() == ["0%", "25%"]
            assert page.locator(".axis").first.get_attribute("aria-label") == "LS · X 0% · Y -100%"
            assert page.locator("#pad").evaluate("e => e.scrollWidth <= e.clientWidth")
        assert "Universal Couchmix runtime" in (modern / "report.html").read_text()
        page.goto((legacy / "report.html").as_uri())
        assert page.locator("#pad").count() == 0
        browser.close()
