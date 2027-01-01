"""Rules that keep a campaign going and its report honest, on recorded sessions made up here."""

import json
import multiprocessing
import shutil

import pytest
from PIL import Image

import cli
from playtester import (
    attempts,
    briefing,
    craft,
    goals,
    moments,
    scope,
    state,
    story,
    stress,
    verdicts,
)
from playtester.campaign import (
    add_finding,
    compute_coverage,
    init_campaign,
    update_finding,
    update_notebook,
)
from playtester.campaign_report import render_campaign
from playtester.live import strip_session
from playtester.mcp_server import handle_message

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")


@pytest.fixture
def game(tmp_path):
    repo = tmp_path / "raft"
    (repo / "src").mkdir(parents=True)
    entry = {"title": "Raft", "description": "Float.", "entry": "index.html"}
    (repo / "couchmix.json").write_text(json.dumps({"games": {"raft": entry}}))
    (repo / "index.html").write_text("<!doctype html><canvas></canvas>")
    (repo / "src/talk.ts").write_text(
        "// 'A comment is not dialogue.'\n"
        "import { a } from './A Module That Reads Like Words'\n"
        "say('Otto', 'The river took my hat, and I would like it back.')\n"
        'say("Press [E] to climb aboard the raft.")\n'
        "console.warn('The renderer could not start today.')\n"
        "const path = 'M60 17L65 10V16L62 19H30Z', cls = 'hot deep'\n"
        "const boat = `Row ${count} more strokes to shore.`\n"
        "const item = { name: 'Haymaker', id: 'hay_maker' }\n"
    )
    return repo


@pytest.fixture
def camp(tmp_path, game):
    folder = tmp_path / "camp"
    init_campaign(game, folder)
    return folder


def record(camp, name, moves, *, replayed=0, branch=None, film=False, save_from=None):
    """Write a session of (input, ticks, stage) moves."""
    folder = camp / "sessions" / name
    (folder / "screens").mkdir(parents=True)
    rows, ticks = [], 0
    for i, (text, length, stage) in enumerate([(None, 0, None), *moves]):
        ticks += length
        file = f"screens/{i:03}.jpg"
        Image.new("RGB", (96, 54), (i * 20 % 255, 80, 120)).save(folder / file)
        source = "boot" if i == 0 else "branch" if i <= replayed else "live"
        rows.append({"id": i, "file": file, "source": source, "input": text, "ticks": ticks})
        rows[-1].update(stage_before=stage, change=0.1, dhash=f"{i * 7919:032x}")
    trace = {"game": {"slug": "raft", "title": "Raft"}, "mode": "live", "state": "complete"}
    trace.update(created=f"2026-01-01T00:00:{len(list((camp / 'sessions').iterdir())):02}", frames=rows)
    if branch:
        trace["branched_from"] = {"session": str(camp / "sessions" / branch), "until": replayed}
    if save_from:
        trace["save_from"] = str(camp / "sessions" / save_from)
    (folder / "trace.json").write_text(json.dumps(trace))
    if film:
        (folder / "film").mkdir()
        with (folder / "film/index.jsonl").open("w") as index:
            for n, tick in enumerate(range(0, ticks, 5)):
                Image.new("RGB", (960, 540), (n * 3 % 255, 90, 90)).save(folder / f"film/{n:06}.jpg")
                index.write(json.dumps({"n": n, "tick": tick, "step": 1}) + "\n")
    return folder


def play(n=12, key="ls-right", ticks=60, stage="play"):
    return [(f"{key}:{ticks}", ticks, stage)] * n


def lose(camp, name, start=0, end=3, approach="rush in", challenge="Rapids", **more):
    return attempts.add(
        camp, challenge, "loss", name, start, end, approach=approach, cause="a rock", **more
    )["attempt"]


def win(camp, name, start, end, **more):
    return attempts.add(camp, more.pop("challenge"), "win", name, start, end, approach="swim", **more)["attempt"]


def test_done_is_refused_and_ending_early_leads_the_report(camp):
    with pytest.raises(ValueError, match="Play first"):
        update_notebook(camp, phase="critique")
    with pytest.raises(ValueError, match="G01 is open"):
        update_notebook(camp, phase="done")
    briefing.end_early(camp, "the raft sank")
    summary = render_campaign(camp)
    text = (camp / "summary.md").read_text()
    assert "Stopped early. the raft sank." in summary["headline"]
    assert text.index("Stopped early") < text.index("Full-game coverage")
    assert "Still missing: G01" in text
    # Taking it up again clears the notice.
    update_notebook(camp, phase="deep-explore")
    assert "stopped" not in state.load(camp, "campaign", {})


def test_goals_need_live_evidence_in_order(camp):
    record(camp, "one", play())
    record(camp, "two", play(4), replayed=3, branch="one")
    with pytest.raises(ValueError, match="--at"):
        goals.close(camp, "G01", "reached")
    with pytest.raises(ValueError, match="replayed"):
        goals.close(camp, "G01", "reached", at=["two:2"])
    with pytest.raises(ValueError, match="No recorded session"):
        goals.close(camp, "G01", "reached", at=["../one:2"])
    with pytest.raises(ValueError, match="Close G01 first"):
        goals.close(camp, "G02", "reached", at=["one:5"])
    with pytest.raises(ValueError, match="end-early"):
        goals.close(camp, "G01", "not-applicable", reason="can't be bothered")
    goals.close(camp, "G01", "reached", at=["one:4"])
    with pytest.raises(ValueError, match="later moment"):
        goals.close(camp, "G02", "reached", at=["one:4"])
    goals.close(camp, "G02", "reached", at=["one:9"])
    with pytest.raises(ValueError, match="failure first"):
        goals.close(camp, "G03", "reached", at=["one:9"])
    with pytest.raises(ValueError, match="two different"):
        goals.close(camp, "G04", "reached", at=["one:9"])
    with pytest.raises(ValueError, match="save-from"):
        goals.close(camp, "G05", "reached", at=["one:9"])
    record(camp, "three", play(3), save_from="one")
    goals.close(camp, "G05", "reached", at=["three:1"])


