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

from synthetic_surround import scanner_surround

cv2 = pytest.importorskip("cv2")

from card_grading import app, capture, grader, rgb  # noqa: E402


def _make_scan(path, size=(2100, 1500), color=(35, 90, 155)):
    im = Image.new("RGB", size, color)
    im.save(path, format="JPEG", quality=92, dpi=(600, 600))


class _FakeGraderState:
    def __init__(self, *, ok: bool = True, fail_next: bool = False):
        self.ok = ok
        self.fail_next = fail_next
        self.validation_parity = False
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
                        "validation_parity": state.validation_parity,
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
            state.requests.append({"front_size": front_size, "back_size": back_size,
                                   "corners": set(body.get("corners_b64", {}))})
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

    # Without any graded prices on file, EV cannot be estimated
    assert grader.expected_grading_ev(parsed, {"price_ungraded": "5.00"}, fee=25.0) is None

    # Conservative fallback when PSA 7 & 9 exist without PSA 6 or 10
    partial_row = {"price_ungraded": "10.00", "price_psa7": "20.00", "price_psa9": "80.00"}
    ev_partial = grader.expected_grading_ev(parsed, partial_row, fee=25.0)
    assert ev_partial is not None
    assert ev_partial["expected_net"] > 0


def test_expected_value_distinguishes_lower_grade_sales_from_fallbacks():
    row = {"price_ungraded": "4", "price_psa3": "10", "price_psa4": "14"}
    ev = grader.expected_grading_ev({3: .75, 4: .25}, row, fee=5)
    assert (ev["expected_value"], ev["expected_net"], ev["p_covered"]) == (11, 2, 1)
    ev = grader.expected_grading_ev({2: .25, 3: .75}, row, fee=5)
    assert ev["expected_value"] == 8.50 and ev["p_covered"] == .75
    assert ev["fully_quoted"] is False


@pytest.mark.parametrize("tail", [.0005, .0004, .00001, 1e-10])
def test_unpriced_tail_survives_storage_and_cannot_borrow_a_zero_weight_grade(tail):
    model = {8: 1 - tail, 10: tail}
    stored = grader.parse_probs(grader.format_probs(model))
    assert stored[10] == tail
    row = {"price_ungraded": "10.00", "price_psa8": "34.00", "price_psa9": "5000.00"}
    partial = grader.expected_grading_ev(stored, row, fee=25)
    assert partial["fully_quoted"] is False and partial["p_covered"] == pytest.approx(1 - tail)
    complete = grader.expected_grading_ev(stored, row | {"price_psa10": "100"}, fee=25)
    assert complete["fully_quoted"] is True and complete["p_covered"] == 1 and complete["expected_net"] < 0


@pytest.mark.parametrize("p", [.9995, .9998, 1.0])
def test_complete_rounded_mass_always_reports_the_actual_sale(p):
    row = {"price_ungraded": "10", "price_psa8": "150"}
    ev = grader.expected_grading_ev({8: p}, row, fee=25)
    assert ev["fully_quoted"] and ev["p_covered"] == ev["p_profitable"] == ev["p_8_plus"] == 1
    assert ev["expected_value"] == 150 and ev["expected_net"] == 115


def test_normalized_sale_and_grade_fee_round_half_cents_independently():
    row = {"price_ungraded": "10.00", "price_psa8": "100", "price_psa9": "100.01"}
    ev = grader.expected_grading_ev({8: .5002, 9: .5002}, row, fee=25.005)
    assert ev["expected_value"] == 100.01 and ev["fee"] == 25.01 and ev["expected_net"] == 65
    assert ev["p_9_plus"] == .5 and ev["fully_quoted"] is True
    for invalid in ({8: .999}, {8: True}, {8: .5, 11: .5}, {7: 0.5, 8: float("nan")}):
        assert grader.expected_grading_ev(invalid, row) is None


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
        # This test needs usable, distinct faces. A duplicate solid page now correctly
        # stops before contacting the remote grader, including for direct requests.
        for suffix, color in (("", (35, 90, 155)), ("_b", (168, 102, 37))):
            card = Image.new("RGB", (1800, 1260), (239, 231, 215))
            card.paste(color, (65, 70, 1700, 1190))
            card.paste((28, 31, 35), (110, 120, 1000 + 40 * i, 225))
            page = scanner_surround(card, 32, f"{i}{suffix}")
            page.save(scans / f"c{i}{suffix}.jpg", quality=98, dpi=(600, 600))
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

        # Unassessed pages must be checked locally before either model route can send them.
        assert _call(base + "/api/card/box01-0001/ai_grade", {})[0] == 409
        assert not gstate.requests
        for i in range(1, 4):
            status, measured = _call(base + f"/api/card/box01-000{i}/measure", {})
            assert status == 200 and not measured["grade_review"]["ai_paused"]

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
        assert not gstate.requests[-1]["corners"]

        # Refreshing the model for a batch should also switch to its native corner renderer.
        gstate.validation_parity = True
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
        assert all(req["corners"] == {"tl", "tr", "bl", "br"} for req in gstate.requests[before_count:])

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
    views = grader.prepare_grade_images(front, release_views=True)
    assert set(views["corners_b64"]) == {"tl", "tr", "bl", "br"}
    assert "back_b64" not in views
    for encoded in views["corners_b64"].values():
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as im:
            assert im.size == (320, 320)
    monkeypatch.setattr(grader, "grade_card_images", lambda *a, **kw: {"model": "later"})
    with pytest.raises(grader.GraderError, match="model changed"):
        grader.grade_for_model(front, None, {"url": "http://localhost", "model": "old", "reachable": True})


