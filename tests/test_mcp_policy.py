"""Exercise tool permissions through both MCP routes and the real campaign operations."""

import tempfile
from pathlib import Path

import pytest

from playtester import campaign_cli, mcp_server, state
from playtester.campaign import init_campaign
from playtester.mcp_policy import Access
from playtester.mcp_server import dispatch_tool, handle_message
from playtester.session import write_json

REVIEW = [
    "submit",
    "F01",
    "--reviewer",
    "inspector",
    "--relation",
    "other-model",
    "--verdict",
    "upheld",
    "--checked",
    "final screen",
    "--reason",
    "visible overlap",
]


@pytest.fixture
def camp(tmp_path, game, trial_factory):
    path = tmp_path / "camp"
    init_campaign(game.repo, path)
    trial_factory("camp/sessions/one", source="live", with_review=False)
    return path


def cmd(access, camp, command, *words):
    return dispatch_tool("campaign_command", {"args": [command, str(camp), *words]}, access)


def tool(access, camp, command, **kwargs):
    return dispatch_tool("campaign_" + command, {"campaign": str(camp), **kwargs}, access)


def files(camp):
    return {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()}


@pytest.mark.parametrize("role", [None, "blind-player", "player", "reviewer"])
@pytest.mark.parametrize(
    "words", [("answer", "M01", "fun", "--by", "tester"), ("import", "answers.json")]
)
def test_no_mcp_votes_even_without_scope(camp, role, words):
    with pytest.raises(ValueError, match="humans"):
        cmd(Access(role=role), camp, "moment", *words)


@pytest.mark.parametrize("phase", ["critique", "confirm", "done"])
def test_blind_phase_and_stopped_recovery(camp, phase):
    access = Access(camp, "blind-player")
    with pytest.raises(ValueError, match="blind-player"):
        tool(access, camp, "note", phase=phase)
    record = state.load(camp, "campaign", {})
    state.save(
        camp, "campaign", {**record, "phase": "stopped-early", "stopped": {"previous": phase}}
    )
    with pytest.raises(ValueError, match="Blind play"):
        tool(access, camp, "resume", fresh=True)
    with pytest.raises(ValueError, match="Blind play"):
        cmd(access, camp, "resume", "--fresh")


@pytest.mark.parametrize("role", ["blind-player", "player"])
def test_player_cannot_self_review(camp, role):
    access = Access(camp, role)
    with pytest.raises(ValueError, match="own review"):
        cmd(access, camp, "review", *REVIEW)
    assert cmd(access, camp, "review", "list")["reviews"] == []
    assert cmd(access, camp, "review", "packet")["ok"]
    assert tool(access, camp, "note", phase="deep-explore")["ok"]


@pytest.mark.parametrize(
    "words", [["extract"], ["read"], ["status"], ["stop", "--reason", "reason"]]
)
def test_blind_story(camp, words):
    with pytest.raises(ValueError, match="blind-player"):
        cmd(Access(role="blind-player"), camp, "story", *words)


def test_player_can_critique_and_reviewer_can_submit(camp, monkeypatch):
    monkeypatch.setattr(mcp_server, "update_notebook", lambda path, **kw: kw)
    monkeypatch.setattr(campaign_cli, "run", lambda args: vars(args))
    access = Access(camp, "player")
    assert tool(access, camp, "note", phase="critique")["phase"] == "critique"
    assert cmd(access, camp, "story", "extract")["action"] == "extract"
    result = cmd(Access(camp, "reviewer"), camp, "review", *REVIEW)
    assert result["reviewer"] == "inspector" and result["verdict"] == "upheld"


def test_reviewer_inspection_never_changes_files(camp):
    access = Access(camp, "reviewer")
    before = files(camp)
    for command in ("next", "coverage", "finding_list"):
        assert tool(access, camp, command)
    for command in ("goal", "attempt"):
        assert tool(access, camp, command, action="list") == cmd(access, camp, command, "list")
    for command in ("watch", "review", "stress"):
        assert cmd(access, camp, command, "list")["ok"]
    session = camp / "sessions/one"
    sheet = dispatch_tool("live_sheet", {"session": str(session), "frames": [1, 2]}, access)[
        "sheet"
    ]
    assert Path(sheet).is_file() and not Path(sheet).is_relative_to(camp)
    crop = {"source": str(session / "screens/001.jpg"), "box": [0, 0, 20, 20]}
    response = handle_message(
        {"method": "tools/call", "params": {"name": "live_crop", "arguments": crop}}, access
    )
    assert response["result"]["content"][1]["type"] == "image"
    with pytest.raises(ValueError, match="temporary"):
        dispatch_tool("live_crop", {**crop, "out_path": str(camp / "evidence/custom.png")}, access)
    assert before == files(camp)


