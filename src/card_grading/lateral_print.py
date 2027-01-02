"""Optional inspection aid for two manually opened, registered scanner originals.

Compare lateral print placement on standard loose stock, outside the catalogue
lock. Never infer copy identity, corner support, a grade or permission to link.
"""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import (
    activity,
    app_cards,
    capture,
    card_driver,
    card_tone,
    catalogue,
    copy_positions,
    defect_evidence,
    evidence_checks,
    identify,
    match_evidence,
    page_identity,
    protection,
    reader_images,
    rescan_print,
    scan_backing,
    scanner_evidence,
    scans,
)
from card_grading.app_settings import ApiError
from card_grading.scanner_guard import CaptureError

_GRID_DPI = 300
_PIXEL_MM = 25.4 / _GRID_DPI
# A consistency screen for a visual aid, not a physical-copy or grading cutoff.
_TOL_MM = 2 * _PIXEL_MM


@dataclass(frozen=True)
class LateralPrint:
    """Positive when the second print lies farther right after alignment to the first.

    At matched landmarks, measure the change in perpendicular distance to the
    left stock line and the negated change to the right, in millimetres. Within
    each occupied cell of a 4 by 6 grid on the target interior, average the
    two side medians. Report the median and P10 to P90 of those equally weighted
    cells. This is spatial variation, not uncertainty or a confidence interval.
    """

    offset_mm: float
    range_mm: tuple[float, float]
    occupied_cells: int


@dataclass(frozen=True)
class _Frame:
    picture: np.ndarray
    dpi: float
    origin: tuple[int, int]
    shadow_mm: np.ndarray
    lines: np.ndarray  # lateral stock x = slope * y + intercept, in native pixels


def _edge(strip: np.ndarray, y: np.ndarray, dpi: float, warmth: int) -> np.ndarray | None:
    """Fit the first sustained stock transition from actual cool backing, away from both ends."""
    low = strip.min(axis=2)
    high = strip.max(axis=2)
    red = strip[..., 0] - strip[..., 2]
    backing = (red < 0) & (high < 242) & (low > 120)
    paper = (red >= warmth) | (low >= 220) | (high <= 55) | (high - low >= 40)
    run = max(2, round(dpi * .007))
    begins = np.logical_and.reduce([paper[:, i:i + paper.shape[1] - run + 1] for i in range(run)])
    x = begins.argmax(axis=1)
    outside = round(dpi * .06)
    valid = (x >= 2 * outside) & (backing[:, :outside].mean(axis=1) >= .95)
    if valid.sum() < 75:
        return None
    # Median slope across separated rays resists local marks, dust and dents.
    i, j = np.nonzero((y[:, None] - y[None, :] >= dpi * .5) & valid[:, None] & valid[None, :])
    slope = np.median((x[i] - x[j]) / (y[i] - y[j]))
    intercept = np.median((x - slope * y)[valid])
    valid &= np.abs(x - slope * y - intercept) <= dpi / 150
    if valid.sum() < 75 or min(band.mean() for band in np.array_split(valid, 4)) < .6:
        return None
    return np.polyfit(y[valid], x[valid], 1)


def _shadow(strip: np.ndarray, y: np.ndarray, line: np.ndarray, dpi: float) -> float | None:
    """Require independent support from the falloff in the real exterior backing.

    Alternating dark rails or cool strips can mimic a different cut. The exterior
    darkening must precede both stock edges consistently across the two scans.
    """
    mm = 25.4 / dpi
    steps = np.arange(round(5 / mm), 0, -1)
    x = np.rint(np.polyval(line, y)).astype(int)[:, None] - steps
    if x.min() < 0 or x.max() >= strip.shape[1]:
        return None
    outside = strip[np.arange(len(y))[:, None], x]
    profile = np.median(outside.mean(axis=2), axis=0)
    base = np.median(profile[steps * mm >= 4])
    # Locate a sustained one-eighth drop relative to the local bed on this side.
    dim = profile < base * .875
    dim[steps * mm < _TOL_MM] = True  # the crossing itself can blend paper and backing
    starts = np.flatnonzero(np.logical_and.accumulate(dim[::-1])[::-1])
    if not len(starts):
        return None
    distance = steps[starts[0]] * mm
    if not 2 * _TOL_MM <= distance <= 2.5:
        return None
    return float(distance)


