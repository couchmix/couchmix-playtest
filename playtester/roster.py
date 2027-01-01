"""Fixed local players in controller order. Profile identity survives pad changes."""

from __future__ import annotations

PROFILES = ("playtest", "playtest2", "playtest3", "playtest4")
TOKENS = ("p1", "p2", "p3", "p4")


def local_limit(advertised: int) -> int:
    """Couchmix manifests allow eight players, but a console has four local slots."""
    return min(len(TOKENS), advertised)


def parse(players, game) -> tuple[str, ...]:
    """Validate an external selector against a manifest or its recorded copy."""
    multi = game.get("multi_profile", False) if isinstance(game, dict) else game.multi_profile
    limit = local_limit(game.get("players", 1) if isinstance(game, dict) else game.players)
    limit_error = (
        "This game supports only one player"
        if limit == 1
        else f"Choose 1–{limit} players for this game"
    )
    if players is None:
        players = 1
    if isinstance(players, str):
        players = players.strip().lower()
        if players in ("1", "2", "3", "4"):
            players = int(players)
    if type(players) is int:
        if not 1 <= players <= limit:
            raise ValueError(limit_error)
        return TOKENS[:players] if multi else ("local",) * players
    if not isinstance(players, str):
        raise ValueError("Choose a player count or a comma-separated roster")  # noqa: TRY004
    tokens = tuple(p.strip() for p in players.split(","))
    if not 1 <= len(tokens) <= limit:
        raise ValueError(limit_error)
    if any(p not in (*TOKENS, "guest") for p in tokens):
        raise ValueError("Choose 1–4 players or a roster of p1, p2, p3, p4 and guest")
    if not multi:
        raise ValueError("This game has no multi-profile sessions. Use a player count")
    if any(tokens.count(p) > 1 for p in TOKENS):
        raise ValueError("Choose distinct profiles. Only guest can be repeated")
    return tokens


def selector(tokens):
    return len(tokens) if tokens and all(p == "local" for p in tokens) else ",".join(tokens)


def default(campaign: dict) -> tuple[str, ...]:
    return tuple(campaign.get("players") or parse(None, campaign["game"]))


def profile_id(token: str) -> str | None:
    return None if token == "guest" else PROFILES[TOKENS.index(token)]


def players(trace: dict) -> list[dict]:
    """Read old one-player traces without adding fields to the signed recording."""
    if "players" in trace.get("controller", {}):
        return trace["controller"]["players"]
    if trace.get("game", {}).get("multi_profile"):
        return [{"slot": 0, "kind": "profile", "id": "playtest"}]
    return [{"slot": 0, "pad": 1, "kind": "local"}]


def signature(trace: dict) -> tuple[str, ...]:
    # A launch failure may occur before the game has received a session snapshot.
    info = trace.get("controller", {})
    if "players" not in info and "requested_players" in info:
        return tuple(info["requested_players"])
    return tuple(
        TOKENS[PROFILES.index(p["id"])] if p["kind"] == "profile" else p["kind"]
        for p in players(trace)
    )


def controller(tokens) -> dict:
    return {
        "service": "couchmix-input",
        "command": "dev_input",
        "requested_players": list(tokens),
        "pads": list(range(1, len(tokens) + 1)),
        "device": "couchmix evdev",
        "layout": "xbox",
        "readback": "couchmix evdev",
    }


def refresh(controller: dict, renderer):
    """Snapshot post-broadcast state alongside the controls that just ran."""
    proxy = renderer.proxy
    # evdev_state updates these maps in place even during an interrupted move.
    # Derive the compatibility flag from the very same copy that we record.
    opened = proxy.pads_opened.copy()
    controller.update(
        players=renderer.players,
        seeded_profiles=renderer.seeded_profiles,
        axis_check=proxy.axis_check,
        pads_live=proxy.pads_live.copy(),
        pads_opened=opened,
        pad_opened=any(opened.values()),
        stalled_drops=proxy.stalled_drops.copy(),
    )
