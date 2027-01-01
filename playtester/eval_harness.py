"""Operator-only smoke evaluation. Run with python -m playtester.eval_harness.

A suite is trusted local code. Its manifest, build scripts, answer keys, verifier,
and scoring records stay outside the checkout and the anonymous play directory.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import craft, eval_triage, live, state
from .eval_collect import collect_campaign
from .eval_score import compare, packet, score, validate_candidates
from .eval_stage import build_target
from .game import ROOT, load_game
from .session import program_hash, write_json

SUITE = Path.home() / ".local/share/couchmix-playtest-eval/suite-v1"
HANDOFF_ROOT = Path.home() / ".cache/couchmix-judges"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _external(path):
    path = path.expanduser().resolve()
    if path.is_relative_to(ROOT):
        raise ValueError("Use a private location outside the playtester checkout")
    if any((d / "campaign.json").exists() for d in (path, *path.parents)):
        raise ValueError("Keep private evaluation data outside campaigns")
    return path


def _settings(game, case):
    return {
        **game,
        **{key: case[key] for key in ("players", "scope", "inputs", "decoys") if key in case},
    }


def verify(suite, game, case, target, record):
    """Play through the normal capture path. A successful build alone proves nothing."""
    session = record / "verification"
    settings = _settings(game, case)
    commands = _read(suite / settings["inputs"])
    if not commands or not all(isinstance(group, list) and group for group in commands):
        raise ValueError("Verification needs at least one batch of controller inputs")
    options = {"players": settings["players"]} if "players" in settings else {}
    started = live.start_session(target, session, **options)
    try:
        if not started["audio"].get("recording"):
            raise ValueError("Verification requires game audio capture")
        for batch in commands:
            live.act_session(session, batch, stage="play")
    finally:
        live.stop_session(session)
    trace = _read(session / "trace.json")
    if (
        trace["state"] != "complete"
        or not trace["runtime"]["audio"].get("captured")
        or any(
            not path.is_file() or not craft._has_soundtrack(path)
            for path in (session / "film.mp4", session / "audio.wav")
        )
    ):
        raise ValueError("Incomplete verification recording")
    if not case.get("verify"):
        raise ValueError("A verification command is required for every case")
    args = [
        s.replace("{suite}", str(suite)).replace("{python}", sys.executable) for s in case["verify"]
    ]
    result = subprocess.run(
        [*args, str(session)], cwd=record, capture_output=True, text=True, timeout=120, check=False
    )
    (record / "verification.log").write_text(result.stdout + result.stderr)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        payload = None
    if result.returncode or not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ValueError(f"Verification failed. Inspect {record / 'verification.log'}")
    return trace["source"]["program_sha256"]


def prepare(suite: Path, case_id: str, root: Path) -> dict:
    suite, root = _external(suite), _external(root)
    manifest = _read(suite / "suite.json")
    case = manifest["cases"][case_id]
    game = manifest["games"][case["game"]]
    if bool(case.get("patch")) != bool(case.get("defect")):
        raise ValueError("A planted case needs both a patch and a description")
    settings = _settings(game, case)
    validate_candidates(case.get("defect"), settings.get("decoys"))
    if "category" in case and case["category"] not in (
        "visual",
        "audio",
        "ui",
        "multiplayer",
        "control",
    ):
        raise ValueError("Unknown private case category")
    if "category" in case and (case["category"] == "control") != (not case.get("defect")):
        raise ValueError("Use the control category only for cases without a planted defect")
    if "players" in settings and (
        type(settings["players"]) is not int or not 1 <= settings["players"] <= 4
    ):
        raise ValueError("Use a player count between 1 and 4")
    if not isinstance(settings.get("scope"), str) or not settings["scope"].strip():
        raise ValueError("Supply a neutral play scope")
    forbidden = [suite, SUITE.parent, HANDOFF_ROOT.resolve()]
    forbidden.extend(Path(g["repo"]).expanduser().resolve() for g in manifest["games"].values())
    forbidden.extend(Path(p).expanduser().resolve() for p in manifest.get("forbidden", []))
    if any(root.is_relative_to(path) for path in forbidden):
        raise ValueError(
            "The play directory must be separate from sources and private evaluation data"
        )
    root.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(dir=root, prefix="run-"))
    record = suite / "runs" / workspace.name
    try:
        record.mkdir(mode=0o700, parents=True)
        target = build_target(suite, game, case, workspace, record / "build.log")
        digest = verify(suite, game, case, target, record)
        if digest != program_hash(load_game(target)):
            raise ValueError("The bundle changed during verification")
        public = {
            "target": str(target),
            "campaign": str(workspace / "campaign"),
            "scope": settings["scope"],
            **({"players": settings["players"]} if "players" in settings else {}),
        }
        write_json(
            record / "run.json",
            {
                "id": workspace.name,
                "case": case_id,
                "commit": game["commit"],
                "program_sha256": digest,
                "prepared": state.now(),
                "play": public,
                "forbidden": list(map(str, forbidden)),
                "defect": case.get("defect"),
                "decoys": settings["decoys"],
                **({"category": case["category"]} if "category" in case else {}),
            },
        )
    except BaseException:
        shutil.rmtree(workspace)
        print(f"Private build and verification logs in {record}", file=sys.stderr)
        raise
    return {"record": str(record), "play": public}


def collect(record: Path, label: str, transcript: Path | None = None) -> dict:
    record = _external(record)
    run = _read(record / "run.json")
    if not label or not label.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Use letters, numbers, underscores or hyphens for the comparison label")
    folder = record / label
    transcript = transcript.resolve() if transcript else None
    evidence = _collect(record, run, transcript)
    rubric = packet(run, evidence) if not evidence["void"] and not evidence["issues"] else None
    saved = {
        "transcript": str(transcript) if transcript else None,
        "answer": rubric.pop("answer") if rubric else None,
    }
    result = {"round": str(folder), "void": evidence["void"], "issues": evidence["issues"]}
    folder.mkdir()
    out = None
    try:
        write_json(folder / "evidence.json", evidence)
        if rubric:
            # Keep all judge work out of both the play area and the private archive.
            HANDOFF_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
            out = Path(tempfile.mkdtemp(prefix="judge-", dir=HANDOFF_ROOT))
            saved["packet_handoff"] = str(out)
            write_json(out / "packet.json", rubric)
            write_json(folder / "packet.json", rubric)
            result["packet"] = str(out / "packet.json")
        write_json(folder / "round.json", saved)
    except BaseException:
        if out:
            shutil.rmtree(out)
        shutil.rmtree(folder)
        raise
    return result


def _collect(record, run, transcript):
    forbidden = [HANDOFF_ROOT, *map(Path, run["forbidden"])]
    # Include prior handoffs even if the operator has changed the staging root.
    for path in record.glob("*/round.json"):
        if handoff := _read(path).get("packet_handoff"):
            forbidden.append(Path(handoff))
    evidence = collect_campaign(
        Path(run["play"]["campaign"]),
        forbidden=forbidden,
        transcript=transcript,
        program_sha256=run["program_sha256"],
    )
    # A later round cannot erase exposure by deleting a file or dropping the transcript.
    marker = record / "contamination.json"
    previous = _read(marker) if marker.exists() else []
    if previous or evidence["contamination"]:
        evidence["void"] = True
        evidence["contamination"] = sorted(set(previous + evidence["contamination"]))
        if previous != evidence["contamination"]:
            write_json(marker, evidence["contamination"])
    return evidence


def _categorized(row, run):
    """Join private metadata only in memory while aggregating operator reports."""
    if "category" not in run:
        return row
    return {**row, "category": run["category"]}


def _round(folder):
    folder = _external(folder)
    row = _read(folder / "score.json")
    run = state.load(folder.parent, "run", {})
    if run and (run["id"] != row["run"] or run.get("case", row["case"]) != row["case"]):
        raise ValueError("Round does not match its private run record")
    return _categorized(row, run)


def grade(folder: Path, judgment: Path | None):
    folder = _external(folder)
    if (folder / "score.json").exists():
        raise ValueError("This round has already been scored. Use a new label for another pass")
    run = _read(folder.parent / "run.json")
    saved = _read(folder / "round.json")
    evidence = _read(folder / "evidence.json")
    current = _collect(
        folder.parent, run, Path(saved["transcript"]) if saved["transcript"] else None
    )
    if current["contamination"] or not evidence["void"] and current["void"]:
        evidence = current
    elif not evidence["void"] and current != evidence:
        raise ValueError("Campaign changed after collection. Collect and judge a fresh round")
    packet_path = folder / "packet.json"
    result = score(
        run,
        folder.name,
        evidence,
        _read(packet_path) if packet_path.exists() else None,
        saved["answer"],
        _read(judgment) if judgment else None,
    )
    write_json(folder / "score.json", result)
    if saved.get("packet_handoff"):
        out = Path(saved["packet_handoff"])
        if (
            out.parent == HANDOFF_ROOT
            and out.name.startswith("judge-")
            and out.is_dir()
            and not out.is_symlink()
        ):
            shutil.rmtree(out)
    compare([_categorized(result, run)], folder)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    p = subs.add_parser("prepare", help="Build, verify and release an anonymous target")
    p.add_argument("case")
    p.add_argument("--suite", type=Path, default=SUITE)
    p.add_argument("--root", type=Path, default=Path(tempfile.gettempdir()))
    p = subs.add_parser("collect", help="Freeze one evidence set and produce a blind judge packet")
    p.add_argument("record", type=Path)
    p.add_argument("--label", default="baseline")
    p.add_argument("--transcript", type=Path)
    p = subs.add_parser("score", help="Validate a judge submission and score one round")
    p.add_argument("round", type=Path)
    p.add_argument("--judgment", type=Path)
    p = subs.add_parser("compare", help="Compare previously scored rounds")
    p.add_argument("rounds", type=Path, nargs="+")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--triage", type=Path)
    triage = subs.add_parser("triage", help="Classify clean-control findings by hand")
    actions = triage.add_subparsers(dest="operation", required=True)
    p = actions.add_parser("list", help="Show findings and any existing human verdicts")
    p.add_argument("rounds", type=Path, nargs="+")
    p.add_argument("--triage", type=Path)
    p = actions.add_parser("mark", help="Record a human verdict in a private ledger")
    p.add_argument("path", type=Path)
    for field in ("run", "round", "finding", "by", "note"):
        p.add_argument(f"--{field}", required=True)
    p.add_argument("--verdict", choices=eval_triage.VERDICTS, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            result = prepare(args.suite, args.case, args.root)
        elif args.action == "collect":
            result = collect(args.record, args.label, args.transcript)
        elif args.action == "score":
            result = grade(args.round, args.judgment)
        elif args.action == "triage":
            if args.operation == "list":
                result = eval_triage.listing([_external(p) for p in args.rounds], args.triage)
            else:
                result = eval_triage.mark(
                    args.path,
                    run=args.run,
                    label=args.round,
                    finding=args.finding,
                    verdict=args.verdict,
                    by=args.by,
                    note=args.note,
                )
        else:
            rows = [_round(p) for p in args.rounds]
            result = compare(rows, _external(args.out), triage_path=args.triage)
        print(json.dumps(result, indent=2))
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