def _frame(image: Image.Image, dpi: int, axis: str) -> _Frame | None:
    """Reduce a native, short-edge-first page. Retain no full-resolution pictures."""
    if axis != "short" or type(dpi) is not int or dpi not in (300, 600):
        return None
    w, h = image.size
    if image.mode != "RGB" or not (3.25 * dpi <= w <= 5 * dpi and 3.2 * dpi <= h <= 5 * dpi):
        return None
    if any(abs(float(d) - dpi) > 1 or not math.isfinite(float(d)) for d in image.info.get("dpi", ())):
        return None
    # Sample native left and right margins. Neither the feed end nor the far end may vote.
    y = np.rint(np.linspace(.40, 3.10, 101) * dpi).astype(int)
    x0, x1 = round(w / 2 - 1.61 * dpi), round(w / 2 - .89 * dpi)
    sides, shadows = [], []
    for left, right, direction in ((x0, x1, 1), (w - x1, w - x0, -1)):
        strip = np.asarray(image.crop((left, 0, right, h)))[y, ::direction].astype(np.int16)
        # A dubious transition between shadow and paper should not survive a change of contrast test.
        a, b = (_edge(strip, y, dpi, threshold) for threshold in (4, 12))
        if a is None or b is None or np.max(np.abs(np.polyval(a - b, y))) * 25.4 / dpi > _TOL_MM:
            return None
        line = (a + b) / 2
        shadow = _shadow(strip, y, line, dpi)
        if shadow is None:
            return None
        shadows.append(shadow)
        line *= direction
        line[1] += left if direction == 1 else right - 1
        if abs(line[0]) > .06:
            return None
        sides.append(line)
    # Reject obvious size or scale errors, and an apparent edge running into the artwork.
    width = np.polyval(sides[1] - sides[0], y) / dpi
    if np.max(np.abs(width - scans.CARD_SHORT_INCHES)) > .10 or np.ptp(width) * 25.4 > 2 * _TOL_MM:
        return None
    x, top = round(w / 2 - dpi), round(.375 * dpi)
    centre = image.crop((x, top, x + 2 * dpi, top + round(2.75 * dpi))).convert("L")
    picture = centre.resize((2 * _GRID_DPI, round(2.75 * _GRID_DPI)), Image.Resampling.LANCZOS)
    return _Frame(np.asarray(picture), dpi, (x, top), np.array(shadows), np.array(sides))


