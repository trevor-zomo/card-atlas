"""Separate visible wear from evidence of backing in a full FF-680W frame.

All four raw distances are in incoming scanner axes. A saved crop can disqualify
a reading but can never increase the support measured on the incoming page.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from math import ceil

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
POSITIONS = "positions"
POSITIONS_ADVICE = ("The linked scans do not establish one physical card. "
                    "Check the original feeder positions and review the copy links before grading.")
HOLDS = ("missing", "alignment", "print", "pair", "scale", POSITIONS)
ALIGNMENT_ADVICE = "The artwork does not align. Verify both faces and the physical copy before linking."
PRINT_ADVICE = ("Printed details disagree. Check both faces, the card number and the scan order before linking. "
                "Use separate copies if the cards differ.")
SCALE_ADVICE = "Check the scan resolution, both DPI axes and the card size before measuring."
POSITION_ADVICE = ("These scans do not match the recovered position. Check both faces in Scan repair. "
                   "Automatic grading requires the original pair.")
PRINT_CONFLICT = "centering_conflict"
FRAME_ADVICE = ("The measured borders may include a printed header or scanner backing. "
                "Check the paper edges and orientation before grading.")
REVIEW_SIGNALS = {
    PRINT_CONFLICT: FRAME_ADVICE,
    "edge_review": "Check the flagged edges before grading.",
    "corner_tip_review": "Check the flagged corner tips before grading.",
}
MEASURE_MEDIA = "measurement_media_sha256"
MERGED_TIPS = "merged_corner_sites"
UNVERIFIED_TIPS = "corner_sites_unverified"
OPTIONAL_READINGS = ("centering_inferred", "centering_cropped", *REVIEW_SIGNALS, MEASURE_MEDIA, MERGED_TIPS,
                     UNVERIFIED_TIPS, condition.BACK_CENTERING_GRADE)
RECHECK = "measurement_hold"  # Projection only. Never write this over the saved measurements.
PROTECTED_PEER = "protected_peer_recheck"
REPEATED_MARGIN = "repeated_margin_review"  # Projection only, like RECHECK.
UNCLEAR_MARGIN = "backing_clearance_review"
RETURN_REVIEW = "submission_evidence_review"
# A new conflict in a rechecked historical image withdraws that face's
# saved ratios and tip counts from the current view. History remains intact.
OUTLINE_RECHECKS = {
    "front_frame_recheck": {"front"},
    "back_frame_recheck": {"back"},
    "both_frames_recheck": {"front", "back"},
}
# A frame finding still identifies which outline needs inspection when
# the entire measurement has also lost its source binding.
UNBOUND_FRAME_RECHECKS = {
    "front_frame_source_recheck": {"front"},
    "back_frame_source_recheck": {"back"},
    "both_frames_source_recheck": {"front", "back"},
}
FRAME_RECHECKS = OUTLINE_RECHECKS | UNBOUND_FRAME_RECHECKS
MEASUREMENT_RECHECKS = (RECHECK, PROTECTED_PEER, *FRAME_RECHECKS)
PROJECTION_HOLDS = (*MEASUREMENT_RECHECKS, REPEATED_MARGIN, UNCLEAR_MARGIN, RETURN_REVIEW)
RETURN_ADVICE = "Check the physical copy and the original PSA submission in Card history before grading."
CLEARANCE_ADVICE = ("The image shows too little clear backing at an edge. Inspect the original or use a separate "
                    "image showing all four edges.")
REPEATED_ADVICE = "The saved image shows a repeating pattern at the border. Check the original scan before grading."
RECHECK_ADVICE = "The current scans do not confirm the saved measurements. Check the findings and measure again."
_READINGS = (COLUMN, EXTRA, CONFLICT, "measured_sites", "centering_left_right", "centering_top_bottom",
             "centering_worst", "feed_edge_ceilings", *condition.CONDITION_COLUMNS)


def linked_tips(absent, observed) -> dict:
    """Split the first pair's gaps by actual corner observations. Border readings never supply a tip."""
    seen = {name.removesuffix(" corner") for name in observed if name.endswith(" corner")}
    return {key: "|".join(sorted(sites)) for key, sites in (
        (MERGED_TIPS, absent & seen), (UNVERIFIED_TIPS, absent - seen)) if sites}