def test_blocked_needs_real_and_different_losses(camp):
    record(camp, "a", play(9))
    record(camp, "b", play(3, "ls-left"))
    for start in (0, 3):
        lose(camp, "a", start, start + 3)
    with pytest.raises(ValueError, match="Fair losses recorded: 2"):
        goals.close(camp, "G03", "blocked", reason="the rapids", challenge="rapids")
    lose(camp, "a", 6, 9, approach="wait first")
    with pytest.raises(ValueError, match="two different ways"):
        goals.close(camp, "G03", "blocked", reason="the rapids", challenge="rapids")
    lose(camp, "b", approach="hug the bank")
    closed = goals.close(camp, "G03", "blocked", reason="the rapids", challenge="rapids")["goal"]
    assert closed["attempts"] == ["A01", "A02", "A03", "A04"]
    with pytest.raises(ValueError, match="Reopen it first"):
        attempts.remove(camp, "A02", "miscounted")


def test_attempt_cannot_end_on_an_image_from_an_earlier_input(camp):
    folder = record(camp, "run", play(6))
    trace = state.load(folder, "trace", {})
    trace["frames"][4]["sample"] = {"step": 3, "tick": 175}
    (folder / "trace.json").write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="earlier image"):
        win(camp, "run", 0, 4, challenge="Rapids")
    assert win(camp, "run", 0, 5, challenge="Rapids")["end"] == 5


def test_attempts_reject_slices_and_count_time_themselves(camp):
    record(camp, "a", play(8))
    with pytest.raises(ValueError, match="Too short to be a real try"):
        lose(camp, "a", 0, 1)
    first = lose(camp, "a", 0, 4, variant={"Character": "Otto"}, hits=2)
    assert first["seconds"] == 4 and first["variant"] == {"character": "Otto"}
    with pytest.raises(ValueError, match="Overlaps A01"):
        lose(camp, "a", 3, 6)
    lose(camp, "a", 4, 6)
    part = attempts.assess(camp, "rapids")[0]
    assert part["verdict"] == "Not assessed (2 of 3 tries)" and part["causes"] == {"a rock": 2}


def test_a_bonus_room_inside_a_level_is_its_own_try(camp):
    record(camp, "a", play(12))
    lose(camp, "a", 3, 6, challenge="1-B")
    outer = lose(camp, "a", 0, 9, challenge="1-2")
    assert outer["seconds"] == 9
    for start, end, challenge in ((1, 8, "1-2"), (0, 9, "Other"), (2, 5, "Other"), (7, 11, "Other")):
        with pytest.raises(ValueError, match="Overlaps"):
            lose(camp, "a", start, end, challenge=challenge)


def test_a_level_cannot_borrow_its_bonus_rooms(camp):
    moves = [("ls-right", 60, "play"), *[("a", 60, "play")] * 3, ("ls-right", 60, "play")]
    record(camp, "a", moves)
    room = win(camp, "a", 1, 4, challenge="Bonus")
    outer = lose(camp, "a", 0, 5)
    assert (outer["moves"], outer["seconds"]) == (2, 5)
    record(camp, "b", [("ls-right", 60, "play"), *[("b", 60, "play")] * 3, ("ls-right", 60, "play")])
    other = lose(camp, "b", 0, 5)
    win(camp, "b", 1, 4, challenge="Bonus")
    rows = {r["id"]: r for r in state.load(camp, "attempts", [])}
    assert rows[outer["id"]]["inputs_sha256"] == rows[other["id"]]["inputs_sha256"] != room["inputs_sha256"]
    # Nothing of its own is left, whichever of the two was recorded first.
    record(camp, "c", [("wait", 1, "play"), *[("a", 60, "play")] * 3, ("wait", 1, "play")])
    win(camp, "c", 1, 4, challenge="Bonus")
    with pytest.raises(ValueError, match="Inside Rapids"):
        lose(camp, "c", 0, 5)
    record(camp, "d", [("wait", 1, "play"), *[("a", 60, "play")] * 3, ("wait", 1, "play")])
    lose(camp, "d", 0, 5)
    with pytest.raises(ValueError, match="Inside Rapids"):
        win(camp, "d", 1, 4, challenge="Bonus")


def test_a_bonus_room_can_be_tried_again_from_its_door(camp):
    record(camp, "a", play(12))
    lose(camp, "a", 0, 12)
    win(camp, "a", 4, 8, challenge="Bonus")
    record(camp, "b", play(12), replayed=4, branch="a")
    assert not win(camp, "b", 4, 8, challenge="Bonus", from_start=True)["assisted"]


def test_a_replay_into_the_middle_is_assisted(camp):
    record(camp, "a", play(8))
    lose(camp, "a", 2, 8)
    record(camp, "mid", play(9), replayed=5, branch="a")
    record(camp, "entry", play(6), replayed=2, branch="a")
    # Saying it began at the start doesn't help when the recording shows otherwise.
    assert lose(camp, "mid", 5, 9, from_start=True)["assisted"]
    assert not lose(camp, "entry", 2, 6, from_start=True)["assisted"]
    record(camp, "unsaid", play(6), replayed=2, branch="a")
    assert lose(camp, "unsaid", 2, 6)["assisted"]
    part = attempts.assess(camp)[0]
    assert part["finished"] == 2 and part["assisted"] == 2


