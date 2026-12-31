import json

import pytest

from playtester.analysis import aggregate, analyze, divergence
from playtester.anchors import detect, resolve, teach
from playtester.comparison import QUESTIONS, check_summary, compare, reconcile, vote_summary
from playtester.report import index, render
from playtester.review import load_review, load_trace, sample_indices, validate_review
from playtester.sweep import vary


def test_js_distance_is_descriptive():
    assert divergence([], ["a"]) is None
    assert divergence(["a", "b"], ["b", "a"]) == 0
    assert divergence(["a", "a"], ["b", "b"]) == 1
    assert divergence(["x", "a"], ["x", "b"]) == 0.5


def test_dont_count_setup_or_infer_emotion_from_inputs(trial_factory):
    folder = trial_factory()
    t = load_trace(folder)
    audit = resolve(folder, t)
    assert analyze(t)["variation_bits"] is None
    stats = analyze(t, audit)
    assert stats["active_chords"] == 6
    assert stats["variation_bits"] == 0
    assert stats["repeated_after_release"] == list(range(4, 9))
    t["frames"][3]["stage_before"] = "menu"
    assert analyze(t, audit)["variation_bits"] is None
    for r in t["frames"][1:]:
        r["input"] = "right:30"
    assert not analyze(t, audit)["repeated_after_release"]


def test_frames_sampling_and_evidence_guard(trial_factory, read):
    folder = trial_factory(total=26)
    t = load_trace(folder)
    assert len(sample_indices(t, 6)) == 6
    assert {0, 1, 25} <= set(sample_indices(t, 6))
    review = read(folder / "review.json")
    data = {k: review[k] for k in ("checks", "fun", "usability", "difficulty")}
    data["fun"]["frames"] = [22]
    with pytest.raises(ValueError, match="did not see"):
        validate_review(data, t["game"]["checks"], [1, 2, 3, 5])
    data["fun"]["frames"] = []
    quiet = validate_review(data, t["game"]["checks"], [1, 2, 3, 5, 25])
    assert quiet["fun"]["observation"] == "Insufficient evidence."
    t["budget"] = 31
    with pytest.raises(ValueError, match="does not match"):
        load_review(folder, t)


def test_known_visual_evidence_and_disagreement(tmp_path, trial_factory, read):
    source = trial_factory("source")
    other = trial_factory("other")
    t = load_trace(other)
    t["seed"] = 17
    assert not detect(other, t, tmp_path)
    teach(source, "start", 2, [0, 0, 100, 60], "seen", "Blue lights.", base=tmp_path)
    matches = detect(other, t, tmp_path)
    assert matches["start"]["frame"] == 2 and matches["start"]["origin"] == "match"
    with pytest.raises(ValueError, match="final frame"):
        teach(source, "water", 3, [190, 40, 300, 95], "missed", "Try again.", base=tmp_path)
    with pytest.raises(ValueError, match="contrast"):
        teach(source, "water", 7, [400, 200, 650, 240], "seen", "Empty wall.", base=tmp_path)
    teach(source, "water", 8, [190, 40, 260, 95], "missed", "Closed gate.", base=tmp_path)
    review = read(source / "review.json")
    review["checks"]["water"]["result"] = "seen"
    (source / "review.json").write_text(json.dumps(review))
    resolved = resolve(source, load_trace(source), tmp_path)
    assert resolved["checks"]["water"]["result"] == "unknown"
    assert resolved["checks"]["water"]["visual_result"] == "missed"
    assert resolved["conflicts"] == ["water"]
    assert read(source / "review.json")["checks"]["water"]["result"] == "seen"


def test_interrupted_and_missing_do_not_count_as_misses(trial_factory):
    folder = trial_factory()
    t = load_trace(folder)
    r = resolve(folder, t)
    result = aggregate(
        [(t, r), ({**t, "state": "interrupted"}, r), (t, None), ({**t, "mode": "guided"}, r)]
    )
    assert len(result) == 2
    first = result[0]
    assert first["interrupted"] == first["unreviewed"] == 1
    assert first["checks"]["start"] == {"seen": 1, "missed": 0, "unknown": 0}
    assert first["checks"]["water"]["unknown"] == 1


def test_sweep_changes_exactly_one_hold(trial_factory):
    t = load_trace(trial_factory())
    varied = vary(t, 4, 36)
    assert varied["frames"][4]["input"] == "right:36:10"
    assert t["frames"][4]["input"] == "right:20:10"
    assert [i for i in range(9) if t["frames"][i] != varied["frames"][i]] == [4]
    with pytest.raises(ValueError):
        vary(t, 0, 3)
    t["frames"][3]["input"] = "wait:10"
    with pytest.raises(ValueError):
        vary(t, 3, 50)


