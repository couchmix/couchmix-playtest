"""Read-only execution timing evidence shared by the reports and review packet."""

from __future__ import annotations

from pathlib import Path

from . import state
from .difficulty_eval import success_window
from .film import FILM_FPS
from .game import FPS

TITLE = "Execution timing margin (jittered replays)"
CAVEAT = (
    "These open-loop replays vary input timing on one recorded route. They cannot predict human "
    "recovery and do not count toward the solo difficulty verdict. Survival means the chosen "
    "screen region matched the reference. Rates include contended trials and trials with unchanged "
    "inputs. Visual divergence uses only trials with changed inputs. "
    f"The film samples at {FILM_FPS} FPS, so hotspot times are approximate."
)
HEADERS = ("Jitter", "Wins/trials", "Survival", "95% Wilson CI", "Contended", "Unchanged inputs")


def active(directory: Path) -> list[dict]:
    return [row for row in state.load(directory, "difficulty", []) if not row.get("removed")]


def label(row: dict) -> str:
    attempt = f" · {row['attempt']}" if row.get("attempt") else ""
    first, last = row["window"]
    mode = {"both": "presses and releases", "press": "presses", "release": "releases"}[row["mode"]]
    return (
        f"{row['id']}{attempt} · {row['session']} frames {row['start']}–{row['end']} · "
        f"jitter window {first}–{last} ({mode})"
    )


def protocol(row: dict) -> str:
    trial = row["control"]
    result = "passed unexpectedly" if trial["success"] else "failed as expected"
    text = f"Do-nothing control {result}" + (" (contended)" if trial["contended"] else "")
    if box := row.get("success_box"):
        first, last = success_window(row["start_tick"], row["end_tick"], row["grace_ticks"])
        text += f" · Success box {', '.join(map(str, box))} from {first / FPS:.2f}s to {last / FPS:.2f}s"
    return text


def warning(row: dict) -> str:
    if row["status"] == "non-deterministic":
        return (
            "The baseline was non-deterministic (below 80% success). "
            "These trials cannot isolate the effect of jitter."
        )
    if row["ladder"] and all(s["unchanged"] == s["trials"] for s in row["ladder"]):
        return "All jitter trials kept the original inputs. The timing margin remains unknown."
    return ""


def _percent(value: float) -> str:
    return f"{round(value * 100, 1):g}%"


def levels(row: dict):
    for sample in [row["baseline"], *row["ladder"]]:
        k = sample["jitter"]
        lo, hi = sample["ci"]
        yield (
            f"±{k} tick{'s' if k > 1 else ''} (~{1000 * k / FPS:.0f} ms)"
            if k
            else "Baseline (0 ticks)",
            f"{sample['wins']}/{sample['trials']}",
            _percent(sample["rate"]),
            f"{_percent(lo)}–{_percent(hi)}",
            str(sample["contended"]),
            str(sample["unchanged"]) if k else "—",
        )


def hotspots(row: dict) -> list[str]:
    if not row["hotspots"] and row["status"] == "measured":
        ladder = row["ladder"]
        if not any(s["wins"] < s["trials"] for s in ladder):
            return []
        if not row["loss_boxes"]:
            if not any(s["wins"] for s in ladder):
                return ["No jittered replay survived for comparison."]
            if all(
                s["wins"] == s.get("unchanged_wins", 0) or s["unchanged"] == s["trials"]
                for s in ladder
            ):
                return ["No replay with changed inputs survived for comparison."]
        return ["No failure signal could be located in the recorded samples."]
    source = (
        "First loss signal" if row["loss_boxes"] else "Visual divergence from surviving replays"
    )
    return [
        f"{source} · {spot['label']} · near tick {spot['tick']} "
        f"({spot['tick'] / FPS:.2f}s) · {spot['count']}×"
        for spot in row["hotspots"]
    ]
