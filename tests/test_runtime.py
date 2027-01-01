"""End-to-end Couchmix runtime checks and offline HTML report viewer tests."""

import json
import os
import shutil
import tarfile
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

import cli
from playtester.audit import evaluate
from playtester.game import Step, load_game
from playtester.proxy import CONSOLE
from playtester.report import index
from playtester.review import load_trace
from playtester.runtime import WEB_RUNTIME_CACHE, launch

pytestmark = pytest.mark.runtime


@pytest.fixture
def browser_path():
    selected = os.environ.get("CHROMIUM")
    with sync_playwright() as driver:
        executable = selected or driver.chromium.executable_path
        if not Path(executable).is_file():
            pytest.skip("Install Playwright Chromium or set CHROMIUM")
    return selected


@pytest.fixture
def couchmix_web_ready():
    required = ("labwc", "grim", "wlr-randr", "bwrap", "cc")
    if (
        not all(shutil.which(cmd) for cmd in required)
        or not (CONSOLE / "input/couchmix_input.py").is_file()
        or not any(WEB_RUNTIME_CACHE.glob("web-runtime-*"))
    ):
        pytest.skip("Universal Couchmix stack + web runtime required")


def test_couchmix_isolated_saves_across_trials(couchmix_web_ready, tmp_path):
    """Every Couchmix trial gets fresh disposable saves (localStorage & /save)."""
    repo = tmp_path / "freshsave"
    repo.mkdir()
    (repo / "couchmix.json").write_text(
        json.dumps({"games": {"freshsave": {"title": "Fresh Save", "entry": "index.html"}}})
    )
    (repo / "index.html").write_text("""<!doctype html><body style="margin:0;overflow:hidden">
<canvas id="c" width="960" height="540" style="width:100vw;height:100vh;display:block"></canvas>
<script>
const gl = document.getElementById('c').getContext('webgl2');
const fresh = localStorage.getItem('played') === null;
localStorage.setItem('played', 'yes');
function draw() {
  if (fresh) gl.clearColor(0, 0, 1, 1);
  else gl.clearColor(1, 0, 0, 1);
  gl.clear(gl.COLOR_BUFFER_BIT);
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script></body>""")
    g = load_game(repo, boot=20)
    for idx in range(2):
        run_dir = tmp_path / f"run-{idx}"
        run_dir.mkdir()
        with launch(g, run_dir) as r:
            im = r.step(Step.parse("wait:15"), boot=True)
            px = im.getpixel((480, 270))
            assert px[2] > 200 and px[0] < 50


