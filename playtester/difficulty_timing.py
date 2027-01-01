"""Construct fixed-duration replay tapes for open-loop timing trials."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import pairwise

from .game import Step


@dataclass
class _Edge:
    """An absolute tick and the legal duration from here to the next edge."""

    target: int
    earliest: int
    latest: int
    minimum: int
    maximum: int
    passive: bool = False


def _clamp(value, low, high):
    return max(low, min(value, high))


def chord(step):
    """Pad-qualified controls at their requested levels, independent of key order."""
    return frozenset(key.removesuffix("@100") for key in step.chord)


def _transition(previous, current):
    """A shared held control ties the two chords to one instantaneous change."""
    if not previous or not current or previous.rest or not previous.pads or not current.pads:
        return None
    old, new = chord(previous), chord(current)
    if old == new:
        return "split"
    if old < new:
        return "press"
    if old > new:
        return "release"
    # A swap or a change of analog pressure has no independent press or release.
    # Compare base controls so changing an axis level never resets it to neutral.
    if {k.partition("@")[0] for k in old} & {k.partition("@")[0] for k in new}:
        return "both"
    return None


def _shift(steps, start_tick, jitter, mode, rng, *, before, after, slack):
    joins = [_transition(a, b) for a, b in pairwise([before, *steps, after])]
    edges = []
    boundaries = []
    tick = start_tick

    def add(kind, minimum, maximum):
        # A split in a hold or wait can move to accommodate nearby events, but
        # is not itself a physical input. Draw noise only for actual changes.
        passive = kind in ("wait", "split")
        radius = jitter if passive or mode in ("both", kind) else 0
        target = tick if passive or not radius else tick + rng.randint(-radius, radius)
        # Only the first press can borrow preceding neutral ticks. Every hold
        # must still spend at least one tick inside the selected window.
        earliest = max(tick - radius, start_tick + 1 if edges else start_tick - slack)
        edges.append(_Edge(target, earliest, tick + radius, minimum, maximum, passive))

    for i, step in enumerate(steps):
        boundaries.append(len(edges))
        if step.pads:
            add(joins[i] or "press", 1, 600)
            tick += step.frames
            # Joined chords end at the following edge, or at the fixed window
            # end when the hold continues into the suffix. Never insert a gap.
            if not joins[i + 1]:
                add("release", int(step.rest > 0), 600)
                tick += step.rest
        else:
            add("wait", 1, 1200)
            tick += step.ticks
    boundaries.append(len(edges))

    # Propagate feasibility back from the fixed end. A greedy forward clamp alone
    # can consume a later one-tick hold or move an edge disabled by --mode.
    low = high = following = tick
    for edge in reversed(edges):
        low = edge.earliest = max(edge.earliest, low - edge.maximum)
        high = edge.latest = min(edge.latest, high - edge.minimum)
        if edge.passive:
            edge.target = _clamp(edge.target, following - edge.maximum, following - edge.minimum)
        following = edge.target

    # Each target is relative to the original recording, never the prior draw.
    low = start_tick - slack
    high = start_tick + jitter if steps[0].pads and joins[0] != "split" else start_tick
    times = []
    for edge in edges:
        actual = _clamp(edge.target, max(low, edge.earliest), min(high, edge.latest))
        times.append(actual)
        low, high = actual + edge.minimum, actual + edge.maximum
    times.append(tick)

    shifted = []
    for step, (i, j) in zip(steps, pairwise(boundaries), strict=True):
        if step.pads:
            press, release, finish = times[i], times[i + 1], times[j]
            shifted.append(Step(pads=step.pads, frames=release - press, rest=finish - release))
        else:
            duration = times[i + 1] - times[i]
            frames = _clamp(step.frames, duration - 600, duration)
            shifted.append(Step((), frames, duration - frames))
    return times[0] - start_tick, shifted, before.pads if joins[0] else ()


def _fill(rows, duration, *, stream, pads=()):
    """Maintain the preceding state until a delayed change, or wait through grace."""
    while duration > 0:
        step = Step(pads=pads, frames=min(duration, 600))
        duration -= step.ticks
        row = {"id": len(rows), "input": str(step), "ticks": rows[-1]["ticks"] + step.ticks}
        if stream or duration:
            row["sample"] = True  # replay_groups only needs the unfrozen boundary marker
        rows.append(row)


def check_events(trace, left, right):
    """The picture at left is the starting state. Only later inputs can be retimed."""
    if any(
        "lifecycle" in row or row.get("source") == "lifecycle"
        for row in trace["frames"][left + 1 : right + 1]
    ):
        raise ValueError("Choose a timing window without console events")


def variant(trace, start, end, *, jitter, mode, window, rng, control=False, grace_ticks=0):
    """Replay through end, perturbing (start, end] or its narrower frame window.

    The do-nothing control always silences the entire attempt. The extra grace
    period starts at the same recorded end tick for all variants.
    """
    left, right = (start, end) if window is None else window
    if not 0 <= start <= left < right <= end < len(trace["frames"]):
        raise ValueError("Choose an attempt and window within the recorded frames")
    if mode not in ("both", "press", "release"):
        raise ValueError("Choose both, press or release for timing jitter")
    if jitter and not control:
        check_events(trace, left, right)
    if type(jitter) is not int or jitter < 0 or type(grace_ticks) is not int or grace_ticks < 0:
        raise ValueError("Jitter and grace must be nonnegative whole ticks")

    replay = deepcopy({**trace, "frames": trace["frames"][: end + 1]})
    rows = replay["frames"]
    if control:
        for row in rows[start + 1 :]:
            step = Step.parse(row["input"])
            row["input"] = str(Step((), step.frames, step.rest))
    elif jitter:
        selected = rows[left + 1 : right + 1]
        steps = [Step.parse(row["input"]) for row in selected]
        before = Step.parse(rows[left]["input"]) if left else None
        after = Step.parse(rows[right + 1]["input"]) if right < end else None
        # Only borrow trailing neutral time within the same uninterrupted
        # attempt. Never move a prior press, release or freeze, or merge taps.
        slack = 0
        if left > start and rows[left].get("sample") and steps[0].pads:
            slack = max(0, (before.rest if before.pads else before.ticks) - 1)
        delay, steps, held = _shift(
            steps, rows[left]["ticks"], jitter, mode, rng, before=before, after=after, slack=slack
        )
        suffix = rows[right + 1 :]
        del rows[left + 1 :]
        if delay < 0:
            duration = before.ticks + delay
            frames = min(before.frames, duration)
            shortened = replace(before, frames=frames, rest=duration - frames)
            rows[-1].update(input=str(shortened), ticks=rows[-1]["ticks"] + delay)
        else:
            _fill(rows, delay, stream=True, pads=held)
        for row, step in zip(selected, steps, strict=True):
            row.update(id=len(rows), input=str(step), ticks=rows[-1]["ticks"] + step.ticks)
            rows.append(row)
        for row in suffix:
            row["id"] = len(rows)
            rows.append(row)
    _fill(rows, grace_ticks, stream=False)
    return replay
