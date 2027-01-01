"""Synthetic, engine-independent fixtures for packed dialogue and extraction gaps."""

import io
import shutil
import struct
import subprocess
import tarfile

import pytest

from playtester import pck, state, story
from playtester.campaign import init_campaign


def _word(value):
    return struct.pack("<I", value)


def _field(data):
    return _word(len(data)) + data + b"\0" * (-len(data) % 4)


def _pack(files, version=4, flags=2, start=0):
    index = bytearray(_word(len(files)))
    body = bytearray()
    for path, data, attributes in files:
        name = path.encode()
        index += _field(name + b"\0" * (-len(name) % 4))  # Pack names include padding in size.
        index += struct.pack("<QQ16xI", len(body), len(data), attributes)
        body += data
    base = 96 + len(index) if version == 2 else 112
    if version == 2 and not flags & 2:
        base += start
    head = struct.pack("<4s5IQ", b"GDPC", version, 4, 6, 0, flags, base)
    if version == 2:
        return head.ljust(96, b"\0") + index + body
    return (head + struct.pack("<Q", base + len(body))).ljust(base, b"\0") + body + index


def _script():
    values = _word(0) + _word(1) + _word(1) + _word(2 | 65536) + bytes(8) + _word(3) + bytes(4)
    values += _word(21) + _field(b"Internal identifier")
    values += _word(22) + struct.pack("<III", 0x80000001, 0, 0) + _field(b"Root")
    values += _word(4) + _field(b"The river runs north.") + _word(4) + _field("Café".encode())
    ids = _word(3) + bytes(12)
    tokens = struct.pack("<4I", (6 << 8) | 0x83, 12, (7 << 8) | 0x83, 17)
    return struct.pack("<4I", 1, 8, 1, 2) + ids + values + bytes(16) + tokens


@pytest.mark.parametrize(("version", "flags"), [(2, 0), (2, 2), (3, 0), (4, 2)])
def test_real_offsets_and_constant_source_lines(version, flags):
    data = b"GDSC" + _word(101) + _word(0) + _script()
    prefix = b"prefix"
    stream = io.BytesIO(prefix + _pack([("res://room.gdc", data, 0)], version, flags, len(prefix)))
    stream.seek(len(prefix))
    gaps = set()
    assert list(pck.entries(stream, lambda _: True, gaps)) == [("room.gdc", data)]
    assert pck.strings(data, gaps) == [(12, "The river runs north."), (17, "Café")]
    assert gaps == {"image_embedded_text"}


def test_large_pack_in_directory_and_compressed_cart_then_source_wins(tmp_path, monkeypatch):
    game = tmp_path / "game"
    game.mkdir()
    pack = game / "story.pck"
    pack.write_bytes(
        _pack(
            [
                ("art.bin", bytes(pck.MAX_FILE + 1), 0),
                ("lines.json", b'{"prompt": "What is this?"}', 0),
                ("talk.txt", b"Watch your step!", 0),
                ("game.gdc", b"GDSC" + _word(101) + _word(0) + _script(), 0),
            ]
        )
    )
    (game / "NOTICES.txt").write_text("Terms of use")
    cart = tmp_path / "archive.tar.gz"

    def both():
        with tarfile.open(cart, "w:gz") as archive:
            archive.add(game, arcname="cart")
        for source in (game, cart):
            yield [r["text"] for r in story.scan(source)["rows"]]

    for found in both():
        assert found == ["What is this?", "Watch your step!", "The river runs north.", "Café"]
    (game / "story.gd").write_text('say("What is this?")')
    monkeypatch.setattr(pck, "entries", lambda *_: pytest.fail("opened a redundant pack"))
    for found in both():
        assert found == ["What is this?"]


