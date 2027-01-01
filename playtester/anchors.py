"""Optional screen checks. An anchor is a small luminance signature of a
stable region such as a 'door blocked' prompt or a first-lap indicator.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import statistics
from pathlib import Path

from PIL import Image

from .analysis import first_play_action
from .controls import control
from .game import HEIGHT, LABELS, PROFILES, WIDTH, Step
from .review import digest, load_review, load_trace
from .session import write_json


def rule_base(base, device):
    return base / "gamepad" if device == "gamepad" else base


def rule_files(slug, base=PROFILES, device="keyboard"):
    if not re.fullmatch("[a-z0-9][a-z0-9._-]*", slug):
        raise ValueError(f"Invalid game slug {slug!r}")
    if not base.is_dir():
        return []
    base = rule_base(base, device)
    if not base.is_dir():
        return []
    return [
        p for tag in ("rules", "cues", "anchors") if (p := base / f"{slug}.{tag}.json").is_file()
    ]


def rule_id(slug, base=PROFILES, device="keyboard"):
    h = hashlib.sha256()
    for file in rule_files(slug, base, device):
        h.update(file.name.encode())
        h.update(file.read_bytes())
    return h.hexdigest()


def snapshot_rules(games, directory, base=PROFILES):
    """Preserve the exact visual references, constraints and prompts used at launch."""
    directory.mkdir(parents=True, exist_ok=False)
    for game in games:
        dest = rule_base(directory, game.device)
        dest.mkdir(exist_ok=True)
        for file in rule_files(game.slug, base, game.device):
            (dest / file.name).write_bytes(file.read_bytes())


def fingerprint(image, box) -> bytes:
    x, y, right, bottom = box
    if not (0 <= x < right <= WIDTH and 0 <= y < bottom <= HEIGHT):
        raise ValueError("Use screen coordinates within 960 by 540")
    if image.size != (WIDTH, HEIGHT):
        image = image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
    return image.crop(box).convert("L").resize((36, 12), Image.Resampling.BOX).tobytes()


def teach(
    directory: Path,
    check: str,
    frame: int,
    box: list[int],
    result: str,
    evidence: str,
    tolerance: float = 0.025,
    base=PROFILES,
    expected=(),
):
    trace = load_trace(directory)
    if result == "cue":
        if (
            not re.fullmatch("[a-z][a-z0-9_]*", check)
            or not expected
            or set(expected) - set(trace["game"]["keys"])
        ):
            raise ValueError(
                "A cue needs a lowercase name and --expected inputs on this controller"
            )
    elif (
        expected
        or check not in trace["game"]["checks"]
        or result not in ("seen", "missed", "unknown")
    ):
        raise ValueError(
            "Choose a configured check and seen, missed or unknown. --expected is for cues."
        )
    if not 0 <= frame < len(trace["frames"]) or not 0.001 <= tolerance <= 0.08:
        raise ValueError("Invalid reference frame or tolerance")
    if result in ("missed", "unknown") and frame != len(trace["frames"]) - 1:
        raise ValueError("A blocked or ambiguous state must be visible in the final frame")
    with Image.open(directory / trace["frames"][frame]["file"]) as im:
        signal = fingerprint(im, box)
    if statistics.pstdev(signal) < 15:
        raise ValueError("Choose a distinctive, higher-contrast region")
    item = {
        "check": check,
        "result": result,
        "box": box,
        "tolerance": tolerance,
        "evidence": evidence,
        "source_trace": digest(trace),
        "frame": frame,
        "signal": base64.b64encode(signal).decode("ascii"),
    }
    target = anchor_path(trace, base)
    if result == "cue":
        item["expected"] = list(expected)
        target = target.with_suffix("").with_suffix(".cues.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    refs = json.loads(target.read_text()) if target.exists() else []
    if item not in refs:
        write_json(target, refs + [item])


def anchor_path(trace, base=PROFILES):
    slug = trace["game"]["slug"]
    if not slug or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for c in slug):
        raise ValueError("Bad game id")
    return rule_base(base, trace["game"].get("device")) / (slug + ".anchors.json")


def includes(keys, expected):
    # A partial tilt still attempts that direction, unless a rule asks for a
    # specific magnitude. Keyboard keys and digital buttons have no suffix.
    return any(k in expected or k.partition("@")[0] in expected for k in keys)


def visual_distance(image, ref):
    seen = fingerprint(image, ref["box"])
    expected = base64.b64decode(ref["signal"], validate=True)
    return sum(abs(a - b) for a, b in zip(seen, expected, strict=True)) / (255 * len(seen))


def cue_responses(directory, trace, base=PROFILES):
    """First opportunity while a prompt is visible. Never feed cues to the actor."""
    path = anchor_path(trace, base).with_suffix("").with_suffix(".cues.json")
    if not path.exists():
        return {}
    refs = json.loads(path.read_text())
    rows = trace["frames"]
    observed = {}
    for row in rows:
        with Image.open(directory / row["file"]) as image:
            for ref in refs:
                name = ref["check"]
                current = observed.get(name)
                if current and (current["command"] or row["id"] > current["last"] + 1):
                    continue
                if visual_distance(image, ref) > ref["tolerance"]:
                    continue
                current = observed.setdefault(
                    name,
                    {
                        "first": row["id"],
                        "evidence": ref["evidence"],
                        "expected": ref["expected"],
                        "reference": digest(trace) == ref["source_trace"],
                        "command": None,
                    },
                )
                current["last"] = row["id"]
                if row["id"] + 1 >= len(rows):
                    continue
                next_row = rows[row["id"] + 1]
                step = Step.parse(next_row["input"])
                if not step.pads:
                    continue
                prior = Step.parse(row["input"]) if row["input"] else None
                continued = set(prior.chord) if prior and not prior.rest else set()
                current["command"] = {
                    "frame": next_row["id"],
                    "input": next_row["input"],
                    "source": next_row["source"],
                    "includes_expected": any(
                        includes(names, ref["expected"]) for _, names in step.pads
                    ),
                    "already_down": sorted(continued & set(step.chord)),
                }
    return observed


def detect(directory, trace, base=PROFILES):
    path = anchor_path(trace, base)
    if not path.exists():
        return {}
    refs = json.loads(path.read_text())
    matches = {}
    trial = digest(trace)
    fitted = {ref["check"] for ref in refs if ref["source_trace"] == trial}
    for row in trace["frames"]:
        with Image.open(directory / row["file"]) as im:
            for ref in refs:
                key = ref["check"]
                if key not in trace["game"]["checks"] or key in matches:
                    continue
                if ref["result"] != "seen" and row["id"] != len(trace["frames"]) - 1:
                    continue
                distance = visual_distance(im, ref)
                if distance <= ref["tolerance"]:
                    matches[key] = {
                        "frame": row["id"],
                        "result": ref["result"],
                        "evidence": ref["evidence"],
                        "distance": round(distance, 5),
                        "origin": "reference" if key in fitted else "match",
                    }
    return matches


def guard_inputs(trace, result, base=PROFILES):
    """Require an attempt before crediting a success or calling it a failed attempt."""
    path = anchor_path(trace, base).with_suffix("").with_suffix(".rules.json")
    if not path.is_file():
        return
    rules = json.loads(path.read_text())
    start = result["checks"].get("start", {})
    # Use the launch command leading to the first visible play sample as
    # well. A player may advance or fire during that very first burst.
    first = max(1, start["frame"]) if start.get("result") == "seen" else 1
    for key, keys in rules.items():
        finding = result["checks"].get(key, {})
        if finding.get("result") not in ("seen", "missed"):
            continue
        allowed = control if trace["game"].get("device") == "gamepad" else LABELS.__contains__
        if not keys or not isinstance(keys, list) or not all(allowed(k) for k in keys):
            raise ValueError(f"Invalid input condition in {path} for {key}")
        actions = trace["frames"][first : finding["frame"] + 1]
        if any(
            includes(names, keys) for row in actions for _, names in Step.parse(row["input"]).pads
        ):
            continue
        finding["original_result"] = finding["result"]
        finding["result"] = "unknown"
        finding["input_conflict"] = (
            f"No corresponding press or tilt ({', '.join(keys)}) between input #{first} and the cited "
            "screen. Check the control mapping or the original claim."
            if first <= finding["frame"]
            else "The cited screen precedes the first verified gameplay sample."
        )
        result["conflicts"].append(key)


def resolve(directory, trace, base=PROFILES):
    """Keep raw reviewer text immutable and make disagreements explicit."""
    audit = load_review(directory, trace)
    hits = detect(directory, trace, base)
    if not hits and not audit:
        return None
    result = copy.deepcopy(audit) if audit else {"model": None, "sample": [], "checks": {}}
    result["conflicts"] = []
    for key in trace["game"]["checks"]:
        model = result["checks"].get(key)
        if key in hits:
            hit = hits[key]
            if model and model["result"] not in ("unknown", hit["result"]):
                result["conflicts"].append(key)
                hit = {
                    **hit,
                    "result": "unknown",
                    "visual_result": hit["result"],
                    "model_result": model["result"],
                }
            result["checks"][key] = hit
        elif model:
            model["origin"] = "model"
        else:
            result["checks"][key] = {
                "result": "unknown",
                "frame": None,
                "origin": "unobserved",
                "evidence": "No matching reference or model assessment.",
            }
    guard_inputs(trace, result, base)
    if audit:
        action = first_play_action(trace, result)
        for category in ("fun", "difficulty"):
            note = result[category]
            if action is None or not any(frame >= action for frame in note["frames"]):
                result[category] = {
                    "frames": [],
                    "observation": "Insufficient gameplay evidence.",
                    "test": "",
                }
    return result