def result(choice):
    return {k: {"choice": choice, "a": 2, "b": 3, "reason": "Synthetic test"} for k in QUESTIONS}


def test_position_bias_and_no_gameplay():
    stable = reconcile(result("A"), result("B"))
    assert stable["fun"]["prediction"] == "A"
    assert stable["fun"]["reversed"]["a"] == 3
    assert reconcile(result("A"), result("A"))["fun"]["prediction"] == "unknown"
    assert reconcile(result("A"), result("B"), False)["difficulty"]["prediction"] == "unknown"
    assert reconcile(result("B"), result("A"), False)["usability"]["prediction"] == "B"


def test_counterbalanced_pair_with_no_action_after_countdown(trial_factory, tmp_path, read):
    class Reviewer:
        model = "synthetic"
        votes = iter(["A", "B"])

        def ask(self, *args, **kwargs):
            return result(next(self.votes))

    a, b = trial_factory("countdown", total=4), trial_factory("active", total=4)
    review = read(a / "review.json")
    review["checks"]["start"]["frame"] = 3
    (a / "review.json").write_text(json.dumps(review))
    pair = compare(a, b, tmp_path / "pair", Reviewer(), sample=4)
    assert pair["dimensions"]["fun"]["prediction"] == "unknown"
    assert pair["dimensions"]["difficulty"]["prediction"] == "unknown"
    assert pair["dimensions"]["usability"]["prediction"] == "A"
    assert any("confirmed start" in note for note in pair["warnings"])


def test_pair_blinding_and_independent_responses(trial_factory, tmp_path):
    class Reviewer:
        model = "synthetic"

        def __init__(self):
            self.prompts = []

        def ask(self, system, task, images, *args, **kwargs):
            assert "SecretName" not in system + task
            self.prompts.append(images[0][1])
            return result("A" if len(self.prompts) == 1 else "B")

    a = trial_factory("SecretName")
    b = trial_factory("second")
    reviewer = Reviewer()
    out = tmp_path / "study"
    compare(a, b, out, reviewer, sample=9)
    assert reviewer.prompts == [a / "screens/000.jpg", b / "screens/000.jpg"]
    assert vote_summary(out)["dimensions"]["fun"]["agreement"] is None
    with (out / "votes.csv").open("a") as f:
        f.write("AB,A,A,B,A\nBA,B,tie,neither,B\nBA,neither,B,A,tie\n")
    counts = vote_summary(out)
    assert counts["order"] == {"AB": 1, "BA": 2}
    assert counts["dimensions"]["fun"]["agreement"] == 0.5
    assert counts["dimensions"]["fun"]["clear_votes"] == 2
    with pytest.raises(ValueError, match="fresh"):
        compare(a, b, out, reviewer)
    with (out / "votes.csv").open("a") as f:
        f.write("??,A,B,tie,AB\n")
    with pytest.raises(ValueError, match="line 5"):
        vote_summary(out)


def test_human_observations_are_preserved_and_separate(trial_factory, tmp_path):
    directory = trial_factory()
    render(directory)
    assert check_summary(directory)["start"]["agreement"] is None
    with (directory / "observations.csv").open("a") as f:
        f.write("seen,missed\nassisted,seen\nunseen,seen\nmissed,missed\n")
    index(tmp_path)
    summary = check_summary(directory)
    assert summary["start"]["people"] == 4 and summary["start"]["agreement"] == 0.5
    assert summary["water"]["agreement"] is None
    html = (directory / "report.html").read_text()
    assert "&lt;unsafe&gt;" in html and "<unsafe>" not in html
    assert 'href="screens/002.jpg"' in html
    assert "trial/report.html" in (tmp_path / "index.html").read_text()


def test_unreviewed_workflow(trial_factory):
    folder = trial_factory(with_review=False)
    trace, review = render(folder)
    assert review is None
    assert trace["state"] == "complete"
    assert "No qualitative review" in (folder / "report.html").read_text()


def test_passive_control_is_for_event_detection_only(trial_factory, tmp_path):
    idle = trial_factory("passive", source="idle")
    active = trial_factory("route", source="route")
    _, review = render(idle)
    assert review["checks"]["start"]["result"] == "seen"
    assert "Experience judgments are withheld" in (idle / "report.html").read_text()
    with pytest.raises(ValueError, match="Idle controls"):
        compare(idle, active, tmp_path / "pair", None)
