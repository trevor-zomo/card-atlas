"""HTTP client, image transport encoding, and EV helpers for the ConvNeXt-V2 PSA grader.

Prepare scans locally with Pillow and NumPy and send them to Spark #2 over LAN.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from card_grading import confidence, duplicates, miscut, prices, protection, rgb
from card_grading.boundary import grading_view

DEFAULT_GRADER_URL = "http://192.168.4.213:8002"
DEFAULT_GRADER_MODEL = "convnext-v2-large-v2"
AI_GRADE_COLUMNS = ["ai_grade", "ai_expected", "ai_probs", "ai_model"]
MAX_SEND_SIDE = 1600
DEFAULT_TIMEOUT = 15.0


class GraderError(Exception):
    """A scan could not be prepared, the grader was unreachable or its answer was invalid."""


class ScanPreparationError(GraderError):
    """A local image failed before a request could reach the model."""


def batch_eligible(row: dict) -> bool:
    """Allow provisional estimates on ordinary single-sided scans, never on disputed or obscured captures."""
    return (bool(row.get("front_file")) and not confidence.repeated_image(row) and duplicates.original(row)
            and not miscut.held(row) and not protection.held(row) and not confidence.capture_issue(row))


def _endpoint_url(base_url: str, suffix: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    for known in ("/health", "/grade"):
        if cleaned.endswith(known):
            cleaned = cleaned[: -len(known)]
            break
    if not cleaned:
        raise GraderError("No AI grader URL is configured")
    parts = urllib.parse.urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise GraderError(f"Invalid AI grader URL: {base_url}")
    return f"{cleaned}{suffix}"


@contextmanager
def _preparing(path: Path) -> Iterator[None]:
    """Identify the failed scan for errors reading the header or rendering pixels."""
    try:
        yield
    except (OSError, ValueError, Image.DecompressionBombError, cv2.error) as exc:
        raise ScanPreparationError(f"Could not prepare scan image {path.name}: {exc}") from exc


def _encode_side(image: Image.Image) -> str:
    """Encode an aligned standard full view."""
    if max(image.size) > MAX_SEND_SIDE:
        image.thumbnail((MAX_SEND_SIDE, MAX_SEND_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92, subsampling=0)
    return base64.b64encode(buf.getbuffer()).decode("ascii")


def fetch_health(url: str = DEFAULT_GRADER_URL, timeout: float = 2.0) -> dict:
    """Ask the AI grader server `/health` endpoint and return its JSON metadata."""
    health_url = _endpoint_url(url, "/health")
    request = urllib.request.Request(health_url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise GraderError(f"{health_url} returned HTTP {exc.code}") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise GraderError(f"{health_url}: {exc}") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise GraderError(f"{health_url} did not report ok=true")
    return data


def check_grader(url: str = DEFAULT_GRADER_URL, timeout: float = 2.0) -> tuple[bool, str]:
    """Check whether the ConvNeXt grader server answers `/health` cleanly."""
    try:
        data = fetch_health(url, timeout=timeout)
    except GraderError as exc:
        return False, str(exc)
    model = data.get("model") or DEFAULT_GRADER_MODEL
    device = data.get("device") or "gpu"
    temp = data.get("temperature")
    mae = data.get("best_val_mae")
    extras = [str(device)]
    if temp is not None:
        extras.append(f"T={temp}")
    if mae is not None:
        extras.append(f"val MAE {mae}")
    return True, f"{model} on {url.rstrip('/')} ({', '.join(extras)})"


def image_revision(library: Path, row: dict) -> tuple:
    """Identify both paths and versions, including an absent side or replacement at the same path."""
    def version(key):
        name = row.get(key) or ""
        if not name:
            return None
        try:
            stat = (library / name).stat()
        except FileNotFoundError:
            return name, None
        return name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    return row.get("scanned_at"), version("front_file"), version("back_file")


def _release_jpeg(pixels: np.ndarray) -> str:
    ok, image = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 93])
    if not ok:
        raise ScanPreparationError("Could not encode a grade view")
    return base64.b64encode(image).decode("ascii")


def _release_corners(pixels: np.ndarray) -> dict[str, str]:
    """Cut the four front corners from native pixels, before limiting the full view."""
    h, w = pixels.shape[:2]
    edge = max(1, round(min(h, w) * 0.22))
    corners = {}
    for key in ("tl", "tr", "bl", "br"):
        x, y = (0 if key[1] == "l" else w - edge), (0 if key[0] == "t" else h - edge)
        crop = pixels[y:y + edge, x:x + edge]
        corners[key] = _release_jpeg(cv2.resize(crop, (320, 320), interpolation=cv2.INTER_LANCZOS4))
    return corners


def _release_side(side: str, image: Image.Image) -> dict:
    """Match the v7 renderer's BGR, resizing and JPEG settings."""
    payload = {}
    pixels = cv2.cvtColor(rgb.pixels(image), cv2.COLOR_RGB2BGR)
    if side == "front":
        payload["corners_b64"] = _release_corners(pixels)
    scale = MAX_SEND_SIDE / max(image.size)
    if scale < 1:
        pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    payload[side + "_b64"] = _release_jpeg(pixels)
    return payload


