"""Continuous session film and HUD watches, captured on a thread beside the controller.

Film time is game time: it only advances while the game runs, and every picture is indexed by
tick, so second N of film.mp4 is tick N * 60 of the recording.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from io import BytesIO
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageChops

from .audio import BYTES_PER_TICK, CHANNELS, RATE
from .game import FPS, HEIGHT, WIDTH
from .visuals import make_contact_sheet

FILM_FPS = 12
FILM_SIZE = (WIDTH, HEIGHT)
# A pixel counts as changed when any channel moves this far.
PIXEL_DELTA = 48
DEFAULT_WATCH_THRESHOLD = 0.12
# Two pictures in a row, so a one-frame flash doesn't end a move.
WATCH_SAMPLES = 2
# Hearts shake and flash after a hit. A box that just ended a move rests this long.
WATCH_REST = 45
# Compare with every steady picture from the last half second, so a change spread over several short moves still counts.
WATCH_MEMORY = 30
WATCH_ONLY = ("darker", "brighter")


@dataclass(frozen=True)
class Watch:
    name: str
    box: tuple[int, int, int, int]
    threshold: float = DEFAULT_WATCH_THRESHOLD
    only: str | None = None

    @classmethod
    def parse(cls, spec: str, *, size: tuple[int, int] = (WIDTH, HEIGHT)) -> Watch:
        """Read name=left,top,right,bottom[@threshold][:darker|:brighter]."""
        usage = f"Use name=left,top,right,bottom[@threshold][:darker], got {spec!r}"
        name, sep, rest = spec.partition("=")
        rest, colon, only = rest.partition(":")
        if colon and only not in WATCH_ONLY:
            raise ValueError(usage)
        coords, _, limit = rest.partition("@")
        try:
            box = tuple(int(v) for v in coords.split(","))
            threshold = float(limit) if limit else DEFAULT_WATCH_THRESHOLD
        except ValueError as exc:
            raise ValueError(usage) from exc
        if not sep or not name.strip() or len(box) != 4:
            raise ValueError(usage)
        left, top, right, bottom = box
        width, height = size
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise ValueError(f"Watch box {box} must lie inside {width}x{height}")
        if not 0 < threshold <= 1:
            raise ValueError("Watch threshold is a fraction of the box between 0 and 1")
        return cls(name.strip(), box, threshold, only or None)

    def serializable(self) -> dict:
        return {"name": self.name, "box": list(self.box), "threshold": self.threshold, "only": self.only}


def _strongest(image: Image.Image) -> Image.Image:
    r, g, b = image.convert("RGB").split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b)


def _drop(before: Image.Image, after: Image.Image) -> Image.Image:
    """How much darker each pixel got, by its strongest channel or to the eye."""
    strongest = ImageChops.subtract(_strongest(before), _strongest(after))
    return ImageChops.lighter(strongest, ImageChops.subtract(before.convert("L"), after.convert("L")))


def changed_fraction(before: Image.Image, after: Image.Image, only: str | None = None) -> float:
    """Share of pixels that moved by more than PIXEL_DELTA, or got that much darker or brighter."""
    if only == "darker":
        moved = _drop(before, after)
    elif only == "brighter":
        moved = _drop(after, before)
    else:
        moved = _strongest(ImageChops.difference(before.convert("RGB"), after.convert("RGB")))
    histogram = moved.histogram()
    return sum(histogram[PIXEL_DELTA + 1 :]) / max(1, sum(histogram))


def _palette_shift(before: Image.Image, after: Image.Image) -> float:
    """How much the colors changed, independent of where they moved during a camera pan."""
    a, b = before.histogram(), after.histogram()
    difference = sum(abs(sum(a[i : i + 16]) - sum(b[i : i + 16])) for i in range(0, len(a), 16))
    return difference / (2 * len(before.getbands()) * before.width * before.height)


class _ScreenWatch:
    """Optional visual cues for one act, including its individually frozen moves."""

    def __init__(self, before: Image.Image | None, change: bool, stall: bool):
        self.change = change
        self.stall = stall
        self.previous = self._thumb(before) if change and before is not None else None
        self.jump: tuple[Image.Image, float, int] | None = None
        self.moving_since: int | None = None
        self.anchor: Image.Image | None = None
        self.since = 0
        self.last_tick = 0

    @staticmethod
    def _thumb(image: Image.Image) -> Image.Image:
        return image.resize((160, 90), Image.Resampling.BOX).convert("RGB")

    def motion(self, moving: bool, tick: int):
        if moving != (self.moving_since is not None):
            self.moving_since = tick if moving else None
            self.anchor = None
            self.since = tick

    def compare(
        self, image: Image.Image, tick: int, *, final: bool = False, same_motion: bool = True
    ) -> dict | None:
        check_stall = self.stall and same_motion and self.moving_since is not None
        if not self.change and not check_stall:
            return None
        now = self._thumb(image)
        previous, self.previous = self.previous, now
        if self.change and previous is not None:
            step = changed_fraction(previous, now)
            if self.jump:
                # Short fades and animated popups may take a few pictures to settle.
                # Cancel if the screen returns to its original state (e.g. a hit flash).
                old, size, started = self.jump
                # The frozen picture is a separate observation. The wall clock used
                # for the last film sample may have overshot the nominal end tick.
                if final or tick > started:
                    if tick - started > FPS // 3 or changed_fraction(old, now) < 0.12:
                        self.jump = None
                    elif step <= size / 4:
                        return {"name": "screen-change", "tick": tick, "changed": round(size, 3)}
            elif step >= 0.12 and (_palette_shift(previous, now) >= 0.08 or step >= 0.60):
                self.jump = (previous, step, tick)
        if check_stall and tick >= self.since:
            # Measure against a fixed reference so slow travel adds up. A pause in the
            # camera stream is not evidence that the game itself stood still.
            if self.anchor is None or tick - self.last_tick > FPS // 4:
                self.anchor, self.since = now, tick
            self.last_tick = tick
            distance = changed_fraction(self.anchor, now)
            if distance > 0.002:
                self.anchor, self.since = now, tick
            elif tick - self.since >= FPS:
                return {"name": "stall", "tick": tick, "changed": round(distance, 4)}
        return None


class Filmer:
    """Take pictures while the game runs. `capture` must be safe to call from another thread."""

    def __init__(self, directory: Path, capture, fps: int = FILM_FPS):
        self.folder = directory / "film"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.capture = capture
        self.interval = 1 / fps
        self.watches: dict[str, Watch] = {}
        self.tripped = threading.Event()
        self.trip: dict | None = None
        self.error: str | None = None
        self.count = 0
        # Guards everything below. Pictures are taken outside it.
        self._changed = threading.Condition()
        self._rolling = False
        self._busy = False
        self._closed = False
        # Each action has its own number, so a picture that arrives late can't count for the next.
        self._take = 0
        self._watching = False
        self._start: dict[str, Image.Image] = {}
        self._last: dict[str, Image.Image] = {}
        self._streak: dict[str, int] = {}
        self._rest_until: dict[str, int] = {}
        self._recent: dict[str, list[tuple[int, Image.Image]]] = {}
        self._started = 0.0
        self._tick = 0
        self._step = 0
        self._samples: list[dict] = []
        self._screen: _ScreenWatch | None = None
        self._index = (self.folder / "index.jsonl").open("a", encoding="utf-8")
        self._thread = threading.Thread(target=self._loop, name="film", daemon=True)
        self._thread.start()

    def begin(
        self,
        tick: int,
        step: int,
        before: Image.Image | None,
        watching: bool,
        *,
        stop_on_change: bool = False,
        stop_on_stall: bool = False,
        moving: bool = False,
        continue_screen_watch: bool = False,
    ):
        with self._changed:
            self._take += 1
            self.trip = None
            self.tripped.clear()
            self._streak = {}
            self._remember(before if watching else None, tick)
            self._samples = []
            # --each starts a fresh take per command, but the same act can span takes.
            if not continue_screen_watch:
                self._screen = None
            if self._screen is None and (stop_on_change or stop_on_stall):
                self._screen = _ScreenWatch(before, stop_on_change, stop_on_stall)
            self.advance(tick, step, moving=moving)
            self._rolling = True
            self._changed.notify_all()

    def advance(self, tick: int, step: int, *, moving: bool):
        """Mark a new input segment without interrupting the camera or resetting HUD watches."""
        with self._changed:
            self._tick, self._step = tick, step
            self._started = time.monotonic()
            if self._screen:
                self._screen.motion(moving, tick)

    def samples(self) -> list[dict]:
        """Pictures successfully written since the last begin, in capture order."""
        with self._changed:
            return [row.copy() for row in self._samples]

    def pause(self):
        with self._changed:
            self._rolling = False
            self._changed.notify_all()

    def end(self, after: Image.Image | None = None, tick: int | None = None):
        """Stop filming, wait for the picture in flight, and check the frozen screen too."""
        self.pause()
        with self._changed:
            self._changed.wait_for(lambda: not self._busy, timeout=2.0)
            self._take += 1
            if after is not None and self.trip is None:
                self._compare(after, self._elapsed() if tick is None else tick, final=True)

    def drop(self):
        """Stop filming an action that failed, and discard the picture in flight."""
        with self._changed:
            self._rolling = False
            self._take += 1
            # Nobody was told about a change in this move, so it has to count next time.
            if self.trip:
                for name in (self.trip["name"], *self.trip.get("also", ())):
                    self._rest_until.pop(name, None)
            self._changed.notify_all()

    def _elapsed(self) -> int:
        return self._tick + round((time.monotonic() - self._started) * FPS)

    def forget(self):
        """Start fresh after the boxes were changed."""
        with self._changed:
            self._recent, self._rest_until, self._last = {}, {}, {}

    def _remember(self, before: Image.Image | None, tick: int):
        """Start a move. Without a picture, such as in a menu, nothing is watched."""
        self._watching = before is not None
        if before is None:
            self._recent = {}
        self._start = {
            name: before.crop(watch.box)
            for name, watch in self.watches.items()
            if before is not None and tick >= self._rest_until.get(name, 0)
        }
        for name, picture in self._start.items():
            if not self._recent.get(name):
                self._recent[name] = [(tick, picture)]

    def _compare(
        self, image: Image.Image, tick: int, *, final: bool = False, same_motion: bool = True
    ):
        """Check each box against the start of this move and every steady picture just before now."""
        hits = []
        for name, watch in self.watches.items() if self._watching else ():
            now = image.crop(watch.box)
            last, self._last[name] = self._last.get(name), now
            if tick < self._rest_until.get(name, 0):
                self._recent[name] = []
                continue
            recent = [r for r in self._recent.get(name, []) if r[0] >= tick - WATCH_MEMORY]
            earlier = [r[1] for r in recent]
            if name in self._start:
                earlier.append(self._start[name])
            part = max((changed_fraction(b, now, watch.only) for b in earlier), default=0.0)
            # A flash isn't a state the display was in, so later pictures aren't compared with it.
            if not earlier or (last is not None and changed_fraction(last, now) < watch.threshold):
                recent.append((tick, now))
            self._recent[name] = recent
            self._streak[name] = self._streak.get(name, 0) + 1 if part >= watch.threshold else 0
            if self._streak[name] and (final or self._streak[name] >= WATCH_SAMPLES):
                hits.append((name, round(part, 3)))
        if hits:
            self.trip = {"name": hits[0][0], "tick": tick, "changed": hits[0][1]}
            if len(hits) > 1:
                self.trip["also"] = [name for name, _ in hits[1:]]
            for name, _ in hits:
                self._rest_until[name] = tick + WATCH_REST
                self._recent[name] = []
            self.tripped.set()
        elif self._screen:
            self.trip = self._screen.compare(image, tick, final=final, same_motion=same_motion)
            if self.trip:
                self.tripped.set()

    def _loop(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._rolling or self._closed)
                if self._closed:
                    return
                self._busy = True
                began, take = time.monotonic(), self._take
                tick, step = self._elapsed(), self._step
                moving_since = self._screen.moving_since if self._screen else None
            try:
                image = self.capture()
                with self._changed:
                    if take == self._take and self.trip is None:
                        # A picture begun during a wait still shows HUD and screen
                        # changes, but can't establish a stall in a subsequent move.
                        same_motion = (
                            self._screen is None or moving_since == self._screen.moving_since
                        )
                        self._compare(image, tick, same_motion=same_motion)
                # A controller change need not wait for JPEG encoding. Publish the file
                # and its index together only if this picture still belongs to the take.
                encoded = BytesIO()
                small = image if image.size == FILM_SIZE else image.resize(FILM_SIZE)
                small.save(encoded, format="JPEG", quality=84)
                with self._changed:
                    if take == self._take:
                        (self.folder / f"{self.count:06}.jpg").write_bytes(encoded.getbuffer())
                        row = {"n": self.count, "tick": tick, "step": step}
                        self._index.write(json.dumps(row) + "\n")
                        self._index.flush()
                        self._samples.append(row)
                        self.count += 1
            except Exception as exc:  # noqa: BLE001
                # Losing film must not end a session or this thread. The recording says it happened.
                self.error = str(exc)[:300] or type(exc).__name__
            with self._changed:
                self._busy = False
                self._changed.notify_all()
                self._changed.wait_for(
                    lambda take=take: self._closed or not self._rolling or take != self._take,
                    timeout=max(0.0, self.interval - (time.monotonic() - began)),
                )

    def close(self):
        with self._changed:
            self._rolling = False
            self._closed = True
            self._take += 1  # A capture can outlast the wait below. Its picture is dropped.
            self._changed.notify_all()
        self._thread.join(timeout=3.0)
        self._index.close()


def read_index(directory: Path) -> list[dict]:
    path = directory / "film/index.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        # A killed session can leave a partial last line.
        with contextlib.suppress(ValueError):
            rows.append(json.loads(line))
    return rows


def _length(start: int, end: int) -> str:
    """Seconds between two ticks, rounded so the errors of thousands of pictures cancel out."""
    micro = [round(tick * 1_000_000 / FPS) for tick in (start, end)]
    return f"{(micro[1] - micro[0]) / 1_000_000:.6f}"


def _encode(
    folder: Path, rows: list[dict], start: int, end: int, out: Path, *, live=False, strict_audio=False
):
    """Write pictures as constant-rate video, holding each one until the next was taken."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is needed to make clips")
    inside = [dict(r) for r in rows if start <= r["tick"] < end]
    earlier = [r for r in rows if r["tick"] < start]
    if earlier:
        inside.insert(0, {**earlier[-1], "tick": start})
    if not inside:
        raise ValueError(f"No film between ticks {start} and {end}")
    # A picture in flight at a freeze can carry a tick just past the next step's first one.
    inside[0] = {**inside[0], "tick": start}
    for before, row in pairwise(inside):
        row["tick"] = min(max(row["tick"], before["tick"] + 1), end - 1)
    lines = ["ffconcat version 1.0"]
    for row, following in zip(inside, [*inside[1:], {"tick": end}], strict=True):
        picture = (folder / f"{row['n']:06}.jpg").resolve()
        quoted = str(picture).replace("'", "'\\''")
        until = max(row["tick"] + 1, following["tick"])
        lines += [f"file '{quoted}'", f"duration {_length(row['tick'], until)}"]
    with tempfile.TemporaryDirectory(prefix="couchmix-film-") as tmp:
        listing = Path(tmp) / "list.txt"
        listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _encode_mp4(
            folder.parent, start, end, out, listing=listing, live=live, strict_audio=strict_audio
        )


