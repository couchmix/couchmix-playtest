"""Preserve controller boundaries and film provenance when actions run continuously."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from PIL import Image


def replay_groups(actions, frames):
    """A film sample marks an unfrozen boundary. An older recording freezes after every move."""
    start = 0
    for index in range(1, len(actions) + 1):
        if index == len(actions) or not frames[index].get("sample"):
            yield actions[start:index]
            start = index


def stream(renderer, directory: Path, actions, *, step_id: int, tick: int, **options):
    """Play once, then materialize the intermediate screen paths from existing film JPEGs.

    Never borrow a future picture. If a command is shorter than a film interval the previous
    image can be the only available reference. Label it so nobody infers a response from it.
    """
    final, moves = renderer.batch(actions, step_id=step_id, tick=tick, **options)
    samples = iter(renderer.film.samples())
    upcoming = next(samples, None)
    previous = directory / f"screens/{step_id - 1:03}.jpg"
    sample = {"tick": tick, "step": step_id - 1}
    for offset, move in enumerate(moves):
        start = tick
        tick += move.action.ticks
        if offset == len(moves) - 1:
            yield move, final, None
            return
        frame = step_id + offset
        # The film clock resets at input boundaries. A late sample can have a higher
        # tick than a valid one from the next command, so drain in step order.
        while upcoming and upcoming["step"] <= frame:
            # A picture captured at the instant of sending a command may predate it.
            if upcoming["step"] == frame and start < upcoming["tick"] <= tick:
                sample = upcoming
                previous = renderer.film.folder / f"{sample['n']:06}.jpg"
            upcoming = next(samples, None)
        dest = directory / f"screens/{frame:03}.jpg"
        try:
            os.link(previous, dest)
        except OSError:
            shutil.copyfile(previous, dest)
        # Decode only a thumbnail for visual comparisons. The linked evidence stays full size.
        with Image.open(dest) as picture:
            picture.draft("RGB", (96, 54))
            thumbnail = picture.convert("RGB")
        yield move, thumbnail, sample


def sample_label(row: dict) -> str:
    """Short timing label for sheets, screen viewers and independent reviewers."""
    sample = row.get("sample")
    if not sample:
        return ""
    if sample["step"] != row["id"]:
        return f"prior image at tick {sample['tick']}"
    return f"film at tick {sample['tick']} of {row['ticks']}"
