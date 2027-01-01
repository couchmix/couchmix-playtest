"""Serve one private, short-lived voting reel. No general-purpose file routes."""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import campaign_report, moments, state

RESERVED_PORTS = {22, 2222, 3773, 8188, 13305}
MAX_BODY = 8192
_ID = r"M[0-9]{2,}"


class RequestError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def _text(value, limit):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
    ):
        raise ValueError(f"Use a single line of at most {limit} characters")
    return value.strip()


def _parse_vote(data, default_by):
    fields = {"campaign", "moment_id", "verdict", "by", "comment"}
    if not isinstance(data, dict) or data.keys() - fields:
        raise RequestError(400, "Invalid vote fields")
    try:
        by = state.required(_text(data.get("by", default_by), moments.MAX_NAME), "your name", 1)
        comment = _text(data.get("comment", ""), moments.MAX_COMMENT)
    except ValueError as exc:
        raise RequestError(400, str(exc)) from exc
    if default_by and by.casefold() != default_by.casefold():
        raise RequestError(403, "This reel is for a different viewer")
    if not isinstance(data.get("moment_id"), str) or not re.fullmatch(_ID, data["moment_id"]):
        raise RequestError(400, "Invalid moment ID")
    if data.get("verdict") not in moments.ANSWERS:
        raise RequestError(400, "Invalid verdict")
    return data["moment_id"], data["verdict"], by, comment


def _campaign(directory, created):
    campaign = state.load(directory, "campaign", {})
    if campaign.get("created") != created:
        raise RequestError(409, "Campaign changed. Restart the reel.")
    return campaign


@state.transaction
def _record(directory, created, data, default_by):
    key, verdict, by, comment = _parse_vote(data, default_by)
    _campaign(directory, created)
    if data.get("campaign") != created:
        raise RequestError(409, "This vote belongs to another campaign")
    rows = state.load(directory, "moments", [])
    if not any(row["id"] == key for row in rows):
        raise RequestError(404, "Unknown moment")

    # A failed report must not leave a vote that the client was told to retry.
    files = ("moments.json", "campaign.json", "coverage.json", "summary.md", "index.html")
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        backup = Path(temp)
        for name in files:
            path = directory / name
            if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
                raise RequestError(409, "Cannot update a linked campaign file")
            if path.exists():
                shutil.copy2(path, backup / name)
        try:
            result = moments.answer(directory, key, verdict, by=by, comment=comment, via="reel")
            campaign_report.render_campaign(directory)
            progress = moments.progress(state.load(directory, "moments", []), by)
        except BaseException:
            for name in files:
                if (backup / name).exists():
                    (backup / name).replace(directory / name)
                else:
                    (directory / name).unlink(missing_ok=True)
            raise
    return dict(
        ok=True, moment_id=key, verdict=verdict, guess=result["moment"]["guess"], **progress
    )