def _audio_input(directory: Path, start: int, end: int, *, live: bool) -> list[str]:
    """Seek by game time, independently of which video frame straddles the start."""
    wav = directory / "audio.wav"
    seek = ["-ss", _length(0, start)]
    if wav.is_file():
        return [*seek, "-i", str(wav)]
    if live:
        raw = directory / "audio/active.pcm"
        if raw.is_file() and raw.stat().st_size >= end * BYTES_PER_TICK:
            return [
                "-f", "s16le", "-ar", str(RATE), "-ac", str(CHANNELS), *seek, "-i", str(raw),
            ]
    return []


def _encode_mp4(
    directory: Path, start: int, end: int, out: Path, *, listing: Path | None = None,
    live=False, strict_audio=False
):
    # Pad before resampling so even a single picture survives the fps filter.
    filters = f"tpad=stop_mode=clone:stop=-1,fps={FILM_FPS}"
    embedded = []
    if listing is not None:
        source = ["-f", "concat", "-safe", "0", "-i", str(listing)]
    else:
        film = str(directory / "film.mp4")
        # The last fraction of a picture can round down during encoding. Seek
        # one picture early, then skip it after padding to cover that tail.
        interval = FPS // FILM_FPS
        picture = start - start % interval
        if picture:
            picture -= interval
            filters += ",trim=start_frame=1,setpts=PTS-STARTPTS"
        source = ["-ss", _length(0, picture), "-i", film]
        embedded = ["-ss", _length(0, start), "-i", film]
    # Export only the selected streams. Source tags and chapters can reveal session labels.
    video = ["-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1",
             "-vf", filters, "-t", _length(start, end)]
    try:
        recorded = _audio_input(directory, start, end, live=live)
    except OSError:
        if strict_audio:
            raise
        recorded = []
    # If the sidecar was damaged we can still recover the original film's track.
    for sound in (recorded, embedded):
        if sound:
            try:
                _ffmpeg(
                    [*source, *sound, *video, "-map", "1:a:0?", "-c:a", "aac", "-b:a", "128k"],
                    out,
                )
                return
            except RuntimeError as exc:
                if strict_audio:
                    raise
                logging.getLogger(__name__).warning("Audio mux failed for %s. %s", out, exc)
    _ffmpeg([*source, *video, "-an"], out)


