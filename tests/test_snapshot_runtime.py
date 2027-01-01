"""Exercise the full save, parallel branch and cross-cart replay path with Couchmix."""

import json
import shutil
import tarfile
from pathlib import Path

import pytest
from PIL import Image

import cli
from playtester import briefing, live, snapshots
from playtester.campaign import add_finding, compute_coverage, init_campaign
from playtester.campaign_report import render_campaign
from playtester.mcp_server import handle_message
from playtester.proxy import CONSOLE
from playtester.review import load_trace
from playtester.runtime import WEB_RUNTIME_CACHE


def tool(verb, campaign, **args):
    result = handle_message(
        {
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": f"campaign_{verb}",
                "arguments": {"campaign": str(campaign), **args},
            },
        }
    )["result"]
    assert not result["isError"], result
    info, preview = result["content"]
    assert preview["type"] == "image"
    return json.loads(info["text"])


@pytest.mark.runtime
def test_branch_then_reproduce_on_web_and_updated_cart(tmp_path, pad_game_fixture, capsys):
    if (
        not all(shutil.which(c) for c in ("labwc", "grim", "wlr-randr", "wlrctl", "bwrap", "cc"))
        or not (CONSOLE / "input/couchmix_input.py").is_file()
        or not any(WEB_RUNTIME_CACHE.glob("web-runtime-*"))
    ):
        pytest.skip("Universal Couchmix stack and web runtime required")
    repo = pad_game_fixture.repo
    # Save a counter at boot. Starting from the wrong seed changes the initial color.
    page = """<!DOCTYPE html><body style="margin:0"><script>
const prior = Number(localStorage.getItem("visits") || 0);
localStorage.setItem("visits", prior + 1);
document.body.style.background = ["red", "blue", "yellow"][prior % 3];
function tick() {
  const p = Array.from(navigator.getGamepads()).find(p => p && p.connected);
  if (p?.buttons[0].pressed) {
    document.body.style.background = "lime";
    console.error("Wrong gate");
    return;
  }
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);
</script></body>"""
    (repo / "index.html").write_text(page)
    camp = tmp_path / "campaign"
    init_campaign(repo, camp)
    hub = camp / "sessions/hub"
    live.start_session(repo, hub, boot=30)
    try:
        saved = tool("snapshot", camp, name="gate", session="hub", note="Before the fork")
    finally:
        if live.status_session(hub)["running"]:
            live.stop_session(hub)
    assert saved["snapshot"]["name"] == "gate"
    assert not live.status_session(hub)["running"]
    started = tool("branch", camp, name="gate", count=2)["branches"]
    left, right = (Path(item["session"]) for item in started)
    try:
        assert left != right
        assert briefing.next_step(camp)["resume"]["action"] == "choose"
        for item in started:
            with Image.open(item["screen"]) as img:
                assert img.getpixel((200, 200))[2] > 220
        live.act_session(left, ["wait:15", "wait:10"])
        live.watch_session(left, ["gate=0,0,100,100"])
        assert live.act_session(left, ["a:18:12"])["watch_event"]["name"] == "gate"
        live.watch_session(left, clear=True)
        assert live.status_session(right)["frame_id"] == 0
    finally:
        live.stop_session(left)
        live.stop_session(right)
    assert load_trace(left)["snapshot"] == "gate"
    assert (
        snapshots.capture(camp, "after", left.name, "After entry")["snapshot"]["parent"] == "gate"
    )
    finding = add_finding(
        camp,
        title="Wrong gate",
        category="ui",
        severity="minor",
        summary="Green screen at the gate",
        session=left.name,
        frames=[3],
    )["finding"]
    expected = compute_coverage(camp)["total_steps"]
    result = tool("reproduce", camp, finding=finding["id"])
    assert result["result"] == "matched", result
    assert result["watch"]["status"] == result["runtime_error"]["status"] == "matched"
    assert result["snapshot"] == "gate" and not result["build_changed"]
    assert load_trace(Path(result["recording"]))["frames"][1].get("sample")
    assert Path(result["sheet"]).is_file()
    standalone = tmp_path / "standalone"
    assert cli.main(["replay", str(left), str(repo), "--out", str(standalone)]) == 0
    capsys.readouterr()
    assert load_trace(standalone)["snapshot"] == "gate"
    with Image.open(standalone / "screens/000.jpg") as initial:
        assert initial.getpixel((200, 200))[2] > 220
    # The cart keeps the exact same boot scene and changes just the outcome.
    (repo / "index.html").write_text(
        page.replace("lime", "blue").replace('console.error("Wrong gate");', "")
    )
    cart = tmp_path / "updated.tar.gz"
    with tarfile.open(cart, "w:gz") as archive:
        for entry in ("couchmix.json", "index.html"):
            archive.add(repo / entry, arcname=entry)
    assert (
        cli.main(
            [
                "campaign",
                "reproduce",
                str(camp),
                "--session",
                left.name,
                "--from",
                "2",
                "--to",
                "3",
                "--target",
                str(cart),
            ]
        )
        == 0
    )
    other = json.loads(capsys.readouterr().out)
    assert other["result"] == "different" and other["build_changed"], other
    assert other["runtime_error"]["status"] == other["visual"]["status"] == "different"
    assert other["watch"]["status"] == "different"
    assert other["before"]["match"] and not other["drift"]
    assert compute_coverage(camp)["total_steps"] == expected
    assert len(briefing.next_step(camp)["recent_reproductions"]) == 2
    render_campaign(camp)
    for file in ("summary.md", "index.html"):
        text = (camp / file).read_text()
        assert "Before the fork" in text and "R002" in text and "R001" in text