def finding(camp, **more):
    data = {"title": "Hat floats", "category": "graphics", "severity": "major", "summary": "It hovers."}
    return add_finding(camp, **{**data, "session": "a", "frames": [3], **more})["finding"]


def test_findings_start_unconfirmed_and_balance_needs_tries(camp):
    record(camp, "a", play(9))
    with pytest.raises(ValueError, match="for a person"):
        finding(camp, category="fun")
    with pytest.raises(ValueError, match="for a person"):
        finding(camp, severity="preserve")
    with pytest.raises(ValueError, match="Cite live play"):
        finding(camp, session="", frames=None)
    with pytest.raises(ValueError, match="--claim"):
        finding(camp, category="balance")
    with pytest.raises(ValueError, match="no tries recorded"):
        finding(camp, category="balance", claim="difficulty", challenge="Rapids")
    finding(camp, category="balance", claim="structure")
    for start in (0, 3, 6):
        lose(camp, "a", start, start + 3)
    finding(camp, category="balance", claim="difficulty", challenge="Rapids")
    row = finding(camp, status="confirmed")
    assert row["status"] == "hypothesis"
    with pytest.raises(ValueError, match="second agent"):
        update_finding(camp, row["id"], status="confirmed")


def submit(camp, item, verdict, relation="other-model", **more):
    return verdicts.submit(
        camp, item, verdict, reviewer="Neon", relation=relation, checked="frame 3", reason="I looked", **more
    )


def test_reviewer_sets_severity_and_edits_need_a_new_review(camp):
    record(camp, "a", play())
    goals.close(camp, "G01", "reached", at=["a:4"])
    finding(camp)
    made = verdicts.packet(camp)
    assert made["items"] == ["F01", "G01"]
    text = (camp / "reviews/packet-01.md").read_text()
    assert "Hat floats" in text and "../sessions/a/screens/003.jpg" in text
    assert text.count("../sessions/a/screens/003.jpg") == 1
    assert "called this major" not in text and "author_severity" not in text

    own = submit(camp, "F01", "upheld", "self", severity="major")
    assert own["item"]["status"] == "hypothesis" and "F01" in own["waiting"]
    with pytest.raises(ValueError, match="--severity"):
        submit(camp, "F01", "upheld")
    submit(camp, "F01", "overstated", severity="minor")
    row = state.load(camp, "findings", [])[0]
    assert (row["status"], row["severity"], row["author_severity"]) == ("confirmed", "minor", "major")

    update_finding(camp, "F01", player_impact="Looks odd.")
    assert state.load(camp, "findings", [])[0]["status"] == "confirmed"
    update_finding(camp, "F01", summary="It hovers and spins.")
    assert state.load(camp, "findings", [])[0]["status"] == "hypothesis"
    submit(camp, "F01", "unclear")
    assert [i["id"] for i in verdicts.waiting(camp)] == ["F01", "G01"]
    submit(camp, "F01", "refuted")
    refused = submit(camp, "G01", "refuted")
    assert refused["item"]["status"] == "open" and refused["waiting"] == []
    render_campaign(camp)
    assert "Thrown out in review" in (camp / "summary.md").read_text()


def test_the_player_cannot_undo_a_verdict(camp):
    record(camp, "a", play())
    goals.close(camp, "G01", "reached", at=["a:4"])
    submit(camp, "G01", "upheld")
    finding(camp, severity="blocker")
    submit(camp, "F01", "overstated", severity="polish")
    with pytest.raises(ValueError, match="Neon set this severity"):
        update_finding(camp, "F01", severity="blocker")

    # An edit sends it back. Undoing the edit brings the verdict back, not the player's severity.
    update_finding(camp, "F01", summary="Worse than it was.")
    assert [i["id"] for i in verdicts.waiting(camp)] == ["F01"]
    row = update_finding(camp, "F01", summary="It hovers.")["finding"]
    assert (row["status"], row["severity"]) == ("confirmed", "polish") and not verdicts.waiting(camp)
    with pytest.raises(ValueError, match="Neon confirmed this"):
        update_finding(camp, "F01", status="hypothesis")

    # Agreeing with the reviewer along the way doesn't hide that the player first said blocker.
    update_finding(camp, "F01", summary="Worse than it was.")
    row = update_finding(camp, "F01", summary="It hovers.", severity="polish")["finding"]
    assert (row["severity"], row["author_severity"]) == ("polish", "blocker")

    # Making a refuted claim again leaves it refuted, for findings and goals alike.
    submit(camp, "F01", "refuted")
    update_finding(camp, "F01", status="hypothesis")
    goals.close(camp, "G05", "not-applicable", reason="One raft")
    submit(camp, "G05", "refuted")
    goals.close(camp, "G05", "not-applicable", reason="One raft")
    assert [i["id"] for i in verdicts.waiting(camp)] == ["F01", "G05"]


def test_naming_the_frames_later_links_their_pictures(camp):
    record(camp, "a", play())
    finding(camp, session="", frames=[], source_ref="hat.gd:3")
    row = update_finding(camp, "F01", session="a", frames=[4])["finding"]
    assert row["evidence_files"] == ["sessions/a/screens/004.jpg"]
    row = update_finding(camp, "F01", frames=[5], drop_evidence=["sessions/a/screens/004.jpg"])["finding"]
    assert row["evidence_files"] == ["sessions/a/screens/005.jpg"]
    with pytest.raises(ValueError, match="isn't attached"):
        update_finding(camp, "F01", drop_evidence=["sessions/a/screens/004.jpg"])
    full = str(camp / "sessions/a/screens/005.jpg")
    arguments = {"campaign": str(camp), "finding_id": "F01", "drop_evidence": [full]}
    call = {"name": "campaign_finding_update", "arguments": arguments}
    reply = handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
    assert not reply["result"]["isError"] and state.load(camp, "findings", [])[0]["evidence_files"] == []


