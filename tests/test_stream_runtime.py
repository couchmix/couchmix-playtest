"""Continuous controller batches. A virtual clock makes exact input boundaries testable."""

from unittest.mock import Mock

import pytest
from PIL import Image

from playtester import runtime
from playtester.game import FPS, Step


class Clock:
    """A monotonic clock and the film's interrupt event, sharing one timeline."""

    now = 0.0
    interrupt = float("inf")

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def wait(self, seconds):
        self.now = min(self.now + seconds, self.interrupt)
        return self.is_set()

    def is_set(self):
        return self.now >= self.interrupt


@pytest.fixture
def rig(tmp_path, game, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(runtime, "time", clock)
    proxy = Mock()
    proxy.pads_opened = {"1": True}
    proxy.send.side_effect = lambda keys: keys
    proxy.verify.side_effect = lambda keys, n: {"keys": keys, "frames": n, "pads": {"1": {"evdev_clients": 1}}}
    runner = runtime.CouchmixRuntime(game, tmp_path, tmp_path, proxy)
    runner.film = Mock(tripped=clock)
    runner.frozen = True
    runner._unfreeze = Mock(side_effect=lambda: setattr(runner, "frozen", False))
    runner._freeze = Mock(side_effect=lambda: setattr(runner, "frozen", True))
    runner._capture = Mock(return_value=Image.new("RGB", (32, 18), "red"))
    return runner, clock


def batch(runner, *inputs, **kwargs):
    actions = [Step.parse(text) for text in inputs]
    return runner.batch(actions, tick=200, step_id=7, watching=True, **kwargs)


def test_failed_final_picture_does_not_advance_the_audio_clock(rig):
    runner, _ = rig
    runner.audio = Mock()
    runner._capture.side_effect = OSError("screenshot failed")
    with pytest.raises(OSError, match="screenshot failed"):
        batch(runner, "right:12")
    runner.audio.begin.assert_called_once_with(200)
    runner.audio.pause.assert_called_once_with(200)


def test_batch_freezes_and_captures_once_with_per_action_evidence(rig):
    runner, clock = rig
    final, steps = batch(
        runner, "right:12:3", "left:3", "wait:3", stop_on_change=True, stop_on_stall=True
    )
    assert final is runner.last_image is runner._capture.return_value
    runner._unfreeze.assert_called_once()
    runner._freeze.assert_called_once()
    runner._capture.assert_called_once()
    runner.film.begin.assert_called_once_with(
        200, 7, None, True, moving=True, stop_on_change=True, stop_on_stall=True,
        continue_screen_watch=False,
    )
    assert [(c.args, c.kwargs["moving"]) for c in runner.film.advance.call_args_list] == [
        ((212, 7), False),
        ((215, 8), True),
        ((218, 9), False),
    ]
    runner.film.pause.assert_called_once()
    runner.film.end.assert_called_once_with(final, 221)
    assert runner.frozen and runner.pad_opened and runner.ticks == 21
    assert clock.now == pytest.approx(21 / FPS + 0.03)
    assert [s.seconds for s in steps] == pytest.approx([15 / FPS, 3 / FPS, 3 / FPS + 0.03])
    assert [str(s.action) for s in steps] == ["right:12:3", "left:3", "wait:3"]
    assert [[(r["keys"], r["frames"]) for r in s.readbacks] for s in steps] == [
        [(("right",), 12), ((), 3)],
        [(("left",), 3)],
        [((), 3)],
    ]
    assert runner.readbacks == steps[-1].readbacks and runner.last_action == steps[-1].action


@pytest.mark.parametrize(
    ("tick", "commands"),
    [
        (4, ["right:4"]),
        (13, ["right:12:1"]),
        (20, ["right:12:4", "left:4"]),
        (29, ["right:12:4", "left:12:1"]),
    ],
)
def test_interrupt_records_the_actual_hold_and_release(rig, tick, commands):
    runner, clock = rig
    clock.interrupt = tick / FPS
    final, steps = batch(runner, "right:12:4", "left:12:4", "up:10", burst=4)
    assert runner.ticks == tick and runner.frozen
    assert [str(s.action) for s in steps] == commands
    assert sum(r["frames"] for s in steps for r in s.readbacks) == tick
    assert runner.proxy.send.call_count == sum(len(s.readbacks) for s in steps)
    assert runner.burst_frames == []
    runner._capture.assert_called_once()
    runner.film.end.assert_called_once_with(final, 200 + tick)


def test_a_trip_between_commands_does_not_send_a_phantom_input(rig):
    runner, clock = rig
    runner.film.advance.side_effect = lambda *_args, **_kwargs: setattr(
        clock, "interrupt", clock.now
    )
    _, steps = batch(runner, "up:6", "left:6")
    assert len(steps) == 1 and steps[0].action == Step.parse("up:6")
    runner.proxy.send.assert_called_once_with(("up",))
    assert runner.ticks == 6


def test_burst_only_films_the_final_action_even_without_a_film_thread(rig):
    runner, clock = rig
    runner.film = None
    at = []

    def capture():
        at.append((round(clock.now * FPS), runner.frozen))
        return Image.new("RGB", (32, 18))

    runner._capture.side_effect = capture
    final, steps = batch(runner, "up:60", "right:60", burst=4)
    assert len(steps) == 2 and runner.burst_frames[-1][1] is final
    assert at == [(75, False), (90, False), (105, False), (122, True)]


def test_batch_validation_is_atomic_and_mid_batch_errors_freeze(rig):
    runner, _ = rig
    with pytest.raises(ValueError, match="not on"):
        batch(runner, "up:2", "y:3")
    runner._unfreeze.assert_not_called()
    runner.proxy.send.assert_not_called()
    runner.proxy.send.side_effect = [("up",), RuntimeError("lost controller")]
    with pytest.raises(RuntimeError, match="lost controller"):
        batch(runner, "up:2", "right:3", "wait:5")
    runner._freeze.assert_called_once()
    runner.film.drop.assert_called_once()
    runner.film.end.assert_not_called()
    runner._capture.assert_not_called()
    assert runner.frozen


def test_stall_watch_is_only_active_while_moving(rig, pad_game_fixture):
    runner, _ = rig
    runner.game = pad_game_fixture
    batch(runner, "rt@50:4", "ls-right@50+a:8:2", "rs-up:4", "x:3", stop_on_stall=True)
    assert runner.film.begin.call_args.kwargs["moving"] is False
    assert [c.kwargs["moving"] for c in runner.film.advance.call_args_list] == [
        True,
        False,
        True,
        False,
    ]


def test_boot_still_settles_and_returns_a_single_image_without_filming(rig):
    runner, _ = rig
    runner._is_blank = Mock(return_value=False)
    runner._wait_evdev_drain = Mock()
    action = Step.parse("wait:4")
    assert runner.step(action, boot=True) is runner.last_image
    assert runner.last_action == action and runner.readbacks[0]["frames"] == 4
    runner.film.begin.assert_not_called()
    runner.film.end.assert_not_called()
    assert runner._wait_evdev_drain.call_count == 2
    assert runner.frozen and runner.ticks == 4


def test_readback_does_not_extend_every_later_input(rig):
    runner, clock = rig
    delivered = []

    def verify(keys, frames):
        delivered.append(clock.now)
        clock.sleep(0.008)
        return {"keys": keys, "frames": frames}

    runner.proxy.verify.side_effect = verify
    _, steps = batch(runner, *(["right:4:2", "left:4:2"] * 25))
    assert delivered == pytest.approx([i / FPS for n in range(50) for i in (6 * n + 4, 6 * n + 6)])
    assert clock.now == pytest.approx(5 + 0.008 + 0.03)
    assert [s.virtual_ms for s in steps] == pytest.approx([108] + [100] * 49)
    assert runner.last_virtual_ms == pytest.approx(100)


def test_late_readback_preserves_short_taps_and_recovers_on_the_next_long_hold(rig):
    runner, clock = rig
    sent = []
    runner.proxy.send.side_effect = lambda keys: sent.append(clock.now) or keys

    def verify(keys, frames):
        if len(sent) == 1:
            clock.sleep(0.05)
        return {"keys": keys, "frames": frames}

    runner.proxy.verify.side_effect = verify
    _, steps = batch(runner, "right:3:1", "x:1:1", "left:6")
    assert sent == pytest.approx([i / FPS for i in (0, 6, 7, 8, 9)])
    assert all(r["late_ms"] == 50 for r in steps[1].readbacks)
    assert "late_ms" not in steps[-1].readbacks[0]
    assert sum(s.virtual_ms for s in steps) == pytest.approx(200, abs=0.002)


def test_batch_does_not_charge_a_slow_screenshot_to_the_next_action(rig):
    runner, clock = rig
    runner._capture.side_effect = lambda: clock.sleep(0.5)
    for _ in range(2):
        _, steps = batch(runner, "left:6")
        assert steps[0].virtual_ms == pytest.approx(100)
        assert steps[0].seconds == pytest.approx(0.63)
