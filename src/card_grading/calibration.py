"""Compare feeder passes on one card or a fixed stack, without importing or changing scan defaults."""

from __future__ import annotations

import datetime
import io
import json
import math
import re
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import (
    calibration_files,
    capture,
    card_driver,
    card_replies,
    card_tone,
    condition,
    duplicates,
    feeder_diagnostics,
    miscut,
    protection,
    rgb,
    scan_backing,
    scanner_bands,
    scanner_evidence,
    scans,
)

PROFILES = {"300-card": (300, capture.DEFAULT_SCAN_AREA_MM), "600-card": (600, capture.DEFAULT_SCAN_AREA_MM),
            "300-full": (300, None), "600-full": (600, None)}
CARD_MODES = {f"{dpi}-{mode}": mode for dpi in (300, 600) for mode in card_driver.MODES}
CARD_SPEEDS = {f"{key}-{speed}": speed for key in CARD_MODES for speed in card_driver.SPEEDS}
CARD_MODES.update({key: CARD_MODES[key.rsplit("-", 1)[0]] for key in CARD_SPEEDS})
PROFILES.update({key: (int(key.split("-")[0]), capture.DEFAULT_SCAN_AREA_MM) for key in CARD_MODES})
SURROUND_MM = 10  # Source diagnostics only. The crop and grading criteria are independent.
EDGES = ("A", "B")
FEEDS = ("long", "short")
ID = re.compile("[0-9a-f]{32}")
FILES = calibration_files.FILES


def available(profile: str) -> bool:
    return profile in PROFILES and (profile not in CARD_MODES or card_driver.PLUGIN.is_file())


def _clearance(pixels: np.ndarray, backing: np.ndarray, dpi: int, *, depth: int | None = None) -> dict | None:
    """Scan from row zero to the first sustained change from feeder backing in each column.

    Keep the 5th percentile for historical comparisons. Also find the tightest
    continuous half millimetre, including the tips. Ignoring the ends can hide
    a clipped, skewed corner. Black fill is never counted as backing.
    """
    width = pixels.shape[1]
    strip = pixels[:depth if depth is not None else round(dpi * 0.6)]
    step = max(2, round(capture.TIP_DEPTH_MM * dpi / 25.4))
    if len(strip) < step or not strip.shape[1]:
        return None
    # A full-width 600 dpi scan can have over 1,500 columns of backing on each side.
    contrast = np.empty(strip.shape[:2], dtype=bool)
    for start in range(0, len(strip), scans.STRIP_ROWS):
        block = strip[start:start + scans.STRIP_ROWS]
        contrast[start:start + len(block)] = rgb.outside_mask(block, backing, capture.BACKING_MIN_CONTRAST)
    # Start a run only where the next quarter millimetre is different from the backing.
    runs = np.lib.stride_tricks.sliding_window_view(contrast, step, axis=0).all(axis=-1)
    valid = runs.any(axis=0)
    if valid.mean() < 0.90:
        return None
    gaps = runs.argmax(axis=0)
    ends = max(1, len(gaps) // 8)
    if not valid[:ends].any() or not valid[-ends:].any():
        return None
    left = np.median(gaps[:ends][valid[:ends]])
    right = np.median(gaps[-ends:][valid[-ends:]])
    span = max(3, round(capture.TIP_SPAN_MM * dpi / 25.4))
    if width < span:
        return None
    windows = np.lib.stride_tricks.sliding_window_view(np.where(valid, gaps, len(strip)), span)
    tight = int(windows.max(axis=1).min())
    if tight >= len(strip):
        return None
    trim = max(1, round(width * 0.02))
    pixels = float(np.percentile(gaps[trim:-trim][valid[trim:-trim]], 5))
    return {"mm": round(pixels * 25.4 / dpi, 3), "px": round(pixels, 1),
            "tight_mm": round(tight * 25.4 / dpi, 3), "tight_px": tight,
            "left_mm": round(float(left) * 25.4 / dpi, 3), "right_mm": round(float(right) * 25.4 / dpi, 3),
            "contact_pct": round(float((gaps[valid] == 0).mean()) * 100, 1),
            "clear": tight >= condition.MIN_SURROUND_PIXELS}


def _edges(image, backing, dpi, corners=None, *, complete=True) -> dict:
    """Read perpendicular to each page edge, over just the projection of that card edge.

    A bounding box includes empty wedges on a tilted card. Each projected edge
    has different endpoints. Search just beyond the farther endpoint so an
    indistinguishable border doesn't measure as a large gap to interior artwork.
    """
    height, width = image.shape[:2]
    if corners is None:  # Deskewed JPEG in feed axes.
        corners = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    tl, tr, br, bl = corners

    def measure(view, start, end, depth):
        first, last = max(0, round(start)), min(view.shape[1], round(end) + 1)
        if last <= first:
            return None
        return _clearance(view[:, first:last], backing, dpi, depth=max(0, round(depth)) + round(0.15 * dpi))

    across = image.swapaxes(0, 1)
    return {
        "leading": measure(image, tl[0], tr[0], max(tl[1], tr[1])),
        "trailing": measure(image[::-1], bl[0], br[0], height - min(bl[1], br[1])) if complete else None,
        "left": measure(across, tl[1], bl[1], max(tl[0], bl[0])),
        "right": measure(across[::-1], tr[1], br[1], width - min(tr[0], br[0])),
    }


def _margins(edges, key="tight_mm"):
    return {name: reading[key] if reading else None for name, reading in edges.items()}


def _textured_strip(band: np.ndarray, backing: np.ndarray, target: int, dpi: int) -> bool:
    """Require a continuous backing strip. A thin edge shadow may use only surplus space."""
    if not band.size or len(band) < target:
        return False
    # The first contrast outlier ends the clean strip. Never count through an
    # interruption, even if the rest looks like the feeder. Check the entire
    # band for flat or repeated fill, including the part nearest the card.
    _, y, _, h = cv2.boundingRect(rgb.outside_mask(band, backing, capture.BACKING_MIN_CONTRAST))
    return not (h and y < target) and _strip_texture(band, dpi)


def _strip_texture(band: np.ndarray, dpi: int) -> bool:
    """Check original pixels for saturation, flat patches and repeated rows."""
    if (not band.size or band.max() >= 250 or band.min() <= 8
            or not card_driver.textured_rows(Image.fromarray(band))):
        return False
    block = max(1, round(0.5 * dpi / 25.4))
    if min(band.shape[:2]) < block:
        return False
    gray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    span = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((block, block), np.uint8), anchor=(0, 0))
    return cv2.minMaxLoc(span[:len(band) - block + 1, :band.shape[1] - block + 1])[0] >= 4


def _view_box(pixels, corners, dpi, *, surround=False):
    x, y, width, height = cv2.boundingRect(corners)
    margin = math.ceil(SURROUND_MM * dpi / 25.4) if surround else round(2 * dpi / 25.4)
    return (max(0, x - margin), max(0, y - margin), min(pixels.shape[1], x + width + margin),
            min(pixels.shape[0], y + height + margin))


