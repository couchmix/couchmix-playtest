"""Summarize the latest human responses without changing campaign ledgers."""

from __future__ import annotations

from collections import Counter
from math import sqrt
from pathlib import Path

from . import moments, state


def wilson(successes: int, total: int) -> list[float] | None:
    """Two-sided 95% Wilson score interval for a binomial proportion."""
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z**2 / total
    middle = (p + z**2 / (2 * total)) / denominator
    half = z * sqrt((p * (1 - p) + z**2 / (4 * total)) / total) / denominator
    return [0.0 if not successes else middle - half, 1.0 if successes == total else middle + half]


def summarize(directories: list[Path]) -> dict:
    """Count one current answer per person and moment, as stored by moments.answer."""
    counts = {guess: Counter(dict.fromkeys(moments.ANSWERS, 0)) for guess in moments.GUESSES}
    sources = Counter(dict.fromkeys(("reel", "import", "cli"), 0))
    total = judged = 0
    for directory in dict.fromkeys(path.resolve() for path in directories):
        if not (directory / "campaign.json").is_file():
            raise ValueError(f"No campaign.json found in {directory}")
        for row in state.load(directory, "moments", []):
            total += 1
            if not (answers := row.get("answers")):
                continue
            judged += 1
            for answer in answers:
                # Older CLI and imported votes were stored identically.
                via = answer.get("via", "unknown")
                verdict = answer.get("verdict")
                guess = row.get("guess")
                if (
                    via not in (*sources, "unknown")
                    or verdict not in moments.ANSWERS
                    or guess not in moments.GUESSES
                ):
                    raise ValueError(
                        f"Unknown guess, verdict or source in {directory} moment {row.get('id', '?')}"
                    )
                sources[via] += 1
                counts[guess][verdict] += 1
    return {
        "ok": True,
        "message": f"{judged} of {total} moments judged by a human" + ("" if judged else " yet"),
        "moments": total,
        "judged": judged,
        "votes": sources.total(),
        "by_via": sources,
        "matrix": counts,
        "wilson_95": {
            guess: {vote: wilson(n, row.total()) for vote, n in row.items()}
            for guess, row in counts.items()
        },
        "interpretation": (
            "Each row counts votes on one kind of prediction. Intervals describe each verdict's "
            "share of that row. Votes on the same moment or from the same person can be correlated."
        ),
    }
