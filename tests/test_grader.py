import base64
import http.client
import io
import json
import threading
import urllib.error
import urllib.request
from contextlib import ExitStack
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, capture, grader  # noqa: E402


def _make_scan(path, size=(2100, 1500), color=(35, 90, 155)):
    im = Image.new("RGB", size, color)
    im.save(path, format="JPEG", quality=92, dpi=(600, 600))


class _FakeGraderState:
    def __init__(self, *, ok: bool = True, fail_next: bool = False):
        self.ok = ok
        self.fail_next = fail_next
        self.requests: list[dict] = []


def _start_fake_grader(state: _FakeGraderState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _json(self, payload, status=HTTPStatus.OK):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if self.path.split("?", 1)[0] == "/health":
                if not state.ok:
                    self._json({"ok": False, "error": "warming up"}, HTTPStatus.SERVICE_UNAVAILABLE)
                else:
                    self._json({
                        "ok": True,
                        "model": "convnext-v2-large-v2",
                        "backbone": "facebook/convnextv2-large-22k-384",
                        "device": "cuda:0",
                        "temperature": 2.35,
                        "epoch": 12,
                        "best_val_mae": 0.6296,
                    })
            else:
                self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):  # noqa: N802
            if self.path.split("?", 1)[0] != "/grade":
                self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length))
            front_raw = base64.b64decode(body["front_b64"])
            with Image.open(io.BytesIO(front_raw)) as im:
                front_size = im.size
            back_size = None
            if body.get("back_b64"):
                with Image.open(io.BytesIO(base64.b64decode(body["back_b64"]))) as im:
                    back_size = im.size
            state.requests.append({"front_size": front_size, "back_size": back_size})
            if state.fail_next:
                state.fail_next = False
                self._json({"error": "synthetic inference failure"}, HTTPStatus.BAD_REQUEST)
                return
            probs = {
                "1": 0.002, "2": 0.003, "3": 0.005, "4": 0.010, "5": 0.025,
                "6": 0.065, "7": 0.170, "8": 0.420, "9": 0.250, "10": 0.050,
            }
            self._json({
                "model": "convnext-v2-large-v2",
                "backbone": "facebook/convnextv2-large-22k-384",
                "temperature": 2.35,
                "grade": 8,
                "expected_grade": 7.878,
                "probs": probs,
                "cum_probs": {"2": 0.998, "8": 0.720, "9": 0.300, "10": 0.050},
                "confidence": 0.420,
                "within1_prob": 0.840,
                "latency_ms": 22.5,
                "has_back": back_size is not None,
            })

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _call(url, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as err:
        return err.code, json.load(err)


def test_parse_format_and_ev_math():
    raw_probs = {str(g): (0.01 if g <= 7 else (0.20 if g == 8 else (0.50 if g == 9 else 0.23))) for g in range(1, 11)}
    encoded = grader.format_probs(raw_probs)
    parsed = grader.parse_probs(encoded)
    assert set(parsed) == set(range(1, 11))
    assert abs(sum(parsed.values()) - 1.0) < 1e-6

    assert grader.parse_probs("") == {}
    assert grader.parse_probs("{not json") == {}
    assert grader.parse_probs('{"1": 1.0}') == {}  # missing grades 2..10

    row = {
        "price_ungraded": "20.00",
        "price_psa6": "15.00",
        "price_psa7": "25.00",
        "price_psa8": "45.00",
        "price_psa9": "140.00",
        "price_psa10": "450.00",
    }
    ev = grader.expected_grading_ev(parsed, row, fee=25.0)
    assert ev is not None
    assert ev["expected_value"] > 150.0
    assert ev["expected_net"] > 100.0
    assert ev["p_8_plus"] == pytest.approx(0.93, abs=1e-4)
    assert ev["p_9_plus"] == pytest.approx(0.73, abs=1e-4)

    # Without any graded PSA 6-10 prices on file, EV cannot be estimated
    assert grader.expected_grading_ev(parsed, {"price_ungraded": "5.00"}, fee=25.0) is None

    # Conservative fallback when PSA 7 & 9 exist without PSA 6 or 10
    partial_row = {"price_ungraded": "10.00", "price_psa7": "20.00", "price_psa9": "80.00"}
    ev_partial = grader.expected_grading_ev(parsed, partial_row, fee=25.0)
    assert ev_partial is not None
    assert ev_partial["expected_net"] > 0


def test_grader_client_transport_downscaling_and_errors(tmp_path):
    state = _FakeGraderState()
    server, url = _start_fake_grader(state)
    try:
        front = tmp_path / "front.jpg"
        back = tmp_path / "back.jpg"
        _make_scan(front, size=(2400, 1800))
        _make_scan(back, size=(1000, 1400))

        ok, detail = grader.check_grader(url + "/grade")
        assert ok is True
        assert "convnext-v2-large-v2" in detail

        result = grader.grade_card_images(front, back, url=url)
        assert result["grade"] == 8
        assert result["expected_grade"] == 7.878
        assert result["has_back"] is True
        # Sent images preserved uncropped aspect ratio and stayed within MAX_SEND_SIDE
        req = state.requests[-1]
        assert req["front_size"] == (1600, 1200)
        assert req["back_size"] == (1000, 1400)

        # Single-sided card omits back cleanly
        result_front_only = grader.grade_card_images(front, None, url=url)
        assert result_front_only["has_back"] is False

        # Error propagation from server
        state.fail_next = True
        with pytest.raises(grader.GraderError, match="synthetic inference failure"):
            grader.grade_card_images(front, back, url=url)
    finally:
        server.shutdown()
        server.server_close()

    with pytest.raises(grader.GraderError):
        grader.grade_card_images(tmp_path / "missing.jpg", url=url)


def test_an_answer_that_breaks_off_is_a_problem_of_the_grader(tmp_path, monkeypatch):
    class Answer(io.BytesIO):
        def read(self, *_):
            raise http.client.IncompleteRead(b'{"grade": 8')

    _make_scan(tmp_path / "front.jpg")
    monkeypatch.setattr(grader.urllib.request, "urlopen", lambda *_, **__: Answer())
    with pytest.raises(grader.GraderError, match="Could not reach AI grader"):
        grader.grade_card_images(tmp_path / "front.jpg")
    assert grader.check_grader()[0] is False


def test_app_endpoints_settings_and_batch_ai_grade(tmp_path, serve_library):
    scans = tmp_path / "scans"
    scans.mkdir()
    for i in range(1, 4):
        _make_scan(scans / f"c{i}.jpg", size=(1800, 1260))
        _make_scan(scans / f"c{i}_b.jpg", size=(1800, 1260))
    library = tmp_path / "library"
    capture.import_folder(scans, library, "box01")
    app.save_settings(library, {"auto": False, "notify": False})

    gstate = _FakeGraderState()
    with ExitStack() as stack:
        gserver, gurl = _start_fake_grader(gstate)
        stack.callback(gserver.server_close)
        stack.callback(gserver.shutdown)
        _, base = stack.enter_context(serve_library(library, url="http://127.0.0.1:9", grader_url=gurl))
        # /api/grader?refresh=1 health check
        status, ginfo = _call(base + "/api/grader?refresh=1")
        assert status == 200
        assert ginfo["reachable"] is True
        assert ginfo["model"] == "convnext-v2-large-v2"
        assert ginfo["temperature"] == 2.35

        # Settings validation for grader_url
        status, bad = _call(base + "/api/settings", {"grader_url": "ftp://example.com"})
        assert status == 400
        status, bad2 = _call(base + "/api/settings", {"grader_url": f"{gurl},http://127.0.0.1:9"})
        assert status == 400
        status, updated_settings = _call(base + "/api/settings", {"grader_url": gurl + "/"})
        assert status == 200
        assert updated_settings["grader_url"] == gurl

        # Give box01-0001 prices and single-card AI grade it
        status, _ = _call(
            base + "/api/card/box01-0001",
            {"price_ungraded": "15", "price_psa8": "50", "price_psa9": "150", "price_psa10": "500"},
        )
        assert status == 200
        status, graded = _call(base + "/api/card/box01-0001/ai_grade", {})
        assert status == 200
        assert graded["ai_grade"] == "8"
        assert graded["grade_review"]["prediction"] == 8
        assert graded["grade_review"]["within_one"] == pytest.approx(
            sum(graded["ai_prob_map"][str(grade)] for grade in (7, 8, 9)))
        assert graded["ai_expected"] == "7.88"
        assert graded["ai_prob_map"]["8"] == pytest.approx(0.42)
        assert graded["ai_ev"] is not None
        assert graded["ai_ev"]["expected_net"] > 40.0

        # Batch job with redo=False skips box01-0001 and grades remaining 2 cards
        before_count = len(gstate.requests)
        status, job = _call(base + "/api/ai_grade", {"batch": "box01", "redo": False})
        assert status == 200
        for _ in range(100):
            _, job = _call(base + "/api/job")
            if job["state"] != "running":
                break
            threading.Event().wait(0.05)
        assert job["state"] == "done"
        assert len(gstate.requests) - before_count == 2

        # Swapping card sides clears stale ai_* columns
        status, swapped = _call(base + "/api/card/box01-0001/swap", {})
        assert status == 200
        assert swapped["ai_grade"] == ""
        assert swapped["ai_prob_map"] == {}

        # Verify persisted CSV columns include AI_GRADE_COLUMNS
        cols, rows = app.read_catalogue(library)
        for col in grader.AI_GRADE_COLUMNS:
            assert col in cols
        row2 = next(r for r in rows if r["card_id"] == "box01-0002")
        assert row2["ai_grade"] == "8"


def test_profit_uses_the_same_fallback_as_expected_value():
    probs = {g: float(g == 9) for g in range(1, 11)}
    ev = grader.expected_grading_ev(probs, {"price_ungraded": "10", "price_psa8": "100"}, fee=20)
    assert ev["expected_net"] == 70 and ev["p_profitable"] == 1 and ev["p_covered"] == 0


@pytest.mark.parametrize("value", [0, 1, float("nan"), float("inf"), -0.1])
def test_invalid_probability_mass_is_rejected(value):
    assert grader.parse_probs({str(g): value for g in range(1, 11)}) == {}


def test_release_views_use_native_corners_and_reject_changed_model(tmp_path, monkeypatch):
    front = tmp_path / "front.jpg"
    _make_scan(front, size=(2400, 1800))
    views = grader._release_views(front, None)
    assert set(views["corners_b64"]) == {"tl", "tr", "bl", "br"}
    assert "back_b64" not in views
    for encoded in views["corners_b64"].values():
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as im:
            assert im.size == (320, 320)
    monkeypatch.setattr(grader, "grade_card_images", lambda *a, **kw: {"model": "later"})
    with pytest.raises(grader.GraderError, match="model changed"):
        grader.grade_for_model(front, None, {"url": "http://localhost", "model": "old", "reachable": True})
