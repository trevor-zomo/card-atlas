"""Early, advisory checks. A warning never grades a card or decides which copy it is."""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import secrets
from http import HTTPStatus
from itertools import pairwise
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import capture, duplicates, identity_drafts, match_evidence, page_identity, scanner_evidence, scans
from card_grading.app_settings import MAX_UPLOAD_CARDS, SCAN_LANE, ApiError, read_catalogue
from card_grading.loads import load_key

PAIR = "The two sides may not belong together. Check the names and number on the physical card."
MISSING_FEED_PAGE = ("Stop. A page may be missing. Do not reload. Check count and order against saved originals. "
                     "No automatic retry. Each pass needs fresh confirmation.")
GUIDANCE = {
    "blur": ("Soft detail", "Hold the camera steady and tap to focus on the printed name."),
    "glare": ("Possible glare", "Move the light to one side or tilt the sleeve away from it."),
    "edge": ("Check the edges", "Step back until there is space around all four edges."),
    "corner": ("A corner may be missing", "Keep all four corners visible against a plain background."),
    "pair": ("Check both sides", PAIR),
    "reuse": ("A file appears on different cards", capture.REUSED_PAGE),
    "miscut": ("Possible miscut", "Check both faces for adjacent artwork. Keep the full border for review."),
    "duplicate": ("Possible duplicate", "Compare the copies before adding another scan."),
    "missing": ("Missing image", "Retake this side or add it later in Scan repair."),
}
SIDES = ("front", "back")
PHOTO_CHECKS = frozenset({"blur", "edge", "corner", "glare"})


def issue(code, side="", *, advice="", card_id="") -> dict:
    title, tip = GUIDANCE[code]
    return dict(code=code, side=side, title=title, advice=advice or tip, card_id=card_id)


def protected_import(options: dict) -> bool:
    requested = options.get("protected", False)
    if not isinstance(requested, bool):
        raise ApiError("Choose whether all images show protected cards.")
    if requested and (options.get("second_look") or options.get("rescan_target") or options.get("rescan_step")):
        raise ApiError("Import protected cards separately from second looks.")
    return requested


def decode_image(encoded: object, label: str, *, source: bool = False) -> bytes:
    """Validate uploaded pixels. Import can keep original bytes and apply EXIF once in _crop_page."""
    if not isinstance(encoded, str) or not encoded.strip():
        raise ApiError(f"{label}: image data is required")
    text = encoded.strip()
    if "," in text and text[:40].lower().startswith("data:"):
        text = text.split(",", 1)[1]
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ApiError(f"{label}: invalid base64 image data") from error
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if getattr(img, "n_frames", 1) != 1:
                raise ApiError(f"The {label} contains multiple images. Export one file per side in page order.")
            dpi = scans.stated_dpi(img)
            img.load()
            if source:
                if img.format not in capture.SOURCE_EXTENSIONS:
                    raise ApiError(f"Choose an original JPEG, TIFF, PNG, BMP or WebP file for the {label}.")
                return raw
            capture.turn_as_held(img)
            return jpeg(img.convert("RGB"), dpi=(dpi, dpi) if dpi else None)
    except Image.DecompressionBombError as error:
        raise ApiError(f"The {label} is too large to open. Choose a smaller image.") from error
    except (OSError, ValueError) as error:
        raise ApiError(f"Could not open the {label}. Choose a valid JPG or PNG.") from error


def jpeg(image: Image.Image, *, dpi=None) -> bytes:
    out = io.BytesIO()
    # Pillow otherwise copies an input JPEG comment to the preview or
    # replacement crop. Only the four exact CardAtlas edge markers belong here.
    comment = image.info["comment"] if scans.feed_edge(image) else b""
    image.save(out, "JPEG", quality=95, comment=comment, **({"dpi": dpi} if dpi else {}))
    return out.getvalue()


def photo(encoded, label: str, *, declared: bool = False) -> tuple[Image.Image, str]:
    raw = decode_image(encoded, label, source=True)
    return cropped_photo(raw, declared=declared)[:2]


def cropped_photo(raw: bytes, *, declared: bool = False,
                  pair: list[capture.PrefixPage] | None = None,
                  rasters: list[str] | None = None) -> tuple[Image.Image, str, bool]:
    """Preview and repair the same pixels as an upload, with EXIF applied once."""
    with Image.open(io.BytesIO(raw)) as image:
        probes = ()
        key = page_identity.raster(image) if rasters is not None else ""
        if pair is not None and (scans.feed_edge(image) or not scans._from_camera(image)):
            image.load()
            probes = capture.prefix_probes(image)
        capture.turn_as_held(image)
        analysis = capture.PageAnalysis(image, declared=declared)
        card, note, _ = analysis.photo()
        if pair is not None and probes and not analysis.protected:
            pair.append(capture.PrefixPage(raw, probes))
        if rasters is not None and key:
            rasters.append(key)
        return card, note, analysis.protected