def test_reviewer_allowlist(camp):
    access = Access(camp, "reviewer")
    listed = handle_message({"method": "tools/list"}, access)["result"]["tools"]
    assert "live_act" not in [t["name"] for t in listed]
    before = files(camp)
    for command, params in [
        ("goal", {"action": "reopen", "goal_id": "G01"}),
        ("attempt", {"action": "remove", "attempt_id": "A01", "reason": "test"}),
        ("finding_update", {"finding_id": "F01", "summary": "changed"}),
        ("impression", {"action": "list"}),
        ("resume", {}),
        ("report", {}),
    ]:
        with pytest.raises(ValueError, match="reviewer"):
            tool(access, camp, command, **params)
    for command, words in [
        ("goal", ["reopen", "G01"]),
        ("attempt", ["remove", "A01", "--reason", "test"]),
        ("watch", ["prepare"]),
        ("review", ["packet"]),
        ("story", ["extract"]),
        ("resume", []),
    ]:
        with pytest.raises(ValueError, match="reviewer"):
            cmd(access, camp, command, *words)
    with pytest.raises(ValueError, match="reviewer"):
        dispatch_tool(
            "live_act", {"session": str(camp / "sessions/one"), "commands": ["a:10"]}, access
        )
    assert files(camp) == before


@pytest.mark.parametrize("role", [None, "player", "blind-player", "reviewer"])
def test_pin_applies_to_all_routes(camp, game, tmp_path, role):
    access = Access(camp, role)
    other = tmp_path / "other"
    init_campaign(game.repo, other)
    with pytest.raises(ValueError, match="unavailable"):
        dispatch_tool("campaign_init", {"directory": str(other), "target": str(game.repo)}, access)
    with pytest.raises(ValueError, match="pinned"):
        cmd(access, other, "goal", "list")
    with pytest.raises(ValueError, match="pinned"):
        tool(access, other, "goal", action="list")
    with pytest.raises(ValueError, match="outside"):
        dispatch_tool("live_status", {"session": str(other / "sessions/one")}, access)
    assert tool(access, camp, "goal", action="list")["ok"]


@pytest.mark.parametrize("pinned", [False, True])
def test_scoped_launch_and_reproduction_use_recorded_build(
    camp, game, tmp_path, monkeypatch, pinned
):
    access = Access(camp if pinned else None, "blind-player")
    args = {"directory": str(camp / "sessions/two"), "target": str(game.repo)}
    monkeypatch.setattr(
        mcp_server, "start_session", lambda target, folder, **kw: dict(target=target, **kw)
    )
    result = dispatch_tool("live_start", args, access)
    assert result["target"] == str(game.repo)
    assert result["build_dir"] == game.app_root and result["slug"] == game.slug
    for field in ("directory", "target", "slug", "build_dir", "save_from", "replay_from"):
        with pytest.raises(ValueError, match="campaign|recorded"):
            dispatch_tool("live_start", {**args, field: str(tmp_path)}, access)
    with pytest.raises(ValueError, match="recorded"):
        tool(access, camp, "reproduce", finding="F01", target=str(tmp_path))
    with pytest.raises(ValueError, match="recorded"):
        cmd(access, camp, "reproduce", "F01", "--dir", str(tmp_path))


def test_external_paths_do_not_become_evidence(camp, tmp_path):
    access = Access(camp)
    bad = tmp_path / "image.png"
    bad.write_bytes(b"outside")
    link = camp / "evidence/link.png"
    link.symlink_to(bad)
    hard = camp / "evidence/linked.png"
    hard.hardlink_to(bad)
    for path in (link, hard, bad, camp / "campaign.json", camp / "evidence/../evidence/a.png"):
        with pytest.raises(ValueError, match="campaign"):
            dispatch_tool("live_crop", {"source": str(path), "box": [0, 0, 5, 5]}, access)
        with pytest.raises(ValueError, match="campaign"):
            tool(access, camp, "look", surface="world", image=str(path), note="test")
        with pytest.raises(ValueError, match="campaign"):
            cmd(access, camp, "look", "world", "--image", str(path), "--note", "test")
        with pytest.raises(ValueError, match="campaign"):
            tool(access, camp, "finding_update", finding_id="F01", evidence_files=[str(path)])
    with pytest.raises(ValueError, match="campaign"):
        cmd(access, camp, "reel", "--export-mp4", str(tmp_path / "outside.mp4"))
    with pytest.raises(ValueError, match="campaign"):
        cmd(access, camp, "watch", "prepare", "--out-dir", str(tmp_path / "out"))
    assert bad.read_bytes() == b"outside"