def test_an_unclear_finding_can_be_refiled(camp):
    record(camp, "a", play())
    finding(camp, category="feel")
    row = update_finding(camp, "F01", category="balance", claim="structure", frames=[5])["finding"]
    assert (row["category"], row["claim"], row["frames"]) == ("balance", "structure", [5])


def test_reading_cannot_be_skipped_while_blind_or_before_extracting(camp, first_impression):
    first_impression(camp)
    with pytest.raises(ValueError, match="stays closed"):
        story.stop(camp, "skip it")
    record(camp, "a", play())
    goals.close(camp, "G01", "reached", at=["a:4"])
    update_notebook(camp, phase="critique")
    with pytest.raises(ValueError, match="extract first"):
        story.stop(camp, "skip it")


def test_text_for_players_is_kept_and_text_for_tools_is_not(tmp_path):
    kept = [
        "Right-click at full charge to blast nearby enemies.",
        "Controller lost. Press R to use the keyboard.",
        "FREE PHOTO! $19.95",
        "FIVE DIFFERENT AIRBAGS = FIVE BONUS NUTS",
        "Wait here; the tide is turning.",
    ]
    for name in ("game", "source"):
        (tmp_path / name).mkdir()
    text = "\n".join(f'\tsay("{line}")' for line in kept)
    text += '\n\t_run_error("Couldn\'t save your current run.")\n\tpush_error("The save folder is gone.")\n'
    (tmp_path / "game/main.gd").write_text(text + '\tvar a = "C1273 48 98 27 38 91"\n')
    (tmp_path / "game/build_menu.gd").write_text('var a = "Pick a hull"\n')
    spoken = "The river took my hat."
    (tmp_path / "game/zed.ts").write_text(f"type('{spoken}'.split(' '))\nerrors.push('That name is too long.')\n")
    code = "faults.push('the exit needs more than a jump')\nconst parts = 'heart halt smack tuft scute'.split(' ')\n"
    (tmp_path / "game/pilot.ts").write_text(code)
    (tmp_path / "source/raft.json").write_text('{"prompt": "An isolated 3D model on pure white."}')
    presets = '[preset.0]\nexclude_filter="tests/*,source/*"\n'
    (tmp_path / "export_presets.cfg").write_text(presets)
    rows = story.scan(tmp_path)["rows"]
    assert [r["text"] for r in rows] == [
        "Pick a hull",
        *kept,
        "Couldn't save your current run.",
        spoken,
        "That name is too long.",
    ]
    flagged = [r["text"] for r in rows if any(f.search(r["text"]) for f in story.FLAGS.values())]
    assert flagged == kept[:2]
    assert not story.FLAGS["keyboard or mouse prompt"].search("Press A to jump. Space is big.")


def test_script_is_closed_while_blind_then_read_in_order(camp, first_impression):
    first_impression(camp)
    with pytest.raises(ValueError, match="stays closed"):
        story.extract(camp)
    record(camp, "a", play())
    goals.close(camp, "G01", "reached", at=["a:4"])
    update_notebook(camp, phase="critique")
    result = story.extract(camp)
    rows = state.load(camp, "script", {})["rows"]
    lines = [r["text"] for r in rows if r["kind"] == "line"]
    assert lines == [
        "The river took my hat, and I would like it back.",
        "Press [E] to climb aboard the raft.",
        "Row ${count} more strokes to shore.",
    ]
    assert [r["text"] for r in rows if r["kind"] == "label"] == ["Otto", "Haymaker"]
    assert result["flagged"][0]["flags"] == ["keyboard or mouse prompt"]
    assert rows[1]["path"] == "src/talk.ts" and rows[1]["line"] == 3

    batch = story.read(camp)
    assert len(batch["lines"]) == 3
    assert story.read(camp, repeat=True) == batch
    assert story.status(camp)["read"] == 0
    assert story.missing(camp)
    with pytest.raises(ValueError, match="--note"):
        story.read(camp)
    assert story.read(camp, note="Line 2 names a keyboard key.")["done"]
    assert not story.missing(camp)
    story.saw(camp, rows[1]["id"], "a", 5)
    again = story.extract(camp)
    assert (again["read"], again["seen_in_play"]) == (3, 1)
    text_only = finding(camp, session="", frames=None, lines=["t0003"])
    assert text_only["lines"] == ["T0003"] and not text_only["seen_in_play"]


def test_looking_at_motion_takes_a_strip(camp):
    record(camp, "a", play())
    Image.new("RGB", (9, 9)).save(camp / "evidence/strip.png")
    with pytest.raises(ValueError, match="live strip"):
        craft.look(camp, "motion", "Smooth enough", at=["a:3"], images=["evidence/strip.png"])
    with pytest.raises(ValueError, match="has frames"):
        craft.look(camp, "hud", "Fine by me", at=["a:999"])
    (camp / "evidence/notes.txt").write_text("strip")
    with pytest.raises(ValueError, match="isn't a picture"):
        craft.look(camp, "hud", "Fine by me", at=["a:3"], images=["evidence/notes.txt"])
    with pytest.raises(ValueError, match="Every game"):
        craft.look(camp, "menus", "None here", absent=True)
    with pytest.raises(ValueError, match="--at"):
        craft.look(camp, "hud", "Fine")
    left = craft.look(camp, "hud", "Hearts readable on the sky", at=["a:3"])["remaining"]
    assert "hud" not in left and "endings" in left


