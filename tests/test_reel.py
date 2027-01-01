"""Exercise the reel over HTTP, including LAN policy on a loopback socket."""

import json
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from threading import Barrier, Thread
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from playtester import campaign_report, film, moments, reel, state
from playtester.campaign import init_campaign

CLIP = b"0123456789"
POSTER = b"preview"


@pytest.fixture
def camp(tmp_path, game):
    folder = tmp_path / "camp"
    init_campaign(game.repo, folder)
    (folder / "moments").mkdir()
    rows = []
    for key, guess in (("M01", "delight"), ("M02", "tedium")):
        clip, preview = f"moments/{key}.mp4", f"moments/{key}.png"
        (folder / clip).write_bytes(CLIP)
        (folder / preview).write_bytes(POSTER)
        rows.append(
            {
                "id": key,
                "title": f"Leap {key}",
                "guess": guess,
                "why": "Secret prediction",
                "question": "How was the jump?",
                "seconds": 2,
                "has_audio": key == "M01",
                "clip": clip,
                "preview": preview,
                "answers": [],
            }
        )
    state.save(folder, "moments", rows)
    return folder


@pytest.fixture
def live(camp, request):
    with reel.server(camp, **getattr(request, "param", {})) as server:
        assert server.server_address[0] == "127.0.0.1"
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def vote(camp):
    created = state.load(camp, "campaign", {})["created"]
    return {
        "campaign": created,
        "moment_id": "M01",
        "verdict": "fun",
        "by": "Jo",
        "comment": "Nice jump",
    }


def request(live, path="", *, method="GET", data=None, headers=None):
    url = urlsplit(live.url)
    defaults = {}
    if data is not None:
        method = "POST"
        defaults = {"Content-Type": "application/json", "Origin": f"{url.scheme}://{url.netloc}"}
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
    fields = defaults | (headers or {})
    target = path if path.startswith("/") else url.path + path
    with closing(HTTPConnection(*live.server_address, timeout=10)) as client:
        client.request(method, target, data, {k: v for k, v in fields.items() if v is not None})
        with client.getresponse() as result:
            if result.status in (206, 416):
                assert result.version == 11
                assert result.headers["Connection"] == "close"
            return result.status, result.headers, result.read()


