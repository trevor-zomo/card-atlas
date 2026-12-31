"""HTTP request handler, static asset server, and CLI entrypoint for CardApp."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

from card_grading import (
    activity,
    calibration,
    capture,
    capture_quality,
    catalogue,
    cleanup,
    dashboard,
    grader,
    grading_center,
    guided,
    identify,
    identity_review,
    inbox,
    library_state,
    local_reader,
    measurement_review,
    quick_review,
    reader_pipe,
    repairs,
    rescan_center,
    specimens,
    storage,
)
from card_grading.app_settings import (
    APP_TOKEN_ENV,
    DEFAULT_PORT,
    LOCAL_HOSTS,
    MAX_REQUEST_BYTES,
    MAX_UPLOAD_BYTES,
    ApiError,
    list_failed_scans,
)
from card_grading.web_assets import web_assets

if TYPE_CHECKING:
    from card_grading.app import CardApp


# The original server would start transport on the old paths, ignoring a new
# confirmation or receipt. A client that checked an updated server must still
# fail closed if the address changes between its last check and the actual POST.
# Normalize only known device actions, before the existing revision and library checks.
_FEEDER_POSTS = {path + "/v1": path for path in (
    "/api/scan", "/api/scan/ff680w", "/api/calibration", "/api/calibration/inspect",
)}
# A stale server can ignore a protected declaration or permanently delete a load
# on the legacy discard path. A preflight alone cannot cover a server restart.
_PROTECTED_POSTS = {"/api/upload/v1", "/api/upload/scans/v1", "/api/import/v1"}
_SAVED_POSTS = {"/api/failed_scans/retry/v1", "/api/failed_scans/delete/v1"}


def _encoding_quality(header: str, encoding: str) -> float:
    """Use only an explicitly accepted encoding with a valid positive weight."""
    for item in header.split(","):
        match = re.fullmatch(encoding + r"(?:\s*;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?", item.strip(), re.I)
        if match:
            return float(match[1] or "1")
    return 0.0


def make_handler(app: CardApp, check_host: bool = True,
                 token: str | None = None) -> type[BaseHTTPRequestHandler]:
    """The request handler of an app. ``check_host`` refuses requests that were not addressed to this computer."""
    posts = {"/api/scan": app.scan, "/api/scan/ff680w": lambda options: app.scan(options, pilot=True),
             "/api/import": app.import_folder, "/api/upload": app.upload_cards,
             "/api/upload/scans": lambda options: app.upload_cards(options, scan_folder=True),
             "/api/cleanup": lambda options: cleanup.update(app, options),
             "/api/inbox": lambda options: inbox.update(app, options),
             "/api/quick-review": lambda options: quick_review.update(app, options),
             "/api/quick-review/scans": lambda options: quick_review.scans(app, options),
             "/api/storage/move": lambda options: storage.move(app, options),
             "/api/storage/pull": lambda options: storage.mark(app, options),
             "/api/activity/undo": lambda options: activity.undo(app, options),
             "/api/grading": lambda options: specimens.record(app, options),
             "/api/grading-center": lambda options: grading_center.update(app, options),
             "/api/capture/check": lambda options: capture_quality.check(app, options),
             "/api/capture/decision": lambda options: capture_quality.decide(app, options),
             "/api/repairs/preview": lambda options: repairs.preview(app, options),
             "/api/repairs/apply": lambda options: repairs.apply(app, options),
             "/api/repairs/dismiss": lambda options: repairs.dismiss_quality(app, options),
             "/api/rescans/pull": lambda options: rescan_center.pull(app, options),
             "/api/rescans/session": lambda options: guided.update(app, options),
             "/api/rescans/match": lambda options: rescan_center.resolve(app, options),
             "/api/rescans/reopen": lambda options: rescan_center.reopen(app, options),
             "/api/measurements/preview": lambda options: measurement_review.preview(app, options),
             "/api/measurements/decide": lambda options: measurement_review.decide(app, options),
             "/api/identities/read": lambda options: identity_review.read_missing(app, options),
             "/api/identities/decide": lambda options: identity_review.decide(app, options),
             "/api/calibration": app.calibrate,
             "/api/calibration/inspect": app.inspect_scanner,
             "/api/identify": app.identify, "/api/assess": app.assess, "/api/ai_grade": app.ai_grade_batch,
             "/api/prices": app.prices, "/api/prices/box": app.price_box,
             "/api/prices/import": app.import_prices_csv,
             "/api/prices/api": app.fetch_prices_api, "/api/duplicates": app.decide_duplicates,
             "/api/cards/delete": app.delete_cards, "/api/duplicates/confirm": app.confirm_duplicates,
             "/api/kept_apart": app.set_kept_apart, "/api/triage": app.set_triage,
             "/api/failed_scans/retry": app.retry_failed_scan,
             "/api/failed_scans/inspect": app.inspect_failed_scan,
             "/api/failed_scans/compare": app.compare_failed_scan,
             "/api/failed_scans/recover": app.recover_failed_scan,
             "/api/failed_scans/restore": app.restore_failed_scan,
             "/api/failed_scans/delete": app.delete_failed_scan, "/api/backup": app.back_up,
             "/api/process": app.process, "/api/settings": app.change_settings}
    expected_token = (token or "").strip() or None

    card_changes = library_state.CardChanges()
    session_key = secrets.token_bytes(32)
    session_seconds = 8 * 60 * 60

    class Handler(BaseHTTPRequestHandler):
        def _signature(self, expires: str) -> str:
            scope = f"{self.headers.get('Host', '')}|{expires}".encode()
            return hmac.digest(session_key, scope, "sha256").hex()

        def _session_valid(self) -> bool:
            try:
                cookie = SimpleCookie(self.headers.get("Cookie", ""))["cards_session"].value
                expires, signature = cookie.split(".", 1)
                return int(expires) > time.time() and hmac.compare_digest(signature, self._signature(expires))
            except (CookieError, KeyError, TypeError, ValueError):
                return False

        def log_message(self, format, *args):   # noqa: A002 - the name is BaseHTTPRequestHandler's
            pass

        def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK,
                  headers: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in ({"Cache-Control": "no-cache"} | (headers or {})).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send(json.dumps(data, separators=(",", ":")).encode(), "application/json", status)

        def _unchanged(self, tag: str, headers: dict[str, str]) -> bool:
            headers["ETag"] = "W/" + tag
            for field in self.headers.get_all("If-None-Match", []):
                if any(item.strip().removeprefix("W/") in (tag, "*") for item in field.split(",")):
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    return True
            return False

        def _web(self, path: str) -> None:
            asset = web_assets().get(path)
            if asset is None:
                raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            headers = {"Cache-Control": "no-cache"}
            if asset.immutable:
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            if asset.compressed is not None:
                headers["Vary"] = "Accept-Encoding"
            if self._unchanged(f'"{asset.digest}"', headers):
                return
            body = asset.body
            encodings = ",".join(self.headers.get_all("Accept-Encoding", []))
            br, gz = _encoding_quality(encodings, "br"), _encoding_quality(encodings, "gzip")
            if asset.brotli is not None and br > 0 and br >= gz:
                body = asset.brotli
                headers["Content-Encoding"] = "br"
            elif asset.compressed is not None and gz > 0:
                body = asset.compressed
                headers["Content-Encoding"] = "gzip"
            self._send(body, asset.mime, headers=headers)

        def _snapshot(self, *, guide: bool) -> None:
            """Compress large library responses for the phone without caching mutable card state."""
            compressed = _encoding_quality(",".join(self.headers.get_all("Accept-Encoding", [])), "gzip") > 0
            headers = {"Vary": "Accept-Encoding", "Cache-Control": "private, no-cache"}
            if guide:
                body, version = app.guide(compressed=compressed)
                # The same guide may be re-exported with a different timestamp or encoding.
                if self._unchanged(f'"guide-{version}"', headers):
                    return
            else:
                if base := self.headers.get("X-CardAtlas-Cards"):
                    state = app.state(changes=card_changes, base=base)
                    headers.update({"Vary": "Accept-Encoding, X-CardAtlas-Cards", "Cache-Control": "private, no-store"})
                else:
                    state = app.state()
                body = json.dumps(state, separators=(",", ":")).encode()
                if compressed:
                    body = gzip.compress(body, compresslevel=1, mtime=0)
            if compressed:
                headers["Content-Encoding"] = "gzip"
            self._send(body, "application/json", headers=headers)

        def _calibration_file(self, session: str, run: str, name: str) -> None:
            if name == "edges.json":
                review = calibration.review_edges(app.library, session, run)
                if review is None:
                    raise ApiError("Could not verify the original calibration pages", HTTPStatus.NOT_FOUND)
                self._json(review)
                return
            if view := re.fullmatch(r"(source|surround)_([1-9]|1\d|20)\.png", name):
                image = calibration.source_view(app.library, session, run, int(view[2]), surround=view[1] == "surround")
                if image is None:
                    raise ApiError("No such source view", HTTPStatus.NOT_FOUND)
                self._send(image, "image/png", headers={"Cache-Control": "private, no-store"})
                return
            path = calibration.artifact(app.library, session, run, name)
            if path is None:
                raise ApiError("No such calibration file", HTTPStatus.NOT_FOUND)
            mime = {".tif": "image/tiff", ".jpg": "image/jpeg", ".png": "image/png", ".json": "application/json"}
            with path.open("rb") as stream:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime[path.suffix])
                self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
                self.send_header("Cache-Control", "private, no-cache")
                if path.suffix in (".tif", ".json"):
                    self.send_header("Content-Disposition", f'attachment; filename="{run[:8]}-{name}"')
                self.end_headers()
                shutil.copyfileobj(stream, self.wfile)

        def _send_jpeg_etag(self, body: bytes, tag: str) -> None:
            if self.headers.get("If-None-Match") == tag:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.end_headers()
            else:
                self._send(body, "image/jpeg", headers={"ETag": tag})

        def _allowed(self) -> bool:
            """Whether the request is the app's own: a page of another site must not be able to use it."""
            host = self.headers.get("Host", "").strip()
            if host.startswith("["):
                end = host.find("]")
                if end < 0:
                    return False
                name = host[1:end].lower()
            else:
                name = host.rsplit(":", 1)[0].lower()
            if check_host and name not in LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            return origin is None or urllib.parse.urlsplit(origin).netloc.lower() == host.lower()

        def _authorized(self, url: urllib.parse.SplitResult) -> bool:
            if not expected_token:
                return True
            if url.path in ("/", "/api/ping") or url.path.startswith("/static/"):
                return True
            header = self.headers.get("Authorization", "").strip()
            if not header and url.path != "/api/session" and self._session_valid():
                return True
            if header.lower().startswith("bearer "):
                candidate = header[7:].strip()
            else:
                if url.path == "/api/session":
                    return False
                candidate = urllib.parse.parse_qs(url.query).get("token", [""])[0].strip()
            return bool(candidate) and hmac.compare_digest(candidate.encode(), expected_token.encode())

        def _handle(self, respond) -> None:
            try:
                if not self._allowed():
                    raise ApiError("Not allowed from here", HTTPStatus.FORBIDDEN)
                url = urllib.parse.urlsplit(self.path)
                if not self._authorized(url):
                    raise ApiError("Authorization required", HTTPStatus.UNAUTHORIZED)
                # A replacement server can have the same address, filenames and card versions.
                # Verify the source the user saw before dispatching a request for that library.
                expected = self.headers.get("X-Card-Library")
                reader_only = self.headers.get("X-Card-Mac-Reader-Only")
                # Direct links and lazy images do not send our JSON headers. Match
                # their session before selecting a file or checking its ETag.
                if url.path.startswith(("/image/", "/api/calibration/")) or url.path == "/api/submission.csv":
                    query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
                    if "mac_reader_only" in query or "library_key" in query:
                        keys = query.get("library_key", [])
                        if (query.get("mac_reader_only") != ["1"] or len(keys) != 1
                                or reader_only not in (None, "1") or expected not in (None, keys[0])):
                            self._json({"library_changed": True, "error": "Reopen the file from this library."},
                                       HTTPStatus.CONFLICT)
                            return
                        expected, reader_only = keys[0], "1"
                if reader_only is not None and (reader_only != "1" or not expected or not app.mac_reader_only):
                    # Even a GET for jobs or state can check a configured model.
                    # A reader-only tab must not trigger that on a replacement server.
                    self._json({"library_changed": True,
                                "error": "Mac reader mode changed. Check the library and server before continuing."},
                               HTTPStatus.CONFLICT)
                    return
                if expected is not None and expected != dashboard.source(app.library)["key"]:
                    self._json({"library_changed": True,
                                "error": "This address serves a different library. Check the library before saving."},
                               HTTPStatus.CONFLICT)
                    return
                respond()
            except ApiError as error:
                self._json({"error": str(error)} | ({"card": error.card} if error.card else {}), error.status)
            except (ValueError, TypeError, KeyError) as error:
                self._json({"error": f"Bad request: {error}"}, HTTPStatus.BAD_REQUEST)
            except capture.CaptureError as error:
                self._json({"error": str(error)}, HTTPStatus.CONFLICT)
            except catalogue.CatalogueError as error:   # (the message says what to do about it)
                self._json({"error": str(error)}, HTTPStatus.CONFLICT if isinstance(error, catalogue.CatalogueChanged)
                           else HTTPStatus.INTERNAL_SERVER_ERROR)
            except (OSError, sqlite3.Error) as error:   # a file of the library that is missing or cannot be
                # written, or one of its databases (the catalogue's, the prices') that is busy or damaged
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            except Exception as error:   # noqa: BLE001 - whatever it is: an app that gets no answer takes the server
                # for one that is out of reach, and sends the same again before anything else
                traceback.print_exc()
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_GET(self) -> None:   # noqa: N802 - the name is BaseHTTPRequestHandler's
            url = urllib.parse.urlsplit(self.path)

            def respond() -> None:
                if url.path == "/" or url.path.startswith("/static/"):
                    self._web(url.path)
                elif url.path == "/api/ping":
                    self._json(app.ping(auth_required=expected_token is not None))
                elif url.path == "/api/state":
                    self._snapshot(guide=False)
                elif url.path == "/api/grading":
                    args = urllib.parse.parse_qs(url.query)
                    self._json(specimens.detail(app, args.get("card_id", [""])[0]))
                elif url.path == "/api/repairs":
                    args = urllib.parse.parse_qs(url.query)
                    self._json(repairs.detail(app, args.get("card_id", [""])[0], args.get("around", [""])[0]))
                elif url.path == "/api/activity":
                    args = urllib.parse.parse_qs(url.query)
                    if "id" in args:
                        self._json(activity.detail(app.library, args["id"][0]))
                    else:
                        self._json(activity.history(app.library, before=args.get("before", [""])[0],
                                                    card_id=args.get("card_id", [""])[0],
                                                    deleted=args.get("deleted", [""])[0] == "1"))
                elif url.path == "/api/rescans/alignment":
                    args = urllib.parse.parse_qs(url.query)
                    self._json(rescan_center.alignment(app, args.get("card_id", [""])[0],
                                                       args.get("target_id", [""])[0],
                                                       corner_sources=args.get("corner_sources") == ["1"]))
                elif url.path == "/api/identities":
                    args = urllib.parse.parse_qs(url.query)
                    self._json(identity_review.detail(app, args.get("card_id", [""])[0], args.get("q", [""])[0]))
                elif url.path == "/api/measurements":
                    run_id = urllib.parse.parse_qs(url.query).get("run_id", [""])[0]
                    self._json(measurement_review.history(app.library, run_id))
                elif url.path == "/api/job":
                    self._json(app.job.as_dict() if app.job else None)
                elif url.path == "/api/jobs":
                    # the job of each lane, and how the cards that wait stand
                    jobs = app.jobs_view() | {"queue": app.queue_state()}
                    if app.mac_reader_only:
                        jobs.update(mac_reader_only=True, library_key=dashboard.source(app.library)["key"],
                                    library=str(app.library.resolve()))
                    self._json(jobs)
                elif url.path == "/api/guide":
                    # the set lists and prices for the phone to keep (see ``offline``)
                    self._snapshot(guide=True)
                elif url.path == "/api/reader":
                    # with ?refresh=1 the card reader is asked now; without, this is what was found last
                    asked = urllib.parse.parse_qs(url.query).get("refresh", [""])[0].lower() not in (
                        "", "0", "false", "no")
                    self._json(app.asked_again(app.reader_state(refresh=True)) if asked else app.reader_state())
                elif url.path == "/api/grader":
                    asked = urllib.parse.parse_qs(url.query).get("refresh", [""])[0].lower() not in (
                        "", "0", "false", "no")
                    self._json(app.asked_again(app.grader_state(refresh=True)) if asked else app.grader_state())
                elif url.path in ("/api/scanners", "/api/scanners/v1"):
                    self._json(app.list_scanners())
                elif url.path == "/api/calibration":
                    session = urllib.parse.parse_qs(url.query).get("session", [""])[0]
                    result = calibration.history(app.library, session)
                    result["comparison"] = calibration.display_comparison(result["comparison"])
                    self._json(result)
                elif (sample := re.fullmatch(r"/api/calibration/([^/]+)/([^/]+)/([^/]+)", url.path)):
                    self._calibration_file(*sample.groups())
                elif url.path == "/api/failed_scans":
                    self._json(list_failed_scans(app.library))
                elif url.path == "/api/submission.csv":
                    self._send(
                        app.submission_csv(),
                        "text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="psa-submission.csv"'},
                    )
                elif (inspect_match := re.fullmatch(r"/api/card/([^/]+)/inspect", url.path)):
                    self._json(app.inspect_card(urllib.parse.unquote(inspect_match.group(1))))
                elif (evidence_match := re.fullmatch(r"/api/card/([^/]+)/evidence", url.path)):
                    side = urllib.parse.parse_qs(url.query, keep_blank_values=True).get("side", ["front"])[0]
                    self._json(app.card_evidence(urllib.parse.unquote(evidence_match.group(1)), side))
                elif (boundary_match := re.fullmatch(r"/api/card/([^/]+)/boundary", url.path)):
                    query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
                    side = query.get("side", ["front"])[0]
                    self._json(app.inspect_boundary(urllib.parse.unquote(boundary_match.group(1)), side,
                                                    with_defects=query.get("defects") == ["1"]))
                elif (original := re.fullmatch(r"/image/original/([^/]+)/(front|back)", url.path)):
                    body = app.original_image(urllib.parse.unquote(original[1]), original[2])
                    self._send(body, "image/jpeg", headers={"Cache-Control": "private, no-store"})
                elif (corner_match := re.fullmatch(r"/image/corner/([^/]+)/([^/]+)/([^/]+)", url.path)):
                    body, tag = app.corner_image(
                        urllib.parse.unquote(corner_match.group(1)),
                        urllib.parse.unquote(corner_match.group(2)),
                        urllib.parse.unquote(corner_match.group(3)),
                    )
                    self._send_jpeg_etag(body, tag)
                elif url.path.startswith("/image/"):
                    width_text = urllib.parse.parse_qs(url.query).get("w", [""])[0]
                    width = None
                    if width_text:
                        parsed = int(width_text)
                        if parsed <= 0:
                            raise ApiError("w: a positive width")
                        width = min(parsed, 2000)
                    body, tag = app.image(urllib.parse.unquote(url.path[len("/image/"):]), width)
                    digest = urllib.parse.parse_qs(url.query).get("sha256", [None])[0]
                    if digest and hashlib.sha256(body).hexdigest() != digest:
                        raise ApiError("The scan changed. Reopen the workbench.", HTTPStatus.CONFLICT)
                    self._send_jpeg_etag(body, tag)
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

        def do_POST(self) -> None:   # noqa: N802
            def respond() -> None:
                route = urllib.parse.urlsplit(self.path).path
                file_action = route in _PROTECTED_POSTS or route in _SAVED_POSTS
                path = route.removesuffix("/v1") if file_action else _FEEDER_POSTS.get(route, route)
                stopping = app.running("scan") if path == "/api/cancel" else None
                stopping_work = app.running("work") if path == "/api/cancel" else None
                images = ("/api/upload", "/api/upload/scans", "/api/capture/check",
                          "/api/repairs/preview", "/api/repairs/apply")
                limit = MAX_UPLOAD_BYTES if path in images else MAX_REQUEST_BYTES
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= limit:
                    raise ApiError("The request is too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ApiError("A JSON object is expected")
                if path in ("/api/scan", "/api/scan/ff680w", "/api/calibration"):
                    # An old page or client cannot know whether a different window
                    # has used the feeder. Do not supply today's receipt on its behalf.
                    body.setdefault("feeder_revision", None)
                # An upload can take long enough for a library to be restored
                # or replaced between the header check and the first write.
                expected = self.headers.get("X-Card-Library")
                if file_action and not expected:
                    raise ApiError("Reconnect to the original library before continuing.", HTTPStatus.CONFLICT)
                if route in _PROTECTED_POSTS and body.get("protected") is not True:
                    raise ApiError("Confirm that these are protected images before importing.")
                if route in _SAVED_POSTS:
                    revision = body.get("revision")
                    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
                        raise ApiError("Refresh and check the current saved pages first.", HTTPStatus.CONFLICT)
                if path in ("/api/failed_scans/compare", "/api/failed_scans/recover") and not expected:
                    raise ApiError("Reconnect to this library to review saved positions.", HTTPStatus.CONFLICT)
                if expected is not None and path in ("/api/scan", "/api/scan/ff680w", "/api/calibration",
                                                     "/api/upload", "/api/upload/scans", "/api/import",
                                                     "/api/failed_scans/retry", "/api/failed_scans/delete",
                                                     "/api/failed_scans/restore", "/api/failed_scans/inspect",
                                                     "/api/failed_scans/compare", "/api/failed_scans/recover"):
                    if (body.get("library_key", expected) != expected
                            or expected != dashboard.source(app.library)["key"]):
                        raise ApiError("The destination changed. Reconnect before adding cards.", HTTPStatus.CONFLICT)
                    body["library_key"] = expected
                card = re.fullmatch(
                    r"/api/card/([^/]+)(/rotate|/swap|/measure|/ai_grade|/device_read|/delete|/boundary|/evidence)?",
                    path)
                if path == "/api/session":
                    expires = str(int(time.time()) + session_seconds)
                    cookie = (f"cards_session={expires}.{self._signature(expires)}; Path=/; "
                              f"Max-Age={session_seconds}; HttpOnly; SameSite=Strict")
                    if self.headers.get("Origin", "").startswith("https://"):
                        cookie += "; Secure"
                    self._send(b'{"ok":true}', "application/json", headers={"Set-Cookie": cookie})
                elif path == "/api/identities/local/v1":
                    self._json(local_reader.start(app, body, expected))
                elif path == "/api/rescans/local/v1":
                    self._json(local_reader.start(app, body, expected, rescan=True))
                elif path == "/api/cancel":
                    lane = str(body.get("lane") or "")
                    with app.lock:
                        # Also protect older clients that only tell us the lane.
                        # Never let time spent receiving Stop select a newer pass.
                        if lane in ("", "scan") and app.running("scan") is not stopping:
                            raise ApiError("The scanner job changed. Check Jobs before stopping another pass.",
                                           HTTPStatus.CONFLICT)
                        if ((lane == "work" or (not lane and stopping is None))
                                and app.running("work") is not stopping_work):
                            raise ApiError("This job changed. Check Jobs before stopping it.", HTTPStatus.CONFLICT)
                        result = app.cancel(lane, displayed=body)
                    self._json(result)
                elif card and card.group(2) == "/evidence":
                    self._json(app.review_finding(urllib.parse.unquote(card.group(1)), body))
                elif card and card.group(2) == "/boundary":
                    self._json(app.save_boundary_review(urllib.parse.unquote(card.group(1)), body))
                elif card and card.group(2) == "/swap":
                    self._json(app.swap_card(urllib.parse.unquote(card.group(1)), body.get("_version")))
                elif card and card.group(2) == "/measure":
                    self._json(app.measure_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/ai_grade":
                    self._json(app.ai_grade_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/device_read":
                    self._json(app.device_read_card(urllib.parse.unquote(card.group(1)), body, library_key=expected))
                elif card and card.group(2) == "/delete":
                    self._json(app.delete_card(urllib.parse.unquote(card.group(1)), body.get("_version")))
                elif card and card.group(2) == "/rotate":
                    self._json(app.rotate_card(urllib.parse.unquote(card.group(1)), body.get("side"),
                                               int(body.get("degrees") or 0), body.get("_version")))
                elif card:
                    self._json(app.update_card(urllib.parse.unquote(card.group(1)), body))
                elif path in posts:
                    self._json(posts[path](body))
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

        def do_DELETE(self) -> None:   # noqa: N802
            def respond() -> None:
                path = urllib.parse.urlsplit(self.path).path
                card = re.fullmatch(r"/api/card/([^/]+)", path)
                if card:
                    self._json(app.delete_card(urllib.parse.unquote(card.group(1))))
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

    return Handler


def make_server(library: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                url: str = identify.DEFAULT_URL, token: str | None = None,
                grader_url: str = grader.DEFAULT_GRADER_URL, *, mac_reader: bool = False,
                mac_reader_only: bool = False) -> ThreadingHTTPServer:
    if mac_reader_only:
        if host not in ("localhost", "127.0.0.1"):
            raise ApiError("Mac reader only requires this Mac. Use --host 127.0.0.1 without --lan.")
        host, url, grader_url = "127.0.0.1", "", ""
    helper = reader_pipe.installed() if mac_reader or mac_reader_only else None

    class Server(ThreadingHTTPServer):
        # A library view can request many thumbnails and API responses at once.
        request_queue_size = 32
        card_app: CardApp | None = None

        def server_close(self) -> None:
            try:
                if self.card_app is not None:
                    self.card_app.close()
            finally:
                super().server_close()

    # Reserve the actual socket first. Checking a port in a separate process
    # cannot prevent a different listener from winning the race. Opening a
    # library can already repair an interrupted import, even before watch().
    from card_grading.app import CardApp
    server = Server((host, port), BaseHTTPRequestHandler)
    try:
        library.mkdir(parents=True, exist_ok=True)
        card_app = CardApp(library, url, grader_url=grader_url)
        server.card_app = card_app
        card_app.mac_reader = helper
        card_app.mac_reader_only = mac_reader_only
        server.RequestHandlerClass = make_handler(card_app, check_host=host in LOCAL_HOSTS, token=token)
        server.daemon_threads = True
        card_app.watch()
        return server
    except BaseException:
        server.server_close()
        raise


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="A local web app to scan, identify, assess and label a card library")
    parser.add_argument("-l", "--library", type=Path, required=True,
                        help="Folder of the card library (created when it does not exist)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to listen on (default: %(default)s)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: %(default)s, this computer only). Only open to a "
                             "network that you trust")
    parser.add_argument("--lan", action="store_true",
                        help="Listen on all interfaces (0.0.0.0) so the iOS app can connect over local Wi-Fi")
    parser.add_argument("--token", default=os.environ.get(APP_TOKEN_ENV),
                        help=f"Optional bearer token to protect API access (or set {APP_TOKEN_ENV})")
    parser.add_argument("--url", default=identify.DEFAULT_URL,
                        help="Address of the model server that reads the cards, for a library whose settings name "
                             "none (Tools sets it); several, separated by commas, share the work "
                             "(default: %(default)s)")
    parser.add_argument("--grader-url", default=grader.DEFAULT_GRADER_URL,
                        help="Address of the ConvNeXt-V2 PSA grader server (Tools sets it; default: %(default)s)")
    parser.add_argument("--no_browser", action="store_true", help="Do not open the app in the browser")
    parser.add_argument("--open-calibration", action="store_true", help="Open the scanner calibration panel")
    readers = parser.add_mutually_exclusive_group()
    readers.add_argument("--mac-reader", action="store_true",
                         help="Offer the local Mac reader alongside the configured model servers")
    readers.add_argument("--mac-reader-only", action="store_true",
                         help="Use only the local Mac reader and price guide on this Mac. "
                              "Disable model servers, online pricing and automatic model jobs for this session.")
    args = parser.parse_args(argv)
    host = "0.0.0.0" if args.lan else args.host

    try:
        extra = {"mac_reader": True} if args.mac_reader else {}
        if args.mac_reader_only:
            extra["mac_reader_only"] = True
        server = make_server(args.library, host, args.port, args.url, token=args.token, grader_url=args.grader_url,
                             **extra)
    except (catalogue.CatalogueError, ApiError) as error:
        raise SystemExit(str(error)) from error
    except OSError as error:
        if error.filename is not None:   # it is not about the port
            raise SystemExit(f"The library has to be a folder that can be written to: {error}") from error
        raise SystemExit(f"Could not listen on {host}:{args.port} ({error}). Is the app already running? "
                         "Otherwise choose another --port.") from error
    address = f"http://{'localhost' if host in LOCAL_HOSTS else host}:{server.server_address[1]}"
    print(f"Card library {args.library} is open at {address} (Ctrl+C stops the app)", flush=True)
    if not args.no_browser:
        webbrowser.open(address + ("/?calibration=1#scan" if args.open_calibration else ""))
    if threading.current_thread() is threading.main_thread():
        # the Mac app and a container end the app with this: it takes the same way out as with Ctrl+C
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
