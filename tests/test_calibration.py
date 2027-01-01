import hashlib
import json
from dataclasses import replace

import pytest
from PIL import Image

from playtester.analysis import (
    aggregate,
    analyze,
    condition,
    first_play_action,
    inspect_first,
    opening_cycle,
)
from playtester.anchors import cue_responses, resolve, teach
from playtester.audit import evaluate, tally
from playtester.player import decide
from playtester.report import index, render
from playtester.review import digest, load_review, load_trace
from playtester.session import program_hash, write_json


def test_protocol_two_rejects_modified_images(trial_factory, read):
    directory = trial_factory()
    trace = load_trace(directory)
    trace["protocol"] = 2
    for row in trace["frames"]:
        row["sha256"] = hashlib.sha256((directory / row["file"]).read_bytes()).hexdigest()
    write_json(directory / "trace.json", trace)
    assert load_trace(directory)["protocol"] == 2
    (directory / "screens/002.jpg").write_bytes((directory / "screens/000.jpg").read_bytes())
    with pytest.raises(ValueError, match="Screen 2 has changed"):
        load_trace(directory)


def test_program_id_tracks_script_edits_without_git(game):
    start = program_hash(game)
    script = game.repo / "new.gd"
    script.write_text("extends Node")
    assert program_hash(game) != start
    initial = program_hash(game)
    script.write_text("extends Sprite2D")
    assert program_hash(game) != initial
    web = replace(game, kind="web")
    first = program_hash(web)
    (game.repo / "game.js").write_text("new game")
    assert program_hash(web) != first


def test_groups_do_not_pool_different_routes_replays_or_builds(trial_factory):
    directory = trial_factory()
    t = load_trace(directory)
    assert condition(t) == condition({**t, "seed": 58})
    assert condition(t) != condition({**t, "source": {"revision": "different"}})
    assert condition(t) != condition({**t, "model": "other"})
    assert condition(t) != condition({**t, "protocol": 2})
    unpaused = {**t.get("runtime", {}), "virtual_clock": {"enabled": False}}
    paused = {**unpaused, "virtual_clock": {"enabled": True}}
    assert condition(t) == condition({**t, "runtime": unpaused})
    assert condition(t) != condition({**t, "runtime": paused})
    other = {**t, "game": {**t["game"], "route": ["up:20"]}}
    assert condition(t) == condition(other)  # private route is hidden from first-look agents
    assert condition({**t, "mode": "route"}) != condition({**other, "mode": "route"})
    replay = {**t, "mode": "replay"}
    before = condition(replay)
    replay["frames"][4]["input"] = "up:55"
    assert condition(replay) != before


def test_reference_cases_are_counted_separately(trial_factory, tmp_path):
    directory = trial_factory()
    trial = load_trace(directory)
    teach(directory, "start", 2, [0, 0, 100, 60], "seen", "Light.", base=tmp_path)
    audit = resolve(directory, trial, tmp_path)
    group = aggregate([(trial, audit)])[0]
    assert group["references"] == {"start": 1, "water": 0}
    assert group["checks"]["start"]["seen"] == 0
    assert group["checks"]["water"]["unknown"] == 1


def test_block_claim_without_the_relevant_input(trial_factory, tmp_path, read):
    directory = trial_factory()
    trial = load_trace(directory)
    rules = tmp_path / "fake.rules.json"
    rules.write_text('{"water":["up","left"]}')
    model = read(directory / "review.json")
    model["checks"]["water"]["result"] = "seen"
    write_json(directory / "review.json", model)
    report = resolve(directory, trial, tmp_path)
    assert report["checks"]["water"]["result"] == "unknown"
    assert report["conflicts"] == ["water"]
    assert "No corresponding press" in report["checks"]["water"]["input_conflict"]
    rules.write_text('{"water":["right"]}')
    assert not resolve(directory, trial, tmp_path)["conflicts"]
    assert read(directory / "review.json")["checks"]["water"]["result"] == "seen"


def test_cue_that_only_blocks_inference_at_trial_end(trial_factory, tmp_path, read):
    directory = trial_factory()
    trial = load_trace(directory)
    model = read(directory / "review.json")
    model["checks"]["water"]["result"] = "seen"
    write_json(directory / "review.json", model)
    teach(directory, "water", 8, [190, 40, 260, 95], "unknown", "Same quay.", base=tmp_path)
    result = resolve(directory, trial, tmp_path)
    assert result["checks"]["water"]["result"] == "unknown"
    assert result["checks"]["water"]["frame"] == 8
    assert result["conflicts"] == ["water"]