@needs_ffmpeg
def test_moments_are_clips_that_people_answer(camp, tmp_path, capsys):
    record(camp, "a", play(5), film=True)
    record(camp, "long", play(3, ticks=1200))
    with pytest.raises(ValueError, match="under 45s"):
        moments.add(camp, "Drift", "tedium", "long", 0, 3, why="It drags", question="Too long?")
    row = moments.add(camp, "Splash", "delight", "a", 1, 3, why="Big wave", question="Fun?")["moment"]
    assert (camp / row["clip"]).stat().st_size > 1000 and row["seconds"] == 2
    render_campaign(camp)
    page = (camp / "index.html").read_text()
    assert 'src="moments/M01.mp4"' in page and "media-src 'self' file:" in page
    assert "Nobody has judged this yet" in page
    answers = {"campaign": state.load(camp, "campaign", {})["created"], "by": "Sam"}
    answers["by"] = "Jo"
    answers["answers"] = [{"id": "M01", "verdict": "dull", "comment": "Seen it"}]
    file = tmp_path / "answers.json"
    file.write_text(json.dumps(answers))
    assert cli.main(["campaign", "moment", str(camp), "import", str(file)]) == 0
    render_campaign(camp)
    assert "Jo: dull. “Seen it”" in (camp / "summary.md").read_text()
    file.write_text(json.dumps({**answers, "campaign": "other"}))
    with pytest.raises(ValueError, match="different campaign"):
        moments.load_answers(camp, file)


def test_sessions_have_one_name_and_experiments_are_not_play(camp):
    record(camp, "a", play(10))
    goals.close(camp, "G01", "reached", at=["sessions/a:8"])
    assert state.load(camp, "goals", [])[0]["evidence"] == ["a:8"]
    with pytest.raises(ValueError, match="later moment"):
        goals.close(camp, "G02", "reached", at=["a:2"])
    assert finding(camp, session="sessions/a")["session"] == "a"
    sweep = record(camp, "sweep/option-01", play(4))
    trace = json.loads((sweep / "trace.json").read_text())
    (sweep / "trace.json").write_text(json.dumps({**trace, "mode": "replay"}))
    assert compute_coverage(camp)["total_play_seconds"] == 10
    assert briefing.next_step(camp)["last_session"]["session"].endswith("/a")


def test_a_branch_at_the_end_of_one_try_starts_the_next_fairly(camp):
    record(camp, "a", play(8))
    attempts.add(camp, "1-1", "win", "a", 0, 5, approach="run")
    record(camp, "b", play(9), replayed=5, branch="a")
    assert not lose(camp, "b", 5, 9, challenge="1-2", from_start=True)["assisted"]


def test_replayed_play_is_not_counted_twice(camp):
    record(camp, "a", [*play(2, stage="menu"), *play(4)])
    record(camp, "b", play(5, "b"), replayed=4, branch="a")
    coverage = compute_coverage(camp)
    assert coverage["total_play_seconds"] == 7 and coverage["total_steps"] == 7
    assert coverage["seconds_by_stage"] == {"play": 5.0, "menu": 2.0}


def test_next_tells_a_newcomer_how_to_go_on(camp):
    assert "campaign resume" in briefing.next_step(camp)["next"]
    folder = record(camp, "a", play())
    assert briefing.next_step(camp)["resume"]["action"] == "choose"
    (folder / "save-snapshot/save").mkdir(parents=True)
    (folder / "save-snapshot/save/progress").write_text("stage 2")
    step = briefing.next_step(camp)
    assert step["resume"]["action"] == "save" and step["resume"]["session"] == "a"
    assert step["last_session"]["frame"] == 12


def race_probes(camp, session):
    stress.add(camp, "lazy", attempts=["A01"], what="Never steer", result="Hit the bank")
    stress.add(
        camp, "shortcut", sessions=[session], starts=[4], ends=[7],
        what="Cut across the bend", result="Stayed on the course",
    )
    stress.absent(camp, "progression", "One fixed raft and no upgrades")
    item = next(g for g in state.active_goals(camp) if g.get("key") == "stress")
    goals.close(camp, item["id"], "reached", reason="Steering mattered. No bypass or upgrades.")


@needs_ffmpeg
def test_default_full_campaign_can_finish_with_one_race_and_no_chapters(camp, first_impression):
    first_impression(camp)
    session = record(camp, "race", play(14), film=True)
    assert briefing.next_step(camp)["scope"] == "full"
    goals.close(camp, "G01", "reached", at=["race:1"])
    course = scope.add(camp, "main", ["Rapids"])["added"][0]
    result = scope.add(camp, "ending", ["Finish line"], after=course["id"])["added"][0]
    lose(camp, "race", 0, 4)
    goals.close(camp, "G03", "reached", at=["race:5"])
    win(camp, "race", 4, 12, challenge="Rapids")
    goals.close(camp, "G02", "reached", at=["race:12"])
    goals.close(camp, course["id"], "reached", at=["race:12"])
    goals.close(camp, result["id"], "reached", at=["race:13"])
    goals.close(camp, "G04", "not-applicable", reason="One raft on a single course")
    goals.close(camp, "G05", "not-applicable", reason="No persistent progress or settings")
    race_probes(camp, "race")
    update_notebook(camp, phase="critique")
    story.extract(camp)
    story.read(camp)
    story.read(camp, note="Read all race instructions")
    strip_session(session, 4, 7, out_path=camp / "evidence/turn.png")
    for surface in craft.VISUAL_SURFACES:
        craft.look(camp, surface, "Checked the race", at=["race:5"], images=["evidence/turn.png"])
    moments.add(camp, "Sharp turn", "unsure", "race", 4, 7, why="Narrow gap", question="Fair?")
    scope.audit(
        camp, at=["race:12", "race:13"], reason="Course list and result agree",
        absent={"side": "Linear", "mode": "Race only", "choice": "One raft", "system": "No items"},
    )
    assert not briefing.gate(camp)["done"]
    for item in verdicts.packet(camp)["items"]:
        submit(camp, item, "upheld")
    assert briefing.gate(camp)["done"]
    update_notebook(camp, phase="done")
    assert "Finished" in render_campaign(camp)["headline"]
    assert "chapter" not in (camp / "summary.md").read_text().lower()