def has_audio(path: Path) -> bool:
    """Check the clip itself, including video-only fallbacks and older recordings."""
    if not path.is_file() or not shutil.which("ffprobe"):
        return False
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
            ],
            capture_output=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and probe.stdout.strip() == b"audio"


def _ffmpeg(source: list[str], out: Path):
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(f".{out.stem}.writing.mp4")
    options = "-r 12 -c:v libx264 -preset veryfast -crf 23 -pix_fmt yuv420p -movflags +faststart"
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *source, *options.split(), str(temp)],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode != 0 or not temp.is_file():
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()[-300:]}")
    temp.replace(out)


def finish(directory: Path, ticks: int) -> Path | None:
    """Turn a stopped session's pictures into film.mp4 and remove the pictures."""
    rows = read_index(directory)
    if not rows or ticks <= 0:
        return None
    out = directory / "film.mp4"
    _encode(directory / "film", rows, 0, ticks, out)
    for picture in (directory / "film").glob("*.jpg"):
        picture.unlink()
    return out


def cut(directory: Path, start: int, end: int, out: Path, *, strict_audio=False) -> Path:
    """Export a tick interval. For verification, never switch tracks after a mux failure."""
    if end <= start:
        raise ValueError("A clip needs to end after it starts")
    if (directory / "film.mp4").is_file():
        _encode_mp4(directory, start, end, out, strict_audio=strict_audio)
        return out
    rows = read_index(directory)
    if not rows:
        raise ValueError(f"{directory.name} was not filmed")
    _encode(directory / "film", rows, start, end, out, live=True, strict_audio=strict_audio)
    return out


