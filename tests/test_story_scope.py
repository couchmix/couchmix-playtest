"""A Targeted reader can follow one path without queuing unrelated dialogue."""

import pytest

from playtester import scope, state, story
from playtester.campaign import init_campaign


@pytest.fixture
def camp(game, tmp_path, monkeypatch):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder, targets=["Ferry dialogue"])
    metadata = state.load(folder, "campaign", {})
    state.save(folder, "campaign", {**metadata, "phase": "critique"})
    (game.repo / "ferry.ink").write_text("Fare, please!\nFree today.\nStep aboard.\n")
    (game.repo / "pier.ink").write_text("The last boat leaves at noon.\n")
    (game.repo / "town.ink").write_text("Visit the orchard.\n")
    monkeypatch.setattr(story, "CHUNK", 2)
    assert story.extract(folder)["lines"] == 5
    return folder


def test_targeted_notes_keep_filter_until_its_last_batch(camp):
    batch = story.read(camp, path="ferry")
    assert len(batch["lines"]) == 2 and batch["path_left"] == 1
    assert story.status(camp)["pending_path"] == "ferry"
    assert story.read(camp, repeat=True) == batch
    last = story.read(camp, note="Two different fares depending on the weather")
    assert last["lines"] == ["T0003 ferry.ink:3 Step aboard."]
    assert last["path_left"] == 0 and not last["path_done"]
    done = story.read(camp, note="The invitation appears after payment")
    assert done["lines"] == [] and done["path_done"]
    assert not done["done"] and done["left"] == 2 and story.missing(camp)
    assert "pending_path" not in story.status(camp)
    with pytest.raises(ValueError, match="No pending"):
        story.stop(camp, "Other scenes", note="No lines here")
    result = story.stop(camp, "Only the pier and town scenes remain")
    assert result["read"] == 3 and not story.missing(camp)
    assert len(story.read(camp)["lines"]) == 2


def test_switch_paths_and_stop_with_a_note_on_the_pending_batch(camp):
    first = story.read(camp, path="pier.ink")
    with pytest.raises(ValueError, match="--note"):
        story.read(camp, path="ferry")
    assert story.read(camp, repeat=True) == first
    batch = story.read(camp, note="Correct departure time", path="ferry")
    assert len(batch["lines"]) == 2 and batch["path"] == "ferry"
    with pytest.raises(ValueError, match="--note"):
        story.stop(camp, "Other characters")
    with pytest.raises(ValueError, match="--exclude-pending"):
        story.stop(camp, "Other characters", note="Fare is correct", exclude_pending=True)
    assert story.read(camp, repeat=True) == batch
    result = story.stop(camp, "Only asked for the two fare options", note="Both fares checked")
    assert result["read"] == 3 and not story.missing(camp)
    script = state.load(camp, "script", {})
    assert [n["lines"] for n in script["notes"]] == [["T0004"], ["T0001", "T0002"]]
    assert not script["pending"] and "pending_path" not in script
    with pytest.raises(ValueError, match="--repeat"):
        story.read(camp, repeat=True)


def test_explicitly_excluded_batch_remains_unread_and_recoverable(camp):
    batch = story.read(camp, path="town")
    result = story.stop(camp, "The orchard is outside the ferry route", exclude_pending=True)
    assert result["excluded_pending"] == ["T0005"] and result["read"] == 0
    script = state.load(camp, "script", {})
    assert not script["pending"] and not script["notes"] and "pending_path" not in script
    assert not story.missing(camp)
    scope.expand(camp)
    assert story.missing(camp)
    assert story.read(camp, path="town")["lines"] == batch["lines"]
    assert "excluded_pending" not in story.status(camp)


@pytest.mark.parametrize("mode", ["full", "chapter", "targets"])
def test_full_and_legacy_readers_keep_their_existing_rules(camp, mode):
    metadata = state.load(camp, "campaign", {})
    state.save(camp, "campaign", {**metadata, "scope": mode})
    story.read(camp, path="pier")
    batch = story.read(camp, note="Checked departure time")
    assert len(batch["lines"]) == 2 and "ferry.ink" in batch["lines"][0]
    if mode == "full":
        with pytest.raises(ValueError, match="full campaign"):
            story.stop(camp, "Other scenes", exclude_pending=True)
        assert story.read(camp, repeat=True) == batch
    else:
        assert story.stop(camp, "Reviewed enough for now")["read"] == 1
        assert not story.missing(camp)
        assert not state.load(camp, "script", {})["pending"]
