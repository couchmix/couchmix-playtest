"""Vary one command, testing hold lengths or fixed-time alternatives."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from . import roster
from .game import Step
from .report import index, render
from .review import digest, load_trace
from .session import replay_actions, run, write_json


def _variant(trial, number, command):
    """Keep the original replay groups except at the two screens a sweep compares."""
    changed = deepcopy(trial)
    frames = changed["frames"]
    if number is None:
        number = len(frames)
        frames.append({})
    if frames[number].get("lifecycle"):
        raise ValueError("Choose a controller move outside a console event")
    frames[number]["input"] = str(command)
    # check_sweep compares the preceding screen, and the result shows the immediate
    # response. Without a freeze either could be an earlier picture from the film.
    frames[number - 1].pop("sample", None)
    frames[number].pop("sample", None)
    return changed


def vary(trial, number, hold):
    if not 1 <= number < len(trial["frames"]):
        raise ValueError("Select a move from the input log, starting at 1")
    selected = trial["frames"][number]
    old = Step.parse(selected["input"])
    if not old.pads:
        raise ValueError("Select a move that presses a control")
    return _variant(trial, number, replace(old, frames=hold))


def alternatives(trial, game, number, commands):
    if number is not None and not 1 <= number < len(trial["frames"]):
        raise ValueError("Select a move from the input log, starting at 1")
    count = len(roster.players(trial)) if game.device == "gamepad" else 1
    options = [game.validate(Step.parse(c), pad_count=count) for c in commands]
    if len(set(options)) != len(options) or not 2 <= len(options) <= 30:
        raise ValueError("Use 2–30 distinct commands")
    original = options[0] if number is None else Step.parse(trial["frames"][number]["input"])
    cases = []
    for i, command in enumerate(options, 1):
        if command.ticks != original.ticks:
            raise ValueError(
                f"Alternative commands must each last {original.ticks} ticks including release"
            )
        cases.append((f"option-{i:02}", _variant(trial, number, command)))
    return cases


def sweep(
    game,
    source,
    out,
    number,
    holds=None,
    *,
    commands=None,
    no_audio=False,
    no_virtual_clock=False,
    no_rumble=False,
):
    trial = load_trace(source)
    replay_actions(trial, game)
    if trial["state"] != "complete":
        raise ValueError("Select a completed trial")
    if (commands is None) == (holds is None):
        raise ValueError("Choose hold durations or equal-time commands")
    if commands is not None:
        cases = alternatives(trial, game, number, commands)
    else:
        if number is None:
            raise ValueError("Use --commands with --next")
        if not 2 <= len(holds) <= 30 or len(set(holds)) != len(holds):
            raise ValueError("Use 2–30 distinct durations")
        cases = [(f"hold-{hold:03}", vary(trial, number, hold)) for hold in sorted(holds)]
    original = None if number is None else trial["frames"][number]["input"]
    if number is None:
        number = len(trial["frames"])
    out.mkdir(parents=True, exist_ok=False)
    study = {
        "baseline": digest(trial),
        "move": number,
        "kind": "commands" if commands is not None else "holds",
        "original": original,
        "game": game.slug,
        "device": game.device,
        "trials": [],
    }
    options = {"no_audio": True} if no_audio else {}
    if no_rumble:
        options["no_rumble"] = True
    if no_virtual_clock:
        options["no_virtual_clock"] = True
    for label, variant in cases:
        folder = out / label
        command = Step.parse(variant["frames"][number]["input"])
        run(game, folder, "replay", replay=variant, **options)
        trace, results = render(folder)
        study["trials"].append(
            {
                "frames": command.frames,
                "command": str(command),
                "ticks": command.ticks,
                "after": trace["frames"][number]["file"],
                "path": folder.name,
                "last_screen": trace["frames"][-1]["file"],
                "checks": {k: item["result"] for k, item in results["checks"].items()}
                if results
                else {},
            }
        )
        write_json(out / "sweep.json", study)
    index(out)
    return study