def _around(grey: np.ndarray, patch: np.ndarray, share: int, start: int = 0) -> list[float]:
    """The brightness going outwards from a white area, in rings of a hundredth of the card.
    This share of each ring is darker, in percent."""
    away = cv2.distanceTransform(1 - patch, cv2.DIST_C, 3) - start
    step = max(2, round(min(grey.shape) / 96))
    rings = (grey[(away > step * i) & (away <= step * (i + 1))] for i in range(7))
    return [float(np.percentile(ring, share)) for ring in rings if ring.size]


def _lamp(grey: np.ndarray, bright: np.ndarray) -> bool:
    """A large white area that no printed edge ends: the light falls evenly until the print shows again."""
    # White lines and letters that touch the light are no part of it.
    reach = min(grey.shape) // 64
    square = np.ones((2 * reach + 1, 2 * reach + 1), np.uint8)
    solid = cv2.erode(bright, square, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(solid)
    for i, area in enumerate(stats[1:, cv2.CC_STAT_AREA], 1):
        if area >= grey.size * 0.04:
            # A light as wide as the card has white margins beside it. The darker third is the print.
            rings = _around(grey, (labels == i).astype(np.uint8), 30, reach)
            if (len(rings) > 3 and rings[0] >= 200 and rings[0] - rings[-1] >= 25
                    and all(further <= near + 5 for near, further in pairwise(rings))):
                return True
    return False


def _glare(rgb: np.ndarray) -> bool:
    """Large clipped highlights surrounded by darker print. Ignore white margins and text."""
    bright = (rgb.min(axis=2) >= 250).astype(np.uint8)
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = bright.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(bright)
    for i, (x, y, width, height, area) in enumerate(stats[1:], 1):
        if (area < h * w * 0.015 or x < 0.035 * w or y < 0.035 * h
                or x + width > 0.965 * w or y + height > 0.965 * h):
            continue
        patch = (labels == i).astype(np.uint8)
        # Uniforms and logos often have holes or taper to a point. Check the
        # rotated bounds so a thin diagonal reflection can still fill its box.
        outline = cv2.findNonZero(patch)
        hull = cv2.convexHull(outline)
        _, (length, breadth), _ = cv2.minAreaRect(hull)
        if area < 0.84 * cv2.contourArea(hull) or area < 0.70 * (length + 1) * (breadth + 1):
            continue
        ring = cv2.dilate(patch, np.ones((13, 13), np.uint8)) > patch
        # Past the dark line around a white panel the card is just as bright again.
        if ring.any() and np.median(rgb[ring]) < 206 and max(_around(grey, patch, 50)[2:6], default=0) < 225:
            return True
    return _lamp(grey, bright)


def _corner(rgb: np.ndarray) -> bool:
    """An isolated triangular piece of background against two converging, matching margins."""
    n = min(rgb.shape[:2])
    if n < 90:
        return False
    # The margins are read beyond the reach of a large missing piece.
    a, b, c, d = (round(n * k) for k in (0.015, 0.04, 0.23, 0.28))
    for image in (rgb, rgb[::-1], rgb[:, ::-1], rgb[::-1, ::-1]):
        tip, x, y = image[a:b, a:b], image[a:b, c:d], image[c:d, a:b]
        border = np.concatenate((x.reshape(-1, 3), y.reshape(-1, 3)))
        if tip.std(axis=(0, 1)).max() < 18 and border.std(axis=0).max() < 16:
            if np.abs(tip.mean(axis=(0, 1)) - border.mean(axis=0)).mean() > 62:
                return True
    return False


def visual(image: Image.Image, side: str, note: str = "") -> list[dict]:
    small = image.copy()
    small.thumbnail((540, 540), Image.Resampling.LANCZOS)
    rgb = np.asarray(small.convert("RGB"))
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = grey.shape
    # Exclude the boundary. A crisp white border can conceal an unreadable picture.
    center = grey[h // 9:h - h // 9, w // 9:w - w // 9]
    sharpness = cv2.Laplacian(center, cv2.CV_32F).var()
    issues = []
    if min(w, h) < 170 or sharpness < 65:
        issues.append(issue("blur", side))
    if _glare(rgb):
        issues.append(issue("glare", side))
    if _corner(rgb):
        issues.append(issue("corner", side))
    if note == capture.NOTE_CUT_OFF or not 0.615 <= min(h, w) / max(h, w) <= 0.815:
        issues.append(issue("edge", side))
    elif note:
        issues.append(issue("edge", side, advice="Show one complete card against a contrasting background."))
    return issues


def _unreliable(issues) -> bool:
    return any(item["code"] in {"pair", "missing", "blur", "glare"} for item in issues)


def index(library, rows, exclude=(), *, drafts=None) -> list[tuple[int, dict]]:
    """Use all fronts for duplicates. A disputed pair cannot say which back belongs to a front."""
    saved = identity_drafts.records(library) if drafts is None else drafts
    known = []
    for row in rows:
        cid = row["card_id"]
        if cid in exclude or not duplicates.original(row) or not duplicates._is_fingerprint(row.get("fingerprint")):
            continue
        reading = (saved.get(cid) or {}).get("reading", {})
        suspect = (not row.get("back_file") or _unreliable(recorded(row))
                   or capture.MISSING_PAGE in (row.get("note") or "")
                   or match_evidence.face_conflict(row)
                   or (reading and match_evidence.face_conflict(reading)
                       and identity_drafts.current(library, row, saved)))
        known.append((int(row["fingerprint"], 16), row | {"_suspect": True} if suspect else row))
    return known


def nearest(fingerprint: str, known: list, *, for_pair=False) -> tuple[int, dict | None]:
    if not fingerprint:
        return 257, None
    upright, inverted = int(fingerprint, 16), int(duplicates._upside_down(fingerprint), 16)
    best, match = 257, None
    for candidate, row in known:
        if for_pair and row.get("_suspect"):
            continue
        distance = min((candidate ^ upright).bit_count(), (candidate ^ inverted).bit_count())
        if distance < best:
            best, match = distance, row
    return best, match


def _known_back(library, match):
    if "_back" in match:
        return match["_back"]
    path = (library / (match.get("back_file") or "")).resolve()
    if path.is_relative_to(library.resolve()) and path.is_file():
        try:
            with Image.open(path) as image:
                return duplicates.fingerprint(image)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return ""


def _back_conflict(library, known, match, fingerprint):
    """A card back can look like the entire set. Compare the neighboring backs independently."""
    reference = _known_back(library, match)
    if not reference:
        return False
    difference = duplicates.distance(fingerprint, reference)
    if difference > 94:
        return True
    if difference < 30:
        return False
    load = load_key(match)
    position = next(i for i, (_, r) in enumerate(known) if r is match)
    for _, candidate in known[max(0, position - 4):position + 5]:
        if (candidate is match or candidate.get("_suspect")
                or load_key(candidate) != load):
            continue
        other = _known_back(library, candidate)
        if other and duplicates.distance(fingerprint, other) <= min(16, difference // 3):
            return True
    return False


def inspect_pair(library: Path, images: dict, notes: dict, known, *, second=False, expected="",
                 number=0, feeder=False) -> list[dict]:
    """Compare with the saved front and its own back. A similar picture alone never joins two copies."""
    issues = []
    for side, image in images.items():
        flags = visual(image, side, notes.get(side, "")) if image else [issue("missing", side)]
        for flag in flags:
            if not feeder:
                continue
            if flag["code"] == "missing":
                flag["advice"] = MISSING_FEED_PAGE + " Add a missing side from a file in Scan repair."
            elif flag["code"] == "glare":
                flag["advice"] = ("Check the saved original for glare. Keep sleeves, holders and all plastic out of "
                                  "the feeder. Use photos or files for protected cards.")
            elif flag["code"] in ("edge", "corner", "blur"):
                flag["advice"] = ("Check the saved original for clear detail and all four corners. "
                                  "Use a photo or existing file in Scan repair if needed.")
        issues.extend(flags)
    a, b = (duplicates.fingerprint(images[s]) if images.get(s) else "" for s in SIDES)
    distance, match = nearest(a, known)
    if match and distance <= duplicates.MAX_DISTANCE and not second:
        cid = match["card_id"]
        location = cid or f"card {match.get('_index')} in this selection"
        issues.append(issue("duplicate", card_id=cid,
                            advice=f"Compare with {location}. Keep both if they are separate copies."))
    if match and match.get("_suspect"):
        distance, match = nearest(a, known, for_pair=True)
    if a and b and duplicates.distance(a, b) <= 12:
        issues.append(issue("pair", advice="Both photos look alike. Check that one shows the back."))
    elif match and distance <= 32 and expected and match["card_id"] != expected:
        issues.append(issue("pair", card_id=match["card_id"],
                            advice=f"The front looks like {match['card_id']}. Check the selected copy."))
    elif b and match and distance <= 28 and _back_conflict(library, known, match, b):
        issues.append(issue("pair", card_id=match["card_id"],
                            advice="The front resembles a saved card but the backs differ. Check both names."))
    if number and a:
        known.append((int(a, 16), {"card_id": "", "_index": number, "_back": b,
                                   "_suspect": not b or _unreliable(issues)}))
    return issues


def scan_pairing(options: dict, cards: list) -> str:
    """Validate the folder layout, keeping the camera contract separate."""
    pairing = options.get("scan_pairing")
    if pairing not in ("alternating", "named", "fronts", "split_odd") or options.get("preserve_sides"):
        raise ApiError("Choose a scan folder with alternating pages, named backs or fronts only.")
    if not all(isinstance(card, dict) and isinstance(card.get("replacement", False), bool) for card in cards):
        raise ApiError("Check the files in this scan folder.")
    if pairing == "fronts" and any(card.get("back") for card in cards):
        raise ApiError("A fronts-only folder cannot include backs.")
    if pairing in ("alternating", "split_odd") and any(not card.get("back") for card in cards[:-1]):
        raise ApiError("A page is missing from the middle of the sequence. Check the scan folder.")
    return pairing


def check(app, options: dict) -> dict:
    """Check unsaved photos locally. Never ask a remote model to read them."""
    declared = protected_import(options)
    cards = options.get("cards")
    if not isinstance(cards, list) or not 1 <= len(cards) <= MAX_UPLOAD_CARDS:
        raise ApiError(f"Choose between 1 and {MAX_UPLOAD_CARDS} cards.")
    rows = read_catalogue(app.library)[1]
    known = index(app.library, rows)
    pairing = scan_pairing(options, cards) if "scan_pairing" in options else ""
    pairs = []
    decoded = {}
    older = pairing and page_identity.unarchived(rows)
    repeated = []
    scores = []
    results = []
    for number, card in enumerate(cards, 1):
        if not isinstance(card, dict):
            raise ApiError("Choose a front image for each card.")
        images, notes, digests, rasters = {}, {}, {}, []
        legacy = {}
        pair = [] if pairing and card.get("back") and not (declared or card.get("replacement")) else None
        for side in SIDES:
            if side == "front" or card.get(side):
                raw = decode_image(card.get(side), f"card {number} {side}", source=True)
                images[side], notes[side], _ = cropped_photo(
                    raw, declared=declared, pair=pair, rasters=rasters if pairing else None)
                if pairing:
                    digests[side] = hashlib.sha256(raw).hexdigest()
                    if older and (old := page_identity.before_metadata(raw)):
                        legacy[old] = digests[side]
        if pairing:
            pairs.append((digests["front"], digests.get("back", "")))
            if len(rasters) == len(digests):
                decoded.update(zip(digests.values(), rasters, strict=True))
                decoded.update({old: decoded[key] for old, key in legacy.items()})
        if pairing == "alternating":
            scores.append(tuple(capture.picture_score(images[s]) if s in images else None for s in SIDES))
        flags = inspect_pair(app.library, images, notes, known, second=bool(options.get("second_look")),
                             expected=options.get("rescan_target") or "", number=number)
        if pair and len(pair) == 2 and not any(w["code"] == "pair" for w in flags) and capture.repeated_prefix(*pair):
            repeated.append(number - 1)
        results.append({"index": number, "issues": flags})
    start = 0 if pairing == "split_odd" else None
    if scores:
        start = capture._mispaired_from(scores, odd=not cards[-1].get("back"))
    if pairs:
        code = "reuse" if pairing == "named" else "pair"
        for i in page_identity.conflicts(app.library, pairs[:start], rows, decoded):
            if not any(w["code"] == code for w in results[i]["issues"]):
                results[i]["issues"].append(issue(code, advice=capture.REUSED_PAGE))
    if start is not None:
        for result in results[start:]:
            if not any(w["code"] == "pair" for w in result["issues"]):
                result["issues"].append(issue("pair", advice="A page may be missing. Check the scan order."))
    # Keep specific advice for conflicts with other pairs and missing pages.
    for i in repeated:
        flags = results[i]["issues"]
        if not any(w["code"] == "pair" for w in flags):
            flags.append(issue("pair", advice=capture.REPEATED_PREFIX))
    return {"items": results}


def load_review(app, job, options):
    """For compatible clients, review the actual crops before any catalogue lock or card write."""
    if not options.get("check_before_add"):
        return None

    saved = job.kind == "import" and bool(job.recovery_id)
    feeder = job.kind == "scan" or saved

    def review(loaded, swaps, mispaired):
        rows = read_catalogue(app.library)[1]
        known = index(app.library, rows)
        previous = capture.known_pairs(rows)
        pairing = next((p.pairing for pages in loaded for p in pages if p and p.pairing), "")
        numbered = any(page and page.source and scanner_evidence.PAGE.fullmatch(page.source.name)
                       for pages in loaded for page in pages)
        contested = capture.conflicting_pairs(loaded, rows) if numbered else (
            capture.folder_conflicts(app.library, loaded, rows, mispaired) if pairing else set())
        flagged = {}
        for i, (pages, swapped) in enumerate(zip(loaded, swaps, strict=True), 1):
            if job.stop.is_set() or app._closed.is_set():
                raise capture.CaptureError("Stopped before adding the cards.")
            job.at("check", i, len(loaded))
            images, notes = {}, {}
            for side, page in zip(SIDES, reversed(pages) if swapped else pages, strict=True):
                if page is None:
                    if not options.get("single_sided"):
                        images[side] = None
                elif page.path is None:
                    images[side] = None
                else:
                    with Image.open(page.path) as image:
                        images[side] = image.convert("RGB")
                    notes[side] = page.note
            issues = inspect_pair(app.library, images, notes, known, number=i, feeder=feeder,
                                  second=bool(options.get("second_look")), expected=options.get("rescan_target") or "")
            reused = i - 1 in contested and pairing == "named"
            if reused:
                issues.append(issue("reuse"))
            warning = capture.pair_warning(pages, {} if pairing and not numbered else previous) or (
                capture.REUSED_PAGE if i - 1 in contested and not reused else "")
            if warning:
                if not any(w["code"] == "pair" for w in issues):
                    issues.append(issue("pair", advice=warning))
            if mispaired is not None and i - 1 >= mispaired:
                tip = (MISSING_FEED_PAGE if feeder
                       else "A page may be missing. Check the order of this load.")
                issues.append(issue("pair", advice=tip))
            if (job.kind != "upload" and not any(w["code"] == "pair" for w in issues)
                    and capture.possible_miscut(pages)):
                issues.append(issue("miscut"))
            if issues:
                flagged[i] = issues
        if not flagged or job.kind == "upload":
            return flagged
        job.at("review", len(flagged), len(loaded))
        stopped = ("Stopped before adding cards. Original files kept in Saved scans. Do not reload."
                   if saved else "Stopped before adding cards. Original files kept.")
        job.quality_review = {"token": secrets.token_hex(16), "total": len(loaded),
                              **({"second_look": True, "rescan_target": options.get("rescan_target") or ""}
                                 if options.get("second_look") else {}),
                              "items": [{"index": n, "issues": items} for n, items in flagged.items()]}
        try:
            while not job.keep_load.wait(0.25):
                if job.stop.is_set() or app._closed.is_set():
                    raise capture.ReviewStopped(stopped)
            if job.stop.is_set():
                raise capture.ReviewStopped(stopped)
        finally:
            job.quality_review = None
        return flagged

    return review


def decide(app, options: dict) -> dict:
    with app.lock:
        job = app.running(SCAN_LANE)
        if (not job or not job.quality_review or job.stop.is_set() or job.keep_load.is_set()
                or job.quality_review["token"] != options.get("token")):
            raise ApiError("This load has already changed. Check the current scan.", HTTPStatus.CONFLICT)
        if options.get("action") == "stop":
            job.stop.set()
        elif options.get("action") == "keep":
            job.keep_load.set()
        else:
            raise ApiError("Choose whether to keep or stop this load.")
    return {"accepted": True}


def pair_flagged(row: dict) -> bool:
    """Persisted intake evidence also survives edits made with an older client."""
    return capture.pair_flagged(row)


def retain_pair_warning(row: dict) -> None:
    """Older intakes stored this evidence in the editable notes field alone."""
    if capture.MISSING_PAGE not in (row.get("note") or ""):
        return
    checks = recorded(row)
    if not any(i["code"] == "pair" for i in checks):
        row["capture_checks"] = json.dumps([{"code": i["code"], "side": i["side"]}
                                           for i in [*checks, issue("pair")]])


def recorded(row: dict) -> list[dict]:
    try:
        stored = json.loads(row.get("capture_checks") or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(stored, list):
        return []
    return [issue(item["code"], item.get("side", "")) for item in stored
            if isinstance(item, dict) and isinstance(item.get("code"), str) and item["code"] in GUIDANCE]
