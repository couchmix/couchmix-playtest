"""A probe records a specific test and the evidence that a reviewer can recheck."""

import pytest

from playtester import attempts, scope, state, stress
from playtester.campaign import init_campaign
from playtester.session import write_json


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    directory = tmp_path / "camp"
    init_campaign(game.repo, directory)
    trial_factory("camp/sessions/test", total=16, source="live", with_review=False)
    return directory


def change_trace(camp, *, frame=None, **changes):
    trace = state.read_trace(camp, "test")
    row = trace if frame is None else trace["frames"][frame]
    row.update(changes)
    write_json(camp / "sessions/test/trace.json", trace)


def attempt(camp, start=2, outcome="win", **kwargs):
    return attempts.add(
        camp, "Course", outcome, "test", start, start + 4, approach="Repeat one move", **kwargs
    )["attempt"]


def probe(camp, axis, **kwargs):
    return stress.add(camp, axis, what="Held  one input ", result="  Turned back ", **kwargs)[
        "probe"
    ]


def shortcut(camp, start=2, end=4):
    return probe(camp, "shortcut", sessions=["sessions/test"], starts=[start], ends=[end])


def test_console_return_can_start_a_span_without_counting_as_play(camp):
    change_trace(camp, frame=2, source="lifecycle", input="wait:12")
    with pytest.raises(ValueError, match="Start at"):
        shortcut(camp)
    change_trace(camp, frame=2, lifecycle={"op": "disconnect", "pad": 1})
    change_trace(
        camp, frame=4, source="lifecycle", lifecycle={"op": "reconnect", "pad": 1}, input="wait:12"
    )
    with pytest.raises(ValueError, match="End the probe"):
        shortcut(camp)
    with pytest.raises(ValueError, match="2 live gameplay"):
        shortcut(camp, 2, 3)
    with pytest.raises(ValueError, match="2 live gameplay"):
        shortcut(camp, 3, 5)
    assert shortcut(camp, 2, 5)["spans"] == [{"session": "test", "start": 2, "end": 5}]


def test_ledger_accepts_assisted_tries_and_independent_shortcuts(camp):
    assert stress.listing(camp)["missing"] == list(stress.AXES)
    change_trace(camp, snapshot="mid-course")
    assert attempt(camp)["assisted"]
    lazy = probe(camp, "lazy", attempts=["a01"])
    assert (
        lazy["id"] == "S01" and lazy["what"] == "Held one input" and lazy["result"] == "Turned back"
    )
    assert lazy["spans"] == [{"session": "test", "start": 2, "end": 6, "attempt": "A01"}]
    assert attempts.assess(camp)[0]["finished"] == 0
    change_trace(camp, frame=7, source="branch")
    bypass = shortcut(camp, 7, 9)
    assert bypass["spans"] == [{"session": "test", "start": 7, "end": 9}]
    assert len(state.load(camp, "attempts", [])) == 1
    with pytest.raises(ValueError, match="progression"):
        stress.validated(camp)
    reason = "Every run has the same tools"
    absent = stress.absent(camp, "progression", reason)["probe"]
    assert absent["id"] == "S03" and absent["absent"] == reason
    assert stress.validated(camp) == [lazy, bypass, absent]
    assert stress.listing(camp)["missing"] == []


@pytest.mark.parametrize(
    ("outcome", "info"), [("score", {"score": 0}), ("loss", {"cause": "Missed a jump"})]
)
def test_lazy_accepts_real_outcomes_including_zero(camp, outcome, info):
    attempt(camp, outcome=outcome, **info)
    assert probe(camp, "lazy", attempts=["A01"])["axis"] == "lazy"


def test_lazy_requires_one_completed_try_and_cannot_relabel_a_span(camp):
    with pytest.raises(ValueError, match="completed"):
        probe(camp, "lazy", sessions=["test"], starts=[2], ends=[4])
    with pytest.raises(ValueError, match="Unknown attempt"):
        probe(camp, "lazy", attempts=["A01"])
    attempt(camp, outcome="abandoned")
    with pytest.raises(ValueError, match="win, loss or score"):
        probe(camp, "lazy", attempts=["A01"])
    with pytest.raises(ValueError, match="Choose"):
        probe(camp, "shortcut", attempts=["A01"], sessions=["test"], starts=[6], ends=[8])
    attempt(camp, start=6)
    with pytest.raises(ValueError, match="one"):
        probe(camp, "lazy", attempts=["A01", "A02"])
    assert stress.listing(camp)["probes"] == []
    assert probe(camp, "shortcut", attempts=["A02"])["spans"][0]["attempt"] == "A02"


@pytest.mark.parametrize(
    ("start", "end", "changes", "message"),
    [
        (-1, 3, {}, "0 <= from"),
        (2, 16, {}, "0 <= from"),
        (4, 4, {}, "0 <= from"),
        (2, 3, {}, "2 live gameplay"),
        (0, 3, {}, "2 live gameplay"),
        (2, 5, {"frame": 3, "stage_before": "access"}, "access"),
        (2, 5, {"frame": 3, "source": "branch"}, "after the replay"),
        (2, 5, {"frame": 5, "source": "replay"}, "live frame"),
        (2, 5, {"frame": 2, "sample": {"step": 1}}, "exact picture"),
        (2, 5, {"frame": 5, "sample": {"step": 5}}, "exact picture"),
        (2, 5, {"mode": "manual"}, "live session"),
        (2, 5, {"game": {"slug": "other"}}, "live session"),
    ],
)
def test_unverified_shortcuts_do_not_count(camp, start, end, changes, message):
    change_trace(camp, **changes)
    with pytest.raises(ValueError, match=message):
        shortcut(camp, start, end)
    assert not (camp / "stress.json").exists()


