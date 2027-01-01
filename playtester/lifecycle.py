"""Canonical requests shared by console probes and recorded replays."""

from __future__ import annotations

DEFAULT_SECONDS = 3.0
MAX_SECONDS = 120.0


def describe(event: dict) -> str:
    """Describe the action that led to a neutral post-event frame."""
    op = event["op"]
    if op == "suspend":
        action = "console suspend"
    else:
        action = f"P{event['pad']} {op}"
        if not event.get("with_suspend"):
            return action
        action += ", suspend and reconnect"
    clock = "clock paused" if event.get("pause_clock") else "clock advancing"
    return f"{action} ({event.get('seconds', DEFAULT_SECONDS):g} s, {clock})"


def normalize(event: dict, pad_count: int) -> dict:
    """Validate before mutating the controller. Never trust old observations on replay."""
    if not isinstance(event, dict) or event.get("op") not in ("suspend", "disconnect", "reconnect"):
        raise ValueError("Expected suspend, disconnect or reconnect")
    op = event["op"]
    request = {"op": op}
    if op != "suspend":
        pad = event.get("pad")
        if type(pad) is not int or not 1 <= pad <= pad_count:
            raise ValueError(f"Expected a pad number in 1..{pad_count}")
        request["pad"] = pad
    if op == "disconnect":
        with_suspend = event.get("with_suspend", False)
        if type(with_suspend) is not bool:
            raise ValueError("with_suspend must be a boolean")
        request["with_suspend"] = with_suspend
    if op == "suspend" or request.get("with_suspend"):
        seconds = event.get("seconds", DEFAULT_SECONDS)
        if type(seconds) not in (int, float) or not 0 < seconds <= MAX_SECONDS:
            raise ValueError(f"Suspend seconds must be positive and at most {MAX_SECONDS:g}")
        pause_clock = event.get("pause_clock", False)
        if type(pause_clock) is not bool:
            raise ValueError("pause_clock must be a boolean")
        request.update(seconds=float(seconds), pause_clock=pause_clock)
    if event.keys() - request.keys() - {"observed"}:
        raise ValueError(f"Unexpected options for {op}")
    return request
