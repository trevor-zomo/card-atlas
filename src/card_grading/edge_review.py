"""Review interrupted edges and obscured tips on aligned scanner RGB. Never establish a grade or clearance."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading import boundary, rgb, scans

EDGES = ("top", "right", "bottom", "left")
_FRAME_TOLERANCE = .08
_STOCK_TOLERANCE = .045


def _runs(mask: np.ndarray):
    changes = np.diff(np.r_[False, mask, False].astype(np.int8))
    return zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1), strict=True)


def _neutral(sample):
    return ((rgb.minimum(sample) >= 65) & (rgb.maximum(sample) <= 230)
            & (np.ptp(sample, axis=-1) <= 28) & (sample[..., 0] - sample[..., 2] <= 8))


def _crossing_mask(strip, fitted, guard, out, px):
    """A uniform opaque stripe extending from well outside the cut into the card."""
    from card_grading import capture, centering, condition

    start = np.floor(fitted - capture.EXTRACT_SURROUND_MM * px).astype(int)
    ref = strip[np.arange(len(strip)), start.clip(0, strip.shape[1] - 1)]
    rows = out & (start >= guard) & (rgb.maximum(ref) < centering.DARK_BORDER_MAX)
    if not rows.any():
        return None
    sample = strip[rows]
    flat = rgb.maximum(np.abs(sample - ref[rows, None])) <= condition.DARK_BORDER_SPREAD
    dark = (rgb.maximum(sample) < centering.DARK_BORDER_MAX) & (np.ptp(sample, axis=2) <= condition.DARK_BORDER_SPREAD)
    before = np.arange(strip.shape[1]) < start[rows, None]
    extent = np.zeros(len(strip), dtype=int)
    extent[rows] = np.logical_and.accumulate(before | (dark & flat), axis=1).sum(axis=1)
    return extent


def _inspect_side(edge: boundary.Edge, strip: np.ndarray, length: int, dpi: float, *, bridge_shadow=True) -> dict:
    # The independently fitted strips run outside to inside on all four edges.
    px = dpi / 25.4
    guard = min(round(.17 * px), int(min(edge.start, edge.end)))
    if guard < 2:
        return {"unseen": "narrow_backing"}
    mat = np.median(strip[:, :guard], axis=(0, 1))
    if not _neutral(mat):
        return {"unseen": "unknown_backing"}

    n = len(strip)
    along = np.linspace(.08, .92, n, endpoint=False)
    spacing = .84 * length / n / px
    fitted = edge.at(along)
    columns = np.arange(strip.shape[1])
    # The edge detector can land one or two samples before the boundary.
    # Correct only inward, never count the exterior shadow as lost paper.
    delta = strip - mat
    distance = rgb.maximum(np.abs(delta))
    close = (distance <= 17) & (np.ptp(delta, axis=-1) <= 12)
    out = close[:, :guard].all(axis=1)
    if out.mean() < .80:
        return {"unseen": "irregular_backing"}
    end = np.logical_and.accumulate(close, axis=1).sum(axis=1)
    fitted += np.clip(np.median(end - fitted), 0, .12 * px)
    inside = columns - fitted[:, None]
    stock = (inside >= .15 * px) & (inside <= .75 * px) & (distance >= 30)
    shoulder = out & (stock.sum(axis=1) >= .25 * px)
    if shoulder.mean() < .60:
        return {"unseen": "weak_stock"}

    # Require a continuous run from the exterior with both a broad base and
    # a deeper core, flanked by intact transitions. Permit a tapered silhouette.
    brightness = rgb.maximum(strip)
    masked = np.logical_and.accumulate(brightness < 45, axis=1).sum(axis=1)
    # A dark exterior trough can interrupt the path from backing into a gap.
    # Allow it only outside the fitted line. Require backing to resume inside.
    shadow = (inside < -.5) & (brightness < mat.min() - 50) & (np.ptp(strip, axis=-1) <= 28)
    hidden = np.logical_and.accumulate(close | shadow, axis=1).sum(axis=1)
    hidden = np.where(hidden > end, hidden, 0)
    findings = []

    def check(extent, kind, *, backing=False, local=None, intact=shoulder):
        depth = (extent - fitted) / px
        for a, b in _runs(depth >= .35):
            core = depth[a:b] >= .75
            if (b - a - 1) * spacing < 1.5:
                continue
            if not any((stop - start) * spacing >= .8 for start, stop in _runs(core)):
                continue
            near = round(3 / spacing)
            if min(intact[max(0, a - near):a].sum(), intact[b:b + near].sum()) * spacing < 1:
                continue
            if local is not None:
                # Match every column through the interior band, including the
                # exterior. A different ink or shadow cannot bridge the gap.
                stop = int(fitted[a:b][core].min() + .56 * px) + 1
                profile = np.median(local[a:b][core, :stop], axis=0)
                if np.abs(profile).max() > 4.5 or np.ptp(profile, axis=1).max() > 4.5:
                    continue
            elif backing:
                # Neutral shadows on cream stock can resemble a grey platen.
                # Check the interior of the gap against the exterior hue.
                band = (inside[a:b] >= .18 * px) & (inside[a:b] <= .56 * px)
                colour = np.median(delta[a:b][band & core[:, None]], axis=0)
                if np.ptp(colour) > 4.5 or np.abs(colour).max() > 11:
                    continue
            findings.append({"kind": kind, "at_pct": round(50 * float(along[a] + along[b - 1])),
                             "span_mm": round(float((b - a - 1) * spacing), 2)})

    check(end, "backing_intrusion", backing=True)
    if bridge_shadow:
        check(hidden, "obscured", backing=True)
    check(masked, "obscured")
    # A gap may match its own exterior instead of the side median. Require
    # every pixel in that path to be neutral, starting at the outermost row.
    at = np.minimum((fitted + .56 * px).astype(int), strip.shape[1] - 1)
    if not findings and _neutral(strip[np.arange(n), at]).any():
        local = strip - np.median(strip[:, :guard], axis=1, keepdims=True)
        same = _neutral(strip) & (rgb.maximum(np.abs(local)) <= 17) & (np.ptp(local, axis=2) <= 12)
        nearby = np.logical_and.accumulate(same, axis=1).sum(axis=1)
        check(nearby, "backing_intrusion", local=local)
    if not findings and (stripe := _crossing_mask(strip, fitted, guard, out, px)) is not None:
        from card_grading import centering

        # A dark printed border can continue straight into its own shadow.
        # Demand lighter stock on both shoulders and across the side.
        light = stock & (brightness >= centering.DARK_BORDER_MAX)
        intact = out & (light.sum(axis=1) >= .25 * px)
        if intact.mean() >= .60:
            check(stripe, "obscured", intact=intact)
    return {"samples": n, "shoulders": int(shoulder.sum()), "findings": findings}


def _stock_dimensions(pixels, fits):
    # A padded miniature can pass a bounding-box check. An absent edge adds
    # no estimate of its missing clearance.
    h, w = pixels.shape[:2]
    for name, (line, _) in fits.items():
        if name in ("left", "right"):
            w -= line.at(.5)
        else:
            h -= line.at(.5)
    return sorted((h, w))


def _screening_scale(pixels, fits, dpi):
    """Upper estimate of samples per inch for a warning, never a calibration."""
    if not fits or dpi < 200:
        return 0
    short, long = _stock_dimensions(pixels, fits)
    x, y = short / scans.CARD_SHORT_INCHES, long / scans.CARD_LONG_INCHES
    # Check both axes against the same outer tolerance, and against one
    # another. A missing edge leaves an upper bound on that dimension.
    if (max(abs(x / dpi - 1), abs(y / dpi - 1)) > _FRAME_TOLERANCE
            or max(x, y) / min(x, y) - 1 > _STOCK_TOLERANCE):
        return 0
    return max(x, y)


def _grid(pixels: np.ndarray, dpi: float, excluded: tuple[str, ...], *, brown=False,
          source_checked=False) -> tuple[dict, str]:
    """Locate independent backed edges in the existing aligned grid. Never refit a measured corner."""
    if (not dpi or dpi != scans.valid_dpi(dpi) or pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype != np.uint8
            or scans.card_size(*sorted(pixels.shape[:2]), dpi, tolerance=_FRAME_TOLERANCE) != scans.STANDARD):
        return {}, "scale_or_format"
    extra = round(1.1 * dpi / 25.4)
    if brown:
        # A gradual transition into unbleached stock can lack a sharp
        # crossing. Require substantial backing and sustained brown paper
        # on all four sides before using this fit for an edge warning.
        short = min(pixels.shape[:2])
        depth = round(short * boundary.MAX_INSET) + 2
        strips = boundary._strips(pixels, depth + extra)
        fits = {name: (edge, strip)
                for name, strip in zip(("left", "top", "right", "bottom"), strips, strict=True)
                if (edge := boundary._brown_stock_edge(strip[:, :depth], short)) and edge.at(.5) > .008 * short}
        if excluded or len(fits) != 4:
            return {}, "no_fit"
    else:
        fits = {k: v for k, v in boundary._backed_edges(pixels, extra=extra).items() if k not in excluded}
    if len(fits) < 3:
        return {}, "no_fit"
    size = scans.card_size(*_stock_dimensions(pixels, fits), dpi, tolerance=_STOCK_TOLERANCE)
    if size != scans.STANDARD:
        # The stock-size test still fails. Only a source-checked review
        # can use these lines to flag an interruption in the original RGB.
        if source_checked and _screening_scale(pixels, fits, dpi):
            return fits, "stock_size"
        return {}, "stock_size"
    return fits, ""


def _warning_only(result: dict) -> dict:
    """Keep the contradiction and its location, never a distance or a successful measurement."""
    if "unseen" in result:
        return result
    warnings = [{k: f[k] for k in ("kind", "at_pct") if k in f} for f in result["findings"]]
    return {"unseen": "stock_size", "findings": warnings} if warnings else {"unseen": "stock_size"}


def _readings(pixels, dpi, excluded, sites, *, outline=None, obscured=(), source_checked=False):
    """Share one independent fit across all supported sites on this face."""
    from card_grading import condition, corner_review

    # A bare grid has no independent density or source record. Only Review
    # can check a different scale against the imported pages and metadata.
    if not source_checked and dpi not in (300, 600):
        fits, reason = {}, "scale_or_format"
    else:
        fits, reason = _grid(pixels, dpi, excluded, source_checked=source_checked)
    middle, middle_reason = fits, reason
    if reason == "no_fit" and not excluded and any(s in sites for s in EDGES):
        middle, middle_reason = _grid(pixels, dpi, excluded, brown=True, source_checked=source_checked)
    scale = _screening_scale(pixels, middle, dpi) if source_checked else 0
    edges, tips, flanks = {}, {}, {}
    for name in EDGES:
        if name in excluded:
            edges[name] = {"unseen": "excluded"}
        elif name not in sites:
            edges[name] = {"unseen": "unsupported"}
        elif name not in middle:
            edges[name] = {"unseen": reason or "no_fit"}
        else:
            length = pixels.shape[0 if name in ("left", "right") else 1]
            # A brown transition can lie just inside the cut. Never use it
            # to bridge a dark line, assess a tip or measure a flank.
            reading = _inspect_side(*middle[name], length, dpi, bridge_shadow=name in fits)
            # A resampled page can still pass the stock test. If both
            # dimensions fall below the one-percent density allowance,
            # check the same line at the larger estimate. Keep only alarms.
            if 0 < scale < .99 * dpi and reading.get("findings") == []:
                check = _inspect_side(*middle[name], length, scale, bridge_shadow=name in fits)
                if check.get("findings"):
                    edges[name] = _warning_only(check)
                    continue
            edges[name] = _warning_only(reading) if middle_reason == "stock_size" else reading

    warning_only = bool(fits) and reason == "stock_size"
    if warning_only:
        reason = ""
    if not reason:
        if outline is None:
            reason = "no_outline"
        elif any(len(edge[k]) != pixels.shape[0 if side in ("left", "right") else 1]
                 for side, edge in outline.edges.items() for k in ("position", "visible")):
            reason = "wrong_grid"
    for name, sides in condition.CORNERS.items():
        if set(sides).intersection(excluded):
            why = "excluded"
        elif name not in sites:
            why = "unsupported"
        elif reason:
            why = reason
        elif name not in outline.wear or outline.points[name] is None:
            why = "no_tip"
        elif not all(s in fits for s in sides):
            why = "no_fit"
        elif name in obscured:
            why = "obscured"
        elif issue := corner_review.review_tip(pixels, outline, name, dpi):
            tips[name] = issue
            why = "obscured"
        else:
            why = ""
        flanks[name] = {
            s: {"unseen": why} if why else corner_review.flank(pixels, outline, name, s, fits[s][0], dpi / 25.4)
            for s in sides
        }
        if warning_only and not why:
            flanks[name] = {side: _warning_only(result) for side, result in flanks[name].items()}
    return edges, tips, flanks


def inspect(pixels: np.ndarray, dpi: float, excluded: tuple[str, ...] = ()) -> dict:
    """Raw strip diagnostic. Only Review may promote a finding to a catalogue warning."""
    return _readings(pixels, dpi, excluded, EDGES)[0]


def near_corners(pixels: np.ndarray, dpi: float, outline, excluded=(), obscured=()) -> dict:
    """Raw diagnostic for recesses near existing, visible tips. Never infer a missing corner."""
    from card_grading import condition

    return _readings(pixels, dpi, excluded, condition.CORNERS, outline=outline, obscured=obscured)[2]


def loose_scan_pair(row: dict) -> bool:
    """The same calibrated paper crops can arrive as internal, direct or folder imports."""
    return bool(row.get("card_size") == scans.STANDARD and scans.valid_dpi(row.get("dpi"))
                and (row.get("capture_source") or "") in ("", "scanner", "folder") and not row.get("source_digest")
                and all(row.get(side + "_file") and row.get(side + "_input_sha256")
                        and not row.get(side + "_backing") for side in ("front", "back")))


def newly_checked_pair(row: dict) -> bool:
    """Earlier measurements checked only direct uploads at exactly 300 or 600 dpi."""
    return loose_scan_pair(row) and bool(row.get("scan_pairing") != "direct" or row.get("capture_source")
                                         or scans.valid_dpi(row.get("dpi")) not in (300, 600))


def _sites(row: dict, image: Image.Image, dpi: float, side: str) -> set[str]:
    """Select locations for warning checks only. Never add backing or measured sites."""
    from card_grading import capture, condition, protection, scan_backing

    if (row.get("card_size") != scans.STANDARD or capture.pair_flagged(row) or protection.held(row)
            or row.get(scan_backing.COLUMN) in (*scan_backing.HOLDS, "unverified") or scan_backing.issue(row)
            or image.mode != "RGB" or not dpi or dpi != scans.valid_dpi(row.get("dpi"))
            or scans.scale_conflict(row, image) or scans._from_camera(image)):
        return set()
    if loose_scan_pair(row):
        return set(condition.CORNERS).union(EDGES)
    if (row.get("capture_source") != "scanner" or not row.get("source_digest") or row.get("folder_originals")
            or not row.get(side + "_input_sha256") or not row.get(side + "_crop_sha256")
            or not row.get(side + "_backing_sha256")):
        return set()
    pair = (image, None) if side == "front" else (None, image)
    support = scan_backing.support([row], [pair])
    return support[0][side] if support else set()


@dataclass
class Review:
    """Only locations survive the scan, including when an independent mid-edge check has no Look."""

    source: dict
    supported: set[str] | None = None
    edges: set[str] = field(default_factory=set)
    tips: set[str] = field(default_factory=set)

    def observe(self, image: Image.Image, side: str, dpi: float, face, excluded: tuple[str, ...]) -> None:
        sites = _sites(self.source, image, dpi, side)
        if self.supported is not None:
            sites &= self.supported
        # A measured tilt without an applicable transform is preview-only.
        if not sites or (face.tilt and not (face.plan and face.plan.angle)):
            return
        # The ordinary grade excludes the feed edge on both faces when *either*
        # page was clipped. A note can trigger the same legacy rule. Preserve
        # those raw readings, but check a clear, individually supported page
        # for warnings even when its partner supplied the clipping flag.
        if len(excluded) == 1 and excluded[0] == scans.feed_edge(image):
            from card_grading import capture, condition, scan_backing

            if capture.is_cut_off(self.source) and scan_backing.read(self.source, side).get("cut") is False:
                face = condition._measure_face(image, dpi, side, None, "")
                if face.tilt and not (face.plan and face.plan.angle):
                    return
                excluded = ()
        middle, tips, near = _readings(face.pixels, dpi, excluded, sites, outline=face.outline, source_checked=True)
        for edge, strip in middle.items():
            origin = "top" if edge in ("left", "right") else "left"
            for finding in strip.get("findings", ()):
                self.edges.add(f"{side} {edge} edge at {finding['at_pct']}% from {origin}")
        self.tips.update(f"{side} {name} corner" for name in tips)
        for name, flanks in near.items():
            for edge, flank in flanks.items():
                if flank.get("findings"):
                    self.edges.add(f"{side} {edge} edge near {name} corner")


def columns(reviews: list[Review], *saved: dict | None) -> dict[str, str]:
    """Union actual aligned passes. A site repeated in the same place carries no extra weight."""
    locations = {"edge_review": set(), "corner_tip_review": set()}
    for review in reviews:
        locations["edge_review"].update(review.edges)
        locations["corner_tip_review"].update(review.tips)
    result = {key: "|".join(sorted(sites)) for key, sites in locations.items() if sites}
    # A linked assessment names sites in the original card's axes. A turned
    # repeat can show the same warning in another place on screen. Keep the
    # saved group label instead of counting the turned view as a new site.
    for reading in saved:
        if reading:
            result.update({k: reading[k] for k in locations if reading.get(k)})
    return result


def legacy_findings(library: Path, row: dict, *, single_pass: bool = False) -> set[str]:
    """Check old evidence for new vetoes without changing any grade, measurement or receipt."""
    from card_grading import capture, scan_backing, scanner_evidence

    if (not row.get("front_file")
            or not any(row.get(k) for k in ("corners_seen", "back_corners_seen", "condition_grade", "scan_grade",
                                            "centering_worst", "centering_left_right", "centering_top_bottom",
                                            "ai_grade"))):
        return set()
    try:
        root = library.resolve()
        pages = tuple(root / row[key] for key in ("front_file", "back_file") if row.get(key))
        if any(not p.is_relative_to(root / "images") or p.resolve() != p for p in pages):
            return {"missing"}
        stamps = tuple(scanner_evidence.file_stamp(p) for p in pages)
        if not all(stamps):
            return {"missing"}
        # Recreate the source inputs of an assessment, without any saved
        # readings. A price or personal grade edit cannot change this check.
        fields = ("card_id", "load_id", "dpi", "card_size", "capture_source", "source_digest", "folder_originals",
                  "brand", "recovery_position", "front_file", "back_file", "front_original", "back_original",
                  "front_input_sha256", "back_input_sha256", "front_crop_sha256", "back_crop_sha256",
                  "front_backing", "back_backing", "front_backing_sha256", "back_backing_sha256")
        evidence = tuple((key, str(row[key])) for key in fields if row.get(key))
        original = row | {"note": ""} if row.get("feed_cut_before_edit") == "clear" else row
        cut = capture.is_cut_off(original)
        findings, unavailable = _legacy_warning(pages, stamps, evidence, cut)
        if any(scanner_evidence.file_stamp(p) != stamp for p, stamp in zip(pages, stamps, strict=True)):
            return {"missing"}
        new = {signal for signal, _ in findings if not row.get(signal)}
        # Fitting an edge to a surround can invalidate the entire outline
        # without a print or wear warning. A single pass that lost that
        # face cannot retain its old corner result. Joint receipts are
        # checked as a group, never against one constituent in isolation.
        if single_pass or all(len(scan_backing.receipt_parts(row.get(k))) < 2
                              for k in (scan_backing.MEASURE_MEDIA, scan_backing.ASSESSMENT)):
            for key in unavailable:
                if row.get(key) in ("1", "2", "3", "4"):
                    new.add(scan_backing.RECHECK)
        for signal, detail in findings:
            if signal == scan_backing.PRINT_CONFLICT:
                new.update(set(detail.split("|")) - set((row.get(signal) or "").split("|")))
        return new
    except (OSError, RuntimeError, ValueError, SyntaxError, Image.DecompressionBombError):
        return {scan_backing.RECHECK}


@lru_cache(maxsize=4096)
def _legacy_warning(pages: tuple, stamps: tuple, evidence: tuple, cut: bool) -> tuple:
    """Check only the available faces once per evidence state. Never cache images or assign grades."""
    from card_grading import app_cards, scan_backing, scanner_evidence

    row = dict(evidence)
    if cut:
        row["feed_cut_before_edit"] = "cut"
    with (Image.open(pages[0]) as front,
          (Image.open(pages[1]) if len(pages) == 2 else nullcontext()) as back):
        if scans.scale_conflict(row, front, back):
            raise ValueError("The working pair has inconsistent density.")
        dpi, _ = app_cards.card_dpi(row, front, back)
        if back is not None:
            back_dpi, _ = app_cards.card_dpi(row, back, front)
            if abs((scale := dpi / back_dpi) - 1) > .03:
                back = back.resize([round(side * scale) for side in back.size])
        checked = app_cards.measure_images([(front, back, cut, dpi)], dpi, sources=[row])
    if any(scanner_evidence.file_stamp(p) != stamp for p, stamp in zip(pages, stamps, strict=True)):
        raise OSError("The working pair changed during review.")
    signals = tuple((k, checked[k]) for k in scan_backing.REVIEW_SIGNALS if checked.get(k))
    unavailable = tuple(k for k in ("corners_seen", "back_corners_seen") if checked.get(k) == "0")
    return signals, unavailable
