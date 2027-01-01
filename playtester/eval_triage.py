"""Private human judgments of independently confirmed clean-control findings."""

from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path

from . import state
from .game import ROOT
from .session import write_json

VERDICTS = ("real_preexisting", "false_positive")


def _ledger(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("Use a private, unlinked triage ledger")
    path = path.resolve()
    if path.is_relative_to(ROOT) or any((d / "campaign.json").exists() for d in path.parents):
        raise ValueError("Triage must stay outside the playtester checkout and all campaigns")
    if path.name == "campaign.json" or path.suffix != ".json":
        raise ValueError("Choose a separate triage.json file")
    return path


def _key(item):
    return item["run"], item["round"], item["finding"]


def _validate(item):
    fields = ("run", "round", "finding", "by", "note", "verdict")
    if not isinstance(item, dict) or not all(
        isinstance(item.get(k), str) and item[k].strip() for k in fields
    ):
        raise ValueError("Supply a run, round, finding, human name, note and verdict")
    run, label, finding = _key(item)
    if not all(re.fullmatch(r"[\w-]+", key) for key in (run, label)) or not re.fullmatch(
        r"F[0-9]+", finding
    ):
        raise ValueError("Supply a run ID, round label and finding ID")
    if item["verdict"] not in VERDICTS:
        raise ValueError("Invalid human judgment")


def load(path: Path | None):
    if path is None:
        return {}
    path = _ledger(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("marks"), list)
    ):
        raise ValueError("Expected a triage ledger")
    entries = {}
    for item in data["marks"]:
        _validate(item)
        if _key(item) in entries:
            raise ValueError("Duplicate human judgments for a single finding")
        entries[_key(item)] = item
    return entries


def mark(path: Path, *, run: str, label: str, finding: str, verdict: str, by: str, note: str):
    path = _ledger(path)
    row = {
        "run": run,
        "round": label,
        "finding": finding,
        "verdict": verdict,
        "by": by.strip(),
        "note": note.strip(),
        "at": state.now(),
    }
    _validate(row)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Lock the containing directory so atomic replacement cannot invalidate the lock.
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        marks = load(path)
        marks[_key(row)] = row
        write_json(path, {"version": 1, "marks": list(marks.values())})
    finally:
        os.close(fd)
    return {"ok": True, "mark": row}


def listing(rounds: list[Path], path: Path | None = None):
    marks = load(path)
    items = []
    for folder in dict.fromkeys(rounds):
        row = state.load(folder, "score", None)
        if not row:
            raise ValueError(f"No score.json in {folder}")
        if not row["control"] or row["status"] == "void":
            continue
        run = state.load(folder.parent, "run", {})
        play = run.get("play") if isinstance(run, dict) else None
        if (
            not isinstance(play, dict)
            or not isinstance(play.get("campaign"), str)
            or not play["campaign"].strip()
            or row["run"] != run.get("id")
            or row["label"] != folder.name
            or run.get("defect")
        ):
            raise ValueError(f"Score does not match clean round {folder}")
        campaign = Path(play["campaign"])
        for finding in row["needs_human_triage"]:
            key = (row["run"], row["label"], finding["id"])
            items.append(
                {
                    "run": key[0],
                    "round": key[1],
                    "finding": key[2],
                    "title": finding["title"],
                    "summary": finding.get("summary"),
                    "campaign": str(campaign),
                    "report": str(campaign / "index.html"),
                    "at": finding.get("evidence", []),
                    "evidence_files": [
                        str(campaign / p) for p in finding.get("evidence_files", [])
                    ],
                    "review": finding.get("verdict"),
                    "judgment": marks.get(key),
                }
            )
    return {"pending": sum(i["judgment"] is None for i in items), "items": items}
