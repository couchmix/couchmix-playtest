"""The advertised schemas are also the input contract at the server boundary."""

import json
from unittest.mock import Mock

import pytest

from playtester import mcp_schema, mcp_server

_CAMP = {"campaign": "camp"}
_RUN = {"session": "run"}
_LAUNCH = {"target": "repo", "directory": "output"}
_SPAN = {**_RUN, "from": 0, "to": 1}
_EXAMPLES = {
    "campaign_init": {**_LAUNCH, "scope": "targeted", "levels": ["1", "2"]},
    "campaign_snapshot": _CAMP,
    "campaign_branch": {**_CAMP, "name": "ready", "count": 2},
    "campaign_reproduce": {**_CAMP, **_SPAN},
    "campaign_note": {**_CAMP, "discovered_controls": {"a": "select"}},
    "campaign_coverage": _CAMP,
    "campaign_finding_add": {
        **_CAMP,
        "title": "Overlap",
        "category": "ui",
        "severity": "minor",
        "summary": "The timer covers the last digit of the score.",
    },
    "campaign_finding_update": {**_CAMP, "finding_id": "F01", "frames": [0, 3]},
    "campaign_finding_list": {**_CAMP, "category": "fun", "severity": "preserve"},
    "campaign_report": _CAMP,
    "live_start": {**_LAUNCH, "boot": 600, "idle_timeout": 0.5, "replay_from": "run", "until": 0},
    "live_act": {**_RUN, "commands": ["a:5"], "burst": 12},
    "live_probe": {**_RUN, "hold": 120, "rest": 0, "pad": 4},
    "live_status": _RUN,
    "live_console": {**_RUN, "action": "suspend"},
    "live_pad": {**_RUN, "action": "disconnect", "pad": 2},
    "live_watch": {**_RUN, "clear": True},
    "live_audio": _SPAN,
    "live_strip": {**_SPAN, "count": 24},
    "live_stop": _RUN,
    "live_sheet": {**_RUN, "frames": [0, 1], "columns": 1},
    "live_crop": {"source": "screen.png", "box": [0, 0, 200, 100]},
    "campaign_command": {"args": ["next", "camp"]},
    "campaign_next": _CAMP,
    "campaign_resume": {**_CAMP, "players": "P2, guest", "resolution": "1080p"},
    "campaign_impression": {**_CAMP, "action": "list"},
    "campaign_goal": {**_CAMP, "action": "reopen", "goal_id": "G01"},
    "campaign_attempt": {**_CAMP, "action": "list"},
    "campaign_look": {**_CAMP, "surface": "hud", "at": ["run:1"], "note": "Readable timer."},
}


@pytest.fixture(scope="module")
def schemas():
    listed = mcp_server.handle_message({"id": 1, "method": "tools/list"})
    tools = listed["result"]["tools"]
    assert {tool["name"] for tool in tools} == _EXAMPLES.keys()
    return mcp_schema.validators(tools)


@pytest.mark.parametrize("name", _EXAMPLES)
def test_every_tool_requires_an_object_and_rejects_extra_keys(schemas, name):
    valid = _EXAMPLES[name]
    mcp_schema.validate(schemas, name, valid)
    with pytest.raises(ValueError, match="typo"):
        mcp_schema.validate(schemas, name, {**valid, "typo": False})
    with pytest.raises(ValueError, match="required"):
        mcp_schema.validate(schemas, name, {})
    with pytest.raises(ValueError, match="object"):
        mcp_schema.validate(schemas, name, [])


@pytest.mark.parametrize(
    ("name", "patch", "message"),
    [
        ("campaign_init", {"levels": [1]}, "levels[0]"),
        ("campaign_snapshot", {"name": "save", "note": "Halfway"}, "session"),
        ("campaign_branch", {"count": 1.0}, "integer"),
        ("campaign_reproduce", {"finding": "F01"}, "finding or a session range"),
        ("campaign_note", {"close_lead": {"id": "L01"}}, "status"),
        ("campaign_note", {"close_lead": {"id": "L01", "status": "done"}}, "close_lead.status"),
        ("campaign_note", {"close_lead": {"id": "L01", "status": "open", "typo": 1}}, "typo"),
        ("campaign_note", {"discovered_controls": {"a": False}}, "discovered_controls.a"),
        ("campaign_note", {"phase": "playing"}, "phase"),
        ("campaign_finding_add", {"frames": [-1]}, "frames[0]"),
        ("campaign_finding_update", {"severity": "preserve"}, "severity"),
        ("live_start", {"players": 5}, "maximum of 4"),
        ("live_start", {"players": "5"}, "p2,guest"),
        ("live_start", {"idle_timeout": float("nan")}, "number"),
        ("live_start", {"boot": 601}, "maximum of 600"),
        ("live_act", {"commands": []}, "commands"),
        ("live_act", {"commands": ["a:5", None]}, "commands[1]"),
        ("live_act", {"burst": 13}, "maximum of 12"),
        ("live_probe", {"pad": True}, "integer"),
        ("live_probe", {"hold": 0}, "minimum of 1"),
        ("live_probe", {"rest": 181}, "maximum of 180"),
        ("live_audio", {"from": -1}, "minimum of 0"),
        ("live_strip", {"count": 1}, "minimum of 2"),
        ("live_sheet", {"columns": 0}, "minimum of 1"),
        ("live_crop", {"box": [1, 2, 3]}, "box"),
        ("live_crop", {"box": [1, 2, -3, 4]}, "box[2]"),
        ("campaign_command", {"args": ["next", {}]}, "args[1]"),
        ("campaign_resume", {"resolution": "720p"}, "resolution"),
        ("campaign_impression", {"clarity": "unsure"}, "clarity"),
        ("campaign_goal", {"action": "add"}, "action"),
        ("campaign_attempt", {"variant": {"loadout": []}}, "variant.loadout"),
        ("campaign_attempt", {"variant": {1: "yes"}}, "variant"),
        ("campaign_look", {"at": ["run:1", 2]}, "at[1]"),
    ],
)
def test_error_identifies_invalid_argument(schemas, name, patch, message):
    with pytest.raises(ValueError) as exc:
        mcp_schema.validate(schemas, name, {**_EXAMPLES[name], **patch})
    assert name in str(exc.value) and message in str(exc.value)


@pytest.mark.parametrize("invalid", [None, False, [], "", {"each": "false"}, {"extra": True}])
def test_malformed_calls_never_send_input(monkeypatch, invalid):
    act = Mock(return_value={"ok": True})
    monkeypatch.setattr(mcp_server, "act_session", act)
    valid = _EXAMPLES["live_act"]

    def call(args):
        params = {"name": "live_act", "arguments": args}
        return mcp_server.handle_message({"id": 1, "method": "tools/call", "params": params})[
            "result"
        ]

    result = call({**valid, **invalid} if isinstance(invalid, dict) else invalid)
    assert result["isError"]
    assert "live_act arguments" in json.loads(result["content"][0]["text"])["error"]
    act.assert_not_called()
    assert not call(valid)["isError"]
    act.assert_called_once()