@pytest.mark.parametrize("release", [False, True])
def test_offline_preparation_respects_exif_and_non_rgb_without_rewriting(tmp_path, release, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("unexpected network request"))
    front = tmp_path / "front.png"
    image = Image.new("L", (240, 120), 20)
    image.paste(220, (0, 0, 120, 120))
    exif = Image.Exif()
    exif[274] = 6
    image.save(front, exif=exif)
    original = front.read_bytes()
    with pytest.raises(grader.ScanPreparationError, match="missing.jpg"):
        grader.prepare_grade_images(front, tmp_path / "missing.jpg", release_views=release)
    payload = grader.prepare_grade_images(front, release_views=release)
    assert "back_b64" not in payload
    assert ("corners_b64" in payload) is release
    with Image.open(io.BytesIO(base64.b64decode(payload["front_b64"]))) as view:
        assert view.mode == "RGB" and view.size == (120, 240)
        assert min(view.getpixel((60, 60))) > 200 and max(view.getpixel((60, 180))) < 40
    assert front.read_bytes() == original


def test_release_corner_pixels_come_from_original_scan_before_downscaling(tmp_path):
    front = tmp_path / "front.png"
    image = Image.new("RGB", (2000, 1000), "navy")
    # One-pixel stripes would not survive a resize of the full view first.
    for x in range(0, 220, 2):
        image.paste("yellow", (x, 0, x + 1, 220))
    image.save(front)
    payload = grader.prepare_grade_images(front, release_views=True)
    original = cv2.imread(str(front))[:220, :220]
    crop = cv2.resize(original, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    ok, encoded = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 93])
    assert ok and encoded.tobytes() == base64.b64decode(payload["corners_b64"]["tl"])


@pytest.mark.parametrize("release", [False, True])
def test_duplex_payload_is_identical_in_both_processing_modes(tmp_path, monkeypatch, release):
    front, back = tmp_path / "front.jpg", tmp_path / "back.jpg"
    _make_scan(front, size=(1500, 2100), color=(35, 180, 15))
    _make_scan(back, size=(2100, 1500), color=(220, 30, 150))
    together = grader.prepare_grade_images(front, back, release_views=release)
    monkeypatch.setattr(rgb, "MAX_PARALLEL_PIXELS", 0)
    separate = grader.prepare_grade_images(front, back, release_views=release)
    assert list(together) == (["corners_b64"] if release else []) + ["front_b64", "back_b64"]
    assert together == separate
    assert together["front_b64"] != together["back_b64"]


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("truncated", [False, True])
def test_corrupt_back_stops_before_upload(tmp_path, monkeypatch, release, truncated):
    front, back = tmp_path / "front.jpg", tmp_path / "back.jpg"
    _make_scan(front, size=(250, 350))
    back.write_bytes(front.read_bytes()[:-100] if truncated else b"bad jpeg")
    monkeypatch.setattr(grader, "_request_grade", lambda *args: pytest.fail("submitted an incomplete scan"))
    with pytest.raises(grader.GraderError, match="back.jpg"):
        grader.grade_card_images(front, back, release_views=release)


def test_grade_response_uses_submitted_sides_even_if_files_change(tmp_path, monkeypatch):
    front, back = tmp_path / "front.jpg", tmp_path / "back.jpg"
    for path in (front, back):
        _make_scan(path, size=(250, 350))
    answer = {"grade": 6, "expected_grade": 6.0, "probs": {str(g): float(g == 6) for g in range(1, 11)}}

    def request(url, payload, timeout):
        assert "back_b64" in payload
        back.unlink()
        return answer  # Older servers can omit has_back.

    monkeypatch.setattr(grader, "_request_grade", request)
    assert grader.grade_card_images(front, back)["has_back"] is True
    for invalid in (False, "true", 1):
        with pytest.raises(grader.GraderError, match="scan sides"):
            grader._validated_prediction(answer | {"has_back": invalid}, has_back=True)


@pytest.mark.parametrize("field", ["grade", "expected_grade", "confidence", "within1_prob"])
def test_grade_response_rejects_booleans_in_numeric_fields(field):
    answer = {"grade": 1, "expected_grade": 1, "probs": {str(g): float(g == 1) for g in range(1, 11)}}
    with pytest.raises(grader.GraderError, match="inconsistent"):
        grader._validated_prediction(answer | {field: True}, has_back=False)
