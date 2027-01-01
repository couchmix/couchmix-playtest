import json

import pytest

from playtester import autopilot_paths as paths
from playtester.game import Game


@pytest.fixture
def cart(tmp_path):
    source = tmp_path / "source"
    build = tmp_path / "build"
    source.mkdir()
    build.mkdir()
    return Game("demo", "Example", source, build, "native", build / "start")


def test_private_state_and_resume_after_interrupted_transcript(tmp_path, cart):
    camp, external = paths.resolve_paths(cart, tmp_path / "run")
    assert external == tmp_path / "run.autopilot"
    assert not camp.exists() and not external.exists()
    with paths.locked(external, resume=False) as data:
        assert data is None and external.stat().st_mode & 0o777 == 0o700
        paths.save(external, {"next": "blind_play"})
        paths.save(external, {"next": "review"})
        with pytest.raises(ValueError, match="Another"), paths.locked(external, resume=True):
            pytest.fail("Second lock acquired")
        log = paths.stage_log(external, "review")
        assert log.name == "01-review.jsonl"
        log.write_text("partial")
        with pytest.raises(ValueError, match="stage"):
            paths.stage_log(external, "../review")
    with paths.locked(external, resume=True) as data:
        assert data == {"next": "review"}
        assert paths.stage_log(external, "review").name == "02-review.jsonl"
        assert log.read_text() == "partial"
    assert not camp.exists()
    with pytest.raises(ValueError, match="resume"), paths.locked(external, resume=False):
        pytest.fail("Clobbered existing state")


def test_paths_checked_without_creating_either_output(tmp_path, cart):
    other = tmp_path / "other"
    other.mkdir()
    (other / "campaign.json").write_text("{}")
    third = tmp_path / "third"
    third.mkdir()
    (third / "couchmix.json").write_text("{}")
    alias = tmp_path / "alias"
    alias.symlink_to(other)
    parent = tmp_path / "other-parent"
    parent.mkdir()
    (parent / "a").mkdir()
    (parent / "a" / "campaign.json").write_text("{}")
    camp = tmp_path / "run"
    for bad in (
        parent,
        tmp_path / "missing" / ".." / "alias",
        "/" + str(camp),
        camp,
        camp / "new",
        tmp_path,
        alias,
        alias / "../elsewhere",
        other / "logs",
        other,
        third / "logs",
        cart.app_root / "logs",
        cart.repo / "logs",
    ):
        with pytest.raises(ValueError):
            paths.resolve_paths(cart, camp, bad)
    for bad in (other / "nested", cart.repo, third / "sub", alias):
        with pytest.raises(ValueError):
            paths.resolve_paths(cart, bad)
    assert paths.resolve_paths(cart, other)[0] == other
    assert not camp.exists() and not (other / "logs").exists()


@pytest.mark.parametrize(
    "name", ["autopilot.json", "stages", "stages/01-play.jsonl", "telemetry.jsonl"]
)
@pytest.mark.parametrize("link", ["hard", "symbolic"])
def test_resume_rejects_aliased_output(tmp_path, name, link):
    external = tmp_path / "state"
    with paths.locked(external, resume=False):
        paths.save(external, {"next": "play"})
    untouched = tmp_path / "safe"
    untouched.write_text("private")
    dest = external / name
    if dest.is_dir():
        dest.rmdir()
    else:
        dest.unlink(missing_ok=True)
    if link == "hard":
        dest.hardlink_to(untouched)
    else:
        dest.symlink_to(untouched)
    with pytest.raises(ValueError), paths.locked(external, resume=True):
        pytest.fail("Unsafe path accepted")
    assert untouched.read_text() == "private"


def test_resume_requires_private_state_object(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    external.chmod(0o755)
    with pytest.raises(ValueError, match="private"), paths.locked(external, resume=False):
        pytest.fail("State is shared")
    external.chmod(0o700)
    with paths.locked(external, resume=False):
        (external / "autopilot.json").write_text(json.dumps([]))
    with pytest.raises(ValueError, match="state object"), paths.locked(external, resume=True):
        pytest.fail("State is malformed")


@pytest.mark.parametrize("marker", ["campaign.json", "couchmix.json", "autopilot.json"])
def test_no_transcripts_in_nested_game_or_campaign(tmp_path, cart, marker):
    camp, external = paths.resolve_paths(cart, tmp_path / "run")
    with paths.locked(external, resume=False):
        paths.save(external, {"next": "play"})
        (external / "stages" / marker).write_text("{}")
        with pytest.raises(ValueError, match="stages"):
            paths.stage_log(external, "play")
    with pytest.raises(ValueError, match="stages"):
        paths.resolve_paths(cart, camp)
    with pytest.raises(ValueError, match="stages"), paths.locked(external, resume=True):
        pytest.fail("Resumed into another project")
