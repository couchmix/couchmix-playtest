"""Typed calls use the same campaign ledgers, proof rules and save selection as the CLI."""

import json
import wave

import pytest
from PIL import Image

from playtester import briefing, live, mcp_server, mcp_typed, scope, state
from playtester.campaign import init_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    directory = tmp_path / "camp"
    init_campaign(game.repo, directory)
    trial_factory("camp/sessions/one", source="live", with_review=False)
    return directory


def call(camp, tool, **kwargs):
    return mcp_server.dispatch_tool(f"campaign_{tool}", {"campaign": str(camp), **kwargs})


def preview(camp, tool, **kwargs):
    reply = mcp_server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": f"campaign_{tool}", "arguments": {"campaign": str(camp), **kwargs}},
        }
    )["result"]
    assert not reply["isError"], reply
    text, image = reply["content"]
    assert image["type"] == "image" and image["mimeType"] == "image/jpeg"
    return json.loads(text["text"])


def test_next_includes_gate_and_preserves_the_briefing(camp):
    scope.add(camp, "main", [f"Room {number}" for number in range(25)])
    brief = call(camp, "next")
    gate = brief.pop("gate")
    assert gate == briefing.gate(camp)
    assert len(gate["by_part"]["play"]) > len(brief["missing"]["play"])
    assert brief == briefing.next_step(camp)


@pytest.mark.parametrize("version", [1, 2])
def test_listing_preserves_legacy_ledger_and_completion(camp, version):
    record = state.load(camp, "campaign", {})
    record.pop("require_blind_impression")
    with state.locked(camp):
        state.save(camp, "campaign", {**record, "format": version, "phase": "done"})

    def contents():
        return {path: path.read_bytes() for path in camp.rglob("*") if path.is_file()}

    before = contents()
    for command in ("goal", "attempt"):
        result = call(camp, command, action="list")
        assert result == mcp_server.dispatch_tool(
            "campaign_command", {"args": [command, str(camp), "list"]}
        )
    if version == 1:
        with pytest.raises(ValueError, match="old format"):
            call(camp, "next")
    else:
        assert call(camp, "next")["gate"] == briefing.gate(camp)
    assert contents() == before


def test_resume_passes_runtime_settings_and_shows_the_screen(camp, monkeypatch):
    snapshot = camp / "sessions/one/save-snapshot/save"
    snapshot.mkdir(parents=True)
    (snapshot / "progress").write_text("Stage 2")

    def start(target, directory, **options):
        assert options["save_from"] == camp / "sessions/one"
        assert options["players"] == 1 and options["resolution"] == "1080p"
        assert options["no_audio"] and options["no_virtual_clock"]
        screen = directory / "opening.jpg"
        Image.new("RGB", (32, 24)).save(screen)
        return {"ok": True, "screen": str(screen)}

    monkeypatch.setattr(live, "start_session", start)
    with pytest.raises(ValueError, match="fresh"):
        call(camp, "resume", fresh=True, save_from="one")
    result = preview(
        camp,
        "resume",
        save_from="one",
        players=1,
        resolution="1080p",
        no_audio=True,
        no_virtual_clock=True,
    )
    assert result["resume"]["action"] == "save"
    assert result["screen"] == str(camp / "sessions/session-01/opening.jpg")


def test_impression_requires_real_progress_and_keeps_the_prediction(camp):
    trace = state.read_trace(camp, "one")
    path = camp / "sessions/one/trace.json"
    write_json(path, {**trace, "state": "running", "frames": trace["frames"][:1]})
    prediction = call(
        camp, "impression", action="expect", at="one:0", subject="Arrow", expect="Opens a map"
    )["impression"]
    observe = {
        "action": "observe",
        "impression_id": prediction["id"],
        "saw": "A timer started",
        "clarity": "surprising",
    }
    with pytest.raises(ValueError, match="strictly after"):
        call(camp, "impression", at="one:0", **observe)
    write_json(path, trace)
    row = call(camp, "impression", at="one:3", note="No map", **observe)["impression"]
    assert row["status"] == "resolved" and row["note"] == "No map"
    assert call(camp, "impression", action="list")["impressions"] == [row]


def test_goal_close_and_reopen_share_the_cli_ledger(camp):
    close = {"action": "close", "goal_id": "G01", "status": "reached"}
    with pytest.raises(ValueError, match="boot"):
        call(camp, "goal", at="one:0", **close)
    row = call(camp, "goal", at="one:3", **close)["goal"]
    assert row["status"] == "reached" and row["evidence"] == ["one:3"]
    assert call(camp, "goal", action="list")["goals"][0] == row
    reopened = call(camp, "goal", action="reopen", goal_id=row["id"])["goal"]
    assert reopened["status"] == "open" and "evidence" not in reopened