def _range(value, size):
    """One inclusive HTTP byte range, or None for an unsatisfiable request."""
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value, flags=re.IGNORECASE)
    if not match or not size:
        return None
    start, end = match.groups()
    if not start:
        return (max(0, size - int(end)), size - 1) if end and int(end) else None
    left = int(start)
    right = min(int(end), size - 1) if end else size - 1
    return (left, right) if left <= right else None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15

    def log_message(self, format, *args):
        # The request target is a capability. Even error logs must not contain it.
        pass

    def end_headers(self):
        self.close_connection = True
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "strict-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def _reply(self, status, data, mime="application/json"):
        body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        if self.headers.get_all("Host") != [self.server.authority]:
            raise RequestError(403, "Invalid host")
        parts = self.path.split("/", 3)
        if (
            len(parts) < 3
            or parts[:2] != ["", "r"]
            or not parts[2].isascii()
            or not hmac.compare_digest(parts[2], self.server.token)
        ):
            raise RequestError(404, "Unknown reel")
        return parts[3] if len(parts) == 4 else None

    def _body(self):
        if self.headers.get_all("Origin") != [self.server.origin] or self.headers.get_all(
            "Sec-Fetch-Site"
        ) not in (None, ["same-origin"]):
            raise RequestError(403, "Send votes from the reel page")
        types = self.headers.get_all("Content-Type", [])
        if len(types) != 1 or not re.fullmatch(
            r"application/json(?:[ \t]*;[ \t]*charset=utf-8)?", types[0], re.IGNORECASE | re.ASCII
        ):
            raise RequestError(415, "Expected application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch("[0-9]{1,10}", lengths[0])
        ):
            raise RequestError(400, "Expected one content length")
        size = int(lengths[0])
        if size > MAX_BODY:
            raise RequestError(413, "Vote is too large")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise RequestError(400, "Incomplete vote")
        try:
            return json.loads(raw.decode())
        except (ValueError, RecursionError) as exc:
            raise RequestError(400, "Invalid JSON") from exc

    def _media(self, key, *, poster):
        directory = self.server.directory
        _campaign(directory, self.server.created)
        try:
            row = state.pick(state.load(directory, "moments", []), key, "moment")
            path = moments.media_path(directory, row, poster=poster)
            handle = path.open("rb")
        except (ValueError, OSError) as exc:
            raise RequestError(404, "Unknown media") from exc
        with handle:
            size = os.fstat(handle.fileno()).st_size
            ranges = self.headers.get_all("Range", [])
            if ranges:
                span = _range(ranges[0], size) if len(ranges) == 1 else None
                if span is None:
                    self.send_response(416)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = span
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                start, end = 0, size - 1
                self.send_response(200)
            remaining = end - start + 1
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "image/png" if poster else "video/mp4")
            self.send_header("Content-Length", str(remaining))
            self.end_headers()
            if self.command != "HEAD":
                handle.seek(start)
                while remaining and (block := handle.read(min(remaining, 128 * 1024))):
                    self.wfile.write(block)
                    remaining -= len(block)

    def _dispatch(self):
        route = self._route()
        server = self.server
        if self.command == "POST":
            if route != "api/answer":
                raise RequestError(404, "Unknown endpoint")
            result = _record(server.directory, server.created, self._body(), server.by)
            self._reply(200, result)
        elif route is None:
            self.send_response(308)
            self.send_header("Location", f"/r/{server.token}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif not route:
            from .reel_page import live_html

            with state.locked(server.directory) as directory:
                campaign = _campaign(directory, server.created)
                rows = state.load(directory, "moments", [])
            moments.inspect_audio(directory, rows)
            page = live_html(campaign, rows, server.by)
            self._reply(200, page, "text/html")
        elif match := re.fullmatch(rf"(clip|poster)/({_ID})", route):
            self._media(match[2], poster=match[1] == "poster")
        else:
            raise RequestError(404, "Unknown endpoint")

    def do_GET(self):
        try:
            self._dispatch()
        except RequestError as exc:
            self._reply(exc.status, {"ok": False, "error": exc.message})
        except (ConnectionError, TimeoutError):
            return
        except Exception:  # noqa: BLE001 - never send internal paths or exception text to a viewer
            self._reply(500, {"ok": False, "error": "Reel unavailable. Check the campaign."})

    do_HEAD = do_POST = do_GET


class _Server(ThreadingHTTPServer):
    request_queue_size = 32
    # Finish any in-flight transaction before the command exits.
    daemon_threads = False

    def handle_error(self, request, client_address):
        # A browser can abandon its connection before even sending a request.
        if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def server(directory: Path, *, host="127.0.0.1", port=0, lan=False, by=""):
    address = ipaddress.IPv4Address(host)
    if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
        raise ValueError("Choose a specific local IPv4 address")
    if not lan and not address.is_loopback:
        raise ValueError("Use --lan to serve beyond loopback")
    if not 0 <= port <= 65535 or port in RESERVED_PORTS:
        raise ValueError("Invalid or reserved port")
    by = " ".join(_text(by, moments.MAX_NAME).split())
    with state.locked(directory) as root:
        state.need_current(root)
        created = state.load(root, "campaign", {})["created"]
        if not state.load(root, "moments", []):
            raise ValueError("Add a campaign moment before starting a reel")
    token = secrets.token_urlsafe(18)
    srv = _Server((str(address), port), _Handler)
    port = srv.server_port
    if port in RESERVED_PORTS:
        srv.server_close()
        raise ValueError("Reserved port assigned. Try again.")
    srv.directory, srv.created, srv.by = root, created, by
    srv.authority = str(address) if port == 80 else f"{address}:{port}"
    srv.origin = f"http://{srv.authority}"
    srv.token = token
    srv.url = f"{srv.origin}/r/{token}/"
    return srv


def serve(directory: Path, **options):
    with server(directory, **options) as srv:
        print(f"Private voting reel · {srv.url}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            return {"ok": True, "stopped": True}
