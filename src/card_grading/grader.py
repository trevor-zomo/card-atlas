"""HTTP client, image transport encoding, and EV helpers for the ConvNeXt-V2 PSA grader.

Prepare scans locally with Pillow and NumPy and send them to Spark #2 over LAN.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from card_grading import confidence, edge_review, miscut, prices, protection, rgb, scan_backing, scanner_evidence
from card_grading.boundary import grading_view

DEFAULT_GRADER_URL = "http://192.168.4.213:8002"
DEFAULT_GRADER_MODEL = "convnext-v2-large-v2"
AI_OUTPUTS = ("ai_grade", "ai_expected", "ai_probs", "ai_model")
AI_MEDIA = "ai_media_sha256"
AI_EVIDENCE = "ai_evidence_sha256"
AI_GRADE_COLUMNS = [*AI_OUTPUTS, AI_MEDIA, AI_EVIDENCE]
MAX_SEND_SIDE = 1600
DEFAULT_TIMEOUT = 15.0


class GraderError(Exception):
    """A scan could not be prepared, the grader was unreachable or its answer was invalid."""


class ScanPreparationError(GraderError):
    """A local image failed before a request could reach the model."""


def batch_eligible(row: dict, *, has_photo: bool = False) -> bool:
    """Only send a measured, intact duplex pair that supports this card on its own."""
    return not confidence.ai_issue(row, has_photo=has_photo)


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


def pair_digest(library: Path, row: dict) -> str:
    """Bind the ordered pair, including older working files without archived crop hashes."""
    try:
        root = library.resolve()
        digests = []
        for side in ("front", "back"):
            relative = Path(row.get(side + "_file") or "")
            path = root / relative
            if not relative.is_relative_to("images") or ".." in relative.parts or path.resolve() != path:
                return ""
            stamp = scanner_evidence.file_stamp(path)
            if not stamp or not stamp[2] or not (digest := scanner_evidence._digest_at(path, stamp)):
                return ""
            digests.append(digest)
        if digests[0] == digests[1]:
            return ""
        return hashlib.sha256("".join(digests).encode()).hexdigest()
    except (OSError, RuntimeError, ValueError):
        return ""


def archived_pair(row: dict) -> bool:
    """Original pages and both crop receipts predate the AI-specific checksum in some libraries."""
    return bool((row.get("source_digest") or row.get("folder_originals"))
                and row.get("front_crop_sha256") and row.get("back_crop_sha256"))


def measurement_source(library: Path, row: dict) -> str:
    """Track the ordered pair and its calibration before and after measurement."""
    if not (media := pair_digest(library, row)):
        return ""
    parts = [media, *(row.get(k) or "" for k in ("card_id", "front_file", "back_file", "dpi", "image_revision"))]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


# Linked v1 used cut v2 and stock v9. A change to the physical outline
# advances all three receipts together. Retain older readings for review.
# A tied back may require the stricter reading, or show a different
# print, even when all eight tips were measured under the earlier rules.
_LINKED_GEOMETRY_VERSION = 11


def _measurement_receipts(source: str, row: dict, readings: dict, *,
                          linked: bool = False) -> tuple[tuple[str, str], ...]:
    """Current and earlier reviews, each bound to this exact import route, media and readings."""
    if not source:
        return (("", ""),)
    key = scan_backing.assessment_key(row, readings | {scan_backing.MEASURE_MEDIA: ""})
    if edge_review.newly_checked_pair(row):
        key = "loose-perimeter-v3:" + key
    elif row.get("scan_pairing") == "direct":
        key = "direct-perimeter-v2:" + key
    from card_grading import capture

    # Older readings can include a tinted surround or an ambiguous
    # feed edge. Retain the exact historical receipts for review.
    current = _LINKED_GEOMETRY_VERSION
    if capture.intake_cut(row):
        versions = (tuple(f"cut-border-v{n}:" for n in range(current + 1, 0, -1))
                    + tuple(f"stock-frame-v{n}:" for n in range(9, 4, -1)) + ("",))
    else:
        versions = tuple(f"stock-frame-v{n}:" for n in range(current + 8, 4, -1)) + ("",)
    if linked or "|" in (readings.get(scan_backing.MEASURE_MEDIA) or ""):
        # A single scan has no proof of cross-pass agreement. Recognize
        # the previous linked receipt for history, never as a fresh result.
        linked_versions = tuple(f"linked-frame-v{current - i}:" + v for i, v in enumerate(versions[:current]))
        versions = (linked_versions[0], versions[0], *linked_versions[1:], *versions[1:])
    # A single linked release can legitimately use a cut boundary on one
    # pass and a stock outline on the other. The outer version must agree.
    return tuple((hashlib.sha256((source + version + key).encode()).hexdigest(), version.partition(":")[0])
                 for version in versions)


def _measurement_tokens(source: str, row: dict, readings: dict, *, linked: bool = False) -> tuple[str, ...]:
    return tuple(token for token, _ in _measurement_receipts(source, row, readings, linked=linked))


def measurement_seal(source: str, row: dict, readings: dict, *, linked: bool = False) -> str:
    """Only a completed measurement issues a current receipt."""
    return _measurement_tokens(source, row, readings, linked=linked)[0]


def measurement_receipt(library: Path, row: dict) -> tuple[str, bool, str]:
    """Return the expected stamp, whether review is due and the algorithm that produced the stamp."""
    receipt = row.get(scan_backing.MEASURE_MEDIA, "")
    if not isinstance(receipt, str):
        return "", True, ""
    stored = receipt.split("|")
    if len(stored) > 1 and (not stored[0] or stored != sorted(set(stored))):
        return "", True, ""
    (current, version), *earlier = _measurement_receipts(measurement_source(library, row), row, row)
    for prior, previous_version in earlier:
        if prior in stored:
            return prior, True, previous_version
    # A recheck can veto a disputed ratio, never authenticate a damaged receipt.
    return current, not current or current not in stored, version


def measurement_binding(library: Path, row: dict) -> tuple[str, bool]:
    """Return the expected stamp and whether the images still need a local review."""
    key, legacy, _ = measurement_receipt(library, row)
    return key, legacy


def measurement_key(library: Path, row: dict) -> str:
    return measurement_binding(library, row)[0]


def _evidence(row: dict, *, result: bool = False) -> str:
    """Prices and owner edits do not change the evidence for a model estimate."""
    keys = ("scanned_at", "image_revision", "front_file", "back_file", "capture_source", "card_size",
            "source_digest", "folder_originals", "scan_pairing", "front_original", "back_original",
            "front_backing", "back_backing", scan_backing.ASSESSMENT)
    if result:
        keys += (*AI_OUTPUTS, AI_MEDIA)
    parts = [scan_backing.assessment_key(row, row), *(row.get(k) or "" for k in keys)]
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def grade_revision(library: Path, row: dict) -> tuple:
    """Compare the same input images and measurements before dispatch and publication."""
    return image_revision(library, row), _evidence(row), pair_digest(library, row)


def current_estimate(row: dict) -> bool:
    """An old crop receipt cannot make a contradictory estimate usable."""
    if not _consistent_prediction(row):
        return False
    if row.get(AI_EVIDENCE):
        return row[AI_EVIDENCE] == _evidence(row, result=True)
    return not row.get(AI_MEDIA) and archived_pair(row)


def completed(row: dict) -> bool:
    """An estimate for earlier measurements remains in history, but the current pair is waiting."""
    return bool(row.get("ai_grade") and row.get("ai_probs") and current_estimate(row))


def bind_legacy_estimate(row: dict) -> None:
    """Pin an older estimate to the pre-edit readings so undo can restore it without regrading."""
    if not row.get(AI_EVIDENCE) and row.get("ai_grade") and current_estimate(row):
        row[AI_EVIDENCE] = _evidence(row, result=True)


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
    if back_path is not None:
        if not back_path.is_file():
            raise ScanPreparationError(f"Back scan missing: {back_path}")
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


def _consistent_prediction(row: dict) -> bool:
    values = parse_probs(row.get("ai_probs"))
    if not values:
        return False
    mean = sum(g * p for g, p in values.items())
    raw = row.get("ai_expected")
    try:
        if isinstance(row.get("ai_grade"), bool) or isinstance(raw, bool):
            return False
        grade = float(row.get("ai_grade"))
        expected = float(raw) if raw not in (None, "") else mean
    except (TypeError, ValueError, OverflowError):
        return False
    # The service supplies thousandths, the CSV stores hundredths and the probabilities
    # are rounded to four decimals. Some older files supply only the distribution.
    return (grade.is_integer() and 1 <= grade <= 10 and 1 <= expected <= 10
            and abs(grade - expected) <= 0.5005 and abs(grade - mean) <= 0.5038
            and abs(expected - mean) <= 0.0083)


def _unique_probabilities(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate probability")
    return obj


def parse_probs(raw: str | dict | None) -> dict[int, float]:
    """Parse stored `ai_probs` CSV JSON string into `{1: p1, ..., 10: p10}`, or `{}` when absent/invalid."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_probabilities) if isinstance(raw, str) else raw
    except (ValueError, TypeError, RecursionError):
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
        # Keep every reported outcome. A tiny unpriced tail still needs a quote.
        out[g] = fval
    return out if len(out) == 10 and abs(sum(out.values()) - 1) <= 0.000501 else {}


