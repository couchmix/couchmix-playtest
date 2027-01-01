"""Bounded read-only text access to standalone Godot packs and tokenized scripts."""

from __future__ import annotations

import io
import os
import selectors
import struct
import subprocess
import tempfile
import time
from pathlib import PurePosixPath

MAX_PACK = 2 << 30
MAX_FILE = 4 << 20
MAX_SCRIPT = 8 << 20
MAX_ENTRIES = 20_000
MAX_EXTRACTED = 64 << 20
MAX_DECODERS = 1024
DECODE_SECONDS = 5


def safe_path(name: str) -> bool:
    return (
        0 < len(name) <= 4096
        and not any(c in name for c in ("\\", ":"))
        and name.isprintable()
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated data")
    return data


def _u32(stream):
    return struct.unpack("<I", _read(stream, 4))[0]


def entries(pack, wanted, gaps):
    """Yield one selected entry at a time. All paths are display names only."""
    try:
        start = pack.tell()
        end = pack.seek(0, io.SEEK_END)
        if end - start > MAX_PACK:
            gaps.add("oversized_pck")
            return
        pack.seek(start)
        magic, version, flags, base = struct.unpack("<4sI12xIQ", _read(pack, 32))
        if magic != b"GDPC" or version not in (2, 3, 4):
            gaps.add("unsupported_pck")
            return
        if flags & 1:
            gaps.add("encrypted_pck")
            return
        if flags & ~2:  # Sparse bundles refer to files outside the pack.
            gaps.add("unsupported_pck")
            return
        if version >= 3 or flags & 2:
            base += start
        directory = start + (struct.unpack("<Q", _read(pack, 8))[0] if version >= 3 else 96)
        if not start <= base <= end or not start < directory <= end - 4:
            raise ValueError("Invalid offsets")
        pack.seek(directory)
        count = _u32(pack)
        if count > MAX_ENTRIES:
            gaps.add("too_many_pck_entries")
            return
        gaps.add("image_embedded_text")
        seen = set()
        extracted = decoders = 0
        for _ in range(count):
            length = _u32(pack)
            if length > 4096:
                raise ValueError("Invalid path length")
            raw = _read(pack, length)
            offset, size, flags = struct.unpack("<QQ16xI", _read(pack, 36))
            try:
                name = raw.rstrip(b"\0").decode().removeprefix("res://")
            except UnicodeDecodeError:
                gaps.add("unsafe_pck_path")
                continue
            if not safe_path(name) or name in seen:
                gaps.add("unsafe_pck_path")
                continue
            seen.add(name)
            if flags & 1:
                gaps.add("encrypted_pck")
                continue
            if flags:
                if flags != 2:  # Removed files have no data.
                    gaps.add("unsupported_pck_entry")
                continue
            suffix = PurePosixPath(name).suffix.lower()
            if suffix in (".scn", ".res"):
                gaps.add("binary_scenes_unscanned")
            if suffix == ".translation":
                gaps.add("binary_translations_unscanned")
            if not wanted(name):
                continue
            if size > MAX_FILE:
                gaps.add("oversized_pck_entry")
                continue
            if base + offset + size > end:
                gaps.add("invalid_pck_entry")
                continue
            # Distinct names can alias the same range. Charge both the stored
            # bytes and potential output, including repeated decoder launches.
            extracted += size
            if extracted > MAX_EXTRACTED:
                gaps.add("pck_extraction_limit")
                return
            resume = pack.tell()
            pack.seek(base + offset)
            data = _read(pack, size)
            if suffix == ".gdc" and len(data) >= 12 and data[:4] == b"GDSC":
                version, decoded = struct.unpack_from("<II", data, 4)
                if version == 101 and 0 < decoded <= MAX_SCRIPT:
                    decoders += 1
                    extracted += decoded
                    if extracted > MAX_EXTRACTED or decoders > MAX_DECODERS:
                        gaps.add("pck_extraction_limit")
                        return
            yield name, data
            pack.seek(resume)
    except (OSError, ValueError):
        gaps.add("invalid_pck")


def _decompress(payload, size):
    if size > MAX_SCRIPT:
        raise ValueError("oversized_gdc")
    # Even when the header lies, read at most one byte beyond the declared length.
    with tempfile.TemporaryFile() as src:
        src.write(payload)
        src.seek(0)
        try:
            proc = subprocess.Popen(
                ["zstd", "-qdc", "-M8MB"],
                stdin=src,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise ValueError("zstd_unavailable") from exc
        deadline = time.monotonic() + DECODE_SECONDS
        data = bytearray()
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                while len(data) <= size:
                    left = deadline - time.monotonic()
                    if left <= 0 or not ready.select(left):
                        raise ValueError("invalid_gdc")
                    chunk = os.read(proc.stdout.fileno(), min(65536, size + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
            if len(data) != size or proc.wait(timeout=deadline - time.monotonic()):
                raise ValueError("invalid_gdc")
            return data
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def _string(stream):
    size = _u32(stream)
    return _read(stream, (size + 3) & ~3)[:size].decode()


def _constants(stream, count):
    """Skip non-text GDScript literal types without interpreting any code."""
    strings = {}
    for index in range(count):
        tag = _u32(stream)
        kind = tag & 0xFF
        if kind == 4:  # Variant::STRING
            strings[index] = _string(stream)
        elif kind == 1:
            _read(stream, 4)
        elif kind in (2, 3):
            _read(stream, 8 if tag & (1 << 16) else 4)
        elif kind == 21:  # StringName
            _string(stream)
        elif kind == 22:  # NodePath
            names, subnames, flags = struct.unpack("<III", _read(stream, 12))
            if not names & (1 << 31):
                raise ValueError("unsupported_gdc_variant")
            for _ in range((names & 0x7FFFFFFF) + subnames + bool(flags & 2)):
                _string(stream)
        elif kind != 0:
            raise ValueError("unsupported_gdc_variant")
    return strings


def strings(data: bytes, gaps: set[str]) -> list[tuple[int, str]]:
    """Return (first source line, literal) from a GDSC v101 constant table."""
    try:
        if len(data) > MAX_FILE:
            raise ValueError("oversized_gdc")
        if len(data) < 12 or data[:4] != b"GDSC":
            raise ValueError("invalid_gdc")
        version, size = struct.unpack_from("<II", data, 4)
        if version != 101:
            gaps.add("unsupported_gdc_version")
            return []
        payload = _decompress(data[12:], size) if size else data[12:]
        stream = io.BytesIO(payload)
        ids, count, lines, tokens = struct.unpack("<4I", _read(stream, 16))
        for _ in range(ids):
            _read(stream, _u32(stream) * 4)  # UTF-32 identifiers
        values = _constants(stream, count)
        _read(stream, lines * 16)  # line and column maps
        positions = {}
        for _ in range(tokens):
            token = _read(stream, 1)[0]
            index = int.from_bytes(_read(stream, 3), "little") if token & 0x80 else 0
            line = _u32(stream)
            if token & 0x7F == 3 and index in values:  # LITERAL
                positions.setdefault(index, line)
        if len(positions) != len(values):
            gaps.add("unmapped_gdc_lines")
        return [(positions.get(i, 0), value) for i, value in values.items()]
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        gaps.add(
            str(exc)
            if str(exc) in ("oversized_gdc", "unsupported_gdc_variant", "zstd_unavailable")
            else "invalid_gdc"
        )
    return []
