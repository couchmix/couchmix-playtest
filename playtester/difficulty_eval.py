"""Grade the pictures from a timing trial offline, without interrupting its inputs."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
from heapq import merge
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from . import film, state
from .game import FPS
from .visuals import make_contact_sheet

SUCCESS_ERROR = 0.03
_INTERVAL = FPS // film.FILM_FPS


@dataclass(frozen=True)
class _Shot:
    tick: int
    path: Path
    frozen: bool = False


def _pictures(directory, trace):
    """Use each real observation once, at its capture tick. Prefer exact frozen screens."""
    frames = trace["frames"]
    pictures = {}
    for row in film.read_index(directory):
        tick, step = row["tick"], row["step"]
        # The film clock resets at each input. An overshoot still belongs to the
        # previous input and cannot establish what happened in the next one.
        if 0 < step < len(frames) and frames[step - 1]["ticks"] < tick <= frames[step]["ticks"]:
            pictures[tick] = _Shot(tick, directory / "film" / f"{row['n']:06}.jpg")
    for frame in frames:
        if not frame.get("sample"):
            tick = frame["ticks"]
            pictures[tick] = _Shot(tick, directory / frame["file"], frozen=True)
    return sorted(pictures.values(), key=lambda shot: shot.tick)


def _crop(image, box, size):
    # Film can be half native resolution, including the original victory picture.
    left, top, right, bottom = box
    width, height = size
    if image.size != size:
        left, top = left * image.width // width, top * image.height // height
        right = (right * image.width + width - 1) // width
        bottom = (bottom * image.height + height - 1) // height
    return image.crop((left, top, right, bottom)).convert("RGB")


def _pair(before, after):
    """Compare at the finer resolution only when both pictures support it."""
    if before.size == after.size:
        return before, after
    if before.width > after.width or before.height > after.height:
        return before.resize(after.size), after
    return before, after.resize(before.size)


@dataclass
class _Loss:
    watch: film.Watch
    opening: Image.Image | None = None
    previous: Image.Image | None = None
    first: int | None = None
    streak: int = 0

    def observe(self, shot, now):
        # Keep an opening anchor for slow drains and a recent one for a refill
        # followed by damage. Hold both steady while confirming the change.
        if self.opening is None:
            self.opening = self.previous = now
        elif any(
            film.changed_fraction(*_pair(before, now), self.watch.only) >= self.watch.threshold
            for before in (self.previous, self.opening)
        ):
            if not self.streak:
                self.first = shot.tick
            self.streak += 1
            if shot.frozen or self.streak >= film.WATCH_SAMPLES:
                return self.first
        else:
            self.previous = now
            self.streak = 0
        return None


def success_window(start_tick: int, end_tick: int, grace_ticks: int) -> tuple[int, int]:
    """Inclusive ticks eligible for success. The opening picture predates the attempt."""
    return max(start_tick + 1, end_tick - FPS), end_tick + grace_ticks


def measure(
    directory: Path,
    trace: dict,
    *,
    start_tick: int,
    end_tick: int,
    grace_ticks: int,
    reference: Path,
    success_box: tuple[int, ...],
    loss_boxes: list[film.Watch],
) -> dict:
    """Score the chosen region throughout the outcome window, independent of HUD loss."""
    with Image.open(reference) as image:
        size = tuple((trace.get("runtime") or {}).get("resolution") or image.size)
        film.Watch.parse("success=" + ",".join(map(str, success_box)), size=size)
        target = _crop(image, success_box, size)
    watches = [_Loss(watch) for watch in loss_boxes]
    first, last = success_window(start_tick, end_tick, grace_ticks)
    best = success = loss = name = None
    samples = 0
    pictures = _pictures(directory, trace)
    # A streamed start can be between film samples. Only the nearest preceding
    # observation may initialize the HUD, never score a prefix hit.
    anchor = max(
        (p.tick for p in pictures if start_tick - _INTERVAL <= p.tick <= start_tick),
        default=start_tick,
    )
    for shot in pictures:
        tick = shot.tick
        if tick < anchor or tick > last or (tick < first and not watches):
            continue
        with Image.open(shot.path) as image:
            if tick >= first:
                current = _crop(image, success_box, size)
                diff = ImageChops.difference(*_pair(target, current))
                error = sum(ImageStat.Stat(diff).mean) / (3 * 255)
                samples += 1
                best = error if best is None else min(best, error)
                if success is None and error <= SUCCESS_ERROR:
                    success = tick
            for detector in watches:
                found = detector.observe(shot, _crop(image, detector.watch.box, size))
                if found is not None and (loss is None or found < loss):
                    loss, name = found, detector.watch.name
            if loss is not None:
                watches.clear()
    if not samples:
        raise ValueError("No pictures in the success window of the replay")
    return {
        "success": success is not None,
        "success_tick": success,
        "best_error": best,
        "samples": samples,
        "loss_tick": loss,
        "loss_name": name,
    }


def _near(shots, tick):
    i = bisect_left(shots, tick, key=lambda shot: shot.tick)
    return min(shots[max(i - 1, 0) : i + 1], key=lambda shot: abs(shot.tick - tick), default=None)


def _nearby(survivors, tick):
    for trial, shots in survivors:
        shot = _near(shots, tick)
        if shot and abs(shot.tick - tick) <= _INTERVAL:
            yield trial, shot


@dataclass
class _Hit:
    trial: str
    shot: _Shot
    label: str


def _outside(failed, low, high):
    # Clamp each channel to the range at that pixel among jittered winners.
    inside = ImageChops.darker(high, ImageChops.lighter(low, failed))
    if film.changed_fraction(inside, failed) >= 0.05:
        return True
    # A changed HUD or prompt can occupy much less than 5% of the picture.
    # Also check mean channel changes in 8x9 tiles to suppress isolated noise.
    tiles = ImageChops.difference(inside, failed).resize((12, 6), Image.Resampling.BOX)
    return any(peak > film.PIXEL_DELTA for _, peak in tiles.getextrema())


def _departures(failures, survivors):
    """Walk failed films together so the envelope is needed for just one tick at a time."""

    @lru_cache(maxsize=max(64, len(survivors) * 2))
    def thumb(path):
        with Image.open(path) as image:
            image.draft("RGB", (96, 54))
            return image.resize((96, 54), Image.Resampling.BOX).convert("RGB")

    seen = set()

    def stream(trial, shots):
        for shot in shots:
            if trial in seen:
                break
            yield shot.tick, trial, shot

    previous = None
    for tick, trial, shot in merge(*(stream(name, shots) for name, shots in failures)):
        if tick != previous:
            previous = tick
            low = high = None
            for _, near in _nearby(survivors, tick):
                current = thumb(near.path)
                low = current if low is None else ImageChops.darker(low, current)
                high = current if high is None else ImageChops.lighter(high, current)
        if low is not None and _outside(thumb(shot.path), low, high):
            seen.add(trial)
            yield _Hit(trial, shot, "outside observed range")


def _clusters(hits):
    """Keep each cluster within a quarter second. Use a real median observation."""
    groups = []
    for hit in sorted(hits, key=lambda h: (h.label, h.shot.tick)):
        if (
            not groups
            or hit.label != groups[-1][0].label
            or hit.shot.tick - groups[-1][0].shot.tick > FPS // 4
        ):
            groups.append([])
        groups[-1].append(hit)
    ranked = [(group[(len(group) - 1) // 2], len(group)) for group in groups]
    return sorted(ranked, key=lambda pair: (-pair[1], pair[0].shot.tick))


def hotspots(
    trials: list[tuple[dict, Path]],
    *,
    start_tick: int,
    end_tick: int,
    loss_boxes: list[film.Watch],
    out: Path,
) -> list[dict]:
    """Rank first observed signals in jittered failures and illustrate the top five."""
    failures, survivors, hits = [], [], []
    for row, directory in trials:
        # Successful baselines can illustrate a measured HUD loss. They can never
        # establish the envelope, and a control or baseline failure is not a hit.
        if not row["jitter"] and not (loss_boxes and row["success"]):
            continue
        if not loss_boxes and row.get("unchanged"):
            continue
        shots = [
            shot
            for shot in _pictures(directory, state.load(directory, "trace", {}))
            if start_tick < shot.tick <= end_tick
        ]
        if row["success"]:
            survivors.append((row["id"], shots))
        elif not loss_boxes:
            failures.append((row["id"], shots))
        elif (tick := row.get("loss_tick")) is not None:
            loss = _near(shots, tick)
            if loss and loss.tick == tick:
                hits.append(_Hit(row["id"], loss, row["loss_name"]))
    if failures and survivors:
        hits.extend(_departures(failures, survivors))

    results, items = [], []
    for hit, count in _clusters(hits)[:5]:
        tick = hit.shot.tick
        results.append({"tick": tick, "count": count, "label": hit.label})
        pair = min(_nearby(survivors, tick), key=lambda p: abs(tick - p[1].tick), default=None)
        if pair:
            trial, near = pair
            items.append((f"Survived {trial} · tick {near.tick}", near.path))
            # make_strip displays at most 52 characters. Keep the full signal in results.
            signal = hit.label if loss_boxes else "outside range"
            caption = f"Failed {hit.trial} · tick {tick} · {count}× · {signal}"
            if len(caption) > 52:
                caption = caption[:51] + "…"
            items.append((caption, hit.shot.path))
    if items:
        make_contact_sheet(
            items,
            out,
            title=f"First observed failure signals · film at {film.FILM_FPS} FPS",
            columns=2,
            tile_width=520,
        )
    return results
