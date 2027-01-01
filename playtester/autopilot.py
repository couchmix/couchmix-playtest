"""Bounded campaign driver. Progress comes from the existing ledgers, never from model prose."""

from __future__ import annotations

import hashlib
import math
import subprocess
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from . import (
    autopilot_briefs,
    autopilot_cleanup,
    briefing,
    campaign,
    campaign_report,
    resume,
    roster,
    scope,
    state,
    verdicts,
)
from . import autopilot_paths as paths
from . import autopilot_runners as runners
from . import autopilot_watch as film
from .game import load_game
from .session import program_hash

_STAGES = ("blind_play", "watch", "followup", "critique", "review", "fixup", "rereview", "finish")
_DEFAULTS = {
    "player_runner": "claude",
    "player_model": "",
    "reviewer_runner": "claude",
    "reviewer_model": "",
    "watcher_runner": "agy",
    "watcher_model": "",
    "watcher_effort": "high",
    "max_wall_minutes": 120,
    "max_slices": 6,
    "slice_minutes": 20,
}


def options(parser):
    parser.add_argument(
        "--state-dir", type=Path, help="Private sibling by default, outside the campaign"
    )
    for part in ("player", "reviewer", "watcher"):
        choices = ("agy", "cmd", "none") if part == "watcher" else ("claude", "agy", "cmd")
        parser.add_argument(f"--{part}-runner", choices=choices)
        parser.add_argument(f"--{part}-model")
        parser.add_argument(f"--{part}-cmd", default="", help="Trusted command, prompt on stdin")
    parser.add_argument("--watcher-effort", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument(
        "--slice-minutes", type=float, help="Minutes per model invocation (default 20)"
    )
    parser.add_argument("--max-slices", type=int, help="Maximum blind play slices (default 6)")
    parser.add_argument(
        "--max-wall-minutes", type=float, help="Active minutes including resumes (default 120)"
    )
    parser.add_argument("--skip-watch", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--dry-run", action="store_true", help="Check settings without writing or launching agents"
    )


def _runner(args, part):
    cfg = vars(args)
    runner = runners.Runner(
        cfg[part + "_runner"],
        cfg[part + "_model"],
        cfg[part + "_cmd"],
        args.watcher_effort if part == "watcher" else "high",
    )
    if part == "watcher" and runner.name == "none":
        return None
    if runner.command and runner.name != "cmd":
        raise ValueError(f"Use --{part}-runner cmd with --{part}-cmd")
    runner.validate(viewer=part == "watcher")
    return runner


def _configure(args, defaults):
    """Resume the original providers and budgets. Never persist wrapper commands."""
    if not isinstance(defaults, dict) or defaults.keys() != _DEFAULTS.keys():
        raise ValueError("Missing or incomplete autopilot settings")
    if args.skip_watch:
        args.watcher_runner = "none"
    for key, value in defaults.items():
        if getattr(args, key) is None:
            setattr(args, key, value)
    limits = (args.slice_minutes, args.max_slices, args.max_wall_minutes)
    if type(args.max_slices) is not int or any(
        type(n) not in (int, float) or not 0 < n < math.inf for n in limits
    ):
        raise ValueError("Use positive, finite time and slice limits")
    return tuple(_runner(args, part) for part in ("player", "reviewer", "watcher"))


def _identity(camp, meta):
    return {
        "campaign": str(camp),
        "created": meta["created"],
        "program": meta["source"]["program_sha256"],
        "scope": meta["scope"],
        "players": meta["players"],
        "goal": meta["goal"],
    }


def _validate(camp, data, game, requested):
    state.need_current(camp)
    meta = state.load(camp, "campaign", {})
    if (
        data.get("version") != 1
        or data.get("identity") != _identity(camp, meta)
        or data.get("stage") not in _STAGES
        or meta["game"]["repo"] != str(game.repo)
        or meta["game"]["slug"] != game.slug
        or meta["game"]["app_root"] != str(game.app_root)
        or meta["source"]["program_sha256"] != program_hash(game)
    ):
        raise ValueError("Autopilot state, campaign or game build mismatch")
    if (
        type(data.get("slices")) is not int
        or data["slices"] < 0
        or type(data.get("elapsed")) not in (float, int)
        or not 0 <= data["elapsed"] < math.inf
        or not isinstance(data.get("history"), list)
        or not isinstance(data.get("canaries"), dict)
        or not isinstance(data.get("request"), dict)
        or not isinstance(data.get("result", {}), dict)
    ):
        raise ValueError("Invalid autopilot checkpoint")
    if any(value is not None and value != data["request"].get(k) for k, value in requested.items()):
        raise ValueError("Resume the original scope, player count and goal or omit them")


def run(args, target, out, *, games_root, slug, build_dir, build, **request):
    if not out or build:
        raise ValueError("Provide --out and a playable build for autopilot")
    location = {"games_root": games_root, "slug": slug, "build_dir": build_dir}
    game = load_game(target, **location)
    camp, external = paths.resolve_paths(game, out, args.state_dir)
    if bool((camp / "campaign.json").exists()) != args.resume:
        raise ValueError(
            "Use --resume with an existing autopilot campaign or start in a new directory"
        )
    if not args.resume:
        actors = _configure(args, _DEFAULTS)
        mode, _ = scope.select(**{k: v for k, v in request.items() if k not in ("goal", "players")})
        roster.parse(request["players"], game)

    def preview(mode, actors, stage):
        player, reviewer, watcher = actors
        return {
            "dry_run": True,
            "scope": mode,
            "stage": stage,
            "campaign": str(camp),
            "state_dir": str(external),
            "player": player.label,
            "reviewer": reviewer.label,
            "watcher": watcher.label if watcher else None,
        }

    if args.dry_run and not args.resume:
        if external.exists() and any(external.iterdir()):
            raise ValueError("Choose an empty state directory")
        return preview(mode, actors, "init")
    with paths.locked(external, resume=args.resume) as data:
        if data is not None:
            _validate(camp, data, game, request)
            if data["stage"] == "finish" and data.get("result", {}).get("done") is False:
                if args.dry_run:
                    return {"dry_run": True, "campaign": str(camp), "stage": "finish"}
                raise ValueError("Review rounds finished. Use campaign next for remaining work")
            if not args.dry_run and data.get("result", {}).get("done"):
                if (
                    not briefing.gate(camp)["done"]
                    or state.load(camp, "campaign", {})["phase"] != "done"
                ):
                    raise ValueError(
                        "Campaign changed after completion. Check campaign next for outstanding work"
                    )
                return data["result"]
            actors = _configure(args, data.get("settings"))
            if args.dry_run:
                return preview(data["identity"]["scope"], actors, data["stage"])
            # An interruption at the next finish checkpoint must not pick up
            # the previous run's partial report as the final result.
            data.pop("result", None)
        else:
            campaign.init_campaign(target, camp, **location, **request)
            meta = state.load(camp, "campaign", {})
            data = {
                "version": 1,
                "identity": _identity(camp, meta),
                "request": request,
                "stage": "blind_play",
                "slices": 0,
                "elapsed": 0,
                "canaries": {},
                "history": [],
                "watch": "pending",
            }
        data["settings"] = {k: getattr(args, k) for k in _DEFAULTS}
        paths.save(external, data)
        return _Pilot(args, camp, external, data, *actors).drive()


class _Pilot:
    def __init__(self, args, camp, external, data, player, reviewer, watcher):
        self.args, self.camp, self.external, self.data = args, camp, external, data
        self.player, self.reviewer, self.watcher = player, reviewer, watcher
        self.start = time.monotonic() - data["elapsed"]
        self.deadline = self.start + 60 * args.max_wall_minutes
        self.cleanup_failed = False

    def stop_sessions(self):
        # Do not repeat a lengthy shutdown wait as the exception unwinds.
        self.cleanup_failed = True
        autopilot_cleanup.stop_sessions(self.camp)
        self.cleanup_failed = False

    def save(self, stage=None):
        if stage:
            self.data["stage"] = stage
        self.data["elapsed"] = round(time.monotonic() - self.start, 3)
        paths.save(self.external, self.data)

    def invoke(self, stage, runner, folder, prompt, role=None):
        remaining = min(60 * self.args.slice_minutes, self.deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("Wall budget exhausted")
        log = paths.stage_log(self.external, stage)
        opts = (
            {"campaign": self.camp, "role": role, "telemetry": self.external / "telemetry.jsonl"}
            if role
            else {}
        )
        if role:
            prompt = (
                f"Budget for this slice is {remaining:.0f} seconds. Save progress early.\n" + prompt
            )
        try:
            result = runners.run(
                runner, cwd=folder, log=log, timeout=remaining, prompt=prompt, **opts
            )
            self.data["history"].append(dict(stage=stage, runner=runner.label, **asdict(result)))
            self.save()
            if (
                stage != "blind_play"
                and result.summary == "timed out"
                and time.monotonic() >= self.deadline
            ):
                raise TimeoutError("Wall budget exhausted")
            return result
        finally:
            if role:
                self.stop_sessions()

    def actor(self, stage, packet=""):
        review = stage in ("review", "rereview")
        role = (
            "reviewer"
            if review
            else ("blind-player" if stage in ("blind_play", "followup") else "player")
        )
        actor = self.reviewer if review else self.player
        if not review:
            self.data.setdefault("players_used", {})[actor.label] = [actor.name, actor.model]
        prompt = autopilot_briefs.prompt(
            stage,
            self.camp,
            reviewer=self.reviewer.label,
            relation=self.relation(self.reviewer),
            packet=packet,
        )
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="play-") as folder:
            return self.invoke(stage, actor, Path(folder), prompt, role)

    def relation(self, other):
        players = self.data.get("players_used", {}).values()
        for name, model in players or [(self.player.name, self.player.model)]:
            if model and model == other.model or name == other.name and not (model and other.model):
                return "fresh-agent"
        return "other-model"

    def watch(self):
        # A submit may have committed just before interruption. Reuse that pass.
        ledger = state.load(self.camp, "watch", {})
        passes = ledger.get("passes", [])
        start = self.data.setdefault("watch_start", len(passes))
        for item in passes[start:]:
            if item["status"] == "submitted":
                count = sum(r["pass_id"] == item["id"] for r in ledger["observations"])
                self.data["watch"] = f"submitted {count} observations"
                return "followup" if count else "critique"
        self.save()
        viewer = self.watcher
        if not viewer:
            self.data["watch"] = "disabled"
            return "critique"

        def view(folder, prompt):
            result = self.invoke(part, viewer, folder, prompt)
            if not result.ok:
                raise RuntimeError(result.summary)

        cache = self.data["canaries"]
        key = f"{viewer.label}/{viewer.effort}"
        if viewer.name == "cmd":
            key += "/" + hashlib.sha256(viewer.command.encode()).hexdigest()
        part = "canary"
        try:
            if key not in cache:
                cache[key] = film.calibrate(view)
                self.save()
            if not cache[key]["ok"]:
                self.data["watch"] = "skipped (calibration failed)"
                return "critique"
            part = "watch"
            result = film.watch(
                self.camp, view, viewer=viewer.label, relation=self.relation(viewer)
            )
            self.data["watch"] = f"submitted {len(result['observations'])} observations"
            return "followup" if result["observations"] else "critique"
        except TimeoutError:
            raise
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            cache.setdefault(key, {"ok": False})
            self.data["watch"] = f"skipped ({part} failed: {exc})"
            return "critique"

    def review(self, stage):
        # A verdict can reopen a goal and invalidate the last pending claim
        # immediately before an interrupt. Check the ledger even without a packet.
        key = stage + "_start"
        start = self.data.setdefault(key, len(state.load(self.camp, "reviews", [])))
        self.save()
        rows = state.load(self.camp, "reviews", [])[start:]

        def pending():
            return any(
                verdicts.standing(item, rows) is None for item in verdicts.waiting(self.camp)
            )

        if pending():
            packet = verdicts.packet(self.camp)["packet"]
            result = self.actor(stage, Path(packet).read_text(encoding="utf-8"))
            if not result.ok:
                return None
            rows = state.load(self.camp, "reviews", [])[start:]
            if pending():
                return None
        if stage == "review":
            parts = briefing.gate(self.camp)["by_part"]
            # Use the single repair round for unfinished objectives too, even
            # when the reviewer agreed with every completed claim.
            if any(value for key, value in parts.items() if key != "review") or any(
                r["relation"] != "self"
                and (
                    r["verdict"] == "unclear"
                    or r["item"].startswith("G")
                    and r["verdict"] == "refuted"
                )
                for r in rows
            ):
                return "fixup"
        return "finish"

    def drive(self):
        reason = "Autopilot reached the end of its review and repair budget"
        try:
            self.stop_sessions()
            stopped = state.load(self.camp, "campaign", {}).get("stopped")
            if stopped and self.data["stage"] != "finish" and time.monotonic() < self.deadline:
                resume._clear_stop(self.camp, stopped)
            while (stage := self.data["stage"]) != "finish":
                if time.monotonic() >= self.deadline:
                    reason = "Autopilot wall budget exhausted"
                    break
                if stage == "blind_play":
                    meta = state.load(self.camp, "campaign", {})
                    if state.blind_ended(self.camp, meta):
                        self.save("critique")
                        continue
                    parts = briefing.gate(self.camp)["by_part"]
                    if (parts["play"] or parts["impressions"]) and self.data[
                        "slices"
                    ] < self.args.max_slices:
                        result = self.actor(stage)
                        if (
                            not result.ok
                            and result.exit_code is None
                            and result.summary != "timed out"
                        ):
                            reason = f"Unable to launch the player ({result.summary})"
                            break
                        self.data["slices"] += 1
                        self.save()
                        continue
                    try:
                        campaign._check_phase(self.camp, meta, "critique")
                    except ValueError as exc:
                        reason = f"Blind play incomplete. {exc}"
                        break
                    self.save("watch")
                elif stage == "watch":
                    self.save(self.watch())
                elif stage in ("review", "rereview"):
                    next_stage = self.review(stage)
                    if not next_stage:
                        reason = f"Autopilot {stage} incomplete. Resume to check pending claims"
                        break
                    self.save(next_stage)
                else:
                    if stage == "critique":
                        try:
                            campaign.update_notebook(self.camp, phase="critique")
                        except ValueError as exc:
                            reason = str(exc)
                            meta = state.load(self.camp, "campaign", {})
                            if not state.blind_ended(self.camp, meta):
                                self.data.pop("watch_start", None)
                                self.save("blind_play")
                            break
                    result = self.actor(stage)
                    if not result.ok:
                        reason = f"Autopilot {stage} failed ({result.summary}). Resume to continue"
                        break
                    self.save(
                        {"followup": "critique", "critique": "review", "fixup": "rereview"}[stage]
                    )
        except TimeoutError:
            reason = "Autopilot wall budget exhausted"
        finally:
            try:
                if not self.cleanup_failed:
                    self.stop_sessions()
            finally:
                self.save()
        status = briefing.gate(self.camp)
        if status["done"]:
            campaign.update_notebook(self.camp, phase="done")
        elif status["missing"]:
            briefing.end_early(self.camp, reason)
        report = campaign_report.render_campaign(self.camp)
        result = {
            "campaign": str(self.camp),
            "state_dir": str(self.external),
            "watch": self.data["watch"],
            "done": status["done"],
            "missing": status["missing"],
            "slices": self.data["slices"],
            "summary_md": report["summary_md"],
            "index_html": report["index_html"],
            "failures": [r["stage"] for r in self.data["history"] if not r["ok"]],
        }
        self.data["result"] = result
        self.save()
        return result