@needs_ffmpeg
@pytest.mark.parametrize("expand", [False, True])
def test_legacy_chapter_can_finish_and_expand_without_rewriting_reviews(camp, expand):
    # An existing six-goal campaign, including the old chapter milestone at G03.
    old = state.load(camp, "campaign", {})
    old.pop("require_blind_impression", None)
    state.save(camp, "campaign", {**old, "scope": "chapter", "goal": "Old campaign"})
    rows = goals.seed()
    rows.insert(2, {"key": "chapter", "text": "Complete the first chapter", "status": "open"})
    state.save(camp, "goals", [dict(row, id=f"G{i:02}") for i, row in enumerate(rows, 1)])
    a = record(camp, "a", play(20), film=True)
    record(camp, "b", play(4), save_from="a")
    goals.close(camp, "G01", "reached", at=["a:2"])
    goals.close(camp, "G02", "reached", at=["a:8"])
    goals.close(camp, "G03", "reached", at=["a:16"])
    lose(camp, "a", 0, 4)
    goals.close(camp, "G04", "reached", at=["a:6"])
    goals.close(camp, "G05", "not-applicable", reason="There is one raft")
    goals.close(camp, "G06", "reached", at=["b:1"])
    for text in ("Beat the rapids", "Find the hat"):
        extra = goals.add(camp, text)["goal"]["id"]
        goals.close(camp, extra, "reached", at=["a:17"])
    update_notebook(camp, phase="critique")
    strip_session(a, 0, 3, out_path=camp.parent / "reviewer.png")
    assert not (a / "strips.json").exists()  # A reviewer looking elsewhere leaves no trace.
    strip_session(a, 0, 3, out_path=camp / "evidence/drift.png")
    for surface in craft.VISUAL_SURFACES:
        craft.look(camp, surface, "Looked closely", at=["a:3"], images=["evidence/drift.png"])
    story.extract(camp)
    story.stop(camp, "enough for a test")
    moments.add(camp, "Splash", "unsure", "a", 1, 3, why="Big wave", question="Fun?")
    finding(camp)
    assert briefing.gate(camp)["missing"][0].startswith("A second agent still has to review F01")
    for item in verdicts.packet(camp)["items"]:
        submit(camp, item, "upheld", severity="minor" if item == "F01" else None)
    assert briefing.gate(camp)["done"]
    update_notebook(camp, phase="done")
    assert render_campaign(camp)["headline"] == "Finished. Claims checked by Neon."
    if not expand:
        submit(camp, "G02", "refuted")
        assert not briefing.gate(camp)["done"]
        assert briefing.next_step(camp)["phase"] != "done"
        assert "Finished." not in render_campaign(camp)["headline"]
        return

    # Promote the same finished chapter. A previous reading waiver does not carry over.
    scope.expand(camp)
    assert not verdicts.waiting(camp)
    assert story.missing(camp)
    with pytest.raises(ValueError, match="remaining"):
        story.stop(camp, "only the first chapter")
    story.read(camp)
    story.read(camp, note="The pilot points the way")
    audit = {"at": ["a:18"], "reason": "Compared the map and the route list", "absent": {}}
    with pytest.raises(ValueError, match="main play and an ending"):
        scope.audit(camp, **audit)
    main, boss = scope.add(camp, "main", ["Rapids", "Waterfall"])["added"]
    ending = scope.add(camp, "ending", ["Harbor"], after=boss["id"])["added"][0]
    with pytest.raises(ValueError, match="Resolve"):
        goals.close(camp, ending["id"], "reached", at=["a:20"])
    win(camp, "a", 4, 8, challenge="Rapids")
    goals.close(camp, main["id"], "reached", at=["a:8"])
    assert briefing.next_step(camp)["next_target"]["text"] == "Waterfall"
    win(camp, "a", 8, 18, challenge="Waterfall")
    goals.close(camp, boss["id"], "reached", at=["a:18"])
    goals.close(camp, ending["id"], "reached", at=["a:20"])
    race_probes(camp, "a")
    with pytest.raises(ValueError, match="absent kinds"):
        scope.audit(camp, **audit)
    audit["absent"] = {"side": "Linear river", "mode": "Story only", "choice": "Only Otto", "system": "No upgrades"}
    check = scope.audit(camp, **audit)["goal"]
    assert not briefing.gate(camp)["done"]
    packet = verdicts.packet(camp)
    text = (camp / packet["packet"]).read_text()
    assert "Waterfall (reached)" in text and "No side" in text
    for name in packet["items"]:
        submit(camp, name, "upheld")
    assert briefing.gate(camp)["done"]
    update_notebook(camp, phase="done")
    submit(camp, boss["id"], "refuted")
    assert not briefing.gate(camp)["done"]
    assert not compute_coverage(camp)["route"]["audited"]
    assert "Finished" not in render_campaign(camp)["headline"]
    assert briefing.next_step(camp)["phase"] != "done"
    goals.close(camp, boss["id"], "reached", at=["a:18"])
    scope.audit(camp, **audit)
    scope.add(camp, "side", ["Flooded cave"])
    assert state.pick(state.load(camp, "goals", []), check["id"], "goal")["status"] == "open"
    assert briefing.next_step(camp)["next_target"]["text"] == "Flooded cave"
    with pytest.raises(ValueError, match="Finish all known"):
        scope.audit(camp, **audit)