def format_probs(probs: dict[int | str, float]) -> str:
    """Serialize calibrated PSA 1-10 probs as compact JSON string for CSV storage."""
    clean = {str(g): float(probs.get(str(g), probs.get(g, 0.0))) for g in range(1, 11)}
    return json.dumps(clean, separators=(",", ":"))


def apply_grade_to_row(row: dict, result: dict, *, media: str = "") -> None:
    """Write AI grader fields onto a catalogue row dictionary."""
    row["ai_grade"] = str(int(result["grade"]))
    row["ai_expected"] = f"{float(result['expected_grade']):.2f}"
    row["ai_probs"] = format_probs(result["probs"])
    row["ai_model"] = str(result.get("model") or DEFAULT_GRADER_MODEL)
    row[AI_MEDIA] = media
    row[AI_EVIDENCE] = _evidence(row, result=True)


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
    if confidence.scan_record(row) and confidence.projection_issue(row):
        return None
    # Do not fund a submission with impossible grades or silently redistribute
    # their probabilities. The unmodified model distribution stays in the review.
    limit = prices.scan_grade(row) if confidence.scan_record(row) else None
    above = limit is not None and any(g > limit and p > 0 for g, p in probs.items())
    graded_prices = {g: prices._price(row, col) for g, col in prices.GRADED_FIELDS.items()}
    if not any(price > 0 for price in graded_prices.values()):
        return None

    raw_val = prices._price(row, "price_ungraded")
    own_val = prices._price(row, "value")
    baseline = own_val if own_val > 0 else raw_val
    if not raw_val:
        return None

    # A rounded distribution may sum just above or below one. Normalize the
    # entire distribution, never the priced subset. A price at grade 9 is
    # not a sale at 10 even if the unpriced outcome has probability 0.0001.
    if any(type(g) is not int or not 1 <= g <= 10 or isinstance(p, bool)
           or not isinstance(p, (int, float)) or not 0 <= p <= 1 for g, p in probs.items()):
        return None
    weights = {g: Decimal(str(p)) for g, p in probs.items() if p > 0}
    mass = sum(weights.values(), Decimal(0))
    if abs(mass - 1) > Decimal("0.000501"):
        return None
    cent = Decimal("0.01")
    charge = Decimal(str(fee)).quantize(cent, rounding=ROUND_HALF_UP)
    basis = Decimal(str(baseline)).quantize(cent, rounding=ROUND_HALF_UP)
    weighted = covered = profitable = Decimal(0)
    fully_quoted = True
    for g, p in weights.items():
        if graded_prices[g] > 0:
            val_g = graded_prices[g]
            covered += p
        else:
            fully_quoted = False
            # This optional comparison is never a price for a submission.
            lower = [graded_prices[k] for k in range(6, g) if graded_prices.get(k, 0) > 0]
            val_g = lower[-1] if lower else raw_val
        quoted = Decimal(str(val_g))
        weighted += p * quoted
        if quoted > charge + basis:
            profitable += p

    sale = (weighted / mass).quantize(cent, rounding=ROUND_HALF_UP)

    def at_least(grade):
        return round(float(sum((p for g, p in weights.items() if g >= grade), Decimal(0)) / mass), 4)

    return {
        "expected_value": float(sale),
        "expected_net": float(sale - charge - basis),
        "raw_value": float(basis),
        "fee": float(charge),
        "p_profitable": round(float(profitable / mass), 4),
        "p_8_plus": at_least(8),
        "p_9_plus": at_least(9),
        "p_covered": float(covered / mass),
        "fully_quoted": fully_quoted,
        "above_limit": above,
    }
