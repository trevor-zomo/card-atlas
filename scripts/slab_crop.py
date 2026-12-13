"""Locate the label and card independently on each face of a raw auction slab."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps

if __package__:
    from .extract_card_cv_features import _label_bottom, _slab_box
else:
    from extract_card_cv_features import _label_bottom, _slab_box


def trim_uniform_margin(rgb: np.ndarray) -> np.ndarray:
    """Trim pure-white or pure-black studio margin ONLY (never trims inside the slab)."""
    h, w = rgb.shape[:2]
    if h < 6 or w < 6:
        return rgb
    corners = np.array([rgb[2, 2], rgb[2, -3], rgb[-3, 2], rgb[-3, -3]], dtype=np.float32)
    if np.std(corners, axis=0).max() > 15:
        return rgb
    bg = np.median(corners, axis=0)
    if not (bg.min() > 235 or bg.max() < 15):
        return rgb
    dist = np.abs(rgb.astype(np.float32) - bg[None, None, :]).max(axis=2)
    ys = np.where((dist > 20).any(axis=1))[0]
    xs = np.where((dist > 20).any(axis=0))[0]
    if ys.size < h * 0.4 or xs.size < w * 0.4:
        return rgb
    return rgb[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1]


def _bar_score(upright: np.ndarray) -> int:
    """Count sustained alternating light/dark bars within a possible header.

    Average across several rows so individual letters and speckles don't count.
    Two contrast settings handle both faded labels and high-contrast card art.
    This locates the pattern without reading a grade or a certificate number.
    """
    h, w = upright.shape[:2]
    strip = upright[round(0.03 * h):round(0.223 * h), round(0.075 * w):round(0.925 * w)]
    gray = strip.mean(axis=2, dtype=np.float32)
    span = max(3, round(0.014 * h))
    rows = np.arange(0, len(gray) - span, max(1, span // 3))
    integral = np.vstack((np.zeros_like(gray[:1]), gray.cumsum(axis=0)))
    bands = (integral[rows + span] - integral[rows]) / span

    def transitions(low: int, high: int) -> int:
        # Ignore midtones between black and white when counting transitions.
        light = bands >= high
        at = np.where(light | (bands <= low), np.arange(bands.shape[1]), 0)
        states = np.take_along_axis(light, np.maximum.accumulate(at, axis=1), axis=1)
        return int(np.count_nonzero(np.diff(states, axis=1), axis=1).max(initial=0))

    return transitions(80, 175) + transitions(95, 150)


def _blue_header(upright: np.ndarray) -> bool:
    """Older reverse labels have a solid navy panel with a neutral gap below it."""
    h, w = upright.shape[:2]
    panel = upright[:round(0.223 * h), round(0.14 * w):round(0.86 * w)].astype(np.int16)
    red, green, blue = panel.transpose(2, 0, 1)
    navy = (blue - red > 35) & (blue - green > 16) & (red < 100)
    return bool(navy[round(0.085 * h):round(0.165 * h)].mean() > 0.55
                and navy[round(0.205 * h):].mean() < 0.15)


def _label_end(rgb: np.ndarray, *, back: bool = False) -> int | None:
    """Number of counterclockwise quarter turns to put the header at the top."""
    turns = (1, -1) if rgb.shape[1] > rgb.shape[0] else (0, 2)
    first, second = (np.rot90(rgb, k) for k in turns)
    a, b = _bar_score(first), _bar_score(second)
    if max(a, b) >= 60:
        if abs(a - b) < 20:
            return None
        return turns[0] if a > b else turns[1]
    if back:
        blue = [k for k, face in zip(turns, (first, second), strict=True) if _blue_header(face)]
        if blue:
            return blue[0] if len(blue) == 1 else None
    # Some older labels have a red frame but no readable bars. A red field
    # extending into the picture well is more likely to be the card itself.
    ends = [k for k, face in zip(turns, (first, second), strict=True) if 0.12 <= _label_bottom(face) <= 0.225]
    return ends[0] if len(ends) == 1 else None


Box = tuple[int, int, int, int]


def _small_box(upright: np.ndarray) -> Box | None:
    """Find light vintage stock in a large dark insert, ignoring narrow plastic rails."""
    h, w = upright.shape[:2]
    across = upright[round(0.43 * h):round(0.75 * h)].transpose(1, 0, 2)
    down = upright[:, round(0.36 * w):round(0.64 * w)]

    def edge(band: np.ndarray, lo: float, hi: float) -> int | None:
        start = round(lo * len(band))
        region = band[start:round(hi * len(band))]
        if len(region) < 6:
            return None
        mat = np.median(region[:5], axis=(0, 1))
        if mat.max() > 155 or np.ptp(mat) > 25 or (np.abs(region[:5] - mat).max(axis=2) > 26).mean() > 0.22:
            return None
        light = (region.mean(axis=2) > max(125, mat.mean() + 45)).mean(axis=1) > 0.58
        run = max(3, round(0.007 * h))
        hits = np.flatnonzero(np.convolve(light, np.ones(run), "valid") == run)
        return start + int(hits[0]) if hits.size else None

    left, right = edge(across, 0.145, 0.33), edge(across[::-1], 0.145, 0.33)
    top, bottom = edge(down, 0.29, 0.42), edge(down[::-1], 0.105, 0.235)
    if left is None or right is None or top is None or bottom is None:
        return None
    # The insert is centred horizontally and below the header. Requiring all
    # four wide margins avoids using the printed frame of a standard card.
    if abs(left - right) > w * 0.05 or abs((top - bottom) / h - 0.19) > 0.05:
        return None
    if left + right < 0.38 * w or top + bottom < 0.425 * h:
        return None
    return left, top, w - right, h - bottom


def _face_box(view: np.ndarray) -> Box | None:
    small = _small_box(view)
    if small:
        return small
    found = _slab_box(view, 0.20, for_export=True)
    if found is None or found[0] < 0.10:
        return None
    return found[1]


def _card_face(rgb: np.ndarray, turns: int, box: Box, watermark: bool) -> Image.Image | None:
    """Extract native pixels, keeping a small guard around the fitted card."""
    upright = np.rot90(rgb, turns)
    h, w = upright.shape[:2]
    left, top, right, bottom = box
    # Preserve the edge pixels and return the card in its original orientation.
    pad = max(1, round(h * 0.0015))
    card = np.rot90(upright[top - pad:bottom + pad, left - pad:right + pad], -turns)
    if watermark:
        # The Huggins & Scott stamp is anchored to the source image, not the fitted card.
        source_y = {0: top - pad, 2: h - bottom - pad, 1: left - pad, -1: w - right - pad}[turns]
        limit = int(rgb.shape[0] * (0.865 if turns in (1, -1) else 0.895))
        card = card[:max(0, limit - source_y)]
    if not card.size:
        return None
    return Image.fromarray(card)


def crop_psa_pair(
    front_im: Image.Image,
    back_im: Image.Image,
    *,
    hs_watermark_guard: bool = False,
) -> tuple[Image.Image | None, Image.Image | None, str]:
    """Locate both card faces independently. Return a skip reason for uncertain geometry."""
    faces = [trim_uniform_margin(np.asarray(ImageOps.exif_transpose(im).convert("RGB")))
             for im in (front_im, back_im)]
    shapes = [face.shape[:2] for face in faces]
    if any(min(s) < 64 or not 0.53 <= min(s) / max(s) <= 0.66 for s in shapes):
        return None, None, "non_standard_ar"
    landscape = [w > h for h, w in shapes]
    if landscape[0] != landscape[1]:
        return None, None, "orient_mismatch"

    crops = []
    turns = []
    sizes = []
    for side, rgb in zip(("front", "back"), faces, strict=True):
        preview = Image.fromarray(rgb)
        preview.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        k = _label_end(np.asarray(preview), back=side == "back")
        if k is None:
            return None, None, f"uncertain_{side}_label"
        preview.thumbnail((900, 900), Image.Resampling.LANCZOS)
        view = np.rot90(np.asarray(preview), k)
        box = _face_box(view)
        if box is None:
            return None, None, f"uncertain_{side}_edges"
        vh, vw = view.shape[:2]
        x0, y0, x1, y1 = box
        sizes.append(((x1 - x0) / vw, (y1 - y0) / vh))
        if len(sizes) == 2 and max(abs(a - b) for a, b in zip(*sizes, strict=True)) > 0.045:
            return None, None, "inconsistent_card_size"
        h, w = np.rot90(rgb, k).shape[:2]
        native = (round(x0 * w / vw), round(y0 * h / vh), round(x1 * w / vw), round(y1 * h / vh))
        card = _card_face(rgb, k, native, hs_watermark_guard and side == "front")
        if card is None:
            return None, None, f"uncertain_{side}_edges"
        crops.append(card)
        turns.append(k)
    orient = "landscape" if landscape[0] else "portrait"
    return crops[0], crops[1], f"{orient}(front={turns[0]},back={turns[1]})"