def submit(live, vote):
    status, _, body = request(
        live, "api/answer", data=vote, headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert status == 200, body
    return json.loads(body)


def test_refuse_unsafe_binds_before_opening_socket(camp, monkeypatch):
    monkeypatch.setattr(socket.socket, "bind", lambda *_: pytest.fail("unsafe bind"))
    for port in (22, 2222, 3773, 8188, 13305):
        with pytest.raises(ValueError):
            reel.server(camp, port=port)
    for host, lan in (("localhost", True), ("192.0.2.1", False), ("0.0.0.0", True), ("::", True)):
        with pytest.raises(ValueError):
            reel.server(camp, host=host, lan=lan)


@pytest.mark.parametrize("live", [{}, {"lan": True}], indirect=True, ids=["local", "lan"])
def test_token_host_and_logs(camp, live, vote, capsys):
    path = urlsplit(live.url).path
    assert path.startswith("/r/") and path.endswith("/")
    token = path.split("/")[2]
    assert len(token) >= 24
    with reel.server(camp) as other:
        assert token not in other.url
    status, headers, _ = request(live)
    assert status == 200 and headers["Referrer-Policy"] in ("strict-origin", "no-referrer")
    for prefix in ("/", "/r/wrong/"):
        assert request(live, prefix)[0] in (403, 404)
        assert request(live, prefix + "clip/M01", method="HEAD")[0] in (403, 404)
        assert request(live, prefix + "api/answer", data=vote)[0] in (403, 404)
    bad = {"Host": f"other.example:{live.server_address[1]}"}
    assert request(live, "clip/M01", headers=bad)[0] in (403, 404)
    assert request(live, "api/answer", data=vote, headers=bad)[0] in (403, 404)
    assert not state.load(camp, "moments", [])[0]["answers"]
    out, err = capsys.readouterr()
    assert token not in out + err


def test_only_valid_reel_links_redirect_to_trailing_slash(live):
    path = urlsplit(live.url).path
    for method in ("GET", "HEAD"):
        status, headers, _ = request(live, path.rstrip("/"), method=method)
        assert status == 308 and headers["Location"] in (path, live.url)
        assert request(live, "/r/wrong", method=method)[0] == 404


def test_accept_json_vote_with_charset(live, vote):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    assert request(live, "api/answer", data=vote, headers=headers)[0] == 200


def test_reject_cross_origin_and_invalid_votes(camp, live, vote):
    before = (camp / "moments.json").read_bytes()
    for headers in (
        {"Origin": None},
        {"Origin": live.url},
        {"Origin": "https://other.example"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Content-Type": None},
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/jsonp"},
    ):
        assert 400 <= request(live, "api/answer", data=vote, headers=headers)[0] < 500, headers
    for invalid in (
        b"{",
        json.dumps(vote).encode() + b" " * 9000,
        [],
        {},
        dict(vote, campaign="stale"),
        dict(vote, moment_id="M99"),
        dict(vote, moment_id="../M01"),
        dict(vote, verdict="great"),
        dict(vote, by=" "),
        dict(vote, by="a" * 65),
        dict(vote, comment="a" * 501),
        dict(vote, comment=42),
    ):
        assert 400 <= request(live, "api/answer", data=invalid)[0] < 500, invalid
    assert (camp / "moments.json").read_bytes() == before


def test_media_is_limited_to_listed_moments_and_canonical_files(camp, live):
    (camp / "moments/M99.mp4").write_bytes(CLIP)
    for path in (
        "clip/M99",
        "poster/M99",
        "clip/M01.mp4",
        "moments/M01.mp4",
        "campaign.json",
        "clip/../campaign.json",
        "poster/%2e%2e%2fcampaign.json",
        "clip/M01/extra",
    ):
        assert request(live, path)[0] in (403, 404), path
    clip = camp / "moments/M01.mp4"
    clip.unlink()
    clip.symlink_to(camp / "campaign.json")
    rows = state.load(camp, "moments", [])
    rows[0]["preview"] = "moments/M02.png"
    state.save(camp, "moments", rows)
    for path in ("clip/M01", "poster/M01"):
        assert request(live, path)[0] in (403, 404)


def test_live_reel_probes_missing_audio_only_for_canonical_clips(camp, live, monkeypatch):
    rows = state.load(camp, "moments", [])
    del rows[0]["has_audio"]
    rows.append(dict(rows[0], id="M03"))  # Ledger points to M01's clip.
    rows.append(dict(rows[0], id="M04", clip="moments/M04.mp4"))
    (camp / "moments/M04.mp4").symlink_to(camp / rows[0]["clip"])
    state.save(camp, "moments", rows)
    probe = Mock(return_value=True)
    monkeypatch.setattr(film, "has_audio", probe)
    status, _, body = request(live)
    assert status == 200 and body.count(b"Sound</span>") == 1
    probe.assert_called_once_with(camp / rows[0]["clip"])
    assert state.load(camp, "moments", []) == rows


def test_head_and_video_byte_ranges(live):
    for path, mime, payload in (
        ("clip/M01", "video/mp4", CLIP),
        ("poster/M01", "image/png", POSTER),
    ):
        for method in ("GET", "HEAD"):
            status, headers, body = request(live, path, method=method)
            assert status == 200 and headers.get_content_type() == mime
            assert int(headers["Content-Length"]) == len(payload)
            assert body == (payload if method == "GET" else b"")
    for span, start, end in (("0-1", 0, 1), ("4-", 4, 9), ("-3", 7, 9), ("8-99", 8, 9)):
        status, headers, body = request(live, "clip/M01", headers={"Range": f"bytes={span}"})
        assert status == 206 and headers["Accept-Ranges"] == "bytes"
        assert headers["Content-Range"] == f"bytes {start}-{end}/{len(CLIP)}"
        assert int(headers["Content-Length"]) == end - start + 1
        assert body == CLIP[start : end + 1]
    for span in ("10-", "3-1", "-0"):
        status, headers, _ = request(live, "clip/M01", headers={"Range": f"bytes={span}"})
        assert status == 416 and headers["Content-Range"] == f"bytes */{len(CLIP)}"


def test_reveal_only_after_vote_and_track_progress_by_person(camp, live, vote):
    campaign_report.render_campaign(camp)
    offline = (camp / "index.html").read_text()
    status, _, body = request(live)
    assert status == 200 and "answers.json" in offline
    for page in (offline, body.decode()):
        assert "How was the jump?" in page
        assert "delight" not in page.lower() and "tedium" not in page.lower()
        assert "Secret prediction" not in page
    result = submit(live, vote)
    assert result["ok"] and result["moment_id"] == "M01"
    assert result["verdict"] == "fun" and result["guess"] == "delight"
    assert (result["judged"], result["total"]) == (1, 2)
    assert result["protected"] == [{"id": "M01", "title": "Leap M01"}]
    (answer,) = result["answers"]
    assert answer["id"] == "M01" and answer["verdict"] == "fun"
    assert answer["guess"] == "delight" and answer["why"] == "Secret prediction"
    assert answer["comment"] == vote["comment"]
    updated = (camp / "index.html").read_text().lower()
    assert "delight" in updated and "tedium" not in updated
    assert b"delight" not in request(live)[2]
    second = submit(
        live, dict(vote, by="A" * 64, comment="x" * 500, moment_id="M02", verdict="fine")
    )
    assert second["judged"] == 1 and second["protected"] == []
    assert [a["id"] for a in second["answers"]] == ["M02"]
    revised = submit(live, dict(vote, by="jo", verdict="dull"))
    assert revised["judged"] == 1 and revised["protected"] == []
    assert [a["verdict"] for a in state.load(camp, "moments", [])[0]["answers"]] == ["dull"]


@pytest.mark.parametrize("live", [{"by": "Jo"}], indirect=True)
def test_named_reel_restores_only_this_voters_guesses(camp, live, vote):
    moments.answer(camp, "M02", "dull", by="Sam")
    assert request(live, "api/answer", data=dict(vote, by="Sam"))[0] == 403
    del vote["by"]
    vote["comment"] = "</script><b>test</b>"
    assert request(live, "api/answer", data=vote)[0] == 200
    status, _, body = request(live)
    assert status == 200 and b"delight" in body and b"tedium" not in body
    assert vote["comment"].encode() not in body


def test_reel_invalidated_if_campaign_changes(camp, live, vote):
    campaign = state.load(camp, "campaign", {})
    state.save(camp, "campaign", {**campaign, "created": "different"})
    assert request(live)[0] == request(live, "clip/M01")[0] == 409
    assert request(live, "api/answer", data=vote)[0] == 409
    assert not state.load(camp, "moments", [])[0]["answers"]


def test_reject_ambiguous_or_excessive_request_bodies(camp, live, vote):
    assert request(live, "api/answer", data=b"x" * (reel.MAX_BODY + 1))[0] == 413
    for fields in ({"Transfer-Encoding": "chunked"}, {"Content-Length": "-1"}):
        assert request(live, "api/answer", data=vote, headers=fields)[0] == 400
    assert not state.load(camp, "moments", [])[0]["answers"]


def test_parallel_votes_render_under_the_same_lock(camp, live, vote, monkeypatch):
    original = campaign_report.render_campaign
    counts = []

    def render(directory):
        assert state._held.depths.get(directory)
        counts.append(len(state.load(directory, "moments", [])[0]["answers"]))
        return original(directory)

    monkeypatch.setattr(campaign_report, "render_campaign", render)
    names = [f"Viewer{i}" for i in range(8)]
    barrier = Barrier(len(names))

    def tap(name):
        barrier.wait(timeout=10)
        assert submit(live, dict(vote, by=name))["judged"] == 1

    with ThreadPoolExecutor(len(names)) as pool:
        list(pool.map(tap, names))
    assert counts == list(range(1, 9))
    answers = state.load(camp, "moments", [])[0]["answers"]
    assert sorted(a["by"] for a in answers) == names
    assert all(a["via"] == "reel" and a["verdict"] == "fun" for a in answers)
    for filename in ("summary.md", "index.html"):
        text = (camp / filename).read_text()
        assert all(name in text for name in names)


def test_failed_render_rolls_back_the_vote_and_reports(camp, live, vote, monkeypatch):
    campaign_report.render_campaign(camp)
    paths = [camp / file for file in ("moments.json", "campaign.json", "summary.md", "index.html")]
    before = [path.read_bytes() for path in paths]

    def fail(directory):
        (directory / "summary.md").write_text("partial")
        raise OSError("render failed")

    monkeypatch.setattr(campaign_report, "render_campaign", fail)
    status, _, _ = request(live, "api/answer", data=vote)
    assert 500 <= status < 600
    assert [path.read_bytes() for path in paths] == before


def test_import_and_cli_sources_preserve_legacy_answers(camp, vote):
    rows = state.load(camp, "moments", [])
    legacy = {"by": "Jules", "verdict": "fine", "comment": ""}
    rows[0]["answers"].append(legacy)
    state.save(camp, "moments", rows)
    moments.answer(camp, "M01", "fun", by="Sam")
    file = camp / "answers.json"
    file.write_text(
        json.dumps(
            {
                "campaign": vote["campaign"],
                "by": "Lee",
                "answers": [{"id": "M01", "verdict": "dull"}],
            }
        )
    )
    moments.load_answers(camp, file)
    old, cli, imported = state.load(camp, "moments", [])[0]["answers"]
    assert old == legacy and cli["via"] == "cli" and imported["via"] == "import"
