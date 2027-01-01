"""Typed MCP access to the campaign operations used most often during play."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from . import attempts, briefing, campaign_cli, craft, goals, impressions, resume

_TEXT = {"type": "string", "minLength": 1}
_FLAG = {"type": "boolean"}
_AT = {**_TEXT, "pattern": r"^.+:[0-9]+$", "description": "Session and frame, e.g. session-01:3"}
_PLAYER = r"(?:[pP][1-4]|[gG][uU][eE][sS][tT])"
PLAYERS = {
    "description": "Controller count or profiles in pad order, e.g. p2,guest. Only multi-profile games accept names.",
    "oneOf": [
        {"type": "integer", "minimum": 1, "maximum": 4},
        {"type": "string", "pattern": rf"^\s*(?:[1-4]|{_PLAYER}(?:\s*,\s*{_PLAYER}){{0,3}})\s*$"},
    ],
}
RESOLUTION = {
    "type": "string",
    "enum": list(campaign_cli.RESOLUTION_CHOICES),
    "description": "Use 540p (default) or 1080p for close inspection. Replays inherit the source resolution.",
}


DISPLAY = {
    "resolution": RESOLUTION,
    "no_rumble": _FLAG,
    "performance_mode": {**_FLAG, "description": "Use a 720p cap and 1080p output."},
    "cap_height": {
        "type": "integer",
        "minimum": 120,
        "maximum": 4320,
        "description": "Render below the output height. A cap implies 1080p output by default.",
    },
}


def _choice(values):
    return {"type": "string", "enum": list(values)}


def _repeatable(item, description):
    return {
        "description": description,
        "oneOf": [item, {"type": "array", "items": item, "minItems": 1}],
    }


def _tool(name, description, properties, *required):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {"campaign": _TEXT, **properties},
            "required": ["campaign", *required],
            "additionalProperties": False,
        },
    }


_PLACES = _repeatable(_AT, "One or more session:frame citations from live play.")
TOOLS = [
    _tool(
        "campaign_next", "Get the current play briefing, suggested next step and gate summary.", {}
    ),
    _tool(
        "campaign_resume",
        "Attach or start from a campaign save and show the opening screen. Choose save_from or fresh to override.",
        {
            "players": PLAYERS,
            **DISPLAY,
            "save_from": {**_TEXT, "description": "Name of a stopped session in this campaign."},
            "fresh": _FLAG,
            "no_audio": _FLAG,
            "no_virtual_clock": _FLAG,
        },
    ),
    _tool(
        "campaign_impression",
        "Use expect with at, subject and expect at the current screen before trying something ambiguous. "
        "Use observe with impression_id, a later live frame (at), saw, clarity and optional note. "
        "Use list to see predictions and outcomes.",
        {
            "action": _choice(("expect", "observe", "list")),
            "at": _AT,
            "subject": _TEXT,
            "expect": _TEXT,
            "fresh_eyes": {
                **_TEXT,
                "description": "Expect only. Label for a new observer without prior context.",
            },
            "impression_id": _TEXT,
            "saw": _TEXT,
            "clarity": _choice(impressions.CLARITIES),
            "note": _TEXT,
        },
        "action",
    ),
    _tool(
        "campaign_goal",
        "List active goals, close with goal_id, status and supporting evidence, or reopen with goal_id alone.",
        {
            "action": _choice(("list", "close", "reopen")),
            "goal_id": _TEXT,
            "status": _choice(goals.CLOSED),
            "at": _PLACES,
            "reason": _TEXT,
            "challenge": _TEXT,
            "finding": {
                **_TEXT,
                "description": "ID of a defect preventing a route, target or multiplayer check.",
            },
        },
        "action",
    ),
    _tool(
        "campaign_attempt",
        "Add a try with challenge, outcome, session, from, to and approach. Give cause for a loss or "
        "score for a scoring run. List tries and assessments, or remove with attempt_id and reason.",
        {
            "action": _choice(("add", "list", "remove")),
            "challenge": _TEXT,
            "outcome": _choice(attempts.OUTCOMES),
            "session": _TEXT,
            "from": {
                "type": "integer",
                "minimum": 0,
                "description": "Frame before the first move.",
            },
            "to": {"type": "integer", "minimum": 1, "description": "Frame showing the outcome."},
            "approach": _TEXT,
            "variant": {
                "type": "object",
                "description": "Variant names and values, e.g. character mapped to Scout.",
                "propertyNames": {"pattern": r"\S"},
                "additionalProperties": {**_TEXT, "pattern": r"\S"},
            },
            "cause": _TEXT,
            "hits": {"type": "integer", "minimum": 0},
            "score": {"type": "number"},
            "from_start": {
                **_FLAG,
                "description": "Attest that the entire challenge was played after the snapshot or replay.",
            },
            "attempt_id": _TEXT,
            "reason": _TEXT,
        },
        "action",
    ),
    _tool(
        "campaign_look",
        "Record a close inspection with live evidence. Cite a strip for motion. For audio, cite at or clip, "
        "or explain why nobody could listen with unassessed_listener.",
        {
            "surface": _choice(craft.SURFACES),
            "note": _TEXT,
            "at": _PLACES,
            "image": _repeatable(
                _TEXT, "Campaign strips, sheets or crops. The first appears inline."
            ),
            "clip": _repeatable(_TEXT, "Campaign WAV or MP4 clips you listened to."),
            "unassessed_listener": _FLAG,
            "absent": _FLAG,
        },
        "surface",
        "note",
    ),
]


def _fields(action, args, *required, optional=()):
    """The flat schema lists every possible field. Only some belong to each action."""
    missing = [key for key in required if key not in args]
    if missing:
        raise ValueError(f"{action} requires {', '.join(missing)}")
    extra = set(args).difference(required, optional)
    if extra:
        raise ValueError(f"{action} does not accept {', '.join(sorted(extra))}")


def _many(value):
    return [value] if isinstance(value, str) else value


def dispatch(name: str, args: dict) -> dict:
    """Run a schema-validated call using the same operations as the CLI."""
    options = args.copy()
    camp = Path(options.pop("campaign")).resolve()
    if name == "campaign_next":
        return briefing.next_step(camp, include_gate=True)
    if name == "campaign_resume":
        return resume.resume(camp, **options)
    if name == "campaign_look":
        result = craft.look(
            camp,
            options.pop("surface"),
            options.pop("note"),
            at=_many(options.pop("at", None)),
            images=_many(options.pop("image", None)),
            clips=_many(options.pop("clip", None)),
            **options,
        )
        if images := result["look"]["images"]:
            result["image"] = str(camp / images[0])
        return result

    action = options.pop("action")
    if action == "list" and name in ("campaign_impression", "campaign_goal", "campaign_attempt"):
        _fields(action, options)
        command = name.removeprefix("campaign_")
        return campaign_cli.run(Namespace(campaign=camp, camp_cmd=command, action=action))
    if name == "campaign_impression":
        if action == "expect":
            _fields(action, options, "at", "subject", "expect", optional=("fresh_eyes",))
            return impressions.expect(camp, **options)
        if action == "observe":
            _fields(action, options, "impression_id", "at", "saw", "clarity", optional=("note",))
            return impressions.observe(camp, **options)
    if name == "campaign_goal":
        if action == "reopen":
            _fields(action, options, "goal_id")
            return goals.close(camp, status="open", **options)
        if action == "close":
            _fields(
                action,
                options,
                "goal_id",
                "status",
                optional=("at", "reason", "challenge", "finding"),
            )
            return goals.close(camp, at=_many(options.pop("at", None)), **options)
    if name == "campaign_attempt":
        if action == "remove":
            _fields(action, options, "attempt_id", "reason")
            return attempts.remove(camp, **options)
        if action == "add":
            _fields(
                action,
                options,
                "challenge",
                "outcome",
                "session",
                "from",
                "to",
                "approach",
                optional=("variant", "cause", "hits", "score", "from_start"),
            )
            return attempts.add(camp, start=options.pop("from"), end=options.pop("to"), **options)
    raise ValueError(f"Unknown campaign operation: {name} {action}")
