"""Separate visible wear from evidence of backing in a full FF-680W frame.

All four raw distances are in incoming scanner axes. A saved crop can disqualify
a reading but can never increase the support measured on the incoming page.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache

import numpy as np
from PIL import Image

from card_grading import card_driver, condition, feeder_diagnostics, scans

EDGES = ("leading", "right", "trailing", "left")
AXES = ("top", "right", "bottom", "left")
SITES = frozenset(f"{side} {corner}" for side in ("front", "back") for corner in condition.CORNERS)
COLUMN = "backing_sites"
EXTRA = "backing_review"
CONFLICT = "backing_conflicts"
ASSESSMENT = "backing_assessment_sha256"
HOLDS = ("missing", "alignment", "print", "pair", "scale")
ALIGNMENT_ADVICE = "The artwork does not align. Verify both faces and the physical copy before linking."
PRINT_ADVICE = ("Printed details disagree. Check both faces, the card number and the scan order before linking. "
                "Use separate copies if the cards differ.")
SCALE_ADVICE = "Check the scan resolution, both DPI axes and the card size before measuring."
PRINT_CONFLICT = "centering_conflict"
FRAME_ADVICE = "The printed header and measured borders disagree. Check the orientation before grading."
REVIEW_SIGNALS = {
    PRINT_CONFLICT: FRAME_ADVICE,
    "edge_review": "Check the flagged edges before grading.",
    "corner_tip_review": "Check the flagged corner tips before grading.",
}
MEASURE_MEDIA = "measurement_media_sha256"
MERGED_TIPS = "merged_corner_sites"
OPTIONAL_READINGS = ("centering_inferred", "centering_cropped", *REVIEW_SIGNALS, MEASURE_MEDIA, MERGED_TIPS)
RECHECK = "measurement_hold"  # Projection only. Never write this over the saved measurements.
RECHECK_ADVICE = "The current scans do not confirm the saved measurements. Check the findings and measure again."
_READINGS = (COLUMN, EXTRA, CONFLICT, "measured_sites", "centering_left_right", "centering_top_bottom",
             "centering_worst", "feed_edge_ceilings", *condition.CONDITION_COLUMNS)


def review_advice(row: dict) -> str:
    """Keep physical observations visible while a disputed result has no numeric projection."""
    if row.get(RECHECK):
        return RECHECK_ADVICE
    return next((why for field, why in REVIEW_SIGNALS.items() if row.get(field)), "")


@lru_cache(maxsize=8192)
def _checksum(parts: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _fields(row: dict, names) -> tuple[str, ...]:
    return tuple(str(row.get(name) or "") for name in names)


def page_checksum(row: dict, side: str) -> str:
    """Bind the measured clearance to the incoming page. It follows the page through a side swap."""
    return _checksum(_fields(row, ("load_id", "source_digest", side + "_original", side + "_input_sha256",
                                  side + "_backing")))


def intact_reading(row: dict, side: str) -> bool:
    stored = row.get(side + "_backing_sha256")
    if not row.get(side + "_backing"):
        return not stored
    if stored or row.get("source_digest") or row.get("folder_originals"):
        return stored == page_checksum(row, side)
    return True


def assessment_key(row: dict, columns: dict) -> str:
    """Associate one participant in a linked result with the exact measurements it shares."""
    source = _fields(row, ("card_id", "load_id", "dpi", "front_input_sha256", "back_input_sha256",
                           "front_crop_sha256", "back_crop_sha256", "front_backing_sha256", "back_backing_sha256"))
    # Preserve existing seals when newer, optional findings are absent.
    details = tuple(part for key in OPTIONAL_READINGS if columns.get(key) for part in (key, str(columns[key])))
    return _checksum(source + _fields(columns, _READINGS) + details)


def bind_assessment(sources: list[dict], columns: dict) -> None:
    if columns.get(COLUMN) and any(row.get("source_digest") or row.get("folder_originals") for row in sources):
        columns[ASSESSMENT] = "|".join(sorted(assessment_key(row, columns) for row in sources))


def _assessment_present(row: dict) -> bool:
    return bool(row.get(ASSESSMENT) or (row.get("source_digest") or row.get("folder_originals")) and
                (row.get("front_backing") or row.get("back_backing")) and any(row.get(k) for k in _READINGS))


def window(size: tuple[int, int]) -> int | None:
    """Recognise the standard short-edge frame for consistency checks only. Never set DPI from it."""
    width, height = size
    for expected in (300, 600):
        if width == (round(110 * expected / 25.4) & ~7) and 3.5 * expected <= height <= round(100 * expected / 25.4):
            return expected
    return None


def suspect_entry(scan: np.ndarray, dpi: float) -> bool:
    """Flat, repeated or directly copied rows cannot establish a physical leading margin.

    An arbitrary textured edit can also defeat a visual test. Require the retained
    original pair and matching readback separately before crediting any clearance.
    """
    from card_grading import capture

    height, width = scan.shape[:2]
    rows = max(2, round(capture.EXTRACT_SURROUND_MM * dpi / 25.4))
    if width < 100 or height < 4 * rows:
        return False
    head = scan[:rows]
    if card_driver.textured_rows(Image.fromarray(head)):
        samples = scan[:, ::max(1, width // 8)]
        matches = np.flatnonzero((samples[rows:height - rows + 1] == samples[0]).all(axis=(1, 2))) + rows
        return any(np.array_equal(scan[i:i + rows], head) for i in matches)
    # A wholly flat drawing does not establish a change in bed texture.
    strip = max(2, int(width * capture.BACKING_STRIP_FRACTION))
    for x in (0, width - strip):
        rail = scan[height // 4:height // 4 + rows, x:x + strip]
        low, high = Image.fromarray(rail).convert("L").getextrema()
        if high - low < 4:
            return False
    return True


def incoming(analysis, expected: int, stated: float | None, cut: bool) -> dict:
    """Measure the untouched page before disposing of its decoded arrays."""
    from card_grading import calibration

    if not stated or abs(stated - expected) > 1:
        return {"issue": "dpi"}
    data = {"dpi": round(stated), "cut": cut}
    if not analysis.light_feeder or len(analysis.feeder_rectangles) != 1:
        return data | {"issue": "outline"}
    found = analysis.backing
    if found.padding_rows[0] or suspect_entry(analysis.pixels, stated):
        return data | {"issue": "padding", "cut": True}
    corners = scans.ordered_corners(analysis.feeder_rectangles[0])
    stop = int(np.flatnonzero(~found.padding_rows)[-1]) + 1
    pixels = analysis.pixels[:stop]
    raw = calibration._edges(pixels, found.colour, stated, corners)
    diagnostics = feeder_diagnostics.inspect(pixels, corners, stated, calibration._margins(raw))
    return data | {"colour": found.colour.tolist(), "raw": calibration._margins(raw, "tight_px"),
                   "shadows": [k for k, v in diagnostics["shadows"].items() if v],
                   "overhang": diagnostics["fit_overhang_px"]}


def finish(data: dict, jpeg: Image.Image) -> None:
    """Measure what survived deskew and JPEG encoding, aligned back to page axes."""
    from card_grading import calibration

    marker = scans.feed_edge(jpeg)
    colour = data.pop("colour", None)
    if colour and marker:
        saved = np.asarray(jpeg.rotate(90 * AXES.index(marker), expand=True) if marker != "top" else jpeg)
        reference = np.asarray(colour)
        data["saved"] = calibration._margins(calibration._edges(saved, reference, data["dpi"]), "tight_px")
        # Black fill at a clipped leading tip can make an entire long edge fail.
        # Keep that global failure. Separately test each end, including the tip
        # and an overlap at the midpoint, to support only the opposite corner.
        across = saved.swapaxes(0, 1)
        data["ends"] = {}
        for edge, view in zip(EDGES, (saved, across[::-1], saved[::-1], across), strict=True):
            if (data["saved"].get(edge) or 0) >= condition.MIN_SURROUND_PIXELS:
                continue
            middle = view.shape[1] // 2
            overlap = max(3, round(.5 * data["dpi"] / 25.4))
            halves = (view[:, :middle + overlap], view[:, max(0, middle - overlap):])
            readings = [calibration._clearance(half, reference, data["dpi"], depth=round(.15 * data["dpi"]))
                        for half in halves]
            data["ends"][edge] = [item["tight_px"] if item else None for item in readings]


def read(row: dict, side: str) -> dict:
    value = row.get(side + "_backing")
    if not value:
        return {}
    try:
        data = json.loads(value)
        if isinstance(data, dict) and data:
            return data
    except (ValueError, TypeError):
        pass
    return {"issue": "record"}


def issue(row: dict) -> str:
    """Reject incompatible scale or a damaged reading before any millimetre measurement."""
    for side in ("front", "back"):
        if not intact_reading(row, side):
            return "record"
        data = read(row, side)
        if not data:
            continue
        if data.get("issue") == "record":
            return "record"
        if (data.get("issue") == "dpi" or type(data.get("dpi")) is not int
                or str(data["dpi"]) != str(row.get("dpi"))):
            return "dpi"
    if _assessment_present(row) and row.get(COLUMN) not in HOLDS:
        keys = str(row.get(ASSESSMENT) or "").split("|")
        if assessment_key(row, row) not in keys:
            return "record"
    return ""


def unverified(row: dict) -> bool:
    """Withhold numeric scan limits for missing or inconsistent scanner originals."""
    if row.get(COLUMN) in (*HOLDS, "unverified"):
        return True
    if not row.get("front_backing") and not row.get("back_backing"):
        return bool(row.get(ASSESSMENT) or row.get("front_backing_sha256") or row.get("back_backing_sha256"))
    return bool(issue(row) or any(data and (data.get("paired") is not True or data.get("issue"))
                                  for data in (read(row, "front"), read(row, "back"))))


def _supported(data: dict, marker: str) -> set[str]:
    from card_grading import capture

    if data.get("issue") or marker not in AXES or data.get("paired") is not True:
        return set()
    raw, saved, overhang = (data.get(k) for k in ("raw", "saved", "overhang"))
    if (not all(isinstance(d, dict) for d in (raw, saved, overhang)) or data.get("dpi") not in (300, 600)
            or type(data.get("cut")) is not bool
            or any(type(overhang.get(k)) is not int for k in ("leading", "trailing"))):
        return set()
    # Rotate the aligned corner back to the incoming frame, never a guessed feed edge.
    result = set()
    ends = data.get("ends", {})
    shadows = data.get("shadows", [])
    if not isinstance(ends, dict) or not isinstance(shadows, list) or any(edge not in EDGES for edge in shadows):
        return set()
    for corner, pair in condition.CORNERS.items():
        axes = [EDGES[(AXES.index(edge) - AXES.index(marker)) % 4] for edge in pair]
        for edge, neighbour in (axes, axes[::-1]):
            clearance, retained = raw.get(edge), saved.get(edge)
            if edge in ends:
                readings = ends[edge]
                if not isinstance(readings, list) or len(readings) != 2:
                    break
                retained = readings[int(neighbour in ("right", "trailing"))]
            if (edge in shadows or (edge == "leading" and data.get("cut")) or overhang.get(edge)
                    or type(clearance) is not int or type(retained) is not int
                    or clearance * 25.4 < capture.EXTRACT_SURROUND_MM * data["dpi"]
                    or retained < condition.MIN_SURROUND_PIXELS):
                break
        else:
            result.add(corner)
    return result


def pair_supported(row: dict) -> bool:
    """Merged coverage cannot supply a missing corner in the actual pair requested by the model."""
    if not row.get("front_backing") and not row.get("back_backing"):
        return True
    # A rotation only permutes the four corners. All four must be supported on each page.
    return all(len(_supported(read(row, side), "top")) == len(condition.CORNERS) for side in ("front", "back"))


def support(rows: list[dict] | None, images: list[tuple]) -> list[dict[str, set[str]]] | None:
    """Map aligned corners and whole edges to passes that actually support them."""
    if not rows or not any(row.get("front_backing") or row.get("back_backing") for row in rows):
        return None
    result = []
    for row, pair in zip(rows, images, strict=True):
        sides = {}
        for side, image in zip(("front", "back"), pair[:2], strict=True):
            corners = _supported(read(row, side), scans.feed_edge(image)) if image is not None else set()
            sides[side] = corners | {edge for edge in AXES if all(
                name in corners for name, edges in condition.CORNERS.items() if edge in edges)}
        result.append(sides)
    return result


def coverage(rows: list[dict], images: list[tuple], observations: tuple) -> dict:
    """A corner and both adjoining clearances must come from the same face of one pass."""
    if not any(row.get("front_backing") or row.get("back_backing") for row in rows):
        return {}
    covered, review = set(), set()
    paired = False
    for row, pair, seen in zip(rows, images, observations, strict=True):
        for side, image in zip(("front", "back"), pair[:2], strict=True):
            if image is None:
                continue
            data = read(row, side)
            paired |= data.get("paired") is True
            marker = scans.feed_edge(image)
            supported = _supported(data, marker)
            for corner, adjacent in condition.CORNERS.items():
                location = f"{side} {corner}"
                if location not in seen:
                    continue
                if corner in supported:
                    covered.add(location)
                elif (marker and data.get("paired") is True and type(data.get("extra")) is int
                      and data["extra"] > 0 and AXES[(AXES.index(marker) + 2) % 4] in adjacent):
                    # The JPEG can be inspected, but these rows never approve a site.
                    review.add(location)
    return {COLUMN: "|".join(sorted(covered)) or ("none" if paired else "unverified"),
            EXTRA: "|".join(sorted(review - covered))}


def advice(row: dict) -> tuple[str, str] | None:
    sites = row.get(COLUMN)
    if not sites and not row.get("front_backing") and not row.get("back_backing") and not unverified(row):
        return None
    if sites == "pair":
        return "verify", "Check both faces of the original and all linked captures before grading."
    if sites == "alignment":
        return "verify", "The artwork did not align. Check the front and back of each linked scan."
    if sites == "print":
        return "verify", PRINT_ADVICE
    if sites == "scale":
        return "inspect", SCALE_ADVICE
    problem = issue(row)
    if problem == "dpi":
        return "inspect", "The scanner frame and DPI disagree. Check the original transfer before measuring."
    if sites == "missing" or problem:
        return "inspect", "Scanner evidence changed or is missing. Restore the original transfer before measuring."
    if any(read(row, side).get("issue") == "padding" for side in ("front", "back")):
        return "inspect", "The page may contain padding or repeated rows. Check the original before grading."
    if any(read(row, side).get("issue") == "outline" for side in ("front", "back")):
        return "inspect", "The scanner did not establish a single paper outline. Check both original pages."
    if any(read(row, side).get("issue") == "orientation" for side in ("front", "back")):
        return "inspect", "The full page was turned. Check the original scan before measuring feeder margins."
    if sites == "unverified" or unverified(row):
        return "inspect", "No matching original Epson transfer. Check the page and its source before grading."
    if not sites:
        return "measure", "Measure the saved pages to check the backing at each corner."
    supported = set(str(sites).split("|")) & SITES
    if supported != SITES:
        review = set(str(row.get(EXTRA) or "").split("|")) & SITES
        if (supported | review == SITES and str(row.get("corners_seen")) == "4"
                and str(row.get("back_corners_seen")) == "4"):
            return "inspect", (f"All eight corners were measured. Only {len(supported)} have confirmed 0.5 mm backing. "
                               "Check the extra rows of the original Epson JPEG before deciding on another scan. "
                               "Automatic grading stays paused.")
        return "rescan", (f"{len(supported)} of 8 corner sites have 0.5 mm of measured scanner backing and a "
                          "clear crop. Check the original pages. For a suitable loose card, use the opposite edge.")
    if row.get(CONFLICT):
        return "inspect", ("The original scans disagree about possible wear or centering. Compare "
                           + str(row[CONFLICT]).replace("|", ", ") + " before grading.")
    if any(len(_supported(read(row, side), "top")) < 4 for side in ("front", "back")):
        # The grader sends one pair of images. A linked assessment can have
        # complete evidence even though the model cannot see all those sites.
        return "inspect", ("All eight corners have backing across the linked scans. Check the combined measurements. "
                           "AI grading stays paused because this image pair alone lacks complete backing.")
    return None