def test_no_visible_gameplay_withholds_experience_notes(trial_factory, read):
    directory = trial_factory()
    model = read(directory / "review.json")
    model["checks"]["start"]["result"] = "unknown"
    write_json(directory / "review.json", model)
    trial, report = render(directory)
    assert report["fun"]["frames"] == report["difficulty"]["frames"] == []
    assert report["usability"]["frames"]
    assert load_review(directory, trial)["fun"]["frames"]  # untouched source
    assert "Insufficient gameplay evidence" in (directory / "report.html").read_text()


def test_first_play_sample_alone_cannot_support_fun_or_difficulty(trial_factory, read):
    directory = trial_factory(total=4)
    review = read(directory / "review.json")
    review["checks"]["start"]["frame"] = 3
    write_json(directory / "review.json", review)
    trace, audit = render(directory)
    assert first_play_action(trace, audit) is None
    assert audit["fun"]["frames"] == audit["difficulty"]["frames"] == []
    assert audit["usability"]["frames"] == [2, 3]
    assert load_review(directory, trace)["fun"]["frames"] == [2, 3]


def test_only_player_actions_after_start_qualify(trial_factory):
    directory = trial_factory()
    trace = load_trace(directory)
    trace["frames"][3]["source"] = "setup"
    trace["frames"][4]["input"] = "wait:30"
    trace["frames"][5]["stage_before"] = "menu"
    audit = load_review(directory, load_trace(directory))
    assert first_play_action(trace, audit) == 6
    # Even with active play recorded, the citations must reach that part.
    audit["fun"]["frames"] = [2]
    write_json(directory / "review.json", audit)
    _, resolved = render(directory)
    assert resolved["fun"]["frames"] == []
    assert resolved["difficulty"]["frames"] == [2, 3]


def test_opening_cycle_needs_revisited_screens_and_distinct_controls(trial_factory, read):
    directory = trial_factory(total=8, with_review=False)
    trace = load_trace(directory)
    for row in trace["frames"][1:]:
        row["stage_before"] = "menu"
        row["input"] = "right:20:10" if row["id"] % 2 else "left:20:10"
    assert opening_cycle(directory, trace, None) is None  # practically unchanged
    for row in trace["frames"][1:]:
        fill = "navy" if row["id"] % 2 else "white"
        Image.new("RGB", (960, 540), fill).save(directory / row["file"])
    write_json(directory / "trace.json", trace)
    render(directory)
    stats = read(directory / "summary.json")["measurements"]
    assert stats["opening_cycle"]["frames"] == list(range(1, 8))
    assert stats["inspect_first"]["frame"] == 1
    assert "Two opening screens revisited" in (directory / "report.html").read_text()
    assert opening_cycle(directory, trace, 6) is None  # only five decisions before play
    assert opening_cycle(directory, trace, 7)["frames"] == list(range(1, 7))
    trace["frames"][3]["stage_before"] = "play"
    assert opening_cycle(directory, trace, None) is None
    trace["frames"][3]["stage_before"] = "menu"
    trace["frames"][3]["input"] = "wait:30"
    assert opening_cycle(directory, trace, None) is None
    for row in trace["frames"][1:]:
        row["input"] = "right:30"
    assert opening_cycle(directory, trace, None) is None


def test_prompt_precedes_routine_confirmation_taps_in_inspection_queue(trial_factory):
    trace = load_trace(trial_factory())
    stats = analyze(trace, {"checks": {"start": {"result": "seen", "frame": 4}}})
    assert inspect_first(trace, None, stats)["reason"] == "Repeated input before play"
    stats["visible_prompts"] = {
        "gate": {
            "last": 5,
            "evidence": "A gate says press X.",
            "command": {"source": "discover", "includes_expected": False, "input": "right:20"},
        }
    }
    item = inspect_first(trace, None, stats)
    assert item["reason"] == "First input at a prompt" and item["frame"] == 5


def test_prevent_fake_sample_references(trial_factory, read):
    directory = trial_factory()
    review = read(directory / "review.json")
    review["sample"].append(912)
    write_json(directory / "review.json", review)
    with pytest.raises(ValueError, match="unavailable"):
        load_review(directory, load_trace(directory))