def test_zero_config_game_from_directory_and_archive_to_report_and_replay(
    couchmix_web_ready, tmp_path, monkeypatch
):
    """A brand-new Couchmix game needs ZERO profile files to run, report, and replay."""
    repo = tmp_path / "harbor"
    repo.mkdir()
    (repo / "couchmix.json").write_text(
        json.dumps({"games": {"harbor": {"entry": "index.html", "title": "Test Harbor"}}})
    )
    (repo / "index.html").write_text("""<!doctype html><body style="margin:0;overflow:hidden">
<canvas id="c" width="960" height="540" style="width:100vw;height:100vh;display:block"></canvas>
<script>
const gl = document.getElementById('c').getContext('webgl2');
let lit = false;
function draw() {
  const pad = Array.from(navigator.getGamepads()).find(p => p && p.connected);
  if (pad && pad.buttons[2] && pad.buttons[2].pressed) lit = true;
  gl.clearColor(0, lit ? 1 : 0, lit ? 0 : 1, 1);
  gl.clear(gl.COLOR_BUFFER_BIT);
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script></body>""")

    # Run directly from directory path in manual mode via stdin (zero config!)
    out = tmp_path / "runs"
    answers = iter(["x:15:10", "done"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    rc = cli.main(["run", str(repo), "--mode", "manual", "--boot", "20", "--out", str(out)])
    assert rc == 0
    recorded = load_trace(out / "harbor")
    assert recorded["game"]["title"] == "Test Harbor"
    assert recorded["runtime"]["backend"] == "couchmix"
    assert json.loads((out / "study.json").read_text())[0]["unreviewed"] == 1

    # Pack into a Couchmix .tar.gz archive and replay directly against the archive!
    archive = tmp_path / "harbor-web.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(repo / "couchmix.json", arcname="couchmix.json")
        tar.add(repo / "index.html", arcname="index.html")
    replayed = tmp_path / "replayed"
    assert cli.main(["replay", str(out / "harbor"), str(archive), "--out", str(replayed)]) == 0
    for path in (out / "harbor", replayed):
        with (
            Image.open(path / "screens/000.jpg") as opening,
            Image.open(path / "screens/001.jpg") as final,
        ):
            assert opening.getpixel((480, 270))[2] > 200
            assert final.getpixel((480, 270))[1] > 200
        assert (path / "report.html").is_file()


def test_recording_and_index_work_offline(browser_path, trial_factory, tmp_path):
    trial = trial_factory()
    index(tmp_path)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=browser_path)
        page = browser.new_page(offline=True)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto((tmp_path / "index.html").as_uri())
        page.locator(".tile").first.click()
        assert page.url == (trial / "report.html").as_uri()
        assert page.locator("#position").inner_text() == "#2 / 8"
        page.locator("#next").click()
        assert page.locator("#position").inner_text() == "#3 / 8"
        page.keyboard.press("ArrowLeft")
        assert page.locator("#position").inner_text() == "#2 / 8"
        page.locator("a[data-i='8']").first.click()
        assert page.locator("#frame").get_attribute("src") == "screens/008.jpg"
        # wait_for_function polls with eval, which the page's security policy blocks.
        page.eval_on_selector("#frame", "image => image.decode()")
        assert page.eval_on_selector("#frame", "image => image.naturalWidth") == 960
        for width in (390, 1280):
            page.set_viewport_size({"width": width, "height": 780})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.goto((trial / "blind.html").as_uri())
        assert page.locator("#position").inner_text() == "#0 / 8"
        assert "First light" not in page.content()
        page.locator("[data-check=start]").select_option("seen")
        page.locator("#next").click()
        page.locator("#next").click()
        page.locator("[data-cite=start]").click()
        page.locator("[data-check=water]").select_option("unknown")
        with page.expect_download() as download:
            page.get_by_text("Download labels.csv").click()
        download.value.save_as(trial / "labels.csv")
        result = evaluate(trial)
        assert result["excluded"] == {"ambiguous_checks": 1}
        assert result["by_event"]["fake/start"]["model"]["recall"] == 1
        assert result["evidence"][0]["label_frame"] == 2
        assert not errors
        browser.close()


def test_preference_form_blinding_and_reverse_labels(browser_path, trial_factory, tmp_path):
    from playtester.comparison import QUESTIONS, compare, vote_summary
    from playtester.report import pair_page

    class Reviewer:
        model = "private test"

        def ask(self, *args, **kwargs):
            return {
                key: {"a": 0, "b": 0, "choice": "A", "reason": "model prediction"}
                for key in QUESTIONS
            }

    a, b = trial_factory("condition-a"), trial_factory("condition-b")
    folder = tmp_path / "comparison"
    compare(a, b, folder, Reviewer())
    pair_page(folder)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=browser_path)
        page = browser.new_page(offline=True)
        page.goto((folder / "comparison.html").as_uri())
        page.get_by_text("Blank ballot").click()
        assert "model prediction" not in page.content()
        assert "condition-a" not in page.content()
        assert page.locator("#save").is_disabled()
        for order in ("BA", "AB"):
            page.locator("#order").select_option(order)
            for question, answer in zip(
                QUESTIONS, ("first", "second", "tie", "neither"), strict=True
            ):
                page.locator("#" + question).select_option(answer)
            page.get_by_text("Add response").click()
        with page.expect_download() as downloaded:
            page.locator("#save").click()
        downloaded.value.save_as(folder / "votes.csv")
        counts = vote_summary(folder)
        assert counts["order"] == {"AB": 1, "BA": 1}
        assert counts["dimensions"]["usability"]["by_order"]["BA"]["B"] == 1
        assert counts["dimensions"]["difficulty"]["by_order"]["BA"]["A"] == 1
        assert counts["dimensions"]["frustration"]["votes"]["tie"] == 2
        assert counts["dimensions"]["fun"]["votes"]["neither"] == 2
        browser.close()