def _tracks(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Keep interior features that track both ways and agree on the print geometry."""
    pad = round(.15 * a.shape[1])
    search = cv2.matchTemplate(b, a[pad:-pad, pad:-pad], cv2.TM_CCOEFF_NORMED)
    _, score, _, corner = cv2.minMaxLoc(search)
    if score < .6:
        return None
    start = cv2.goodFeaturesToTrack(a, 400, .015, 14)
    if start is None or len(start) < 24:
        return None
    guess = start + np.asarray(corner, np.float32) - pad
    params = {"winSize": (31, 31), "maxLevel": 3, "flags": cv2.OPTFLOW_USE_INITIAL_FLOW}
    end, forward, error = cv2.calcOpticalFlowPyrLK(a, b, start, guess, **params)
    check, backward, other = cv2.calcOpticalFlowPyrLK(b, a, end, start.copy(), **params)
    good = (forward.astype(bool) & backward.astype(bool) & (error < 25) & (other < 25)).ravel()
    good &= np.linalg.norm((check - start).reshape(-1, 2), axis=1) < .75
    p, q = start[good, 0], end[good, 0]
    if len(p) < 24:
        return None
    matrix, mask = cv2.estimateAffine2D(p, q, method=cv2.RANSAC, ransacReprojThreshold=2, maxIters=300)
    if matrix is None or mask.sum() < 24 or np.max(np.abs(matrix[:, :2] - np.eye(2))) > .10:
        return None
    keep = mask.ravel().astype(bool)
    return p[keep], q[keep]


def _distances(frame: _Frame, points: np.ndarray, turned: bool) -> np.ndarray:
    if turned:
        points = np.array(frame.picture.shape[::-1]) - 1 - points
    x, y = ((points + .5) * (frame.dpi / _GRID_DPI) - .5 + frame.origin).T
    slope, bias = frame.lines.T
    inward = (x[:, None] - y[:, None] * slope - bias) * (1, -1)
    distances = inward / np.hypot(1, slope) * (25.4 / frame.dpi)
    return distances[:, ::-1] if turned else distances


def _read(a: _Frame, b: _Frame, turned: bool) -> LateralPrint | None:
    tracks = _tracks(a.picture, np.ascontiguousarray(b.picture[::-1, ::-1]) if turned else b.picture)
    if tracks is None:
        return None
    p, q = tracks
    # A rightward move increases the left distance and decreases the right one.
    change = (_distances(b, q, turned) - _distances(a, p, False)) * (1, -1)
    column, row = (p * (4, 6) / a.picture.shape[::-1]).astype(int).T
    cells = row * 4 + column
    if len(set(cells)) < 12 or len(set(row)) < 5 or len(set(column)) < 3:
        return None
    offsets = np.array([np.median(change[cells == cell], axis=0) for cell in np.unique(cells)])
    # One obscured margin, a poor fit or contradictory shifts should give no figure.
    if np.percentile(np.abs(offsets[:, 0] - offsets[:, 1]), 90) > _TOL_MM:
        return None
    low, middle, high = np.percentile(offsets.mean(axis=1), (10, 50, 90))
    if not all(map(math.isfinite, (low, middle, high))) or high - low > 2 * _TOL_MM:
        return None
    return LateralPrint(float(middle), (float(low), float(high)), len(offsets))


def compare_lateral_print(a: _Frame | None, b: _Frame | None, turns: int) -> LateralPrint | None:
    """Compare native pages with a known unambiguous registration of zero or two quarter turns."""
    if a is None or b is None or type(turns) is not int or turns not in (0, 2):
        return None
    other = b.shadow_mm[::-1] if turns else b.shadow_mm
    if np.max(np.abs(a.shadow_mm - other)) > _TOL_MM:
        return None
    direct, reverse = _read(a, b, bool(turns)), _read(b, a, bool(turns))
    if direct is None or reverse is None:
        return None
    # Swapping the inputs reverses the sign, except when the reference also rotates 180°.
    if abs(direct.offset_mm - (reverse.offset_mm if turns else -reverse.offset_mm)) > _TOL_MM:
        return None
    return direct


_UNAVAILABLE = (ApiError, CaptureError, OSError, RuntimeError, ValueError, TypeError, LookupError, AttributeError,
                ArithmeticError, SyntaxError, sqlite3.Error, Image.DecompressionBombError, cv2.error)


def _eligible(row: dict) -> bool:
    """A crop or a stored clearance by itself cannot establish a scanner acquisition."""
    if (row.get("capture_source") != "scanner" or row.get("recovery_position") or capture.keeps_uploads(row)
            or row.get("protected_input_sha256")
            or row.get("read_source") == "device" and not row.get(reader_images.MEDIA)
            or row.get("card_size") != scans.STANDARD or row.get("dpi") not in ("300", "600")
            or row.get("sides") not in capture.SIDES_KNOWN or row.get("status") != "ok"
            or row.get("read_size") and row["read_size"] != scans.STANDARD
            or not re.fullmatch(r"[a-f0-9]{64}", row.get("source_digest") or "")
            or row.get("read_warning") or protection.held(row) or capture.pair_flagged(row)
            or match_evidence.pair_hold(row) or scan_backing.unverified(row)):
        return False
    code = identify.card_code(row["year"], row["brand"], row["card_number"], row["player"])
    if not code or row.get("card_code") != code:
        return False
    for side in page_identity.SIDES:
        page = Path(row[side + "_original"])
        data = scan_backing.read(row, side)
        if (not scanner_evidence.archived_page(page, row["load_id"])
                or not scanner_evidence.MEDIA_PATH.fullmatch(row[side + "_file"])
                or Path(row[side + "_file"]).name != f"{row['card_id']}_{side}.jpg"
                or data.get("paired") is not True or type(data.get("cut")) is not bool
                or not isinstance(data["shadows"], list) or not set(data["shadows"]) <= set(scan_backing.EDGES)
                or any(edge in data["shadows"] or type(data["raw"][edge]) is not int or data["raw"][edge] <= 0
                       for edge in ("left", "right"))):
            return False
    return True


def snapshot(library: Path, rows: list[dict], target: dict, scan: dict) -> tuple:
    """Bracket registration and both face readings, including the unshown page and its companion."""
    try:
        pair = target, scan
        if (not all(map(_eligible, pair)) or target["load_id"] == scan["load_id"]
                or target["card_code"] != scan["card_code"] or match_evidence.identity_conflict(*pair)):
            return ()
        root = library.resolve()
        groups = app_cards.same_card(rows)
        members = {r["card_id"]: r for row in pair for r in groups.get(row["card_id"], [row])}
        if any(not _eligible(r) for r in members.values() if r not in pair):
            return ()
        paths = {root / name for name in activity.image_paths(members.values())}
        if any(path.resolve() != path for path in paths):
            return ()
        paths.update((root / catalogue.CATALOGUE_FILE, root / catalogue.CATALOGUE_DB_FILE))
        for row in members.values():
            archive = root / scanner_evidence.ARCHIVES / row["load_id"]
            protected = root / ".scan_requests/protected" / (row["source_digest"] + ".json")
            if (archive.resolve() != archive or protected.resolve() != protected
                    or protected.exists() or protected.is_symlink()):
                return ()
            paths.update(archive.iterdir())
            paths.add(scanner_evidence.intent_path(root, row["load_id"]))
            marker = archive / scanner_evidence.ACQUISITION
            if marker.is_file() and (key := scanner_evidence.read_object(marker).get("request_id")):
                paths.add(scanner_evidence._request_path(root, key))
        revision = catalogue.revision(root)
        if not revision:
            return ()
        return (root, revision, activity.version(target), activity.version(scan),
                {p: scanner_evidence.file_stamp(p) for p in paths})
    except _UNAVAILABLE:
        return ()


def _verified(library: Path, rows: list[dict], target: dict, scan: dict) -> bool:
    """Follow the complete feeder history and current partners, including non-measuring members."""
    ids = {target["card_id"], scan["card_id"]}
    if len(ids) != 2 or sum(row["card_id"] in ids for row in rows) != 2:
        return False
    history = copy_positions.Positions(library, rows, ids)
    if history.pairing(target["card_id"], scan["card_id"]) or evidence_checks.holds(library, rows, ids):
        return False
    for row in (target, scan):
        position = history.positions[row["card_id"]]
        if (not position.feed_ids or not position.ordinal or reader_images.working_pair_issue(library, row)):
            return False
        # A repaired row can retain its historical ordinal even after a page exchange.
        # Require precisely this slot's two original pages, in either current face order.
        folder = library / scanner_evidence.ARCHIVES / row["load_id"]
        manifest = scanner_evidence.read_object(folder / "manifest.json")
        start = 2 * (position.ordinal - 1)
        if (manifest["dpi"] != int(row["dpi"]) or "sane.json" not in manifest["files"]
                or any(manifest["settings"].get(k) for k in ("protected", "photo", "single_sided"))
                or set(manifest["pages"][start:start + 2]) != {
                    Path(row[s + "_original"]).name for s in page_identity.SIDES}):
            return False
        for name in ("request.json", "report.json"):
            if name in manifest["files"]:
                receipt = scanner_evidence.read_object(folder / name)
                if receipt.get("feed", "short") != "short":
                    return False
    return True


@lru_cache(maxsize=8192)
def _bounds(paths: tuple[Path, ...], stamps: tuple, dpi: int) -> tuple[int, int, int]:
    """Check that the TIFF really is the corresponding JPEG prefix. Cache only the three row counts."""
    page, jpeg, receipt = paths
    driver = scanner_evidence.read_object(receipt)
    number = int(scanner_evidence.PAGE.fullmatch(page.name)[1])
    info = driver["pages"][number - 1]
    scanner_evidence._check_pair(page, jpeg, info, dpi, pilot=bool(driver.get("pilot_cards")),
                                 window=driver["verified_window_px"],
                                 detail=card_driver.Options.from_request(driver).detail, look=card_tone.used(driver))
    if stamps != tuple(map(scanner_evidence.file_stamp, paths)):
        raise ValueError("Transfer changed during comparison")
    height = info["received_lines"]
    return height, info["expected_lines"], info.get("jpeg_lines", height) - height


def _registered_frame(library, row, side, crop, turn):
    """Follow the current face assignment and corroborate its rotation against the untouched print."""
    dpi = int(row["dpi"])
    path = library / row[side + "_original"]
    paths = (path, scanner_evidence.companion(path, row["load_id"]), path.parent / "sane.json")
    stamps = tuple(map(scanner_evidence.file_stamp, paths))
    data = scan_backing.read(row, side)
    bounds = data["retained"], data["paper_end"], data["extra"]
    if (not all(stamps) or any(type(n) is not int or n < 0 for n in bounds)
            or bounds != _bounds(paths, stamps, dpi)):
        return None
    with Image.open(path) as page:
        if (page.format != "TIFF" or page.n_frames != 1 or page.getexif().get(274, 1) != 1
                or scan_backing.window(page.size) != dpi or scans.stated_dpi(page) != dpi
                or data["retained"] != page.height or not 0 < data["paper_end"] <= page.height):
            return None
        frame = _frame(page, dpi, "short")
    if frame is None:
        return None
    x, y = crop.width // 2, crop.height // 2
    h = round(1.375 * dpi)
    centre = crop.crop((x - dpi, y - h, x + dpi, y + h))
    if defect_evidence.artwork_turns(Image.fromarray(frame.picture), centre, fragments=False) != turn:
        return None
    return frame


def _face(library, pair, side, half_turn):
    paths = [library / row[side + "_file"] for row in pair]
    with Image.open(paths[0]) as a, Image.open(paths[1]) as b:
        markers = (scans.feed_edge(a), scans.feed_edge(b))
        if any(edge not in ("top", "bottom") for edge in markers):
            return None  # A quarter turn changes the displayed axis. Never guess an unmarked edge.
        for image, row in zip((a, b), pair, strict=True):
            if (image.format != "JPEG" or image.width >= image.height or scans.stated_dpi(image) != int(row["dpi"])
                    or image.getexif().get(274, 1) != 1 or scans.scale_conflict(row, image)):
                return None
        # An absent half-turn alone is inconclusive on blank or weakly printed faces.
        turns = 2 if half_turn else 0
        if (defect_evidence.artwork_turns(a, b, fragments=False) != turns
                or rescan_print.print_disagreement(a, scans.rotated_card(b, 180) if turns else b) is not False):
            return None
        first, second = (scan_backing.AXES.index(edge) for edge in markers)
        target = _registered_frame(library, pair[0], side, a, first)
        scan = _registered_frame(library, pair[1], side, b, second)
    # Undo working rotations, then express movement in the displayed target's coordinates.
    native = (turns + second - first) % 4
    result = compare_lateral_print(target, scan, native)
    if result is None:
        return None
    sign = -1 if first else 1
    return native, {"offset_mm": round(sign * result.offset_mm, 2) or 0.0,
                    "range_mm": [round(sign * v, 2) or 0.0 for v in result.range_mm[::sign]]}


def opened(library: Path, rows: list[dict], target: dict, scan: dict, half_turn: list[str]) -> dict:
    """Review only. Either native face missing, weak or inconsistent with its partner withdraws both."""
    pair = target, scan
    try:
        if not _verified(library, rows, *pair):
            return {}
        originals = [library / row[s + "_original"] for row in pair for s in page_identity.SIDES]
        keys = {page_identity.pixels(path) for path in originals}
        if not all(keys) or len(keys) != 4:
            return {}
        front = _face(library, pair, "front", "front" in half_turn)
        back = _face(library, pair, "back", "back" in half_turn) if front else None
        if front and back and front[0] == back[0] and _verified(library, rows, *pair):
            return {"front": front[1], "back": back[1]}
    except _UNAVAILABLE:
        pass
    return {}