def test_first_keyed_action_and_prior_hold(trial_factory):
    directory = trial_factory()
    trial, report = render(directory)
    trial["frames"][3]["input"] = "wait:10"
    assert analyze(trial, report)["responses"]["start"]["frame"] == 4
    trial["frames"][3]["input"] = "right:12"
    trial["frames"][2]["input"] = "right:40"
    response = analyze(trial, report)["responses"]["start"]
    assert response["continued_hold"] and response["input"] == "right:12"


def test_loop_advice_does_not_disclose_the_correct_button(game, tmp_path):
    class Client:
        def ask(self, system, task, *args, **kwargs):
            assert "two-action cycle" in task
            assert game.controls not in system
            assert "Blue lights" not in system + task
            return {"stage": "menu", "keys": ["space"], "hold": 5, "rest": 45, "cue": "Start"}

    history = [{"input": x} for x in ("left:5:45", "right:5:45") * 2]
    assert decide(Client(), game, history, tmp_path / "1.jpg", False)[0].keys == ("space",)


def test_tally_reports_false_alarms_and_abstentions():
    counts = tally(
        [
            ("seen", "seen"),
            ("seen", "unknown"),
            ("seen", "missed"),
            ("missed", "seen"),
            ("missed", "missed"),
            ("missed", "unknown"),
        ]
    )
    assert counts["precision"] == 0.5
    assert counts["recall"] == 0.333
    assert counts["coverage"] == 0.667
    assert tally([])["precision"] is tally([])["recall"] is None


def test_blind_recording_labels_are_distinct_from_preferences(trial_factory, tmp_path):
    folder = trial_factory()
    index(tmp_path)
    html = (folder / "blind.html").read_text()
    assert 'id="labels"' in html and "First light." not in html
    assert "Visible" not in html and "Current &lt;test&gt;" not in html
    assert "synthetic unit test" not in html
    (folder / "observations.csv").write_text("start,water\nmissed,seen\n")
    assert evaluate(tmp_path)["trials"] == 0
    reference = digest(load_trace(folder))
    (folder / "labels.csv").write_text(
        f"trace,check,result,frame\n{reference},start,seen,2\n{reference},water,missed,8\n"
    )
    result = evaluate(folder)
    assert result["by_event"]["fake/start"]["resolved"]["precision"] == 1
    assert result["by_event"]["fake/water"]["resolved"]["abstained_on_missed"] == 1
    assert len(result["evidence"]) == 2
    assert json.loads((folder / "audit.json").read_text()) == result
    (folder / "labels.csv").write_text("trace,check,result,frame\nold,start,seen,4\n")
    with pytest.raises(ValueError, match="stale"):
        evaluate(folder)


def test_prompt_requires_visible_opportunity_and_next_key(trial_factory, tmp_path):
    folder = trial_factory(with_review=False)
    t = load_trace(folder)
    teach(folder, "sign", 2, [0, 0, 100, 60], "cue", "Press up", base=tmp_path, expected=["up"])
    t["frames"][3]["input"] = "wait:10"
    found = cue_responses(folder, t, tmp_path)
    assert found["sign"]["first"] == 2
    assert found["sign"]["last"] == 3
    assert found["sign"]["command"]["frame"] == 4
    assert not found["sign"]["command"]["includes_expected"]
    stats = analyze(t)
    stats["visible_prompts"] = found
    moment = inspect_first(t, None, stats)
    assert moment["frame"] == 3 and "right:20:10" in moment["detail"]
    t["frames"][4]["input"] = "up:20"
    assert cue_responses(folder, t, tmp_path)["sign"]["command"]["includes_expected"]
    # A control from a later screen cannot be attributed to a vanished cue.
    (folder / "screens/003.jpg").write_bytes((folder / "screens/000.jpg").read_bytes())
    assert cue_responses(folder, t, tmp_path)["sign"]["command"] is None
    with pytest.raises(ValueError, match="expected"):
        teach(folder, "sign", 2, [0, 0, 100, 60], "cue", "Press up", base=tmp_path, expected=["q"])


def test_menu_only_review_queue_links_to_last_sample(trial_factory, tmp_path, read):
    trial = trial_factory()
    review = read(trial / "review.json")
    review["checks"]["start"]["result"] = "unknown"
    write_json(trial / "review.json", review)
    index(tmp_path)
    assert "trial/report.html#frame-8" in (tmp_path / "index.html").read_text()
    assert "Opening sequence" in (tmp_path / "index.html").read_text()