def grade_for_model(front: Path, back: Path | None, state: dict) -> dict:
    options = {"release_views": True} if state.get("validation_parity") else {}
    answer = grade_card_images(front, back, url=state["url"], **options)
    if state.get("reachable") and state.get("model") and state["model"] != answer.get("model"):
        raise GraderError("The grading model changed during inference. Refresh and grade again.")
    return answer


def grade_card_images(
    front_path: Path,
    back_path: Path | None = None,
    url: str = DEFAULT_GRADER_URL,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    release_views: bool = False,
) -> dict:
    """Send front (and optional back) images to `/grade` and return calibrated PSA 1-10 predictions."""
    payload = prepare_grade_images(front_path, back_path, release_views=release_views)
    data = _request_grade(url, payload, timeout)
    return _validated_prediction(data, has_back="back_b64" in payload)


def prepare_grade_images(front_path: Path, back_path: Path | None = None, *, release_views: bool = False) -> dict:
    """Build the exact grader request locally, without contacting a service or modifying either scan."""
    if not front_path.is_file():
        raise ScanPreparationError(f"Front scan missing: {front_path}")
    paths = {"front": front_path}
    if back_path is not None and back_path.is_file():
        paths["back"] = back_path

    def render(side: str, raw: Image.Image) -> dict:
        # Release decoded pixels immediately, even when a large pair runs sequentially.
        with _preparing(paths[side]), closing(raw):
            raw.load()  # Some formats expose orientation only after decoding.
            image = ImageOps.exif_transpose(raw) if raw.getexif().get(274, 1) != 1 else raw
            aligned = grading_view(image if image.mode == "RGB" else image.convert("RGB"))
            return _release_side(side, aligned) if release_views else {side + "_b64": _encode_side(aligned)}

    with ExitStack() as stack:
        images = {}
        for side, path in paths.items():
            with _preparing(path):
                images[side] = stack.enter_context(Image.open(path))
        parts = rgb.process_sides(images["front"], images.get("back"), render)
    return parts["front"] | parts.get("back", {})


def _request_grade(url: str, payload: dict, timeout: float) -> object:
    """Send a prepared request once and preserve service errors for the batch log."""
    grade_url = _endpoint_url(url, "/grade")
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        grade_url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = f"HTTP {exc.code}"
        try:
            err_body = json.load(exc)
            if isinstance(err_body, dict) and err_body.get("error"):
                detail = str(err_body["error"])
        except Exception:
            pass
        raise GraderError(f"AI grader failed ({detail})") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise GraderError(f"Could not reach AI grader at {url}: {exc}") from exc


def _validated_prediction(data: object, *, has_back: bool) -> dict:
    """Check the prediction against the sides sent, even if a scan changed during inference."""
    if not isinstance(data, dict) or "grade" not in data or "expected_grade" not in data or "probs" not in data:
        raise GraderError("AI grader returned an incomplete response")
    if data.get("has_back", has_back) is not has_back:
        raise GraderError("AI grader reported different scan sides than were sent")

    values = parse_probs(data["probs"])
    if not values:
        raise GraderError("AI grader returned an invalid probability distribution")
    probs = {str(g): p for g, p in values.items()}
    try:
        if any(isinstance(data.get(key), bool) for key in ("grade", "expected_grade", "confidence", "within1_prob")):
            raise ValueError
        expected_grade = float(data["expected_grade"])
        grade = int(data["grade"])
        confidence = float(data.get("confidence", values.get(grade, 0)))
        within = float(data.get("within1_prob", 0))
        # The service rounds probabilities to four decimals and the expectation to three.
        if (not 1 <= expected_grade <= 10 or float(data["grade"]) != grade or not 1 <= grade <= 10
                or abs(grade - expected_grade) > 0.5005
                or abs(sum(g * p for g, p in values.items()) - expected_grade) > 0.0033
                or not 0 <= confidence <= 1 or not 0 <= within <= 1):
            raise ValueError
    except (TypeError, ValueError, OverflowError) as error:
        raise GraderError("AI grader returned inconsistent grade or probability fields") from error
    return {
        "grade": grade,
        "expected_grade": expected_grade,
        "probs": probs,
        "cum_probs": data.get("cum_probs") if isinstance(data.get("cum_probs"), dict) else {},
        "confidence": confidence,
        "within1_prob": within,
        "model": str(data.get("model") or DEFAULT_GRADER_MODEL),
        "temperature": data.get("temperature"),
        "latency_ms": data.get("latency_ms"),
        "has_back": has_back,
    }