def review_advice(row: dict) -> str:
    """Keep physical observations visible while a disputed result has no numeric projection."""
    if row.get(RETURN_REVIEW):
        return RETURN_ADVICE
    if row.get(RECHECK) == PROTECTED_PEER:
        return ("A linked image is protected. Measure the saved loose-card images again "
                "to confirm which observations belong to them.")
    if row.get(RECHECK) in UNBOUND_FRAME_RECHECKS:
        return (FRAME_ADVICE + " The saved result could not be verified against the images. "
                "Check both original faces and measure again.")
    if row.get(RECHECK) in FRAME_RECHECKS:
        return FRAME_ADVICE + " Measure again to review any change."
    if row.get(RECHECK):
        return RECHECK_ADVICE
    if row.get(UNCLEAR_MARGIN):
        return CLEARANCE_ADVICE
    if row.get(REPEATED_MARGIN):
        return REPEATED_ADVICE
    return next((why for field, why in REVIEW_SIGNALS.items() if row.get(field)), "")


@lru_cache(maxsize=8192)
def _checksum(parts: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _fields(row: dict, names) -> tuple[str, ...]:
    return tuple(str(row.get(name) or "") for name in names)


def page_checksum(row: dict, side: str) -> str:
    """Bind the measured clearance to the incoming page. It follows the page through a side swap."""
    names = ("load_id", "source_digest", side + "_original", side + "_input_sha256", side + "_backing")
    if row.get("recovery_position"):
        # A deliberate exchange can reassign an original within a stopped load.
        # Never accept just the old source columns next to a different crop.
        names += ("card_id", "recovery_position", side + "_crop_sha256")
    return _checksum(_fields(row, names))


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


def receipt_parts(receipt: object) -> tuple[str, ...]:
    """Reject malformed, repeated or reordered contributors before making a set."""
    if not isinstance(receipt, str) or not receipt:
        return ()
    parts = receipt.split("|")
    if parts != sorted(set(parts)) or not all(re.fullmatch(r"[0-9a-f]{64}", part) for part in parts):
        return ()
    return tuple(parts)


def _assessment_present(row: dict) -> bool:
    return bool(row.get(ASSESSMENT) or (row.get("source_digest") or row.get("folder_originals")) and
                (row.get("front_backing") or row.get("back_backing")) and any(row.get(k) for k in _READINGS))


def window(size: tuple[int, int]) -> int | None:
    """Recognise a scanner window in either feed direction for consistency checks only. Never set DPI from it."""
    width, height = size
    for expected in (300, 600):
        if width == (round(110 * expected / 25.4) & ~7) and 0 < height <= round(100 * expected / 25.4):
            return expected
    return None


def _printed_paper(image: Image.Image) -> bool:
    """A flat white rim is print only if it continues into the sampled stock on every side."""
    from card_grading import boundary, centering, rgb

    pixels = rgb.pixels(image)
    face = centering.BorderAnalysis(pixels)
    stock, plain = face.sample
    if not plain or stock.min() < 225:
        return False
    # On a two-colour frame, the sampled white can be outside the actual ink.
    # The wear fit can otherwise count the transition into that ink as a corner.
    if (frame := face.measure("")) and frame.framed:
        return False
    depth = round(min(image.size) * (centering.EDGE_SKIP_FRACTION + centering.BORDER_SAMPLE_FRACTION / 2))
    for strip in boundary._strips(pixels, depth):
        paper = rgb.maximum(np.abs(strip - stock)) <= centering.COLOR_TOLERANCE
        warmth = strip[..., 0] - strip[..., 2]
        paper &= np.abs(warmth - (stock[0] - stock[2])) < condition.MIN_WARMTH_CONTRAST
        if np.any(paper.mean(axis=0) < 1 - centering.MAX_BORDER_NOISE):
            return False
    return True


def flat_rim(image: Image.Image, *, stop: int | None = None, card_sized: bool = False,
             dpi: float | None = None) -> bool:
    """Find flat or repeated fill, without mistaking a plain printed border for a matte.

    Sample separate sections of each edge so a JPEG seam cannot texture a whole side.
    This is only a veto. Texture alone cannot establish sensor backing.
    """
    from card_grading import boundary, capture

    w, h = image.width, stop or image.height
    if min(w, h) < boundary.MIN_SIDE:
        return False
    rim = ceil(condition.MIN_SURROUND_PIXELS)
    # Search through the full depth used by the wear fit, including small cards.
    depth = (max(round(min(w, h) * boundary.MAX_INSET), round(condition.EDGE_DEPTH_MM * (dpi or 0) / 25.4))
             if card_sized else rim)
    printed = None
    for strip in (image.crop((0, 0, w, depth)),
                  image.crop((0, h - depth, w, h)).transpose(Image.Transpose.FLIP_TOP_BOTTOM),
                  image.crop((0, 0, depth, h)).transpose(Image.Transpose.TRANSPOSE),
                  image.crop((w - depth, 0, w, h)).transpose(Image.Transpose.ROTATE_90)):
        flat = 0
        for i in (1, 5, 9, 13):
            start, end = strip.width * i // 16, strip.width * (i + 2) // 16
            if card_driver.textured_rows(strip.crop((start, 0, end, rim))):
                continue
            if card_sized:
                # A flat colour extending well into the card may be the print itself.
                band = strip.crop((start, 0, end, depth)).convert("RGB")
                # A bright paper border can be narrower than the search
                # band. The inner artwork is not an exterior surround.
                # Keep the veto if the white strip covers scanner backing.
                if min(lo for lo, _ in band.crop((0, 0, band.width, rim)).getextrema()) >= 225:
                    samples = np.asarray(band, dtype=np.int16)
                    low = samples.min(axis=2)
                    neutral = ((np.ptp(samples, axis=2) <= 28) & (low >= capture.FEEDER_BACKING_MIN)
                               & (low <= 222) & (samples[:, :, 0] - samples[:, :, 2] <= 8))
                    if printed is None:
                        printed = _printed_paper(image)
                    if printed and not np.any(neutral.mean(axis=1) >= .5):
                        continue
                if max(hi - lo for lo, hi in band.getextrema()) < capture.BACKING_MIN_CONTRAST:
                    # The wear fit can distinguish warm stock from cool backing
                    # even when none of the individual channels changes as much.
                    rgb = np.asarray(band, dtype=np.int16)
                    if np.ptp(rgb[..., 0] - rgb[..., 2]) < condition.MIN_WARMTH_CONTRAST:
                        continue
            flat += 1
        if flat >= 3:
            return True
    return False


def _filled_outer_pair(light: np.ndarray, changes: np.ndarray) -> bool:
    """Test for a two-row extension on three sides, allowing some JPEG bleed."""
    from card_grading import capture

    # Compare the outer two rows with their immediate neighbours in brightness units.
    light, changes = light / 3, changes / 3
    means = light.mean(axis=2)
    texture = np.sqrt((changes**2).mean(axis=2))
    outside, inside = texture[:, :2], texture[:, 2:]
    flat = outside.sum(axis=1) < .75 * inside.sum(axis=1)
    level = means[:, :2].mean(axis=1)
    contrast = np.sqrt(((light[:, 2:] - level[:, None, None])**2).mean(axis=2))
    backing = contrast.max(axis=1) < capture.BACKING_MIN_CONTRAST
    # Subpixel noise on a nearly uniform backing can vanish into JPEG blocks.
    textured = np.median(inside.mean(axis=1)) > .5 and inside.mean() >= 1
    if textured and np.count_nonzero(flat & backing) >= 3:
        return True

    # A copied row repeats its texture two rows out. Smooth backing may also correlate
    # there, but should continue to do so one row in. A print boundary changes brightness.
    energy = outside * inside
    dot = (changes[:, :2] * changes[:, 2:]).mean(axis=2)
    outer, inner = (dot / np.where(energy > 0, energy, 1)).T
    similar = abs(means[:, 0] - means[:, 2]) < 3
    copied = (outer > .6) & (outer > inner + .1) & similar
    exact = (inside[:, 0] > 0) & (light[:, :2] == light[:, 2:3]).all(axis=(1, 2))
    strength = np.median(outside.mean(axis=1))
    # Smooth shading can mimic the same weak correlation. Only use it on mixed
    # edges if their difference exceeds variation along three of the strips.
    spread = np.ptp(level)
    varied = spread > 12 and np.count_nonzero(spread > 6 * light.std(axis=2).max(axis=1)) >= 3
    if (strength >= 3 or varied) and np.count_nonzero(copied | exact) >= 3:
        return True

    # Only consider weaker JPEG signatures on low-texture strips. A repeated edge
    # concentrates texture in the outer rows and shifts the first step to row three.
    if strength >= 3:
        return False
    first, middle, last = abs(np.diff(means, axis=1)).T
    step = (last < 6) & (np.maximum(first, middle) < .75 * last)
    if (varied and np.count_nonzero(step) >= 3 and np.any(similar & (outer > .5) & (outer > inner))
            and np.median(outside.mean(axis=1) - 1.1 * inside.mean(axis=1)) > 0):
        return True
    # A common flat strip around dissimilar edges leaves an abrupt step after row two.
    seam = (middle > 6) & (middle > first + last)
    return bool(textured and np.ptp(level) < 3 and np.ptp(means[:, 2:].mean(axis=1)) > 12
                and np.count_nonzero(seam) >= 3 and np.count_nonzero(seam & backing) >= 2)


def _copied_outer_pair(pixels: np.ndarray, *, check_fill: bool = False) -> bool:
    """Look for the two outer pixels repeated around a neutral surround.

    A JPEG block can obscure the seam on one edge. Keep every position
    along a central strip, with opposite edges in the same coordinates.
    """
    h, w = pixels.shape[:2]
    span = min(2048, round(.84 * min(h, w)))
    x, y = (w - span) // 2, (h - span) // 2
    across, down = pixels[y:y + span], pixels[:, x:x + span].swapaxes(0, 1)
    light = np.array([strip.sum(axis=2).T for view in (across, down)
                      for strip in (view[:, :4], view[:, -4:][:, ::-1])], dtype=float)
    # Compare adjacent samples for a reflection. Across opposite sides
    # compare changes over the full four-pixel seam to reduce JPEG noise.
    for step, threshold in ((1, .75), (4, .50)):
        changes = light[:, :, step:] - light[:, :, :-step]
        if step == 4 and check_fill and _filled_outer_pair(light, changes):
            return True
        outer, inner = changes[:, :2], changes[:, 2:][:, ::-1]
        if step == 4:
            inner = inner[[1, 0, 3, 2]]
        a, b = outer.sum(axis=1), inner.sum(axis=1)
        energy = np.sqrt((a * a).sum(axis=1) * (b * b).sum(axis=1))
        score = (a * b).sum(axis=1) / np.maximum(energy, 1)
        direction = ((outer[:, 0] - outer[:, 1]) * (inner[:, 0] - inner[:, 1])).sum(axis=1)
        # Compression may spoil the direction and pooled texture on different
        # sides. Require each check on at least three. Smooth gradients reverse
        # direction, and a wrap has to leave aligned texture on all four sides.
        score.sort()
        if np.count_nonzero(direction > 0) < 3 or score[1:].mean() <= threshold:
            continue
        if (step == 1 and score[1] > .50) or (step == 4 and score[0] > .25):
            return True
    return False


def _copied_rim(pixels: np.ndarray, depth: int) -> bool:
    """Detect a common mirror or wrap seam on three sides after JPEG compression.

    Compare changes along the backing instead of the overall brightness. A
    single dark line, patch of print or scanner shadow cannot establish a copy.
    """
    from card_grading import boundary

    strips = boundary._strips(pixels, 2 * depth)
    light = np.array([s.sum(axis=2).T for s in strips], dtype=float)
    # A thin strip of flat fill can acquire faint noise from the adjacent
    # JPEG block. Compare its variation with that of the rest of the margin.
    spread = light[:, :depth].std(axis=2)
    outer, backing = spread[:, 0], np.median(spread[:, 1:], axis=1)
    if np.count_nonzero(1.5 * outer < backing) >= 3:
        return True
    # JPEG blocks meet the four edges at different offsets. Apply the same
    # contrast test across sides only when every edge loses texture. Normalize
    # each side separately so a high-contrast patch cannot outweigh the others.
    if np.all(outer < backing) and 1.5 * np.mean(outer / backing) < 1:
        return True
    texture = np.diff(light, axis=2)
    for width in range(1, depth + 1):
        first = texture[:, :width]
        inner = texture[:, width:2 * width][:, ::-1]
        # Neighbouring JPEG rows naturally correlate more than opposite edges.
        for threshold, other in ((.75, inner), (.50, np.roll(inner, 2, axis=0))):
            energy = np.sqrt((first**2).sum(axis=(1, 2)) * (other**2).sum(axis=(1, 2)))
            if np.count_nonzero((first * other).sum(axis=(1, 2)) > threshold * energy) >= 3:
                return True
            # JPEG can redistribute texture between neighbouring rows while
            # preserving their combined brightness. Check the same along-edge
            # changes after pooling, but require the cross-strip gradients
            # to agree in the copied order too. A smooth ramp reverses sign.
            if width > 1:
                a, b = first.sum(axis=1), other.sum(axis=1)
                norm = np.sqrt((a**2).sum(axis=1) * (b**2).sum(axis=1))
                follows = (a * b).sum(axis=1) > threshold * norm
                direction = (np.diff(first, axis=1) * np.diff(other, axis=1)).sum(axis=(1, 2))
                if np.count_nonzero(follows & (direction > 0)) >= 3:
                    return True
    return depth >= 2 and _copied_outer_pair(pixels)


def _neutral_surround(image: Image.Image) -> tuple[np.ndarray, np.ndarray] | None:
    """Three neutral strips allow a check of the remaining edge, never proof of backing."""
    from card_grading import boundary, capture, rgb

    if min(image.size) < boundary.MIN_SIDE:
        return None
    pixels = rgb.pixels(image)
    strips = boundary._strips(pixels, ceil(condition.MIN_SURROUND_PIXELS))
    bands = np.array([np.median(strip.reshape(-1, 3), axis=0) for strip in strips])
    colour = np.median(bands, axis=0)
    # Use the same neutral transition as boundary._scanner_edge. A white,
    # black or coloured printed border alone cannot establish feeder backing.
    neutral = ((np.ptp(bands, axis=1) <= 28) & (bands[:, 0] - bands[:, 2] <= 8)
               & (bands.min(axis=1) >= capture.FEEDER_BACKING_MIN) & (bands.min(axis=1) <= 222))
    if np.count_nonzero(neutral & (abs(bands - colour).max(axis=1) < capture.BACKING_MIN_CONTRAST)) < 3:
        return None
    return pixels, colour


def _thin_surround(image: Image.Image, dpi: float) -> bool:
    """A conversion can discard the feed marker while retaining too little real backing."""
    from card_grading import boundary, calibration, capture

    if not (surround := _neutral_surround(image)):
        return False
    pixels, colour = surround
    gaps = calibration._margins(calibration._edges(pixels, colour, dpi), "tight_px")
    required = ceil(capture.EXTRACT_SURROUND_MM * dpi / 25.4)
    if any(px is None or px < required for px in gaps.values()) or _copied_rim(pixels, required):
        return True
    # Warm stock can differ from a cool platen by less than the calibration
    # threshold in each channel. The contrast edge then lands on the artwork.
    # Check only sustained changes well before that edge, away from JPEG bleed.
    step = max(2, round(capture.TIP_DEPTH_MM * dpi / 25.4))
    strips = boundary._strips(pixels, required + step - 1)
    for name, strip in zip(("left", "leading", "right", "trailing"), strips, strict=True):
        if gaps[name] < required + step:
            continue
        warmth = np.median(strip[..., 0] - strip[..., 2], axis=0) - (colour[0] - colour[2])
        warm = warmth >= condition.MIN_WARMTH_CONTRAST
        if np.lib.stride_tricks.sliding_window_view(warm, step).all(axis=1).any():
            return True
    return False


def export_hold(image: Image.Image, dpi: float | None, *, copies_only: bool = False,
                working: bool = False) -> dict | None:
    """A cropped, resized or reimported feeder page cannot gain backing from the edit."""
    from card_grading import capture

    if not dpi:
        return {"issue": "dpi"} if scans.feed_edge(image) else None
    # Deskew can itself add a marker to a working crop. It neither proves a scan nor exempts the pixels.
    if working or (copies_only and not scans.feed_edge(image)):
        if surround := _neutral_surround(image):
            pixels, colour = surround
            if _copied_outer_pair(pixels, check_fill=True):
                return {"dpi": round(dpi)}
            if working:
                # Check the saved crop only for a contradiction. It cannot establish the raw 0.5 mm margin.
                from card_grading import calibration

                gaps = calibration._margins(calibration._edges(pixels, colour, dpi), "tight_px")
                if any(px is not None and px < condition.MIN_SURROUND_PIXELS for px in gaps.values()):
                    return {"issue": "clearance", "dpi": round(dpi)}
        return None
    short, long = sorted(image.size)
    tolerance = capture.CARD_SIZE_TOLERANCE
    # Approximate dimensions can only withhold a reading. They cannot set DPI,
    # establish a feed direction or grant even one corner on a private transfer.
    if scans.feed_edge(image) or (abs(long * 25.4 / (110 * dpi) - 1) <= tolerance
                                  and short * 25.4 <= 100 * dpi * (1 + tolerance)):
        return {"dpi": round(dpi)}
    if flat_rim(image, card_sized=capture._is_one_card(*image.size, dpi), dpi=dpi):
        return {"issue": "padding", "dpi": round(dpi)}
    if _thin_surround(image, dpi):
        return {"dpi": round(dpi)}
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
    if flat_rim(analysis.image, stop=stop):
        return data | {"issue": "padding"}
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


def moved_pair(row: dict) -> bool:
    if not row.get("recovery_position"):
        return False
    from card_grading import recovery_reservations
    return recovery_reservations.moved_pair(row)


def _mixed_photo(row: dict) -> bool:
    """One retained pilot page has its own DPI. A phone retake has no shared physical scale."""
    return bool(row.get("recovery_position") and row.get("capture_source") == "photo"
                and not row.get("dpi") and not row.get("card_size")
                and bool(row.get("front_backing")) != bool(row.get("back_backing")))


def issue(row: dict, *, identity_only: bool = False) -> str:
    """Reject incompatible scale or a damaged reading before any millimetre measurement."""
    for side in ("front", "back"):
        if not intact_reading(row, side):
            return "record"
        data = read(row, side)
        if not data:
            continue
        if data.get("issue") == "record":
            return "record"
        if data.get("issue") == "dpi" or type(data.get("dpi")) is not int:
            return "dpi"
        if str(data["dpi"]) != str(row.get("dpi")) and not (
                _mixed_photo(row) and data.get("paired") is True and data["dpi"] == 600):
            return "dpi"
    # A legacy estimate can lack its own receipt even when both source
    # pages and their margins are intact. This exception is for reading
    # printed text only. Never disregard a contradictory existing seal.
    if identity_only and not row.get(ASSESSMENT):
        return ""
    if _assessment_present(row) and row.get(COLUMN) not in HOLDS:
        keys = receipt_parts(row.get(ASSESSMENT))
        if assessment_key(row, row) not in keys:
            return "record"
    return ""


def unverified(row: dict) -> bool:
    """Withhold numeric scan limits for missing or inconsistent scanner originals."""
    if row.get(COLUMN) in (*HOLDS, "unverified") or _mixed_photo(row) or moved_pair(row):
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


def held_edge_note(row: dict, side: str, marker: str, view: dict) -> str:
    """Explain a one-sided feed warning on an intact, checked duplex.

    The caller checks the source files, current crop and scale. Keep the
    pair's exclusion and all eight measurement decisions unchanged.
    """
    from card_grading import capture, protection

    if (side not in ("front", "back") or marker not in AXES or view.get("cut_edge") != marker
            or view.get("cut_edge_candidates") != [marker] or not capture.is_cut_off(row)
            or row.get("capture_source") != "scanner" or row.get("status") != capture.STATUS_OK
            or row.get("sides") not in capture.SIDES_KNOWN or row.get("card_size") != scans.STANDARD
            or not row.get("source_digest") or not row.get("manifest_sha256") or protection.held(row)
            or capture.pair_flagged(row) or unverified(row)):
        return ""
    other = "back" if side == "front" else "front"
    page, partner = read(row, side), read(row, other)
    tips = [view.get("corners", {}).get(code, {}) for code in ("tl", "tr", "bl", "br") if marker[0] in code]
    if any(tip.get("reason") != "leading_edge" or tip.get("point") is not None for tip in tips):
        return ""
    if (partner.get("paired") is not True or partner.get("cut") is not True
            or page.get("cut") is not False or len(_supported(page, marker)) != 4):
        return ""
    # Half-edge checks can support tips individually. Report a single number
    # only when the whole leading edge also retained its backing.
    kept = page["saved"].get("leading")
    if type(kept) is not int or kept < condition.MIN_SURROUND_PIXELS or "leading" in page.get("ends", {}):
        return ""
    raw = page["raw"]["leading"]
    if max(raw, kept) > round(100 * page["dpi"] / 25.4):
        return ""
    return (f"The {other} triggered the feed-edge warning. The {marker} edge of this {side} has "
            f"{raw} px ({raw * 25.4 / page['dpi']:.2f} mm) of backing in the original and {kept} px in the crop. "
            f"Inspect both {marker} corners. They remain unmeasured in this pass.")


def pair_supported(row: dict) -> bool:
    """Merged coverage cannot supply a missing corner in the actual pair requested by the model."""
    if not row.get("front_backing") and not row.get("back_backing"):
        return True
    if moved_pair(row):
        return False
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
    if len(rows) > 1 and any(moved_pair(row) for row in rows):
        return {COLUMN: "pair"}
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
    if sites == POSITIONS:
        return "verify", POSITIONS_ADVICE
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
    if _mixed_photo(row):
        return "inspect", "This card has one photo and one scan. Automatic grading needs two calibrated scans."
    if moved_pair(row):
        return "verify", POSITION_ADVICE
    if row.get(RECHECK) == PROTECTED_PEER or row.get(RECHECK) in FRAME_RECHECKS:
        # Missing sites in this projection call for reviewing the saved
        # outline first. Do not direct the owner to feed the card again.
        return "inspect", review_advice(row)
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
                          "clear crop. Check the original pages for missing corners. "
                          "Keep the card aside if you are unsure.")
    if row.get(CONFLICT):
        return "inspect", ("The original scans disagree about possible wear or centering. Compare "
                           + str(row[CONFLICT]).replace("|", ", ") + " before grading.")
    if any(len(_supported(read(row, side), "top")) < 4 for side in ("front", "back")):
        # The grader sends one pair of images. A linked assessment can have
        # complete evidence even though the model cannot see all those sites.
        return "inspect", ("All eight corners have backing across the linked scans. Check the combined measurements. "
                           "AI grading stays paused because this image pair alone lacks complete backing.")
    return None
