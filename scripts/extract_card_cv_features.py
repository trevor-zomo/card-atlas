#!/usr/bin/env python3
"""Extract full-resolution card geometry, condition cues, and capture quality into JSONL.

Run with Python, NumPy and Pillow. Manifests accept named views (front, back, tl, tr, bl, br)
under "views" or "paths". Each output row contains the card metadata and a "features" mapping.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

FEATURE_NAMES = (
    "front_lr_ratio", "front_tb_ratio", "front_max_offcenter", "front_centering_conf",
    "psa_centering_cap_front", "has_back",
    "back_lr_ratio", "back_tb_ratio", "back_max_offcenter", "back_centering_conf",
    "psa_centering_cap_back",
    "corner_whiten_max", "corner_whiten_mean", "corner_sharp_min", "corner_sharp_mean",
    "edge_wear_max", "edge_wear_mean", "surface_crease_score", "surface_hf_noise",
    "blur_laplacian_var", "exposure_clip_frac", "front_min_dim", "aspect_ratio_err",
)
CARD_RATIO = 2.5 / 3.5
CENTERING_MIN_CONFIDENCE = 0.5
CORNER_NAMES = ("tl", "tr", "bl", "br")
CORNER_ALIASES = dict(zip(("top_left", "top_right", "bottom_left", "bottom_right"), CORNER_NAMES, strict=True))
LOGGER = logging.getLogger(__name__)


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * np.float32(0.299) + rgb[..., 1] * np.float32(0.587) + rgb[..., 2] * np.float32(0.114)


def _trim_studio_margin(rgb: np.ndarray) -> np.ndarray:
    """Trim padding when all four corners share a nearly white or black studio background."""
    h, w = rgb.shape[:2]
    corners = rgb[np.ix_([0, h - 1], [0, w - 1])].reshape(4, 3)
    if np.ptp(corners, axis=0).max() > 12:
        return rgb
    level = np.median(corners, axis=0)
    if level.min() < 239 and level.max() > 16:
        return rgb
    foreground = np.zeros((h, w), dtype=bool)
    for channel in range(3):
        foreground |= np.abs(rgb[..., channel].astype(np.int16) - int(level[channel])) > 20
    ys = np.flatnonzero(foreground.any(axis=1))
    xs = np.flatnonzero(foreground.any(axis=0))
    if len(ys) < h * 0.45 or len(xs) < w * 0.45:
        return rgb
    return rgb[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]


def _label_bottom(rgb: np.ndarray) -> float:
    h, w = rgb.shape[:2]
    strip = rgb[:round(0.25 * h), w // 4:3 * w // 4].astype(np.int16)
    red, green, blue = strip.transpose(2, 0, 1)
    dominant = ((red > 110) & (red - green > 45) & (red - blue > 45)).mean(axis=1)
    rows = np.flatnonzero(dominant >= 0.45)
    if not rows.size:
        return 0.0
    bottom = rows[(rows >= rows[0] + 0.08 * h) & (rows <= rows[0] + 0.22 * h)]
    return float(bottom[-1] / h) if bottom.size else 0.0


def _edge_profile(band: np.ndarray) -> np.ndarray:
    """Measure transitions supported across most of a strip perpendicular to an edge."""
    gap = max(1, round(band.shape[0] * 0.003))
    change = band[gap:].astype(np.int16) - band[:-gap].astype(np.int16)
    # A real edge has coherent color changes across the strip; noise and print mostly cancel.
    score = np.abs(np.median(change, axis=1)).max(axis=-1)
    before = gap // 2 + 1
    return np.pad(score, (before, gap - before))


def _slab_box(
    rgb: np.ndarray, label_bottom: float, *, for_export: bool = False,
) -> tuple[float, tuple[int, int, int, int]] | None:
    """Locate the card using opposing color edges. Export requires a centred fit clear of the rails."""
    h, w = rgb.shape[:2]
    if min(h, w) < 40:
        return None
    xband = rgb[round(h * 0.44):round(h * 0.76), :].transpose(1, 0, 2)
    yband = rgb[:, round(w * 0.25):round(w * 0.75)]

    def candidates(band: np.ndarray, start: float, end: float) -> list[tuple[int, float]]:
        profile = _edge_profile(band)
        size = len(band)
        span = max(3, round(size * 0.018))
        points = np.argsort(-profile[round(size * start):round(size * end)], kind="stable")
        selected: list[tuple[int, float]] = []
        for point in points:
            pos = int(point + round(size * start))
            if profile[pos] < 16:
                break
            if any(abs(pos - other) <= size * 0.012 for other, _ in selected):
                continue
            before = np.median(band[max(0, pos - span):pos], axis=(0, 1))
            after = np.median(band[pos:pos + span], axis=(0, 1))
            sustained = float(np.abs(before - after).max())
            if sustained >= 16:
                selected.append((pos, min(sustained, float(profile[pos]))))
            if len(selected) == 5:
                break
        return selected

    if for_export:
        # Exclude the plastic rim, the crossbar below the header and the foot
        # of the holder before ranking the five strongest edges on each side.
        left = candidates(xband, 0.068, 0.24)
        right = candidates(xband, 0.76, 0.932)
        top = candidates(yband, max(0.231, label_bottom + 0.02), 0.375)
        bottom = candidates(yband, 0.805, 0.953)
    else:
        left = candidates(xband, 0.025, 0.23)
        right = candidates(xband, 0.77, 0.975)
        top = candidates(yband, max(0.18, label_bottom + 0.02), 0.43)
        bottom = candidates(yband, 0.78, 0.985)
    best = None
    for x0, a in left:
        for x1, b in right:
            for y0, c in top:
                for y1, d in bottom:
                    ratio_error = abs((x1 - x0) / (y1 - y0) - CARD_RATIO)
                    if ratio_error > (0.16 if for_export else 0.065):
                        continue
                    # Favor plausible well geometry when the artwork frame has stronger contrast.
                    inset_error = (
                        abs(x0 / w - 0.095) + abs(x1 / w - 0.905)
                        + abs(y0 / h - 0.25) + abs(y1 / h - 0.935)
                    )
                    if for_export:
                        # Vintage sizes vary. A symmetric fit about the centre of
                        # the well matters more than matching a modern aspect ratio.
                        dx = abs((x0 + x1) / w - 1.0)
                        dy = abs((y0 + y1) / h - 1.19)
                        if max(dx, dy) > 0.047:
                            continue
                        strength = sum(min(k, 88) for k in (a, b, c, d)) / 4
                        score = (min(a, b, c, d, 80) + strength) / 380 - 1.45 * (dx + dy)
                        score -= 0.37 * ratio_error + 0.22 * inset_error
                    else:
                        score = min(a, b, c, d, 80) / 255 - 3 * ratio_error - inset_error
                    if best is None or score > best[0]:
                        best = score, (x0, y0, x1, y1)
    return best


def _card_pixels(image: Image.Image, cropped: bool | None) -> tuple[np.ndarray, bool]:
    image = ImageOps.exif_transpose(image).convert("RGB")
    rgb = np.asarray(image)
    if cropped is True or min(image.size) < 40:
        return rgb, True
    ratio = min(image.size) / max(image.size)
    trimmed = _trim_studio_margin(rgb) if abs(ratio - CARD_RATIO) > 0.035 else rgb
    h, w = trimmed.shape[:2]
    ratio = min(h, w) / max(h, w)
    # Landscape slabs may have the label on either end. Restore the original card orientation.
    rotations = (1, -1) if w > h else (0, 2)
    best_score = -np.inf
    card = None
    fallback = None
    for turns in rotations:
        upright = np.rot90(trimmed, turns)
        label = _label_bottom(upright)
        if cropped is None and not (0.48 <= ratio <= 0.675 or label):
            continue
        found = _slab_box(upright, label)
        # PSA well proportions used in card_cv_diff.py give a best-effort crop for
        # faint plastic wells. Centering cannot be trusted without visible edges.
        if fallback is None or label > fallback[0]:
            rows, cols = upright.shape[:2]
            start = np.clip(label + 0.045, 0.25, 0.31)
            approx = upright[round(rows * start):round(rows * 0.935), round(cols * 0.095):round(cols * 0.905)]
            fallback = label, np.rot90(approx, -turns)
        if found is None:
            continue
        score, (x0, y0, x1, y1) = found
        if score > best_score:
            best_score = score
            card = np.rot90(upright[y0:y1, x0:x1], -turns)
    if card is not None:
        return card, True
    if fallback is not None and (cropped is False or 0.50 <= ratio < 0.66):
        return fallback[1], False
    return trimmed, True


def _frame_margin(band: np.ndarray) -> tuple[int, float]:
    """Find the end of a sustained border of one color across the center of a side."""
    depth = band.shape[0]
    minimum = max(3, round(depth * 0.012))
    stop = max(minimum + 1, round(depth * 0.25))
    # Sample inside the physical cut edge, with the band still shallow enough for narrow borders.
    start = max(1, round(depth * 0.003))
    border = np.median(band[start:minimum], axis=(0, 1)).astype(np.float32)
    distance = np.abs(band[:stop].astype(np.float32) - border).max(axis=-1)
    differs = (distance > 22).mean(axis=1)
    smoothness = 1.0 - float(differs[start:minimum].mean())
    if smoothness < 0.78:
        return 0, 0.0
    run = max(2, round(depth * 0.005))
    crossing = np.convolve(differs >= 0.55, np.ones(run, dtype=np.int8), mode="valid")
    if np.any(crossing[:minimum] == run):
        return 0, 0.0
    changes = np.flatnonzero(crossing[minimum:] == run)
    if not changes.size:
        return 0, 0.0
    margin = minimum + int(changes[0])
    inside = differs[max(start, margin - max(run, margin // 2)):margin]
    outside = differs[margin:min(stop, margin + 2 * run)]
    confidence = min(smoothness, 1.0 - float(inside.mean()), float(outside.mean()))
    return margin, confidence


def _frame(rgb: np.ndarray) -> tuple[tuple[int, int, int, int], float, float, float]:
    h, w = rgb.shape[:2]
    if min(h, w) < 32:
        return (0, 0, 0, 0), 0.5, 0.5, 0.0
    columns = rgb[h // 4:3 * h // 4].transpose(1, 0, 2)
    rows = rgb[:, w // 4:3 * w // 4]
    measured = [_frame_margin(band) for band in (columns, columns[::-1], rows, rows[::-1])]
    left, right, top, bottom = margins = tuple(width for width, _ in measured)
    aspect_conf = np.clip(1 - (abs(min(h, w) / max(h, w) - CARD_RATIO) - 0.03) / 0.16, 0, 1)
    confidence = min(conf for _, conf in measured) * float(aspect_conf)
    lr = max(left, right) / (left + right) if left and right else 0.5
    tb = max(top, bottom) / (top + bottom) if top and bottom else 0.5
    return margins, lr, tb, confidence


def _centering(
    rgb: np.ndarray | None, side: str, verified_bounds: bool = True,
) -> tuple[dict[str, float], tuple[int, int, int, int]]:
    margins, lr, tb, confidence = _frame(rgb) if rgb is not None else ((0, 0, 0, 0), 0.5, 0.5, 0.0)
    if not verified_bounds:
        confidence = min(confidence, 0.25)
    worst = max(lr, tb)
    thresholds = (0.55, 0.60, 0.65, 0.70) if side == "front" else (0.75, 0.90)
    cap = 10 - sum(worst > threshold for threshold in thresholds) if confidence >= CENTERING_MIN_CONFIDENCE else 10
    return {
        f"{side}_lr_ratio": lr,
        f"{side}_tb_ratio": tb,
        f"{side}_max_offcenter": worst,
        f"{side}_centering_conf": confidence,
        f"psa_centering_cap_{side}": float(cap),
    }, margins


def _corner_metrics(gray: np.ndarray) -> tuple[float, float]:
    """Measure a tip after orienting the vertex to the top-left, using a nearby border baseline."""
    size = min(gray.shape)
    if size < 8:
        return 0.0, 0.0
    width = max(3, round(size * 0.14))
    tip = gray[:width, :width]
    baseline = np.concatenate((gray[:width, width:2 * width].ravel(), gray[width:2 * width, :width].ravel()))
    reference = float(np.median(baseline))
    whitening = float(np.maximum(tip - max(reference + 12.0, 135.0), 0).mean() / 120.0)
    # At a tight cut the boundary itself is outside the image. Contrast and abrupt
    # changes along the first two edges are proxies for fray and missing tip pixels.
    residual = np.abs(tip - reference)
    irregularity = float(np.mean(np.maximum(residual - 16, 0)) / 150)
    gradient = (np.abs(np.diff(tip[:2], axis=1)).mean() + np.abs(np.diff(tip[:, :2], axis=0)).mean()) / 2
    sharpness = 1.0 - irregularity - float(gradient) / 220
    return float(np.clip(whitening, 0, 1)), float(np.clip(sharpness, 0, 1))


def _edge_wear(strip: np.ndarray) -> float:
    depth, length = strip.shape
    if depth < 3 or length < 5:
        return 0.0
    # Contrast to the nearby border, followed by a local along-edge baseline to suppress illumination shifts.
    contrast = strip[:max(1, depth // 3)].mean(axis=0) - np.median(strip[depth // 2:], axis=0)
    radius = max(2, round(length * 0.018))
    padded = np.pad(contrast, radius, mode="edge")
    baseline = np.convolve(padded, np.full(2 * radius + 1, 1 / (2 * radius + 1)), mode="valid")
    peaks = np.maximum(contrast - np.maximum(baseline, 0) - 6, 0)
    worst_n = max(1, round(length * 0.035))
    return float(np.partition(peaks, -worst_n)[-worst_n:].mean() / 255)


def _ridge_score(gray: np.ndarray) -> float:
    """Score long continuous bright/dark ridges by projecting native-pixel second differences."""
    best = 0.0
    for patch in (gray, gray.T):
        h, w = patch.shape
        slopes = np.linspace(-1.0, 1.0, 33)
        for span in {w, min(w, h)}:
            angles = slopes if w <= h else slopes[(np.abs(slopes) >= 0.75) == (span < w)]
            start = (w - span) // 2
            xs = np.unique(np.linspace(start, start + span - 1, 64, dtype=int))
            # Evaluate native second differences, preserving thin folds. Allow a narrow
            # corridor for the angle grid and sample uniformly along the projected line.
            pixels = patch[:, xs]
            radius = max(1, round(span / 128) + 1)
            for scale in (1, max(2, round(min(h, w) * 0.004))):
                ridge = pixels[scale:-scale] - (pixels[:-2 * scale] + pixels[2 * scale:]) * 0.5
                threshold = max(3.0, 3 * float(np.median(np.abs(ridge))))
                padded = np.pad(ridge, ((radius, radius), (0, 0)))
                corridor = np.lib.stride_tricks.sliding_window_view(padded, radius * 2 + 1, axis=0)
                peaks = np.stack((corridor.max(axis=-1), -corridor.min(axis=-1)))
                offsets = np.arange(0, len(ridge), max(1, radius // 2))
                columns = np.arange(len(xs))
                for slope in angles:
                    shifts = np.rint((xs - (w - 1) / 2) * slope).astype(int)
                    ys = offsets[:, None] + shifts
                    valid = (ys >= 0) & (ys < len(ridge))
                    response = peaks[:, np.clip(ys, 0, len(ridge) - 1), columns]
                    strength = np.maximum(response - threshold, 0) * valid
                    support = (strength > 0).mean(axis=-1)
                    score = strength.mean(axis=-1) * support ** 2
                    best = max(best, float(score.max()))
    return best / 255


def feature_validity(values: dict[str, float]) -> dict[str, bool]:
    """Use the same missing-measurement policy for dataset extraction and live grading."""
    valid = dict.fromkeys(values, True)
    for side in ("front", "back"):
        ok = bool(values[side + "_centering_conf"] >= CENTERING_MIN_CONFIDENCE)
        for name in ("lr_ratio", "tb_ratio", "max_offcenter"):
            valid[side + "_" + name] = ok
        valid["psa_centering_cap_" + side] = ok
    return valid


def extract_features(
    front: Image.Image,
    back: Image.Image | None = None,
    corners: dict[str, Image.Image] | None = None,
    *,
    already_cropped: bool | None = None,
    back_already_cropped: bool | None = None,
) -> dict[str, float]:
    """Extract ordered floats. Axis ratios use the wider margin's share of the two margins.

    Missing or unreliable centering has a neutral grade cap. Set already_cropped when the
    image is known to show a bare card or a raw slab, especially for nonstandard aspect ratios.
    """
    rgb, verified = _card_pixels(front, already_cropped)
    back_crop = already_cropped if back_already_cropped is None else back_already_cropped
    back_rgb, back_verified = _card_pixels(back, back_crop) if back is not None else (None, False)
    values, margins = _centering(rgb, "front", verified)
    back_features, _ = _centering(back_rgb, "back", back_verified)
    values.update(back_features, has_back=float(back_rgb is not None))

    gray = _luma(rgb)
    h, w = gray.shape
    size = max(1, round(min(h, w) * 0.22))
    whiten, sharp = [], []
    for key in CORNER_NAMES:
        y = slice(0, size) if key[0] == "t" else slice(h - size, h)
        x = slice(0, size) if key[1] == "l" else slice(w - size, w)
        patch = gray[y, x]
        if corners and key in corners:
            patch = _luma(np.asarray(ImageOps.exif_transpose(corners[key]).convert("RGB")))
        patch = patch[::(1 if key[0] == "t" else -1), ::(1 if key[1] == "l" else -1)]
        tip_white, tip_sharp = _corner_metrics(patch)
        whiten.append(tip_white)
        sharp.append(tip_sharp)

    depth = max(3, round(min(h, w) * 0.018))
    ry, rx = h // 10, w // 10
    columns = gray[ry:h - ry].T
    rows = gray[:, rx:w - rx]
    edges = [_edge_wear(side[:depth]) for side in (columns, columns[::-1], rows, rows[::-1])]
    left, right, top, bottom = margins if values["front_centering_conf"] >= CENTERING_MIN_CONFIDENCE else (0, 0, 0, 0)
    px, py = max(1, round(w * 0.12)), max(1, round(h * 0.12))
    interior = gray[max(py, top + 2):h - max(py, bottom + 2), max(px, left + 2):w - max(px, right + 2)]
    if min(interior.shape) >= 12:
        laplacian = (
            interior[:-2, 1:-1] + interior[2:, 1:-1] + interior[1:-1, :-2] + interior[1:-1, 2:]
            - 4 * interior[1:-1, 1:-1]
        )
        blur = float(laplacian.var(dtype=np.float64))
        hf_noise = float(np.abs(laplacian).mean(dtype=np.float64) / 255)
        crease = _ridge_score(interior)
    else:
        blur = hf_noise = crease = 0.0
    values.update(
        corner_whiten_max=max(whiten), corner_whiten_mean=np.mean(whiten),
        corner_sharp_min=min(sharp), corner_sharp_mean=np.mean(sharp),
        edge_wear_max=max(edges), edge_wear_mean=np.mean(edges),
        surface_crease_score=crease, surface_hf_noise=hf_noise, blur_laplacian_var=blur,
        exposure_clip_frac=((gray < 5) | (gray > 250)).mean(), front_min_dim=min(w, h),
        aspect_ratio_err=abs(min(w, h) / max(w, h) - CARD_RATIO),
    )
    return {key: float(values[key]) for key in FEATURE_NAMES}


# The release's second centering pass requires original auction crop geometry.
# The deployable model can use only the views that a live scanner can also supply.
V7_FEATURE_METHOD = "six-view-pixels-v1"


def v7_features(front, back, corners):
    values = extract_features(front, back, corners, already_cropped=True)
    if not all(np.isfinite(v) for v in values.values()):
        raise ValueError("Non-finite v7 image measurement")
    return {"features": values, "feature_validity": feature_validity(values)}


def _manifest_rows(paths: list[Path]) -> Iterator[dict[str, Any]]:
    for path in paths:
        with path.open(encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("id") is None or not str(row["id"]).strip():
                        raise ValueError("expected an object with a card id")
                except ValueError as exc:
                    raise ValueError(f"{path}:{line_no}: {exc}") from exc
                yield row


def _named_views(row: dict[str, Any]) -> dict[str, Any]:
    view_paths: dict[str, Any] = {}
    for field in ("paths", "views"):
        views = row.get(field)
        if isinstance(views, list):
            views = {
                item.get("name", item.get("view")): item for item in views
                if isinstance(item, dict) and (item.get("name") or item.get("view"))
            }
        if isinstance(views, dict):
            for name, view in views.items():
                if name == "corners" and isinstance(view, dict):
                    view_paths.update({CORNER_ALIASES.get(key, key): item for key, item in view.items()})
                elif view:
                    view_paths[CORNER_ALIASES.get(name, name)] = view
    return view_paths


def _open_view(root: Path, view: Any, *, required: bool = False) -> Image.Image | None:
    path = view.get("path", view.get("file")) if isinstance(view, dict) else view
    if not path:
        if required:
            raise ValueError("front view is required")
        return None
    try:
        with Image.open(root / path) as image:
            return ImageOps.exif_transpose(image).convert("RGB")
    except OSError:
        if required:
            raise
        LOGGER.warning("Could not read optional view %s", path)
        return None


def _crop_hint(meta: Any, fallback: bool | None = None) -> bool | None:
    if isinstance(meta, dict):
        if isinstance(meta.get("already_cropped"), bool):
            return meta["already_cropped"]
        if isinstance(meta.get("is_slab"), bool):
            return not meta["is_slab"]
    return fallback


def _extract_row(row: dict[str, Any], root: Path) -> dict[str, Any] | None:
    try:
        views = _named_views(row)
        front = _open_view(root, views.get("front"), required=True)
        back = _open_view(root, views.get("back"))
        corners = {key: image for key in CORNER_NAMES if (image := _open_view(root, views.get(key))) is not None}
        hint = _crop_hint(row, True if row.get("crop_front_size") else None)
        features = extract_features(
            front, back, corners,
            already_cropped=_crop_hint(views.get("front"), hint),
            back_already_cropped=_crop_hint(views.get("back"), hint),
        )
        return {
            "id": str(row["id"]), "grade": row.get("grade"), "source": row.get("source") or "",
            "sport": row.get("sport") or "", "features": features,
        }
    except (OSError, ValueError, TypeError) as exc:
        LOGGER.error("Card %s: %s", row["id"], exc)
        return None


def _resume_ids(out: Path) -> set[str]:
    """Keep completed rows and recover a torn final write when resuming."""
    ids = set()
    with out.open("rb+") as handle:
        while line := handle.readline():
            if not line.strip():
                continue
            try:
                ids.add(str(json.loads(line)["id"]))
            except (ValueError, KeyError, TypeError) as exc:
                if not line.endswith(b"\n"):
                    handle.truncate(handle.tell() - len(line))
                    break
                raise ValueError(f"Invalid existing feature row in {out}") from exc
            if not line.endswith(b"\n"):
                handle.write(b"\n")
                break
    return ids


def extract_manifests(
    manifests: list[Path], dataset_root: Path, out: Path, *, workers: int = 1, resume: bool = False,
) -> tuple[int, int]:
    if workers < 1:
        raise ValueError("workers must be positive")
    if out.resolve() in {path.resolve() for path in manifests}:
        raise ValueError("the output must be distinct from all input manifests")
    out.parent.mkdir(parents=True, exist_ok=True)
    seen = _resume_ids(out) if resume and out.exists() else set()
    written = failed = 0
    rows = _manifest_rows(manifests)
    with out.open("a" if resume else "w", encoding="utf-8") as handle, ThreadPoolExecutor(workers) as pool:
        while batch := list(islice(rows, 4 * workers)):
            unique = {}
            for row in batch:
                key = str(row["id"])
                if key not in seen:
                    unique.setdefault(key, row)
            results = pool.map(partial(_extract_row, root=dataset_root), unique.values())
            for result in results:
                if result is None:
                    failed += 1
                else:
                    handle.write(json.dumps(result, allow_nan=False) + "\n")
                    seen.add(result["id"])
                    written += 1
            handle.flush()
    return written, failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifests", nargs="*", type=Path)
    parser.add_argument("--manifest", action="append", type=Path, default=[])
    parser.add_argument("--dataset_root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--workers", default=1, type=int)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    manifests = args.manifests + args.manifest
    if not manifests:
        parser.error("provide at least one manifest")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    written, failed = extract_manifests(
        manifests, args.dataset_root, args.out, workers=args.workers, resume=args.resume,
    )
    LOGGER.info("Wrote %d cards to %s (%d failed)", written, args.out, failed)
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