def test_absent_attempt_suppresses_missed_claim(trial_factory, tmp_path, read):
    directory = trial_factory()
    (tmp_path / "fake.rules.json").write_text('{"water":["up","left"]}')
    model = read(directory / "review.json")
    model["checks"]["water"]["result"] = "missed"
    write_json(directory / "review.json", model)
    report = resolve(directory, load_trace(directory), tmp_path)
    assert report["checks"]["water"]["result"] == "unknown"
    assert report["conflicts"] == ["water"]


def test_counterbalanced_comparison_sees_both_sides_of_changed_move(trial_factory):
    from copy import deepcopy

    from playtester.comparison import paired_indices

    a = load_trace(trial_factory(total=25))
    b = deepcopy(a)
    b["frames"][7]["input"] = "up:20:10"
    chosen = paired_indices(a, b, 5)
    assert chosen == {"A": [0, 6, 7, 8, 24], "B": [0, 6, 7, 8, 24]}
    assert paired_indices(b, a, 5) == chosen


def test_presentation_seed_is_fixed_only_when_requested(monkeypatch):
    from playtester.vision import Vision

    seeds = []

    def prediction(system, parts, schema, limit, seed):
        seeds.append(seed)
        return '{"ok":true}'

    client = Vision(seed=51)
    monkeypatch.setattr(client, "_native", prediction)
    for fixed in (True, True, False, False):
        assert client.ask("", "", [], {"properties": {"ok": {}}}, fixed_seed=fixed) == {"ok": True}
    assert seeds == [51, 51, 53, 54]


def test_replacement_archives_the_original_and_prioritizes_event(trial_factory, read, monkeypatch):
    from playtester import anchors
    from playtester.review import review

    path = trial_factory(total=22)
    original = read(path / "review.json")
    monkeypatch.setattr(
        anchors, "detect", lambda *args: {"start": {"frame": 2}, "water": {"frame": 5}}
    )
    monkeypatch.setattr(
        anchors, "cue_responses", lambda *args: {"gate": {"last": 8, "command": {"frame": 9}}}
    )

    class Client:
        model = "independent-test"
        seed = 817

        def ask(self, system, task, screens, *a, **kwargs):
            assert all("Visible <unsafe>" not in s[0] for s in screens)
            assert "First light" not in system + task
            result = {key: original[key] for key in ("checks", "usability", "fun", "difficulty")}
            for key in ("usability", "fun", "difficulty"):
                result[key] = {**result[key], "frames": [2, 5]}
            result["frustration"] = dict(result["difficulty"])
            return result

    with pytest.raises(ValueError, match="exists"):
        review(path, Client(), sample=8)
    new = review(path, Client(), sample=8, replace=True)
    assert {2, 5, 8, 9} <= set(new["sample"])
    assert read(next((path / "history").glob("*.json"))) == original
    assert new["model"] == "independent-test"


def test_sweep_checks_extra_input_changes(trial_factory, tmp_path):
    from playtester.report import check_sweep

    a = load_trace(trial_factory("a", source="replay"))
    b = load_trace(trial_factory("b", source="replay"))
    spec = {"kind": "commands", "move": 4, "trials": [{"path": "a"}, {"path": "b"}]}
    b["frames"][4]["input"] = "up:28:2"
    checks = check_sweep(tmp_path, spec, {"a": a, "b": b})
    assert checks["matched_commands"] and checks["identical_preceding_images"]
    b["frames"][5]["input"] = "left:12:10"
    b["source"] = {"revision": "other"}
    checks = check_sweep(tmp_path, spec, {"a": a, "b": b})
    assert not checks["matched_commands"] and not checks["matched_build_fingerprints"]


def test_quiet_hold_is_a_moment_to_inspect_not_a_repeated_press(trial_factory):
    trial = trial_factory()
    t = load_trace(trial)
    audit = resolve(trial, t)
    for i, row in enumerate(t["frames"][3:], 3):
        row["input"] = "right:36"
        row["change"] = 0.0008 if i in (6, 7) else 0.004
    stats = analyze(t, audit)
    assert stats["repeated_after_release"] == []
    moment = inspect_first(t, audit, stats)
    assert moment["frame"] == 6 and "held right" in moment["detail"]
    for row in t["frames"][3:]:
        row["stage_before"] = "menu"
    assert inspect_first(t, audit, analyze(t, audit))["reason"] != "Little change during a hold"