def test_filter_multiple_games_and_excluded_trials(browser_path, trial_factory, tmp_path):
    from playtester.session import write_json

    trial_factory("one")
    for name in ("two", "three"):
        folder = trial_factory(name, with_review=False)
        t = load_trace(folder)
        t["game"].update(slug="new", title="New & Different")
        if name == "two":
            t["state"] = "interrupted"
        write_json(folder / "trace.json", t)
    write_json(
        tmp_path / "batch.json",
        {"games": [{"profile": {"slug": "new"}, "source": {"revision": "changed"}}]},
    )
    index(tmp_path)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=browser_path)
        page = browser.new_page(offline=True)
        page.goto((tmp_path / "index.html").as_uri())
        assert page.locator("#count").inner_text() == "2 complete · 1 interrupted"
        page.locator("#game").select_option("New & Different")
        assert page.locator("#count").inner_text() == "1 complete · 1 interrupted"
        assert page.locator(".tile:visible").count() == 2
        assert page.locator("#moments").is_hidden()
        assert page.locator(".notice").is_visible()
        assert page.locator("tbody tr:visible").count() == 2
        page.locator("#game").select_option("Local Trial")
        assert page.locator("#moments").is_visible()
        assert page.locator(".notice").is_hidden()
        page.set_viewport_size({"width": 390, "height": 780})
        assert page.locator("#moments .scroll").evaluate("(e) => e.scrollWidth <= e.clientWidth")
        assert page.locator("#count").inner_text() == "1 complete"
        page.locator("#game").select_option("")
        assert page.locator(".tile:visible").count() == 3
        browser.close()


def test_offline_campaign_evidence_and_session_viewer(browser_path, game, trial_factory, tmp_path):
    from playtester import state, verdicts
    from playtester.campaign import add_finding, init_campaign
    from playtester.campaign_report import render_campaign

    camp = tmp_path / "campaign"
    init_campaign(game.repo, camp, rooms=["3"])
    trial = trial_factory("campaign/sessions/first try", source="live", with_review=False)
    add_finding(
        camp,
        title="The sign covers the exit",
        category="ui",
        severity="minor",
        summary="The door is hidden until the sign fades.",
        recommendation="Move the sign above the door.",
        session="first try",
        frames=list(range(1, 9)),
    )
    verdicts.submit(
        camp,
        "F01",
        "upheld",
        reviewer="Jo",
        relation="other-model",
        severity="minor",
        checked="Compared screenshots",
        reason="Door obscured",
    )
    # Rebuilding an older campaign also updates its linked HTML without redoing its data.
    (trial / "report.html").write_text("old viewer")
    os.utime(trial / "report.html", (1, 1))
    state.save(trial, "summary", {"original": True})
    render_campaign(camp)
    assert state.load(trial, "summary", {}) == {"original": True}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=browser_path)
        page = browser.new_page(offline=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((camp / "index.html").as_uri())
        assert page.locator(".sections a").first.get_attribute("href") == "#problems"
        assert page.locator(".sections a").evaluate_all(
            "links => links.every(a => !!document.querySelector(a.hash))"
        )
        finding = page.locator("#F01")
        assert finding.locator("img:visible").count() == 1
        finding.get_by_role("button", name="Previous evidence").click()
        assert finding.locator("img:visible").get_attribute("src").endswith("008.jpg")
        finding.get_by_role("button", name="Next evidence").click()
        assert finding.locator("img:visible").get_attribute("src").endswith("001.jpg")
        finding.get_by_text("View all").click()
        assert finding.locator("img:visible").count() == 8
        finding.get_by_text("Single view").click()
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 780})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator("#sessions .scroll").evaluate(
                "el => el.scrollWidth <= el.clientWidth"
            )
        # The last sections of short reports can all fit in the same viewport.
        page.set_viewport_size({"width": 1280, "height": 2400})
        for name in ("sessions", "coverage"):
            link = page.locator(f'.sections a[href="#{name}"]')
            link.click()
            page.locator(f'.sections a[href="#{name}"][aria-current="location"]').wait_for(
                timeout=2000
            )
        finding.locator("summary").click()
        finding.get_by_role("link", name="#5").click()
        assert page.locator("#position").inner_text() == "#5 / 8"
        assert not errors
        browser.close()
