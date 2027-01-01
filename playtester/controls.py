"""The input vocabulary is independent of game actions, engines, and game state."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

# Positional button order shared across Couchmix's dev_input service.
# The system/Home button belongs to the console.
GODOT_BUTTONS = (
    "a",
    "b",
    "x",
    "y",
    "back",
    None,
    "start",
    "ls",
    "rs",
    "lb",
    "rb",
    "up",
    "down",
    "left",
    "right",
)
WEB_BUTTONS = (
    "a",
    "b",
    "x",
    "y",
    "lb",
    "rb",
    None,
    None,
    "back",
    "start",
    "ls",
    "rs",
    "up",
    "down",
    "left",
    "right",
)
BUTTONS = tuple(name for name in GODOT_BUTTONS if name)
AXES = {
    "ls-left": (0, -1),
    "ls-right": (0, 1),
    "ls-up": (1, -1),
    "ls-down": (1, 1),
    "rs-left": (2, -1),
    "rs-right": (2, 1),
    "rs-up": (3, -1),
    "rs-down": (3, 1),
    "lt": (4, 1),
    "rt": (5, 1),
}
# Keep a compact set of choices in the vision model's schema. Manual paths
# and replays may choose any whole percentage between 1 and 100.
CONTROLS = (*BUTTONS, *AXES, *(f"{name}@50" for name in AXES))
# SDL filters the first small movement and can treat a first half-squeeze
# as the trigger's resting point. Exercise the raw axes before gameplay starts,
# then verify neutral. Never send a button here.
AXIS_CHECK = (("ls-right@2", "ls-down@2", "rs-right@2", "rs-down@2", "lt@2", "rt@2"), ())
PAD_PROTOCOL = 6
LEGACY_PAD_PROTOCOLS = (3, 4)
LAYOUT = (
    "P1 gamepad and any additional gamepads use the same layout. a b x y are the face buttons. up/down/left/right use the D-pad. "
    "ls-right tilts the left stick right, rs-up tilts the right stick up, etc. "
    "ls and rs alone click the sticks. lb/rb are bumpers, lt/rt triggers. "
    "@50 is half tilt or squeeze. Without @, use full deflection. "
    "Combine adjacent directions for diagonals. Never press opposite directions."
)
MULTIPLAYER_INPUTS = (
    "p1=,p2= and similar prefixes identify simultaneous inputs. Unprefixed controls refer "
    "to P1. Omitted pads are neutral. Distinguish each player's actions and verify who joined "
    "from the screen. A single agent controls all pads."
)


def control(name: str) -> bool:
    base, sep, percent = name.partition("@")
    return name in BUTTONS or (
        base in AXES and (not sep or bool(re.fullmatch(r"[1-9][0-9]?|100", percent)))
    )


@dataclass(frozen=True)
class State:
    buttons: tuple[str, ...]
    axes: tuple[int, ...]

    @classmethod
    def from_controls(cls, names):
        buttons = []
        axes = [0.0] * 6
        for name in names:
            if not control(name):
                raise ValueError(f"Unknown gamepad control {name!r}")
            if name in BUTTONS:
                if name in buttons:
                    raise ValueError("Repeated button")
                buttons.append(name)
            else:
                base, _, amount = name.partition("@")
                index, sign = AXES[base]
                if axes[index]:
                    raise ValueError("Use one direction or magnitude per axis")
                axes[index] = sign * int(amount or "100") / 100
        if {"left", "right"} <= set(buttons) or {"up", "down"} <= set(buttons):
            raise ValueError("Opposite D-pad directions")
        for i in (0, 2):
            length = max(1.0, math.hypot(axes[i], axes[i + 1]))
            axes[i] /= length
            axes[i + 1] /= length
        return cls(
            tuple(sorted(buttons)), tuple(round(v * (32768 if v < 0 else 32767)) for v in axes)
        )

    def matches(self, buttons, axes):
        # SDL quantizes triggers and maps the asymmetric signed axis range.
        return (
            self.buttons == tuple(sorted(buttons))
            and len(axes) == 6
            and all(
                abs(requested / (32768 if requested < 0 else 32767) - actual) <= 3 / 32767
                for requested, actual in zip(self.axes, axes, strict=True)
            )
        )

    def check(self, observed, layout, frames, *, pad: int = 1):
        buttons = [layout[i] for i in observed["buttons"]] if layout else list(observed["buttons"])
        if None in buttons or not self.matches(buttons, observed["axes"]):
            raise RuntimeError(f"P{pad} readback failed. Sent {self}, received {observed}")
        return {
            "frames": frames,
            "buttons": self.buttons,
            "axes": self.axes,
            "received_buttons": sorted(buttons),
            "received_axes": [round(v, 6) for v in observed["axes"]],
        }