def test_live_links_and_destinations(camp, tmp_path):
    access = Access(camp)
    session = camp / "sessions/one"
    args = {"session": str(session)}
    raw = session / "screens/001.jpg"
    for path in (tmp_path / "out.png", raw, session / "live.json", camp / "evidence/bad.json"):
        with pytest.raises(ValueError, match="outside|unused"):
            dispatch_tool("live_sheet", {**args, "out_path": str(path)}, access)
    out = camp / "evidence/sheet.png"
    assert dispatch_tool("live_sheet", {**args, "out_path": str(out)}, access)["sheet"] == str(out)
    with pytest.raises(ValueError, match="unused"):
        dispatch_tool("live_sheet", {**args, "out_path": str(out)}, access)
    raw.unlink()
    raw.symlink_to(out)
    with pytest.raises(ValueError, match="outside"):
        dispatch_tool("live_sheet", args, access)
    (camp / "sessions/alias").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="outside"):
        dispatch_tool(
            "live_act", {"session": str(camp / "sessions/alias"), "commands": ["a:10"]}, access
        )
    with pytest.raises(ValueError, match="outside"):
        tool(access, camp, "resume", save_from="../other")
    with pytest.raises(ValueError, match="outside"):
        cmd(access, camp, "resume", "--save-from", "../other")


@pytest.mark.parametrize("role", ["blind-player", "reviewer"])
def test_streamed_images_allow_only_internal_sample_links(camp, tmp_path, role):
    access = Access(camp, role)
    session = camp / "sessions/one"
    sample = session / "screens/001.jpg"
    sample.unlink()
    sample.hardlink_to(session / "screens/000.jpg")
    film = session / "film"
    film.mkdir(exist_ok=True)
    (film / "000002.jpg").hardlink_to(sample)
    crop = {"source": str(sample), "box": [0, 0, 10, 10]}
    assert dispatch_tool("live_crop", crop, access)["ok"]
    assert dispatch_tool("live_sheet", {"session": str(session)}, access)["ok"]
    other = film / "１２３.jpg"
    other.hardlink_to(sample)
    with pytest.raises(ValueError, match="Linked file"):
        dispatch_tool("live_crop", crop, access)
    other.unlink()
    (tmp_path / "elsewhere.jpg").hardlink_to(sample)
    with pytest.raises(ValueError, match="Linked file"):
        dispatch_tool("live_crop", crop, access)
    with pytest.raises(ValueError, match="Linked file"):
        dispatch_tool("live_sheet", {"session": str(session)}, access)


def test_live_metadata_and_implicit_seed_are_scoped(camp, game):
    access = Access(camp, "blind-player")
    folder = camp / "sessions/one"
    (folder / "live.json").write_text('{"socket":"/tmp/other.sock"}')
    with pytest.raises(ValueError, match="different session"):
        dispatch_tool("live_status", {"session": str(folder)}, access)
    (folder / "trace.json").write_text('{"save_from":"/other/save"}')
    args = {
        "target": str(game.repo),
        "directory": str(camp / "sessions/two"),
        "replay_from": str(folder),
    }
    with pytest.raises(ValueError, match="outside"):
        dispatch_tool("live_start", args, access)


def test_role_only_reviewer_can_magnify_a_temporary_sheet(camp):
    access = Access(role="reviewer")
    before = files(camp)
    sheet = dispatch_tool(
        "live_sheet", {"session": str(camp / "sessions/one"), "frames": [2]}, access
    )["sheet"]
    crop = dispatch_tool("live_crop", {"source": sheet, "box": [0, 0, 10, 10]}, access)["crop"]
    assert Path(crop).is_file() and files(camp) == before


def test_reel_export_uses_the_validated_absolute_path(camp, tmp_path, monkeypatch):
    access = Access(camp, "player")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(camp / "evidence")
    monkeypatch.setattr(campaign_cli, "run", lambda args: args.export_mp4)
    with pytest.raises(ValueError, match="outside"):
        cmd(access, camp, "reel", "--export-mp4", "~/escape.mp4")
    assert cmd(access, camp, "reel", "--export-mp4", "movie.mp4") == camp / "evidence/movie.mp4"


@pytest.mark.parametrize(
    ("name", "key", "relative"),
    [
        ("campaign_snapshot", "screen", "snapshots/start/screen.jpg"),
        ("campaign_reproduce", "sheet", "reproductions/R001/comparison.png"),
        ("campaign_command", "sheet", "difficulty/D01/hotspots.png"),
    ],
)
def test_generated_previews_keep_inline_images_without_expanding_crop_access(
    camp, name, key, relative
):
    access = Access(camp, "player")
    path = camp / relative
    path.parent.mkdir(parents=True)
    path.write_bytes((camp / "sessions/one/screens/001.jpg").read_bytes())
    payload = {key: str(path)}
    assert mcp_server._content(name, payload, access)[1]["type"] == "image"
    with pytest.raises(ValueError, match="outside"):
        dispatch_tool("live_crop", {"source": str(path), "box": [0, 0, 10, 10]}, access)
    path.unlink()
    path.symlink_to(camp / "sessions/one/screens/001.jpg")
    assert len(mcp_server._content(name, payload, access)) == 1


