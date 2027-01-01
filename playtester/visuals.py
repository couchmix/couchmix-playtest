"""Visual utilities for agentic playtesting: dHash novelty, motion strips, contact sheets, crops."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Two 128-bit perceptual hashes within this Hamming distance represent the same screen
# even with minor ambient animation (pulsing prompts, particles, idle breathing).
SAME_SCREEN_HAMMING = 14


def dhash(image: Image.Image) -> str:
    """Compute a 128-bit perceptual hash (64-bit luminance layout + 64-bit H/V gradients)."""
    gray = image.convert("L")
    # 64-bit average-luminance spatial map (distinguishes bright/dark regions & bars).
    a_px = gray.resize((8, 8), Image.Resampling.BILINEAR).tobytes()
    mean = sum(a_px) / len(a_px)
    bits = 0
    for val in a_px:
        bits = (bits << 1) | int(val > mean)
    # 32-bit horizontal gradient (8x4) + 32-bit vertical gradient (8x4).
    h_px = gray.resize((9, 4), Image.Resampling.BILINEAR).tobytes()
    for row in range(4):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | int(h_px[base + col] > h_px[base + col + 1])
    v_px = gray.resize((8, 5), Image.Resampling.BILINEAR).tobytes()
    for row in range(4):
        base = row * 8
        for col in range(8):
            bits = (bits << 1) | int(v_px[base + col] > v_px[base + col + 8])
    return f"{bits:032x}"


def dhash_file(path: Path) -> str:
    with Image.open(path) as img:
        return dhash(img)


def hamming(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def find_closest(target: str, seen: list[tuple[int, str]]) -> tuple[int | None, int | None]:
    """Return (frame_id, min_hamming) against previously observed (frame_id, dhash) pairs."""
    best_id: int | None = None
    best_dist: int | None = None
    value = int(target, 16)
    for fid, h in seen:
        dist = (value ^ int(h, 16)).bit_count()
        if dist == 0:
            return fid, 0
        if best_dist is None or dist < best_dist:
            best_id, best_dist = fid, dist
    return best_id, best_dist


class ScreenClusters:
    """Keep the first representative of each screen as new frames arrive."""

    def __init__(self, threshold: int = SAME_SCREEN_HAMMING):
        self.threshold = threshold
        self._reps: list[int] = []

    def add(self, h: str) -> bool:
        value = int(h, 16)
        for rep in self._reps:
            if (value ^ rep).bit_count() <= self.threshold:
                return False
        self._reps.append(value)
        return True

    def __len__(self) -> int:
        return len(self._reps)


def cluster_dhashes(hashes: list[str], threshold: int = SAME_SCREEN_HAMMING) -> list[str]:
    """Return representative dHashes of distinct visual screens."""
    clusters = ScreenClusters(threshold)
    return [h for h in hashes if h and clusters.add(h)]


def _font(size: int = 14):
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                pass
    return ImageFont.load_default()


def make_strip(
    frames: list[tuple[str, Image.Image]],
    out_path: Path,
    *,
    title: str = "",
    columns: int = 3,
    tile_width: int = 384,
) -> Path:
    """Render an annotated multi-frame motion strip PNG from in-memory PIL images."""
    if not frames:
        raise ValueError("Cannot build a motion strip from zero frames")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cols = max(1, min(columns, len(frames)))
    rows = math.ceil(len(frames) / cols)
    sample_w, sample_h = frames[0][1].size
    tile_h = max(1, round(tile_width * sample_h / max(1, sample_w)))
    pad = 10
    label_h = 22
    header_h = 34 if title else 0
    canvas_w = pad + cols * (tile_width + pad)
    canvas_h = header_h + pad + rows * (tile_h + label_h + pad)
    sheet = Image.new("RGB", (canvas_w, canvas_h), (16, 28, 34))
    draw = ImageDraw.Draw(sheet)
    font = _font(13)
    if title:
        draw.text((pad, 9), title[:120], fill=(224, 240, 236), font=_font(15))
    for idx, (label, img) in enumerate(frames):
        r, c = divmod(idx, cols)
        x = pad + c * (tile_width + pad)
        y = header_h + pad + r * (tile_h + label_h + pad)
        resized = img.convert("RGB").resize((tile_width, tile_h), Image.Resampling.LANCZOS)
        sheet.paste(resized, (x, y))
        draw.rectangle([x, y + tile_h, x + tile_width, y + tile_h + label_h], fill=(26, 44, 52))
        draw.text((x + 6, y + tile_h + 4), label[:52], fill=(212, 234, 228), font=font)
    sheet.save(out_path, format="PNG")
    return out_path


def make_contact_sheet(
    items: list[tuple[str, Path]],
    out_path: Path,
    *,
    title: str = "",
    columns: int = 3,
    tile_width: int = 400,
) -> Path:
    """Build a numbered contact sheet PNG from saved screenshot paths."""
    loaded: list[tuple[str, Image.Image]] = []
    try:
        for label, path in items:
            with Image.open(path) as img:
                loaded.append((label, img.convert("RGB").copy()))
        return make_strip(loaded, out_path, title=title, columns=columns, tile_width=tile_width)
    finally:
        for _, img in loaded:
            img.close()


def crop_image(
    source: Path,
    box: tuple[int, int, int, int],
    out_path: Path,
    *,
    scale: int = 2,
) -> Path:
    """Crop a region (left, top, right, bottom) and optionally upscale for inspection."""
    left, top, right, bottom = box
    with Image.open(source) as img:
        w, h = img.size
        if not (0 <= left < right <= w and 0 <= top < bottom <= h):
            raise ValueError(f"Crop box must be inside the {w}x{h} source image. Check the frame size")
        cropped = img.convert("RGB").crop((left, top, right, bottom))
        if scale > 1:
            cropped = cropped.resize(
                (cropped.width * scale, cropped.height * scale),
                Image.Resampling.NEAREST if scale <= 2 else Image.Resampling.LANCZOS,
            )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cropped.save(out_path, format="PNG")
    return out_path