def parse_probs(raw: str | dict | None) -> dict[int, float]:
    """Parse stored `ai_probs` CSV JSON string into `{1: p1, ..., 10: p10}`, or `{}` when absent/invalid."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict) or len(parsed) != 10:
        return {}
    out: dict[int, float] = {}
    for g in range(1, 11):
        val = parsed.get(str(g), parsed.get(g))
        if val is None:
            continue
        try:
            fval = float(val)
        except (TypeError, ValueError, OverflowError):
            return {}
        if not math.isfinite(fval) or not 0 <= fval <= 1 or isinstance(val, bool):
            return {}
        out[g] = round(fval, 4)
    return out if len(out) == 10 and abs(sum(out.values()) - 1) <= 0.000501 else {}


def format_probs(probs: dict[int | str, float]) -> str:
    """Serialize calibrated PSA 1-10 probs as compact JSON string for CSV storage."""
    clean = {str(g): round(float(probs.get(str(g), probs.get(g, 0.0))), 4) for g in range(1, 11)}
    return json.dumps(clean, separators=(",", ":"))


def apply_grade_to_row(row: dict, result: dict) -> None:
    """Write AI grader fields onto a catalogue row dictionary."""
    row["ai_grade"] = str(int(result["grade"]))
    row["ai_expected"] = f"{float(result['expected_grade']):.2f}"
    row["ai_probs"] = format_probs(result["probs"])
    row["ai_model"] = str(result.get("model") or DEFAULT_GRADER_MODEL)


def clear_grade_from_row(row: dict) -> None:
    """Clear stored AI grader fields when card images change."""
    for col in AI_GRADE_COLUMNS:
        row[col] = ""


def expected_grading_ev(probs: dict[int, float], row: dict, fee: float = 25.0) -> dict | None:
    """Estimate the weighted result across grades 1–10, recording the exact quoted probability.

    A missing lower grade falls back to raw for this projection only. Recommendations
    check coverage separately and individual grade comparisons never use fallbacks.
    """
    if not probs or protection.held(row) or miscut.held(row) or confidence.capture_issue(row):
        return None
    if ("front_file" in row or "back_file" in row) and (
            not row.get("front_file") or not row.get("back_file") or confidence.repeated_image(row)
            or row.get("capture_source") == "photo" or not row.get("dpi")):
        return None
    # A model can still estimate a newly imported image before measurement.
    # Once measurements exist, don't project a payout across unseen tips.
    measured = ("corners_seen", "back_corners_seen", "condition_grade", "centering_worst",
                "measured_sites", prices.SCAN_GRADE_COLUMN, confidence.EDGE_COLUMN)
    if any(row.get(key) not in (None, "") for key in measured) and confidence.projection_issue(row):
        return None
    graded_prices = {g: prices._price(row, col) for g, col in prices.GRADED_FIELDS.items()}
    if not any(price > 0 for price in graded_prices.values()):
        return None

    raw_val = prices._price(row, "price_ungraded")
    own_val = prices._price(row, "value")
    baseline = own_val if own_val > 0 else raw_val

    # Build monotonic conservative fallback downward: if PSA 8 exists and PSA 6 doesn't, keep <= known price
    ev_graded = 0.0
    p_covered = p_profitable = 0.0
    for g in range(1, 11):
        p = float(probs.get(g, 0.0))
        if p <= 0:
            continue
        if graded_prices[g] > 0:
            val_g = graded_prices[g]
            p_covered += p
        elif g < 6:
            val_g = raw_val
        else:
            # Interpolate/bound conservatively from nearest lower known grade price or raw_val
            lower = [graded_prices[k] for k in range(6, g) if graded_prices.get(k, 0) > 0]
            val_g = lower[-1] if lower else raw_val
        ev_graded += p * val_g
        if val_g > fee + baseline:
            p_profitable += p

    net_vs_raw = ev_graded - fee - baseline
    p_8_plus = sum(float(probs.get(g, 0.0)) for g in (8, 9, 10))
    p_9_plus = sum(float(probs.get(g, 0.0)) for g in (9, 10))
    return {
        "expected_value": round(ev_graded, 2),
        "expected_net": round(net_vs_raw, 2),
        "raw_value": round(baseline, 2),
        "fee": round(float(fee), 2),
        "p_profitable": round(p_profitable, 4),
        "p_8_plus": round(p_8_plus, 4),
        "p_9_plus": round(p_9_plus, 4),
        "p_covered": round(p_covered, 4),
    }