@pytest.mark.parametrize("pinned", [False, True])
def test_ending_blind_play_retires_live_tools_too(camp, game, monkeypatch, pinned):
    access = Access(camp if pinned else None, "blind-player")
    session = camp / "sessions/one"
    state.save(camp, "campaign", {**state.load(camp, "campaign", {}), "phase": "critique"})
    monkeypatch.setattr(mcp_server, "start_session", lambda *a, **kw: pytest.fail("Launched"))
    before = files(camp)
    for name, args in (
        ("live_start", {"target": str(game.repo), "directory": str(camp / "sessions/new")}),
        ("live_act", {"session": str(session), "commands": ["a:10"]}),
        ("live_status", {"session": str(session)}),
        ("live_sheet", {"session": str(session)}),
        ("live_crop", {"source": str(session / "screens/001.jpg"), "box": [0, 0, 10, 10]}),
    ):
        with pytest.raises(ValueError, match="Blind play"):
            dispatch_tool(name, args, access)
    assert files(camp) == before


@pytest.mark.parametrize("inside_campaign", [False, True])
def test_reviewer_previews_follow_the_resolved_temporary_directory(
    camp, tmp_path, monkeypatch, inside_campaign
):
    link = tmp_path / "alias"
    base = (camp if inside_campaign else tmp_path) / "real"
    base.mkdir()
    link.symlink_to(base, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(link))
    access = Access(camp, "reviewer")
    before = files(camp)
    sheet = dispatch_tool(
        "live_sheet", {"session": str(camp / "sessions/one"), "frames": [1]}, access
    )
    assert mcp_server._content("live_sheet", sheet, access)[1]["type"] == "image"
    crop = dispatch_tool("live_crop", {"source": sheet["sheet"], "box": [0, 0, 10, 10]}, access)
    assert mcp_server._content("live_crop", crop, access)[1]["type"] == "image"
    assert files(camp) == before
    access.close()
    assert not Path(sheet["sheet"]).exists() and not Path(crop["crop"]).exists()


@pytest.mark.parametrize("finding", [False, True])
def test_reproduce_validates_inherited_save_for_both_entry_points(
    camp, tmp_path, monkeypatch, finding
):
    access = Access(camp, "player")
    folder = camp / "sessions/one"
    state.save(camp, "findings", [{"id": "F01", "session": "one", "frames": [2]}])
    trace = state.load(folder, "trace", {})
    write_json(folder / "trace.json", {**trace, "save_from": str(tmp_path / "other")})
    monkeypatch.setattr(mcp_server.reproduce, "reproduce", lambda *a, **kw: kw)
    typed = {"finding": "F01"} if finding else {"session": "one", "from": 0, "to": 2}
    words = ["F01"] if finding else ["--session", "one", "--from", "0", "--to", "2"]
    with pytest.raises(ValueError, match="outside"):
        tool(access, camp, "reproduce", **typed)
    with pytest.raises(ValueError, match="outside"):
        cmd(access, camp, "reproduce", *words)
    # An explicit snapshot replaces the inherited save on both routes.
    assert tool(access, camp, "reproduce", snapshot="local", **typed)["snapshot"] == "local"
    assert cmd(access, camp, "reproduce", *words, "--snapshot", "local")["snapshot"] == "local"


def test_review_list_respects_the_campaign_format(camp):
    state.save(camp, "campaign", {**state.load(camp, "campaign", {}), "format": 1})
    with pytest.raises(ValueError, match="old format"):
        cmd(Access(camp, "reviewer"), camp, "review", "list")


def test_reject_regular_file_as_launch_directory_and_padded_session(camp, game, monkeypatch):
    access = Access(camp, "player")
    path = camp / "sessions/file"
    path.write_text("untouched")
    monkeypatch.setattr(mcp_server, "start_session", lambda *a, **kw: pytest.fail("Launched"))
    with pytest.raises(ValueError, match="directory"):
        dispatch_tool("live_start", {"target": str(game.repo), "directory": str(path)}, access)
    monkeypatch.setattr(mcp_server, "update_finding", lambda *a, **kw: kw)
    with pytest.raises(ValueError, match="session"):
        tool(access, camp, "finding_update", finding_id="F01", session=" one ")
