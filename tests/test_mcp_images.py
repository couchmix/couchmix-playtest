"""Visual tool replies can drive the next move without a separate file read."""

import base64
import io
import json

import pytest
from PIL import Image

from playtester import mcp_server


def call(name, **arguments):
    response = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    result = response["result"]
    assert not result["isError"], result
    text, *images = result["content"]
    assert text["type"] == "text"
    return json.loads(text["text"]), images


def decoded_size(images):
    (block,) = images
    assert block["type"] == "image" and block["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(block["data"], validate=True))) as preview:
        preview.load()
        assert preview.format == "JPEG"
        return preview.size


@pytest.mark.parametrize("name", ["live_start", "live_act", "campaign_command"])
def test_inline_screen_preserves_evidence_and_command_details(tmp_path, monkeypatch, name):
    screen = tmp_path / "042.jpg"
    Image.new("RGB", (960, 540), "#477faa").save(screen, quality=92)
    original = screen.read_bytes()
    payload = {"ok": True, "screen": str(screen), "frame_id": 42}
    if name == "campaign_command":
        payload["resume"] = {"action": "attach", "session": "cold"}
    monkeypatch.setattr(mcp_server, "dispatch_tool", lambda *_: payload)
    result, images = call(name)
    assert result == payload
    assert decoded_size(images) == (640, 360)
    assert screen.read_bytes() == original


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("live_act", "sheet"),
        ("live_act", "strip"),
        ("live_probe", "sheet"),
        ("live_sheet", "sheet"),
        ("live_strip", "strip"),
        ("live_crop", "crop"),
    ],
)
def test_diagnostics_prefer_the_requested_view_at_full_detail(tmp_path, monkeypatch, name, key):
    path = tmp_path / "inspection.png"
    Image.new("RGB", (1240, 500), "#839f20").save(path)
    payload = {"ok": True, key: str(path), "screen": "unused.jpg"}
    monkeypatch.setattr(mcp_server, "dispatch_tool", lambda *_: payload)
    result, images = call(name)
    assert result == payload
    assert decoded_size(images) == (1240, 500)


def test_large_sheet_is_bounded_and_status_remains_text_only(tmp_path, monkeypatch):
    path = tmp_path / "sheet.png"
    Image.new("RGB", (500, 4000)).save(path)
    payload = {"ok": True, "sheet": str(path), "screen": str(path)}
    monkeypatch.setattr(mcp_server, "dispatch_tool", lambda *_: payload)
    assert decoded_size(call("live_sheet")[1]) == (256, 2048)
    assert call("live_status") == (payload, [])


def test_interrupts_are_opt_in_and_bad_preview_never_retries_input(tmp_path, monkeypatch):
    path = tmp_path / "gone.jpg"
    payload = {"ok": True, "screen": str(path), "dropped_commands": ["b:3"]}
    moves = []

    def act(session, commands, **options):
        moves.append((options["stop_on_change"], options["stop_on_stall"]))
        return payload

    monkeypatch.setattr(mcp_server, "act_session", act)
    args = {"session": "cold", "commands": ["a:20", "b:3"]}
    assert call("live_act", **args) == (payload, [])
    path.write_text("corrupt")
    assert call("live_act", **args, stop_on_stall=True) == (payload, [])
    assert call("live_act", **args, stop_on_change=True) == (payload, [])
    assert moves == [(False, False), (False, True), (True, False)]
    schema = next(t["inputSchema"] for t in mcp_server.TOOLS if t["name"] == "live_act")
    for flag in ("stop_on_change", "stop_on_stall"):
        assert schema["properties"][flag]["default"] is False
