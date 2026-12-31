"""Evaluate visible-event detection against labels from a separate observer.

These labels describe the *same recording*. Player observations and preferences
address different questions and must never be used as ground truth here.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from .anchors import anchor_path, resolve
from .game import PROFILES
from .review import RESULTS, digest, load_review, load_trace
from .session import write_json

COLUMNS = ["trace", "check", "result", "frame"]


def read_labels(path: Path, trial):
    with (path / "labels.csv").open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != COLUMNS:
            raise ValueError(f"Unexpected label columns at {path}")
        rows = list(reader)
    expected = digest(trial)
    checks = trial["game"]["checks"]
    labels = {}
    for i, row in enumerate(rows, 2):
        name = row["check"]
        if (
            None in row
            or row["trace"] != expected
            or name not in checks
            or name in labels
            or row["result"] not in RESULTS
        ):
            raise ValueError(f"Invalid or stale label at {path}/labels.csv row {i}")
        frame = row.get("frame")
        if not (frame == "" and row["result"] == "unknown") and (
            not frame or not frame.isdecimal() or int(frame) >= len(trial["frames"])
        ):
            raise ValueError(f"Missing or invalid evidence at {path}/labels.csv row {i}")
        labels[name] = row
    if labels.keys() != checks.keys():
        raise ValueError(f"Label every check at {path}, using unknown where necessary")
    return labels


def tally(pairs):
    """Abstention on a true event counts against recall. Show counts as well."""
    counts = Counter(pairs)
    tp, fp = counts["seen", "seen"], counts["missed", "seen"]
    fn, tn = counts["seen", "missed"], counts["missed", "missed"]
    positive_abstentions = counts["seen", "unknown"]
    negative_abstentions = counts["missed", "unknown"]
    labeled = sum(counts.values())

    def ratio(numerator, denominator):
        return round(numerator / denominator, 3) if denominator else None

    return {
        "labeled": labeled,
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "true_negative": tn,
        "abstained_on_seen": positive_abstentions,
        "abstained_on_missed": negative_abstentions,
        "coverage": ratio(tp + fp + fn + tn, labeled),
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn + positive_abstentions),
    }


def evaluate(path: Path, base=PROFILES):
    entries = []
    skipped = Counter()
    groups = {}
    count = 0
    for file in sorted(path.rglob("trace.json")):
        if not file.resolve().is_relative_to(path.resolve()):
            continue
        folder = file.parent
        if not (folder / "labels.csv").is_file():
            skipped["no_labels"] += 1
            continue
        trial = load_trace(folder)
        if trial["state"] != "complete":
            skipped["interrupted"] += 1
            continue
        labels = read_labels(folder, trial)
        results = resolve(folder, trial, base)
        if not results:
            skipped["no_predictions"] += 1
            continue
        raw = load_review(folder, trial)
        # Exclude the entire recording if any portion served as calibration.
        anchors = anchor_path(trial, base)
        if anchors.exists() and any(
            r["source_trace"] == digest(trial) for r in json.loads(anchors.read_text())
        ):
            skipped["reference_trial"] += 1
            continue
        count += 1
        for name, label in labels.items():
            truth = label["result"]
            if truth == "unknown":
                skipped["ambiguous_checks"] += 1
                continue
            checked = results["checks"][name]
            key = f"{trial['game']['slug']}/{name}"
            if trial["game"].get("device") == "gamepad":
                key = "gamepad/" + key
            group = groups.setdefault(key, {"resolved": [], "model": []})
            group["resolved"].append((truth, checked["result"]))
            if raw:
                group["model"].append((truth, raw["checks"][name]["result"]))
            entries.append(
                {
                    "path": str(folder.relative_to(path)),
                    "check": key,
                    "label": truth,
                    "label_frame": int(label["frame"]),
                    "model": raw["checks"][name]["result"] if raw else None,
                    "resolved": checked["result"],
                    "cited_frame": checked["frame"],
                }
            )
    report = {
        "trials": count,
        "excluded": dict(skipped),
        "by_event": {
            key: {variant: tally(values) for variant, values in sorted(group.items())}
            for key, group in sorted(groups.items())
        },
        "evidence": entries,
    }
    if count or skipped:
        write_json(path / "audit.json", report)
    else:
        raise ValueError("No trials found")
    return report