def _add_goals(folder, who):
    for i in range(12):
        goals.add(folder, f"Goal {who} {i}")


def test_two_agents_can_write_at_once(camp):
    workers = [multiprocessing.Process(target=_add_goals, args=(camp, n)) for n in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    rows = state.load(camp, "goals", [])
    assert len(rows) == 7 + 48 and len({r["id"] for r in rows}) == 55


def test_every_new_command_is_reachable_over_mcp(camp):
    def call(*words):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        message["params"] = {"name": "campaign_command", "arguments": {"args": list(words)}}
        result = handle_message(message)["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    failed, data = call("goal", str(camp), "add", "Find the hat")
    assert not failed and data["goal"]["id"] == "G08"
    # Bad words come back as an error. The server has to survive them.
    assert call("goal", str(camp), "close", "G08", "maybe")[0]
    assert call("--help")[0]


def test_level_title_with_a_comma_and_trailing_game(tmp_path, game, capsys):
    assert cli.main([
        "campaign", "init", "--levels", "1-2 See You Later, Excavator", "4, 5", str(game),
        "--out", str(tmp_path / "named")
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["targets"] == ["Level 1-2 See You Later, Excavator", "Level 4", "Level 5"]
    assert cli.campaign_cli._pairs([" Side = No detours "], kinds=True) == {"side": "No detours"}


def test_targeted_mixed_selection_through_cli(tmp_path, game, capsys):
    folder = tmp_path / "named"
    assert cli.main([
        "campaign", "init", str(game), "--out", str(folder), "--levels", "1,4", "5",
        "--room", "7", "--mission", "X", "--focus", "Buy a raft"
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scope"] == "targeted"
    assert result["targets"] == ["Level 1", "Level 4", "Level 5", "Room 7", "Mission X", "Buy a raft"]
    assert not (folder / "script.json").exists()
    record(folder, "a", play(20))
    goals.close(folder, "G01", "reached", at=["a:1"])
    with pytest.raises(ValueError, match="win or score"):
        goals.close(folder, "G02", "reached", at=["a:4"], reason="Found a raft")
    with pytest.raises(ValueError, match="skipped"):
        goals.close(folder, "G02", "not-applicable", reason="No direct selection")
    for i, name in enumerate(("1 River", "4 Falls", "5 Rapids", "X Escort")):
        end = (i + 1) * 4
        win(folder, "a", end - 4, end, challenge=name)
        key = ("G02", "G03", "G04", "G06")[i]
        goals.close(folder, key, "reached", at=[f"a:{end}"], reason="The raft docks.")
    with pytest.raises(ValueError, match="doesn't match Level 4"):
        goals.close(folder, "G03", "reached", at=["a:4"], reason="Took a detour")
    with pytest.raises(ValueError, match="--reason"):
        goals.close(folder, "G05", "reached", at=["a:18"])
    goals.close(folder, "G05", "reached", at=["a:18"], reason="Room 7 holds a store.")
    goals.close(folder, "G07", "reached", at=["a:19"], reason="The price changed.")
    assert not briefing.gate(folder)["done"]
    update_notebook(folder, phase="critique")
    craft.look(folder, "world", "Dock is visible in the fog", at=["a:4"])
    scope.audit(folder, at=["a:18"], reason="Compared requested stops and interactions", absent={})
    assert "review" in briefing.next_step(folder)["next"]
    for name in verdicts.packet(folder)["items"]:
        submit(folder, name, "upheld")
    assert briefing.gate(folder)["done"]
    update_notebook(folder, phase="done")
    render_campaign(folder)
    text = (folder / "summary.md").read_text()
    assert "Reached 6 of 6 requested targets" in text and "4 Falls" in text
    assert "first chapter" not in text and "The price changed." in text
    scope.expand(folder)
    assert not briefing.gate(folder)["done"] and not verdicts.waiting(folder)
    assert briefing.next_step(folder)["scope"] == "full"


def test_count_is_distinct_from_number_and_retries_do_not_count(tmp_path, game):
    camp = tmp_path / "count"
    init_campaign(game, camp, count=2)
    record(camp, "a", play())
    goals.close(camp, "G01", "reached", at=["a:1"])
    for i, name in enumerate(("Falls", "falls", "River")):
        win(camp, "a", 4 * i, 4 * (i + 1), challenge=name)
    assert briefing.next_step(camp)["next_target"]["text"] == "Distinct level 1 of 2"
    goals.close(camp, "G02", "reached", at=["a:4"], reason="Steep drop")
    with pytest.raises(ValueError, match="already counts"):
        goals.close(camp, "G03", "reached", at=["a:8"], reason="New strategy")
    with pytest.raises(ValueError, match="match the recorded"):
        goals.close(camp, "G03", "reached", at=["a:8"], reason="New strategy", challenge="River")
    with pytest.raises(ValueError, match="Reopen it"):
        attempts.remove(camp, "A01", "wrong attempt")
    goals.close(camp, "G03", "reached", at=["a:12"], reason="Clear path")
    assert not briefing.gate(camp)["by_part"]["play"]


def test_counted_rooms_need_live_play_and_names(tmp_path, game):
    camp = tmp_path / "rooms"
    init_campaign(game, camp, count=2, unit="room")
    record(camp, "a", play(2, stage="menu") + play(5))
    record(camp, "b", play(3), replayed=2, branch="a")
    params = {"challenge": "Atrium", "reason": "One locked door"}
    with pytest.raises(ValueError, match="replayed"):
        goals.close(camp, "G02", "reached", at=["b:2"], **params)
    with pytest.raises(ValueError, match="--stage"):
        goals.close(camp, "G02", "reached", at=["a:2"], **params)
    with pytest.raises(ValueError, match="--challenge"):
        goals.close(camp, "G02", "reached", at=["a:3"], reason="One locked door")
    goals.close(camp, "G02", "reached", at=["a:3"], **params)
    with pytest.raises(ValueError, match="different moment"):
        goals.close(camp, "G03", "reached", at=["a:3"], challenge="Sanctum", reason="Three exits")
    with pytest.raises(ValueError, match="already counts"):
        goals.close(camp, "G03", "reached", at=["a:7"], **params)


@pytest.mark.parametrize("mode", ["full", "targeted"])
def test_stuck_targets_rotate_and_never_satisfy_scope(tmp_path, game, mode):
    camp = tmp_path / mode
    if mode == "targeted":
        init_campaign(game, camp, rooms=["Dam", "Cave"])
        one, two = "G02", "G03"
    else:
        init_campaign(game, camp, scope="full")
        one, two = [g["id"] for g in scope.add(camp, "main", ["Dam", "Cave"])["added"]]
        scope.add(camp, "ending", ["Drain"], after=one)
        with pytest.raises(ValueError, match="route CAMPAIGN audit"):
            goals.close(camp, "G06", "reached")
    record(camp, "a", play(6) + play(3, "ls-left"))
    goals.close(camp, "G01", "reached", at=["a:2"])
    scope.defer(camp, one, "Return from the other bank")
    assert briefing.next_step(camp)["next_target"]["id"] == two
    scope.defer(camp, two, "Bring the key")
    assert "other bank" in briefing.next_step(camp)["next"]
    for i, approach in enumerate(("sprint", "sprint", "swim")):
        lose(camp, "a", i * 3, i * 3 + 3, challenge="Dam", approach=approach)
    goals.close(camp, one, "blocked", reason="Gate closed", challenge="Dam")
    submit(camp, one, "upheld")
    assert any(f"{one} is blocked" in x for x in briefing.gate(camp)["missing"])
    with pytest.raises(ValueError, match="Not done yet"):
        update_notebook(camp, phase="done")


@pytest.mark.parametrize("kwargs", [
    {"scope": "chapter"}, {"scope": "targeted"}, {"scope": "targets", "rooms": ["7"]},
    {"scope": "full", "rooms": ["7"]}, {"scope": "targets"}, {"count": 0}, {"count": -2},
    {"unit": "room"}, {"levels": ["1", " 1 "]}, {"focus": [" "]}, {"rooms": "123"},
])
def test_invalid_scopes_do_not_create_campaigns(tmp_path, game, kwargs):
    folder = tmp_path / "new"
    with pytest.raises(ValueError):
        init_campaign(game, folder, **kwargs)
    assert not folder.exists()


def test_selectors_and_route_commands_over_mcp(tmp_path, game):
    camp = str(tmp_path / "scoped")

    def call(name, **args):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
        message["params"] = {"name": name, "arguments": args}
        response = handle_message(message)["result"]
        assert not response["isError"], response
        return json.loads(response["content"][0]["text"])

    result = call("campaign_init", target=str(game), directory=camp, levels=["1", "3"], missions=["X"])
    assert result["targets"] == ["Level 1", "Level 3", "Mission X"]
    call("campaign_command", args=["route", camp, "defer", "G02", "--note", "Come back with key"])
    assert call("campaign_command", args=["next", camp])["next_target"]["id"] == "G03"
    call("campaign_command", args=["expand", camp])
    call("campaign_command", args=["route", camp, "add", "mode", "Sprint", "Endless"])
    assert call("campaign_coverage", campaign=camp)["route"]["counts"]["mode"]["open"] == 2


def test_access_play_is_distinct_from_a_completed_target(tmp_path, game):
    camp = tmp_path / "access"
    init_campaign(game, camp, levels=["5"])
    record(camp, "a", play(3, stage="menu") + play())
    win(camp, "a", 0, 3, challenge="5")
    with pytest.raises(ValueError, match="live gameplay"):
        goals.close(camp, "G02", "reached", at=["a:3", "a:6"], reason="Made it")
    for change in ({"mode": "sweep"}, {"game": {"slug": "other"}}):
        folder = record(camp, next(iter(change)), play())
        path = folder / "trace.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
        with pytest.raises(ValueError, match="live session of raft"):
            goals.close(camp, "G01", "reached", at=[folder.name + ":3"])


def test_long_campaign_handoff_stays_short_but_gate_keeps_the_whole_list(tmp_path, game):
    camp = tmp_path / "long"
    init_campaign(game, camp, scope="full")
    record(camp, "run", play())
    goals.close(camp, "G01", "reached", at=["run:1"])
    scope.add(camp, "main", [f"River {n}" for n in range(150)])
    lose(camp, "run")
    step = briefing.next_step(camp)
    assert step["recent_tries"][0]["cause"] == "a rock"
    assert step["next_target"]["text"] == "River 0"
    assert len(step["goals"]) < 20 and len(step["missing"]["play"]) < 10
    assert any("River 149" in x for x in briefing.gate(camp)["missing"])