def test_progression_uses_two_distinct_attempts_and_setups(camp):
    attempt(camp)
    attempt(camp, 6)
    ids = ["A01", "A02"]
    with pytest.raises(ValueError, match="Compare two"):
        probe(camp, "progression", attempts=["A01"])
    with pytest.raises(ValueError, match="setup"):
        probe(camp, "progression", attempts=ids)
    with pytest.raises(ValueError, match="distinct"):
        probe(camp, "progression", attempts=ids, setups=["New kit", " NEW  KIT "])
    with pytest.raises(ValueError, match="overlap"):
        probe(camp, "progression", attempts=["A01", "a01"], setups=["A", "B"])
    row = probe(camp, "progression", attempts=ids, setups=["A", "B"])
    assert [(s["attempt"], s["setup"]) for s in row["spans"]] == [("A01", "A"), ("A02", "B")]


def test_progression_can_compare_live_play_without_fabricating_attempts(camp):
    pair = {"sessions": ["test", "sessions/test"], "setups": ["Before", "After"]}
    with pytest.raises(ValueError, match="together"):
        probe(camp, "progression", starts=[2], ends=[5, 9], **pair)
    with pytest.raises(ValueError, match="overlap"):
        probe(camp, "progression", starts=[2, 4], ends=[5, 9], **pair)
    with pytest.raises(ValueError, match="2 live gameplay"):
        probe(camp, "progression", starts=[2, 5], ends=[5, 6], **pair)
    row = probe(camp, "progression", starts=[0, 5], ends=[5, 9], **pair)
    assert [span["start"] for span in row["spans"]] == [0, 5]
    assert not (camp / "attempts.json").exists()


def test_absence_conflicts_and_corrections_keep_an_audit_trail(camp):
    with pytest.raises(ValueError, match="axis"):
        stress.absent(camp, "other", "No choices")
    with pytest.raises(ValueError, match="reason"):
        stress.absent(camp, "lazy", " ")
    stress.absent(camp, "shortcut", "No boundaries")
    with pytest.raises(ValueError, match="S01"):
        shortcut(camp)
    with pytest.raises(ValueError, match="S01"):
        stress.absent(camp, "shortcut", "No boundaries")
    with pytest.raises(ValueError, match="reason"):
        stress.remove(camp, "s01", " ")
    assert stress.remove(camp, "s01", "Found a side path")["removed"] == "S01"
    assert "Found a side path" in state.load(camp, "notebook", {})["notes"][-1]["text"]
    shortcut(camp)
    shortcut(camp, 4, 7)
    with pytest.raises(ValueError, match="Remove"):
        stress.absent(camp, "shortcut", "No boundaries")


def test_revalidates_attempts_and_screenshots_at_closure(camp):
    row = attempt(camp)
    probe(camp, "lazy", attempts=["A01"])
    shortcut(camp, 6, 9)
    stress.absent(camp, "progression", "No choices")
    state.save(camp, "attempts", [])
    with pytest.raises(ValueError, match="Unknown attempt"):
        stress.validated(camp)
    state.save(camp, "attempts", [{**row, "end": 7}])
    with pytest.raises(ValueError, match="no longer matches"):
        stress.validated(camp)
    state.save(camp, "attempts", [row])
    (camp / "sessions/test/screens/009.jpg").unlink()
    with pytest.raises(ValueError, match="Missing screenshot"):
        stress.validated(camp)


def test_closed_goal_protects_ledger_until_reopened(camp):
    shortcut(camp)
    rows = state.active_goals(camp)
    item = next(g for g in rows if g.get("key") == "stress")
    item["status"] = "reached"
    state.save(camp, "goals", rows)
    with pytest.raises(ValueError, match="Reopen"):
        shortcut(camp, 6, 9)
    with pytest.raises(ValueError, match="Reopen"):
        stress.absent(camp, "lazy", "No challenge")
    with pytest.raises(ValueError, match="Reopen"):
        stress.remove(camp, "S01", "Correction")
    assert len(stress.listing(camp)["probes"]) == 1


def test_targeted_probes_invalidate_existing_audit_without_seeding_goals(tmp_path, game):
    folder = tmp_path / "other"
    init_campaign(game.repo, folder, focus=["Choice"])
    before = scope.critique_fingerprint(folder)
    rows = state.active_goals(folder)
    inventory = next(r for r in rows if r.get("key") == "inventory")
    inventory.update(status="reached", critique_fingerprint=before)
    state.save(folder, "goals", rows)
    stress.absent(folder, "lazy", "This is a sandbox")
    assert scope.critique_fingerprint(folder) != before
    rows = state.active_goals(folder)
    assert not scope.summary(rows, folder)["audited"]
    assert not any(r.get("key") == "stress" for r in rows)