def test_packaged_game_under_ignored_build_directory(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("out/\n")
    game = tmp_path / "out"
    game.mkdir()
    (game / "cart.pck").write_bytes(_pack([("line.txt", b"The river runs north.", 0)]))
    (game / "ignored.json").write_text('{"other":"A different sentence."}')
    assert [r["text"] for r in story.scan(game)["rows"]] == ["The river runs north."]


def test_gaps_are_persisted_and_shown_without_forcing_any_read(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    (game / "couchmix.json").write_text('{"games":{"sample":{"exec":["launch.sh"]}}}')
    (game / "launch.sh").touch()
    (game / "private.pck").write_bytes(_pack([], flags=1))
    (game / "content.pck").write_bytes(
        _pack(
            [
                ("hidden.json", b'"Locked content"', 1),
                ("scene.scn", b"", 0),
                ("future.gdc", b"GDSC" + _word(102) + bytes(4), 0),
                ("large.txt", bytes(pck.MAX_FILE + 1), 0),
            ]
        )
    )
    camp = tmp_path / "camp"
    init_campaign(game, camp)
    metadata = state.load(camp, "campaign", {})
    state.save(camp, "campaign", {**metadata, "phase": "critique"})
    report = story.extract(camp)
    gaps = story.status(camp)["gaps"]
    assert (
        gaps
        == report["gaps"]
        == sorted(
            {
                "encrypted_pck",
                "unsupported_gdc_version",
                "oversized_pck_entry",
                "image_embedded_text",
                "binary_scenes_unscanned",
            }
        )
    )
    assert all(gap in (camp / "script.md").read_text() for gap in gaps)
    assert report["lines"] == report["labels"] == 0
    assert story.missing(camp) == []


def test_unsafe_paths_and_corrupt_ranges_do_not_leak_into_the_script(tmp_path):
    bad = ["../a.txt", "res://../b.txt", "/a.txt", "C:/a.txt", "a\\b.txt", "a\x00b.txt"]
    files = [(path, b"Untrusted text", 0) for path in bad] + [("line.txt", b"Safe text", 0)]
    data = bytearray(_pack(files))
    pack = tmp_path / "sample.pck"
    pack.write_bytes(data)
    result = story.scan(pack)
    assert "unsafe_pck_path" in result["gaps"]
    assert [r["text"] for r in result["rows"]] == ["Safe text"]
    struct.pack_into("<Q", data, len(data) - 36, (1 << 64) - 1)
    pack.write_bytes(data)
    assert "invalid_pck_entry" in story.scan(pack)["gaps"]
    assert not story.scan(pack)["rows"]
    pack.write_bytes(data[:-1])
    assert "invalid_pck" in story.scan(pack)["gaps"]
    pack.write_bytes(_pack([])[:-4] + _word(pck.MAX_ENTRIES + 1))
    assert "too_many_pck_entries" in story.scan(pack)["gaps"]
    with pack.open("wb") as src:
        src.truncate(pck.MAX_PACK + 1)
    assert story.scan(pack)["gaps"] == ["oversized_pck"]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd unavailable")
def test_compressed_constants_check_both_advertised_and_actual_size():
    body = _script()
    compressed = subprocess.check_output(["zstd", "-qc"], input=body)
    head = b"GDSC" + _word(101)
    gaps = set()
    assert pck.strings(head + _word(len(body)) + compressed, gaps)[0][0] == 12
    assert not gaps
    for length in (1, len(body) + 1, pck.MAX_SCRIPT + 1):
        assert not pck.strings(head + _word(length) + compressed, gaps)
    oversized = subprocess.check_output(["zstd", "-qc"], input=bytes(pck.MAX_SCRIPT + 1))
    assert not pck.strings(head + _word(64) + oversized, gaps)
    assert gaps == {"invalid_gdc", "oversized_gdc"}


def test_missing_decoder_and_corrupt_scripts_are_reported(monkeypatch):
    monkeypatch.setenv("PATH", "")
    head = b"GDSC" + _word(101)
    gaps = set()
    assert not pck.strings(head + _word(17) + b"data", gaps)
    assert not pck.strings(head + _word(0) + _script()[:-1], gaps)
    assert not pck.strings(b"not a script", gaps)
    assert gaps == {"invalid_gdc", "zstd_unavailable"}


def test_scan_stays_in_the_game_and_decodes_escaped_text(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    outside = tmp_path / "private.pck"
    outside.write_bytes(_pack([("hidden.txt", b"Not in the game", 0)]))
    (game / "linked.pck").symlink_to(outside)
    preset = tmp_path / "preset"
    preset.write_text('exclude_filter="*.pck"')
    (game / "export_presets.cfg").symlink_to(preset)
    text = rb'{"x":"Watch the moon \uD83C\uDF19.", "y":"Collect another \u{110000}."}'
    (game / "story.pck").write_bytes(_pack([("hud.json", text, 0)]))
    assert [r["text"] for r in story.scan(game)["rows"]] == [
        "Watch the moon 🌙.",
        "Collect another �.",
    ]


@pytest.mark.parametrize("archive", [False, True])
def test_sidecars_preserve_visible_build_pack_until_godot_source_exists(tmp_path, archive):
    game = tmp_path / "game"
    (game / "build").mkdir(parents=True)
    (game / "build/game.pck").write_bytes(_pack([("talk.txt", b"Find the key.", 0)]))
    (game / ".hidden").mkdir()
    (game / ".hidden/old.pck").write_bytes(_pack([("talk.txt", b"Old instructions", 0)]))
    (game / "override.cfg").write_text("size=100")
    (game / "version.json").write_text('{"version": 1}')

    def texts():
        source = game
        if archive:
            source = tmp_path / "game.tar.gz"
            with tarfile.open(source, "w:gz") as tar:
                tar.add(game, arcname="cart")
        return [row["text"] for row in story.scan(source)["rows"]]

    assert texts() == ["Find the key."]
    (game / "project.godot").write_text("config_version=5")
    assert texts() == []


def test_unshipped_or_external_source_cannot_hide_ignored_build_pack(tmp_path):
    game = tmp_path / "game"
    subprocess.run(["git", "init", "-q", str(game)], check=True)
    (game / ".gitignore").write_text("build/\n")
    (game / "build").mkdir()
    (game / "build/game.pck").write_bytes(_pack([("talk.txt", b"Keep going.", 0)]))
    (game / "version.json").write_text("{}")
    (game / "export_presets.cfg").write_text('exclude_filter="unused.gd"')
    (game / "unused.gd").write_text('say("Unused dialogue.")')
    outside = tmp_path / "outside.gd"
    outside.write_text('say("Private text.")')
    (game / "linked.gd").symlink_to(outside)
    assert [r["text"] for r in story.scan(game)["rows"]] == ["Keep going."]


def test_packed_scripts_and_dialogue_skip_addons_and_license_text(tmp_path):
    data = b"GDSC" + _word(101) + _word(0) + _script()
    pack = tmp_path / "game.pck"
    pack.write_bytes(
        _pack(
            [
                ("addons/extra.gdc", data, 0),
                ("fonts/OFL.txt", b"Font license", 0),
                ("LICENSE.txt", b"Software license", 0),
                ("scripts/main.gdc", data, 0),
                ("dialogue.txt", b"Keep going.", 0),
                ("lines.fr.translation", b"", 0),
            ]
        )
    )
    result = story.scan(pack)
    assert [r["text"] for r in result["rows"]] == ["The river runs north.", "Café", "Keep going."]
    assert "binary_translations_unscanned" in result["gaps"]


def test_invalid_utf8_in_path_does_not_hide_later_dialogue():
    pack = _pack([("bad.txt", b"Skip this.", 0), ("next.txt", b"Read this.", 0)])
    stream = io.BytesIO(pack.replace(b"bad.txt", b"\xffad.txt"))
    gaps = set()
    assert list(pck.entries(stream, lambda _: True, gaps)) == [("next.txt", b"Read this.")]
    assert "unsafe_pck_path" in gaps and "invalid_pck" not in gaps


@pytest.mark.parametrize("kind", ["text", "expanded", "decoders"])
def test_repeated_byte_ranges_have_a_cumulative_budget(kind, monkeypatch):
    script = b"GDSC" + _word(101) + _word(4096) + b"compressed"
    payload = script if kind != "text" else b"Plain dialogue"
    ext = "gdc" if kind != "text" else "txt"
    data = bytearray(_pack([(f"a.{ext}", payload, 0), (f"b.{ext}", payload, 0)]))
    struct.pack_into("<Q", data, len(data) - 36, 0)  # Both entries point at the same bytes.
    if kind == "decoders":
        monkeypatch.setattr(pck, "MAX_DECODERS", 1)
    else:
        monkeypatch.setattr(
            pck, "MAX_EXTRACTED", len(payload) + (4096 if kind == "expanded" else 0)
        )
    gaps = set()
    assert list(pck.entries(io.BytesIO(data), lambda _: True, gaps)) == [(f"a.{ext}", payload)]
    assert "pck_extraction_limit" in gaps


def test_stalled_decoder_is_reaped(tmp_path, monkeypatch):
    shim = tmp_path / "zstd"
    shim.write_text("#!/bin/sh\nexec /bin/sleep 15\n")
    shim.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(pck, "DECODE_SECONDS", 0.1)
    spawned = []
    launch = subprocess.Popen

    def track(*args, **kwargs):
        spawned.append(launch(*args, **kwargs))
        return spawned[-1]

    monkeypatch.setattr(pck.subprocess, "Popen", track)
    gaps = set()
    assert not pck.strings(b"GDSC" + _word(101) + _word(32) + b"data", gaps)
    assert gaps == {"invalid_gdc"} and spawned[0].returncode < 0
