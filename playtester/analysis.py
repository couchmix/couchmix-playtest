"""Transparent behavioral descriptions, kept separate from predicted experience."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from math import log2

from PIL import Image

from . import roster
from .game import Step
from .session import visual_change


def divergence(first, second):
    """Jensen–Shannon divergence, in bits, between two sets of input chords."""
    if not first or not second:
        return None
    a, b = Counter(first), Counter(second)
    value = 0.0
    for k in a.keys() | b.keys():
        p, q = a[k] / len(first), b[k] / len(second)
        mid = (p + q) / 2
        if p:
            value += p * log2(p / mid) / 2
        if q:
            value += q * log2(q / mid) / 2
    return round(value, 3)


def responses(trace, checks):
    """First subsequent nonempty command at a visible milestone.

    Preserve setup/route origins so they cannot be read as discoveries.
    """
    result = {}
    for key, item in checks.items():
        if item["result"] != "seen":
            continue
        at = item["frame"]
        for r in trace["frames"][at + 1 :]:
            command = Step.parse(r["input"])
            if command.pads:
                previous = trace["frames"][r["id"] - 1]
                prior = Step.parse(previous["input"]) if previous["input"] else None
                result[key] = {
                    "after": at,
                    "frame": r["id"],
                    "input": r["input"],
                    "source": r["source"],
                    "continued_hold": bool(
                        prior and not prior.rest and prior.chord == command.chord
                    ),
                }
                break
    return result


def opening_repeats(rows, first_play):
    """Show repeated taps before verified gameplay without guessing menu state.

    Count a new attempt only after a release. A direction held across
    successive decisions is one attempt. Neutral waits can separate taps.
    """
    streaks = []
    current = None
    held = ()
    for row in rows:
        if first_play is not None and row["id"] >= first_play:
            break
        if row["source"] not in ("discover", "guided", "manual", "live"):
            continue
        step = Step.parse(row["input"])
        chord = step.chord
        if chord and chord != held:
            if current is None or chord != current["controls"]:
                current = {"controls": chord, "frames": []}
                streaks.append(current)
            current["frames"].append(row["id"])
        held = () if step.rest else chord
    return [s for s in streaks if len(s["frames"]) >= 3]


def opening_cycle(directory, trace, first_play):
    """Find alternating controls that revisit two visibly different opening screens."""
    window = []
    best = None
    for row in trace["frames"]:
        if first_play is not None and row["id"] >= first_play:
            break
        if row.get("sample") or row["source"] not in ("discover", "guided", "manual", "live") or (
            first_play is None and row["stage_before"] != "menu"
        ):
            window.clear()
            continue
        chord = Step.parse(row["input"]).chord
        if not chord:
            window.clear()
            continue
        with Image.open(directory / row["file"]) as image:
            thumb = image.convert("RGB").resize((64, 36), Image.Resampling.BOX)
        if window and (chord == window[-1][1] or visual_change(window[-1][2], thumb) < 0.05):
            window.clear()
        if len(window) >= 2 and (
            chord != window[-2][1] or visual_change(window[-2][2], thumb) > 0.025
        ):
            window = window[-1:]
        window.append((row["id"], chord, thumb))
        if len(window) >= 6 and (not best or len(window) > len(best["frames"])):
            best = {
                "frames": [i for i, _, _ in window],
                "controls": [window[0][1], window[1][1]],
            }
    return best


def first_play_action(trace, audit):
    """Require a player action following the first verified gameplay image."""
    start = audit["checks"].get("start", {}) if audit else {}
    if start.get("result") != "seen":
        return None
    for row in trace["frames"][start["frame"] + 1 :]:
        if (
            row["source"] not in ("boot", "setup")
            and row["stage_before"] in (None, "play")
            and Step.parse(row["input"]).pads
        ):
            return row["id"]
    return None


def analyze(trace, review=None):
    rows = trace["frames"]
    checks = review["checks"] if review else {}
    start = checks.get("start", {})
    index = start["frame"] if start.get("result") == "seen" else None
    decisions = [r for r in rows if r["source"] not in ("boot", "setup")]
    # Scope variation to actual play, excluding known menus, transitions, setup,
    # and empty waits. The first move of play follows the first gameplay image.
    moves = []
    repeats = []
    quiet = []
    last = ()
    for row in decisions:
        action = Step.parse(row["input"])
        chord = action.chord
        if chord and not row.get("sample") and row["change"] is not None and row["change"] <= 0.006:
            quiet.append(row["id"])
        if index is not None and row["id"] > index and row["stage_before"] in (None, "play"):
            if chord:
                moves.append(chord)
                # Don't count continuous holds as deliberate repeats.
                if last == chord:
                    repeats.append(row["id"])
            last = chord if action.rest else ()
    mid = len(moves) // 2
    return {
        "screens": len(rows),
        "decisions": len(decisions),
        "setup": sum(r["source"] == "setup" for r in rows),
        "input_seconds": round(rows[-1]["ticks"] / trace["ticks_per_second"], 2),
        "decision_seconds": round(sum(r["decision_seconds"] for r in rows), 2),
        "loading_seconds": round(
            sum(r["loading_ticks"] for r in rows) / trace["ticks_per_second"], 2
        ),
        "first_play_sample": index,
        "low_change": quiet,
        "opening_repeats": opening_repeats(decisions, index),
        "active_chords": len(moves) if index is not None else None,
        "distinct_chords": len(set(moves)) if index is not None else None,
        "repeated_after_release": repeats,
        "responses": responses(trace, checks),
        "variation_bits": divergence(moves[:mid], moves[mid:]) if len(moves) >= 6 else None,
    }


def inspect_first(trace, audit, stats):
    """Suggest one concrete segment to watch, without inferring intent or emotion."""
    if trace["state"] != "complete" or trace["mode"] not in ("discover", "guided", "manual", "live"):
        return None
    if audit:
        for check in audit["conflicts"]:
            item = audit["checks"][check]
            return {
                "frame": item["frame"],
                "reason": f"Disputed {check} check",
                "detail": item.get("input_conflict", item["evidence"]),
            }
    if sequence := stats.get("opening_cycle"):
        frames = sequence["frames"]
        first, second = (trace["frames"][i]["input"].partition(":")[0] for i in frames[:2])
        return {
            "frame": frames[0],
            "reason": "Two opening screens revisited",
            "detail": f"Alternating {first} and {second} returned to similar screens from "
            f"#{frames[0]} to #{frames[-1]}. Check which input advanced.",
        }
    # A missed opportunity at a known prompt is more specific than tapping
    # the same button to advance through several different menus.
    for cue in stats.get("visible_prompts", {}).values():
        command = cue["command"]
        if command and command["source"] != "setup" and not command["includes_expected"]:
            return {
                "frame": cue["last"],
                "reason": "First input at a prompt",
                "detail": f"{cue['evidence']} The next input was {command['input']}.",
            }
    if stats.get("opening_repeats") and stats["first_play_sample"] is not None:
        sequence = stats["opening_repeats"][0]
        frames = sequence["frames"]
        chord = trace["frames"][frames[0]]["input"].partition(":")[0]
        return {
            "frame": frames[0] - 1,
            "reason": "Repeated input before play",
            "detail": f"The player tried {chord} {len(frames)} times from #{frames[0]} to "
            f"#{frames[-1]}. Check what the screen offered and which input advanced.",
        }
    if audit:
        for key, evidence in audit["checks"].items():
            if evidence["result"] == "missed":
                return {
                    "frame": evidence["frame"],
                    "reason": f"Check the {key} attempt",
                    "detail": evidence["evidence"],
                }
        start = audit["checks"].get("start", {})
        if start.get("result") != "seen":
            return {
                "frame": len(trace["frames"]) - 1,
                "reason": "Opening sequence",
                "detail": "Gameplay was not established within the recorded inputs. Check the final screen.",
            }
    repeats = stats["repeated_after_release"]
    if len(repeats) >= 2:
        start = repeats[0]
        return {
            "frame": start,
            "reason": "Repeated inputs",
            "detail": f"{trace['frames'][start]['input']} was repeated after release. Check whether the intended effect appeared.",
        }
    # A held direction can continue against a wall without repeated presses.
    # Select the least-changing adjacent pair for inspection, never as a failure.
    first = stats.get("first_play_sample")
    if first is not None:
        quiet = set(stats["low_change"])
        rows = trace["frames"]
        candidates = []
        for i in sorted(quiet):
            if i <= first or i + 1 not in quiet:
                continue
            a, b = rows[i], rows[i + 1]
            if any(row["stage_before"] not in ("play", None) for row in (a, b)):
                continue
            before, after = Step.parse(a["input"]), Step.parse(b["input"])
            if not before.rest and before.chord == after.chord:
                candidates.append((a["change"] + b["change"], i))
        if candidates:
            _, at = min(candidates)
            keys = rows[at]["input"].partition(":")[0]
            return {
                "frame": at,
                "reason": "Little change during a hold",
                "detail": f"The player held {keys} across #{at} and #{at + 1}. Check the character’s position and possible exits.",
            }
    if audit and audit.get("model"):
        for name in ("fun", "frustration", "difficulty", "usability"):
            if name not in audit:
                continue
            item = audit[name]
            if item["frames"]:
                return {
                    "frame": item["frames"][0],
                    "reason": f"Model question about {name}",
                    "detail": item["test"],
                }
    return None


def condition(trace):
    """A comparable task, program and input policy, ignoring trial seed.

    Route repetitions share a template and jitter distribution. Replays,
    including sweeps, only pool when all recorded inputs are identical.
    """
    game = trace["game"]
    mode = trace["mode"]
    policy = {
        "protocol": trace.get("protocol", 1),
        "backend": trace.get("runtime", {}).get("backend"),
        "device": game.get("device", "keyboard"),
        "multi_profile": game.get("multi_profile", False),
        "build": trace["source"],
        "game": game["slug"],
        "brief": game["brief"],
        "mode": mode,
        "model": trace["model"],
        "budget": trace["budget"],
        "jitter": trace["jitter"],
        "checks": game["checks"],
        "keys": game["keys"],
        "boot": game["boot"],
        "loading": game.get("loading"),
        "ticks_per_second": trace["ticks_per_second"],
    }
    if (trace.get("runtime", {}).get("virtual_clock") or {}).get("enabled"):
        policy["virtual_clock"] = True
    if game.get("device") == "gamepad":
        policy["roster"] = roster.signature(trace)
    if mode in ("route", "idle", "guided"):
        policy["intro"] = game.get("intro", [])
    if mode == "guided":
        policy["instructions"] = game.get("controls", "")
    if mode in ("route", "idle"):
        policy["route"] = game.get("route", [])
    if mode == "replay":
        policy["inputs"] = [row["input"] for row in trace["frames"][1:]]
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def aggregate(trials):
    """Only like games, tasks, controllers, modes and budgets share a row."""
    groups = {}
    for trace, review in trials:
        game = trace["game"]
        key = condition(trace)
        group = groups.setdefault(
            key,
            {
                "condition": key,
                "game": game["title"],
                "device": game.get("device", "keyboard"),
                "roster": roster.signature(trace) if game.get("device") == "gamepad" else (),
                "build": trace["source"],
                "references": dict.fromkeys(game["checks"], 0),
                "brief": game["brief"],
                "mode": trace["mode"],
                "model": trace["model"],
                "budget": trace["budget"],
                "jitter": trace["jitter"],
                "total": 0,
                "interrupted": 0,
                "unreviewed": 0,
                "checks": {k: {"seen": 0, "missed": 0, "unknown": 0} for k in game["checks"]},
            },
        )
        group["total"] += 1
        if trace["state"] != "complete":
            group["interrupted"] += 1
            continue
        if not review:
            group["unreviewed"] += 1
            continue
        for k, item in review["checks"].items():
            if item.get("origin") == "reference":
                group["references"][k] += 1
            else:
                group["checks"][k][item["result"]] += 1
    return list(groups.values())