def test_attempt_records_evidence_variants_and_removal_reason(camp):
    fields = {
        "action": "add",
        "challenge": "Bridge",
        "outcome": "loss",
        "session": "one",
        "from": 0,
        "to": 7,
        "approach": "Run straight",
        "hits": 2,
        "variant": {"Character": "Scout"},
    }
    with pytest.raises(ValueError, match="cause"):
        call(camp, "attempt", **fields)
    row = call(camp, "attempt", cause="Fell off", **fields)["attempt"]
    assert row["start"] == 0 and row["end"] == 7
    assert row["variant"] == {"character": "Scout"} and row["hits"] == 2
    listed = call(camp, "attempt", action="list")
    assert listed["attempts"] == [row] and listed["assessment"][0]["losses"] == 1
    result = call(camp, "attempt", action="remove", attempt_id=row["id"], reason="Wrong span")
    assert result["removed"] == row["id"] and not state.load(camp, "attempts", [])
    assert "Wrong span" in state.load(camp, "notebook", {})["notes"][-1]["text"]


def test_look_preserves_relative_citations_and_previews_the_first_image(camp):
    pictures = ["sessions/one/screens/003.jpg", "sessions/one/screens/005.jpg"]
    args = {"surface": "world", "at": ["one:3", "one:5"], "note": "Lighting changes after the exit"}
    result = preview(camp, "look", image=pictures, **args)
    assert result["image"] == str(camp / pictures[0])
    assert result["look"]["images"] == pictures
    assert result["look"]["at"] == args["at"]
    assert "image" not in state.load(camp, "looks", [])[0]
    with pytest.raises(ValueError, match="picture"):
        call(camp, "look", image="../outside.jpg", **args)


def test_look_accepts_an_explicit_listening_gap_only_for_audio(camp):
    trace = state.read_trace(camp, "one")
    trace["runtime"] = {"audio": {"captured": True}}
    write_json(camp / "sessions/one/trace.json", trace)
    args = {"unassessed_listener": True, "note": "No listener available"}
    with pytest.raises(ValueError, match="only for audio"):
        call(camp, "look", surface="hud", **args)
    result = call(camp, "look", surface="audio", **args)
    assert result["look"]["unassessed_listener"] and "image" not in result
    with wave.open(str(camp / "evidence/clip.wav"), "wb") as clip:
        clip.setparams((1, 2, 48000, 0, "NONE", ""))
        clip.writeframes(bytes(9600))
    result = call(camp, "look", surface="audio", note="Silence", clip="evidence/clip.wav")
    assert result["look"]["clips"] == ["evidence/clip.wav"]
    assert not result["look"]["unassessed_listener"]


@pytest.mark.parametrize("tool", mcp_typed.TOOLS, ids=lambda tool: tool["name"])
def test_each_tool_rejects_missing_wrong_and_unknown_fields_before_dispatch(tool, monkeypatch):
    def unexpected(*args):
        pytest.fail("Invalid arguments reached a campaign operation")

    monkeypatch.setattr(mcp_typed, "dispatch", unexpected)
    fields = {"action": "list", "surface": "menus", "note": "Readable labels"}
    args = {k: fields[k] for k in tool["inputSchema"]["required"] if k != "campaign"}
    for invalid, field in [
        ({}, "campaign"),
        ({"campaign": 1}, "campaign"),
        ({"campaign": ".", "flags": []}, "flags"),
    ]:
        with pytest.raises(ValueError, match=field):
            mcp_server.dispatch_tool(tool["name"], {**args, **invalid})


@pytest.mark.parametrize(
    "tool,args,field",
    [
        ("resume", {"players": 5}, "players"),
        ("resume", {"players": "5"}, "players"),
        ("resume", {"resolution": "4k"}, "resolution"),
        ("resume", {"fresh": 1}, "fresh"),
        ("impression", {"action": "observe", "clarity": "poor"}, "clarity"),
        ("impression", {"action": "expect", "at": ["one:0"]}, "at"),
        ("goal", {"action": "add"}, "action"),
        ("goal", {"action": "close", "status": "open"}, "status"),
        ("goal", {"action": "close", "at": []}, "at"),
        ("attempt", {"action": "add", "hits": -1}, "hits"),
        ("attempt", {"action": "add", "to": 0}, "to"),
        ("attempt", {"action": "add", "from": 1.0}, "from"),
        ("attempt", {"action": "add", "variant": {"level": 2}}, "variant"),
        ("look", {"surface": "menus", "note": "Fine", "image": [1]}, "image"),
        ("look", {"surface": "camera", "note": "Fine"}, "surface"),
    ],
)
def test_reject_bad_type_enum_or_bound_without_opening_a_campaign(tool, args, field):
    with pytest.raises(ValueError, match=field):
        call("unused", tool, **args)


@pytest.mark.parametrize(
    "tool,args,field",
    [
        ("impression", {"action": "expect", "at": "one:1"}, "subject"),
        ("impression", {"action": "observe", "at": "one:3"}, "impression_id"),
        ("impression", {"action": "list", "note": "Extra"}, "note"),
        ("goal", {"action": "close", "goal_id": "G01"}, "status"),
        ("goal", {"action": "reopen", "goal_id": "G01", "reason": "Extra"}, "reason"),
        ("attempt", {"action": "add", "outcome": "win"}, "approach"),
        ("attempt", {"action": "remove", "attempt_id": "A01"}, "reason"),
        ("attempt", {"action": "list", "score": 0}, "score"),
    ],
)
def test_missing_and_irrelevant_fields_are_specific_to_the_action(tool, args, field):
    with pytest.raises(ValueError, match=field):
        call("unused", tool, **args)
