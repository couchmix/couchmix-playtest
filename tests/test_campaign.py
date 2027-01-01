"""Tests for persistent live sessions, campaign state, visuals, MCP server, and HTML/MD reports."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import cli
from playtester.campaign import (
    add_finding,
    compute_coverage,
    init_campaign,
    list_findings,
    update_finding,
    update_notebook,
)
from playtester.campaign_report import render_campaign
from playtester.film import read_index
from playtester.game import Step, load_game
from playtester.live import (
    act_session,
    crop_session,
    probe_session,
    sheet_session,
    start_session,
    status_session,
    stop_session,
    strip_session,
    watch_session,
)
from playtester.mcp_server import handle_message
from playtester.proxy import CONSOLE
from playtester.review import load_trace
from playtester.runtime import WEB_RUNTIME_CACHE
from playtester.session import run
from playtester.visuals import (
    cluster_dhashes,
    crop_image,
    dhash,
    find_closest,
    hamming,
    make_contact_sheet,
    make_strip,
)


def _sample_web_game(root: Path, slug: str = "compass") -> Path:
    repo = root / slug
    repo.mkdir(parents=True)
    (repo / "couchmix.json").write_text(
        json.dumps(
            {
                "games": {
                    slug: {
                        "title": "Test Compass",
                        "description": "Explore four rooms with gamepad buttons.",
                        "entry": "index.html",
                    }
                }
            }
        )
    )
    # Four visually distinct geometric scenes driven by Couchmix gamepad buttons (A, B, X, Y).
    (repo / "index.html").write_text("""<!doctype html><body style="margin:0;overflow:hidden;background:#081018">