def _corner_views(pixels, corners, dpi):
    """Locate 12 mm squares in the unrotated source view, clamping at the last real pixel."""
    left, top, right, bottom = _view_box(pixels, corners, dpi)
    width, height = right - left, bottom - top
    size = min(round(12 * dpi / 25.4), width, height)
    origins = {}
    for key, (x, y) in zip(("tl", "tr", "br", "bl"), corners, strict=True):
        origins[key] = [max(0, min(width - size, round(float(x)) - left - size // 2)),
                        max(0, min(height - size, round(float(y)) - top - size // 2))]
    return {"width": width, "height": height, "size": size, "origins": origins}


def _surround(pixels, corners, dpi, backing, edges):
    """Inspect native strips outside the tilted tips. Texture alone cannot establish provenance.

    A fitted rectangle can reach outside the page. A worn tip can also be
    closer than the fit. Use the smaller clearance and require whole pixels.
    """
    height, width = pixels.shape[:2]
    target = math.ceil(SURROUND_MM * dpi / 25.4)
    left, top = np.floor(corners.min(axis=0)).astype(int)
    right, bottom = np.ceil(corners.max(axis=0)).astype(int)
    across = pixels.swapaxes(0, 1)
    distances, checks = {}, {}
    for edge, view, limit, start, stop in (
        ("leading", pixels, top, left, right), ("trailing", pixels[::-1], height - 1 - bottom, left, right),
        ("left", across, left, top, bottom), ("right", across[::-1], width - 1 - right, top, bottom),
    ):
        reading = edges.get(edge)
        if not reading:
            distances[edge], checks[edge] = None, "unknown"
            continue
        gap = max(0, min(int(limit), reading["tight_px"]))
        distances[edge] = gap
        if gap < target:
            checks[edge] = "short"
            continue
        # A geometrically large gap can contain painted borders, padding,
        # repeated lines or the start of a second sheet. Keep it unverified.
        begin = max(0, gap - target - math.ceil(dpi / 25.4))
        band = view[begin:gap, max(0, start):stop + 1]
        checks[edge] = "textured" if _textured_strip(band, backing, target, dpi) else "unknown"
    return {"target_mm": SURROUND_MM, "target_px": target, "available_px": distances, "edges": checks}


def _contact_detail(page):
    if page.get("shadows", {}).get("leading"):
        return "A dark band reaches the first row and may be a shadow. Check both corners on the incoming page."
    return "No clear gap is visible between the leading edge and the first row of the incoming page."


def _verdict(result, incoming, saved):
    """A pass needs enough room on all four sides, both before and after deskewing."""
    if result["flagged"] or incoming["leading"]["tight_px"] == 0:
        return "contact", _contact_detail(result)
    for name, reading in incoming.items():
        if reading and reading["tight_mm"] < capture.EXTRACT_SURROUND_MM:
            return "thin", f"The incoming {name} edge has less than {capture.EXTRACT_SURROUND_MM} mm of backing."
    for name, reading in saved.items():
        if reading and not reading["clear"]:
            return "crop", f"Too little backing remains on the {name} edge of the saved crop."
    if not all(incoming.values()) or not all(saved.values()):
        return "unknown", "At least one edge could not be distinguished from the backing."
    return "clear", "Backing is visible along all four edges before and after cropping."


def _strip(rgb: np.ndarray, end: str, dpi: int) -> Image.Image:
    """A magnified portion of the first rows, in the original feeding direction."""
    span = round(18 * dpi / 25.4)
    start = 0 if end == "left" else max(0, rgb.shape[1] - span)
    return Image.fromarray(rgb[:round(4 * dpi / 25.4), start:start + span])


def _head(page: Image.Image, dpi: int) -> capture.PageAnalysis:
    """Include a short-edge-first card and its backing even on a full-area scan."""
    depth = round(120 * dpi / 25.4)
    return capture.PageAnalysis(page if page.height <= depth else page.crop((0, 0, page.width, depth)))


def _clipped(source: Path, pixels: np.ndarray, corners: np.ndarray) -> dict:
    """Pure white and black as the scanner sent them. A linear pass only curves its TIFF."""
    original = source.with_suffix(".jpg")
    if original.is_file():
        try:
            with Image.open(original, formats=["JPEG"]) as image:
                pixels = np.asarray(image.convert("RGB"))
        except (OSError, Image.DecompressionBombError):
            return {}  # The transfer check refuses this pass.
    return card_tone.clipped(pixels, corners)


def _page(source: Path, number: int, dpi: int, *, replay: bool = False) -> tuple[dict, float | None]:
    """Keep the raw TIFF untouched. Reproduce the ordinary card extraction and saved JPEG."""
    def render(kind, image, **options):
        name = f"{kind}_{number}." + ("jpg" if kind == "crop" else "png")
        return calibration_files.render(source.parent / name, image, result, replay=replay, **options)

    with Image.open(source, formats=["TIFF"]) as page:
        result = {"number": number, "pixels": list(page.size), "status": "unknown"}
        stated = scans.stated_dpi(page)
        expected = scan_backing.window(page.size)
        if (stated and abs(stated - dpi) > 1) or (expected and expected != dpi):
            return result | {"detail": "The page resolution differs from the selected setting."}, None
        if capture._is_one_card(*page.size, dpi):
            return result | {"detail": "The driver returned a card-sized page. Check automatic cropping."}, None
        page.info["dpi"] = (dpi, dpi)
        analysis = _head(page, dpi)
        head, found = analysis.pixels, analysis.backing
        if found is None or found.padding_rows[0] or found.colour.min() < capture.FEEDER_BACKING_MIN:
            return result | {"detail": "No reliable feeder backing at the page start."}, None
        backing = found.colour
        rects = analysis.feeder_rectangles
        if analysis.protected:
            # A holder can appear to give excellent margins even when the
            # feeder clipped the plastic. Never calibrate from that gap.
            card, _ = analysis.isolate()
            render("crop", card, quality=95, dpi=(dpi, dpi))
            return result | {"protection": protection.DETECTED, "detail": (
                "Possible sleeve or holder. The inner crop is for identification only. "
                "Use a loose paper card for calibration.")}, None
        if scan_backing.suspect_entry(head, dpi):
            return result | {"detail": "Flat or repeated leading rows cannot establish scanner backing."}, None
        if len(rects) != 1:
            return result | {"detail": "Could not isolate one card against the backing."}, None
        corners = scans.ordered_corners(rects[0])
        x, y, width, height = cv2.boundingRect(corners)
        along, down = corners[1] - corners[0], corners[3] - corners[0]
        result.update(feed="long" if np.linalg.norm(along) > np.linalg.norm(down) else "short",
                      skew_deg=round(float(np.degrees(np.arctan2(along[1], along[0]))), 2))
        if not replay:  # A replay never compares this reading.
            result["clipped"] = _clipped(source, head, corners)
        stop = int(np.flatnonzero(~found.padding_rows)[-1]) + 1
        incoming = _edges(head[:stop], backing, dpi, corners, complete=stop == page.height or stop < len(head))
        raw = head[:stop, max(0, x):x + width]
        gap = incoming["leading"]
        if not gap:
            return result | {"detail": "Could not distinguish the leading border from the backing."}, None
        end = "left" if gap["left_mm"] <= gap["right_mm"] else "right"
        result.update(raw=gap, end=end, margins_mm=_margins(incoming, "mm"), tight_mm=_margins(incoming))
        result["surround"] = _surround(head[:stop], corners, dpi, backing, incoming)
        result["corner_views"] = _corner_views(head[:stop], corners, dpi)
        result.update(feeder_diagnostics.inspect(head[:stop], corners, dpi, result["tight_mm"]))
        # Keep the incoming page axes and origin. The JPEG crop rotates the card,
        # discards the origin and can add a compression halo of its own.
        if gap["clear"]:
            margin = round(.9 * dpi / 25.4)
            left, top = max(0, x - margin), max(0, y - margin)
            region = head[top:min(stop, y + height + margin), left:x + width + margin]
            raw_bands = scanner_bands.measure(Image.fromarray(region), dpi, False, page_origin=(left, top))
            result["bands"] = raw_bands["edges"]
            del region
        render("raw", _strip(raw, end, dpi))
        del raw, head
        # A partial calibration window cannot tell us whether another card is farther down the page.
        if analysis.image is not page:
            analysis = capture.PageAnalysis(page)
        card, note = analysis.isolate()
        del analysis
    if note and note != capture.NOTE_CUT_OFF:
        return result | {"detail": note}, None
    if band := miscut.edge_band(card, dpi):
        result["outer_ink"] = band
    data = render("crop", card, quality=95, dpi=(dpi, dpi), comment=card.info.get("comment", b""))
    result.update(flagged=note == capture.NOTE_CUT_OFF, size=capture.size_of(card, dpi))
    with Image.open(io.BytesIO(data), formats=["JPEG"]) as jpeg:
        result["fingerprint"] = duplicates.fingerprint(jpeg)
        result["rotated"] = duplicates.fingerprint(jpeg.transpose(Image.Transpose.ROTATE_180))
        # extract_card turns a landscape card clockwise. Undo that turn for the comparison only.
        saved = np.asarray(jpeg.transpose(Image.Transpose.ROTATE_90) if result["feed"] == "long" else jpeg)
        extracted = _edges(saved, backing, dpi)
        result.update(saved=extracted["leading"], saved_mm=_margins(extracted))
        render("saved", _strip(saved, end, dpi))
    result["status"], result["detail"] = _verdict(result, incoming, extracted)
    return result, capture.picture_score(card)


def analyse_pair(folder: Path, dpi: int, position: int = 1, *, replay: bool = False) -> list[dict]:
    """Measure both faces. Historical replay regenerates diagnostics in memory without writing them."""
    measured = [_page(folder / f"page_{n:04d}.tif", n, dpi, replay=replay)
                for n in (position * 2 - 1, position * 2)]
    pages = [p for p, _ in measured]
    first, second = (score for _, score in measured)
    if first is None or second is None:
        for p in pages:
            p.pop("bands", None)
        return pages
    if miscut.possible(*(p.get("outer_ink", "") for p in pages)):
        for p in pages:
            p["miscut"] = miscut.REVIEW
    back_first = capture.backs_first([second - first])[0]
    cut = any(p["flagged"] for p in pages)
    for p in pages:
        side = "back" if (p["number"] % 2 == 1) == back_first else "front"
        if side != "front":
            p.pop("bands", None)
        path = folder / f"crop_{p['number']}.jpg"
        data = calibration_files.measured_crop(path, p)
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as card:
            view = condition.inspect_boundary(card, dpi, side, cut)
        candidates = view.get("cut_edge_candidates", [])
        if len(candidates) > 1:
            p["cut_edge_candidates"] = candidates
        p.update(side=side, corners=view.get("confirmed_corners_seen", view["corners_seen"]),
                 excluded_edge=None if len(candidates) > 1 else view["cut_edge"],
                 reasons={key: tip["reason"] or "feed_ambiguity" for key, tip in view["corners"].items()
                          if tip["reason"] or tip.get("provisional")})
    return pages


def _pairs(pages):
    return [pages[i:i + 2] for i in range(0, len(pages), 2)]


def _distance(original, current):
    return (int(original, 16) ^ int(current, 16)).bit_count()


def _distinct(page):
    return (page.get("fingerprint") and page.get("rotated")
            and _distance(page["fingerprint"], page["rotated"]) > duplicates.MAX_DISTANCE)


def _match(original, current):
    """Compare both physical page sides. A quarter turn can flip the two saved crops differently."""
    distances, turns = [], []
    for a, b in zip(original, current, strict=True):
        if not a.get("fingerprint") or not a.get("rotated"):
            turns.append(None)
            continue
        if not b.get("fingerprint"):
            return None
        straight, turned = (_distance(a[key], b["fingerprint"]) for key in ("fingerprint", "rotated"))
        if min(straight, turned) > duplicates.MAX_DISTANCE:
            return None
        # A symmetric back cannot prove a turn, but it can rule out
        # pairing this front with an entirely different back.
        if not _distinct(a):
            turns.append(None)
            continue
        if straight == turned:
            return None
        distances.append(min(straight, turned))
        turns.append(turned < straight)
    if distances:
        return sum(distances) / len(distances), turns
    return None


def _repeat_artwork(pairs) -> int | None:
    """A second instance of an artwork may be face down or turned within the stack."""
    for index, pair in enumerate(pairs):
        if any(_match(other, pair) or _match(other, pair[::-1]) for other in pairs[:index]):
            return index + 1
    return None


def _orientation_issue(reference: dict | None, edge: str, pages: list[dict], *, flipped: bool = False) -> str:
    """Attach stable card numbers to the new pages, without changing page order or pairing.

    A position swap is harmless when both pictures match unambiguously.
    A changed card, face swap, ambiguous match or repeated card invalidates
    the comparison. After changing feed axes, establish a new A/B reference.
    """
    pairs = _pairs(pages)
    if not reference:
        for index, pair in enumerate(pairs, 1):
            if not any(_distinct(p) for p in pair):
                return f"Cannot tell the two directions apart on card {index}. Use a distinctive picture."
        if index := _repeat_artwork(pairs):
            return f"Card {index} looks like an earlier card. Use distinct cards to track both directions."
        for index, pair in enumerate(pairs, 1):
            for p in pair:
                p["card"] = index
        return ""
    originals = _pairs(reference["pages"])
    if len(originals) != len(pairs):
        return "Use the same number of cards in every pass."
    if _repeat_artwork(originals) or _repeat_artwork(pairs):
        return "Cannot match these cards uniquely. Compare each copy separately."
    same_axis = reference.get("feed", "long") == pages[0].get("feed", "long")
    reverse = reference.get("flipped", False) != flipped
    matched = []
    for position, pair in enumerate(pairs, 1):
        candidates = []
        for index, original in enumerate(originals, 1):
            match = _match(original, pair[::-1] if reverse else pair)
            if match:
                candidates.append((match[0], original[0].get("card", index), match[1]))
        candidates.sort()
        if not candidates:
            return f"Artwork differs at position {position}. Use the same cards and keep the same face up."
        score, card, turns = candidates[0]
        if card in matched or (len(candidates) > 1 and candidates[1][0] == score):
            return f"Cannot match position {position} uniquely. Check for duplicates or a missed card."
        if same_axis and any(t != (reference["edge"] != edge) for t in turns if t is not None):
            return f"The other edge went in first at position {position}. Turn it 180° and repeat edge {edge}."
        matched.append(card)
    for pair, card in zip(pairs, matched, strict=True):
        for p in pair:
            p["card"] = card
    return ""


def _root(library: Path) -> Path:
    root = library.resolve() / "calibration"
    if root.is_symlink():
        raise ValueError("Calibration folder cannot be a link")
    return root


def inspect_hardware(library: Path, device: str) -> dict:
    """Save each read separately, even when only the normal capabilities were available."""
    folder = _root(library) / "hardware"
    if folder.is_symlink():
        raise ValueError("Hardware folder cannot be a link")
    report = capture.inspect_scanner(device)
    report.update(id=uuid.uuid4().hex, device=device, card_modes=card_driver.supported_modes(report),
                  checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / (report["id"] + ".tmp")
    pending.write_text(json.dumps(report, indent=2, allow_nan=False))
    pending.replace(pending.with_suffix(".json"))
    return report


def _inspections(library: Path) -> dict:
    """The last check per connection, and what the same physical scanner reported before it."""
    folder = _root(library) / "hardware"
    reports = []
    if folder.is_symlink():
        return {}
    for path in folder.glob("*.json"):
        if not ID.fullmatch(path.stem) or path.is_symlink():
            continue
        try:
            r = json.loads(path.read_text())
            if (r["id"] == path.stem and r["model"] == "FF-680W" and isinstance(r["device"], str)
                    and isinstance(r["checked_at"], str) and isinstance(r["speeds"], list)
                    and all(isinstance(s, str) and s in card_driver.SPEEDS for s in r["speeds"])
                    and isinstance(r["overscan"], bool)
                    and isinstance(r["scanner_id"], (str, type(None)))
                    and all(isinstance(r["positions"][key], dict) for key in ("front", "back", "origin"))):
                reports.append(r)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    latest, baseline, counted, previous = {}, {}, {}, {}
    for report in sorted(reports, key=lambda r: r["checked_at"]):
        latest[report["device"]] = report
        # An address can be reused. Link separate reads only by the serial digest.
        unit = report["scanner_id"]
        if unit and all(report["positions"][s].get("status") == "reported" for s in ("front", "back")):
            baseline.setdefault(unit, report)
        if unit and report.get("counters"):
            previous[report["id"]] = counted.get(unit)
            counted[unit] = {key: report[key] for key in ("checked_at", "counters")}
    return {device: {"latest": {**r, "card_modes": card_driver.supported_modes(r)},
                     "baseline": baseline.get(r["scanner_id"]), "previous": previous.get(r["id"])}
            for device, r in latest.items()}


def artifact(library: Path, session: str, run: str, name: str) -> Path | None:
    """Only files produced by a finished pass may be downloaded."""
    matched = FILES.fullmatch(name)
    if not (ID.fullmatch(session) and ID.fullmatch(run) and matched):
        return None
    path = _root(library) / session / run / name
    report = path.parent / "report.json"
    if path.resolve() != path or not path.is_file() or report.is_symlink() or not report.is_file():
        return None
    if name != "report.json":
        number = int(next(group for group in matched.groups() if group))
        try:
            data = scanner_evidence.read_object(report)
            if not any(page["number"] == number for page in data["pages"]):
                return None
        except (OSError, ValueError, KeyError, TypeError, capture.CaptureError):
            return None
    return path


def _source_pixels(page: Image.Image, *, review: dict | None = None) -> tuple[np.ndarray, np.ndarray, int] | None:
    """Exclude white filler and check any historical margins in the original feed axes."""
    dpi = round(scans.stated_dpi(page) or 0)
    if dpi not in (300, 600) or page.width > 9 * dpi or page.mode != "RGB":
        return None
    analysis = _head(page, dpi)
    found = analysis.backing
    if (found is None or found.padding_rows[0] or found.colour.min() < capture.FEEDER_BACKING_MIN
            or len(analysis.feeder_rectangles) != 1):
        return None
    stop = int(np.flatnonzero(~found.padding_rows)[-1]) + 1
    corners = scans.ordered_corners(analysis.feeder_rectangles[0])
    pixels = analysis.pixels[:stop]
    if review is not None:
        gaps = review["tight_mm"]
        # A shorter scan can be padded back to its old dimensions. Check the last real
        # row as in _page. Never supply a gap that the original report left unknown.
        complete = stop == page.height or stop < len(analysis.pixels)
        incoming = _edges(pixels, found.colour, dpi, corners, complete=complete)
        current = _margins(incoming, "tight_px")
        for edge, mm in gaps.items():
            if mm is None:
                continue
            # Old reports can round millimetres differently. Compare the observed row or column.
            if (type(mm) not in (int, float) or mm < 0 or current.get(edge) != round(mm * dpi / 25.4)
                    or (mm == 0) != (current[edge] == 0)):
                return None
        observed = {edge: reading for edge, reading in incoming.items() if gaps.get(edge) is not None}
        review["surround"] = _surround(pixels, corners, dpi, found.colour, observed)
        review["corner_views"] = _corner_views(pixels, corners, dpi)
    return pixels, corners, dpi


def _receipts(report: dict, session: str | None, run: str | None, *, preview: bool = False) -> list[dict] | None:
    """The image preview and the diagnostics must refer to the same ordered pass."""
    pages = report.get("pages")
    if not isinstance(pages, list) or any(
            not isinstance(p, dict) or type(p.get("number")) is not int or p["number"] != i
            for i, p in enumerate(pages, 1)):
        return None
    # Older image-only manifests identify the TIFFs without asserting a complete pass.
    if preview and set(report) == {"pages"} and all(set(p) == {"number"} for p in pages):
        return [{} for _ in pages]
    count = len(pages)
    cards = report.get("card_count", count // 2)
    driver = report.get("driver", {})
    if (report.get("session") != session or report.get("id") != run or count not in (2, 20)
            or type(cards) is not int or cards * 2 != count or not isinstance(driver, dict)
            or type(report.get("dpi")) is not int or report["dpi"] not in (300, 600)):
        return None
    receipts = driver.get("pages", [{} for _ in pages])
    if (not isinstance(receipts, list) or len(receipts) != count or any(
            not isinstance(p, dict) or type(p.get("page", i)) is not int or p.get("page", i) != i
            for i, p in enumerate(receipts, 1))):
        return None
    return receipts


def source_view(library: Path, session: str, run: str, number: int, *, surround: bool = False) -> bytes | None:
    """Keep up to 2 mm or 10 mm around the tilted card without rotation, interpolation or fill."""
    path = artifact(library, session, run, f"page_{number:04d}.tif")
    if not path:
        return None
    try:
        manifest = path.parent / "report.json"
        before = scanner_evidence.file_stamp(path), scanner_evidence.file_stamp(manifest)
        report = scanner_evidence.read_object(manifest)
        receipts = _receipts(report, session, run, preview=True)
        if receipts is None or not all(before) or not calibration_files.intact(path.parent, report):
            return None
        face = report["pages"][number - 1]
        receipt = receipts[number - 1]
        gaps = face.get("tight_mm", {})
        if not isinstance(gaps, dict):
            return None
        with Image.open(path, formats=["TIFF"]) as page:
            if not _matches_face(path, page, face, receipt):
                return None
            source = _source_pixels(page, review=face if gaps else None)
        if (not source or report.get("dpi", source[2]) != source[2]
                or not calibration_files.intact(path.parent, report)
                or before != (scanner_evidence.file_stamp(path), scanner_evidence.file_stamp(manifest))):
            return None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError,
            Image.DecompressionBombError, SyntaxError, cv2.error, capture.CaptureError):
        return None
    pixels, corners, dpi = source
    left, top, right, bottom = _view_box(pixels, corners, dpi, surround=surround)
    view = Image.fromarray(pixels[top:bottom, left:right])
    buf = io.BytesIO()
    view.save(buf, "PNG", dpi=(dpi, dpi), compress_level=1)
    return buf.getvalue()


def _matches_face(path: Path, page: Image.Image, face: dict, receipt: dict) -> bool:
    """Use the retained height. The paper marker and full JPEG can each have another height."""
    if "tiff_sha256" in receipt and not scanner_evidence.matches(path, receipt["tiff_sha256"]):
        return False
    return (page.n_frames == 1 and face.get("pixels", list(page.size)) == list(page.size)
            and receipt.get("page", face["number"]) == face["number"]
            and receipt.get("width", page.width) == page.width
            and receipt.get("received_lines", page.height) == page.height)


def _review_page(path: Path, face: dict, receipt: dict, dpi: int) -> bool:
    """Check the complete TIFF against the saved pass before combining old and new readings."""
    with Image.open(path, formats=["TIFF"]) as page:
        if not _matches_face(path, page, face, receipt) or round(scans.stated_dpi(page) or 0) != dpi:
            return False
        gaps = face.get("tight_mm", {})
        if not isinstance(gaps, dict):
            return False
        if not gaps:
            face.pop("surround", None)
            face.pop("corner_views", None)
            return True
        source = _source_pixels(page, review=face)
        if source is None or source[2] != dpi:
            return False
        face.update(feeder_diagnostics.inspect(*source, gaps))
        if face.get("status") == "contact":
            face["detail"] = _contact_detail(face)
        return True


def review_edges(library: Path, session: str, run: str) -> dict | None:
    """On-demand diagnostics for earlier passes. Keep original measurements and notes intact."""
    path = artifact(library, session, run, "report.json")
    if not path:
        return None
    try:
        stamps = {path: scanner_evidence.file_stamp(path)}
        report = scanner_evidence.read_object(path)
        receipts = _receipts(report, session, run)
        target = report.get("crop_margin_mm", capture.EXTRACT_SURROUND_MM)
        if (receipts is None or type(target) not in (int, float) or target <= 0
                or not calibration_files.intact(path.parent, report)):
            return None
        pages = [dict(p) for p in report["pages"]]
        for face, receipt in zip(pages, receipts, strict=True):
            source = path.parent / f"page_{face['number']:04d}.tif"
            stamps[source] = scanner_evidence.file_stamp(source)
            if not stamps[source] or not _review_page(source, face, receipt, report["dpi"]):
                return None
        if (any(not stamp or scanner_evidence.file_stamp(file) != stamp for file, stamp in stamps.items())
                or not calibration_files.intact(path.parent, report)):
            return None
        return {"pages": pages, "channels": feeder_diagnostics.channels(pages, target)}
    except (OSError, KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError, capture.CaptureError,
            Image.DecompressionBombError, SyntaxError, cv2.error):
        return None


def _band_checks(a: dict, b: dict) -> list[dict]:
    """After a verified half turn, distinguish a page-relative band from a card-relative one.

    Require a measured clear opposite edge in both passes. A symmetric rim, a
    missing edge and a poor RGB match are all inconclusive. Compare only the
    same physical page side and setting. A page edge alone is not a sensor ID.
    """
    first, second = (next((p for p in run["pages"] if p.get("side") == "front"), None) for run in (a, b))
    if (not first or not second or first["number"] % 2 != second["number"] % 2
            or not all(calibration_files.valid_dimensions(p.get("pixels")) for p in (first, second))
            or first["pixels"][0] != second["pixels"][0]):
        return []
    one, two = first.get("bands", {}), second.get("bands", {})
    checks = []
    for i, edge in enumerate(scanner_bands.EDGES):
        other = scanner_bands.EDGES[(i + 2) % 4]
        if not one.get(edge, {}).get("width"):
            continue
        check = {"edge": edge, "result": "inconclusive"}
        checks.append(check)
        if one.get(other, {}).get("width") != 0 or edge not in two or other not in two:
            continue
        if not two[other]["width"] and scanner_bands.compatible(one[edge], two[edge]):
            axis = 0 if edge in ("left", "right") else 1
            offset = two[edge]["page_xy"][axis] - one[edge]["page_xy"][axis]
            check.update(result="page", offset_px=round(offset, 2))
        elif not two[edge]["width"] and scanner_bands.compatible(one[edge], two[other]):
            check.update(result="card")
    return checks


def _summary(pages: list[dict]) -> dict:
    """Count every page, including unknowns. A card needs both sides to clear all edges."""
    def tightest(key):
        gaps = [gap for page in pages for gap in page.get(key, {}).values()]
        return min(gaps) if gaps and len(gaps) == 4 * len(pages) and None not in gaps else None

    return {"sides": len(pages), "clear": sum(p["status"] == "clear" for p in pages),
            "clear_cards": sum(all(p["status"] == "clear" for p in pair) for pair in _pairs(pages)),
            "contact": sum(p["status"] == "contact" for p in pages),
            "unknown": sum(p["status"] == "unknown" for p in pages),
            "cut_reviews": sorted({p["card"] for p in pages if p.get("miscut") and p.get("card")}),
            "corners": sum(p.get("corners", 0) for p in pages),
            "worst_corners": min((p.get("corners", 0) for p in pages), default=0),
            "max_skew_deg": max((abs(p["skew_deg"]) for p in pages if "skew_deg" in p), default=None),
            "min_raw_mm": tightest("tight_mm"), "min_saved_mm": tightest("saved_mm")}


def _combined_corners(a, b, *, reversed_faces=False):
    """Count distinct physical corners. The B image is upside down relative to A."""
    opposite = {"tl": "br", "tr": "bl", "bl": "tr", "br": "tl"}
    counts = []
    for first, second in zip(a, b, strict=True):
        if any(not isinstance(p.get("reasons"), dict) or p["reasons"].keys() - opposite.keys()
               or len(p["reasons"]) + p.get("corners", -1) != 4 or not p.get("number")
               for p in (first, second)):
            return None
        if (first["number"] % 2 != second["number"] % 2) != reversed_faces:
            return None
        counts.append(sum(code not in first["reasons"] or turned not in second["reasons"]
                          for code, turned in opposite.items()))
    return sum(counts)


def _compare_passes(a, b, *, reversed_faces=False):
    """Summarize a complete match, keeping a change of duplex side out of the setting rankings."""
    if (not a or not b or not a["usable"] or not b["usable"] or not a["pages"]
            or a.get("capture_options") != b.get("capture_options")
            or len(a["pages"]) % 2 or len(a["pages"]) != len(b["pages"])):
        return None
    if (_repeat_artwork(_pairs(a["pages"])) or _repeat_artwork(_pairs(b["pages"]))
            or a.get("device") != b.get("device")):
        return None
    pages = a["pages"] + b["pages"]
    checks, coverage = [], {}
    by_card = {sides[0].get("card", i): sides for i, sides in enumerate(_pairs(b["pages"]), 1)}
    for i, sides in enumerate(_pairs(a["pages"]), 1):
        card = sides[0].get("card", i)
        other = by_card.get(card)
        if not other or card in coverage or any(p.get("card", card) != card for p in sides + other):
            return None
        if reversed_faces:
            other = other[::-1]
        # A and B may each have been matched against a different reference.
        # Before combining corners, verify both sides against one another.
        # Old reports without fingerprints still support pass totals.
        match = _match(sides, other)
        if any(p.get("fingerprint") for p in sides + other) and (not match or False in match[1]):
            return None
        verified = match and match[1] == [True, True] and all(_distinct(p) for p in other)
        if reversed_faces and not verified:
            return None
        if not reversed_faces:
            for check in _band_checks({"pages": sides}, {"pages": other}):
                if len(pages) > 4:
                    check["card"] = card
                checks.append(check)
        coverage[card] = _combined_corners(sides, other, reversed_faces=reversed_faces) if verified else None
    profile, feed, flipped = a["profile"], a.get("feed", "long"), a.get("flipped", False)
    setting = profile + ("/short" if feed == "short" else "") + ("/flipped" if flipped else "")
    options = card_driver.Options.from_request(a)
    if options.detail:
        setting += "/jpeg100"
    if options.double_feed != "default":
        setting += "/df-" + options.double_feed
    if options.tone != "standard":
        setting += "/" + options.tone
    pair = {"profile": profile, "feed": feed, "flipped": flipped, "setting": setting,
            "copy_confirmed": False,
            **options.fields(), **_summary(pages)}
    if checks:
        pair["band_checks"] = checks
    if len(coverage) * 4 == len(pages) and None not in coverage.values():
        pair.update(unique_corners=sum(coverage.values()), complete_cards=sum(n == 8 for n in coverage.values()),
                    incomplete_cards=[card for card, n in coverage.items() if n < 8])
    return pair


def _comparison(runs: list[dict]) -> dict:
    """Rank only matched A and B passes with the same feed axis and face up."""
    latest = {(r["profile"], r.get("feed", "long"), card_driver.Options.from_request(r),
               r.get("flipped", False), r["edge"]): r for r in runs}
    pairs, complementary = [], []
    for profile, feed, options, flipped in dict.fromkeys(key[:4] for key in latest):
        a = latest.get((profile, feed, options, flipped, "A"))
        if pair := _compare_passes(a, latest.get((profile, feed, options, flipped, "B"))):
            pairs.append(pair)
        other = latest.get((profile, feed, options, not flipped, "B"))
        if (pair := _compare_passes(a, other, reversed_faces=True)) and "unique_corners" in pair:
            complementary.append(pair)
    # Preserve existing long-edge profile keys for clients with saved one-card sessions.
    scores = {p["setting"]: (p["worst_corners"], p["corners"]) for p in pairs
              if p["clear"] == p["sides"] and p["worst_corners"] > 0}
    leaders = [key for key in scores if scores[key] == max(scores.values())] if len(pairs) >= 2 else []
    return {"pairs": pairs, "leaders": leaders, "complementary": complementary}


def display_comparison(comparison: dict) -> dict:
    """The overlap calculation assumes the same copy, which artwork alone cannot establish.

    Keep observations and projected locations separate on the wire. Old clients could
    report complete physical cards from the legacy overlap keys, especially for a stack
    turned face down. Show those clients only the independent pass totals.
    """
    def observations(pair):
        metrics = {"unique_corners", "complete_cards", "incomplete_cards"}
        shown = {key: value for key, value in pair.items() if key not in metrics}
        if metrics <= pair.keys():
            shown["artwork_projection"] = {"corner_positions": pair["unique_corners"],
                                             "full_sets": pair["complete_cards"],
                                             "partial_positions": pair["incomplete_cards"]}
        return shown

    return comparison | {"pairs": [observations(pair) for pair in comparison["pairs"]],
                         "flipped_projections": [observations(pair) for pair in comparison["complementary"]],
                         "complementary": []}


def _unfinished(library: Path, completed: set[tuple[str, str]]) -> list[dict]:
    """A failed calibration has no report. Keep its bytes visible and out of the score table."""
    root = _root(library)
    saved = []
    # A failed pass can retain its TIFFs but lose both JSON records.
    for folder in root.glob("*/*"):
        path = folder / "request.json"
        session, run = folder.parent.name, folder.name
        if (not ID.fullmatch(session) or not ID.fullmatch(run) or (session, run) in completed
                or folder.parent.is_symlink() or folder.is_symlink() or not folder.is_dir()):
            continue
        try:
            request = scanner_evidence.read_object(path)
        except capture.CaptureError:
            request = {}
        try:
            assigned, incomplete, unassigned = calibration_files.inventory(folder)
            has_report = (folder / "report.json").exists()
            # The scanner's answers alone are no pages. A refused setting leaves them too.
            remnants = any(p.name not in ("request.json", card_replies.FILE) for p in folder.iterdir())
        except (OSError, ValueError):
            assigned, incomplete, unassigned = 0, 0, 1
            has_report, remnants = False, True
        if not remnants and not path.exists():
            continue
        key = request.get("request_id")
        problem = ("The report or saved files could not be verified. Check the originals before using this pass."
                   if has_report else "This pass has no complete report.")
        if "trial_top_codes" in request or (folder / "restored.json").is_file():
            problem = "Diagnostic trial outside normal calibration. Check the original pages and restoration receipt."
        saved.append({"session": session, "id": run, "folder": str(folder.relative_to(root.parent)), "problem": problem,
                      "request_id": key if isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]{8,128}", key) else "",
                      "captured": request.get("captured") if isinstance(request.get("captured"), str) else "",
                      "pages": assigned, "incomplete": incomplete, "unassigned": unassigned,
                      "evidence_pending": remnants or not request})
    return sorted(saved, key=lambda r: (r["captured"], r["id"]), reverse=True)


def _source_inputs(folder: Path, pages: list[dict], receipts: list[dict], dpi: int) -> bool:
    """Check every retained TIFF against the face measurements, driver receipt and calibration DPI."""
    if not any("pixels" in face for face in pages):
        return True  # Early summaries without measured faces cannot win a comparison.
    for face, receipt in zip(pages, receipts, strict=True):
        if not calibration_files.valid_dimensions(face.get("pixels")):
            return False
        path = folder / f"page_{face['number']:04d}.tif"
        with Image.open(path, formats=["TIFF"]) as page:
            if not _matches_face(path, page, face, receipt) or round(scans.stated_dpi(page) or 0) != dpi:
                return False
    return True


def _bands_valid(bands: dict) -> bool:
    if not isinstance(bands, dict) or set(bands) - set(scanner_bands.EDGES):
        return False
    for band in bands.values():
        if not isinstance(band, dict) or type(band.get("width")) is not int or band["width"] < 0:
            return False
        curve, center = band.get("curve", []), band.get("page_xy", [])
        if (not isinstance(curve, list) or len(curve) < band["width"]
                or not isinstance(center, list) or (band["width"] and len(center) != 2)
                or any(type(value) not in (int, float) for value in center)
                or any(not isinstance(rgb, list) or len(rgb) != 3 or any(type(v) not in (int, float) for v in rgb)
                       for rgb in curve)):
            return False
    return True


def _recorded_pass(folder: Path, report: dict, *, include_references: bool = False) -> bool:
    """One incomplete or corrupt pass must not erase every other session."""
    receipts = _receipts(report, folder.parent.name, folder.name)
    coverage_issues = []
    target = report.get("crop_margin_mm", capture.EXTRACT_SURROUND_MM)
    if (receipts is None or "trial_top_codes" in report or "restored_top_codes" in report
            or not isinstance(report.get("profile"), str) or report["profile"] not in PROFILES
            or PROFILES[report["profile"]][0] != report["dpi"] or report.get("edge") not in EDGES
            or not isinstance(report.get("issues", []), list)
            or (report.get("usable") and (report.get("issues") or any(p.get("pair_issue") for p in report["pages"])))
            or type(report.get("usable")) is not bool or type(target) not in (float, int) or target <= 0
            or not valid_setup(report.get("card_count", 1), report.get("feed", "long"), report.get("flipped", False))
            or not all(isinstance(report.get(k), str) and report[k] for k in ("captured", "device"))
            or not calibration_files.intact(folder, report, coverage_issues=coverage_issues)):
        return False
    card_driver.Options.from_request(report)
    pages = report["pages"]
    for face in pages:
        if (face.get("status") not in ("unknown", "clear", "thin", "contact", "crop")
                or not _bands_valid(face.get("bands", {})) or not isinstance(face.get("shadows", {}), dict)
                or type(face.get("card", 1)) is not int or type(face.get("corners", 0)) is not int
                or not 0 <= face.get("corners", 0) <= 4 or not 1 <= face.get("card", 1) <= len(pages) // 2
                or any(face.get(key) and not re.fullmatch("[0-9a-fA-F]+", face[key])
                       for key in ("fingerprint", "rotated"))):
            return False
        for key in ("tight_mm", "saved_mm"):
            if not isinstance(face.get(key, {}), dict) or any(
                    value is not None and (type(value) not in (int, float) or value < 0)
                    for value in face.get(key, {}).values()):
                return False
    # A standalone reference can carry just the image fingerprints for
    # offline matching. It never supplies a pass ranking.
    reference = (include_references and "summary" not in report and not (folder / "request.json").exists()
                 and not any(folder.glob("page_*")) and all(p.get("fingerprint") for p in pages))
    if not reference and "summary" not in report:
        return False
    summary = _summary(pages)
    if "summary" in report and (not isinstance(report["summary"], dict)
            or not {"sides", "corners", "clear"} <= report["summary"].keys() or any(
            report["summary"][key] != summary[key] for key in report["summary"].keys() & summary.keys())):
        return False
    # Keep the recorded measurements available for inspection. A historical JPEG can
    # reproduce its TIFF exactly without proving that every row is safe to score.
    if coverage_issues:
        report["usable"] = False
        report["issues"] = list(dict.fromkeys([*report.get("issues", []), *coverage_issues]))
    report["channels"] = feeder_diagnostics.channels(pages, target)
    return True


def history(library: Path, session: str = "", *, include_references: bool = False) -> dict:
    """Reopen the most recently used test card, or a selected earlier one."""
    # Other sessions supply picker metadata only. Replaying their TIFFs here would
    # block a one-card review behind the entire archive. No scores leave this branch.
    listed = []
    for path in _root(library).glob("*/*/report.json"):
        group, run = path.parent.parent.name, path.parent.name
        try:
            if not artifact(library, group, run, path.name):
                continue
            stamp = scanner_evidence.file_stamp(path)
            report = scanner_evidence.read_object(path)
            if (stamp and stamp == scanner_evidence.file_stamp(path)
                    and report.get("session") == group and report.get("id") == run
                    and isinstance(report.get("profile"), str) and report["profile"] in PROFILES
                    and "trial_top_codes" not in report and "restored_top_codes" not in report
                    and all(isinstance(report.get(k), str) and report[k] for k in ("captured", "device"))
                    and valid_setup(report.get("card_count", 1), report.get("feed", "long"),
                                    report.get("flipped", False))):
                listed.append((report, path, stamp))
        except (OSError, ValueError, RuntimeError, capture.CaptureError):
            continue
    listed.sort(key=lambda item: item[0]["captured"])
    session = session or (listed[-1][0]["session"] if listed else "new")
    sessions, runs, accounted = {}, [], set()
    for report, path, stamp in listed:
        group = report["session"]
        sessions.setdefault(group, {"id": group, "started": report["captured"],
                                    "card_count": report.get("card_count", 1)})
        if group == session:
            try:
                if (not _recorded_pass(path.parent, report, include_references=include_references)
                        or stamp != scanner_evidence.file_stamp(path)):
                    continue
            except (OSError, ValueError, TypeError, AttributeError, LookupError, RuntimeError,
                    Image.DecompressionBombError, capture.CaptureError, ArithmeticError, SyntaxError, cv2.error):
                continue
            sessions[group]["device"] = report["device"]
            runs.append(report)
        accounted.add((group, report["id"]))
    unfinished = _unfinished(library, accounted)
    if session != "new" and session not in sessions and not any(item["session"] == session for item in unfinished):
        raise ValueError("Unknown calibration session")
    # Keep saved passes inspectable if this library is reopened on a machine without the plugin.
    show_card = card_driver.PLUGIN.is_file() or any(r["profile"] in CARD_MODES for r in runs)
    checks = _inspections(library)
    modes = {"native", "overscan"}
    for check in checks.values():
        modes.update(check["latest"]["card_modes"])
    modes.update(CARD_MODES[r["profile"]] for r in runs if r["profile"] in CARD_MODES)
    speeds = {speed for check in checks.values() for speed in check["latest"]["speeds"] if speed in card_driver.SPEEDS}
    speeds.update(CARD_SPEEDS[r["profile"]] for r in runs if r["profile"] in CARD_SPEEDS)
    # A missing latest pass must not turn an older, better result into the winner.
    paused = any(r["session"] == session and r["evidence_pending"] for r in unfinished)
    comparison = _comparison([] if paused else [r for r in runs if "summary" in r])
    if paused:
        comparison["paused"] = True
    return {"session": session, "sessions": list(reversed(sessions.values())), "runs": runs,
            "unfinished": unfinished,
            "card_driver": card_driver.PLUGIN.is_file(), "inspections": checks,
            "profiles": [{"id": k, "dpi": dpi, "area_mm": area, "card_mode": CARD_MODES.get(k),
                          "speed": CARD_SPEEDS.get(k, "default")}
                         for k, (dpi, area) in PROFILES.items()
                         if (k not in CARD_MODES or (show_card and CARD_MODES[k] in modes))
                         and (k not in CARD_SPEEDS or CARD_SPEEDS[k] in speeds)],
            "comparison": comparison}


def valid_setup(card_count, feed, flipped) -> bool:
    return (type(card_count) is int and card_count in card_driver.CALIBRATION_COUNTS
            and feed in FEEDS and type(flipped) is bool)


def _clipped_share(pages: list[dict]) -> dict | None:
    """Average over every side, or nothing if one side could not be measured."""
    sides = [p.get("clipped") for p in pages]
    if not sides or not all(sides):
        return None
    return {key: round(sum(side[key] for side in sides) / len(sides), 4) for key in ("white", "black")}


def _tone(folder: Path, report: dict, previous: list[dict]) -> dict:
    """What the scanner clipped, and whether a linear pass kept the look of the last standard one."""
    def setup(run):
        return run["profile"], run["edge"], run.get("feed", "long"), run.get("flipped", False)

    def standard(run):
        return card_driver.Options.from_request(run).tone == "standard"

    def side(page):  # The same face of the same card, even if the stack was loaded in another order.
        return page.get("card", (page["number"] + 1) // 2), page["number"] % 2

    tone = {"clipped": _clipped_share(report["pages"])}
    before = next((r for r in reversed(previous) if r["usable"] and standard(r) and setup(r) == setup(report)), None)
    if standard(report) or not report["usable"] or not before:
        return tone
    names = {side(p): f"crop_{p['number']}.jpg" for p in before["pages"]}
    sealed = before.get("evidence", {}).get("files", {})
    gaps = []
    for p in report["pages"]:
        original = folder.parent / before["id"] / names.get(side(p), "")
        if not scanner_evidence.file_stamp(original) or (
                sealed and not scanner_evidence.matches(original, sealed.get(original.name))):
            return tone
        with Image.open(original) as first, Image.open(folder / f"crop_{p['number']}.jpg") as second:
            gaps.append(card_tone.difference(first, second))
    return tone | {"reference": before["id"], "before": _clipped_share(before["pages"]), "difference": max(gaps),
                   "limit": card_tone.MAX_DIFFERENCE}


@capture.scanner_session()
def scan_pass(library: Path, session: str, profile: str, edge: str, device: str, *,
              card_count: int = 1, feed: str = "long", flipped: bool = False,
              card_options: card_driver.Options = card_driver.DEFAULT_OPTIONS,
              on_process=None, stop_event=None, on_progress=None, operator_confirmed: bool | None = None,
              before_feed=None, request_id: str = "") -> dict:
    """Record one physical feed. A partial capture stays on disk but cannot enter a comparison."""
    capture.confirm_pass(operator_confirmed)
    if not available(profile):
        raise ValueError("This calibration setting is unavailable on this computer")
    if not valid_setup(card_count, feed, flipped):
        raise ValueError("Choose one or ten cards and a long or short edge first")
    capture.check_recovery(library)
    dpi, area = PROFILES[profile]
    mode = CARD_MODES.get(profile)
    if card_options and not mode:
        raise ValueError("Capture options require the FF-680W card driver")
    speed = CARD_SPEEDS.get(profile, "default")
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    if session != "new" and not ID.fullmatch(session):
        raise ValueError("Invalid calibration session")
    if edge not in EDGES:
        raise ValueError("Choose feed edge A or B")
    check = _inspections(library).get(device, {}).get("latest") if mode else None
    if speed != "default" and (not check or speed not in check["speeds"]):
        raise capture.CaptureError("Check this scanner for available feed speeds before testing that speed")
    if mode in card_driver.EXTRA_MODES and not check:
        raise capture.CaptureError("Check this scanner for available overscan settings before testing this mode")
    if check and mode not in check["card_modes"]:
        raise capture.CaptureError("This scanner did not advertise that overscan mode. Check it or choose Card native.")
    if card_options and check and "formats" in check:
        if card_options.detail and (not check.get("jpeg_range") or check["jpeg_range"][-1] != 100):
            raise capture.CaptureError("The last scanner check did not report JPEG quality 100")
        if card_options.double_feed != "default" and card_options.double_feed not in check.get("double_feed", []):
            raise capture.CaptureError("The last scanner check did not report that double-feed sensitivity")
    previous = []
    if session == "new":
        session = uuid.uuid4().hex
    else:
        previous = history(library, session)["runs"]
        if not previous or previous[-1]["device"] != device:
            raise capture.CaptureError("Use the same scanner for this card or start a new calibration")
        if previous[-1].get("card_count", 1) != card_count:
            raise capture.CaptureError("Use the same number of cards or start a new calibration")
    run = uuid.uuid4().hex
    folder = _root(library) / session / run
    if folder.parent.is_symlink():
        raise ValueError("Calibration session cannot be a link")
    folder.mkdir(parents=True)
    report = {"session": session, "id": run, "captured": datetime.datetime.now().astimezone().isoformat(),
              calibration_files.VERSION: 1,
              "device": device, "profile": profile, "dpi": dpi, "area_mm": area, "edge": edge,
              "card_count": card_count, "feed": feed, "flipped": flipped,
              "crop_margin_mm": capture.EXTRACT_SURROUND_MM, "driver_crop_requested": False, **card_options.fields()}
    if check:
        report["inspection_id"] = check["id"]
    if (mode and mode != "native") or card_options or speed != "default":
        report["readback_required"] = True
    if request_id:
        report["request_id"] = request_id
    scanner_evidence.atomic_json(folder / "request.json", report)

    def ready():
        if before_feed:
            before_feed()
        capture.check_recovery(library)

    progress = (lambda n: on_progress("scan", n // 2, card_count)) if on_progress else None
    start = time.monotonic()
    try:
        pages = capture.scan_pages(folder, resolution=dpi, device=device, duplex=True, driver_crop=False,
                                   scan_area_mm=area, calibration=True, calibration_cards=card_count,
                                   operator_confirmed=operator_confirmed, before_start=ready,
                                   card_mode=mode, card_speed=speed, card_options=card_options,
                                   on_pages=progress,
                                   on_process=on_process, stop_event=stop_event)
        report["scan_seconds"] = round(time.monotonic() - start, 2)
        return analyse_run(folder, report, pages, previous, stop_event=stop_event, on_progress=on_progress)
    except Exception as error:
        if not folder.is_dir():
            raise
        assigned, incomplete, unassigned = scanner_evidence.page_inventory(folder)
        if not assigned and not unassigned:
            if (folder / card_replies.FILE).is_file() and "No feed started" not in str(error):
                problem = str(error).rstrip(".")
                raise capture.CaptureError(f"{problem}. The scanner's answers are in {folder}.") from error
            raise
        raise capture.CaptureError(
            f"{str(error).rstrip('.')}. Kept {assigned} calibration page(s) in {folder} "
            f"({incomplete} incomplete, {unassigned} unassigned fragments). Check before feeding again."
        ) from error


def analyse_run(folder: Path, report: dict, pages: list[Path], previous: list[dict], *,
                stop_event=None, on_progress=None) -> dict:
    """Measure one complete capture from disk. Never re-feed or write to the card catalogue."""
    profile, edge, feed, count = report["profile"], report["edge"], report["feed"], report["card_count"]
    dpi, area = PROFILES[profile]
    mode, speed = CARD_MODES.get(profile), CARD_SPEEDS.get(profile, "default")
    options = card_driver.Options.from_request(report)
    if options and not mode:
        raise capture.CaptureError("A standard pass cannot verify FF-680W capture options")
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    expected = [folder / f"page_{n:04d}.tif" for n in range(1, 2 * count + 1)]
    if (pages != expected or sorted(folder.glob("page_*.tif")) != expected
            or calibration_files.inventory(folder) != (len(expected), 0, 0)
            or any(p.is_symlink() or not p.is_file() or not p.stat().st_size for p in expected)):
        label = "one card" if count == 1 else "ten cards"
        raise capture.CaptureError(f"Expected both sides of {label}. Partial scans were kept. "
                                   "Stop and check the saved pages and the physical load before another pass.")
    before = calibration_files.before_measurement(folder, report)
    if (folder / "sane.json").is_file():
        report["driver"] = scanner_evidence.read_object(folder / "sane.json")
    if mode and not card_driver.confirmed(report.get("driver", {}), mode, speed, dpi, count,
                                          require_readback=report.get("readback_required", False), options=options):
        raise capture.CaptureError("The private driver did not confirm all pages and the requested setting")
    faces, rendered = [], {}
    for position in range(1, count + 1):
        if stop_event and stop_event.is_set():
            raise capture.CaptureError("Calibration stopped")
        if on_progress:
            on_progress("measure", position - 1, count)
        for face in analyse_pair(folder, dpi, position):
            rendered.update(face.pop("inspection_sha256", {}))
            faces.append(face)
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    if on_progress:
        on_progress("measure", count, count)
    widths = [p["pixels"][0] * 25.4 / dpi for p in faces]
    area_ok = (all(abs(width - area[0]) < 3 for width in widths) if area else
               all(width > capture.DEFAULT_SCAN_AREA_MM[0] + 3 for width in widths))
    if mode and mode != "native":
        # The driver verified the requested window. The response may include more columns.
        area_ok = all(width > area[0] - 3 for width in widths)
    issues = []
    if not area_ok:
        issues.append("The page width does not confirm the requested scan area.")
    usable = [r for r in previous if r["usable"]]
    reference = next((r for r in usable if r.get("feed", "long") == feed), usable[0] if usable else None)
    if any(p["status"] == "unknown" or "corners" not in p for p in faces):
        issues.append("Some faces could not be measured reliably.")
    elif any(p["feed"] != feed for p in faces):
        issues.append(f"The feed direction differs from the selection. Reload with the {feed} edge first.")
    elif issue := _orientation_issue(reference, edge, faces, flipped=report.get("flipped", False)):
        # Accept a reversed stack only when all twenty sides independently
        # confirm it. Keep the intended setup and the measured setup separate.
        flipped = report.get("flipped", False)
        if (count == 10 and reference and reference.get("feed", "long") == feed
                and all(_distinct(p) for p in reference["pages"] + faces)
                and not _orientation_issue(reference, edge, faces, flipped=not flipped)):
            report.update(requested_flipped=flipped, flipped=not flipped,
                          notice="All 20 sides matched with the opposite face up. Filed under the observed face.")
        else:
            issues.append(issue)
    diagnostics = report.get("driver", {}).get("pages", [])
    if "driver" in report and len(diagnostics) != len(expected):
        issues.append("Missing page measurements from the driver.")
    elif any(p["expected_lines"] > p["received_lines"] for p in diagnostics):
        issues.append("The driver returned fewer rows than it announced.")
    if options.detail and any(p.get("jpeg_table_match") != 100 for p in diagnostics):
        issues.append("Epson confirmed quality 100, but some JPEG tables differ from the quality 100 reference. "
                      "Originals kept for review.")
    report.update(pages=faces, usable=not issues, issues=issues, summary=_summary(faces),
                  channels=feeder_diagnostics.channels(faces, capture.EXTRACT_SURROUND_MM))
    report["tone"] = _tone(folder, report, previous)
    if calibration_files.inventory(folder) != (len(expected), 0, 0):
        raise capture.CaptureError("The saved calibration pages changed. Check the originals before another pass.")
    calibration_files.record(folder, report, before, rendered)
    if stop_event and stop_event.is_set():
        raise capture.CaptureError("Calibration stopped")
    scanner_evidence.atomic_json(folder / "report.json", report)
    return report
