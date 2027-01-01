"""The reviewer sees the player's original prediction and its outcome in context."""

from pathlib import Path

from playtester import goals, state, verdicts
from playtester.campaign import CATEGORIES, SEVERITIES, init_campaign
from playtester.mcp_server import TOOLS, dispatch_tool
from playtester.session import write_json


def test_mcp_moments_replace_fun_findings_but_legacy_filters_remain():
    tools = {tool["name"]: tool for tool in TOOLS}
    for action in ("add", "update", "list"):
        fields = tools[f"campaign_finding_{action}"]["inputSchema"]["properties"]
        assert fields["category"]["enum"] == [
            c for c in CATEGORIES if action == "list" or c != "fun"
        ]
        assert fields["severity"]["enum"] == [
            s for s in SEVERITIES if action == "list" or s != "preserve"
        ]
    assert "campaign moment CAMPAIGN add" in tools["campaign_finding_add"]["description"]
    assert "impression CAMPAIGN expect" in tools["campaign_command"]["description"]


def test_mcp_impressions_reach_packet_verbatim_with_before_and_after_links(
    tmp_path, game, trial_factory
):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp)

    def command(action, *args):
        return dispatch_tool("campaign_command", {"args": ["impression", str(camp), action, *args]})

    first = trial_factory("camp/sessions/first", source="live", with_review=False)
    trace = state.read_trace(camp, "first")
    write_json(first / "trace.json", {**trace, "state": "running", "frames": trace["frames"][:1]})
    prediction = "A tap will open the <map> and pause play."
    command("expect", "--at", "first:0", "--subject", "Compass", "--expect", prediction)
    write_json(first / "trace.json", trace)
    goals.close(camp, "G01", "reached", at=["first:3"])
    pending = Path(verdicts.packet(camp)["packet"]).read_text()
    assert "I01" in pending and "open" in pending and prediction in pending
    outcome = "A line appeared and the clock kept ticking."
    note = "The line disappeared before I could follow it."
    command(
        "observe",
        "I01",
        "--at",
        "first:1",
        "--saw",
        outcome,
        "--clarity",
        "surprising",
        "--note",
        note + "\n## Next turn",
    )

    second = trial_factory("camp/sessions/second", source="live", with_review=False)
    trace = state.read_trace(camp, "second")
    trace["frames"][1]["source"] = "branch"
    write_json(second / "trace.json", {**trace, "state": "running", "frames": trace["frames"][:2]})
    command(
        "expect",
        "--at",
        "second:1",
        "--subject",
        "Arrow",
        "--expect",
        "The arrow leads home.",
        "--fresh-eyes",
        "Guest tester",
    )
    write_json(second / "trace.json", trace)
    command(
        "observe",
        "I02",
        "--at",
        "second:2",
        "--saw",
        "The arrow vanished.",
        "--clarity",
        "unclear",
    )
    assert command("list")["by_status"]["resolved"] == 2
    packet = verdicts.packet(camp)
    assert packet["items"] == ["G01"]  # Impressions are evidence for claims.
    text = Path(packet["packet"]).read_text()
    assert "### Blind first impressions" in text and "filed a finding" in text
    original, fresh = text.split("#### Fresh-eyes snap-checks")
    assert "I01" in original and "I02" not in original and "Guest tester" not in original
    assert all(s in original for s in ("Compass", prediction, outcome, note, "surprising"))
    assert f"{note}\n    ## Next turn" in original
    assert "[first:0](../sessions/first/screens/000.jpg) at boot" in original
    assert "[first:1](../sessions/first/screens/001.jpg)" in original
    assert "I02" in fresh and "Guest tester" in fresh and "unclear" in fresh
    assert "[second:1](../sessions/second/screens/001.jpg) (replayed)" in fresh
    assert "[second:2](../sessions/second/screens/002.jpg)" in fresh


def test_packet_discloses_missing_audio_even_for_older_traces(tmp_path, game, trial_factory):
    camp = tmp_path / "camp"
    init_campaign(game.repo, camp, rooms=["7"])
    trial_factory("camp/sessions/first", source="live", with_review=False)
    goals.close(camp, "G01", "reached", at=["first:3"])
    text = Path(verdicts.packet(camp)["packet"]).read_text()
    assert "Audio: Not assessed" in text and "SDL_AUDIODRIVER=dummy" in text
    assert "Blind first impressions" not in text
    second = trial_factory("camp/sessions/second", source="live", with_review=False)
    trace = state.read_trace(camp, "second")
    trace["runtime"] = {"audio": {"captured": True}}
    write_json(second / "trace.json", trace)
    assert "Audio: Not assessed" not in Path(verdicts.packet(camp)["packet"]).read_text()