<canvas id="c" width="960" height="540" style="width:100vw;height:100vh;display:block"></canvas>
<script>
const c = document.getElementById('c');
const ctx = c.getContext('2d');
let room = 0, x = 220, y = 270;
function tick() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  const p = pads[0];
  if (p) {
    if (p.buttons[0] && p.buttons[0].pressed) room = 1;
    if (p.buttons[1] && p.buttons[1].pressed) room = 2;
    if (p.buttons[2] && p.buttons[2].pressed) room = 3;
    const ax = p.axes[0] || 0;
    const ay = p.axes[1] || 0;
    if (Math.abs(ax) > 0.25) x = Math.max(60, Math.min(900, x + ax * 8));
    if (Math.abs(ay) > 0.25) y = Math.max(60, Math.min(480, y + ay * 8));
  }
  const bgs = ['#102030', '#184020', '#502020', '#382058'];
  ctx.fillStyle = bgs[room];
  ctx.fillRect(0, 0, 960, 540);
  // Distinct large geometric landmarks per room so dHash changes dramatically.
  ctx.fillStyle = '#f4d35e';
  if (room === 0) {
    ctx.fillRect(60, 40, 320, 460);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(520, 180, 380, 180);
  } else if (room === 1) {
    ctx.fillRect(540, 40, 360, 460);
    ctx.fillStyle = '#5eead4';
    ctx.fillRect(40, 340, 440, 160);
  } else if (room === 2) {
    ctx.fillRect(40, 40, 880, 150);
    ctx.fillStyle = '#fb923c';
    ctx.fillRect(280, 260, 400, 220);
  } else {
    ctx.fillRect(40, 320, 880, 180);
    ctx.fillStyle = '#e879f9';
    ctx.fillRect(40, 40, 260, 220);
  }
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(x - 35, y - 35, 70, 70);
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);
</script></body>""")
    return repo


def _pattern_image(kind: int) -> Image.Image:
    im = Image.new("RGB", (320, 180), (15, 25, 35))
    d = ImageDraw.Draw(im)
    if kind == 0:
        d.rectangle([0, 0, 160, 180], fill=(240, 220, 80))
    elif kind == 1:
        d.rectangle([160, 0, 320, 180], fill=(80, 220, 180))
    else:
        d.rectangle([0, 90, 320, 180], fill=(230, 90, 70))
    return im


def test_visuals_dhash_clustering_strips_and_crops(tmp_path):
    a = _pattern_image(0)
    a2 = _pattern_image(0)
    ImageDraw.Draw(a2).rectangle([10, 10, 14, 14], fill=(20, 20, 20))
    b = _pattern_image(1)
    c = _pattern_image(2)

    ha, ha2, hb, hc = dhash(a), dhash(a2), dhash(b), dhash(c)
    assert hamming(ha, ha2) <= 6
    assert hamming(ha, hb) > 10
    assert hamming(ha, hc) > 10
    assert len(cluster_dhashes([ha, ha2, hb, hc, hb])) == 3
    cid, dist = find_closest(ha2, [(0, ha), (1, hb)])
    assert cid == 0 and dist <= 6

    strip = make_strip([("t=0.1s", a), ("t=0.2s", b), ("t=0.3s", c)], tmp_path / "strip.png", title="Swing")
    assert strip.is_file()
    with Image.open(strip) as out:
        assert out.width > 600 and out.height > 150

    p1, p2 = tmp_path / "p1.png", tmp_path / "p2.png"
    a.save(p1)
    b.save(p2)
    sheet = make_contact_sheet([("#00", p1), ("#01", p2)], tmp_path / "sheet.png", columns=2)
    assert sheet.is_file()

    cropped = crop_image(p1, (10, 10, 90, 60), tmp_path / "crop.png", scale=2)
    with Image.open(cropped) as out:
        assert out.size == (160, 100)


def test_campaign_notebook_findings_coverage_and_reports(tmp_path):
    repo = _sample_web_game(tmp_path)
    camp = tmp_path / "camp"
    info = init_campaign(repo, camp, goal="Find visual and balance flaws")
    assert info["ok"] and info["game"] == "compass"
    assert (camp / "campaign.json").is_file()
    # Campaigns started before format 2 keep their own rules and still render.
    old = json.loads((camp / "campaign.json").read_text())
    (camp / "campaign.json").write_text(json.dumps({**old, "format": 1}))

    nb = update_notebook(
        camp,
        phase="deep-explore",
        discovered_controls={"a": "enter room 1", "ls-right": "move right"},
        explored=["Title -> Room 1"],
        add_leads=["Test drifting without paddling", "Check room 2 dialogue"],
        note="Room 1 lighting is crisp.",
    )
    assert nb["phase"] == "deep-explore"
    assert len(nb["notebook"]["leads"]) == 2
    update_notebook(camp, close_lead=("L01", "tested", "The raft sinks after 4s of drifting"))

    ev_img = camp / "evidence/bug.png"
    _pattern_image(1).save(ev_img)

    f1 = add_finding(
        camp,
        title="HUD text overlaps minimap",
        category="ui",
        severity="major",
        summary="Prompt text collides with the top-right radar box.",
        player_impact="Hard to read mission objective from the couch.",
        recommendation="Anchor prompt 24px below radar.",
        verification="Check Room 1 at 960x540.",
        evidence_files=[str(ev_img)],
        repro_inputs=["a:5:45"],
        source_ref="index.html:12",
    )["finding"]
    f2 = add_finding(
        camp,
        title="Crisp room transitions",
        category="fun",
        severity="preserve",
        summary="Instant color shift gives clear spatial feedback.",
    )["finding"]
    f3 = add_finding(
        camp,
        title="Possible softlock",
        category="crash",
        severity="blocker",
        status="hypothesis",
        summary="Thought B froze room 2.",
    )["finding"]
    assert f1["id"] == "F01" and f2["id"] == "F02" and f3["id"] == "F03"

    update_finding(camp, "F03", status="dropped", summary="Replayed; room 2 responds normally.")
    confirmed = list_findings(camp, status="confirmed")
    assert [f["id"] for f in confirmed] == ["F01", "F02"]

    cov = compute_coverage(camp)
    assert cov["findings_by_severity"]["major"] == 1
    assert cov["findings_by_status"]["dropped"] == 1

    rendered = render_campaign(camp)
    md = Path(rendered["summary_md"]).read_text()
    html = Path(rendered["index_html"]).read_text()
    assert "HUD text overlaps minimap" in md
    assert "What Worked (Preserve)" in md
    assert "Crisp room transitions" in md
    assert "Possible softlock" not in html  # dropped findings stay out of the HTML board
    assert 'data-cat="ui"' in html and 'data-sev="major"' in html
    assert "default-src 'none'" in html

    # Also verify `./playtest report <camp>` delegates cleanly to render_campaign.
    assert cli.main(["report", str(camp)]) == 0


def test_mcp_server_protocol_and_campaign_tools(tmp_path):
    repo = _sample_web_game(tmp_path)
    camp = tmp_path / "mcp-camp"

    init_resp = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp["result"]["serverInfo"]["name"] == "couchmix-playtest"

    list_resp = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"campaign_init", "live_start", "live_act", "live_probe", "live_stop", "campaign_report"} <= names

    call = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "campaign_init", "arguments": {"target": str(repo), "directory": str(camp)}},
        }
    )
    assert not call["result"]["isError"]
    payload = json.loads(call["result"]["content"][0]["text"])
    assert payload["ok"] and payload["game"] == "compass"

    bad = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "does_not_exist", "arguments": {}},
        }
    )
    assert bad["result"]["isError"]


@pytest.mark.runtime
def test_live_session_act_burst_probe_branch_and_campaign_report(tmp_path, monkeypatch):
    required = ("labwc", "grim", "wlr-randr", "bwrap", "cc")
    if (
        not all(shutil.which(cmd) for cmd in required)
        or not (CONSOLE / "input/couchmix_input.py").is_file()
        or not any(WEB_RUNTIME_CACHE.glob("web-runtime-*"))
    ):
        pytest.skip("Universal Couchmix stack + web runtime required")

    repo = _sample_web_game(tmp_path)
    camp = tmp_path / "live-camp"
    init_campaign(repo, camp)

    # A client invoking the MCP server from another project must still find the daemon.
    monkeypatch.chdir(tmp_path)
    s1 = camp / "sessions/cold-start"
    started = start_session(repo, s1, boot=20)
    try:
        assert started["ok"] and started["frame_id"] == 0
        assert Path(started["screen"]).is_file()

        st = status_session(s1)
        assert st["running"] and st["frame_id"] == 0

        # Act with motion-burst strip capture moving right + switching to room 1.
        act1 = act_session(s1, ["a:8:15", "ls-right:24"], note="Enter room 1 and move", burst=4)
        assert act1["ok"] and act1["frame_id"] == 2
        assert act1["pad_opened"] is True
        assert act1["strip"] and Path(act1["strip"]).is_file()

        # The first screen comes from the film, the second from the final freeze.
        first, last = act1["steps"]
        assert [first["ticks"], last["ticks"]] == [23, 47]
        assert "sample" not in last and "sample" not in act1
        sample = first["sample"]
        assert sample["step"] == 1 and 0 <= sample["tick"] <= first["ticks"]
        candidates = [r for r in read_index(s1) if r["step"] == 1 and r["tick"] <= first["ticks"]]
        assert sample == candidates[-1]
        film_frame = s1 / "film" / f"{sample['n']:06}.jpg"
        frames = load_trace(s1)["frames"]
        assert frames[1]["sample"] == sample and "strip" not in frames[1]
        assert (s1 / frames[1]["file"]).read_bytes() == film_frame.read_bytes()
        assert "sample" not in frames[2] and s1 / frames[2]["file"] == Path(act1["screen"])
        assert [r["frames"] for r in frames[1]["controller"]] == [8, 15]

        # The watch survives the wait. Crossing the box cuts off both the hold and its release.
        watch_session(s1, ["square=600,235,760,305@0.25"])
        held = act_session(s1, ["wait:18", "ls-right:200:12", "a:8:15"], stage="play")
        assert held["watch_event"]["name"] == "square" and held["dropped_commands"] == ["a:8:15"]
        wait, interrupted = held["steps"]
        assert wait["sample"]["step"] == wait["frame_id"] and "sample" not in interrupted
        move = Step.parse(held["input"])
        assert move.keys == ("ls-right",) and move.frames < 150 and move.rest == 0
        assert interrupted["ticks"] == wait["ticks"] + move.frames
        row = load_trace(s1)["frames"][-1]
        assert row["watch_event"] == held["watch_event"]
        assert [r["frames"] for r in row["controller"]] == [move.frames]
        watch_session(s1, clear=True)

        # Probe button B to transition into room 2.
        probed = probe_session(
            s1, controls=["b", "x"], hold=8, rest=12, stage="play", stop_on_change=True
        )
        assert load_trace(s1)["frames"][-1]["stage_before"] == "play"
        assert probed["ok"] and probed["transitioned_control"] == "b"
        assert Path(probed["sheet"]).is_file()

        # --each freezes in both rooms and returns a sheet of those two exact screens.
        each = act_session(s1, ["a:8:15", "b:8:15"], each=True)
        assert len(each["steps"]) == 2 and all("sample" not in step for step in each["steps"])
        exact = load_trace(s1)["frames"][-2:]
        assert [r["id"] for r in exact] == [step["frame_id"] for step in each["steps"]]
        # Check each room's background in a clear corner, allowing for JPEG rounding.
        for row, background in zip(exact, [(24, 64, 32), (80, 32, 32)], strict=True):
            assert "sample" not in row
            with Image.open(s1 / row["file"]) as image:
                assert image.getpixel((15, 15)) == pytest.approx(background, abs=5)
        with Image.open(each["sheet"]) as sheet:
            assert sheet.format == "PNG" and sheet.width > 600

        # Only the analog stick moves this game. Across two frozen D-pad holds the
        # picture is stationary long enough to confirm a stall and drop the third.
        stalled = act_session(
            s1, ["right:44", "right:44", "a:8:15"], each=True, stop_on_stall=True
        )
        assert stalled["watch_event"]["name"] == "stall"
        assert len(stalled["steps"]) == 2 and stalled["dropped_commands"] == ["a:8:15"]
        assert Path(stalled["sheet"]).is_file()

        # Contact sheet + crop helpers work while live.
        sh = sheet_session(s1, novel_only=True)
        assert sh["ok"] and sh["count"] >= 2 and Path(sh["sheet"]).is_file()
        cr = crop_session(Path(act1["screen"]), (0, 0, 200, 120), scale=2)
        assert cr["ok"] and Path(cr["crop"]).is_file()
    finally:
        stopped = stop_session(s1)

    assert not stopped["running"]
    assert stopped["state"] == "complete"
    assert (s1 / "report.html").is_file()
    assert (s1 / "save-snapshot/save").is_dir()
    trace1 = load_trace(s1)
    assert trace1["mode"] == "live" and trace1["controller"]["pad_opened"] is True
    assert trace1["runtime"].get("frame_summary", {}).get("total_commits", 0) > 0

    # Standalone replay preserves every original freeze, including the shortened input.
    replay_dir = tmp_path / "replay"
    run(load_game(repo), replay_dir, "replay", replay=trace1)
    replay = load_trace(replay_dir)
    assert replay["state"] == "complete"
    assert [(r["input"], r["ticks"], "sample" in r) for r in replay["frames"]] == [
        (r["input"], r["ticks"], "sample" in r) for r in trace1["frames"]
    ]

    # Branch from frame #1 of cold-start and press X instead of B (room 3!).
    s2 = camp / "sessions/branch-room3"
    started2 = start_session(repo, s2, replay_from=s1, until=1)
    try:
        assert started2["ok"] and started2["frame_id"] == 1
        assert started2["branch_reference"] == f"film at tick {sample['tick']} of {first['ticks']}"
        assert "sample" not in load_trace(s2)["frames"][1]
        act2 = act_session(s2, ["x:10:15"], note="Branch to room 3")
        assert act2["ok"] and act2["frame_id"] == 2
    finally:
        stop_session(s2)

    cov = compute_coverage(camp)
    # The strip shows what happened between the frozen screens.
    strip = strip_session(s1, 0, 2)
    assert Path(strip["strip"]).is_file() and (s1 / "film.mp4").is_file()
    assert started2["branch_drift"] is None

    assert cov["sessions_total"] == 2
    # Session 2 replayed one move of session 1. Only its own move counts.
    assert cov["total_steps"] == trace1["frames"][-1]["id"] + 1
    assert cov["sessions_complete"] == 2
    assert cov["unique_screens"] >= 4  # Room 0, Room 1, Room 2, Room 3!
    assert {"a", "b", "x", "ls-right"} <= set(cov["controls_tried"])

    add_finding(
        camp,
        title="Room 3 looks like room 1",
        category="graphics",
        severity="polish",
        summary="Branching from frame #1 cleanly tested alternate room 3.",
        session="branch-room3",
        frames=[2],
    )
    rep = render_campaign(camp)
    assert Path(rep["summary_md"]).is_file()
    assert Path(rep["index_html"]).is_file()
    assert "branch-room3" in Path(rep["index_html"]).read_text()