def strip(
    directory: Path, start: int, end: int, out: Path, *, count: int = 9, title: str = ""
) -> Path:
    """Lay evenly spaced film pictures between two ticks out on one PNG, readable by an agent."""
    if end <= start:
        raise ValueError("A strip needs to end after it starts")
    count = max(2, min(24, count))
    times = [start + round((end - start) * i / (count - 1)) for i in range(count)]
    film = directory / "film.mp4"
    items = []
    with tempfile.TemporaryDirectory(prefix="couchmix-strip-") as tmp:
        if film.is_file():
            for i, tick in enumerate(times):
                picture = Path(tmp) / f"{i:02}.png"
                # The last picture of the film starts one interval before its end.
                at = max(0.0, tick / FPS - (1 / FILM_FPS if tick == end else 0))
                command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{at:.4f}"]
                command += ["-i", str(film), "-frames:v", "1", str(picture)]
                subprocess.run(command, check=False, capture_output=True)
                if picture.is_file():
                    items.append((tick, picture))
        else:
            near_by = FPS
            rows = [r for r in read_index(directory) if start - near_by <= r["tick"] <= end]
            for tick in times:
                near = min(rows, key=lambda r: abs(r["tick"] - tick), default=None)
                if near:
                    items.append((max(start, near["tick"]), directory / "film" / f"{near['n']:06}.jpg"))
        if not items:
            raise ValueError(f"No film between ticks {start} and {end} of {directory.name}")
        return make_contact_sheet(
            [(f"+{(tick - start) / FPS:.2f}s", path) for tick, path in items],
            out,
            title=title or f"{directory.name} {start / FPS:.1f}–{end / FPS:.1f}s",
            columns=3,
            tile_width=560,
        )
