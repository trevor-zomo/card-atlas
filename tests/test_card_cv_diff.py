"""Unit and integration tests for scripts/card_cv_diff.py (pure NumPy + PIL CV diff engine)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "card_cv_diff.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("card_cv_diff", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cv_diff = _load_module()


# ---------------------------------------------------------------------------
# Synthetic trading card generators
# ---------------------------------------------------------------------------


def make_mint_card(
    width: int = 640,
    height: int = 896,
    *,
    border_l: int = 44,
    border_r: int = 44,
    border_t: int = 56,
    border_b: int = 56,
    seed: int = 7,
) -> Image.Image:
    """Synthesize a crisp, rich-featured mint trading card with clean ivory borders and artwork."""
    rng = np.random.default_rng(seed)
    arr = np.full((height, width, 3), [242, 239, 232], dtype=np.uint8)

    # Inner artwork bounding box
    x0, x1 = border_l, width - border_r
    y0, y1 = border_t, height - border_b
    aw = max(1, x1 - x0)
    ah = max(1, y1 - y0)

    # Smooth sky-to-field gradient inside artwork
    yy = np.linspace(0.0, 1.0, ah, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, aw, dtype=np.float32)[None, :]
    r = np.clip(45 + 150 * yy + 35 * np.sin(xx * np.pi * 3.0), 0, 255)
    g = np.clip(95 + 85 * (1.0 - yy) + 30 * np.cos((yy * 4.0 + xx * 0.5) * np.pi), 0, 255)
    b = np.clip(175 - 110 * yy + 25 * np.sin((xx + yy) * np.pi * 5.0), 0, 255)
    art = np.stack([r, g, b], axis=-1)

    # Subtle deterministic print texture (gives strong multi-frequency gradients across all quadrants)
    grid_y = np.sin(np.linspace(0, 28 * np.pi, ah, dtype=np.float32))[:, None]
    grid_x = np.cos(np.linspace(0, 20 * np.pi, aw, dtype=np.float32))[None, :]
    art = np.clip(art + 12.0 * (grid_y * grid_x)[..., None] + rng.normal(0, 2.0, art.shape), 0, 255)
    arr[y0:y1, x0:x1] = art.astype(np.uint8)

    im = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(im)

    # Crisp dark frame line around artwork
    draw.rectangle([x0, y0, x1 - 1, y1 - 1], outline=(24, 30, 44), width=3)

    # Rich geometric "player portrait", stadium lines, emblem, and nameplate across all 4 quadrants
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    # Top-left team emblem
    draw.ellipse([x0 + 28, y0 + 28, x0 + 128, y0 + 128], fill=(190, 45, 45), outline=(250, 235, 190), width=4)
    draw.rectangle([x0 + 58, y0 + 58, x0 + 98, y0 + 98], fill=(245, 220, 120))
    # Top-right pennant & stripes
    draw.polygon(
        [(x1 - 140, y0 + 40), (x1 - 28, y0 + 75), (x1 - 140, y0 + 115)], fill=(30, 65, 140), outline=(245, 245, 245)
    )
    for k in range(4):
        yy_s = y0 + 140 + k * 24
        draw.line([(x1 - 150, yy_s), (x1 - 28, yy_s)], fill=(235, 225, 195), width=4)
    # Center player silhouette (head + cap + jersey stripes)
    draw.ellipse([cx - 65, cy - 175, cx + 65, cy - 45], fill=(220, 175, 138), outline=(45, 32, 24), width=3)
    draw.pieslice([cx - 70, cy - 190, cx + 70, cy - 95], 180, 360, fill=(25, 55, 120), outline=(240, 240, 240), width=3)
    draw.rounded_rectangle(
        [cx - 120, cy - 40, cx + 120, cy + 200], radius=24, fill=(238, 236, 228), outline=(35, 45, 70), width=4
    )
    for sx in range(cx - 95, cx + 100, 28):
        draw.line([(sx, cy - 35), (sx, cy + 195)], fill=(30, 55, 125), width=5)
    # Bottom-left & bottom-right nameplate banner
    draw.rectangle([x0 + 24, y1 - 115, x1 - 24, y1 - 24], fill=(28, 42, 78), outline=(228, 196, 98), width=4)
    draw.rectangle([x0 + 44, y1 - 92, x0 + 165, y1 - 46], fill=(215, 65, 55))
    draw.rectangle([x1 - 185, y1 - 92, x1 - 44, y1 - 46], fill=(235, 215, 135))

    return im


def make_different_card(width: int = 640, height: int = 896) -> Image.Image:
    """Synthesize a visually unrelated card with completely different layout & artwork."""
    arr = np.full((height, width, 3), [30, 35, 42], dtype=np.uint8)
    im = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(im)
    # Checkerboard / diagonal stripes completely unrelated to make_mint_card
    for y in range(40, height - 40, 64):
        for x in range(40, width - 40, 64):
            col = (210, 170, 50) if ((x // 64 + y // 64) % 2 == 0) else (60, 140, 95)
            draw.rectangle([x, y, x + 56, y + 56], fill=col)
    draw.ellipse([180, 300, width - 180, height - 300], fill=(160, 40, 130), outline=(255, 255, 255), width=6)
    return im


def add_rounded_corner(im: Image.Image, corner: str = "tr", radius: int = 34) -> Image.Image:
    """Degrade one corner with rounding/blunting + dark plastic exposure + frayed tip."""
    arr = np.asarray(im, dtype=np.uint8).copy()
    h, w = arr.shape[:2]
    yy, xx = np.ogrid[:h, :w]

    if corner == "tl":
        cy, cx = radius, radius
        in_box = (yy < radius) & (xx < radius)
    elif corner == "tr":
        cy, cx = radius, w - 1 - radius
        in_box = (yy < radius) & (xx >= w - radius)
    elif corner == "bl":
        cy, cx = h - 1 - radius, radius
        in_box = (yy >= h - radius) & (xx < radius)
    elif corner == "br":
        cy, cx = h - 1 - radius, w - 1 - radius
        in_box = (yy >= h - radius) & (xx >= w - radius)
    else:
        raise ValueError(corner)

    dist = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
    outside = in_box & (dist > radius)
    fray_ring = in_box & (dist > radius - 7) & (dist <= radius)
    arr[outside] = [42, 46, 54]
    arr[fray_ring] = [165, 152, 132]
    return Image.fromarray(arr, mode="RGB")


def add_diagonal_crease(im: Image.Image, quadrant: str = "bl") -> Image.Image:
    """Draw a realistic bright/shadowed diagonal surface crease inside a specific interior quadrant."""
    out = im.copy()
    w, h = out.size
    draw = ImageDraw.Draw(out)

    if quadrant == "tl":
        p0, p1 = (int(w * 0.14), int(h * 0.16)), (int(w * 0.44), int(h * 0.42))
    elif quadrant == "tr":
        p0, p1 = (int(w * 0.56), int(h * 0.16)), (int(w * 0.86), int(h * 0.42))
    elif quadrant == "bl":
        p0, p1 = (int(w * 0.14), int(h * 0.56)), (int(w * 0.45), int(h * 0.84))
    elif quadrant == "br":
        p0, p1 = (int(w * 0.55), int(h * 0.56)), (int(w * 0.86), int(h * 0.84))
    else:
        raise ValueError(quadrant)

    # Paper-break white ridge flanked by dark shadow line
    draw.line([p0, p1], fill=(248, 246, 242), width=5)
    draw.line([(p0[0] + 4, p0[1] - 4), (p1[0] + 4, p1[1] - 4)], fill=(55, 50, 48), width=3)
    return out


def add_edge_chip(im: Image.Image, edge: str = "left") -> Image.Image:
    """Add localized edge chipping / whitening nick along one 8% edge strip."""
    out = im.copy()
    w, h = out.size
    draw = ImageDraw.Draw(out)

    if edge == "left":
        draw.rectangle([0, int(h * 0.40), 22, int(h * 0.52)], fill=(70, 58, 48))
        draw.rectangle([2, int(h * 0.42), 16, int(h * 0.50)], fill=(38, 34, 32))
    elif edge == "right":
        draw.rectangle([w - 22, int(h * 0.40), w - 1, int(h * 0.52)], fill=(70, 58, 48))
    elif edge == "top":
        draw.rectangle([int(w * 0.40), 0, int(w * 0.54), 22], fill=(70, 58, 48))
    elif edge == "bottom":
        draw.rectangle([int(w * 0.40), h - 22, int(w * 0.54), h - 1], fill=(70, 58, 48))
    else:
        raise ValueError(edge)
    return out


def apply_brightness_exposure_shift(
    im: Image.Image,
    gain: float = 1.18,
    bias: float = 24.0,
    channel_gains: tuple[float, float, float] = (1.06, 1.00, 0.93),
    gamma: float = 0.92,
) -> Image.Image:
    """Simulate cross-scanner exposure, contrast, gamma, and color-temperature differences."""
    arr = np.asarray(im, dtype=np.float32) / 255.0
    arr = np.power(np.clip(arr, 0.0, 1.0), gamma) * 255.0
    arr = arr * gain + bias
    arr[..., 0] *= channel_gains[0]
    arr[..., 1] *= channel_gains[1]
    arr[..., 2] *= channel_gains[2]
    return Image.fromarray(np.clip(np.rint(arr), 0, 255).astype(np.uint8), mode="RGB")


def wrap_in_psa_slab(card_im: Image.Image, *, landscape: bool = False, flip_on_right: bool = True) -> Image.Image:
    """Synthesize a PSA slab around ``card_im`` with white studio margin, red flip, and dark well."""
    if not landscape:
        slab_w, slab_h = 800, 1340  # AR ~ 0.597 (standard PSA portrait slab)
        margin = 30
        canvas = np.full((slab_h + 2 * margin, slab_w + 2 * margin, 3), 252, dtype=np.uint8)
        slab = np.full((slab_h, slab_w, 3), [210, 214, 218], dtype=np.uint8)

        # Red PSA flip border at top (~4%..19% of slab height)
        y_red0, y_red1 = int(slab_h * 0.04), int(slab_h * 0.19)
        x_red0, x_red1 = int(slab_w * 0.08), int(slab_w * 0.92)
        slab[y_red0:y_red1, x_red0:x_red1] = [215, 35, 35]
        slab[y_red0 + 14 : y_red1 - 14, x_red0 + 18 : x_red1 - 18] = [245, 245, 245]
        # Bottom red bar of flip
        slab[y_red1 - 14 : y_red1, x_red0:x_red1] = [215, 35, 35]

        # Inner dark PSA well (y: 25%..93.5%, x: 9.5%..90.5%) with thin 10px black rail around card
        wy0, wy1 = int(slab_h * 0.25), int(slab_h * 0.935)
        wx0, wx1 = int(slab_w * 0.095), int(slab_w * 0.905)
        slab[wy0:wy1, wx0:wx1] = [18, 20, 24]
        pad = 10
        resized = np.asarray(
            card_im.resize((wx1 - wx0 - 2 * pad, wy1 - wy0 - 2 * pad), Image.Resampling.LANCZOS),
            dtype=np.uint8,
        )
        slab[wy0 + pad : wy1 - pad, wx0 + pad : wx1 - pad] = resized
        canvas[margin : margin + slab_h, margin : margin + slab_w] = slab
        return Image.fromarray(canvas, mode="RGB")

    # Landscape PSA slab (AR ~ 0.597)
    slab_w, slab_h = 1340, 800
    margin = 30
    canvas = np.full((slab_h + 2 * margin, slab_w + 2 * margin, 3), 252, dtype=np.uint8)
    slab = np.full((slab_h, slab_w, 3), [210, 214, 218], dtype=np.uint8)
    if flip_on_right:
        slab[int(slab_h * 0.08) : int(slab_h * 0.92), int(slab_w * 0.80) : int(slab_w * 0.95)] = [215, 35, 35]
        wy0, wy1 = int(slab_h * 0.095), int(slab_h * 0.905)
        wx0, wx1 = int(slab_w * 0.065), int(slab_w * 0.750)
    else:
        slab[int(slab_h * 0.08) : int(slab_h * 0.92), int(slab_w * 0.05) : int(slab_w * 0.20)] = [215, 35, 35]
        wy0, wy1 = int(slab_h * 0.095), int(slab_h * 0.905)
        wx0, wx1 = int(slab_w * 0.250), int(slab_w * 0.935)
    slab[wy0:wy1, wx0:wx1] = [18, 20, 24]
    pad = 10
    resized = np.asarray(
        card_im.resize((wx1 - wx0 - 2 * pad, wy1 - wy0 - 2 * pad), Image.Resampling.LANCZOS),
        dtype=np.uint8,
    )
    slab[wy0 + pad : wy1 - pad, wx0 + pad : wx1 - pad] = resized
    canvas[margin : margin + slab_h, margin : margin + slab_w] = slab
    return Image.fromarray(canvas, mode="RGB")


def _make_pair_entry(
    pair_id: str,
    ref_path: Path,
    tgt_path: Path,
    *,
    already_cropped: bool = True,
    ref_grade: int = 10,
    tgt_grade: int = 6,
) -> dict[str, Any]:
    return {
        "pair_id": pair_id,
        "card_key": "1956_topps_135_mantle",
        "split": "val",
        "pair_type": "same_card_grade_diff",
        "grade_delta": ref_grade - tgt_grade,
        "ref": {
            "id": f"{pair_id}_ref",
            "source": "fanatics",
            "grade": ref_grade,
            "title": "1956 Topps #135 Mickey Mantle",
            "psa_cert": "10000001",
            "front_path": str(ref_path),
            "back_path": None,
            "already_cropped": already_cropped,
        },
        "target": {
            "id": f"{pair_id}_tgt",
            "source": "rea",
            "grade": tgt_grade,
            "title": "1956 Topps #135 Mickey Mantle",
            "psa_cert": "10000002",
            "front_path": str(tgt_path),
            "back_path": None,
            "already_cropped": already_cropped,
        },
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_brightness_and_exposure_shift_keeps_wear_low(tmp_path: Path) -> None:
    """Scanner brightness, contrast, gamma, and color-cast shift must NOT look like wear."""
    ref = make_mint_card()
    bright_tgt = apply_brightness_exposure_shift(ref, gain=1.20, bias=26.0, channel_gains=(1.07, 1.0, 0.92), gamma=0.88)
    dark_tgt = apply_brightness_exposure_shift(ref, gain=0.72, bias=-10.0, channel_gains=(0.94, 1.0, 1.06), gamma=1.18)

    ref_p = tmp_path / "ref.jpg"
    bright_p = tmp_path / "bright.jpg"
    dark_p = tmp_path / "dark.jpg"
    ref.save(ref_p, quality=95)
    bright_tgt.save(bright_p, quality=95)
    dark_tgt.save(dark_p, quality=95)

    for tag, tgt_p in [("bright_shift", bright_p), ("dark_shift", dark_p)]:
        rec = cv_diff.process_pair(_make_pair_entry(tag, ref_p, tgt_p), tmp_path / f"out_{tag}")
        m = rec["cv_metrics"]
        assert rec["alignment_ok"] is True
        assert m["alignment_corr"] >= 0.90
        assert m["corners"]["mean_wear"] < 0.08
        assert max(m["corners"]["tl"], m["corners"]["tr"], m["corners"]["bl"], m["corners"]["br"]) < 0.10
        assert m["edges"]["mean_wear"] < 0.08
        assert m["surface"]["interior_ssim"] > 0.94
        assert m["surface"]["crease_peak"] < 0.12
        assert m["surface"]["defect_area_pct"] < 1.5


@pytest.mark.parametrize("corner", ["tl", "tr", "bl", "br"])
def test_rounded_corner_spikes_exact_corner(tmp_path: Path, corner: str) -> None:
    """Rounding a specific corner must sharply spike that corner's wear score while others stay low."""
    ref = make_mint_card()
    degraded = add_rounded_corner(ref, corner=corner, radius=34)

    ref_p = tmp_path / "ref.jpg"
    tgt_p = tmp_path / f"round_{corner}.jpg"
    ref.save(ref_p, quality=95)
    degraded.save(tgt_p, quality=95)

    rec = cv_diff.process_pair(_make_pair_entry(f"round_{corner}", ref_p, tgt_p), tmp_path / "out")
    corners = rec["cv_metrics"]["corners"]
    others = [corners[k] for k in ("tl", "tr", "bl", "br") if k != corner]

    assert rec["alignment_ok"] is True
    assert corners[corner] > 0.25, f"Expected {corner} wear spike, got {corners}"
    assert max(others) < 0.06, f"Unaffected corners should stay low, got {corners}"
    assert corners[corner] > max(others) * 4.0


@pytest.mark.parametrize("quadrant", ["tl", "tr", "bl", "br"])
def test_diagonal_crease_spikes_crease_peak_and_quadrant(tmp_path: Path, quadrant: str) -> None:
    """An interior diagonal crease must spike crease_peak & defect_area_pct in the right quadrant."""
    ref = make_mint_card()
    creased = add_diagonal_crease(ref, quadrant=quadrant)

    ref_p = tmp_path / "ref.jpg"
    clean_p = tmp_path / "clean.jpg"
    crease_p = tmp_path / f"crease_{quadrant}.jpg"
    ref.save(ref_p, quality=95)
    ref.save(clean_p, quality=95)
    creased.save(crease_p, quality=95)

    base = cv_diff.process_pair(_make_pair_entry("clean", ref_p, clean_p), tmp_path / "out_clean")
    rec = cv_diff.process_pair(_make_pair_entry(f"crease_{quadrant}", ref_p, crease_p), tmp_path / "out_crease")

    surf_base = base["cv_metrics"]["surface"]
    surf = rec["cv_metrics"]["surface"]

    assert rec["alignment_ok"] is True
    assert surf["crease_peak"] > 0.20
    assert surf["crease_peak"] > surf_base["crease_peak"] + 0.15
    assert surf["defect_area_pct"] > 0.4
    assert surf["defect_area_pct"] > surf_base["defect_area_pct"] + 0.3
    assert surf["worst_quadrant"] == quadrant


def test_edge_chip_spikes_exact_edge(tmp_path: Path) -> None:
    """Localized chipping on an 8% edge strip must spike that edge's wear score."""
    ref = make_mint_card()
    chipped = add_edge_chip(ref, edge="left")

    ref_p = tmp_path / "ref.jpg"
    tgt_p = tmp_path / "chip_left.jpg"
    ref.save(ref_p, quality=95)
    chipped.save(tgt_p, quality=95)

    rec = cv_diff.process_pair(_make_pair_entry("chip_left", ref_p, tgt_p), tmp_path / "out")
    edges = rec["cv_metrics"]["edges"]

    assert rec["alignment_ok"] is True
    assert edges["left"] > 0.20
    assert max(edges["top"], edges["bottom"], edges["right"]) < 0.06
    assert edges["left"] > max(edges["top"], edges["bottom"], edges["right"]) * 4.0


def test_translation_and_scale_alignment_recovery(tmp_path: Path) -> None:
    """FFT phase correlation + scale search must align a shifted & scaled target card."""
    ref = make_mint_card()
    ref_arr = np.asarray(ref, dtype=np.float32)

    # Synthesize target shifted by (+11, -15) and scaled by 0.98 (so alignment needs scale ~1.02, dx ~-11, dy ~+15)
    shifted_arr, _ = cv_diff.warp_scale_translate(ref_arr, scale=0.98, dx=11.0, dy=-15.0)
    tgt = Image.fromarray(np.clip(np.rint(shifted_arr), 0, 255).astype(np.uint8), mode="RGB")

    ref_p = tmp_path / "ref.jpg"
    tgt_p = tmp_path / "shifted.jpg"
    ref.save(ref_p, quality=95)
    tgt.save(tgt_p, quality=95)

    rec = cv_diff.process_pair(_make_pair_entry("shifted", ref_p, tgt_p), tmp_path / "out")
    m = rec["cv_metrics"]

    assert rec["alignment_ok"] is True
    assert m["alignment_corr"] >= 0.85
    assert abs(m["shift_dx"] - (-11.0)) <= 2.5
    assert abs(m["shift_dy"] - 15.0) <= 2.5
    assert abs(m["scale"] - 1.02) <= 0.015
    assert m["surface"]["interior_ssim"] > 0.90


def test_mismatched_card_sets_alignment_ok_false(tmp_path: Path) -> None:
    """Different cards must fail the alignment correlation threshold."""
    ref = make_mint_card()
    other = make_different_card()

    ref_p = tmp_path / "ref.jpg"
    other_p = tmp_path / "other.jpg"
    ref.save(ref_p, quality=95)
    other.save(other_p, quality=95)

    rec = cv_diff.process_pair(_make_pair_entry("mismatch", ref_p, other_p), tmp_path / "out", min_corr=0.35)
    assert rec["alignment_ok"] is False
    assert rec["cv_metrics"]["alignment_corr"] < 0.35


def test_centering_estimation_on_centered_and_offcenter_cards() -> None:
    """Border-profile centering must accurately estimate L/R and T/B ratios."""
    centered = make_mint_card(border_l=44, border_r=44, border_t=56, border_b=56)
    offcenter = make_mint_card(border_l=66, border_r=26, border_t=76, border_b=38)

    ref_lr, ref_tb = cv_diff.estimate_centering(centered)
    tgt_lr, tgt_tb = cv_diff.estimate_centering(offcenter)

    def _parse(s: str) -> tuple[int, int]:
        a, b = s.split("/")
        ia, ib = int(a), int(b)
        assert ia + ib == 100
        return ia, ib

    rl, _ = _parse(ref_lr)
    rt, _ = _parse(ref_tb)
    tl, _ = _parse(tgt_lr)
    tt, _ = _parse(tgt_tb)

    assert abs(rl - 50) <= 3
    assert abs(rt - 50) <= 3
    # Expected ~ 66 / 92 = 72/28 and 76 / 114 = 67/33
    assert abs(tl - 72) <= 5
    assert abs(tt - 67) <= 5


def test_slab_stripping_portrait_and_landscape(tmp_path: Path) -> None:
    """Portrait and landscape PSA slabs must be cleanly stripped and aligned."""
    # Portrait slab pair
    p_ref_card = make_mint_card(640, 896)
    p_tgt_card = add_rounded_corner(p_ref_card, corner="bl", radius=36)
    p_ref_slab = wrap_in_psa_slab(p_ref_card, landscape=False)
    p_tgt_slab = wrap_in_psa_slab(p_tgt_card, landscape=False)

    p_ref_p = tmp_path / "p_ref_slab.jpg"
    p_tgt_p = tmp_path / "p_tgt_slab.jpg"
    p_ref_slab.save(p_ref_p, quality=95)
    p_tgt_slab.save(p_tgt_p, quality=95)

    p_rec = cv_diff.process_pair(
        _make_pair_entry("portrait_slab", p_ref_p, p_tgt_p, already_cropped=False),
        tmp_path / "out_p",
    )
    assert p_rec["alignment_ok"] is True
    assert p_rec["cv_metrics"]["alignment_corr"] >= 0.80
    assert p_rec["cv_metrics"]["corners"]["bl"] > 0.20

    # Landscape slab pair
    l_ref_card = make_mint_card(896, 640, border_l=56, border_r=56, border_t=44, border_b=44)
    l_tgt_card = apply_brightness_exposure_shift(l_ref_card, gain=1.15, bias=18.0)
    l_ref_slab = wrap_in_psa_slab(l_ref_card, landscape=True, flip_on_right=True)
    l_tgt_slab = wrap_in_psa_slab(l_tgt_card, landscape=True, flip_on_right=True)

    l_ref_p = tmp_path / "l_ref_slab.jpg"
    l_tgt_p = tmp_path / "l_tgt_slab.jpg"
    l_ref_slab.save(l_ref_p, quality=95)
    l_tgt_slab.save(l_tgt_p, quality=95)

    l_rec = cv_diff.process_pair(
        _make_pair_entry("landscape_slab", l_ref_p, l_tgt_p, already_cropped=False),
        tmp_path / "out_l",
    )
    assert l_rec["alignment_ok"] is True
    with Image.open(l_rec["artifacts"]["ref_aligned"]) as im:
        assert im.size == (896, 640)


def test_cli_end_to_end_artifacts_schema_and_resume(tmp_path: Path) -> None:
    """CLI must write cv_diffs.jsonl with exact schema, readable PNG/JPG artifacts, and support --skip-existing."""
    ref = make_mint_card()
    tgt1 = add_rounded_corner(add_diagonal_crease(ref, quadrant="tr"), corner="tl", radius=32)
    tgt2 = add_edge_chip(apply_brightness_exposure_shift(ref, gain=1.12, bias=15.0), edge="right")

    ref_p = tmp_path / "ref.jpg"
    tgt1_p = tmp_path / "tgt1.jpg"
    tgt2_p = tmp_path / "tgt2.jpg"
    ref.save(ref_p, quality=95)
    tgt1.save(tgt1_p, quality=95)
    tgt2.save(tgt2_p, quality=95)

    pairs_jsonl = tmp_path / "comparison_pairs.jsonl"
    pairs = [
        _make_pair_entry("pair_001", ref_p, tgt1_p, already_cropped=True, ref_grade=10, tgt_grade=5),
        _make_pair_entry("pair_002", ref_p, tgt2_p, already_cropped=True, ref_grade=9, tgt_grade=7),
    ]
    pairs_jsonl.write_text("\n".join(json.dumps(p) for p in pairs) + "\n", encoding="utf-8")

    out_dir = tmp_path / "cv_out"
    rc = cv_diff.main(
        [
            "--pairs",
            str(pairs_jsonl),
            "--out-dir",
            str(out_dir),
            "--workers",
            "2",
            "--min-corr",
            "0.35",
            "--skip-existing",
        ]
    )
    assert rc == 0

    diffs_path = out_dir / "cv_diffs.jsonl"
    assert diffs_path.is_file()
    rows = [json.loads(line) for line in diffs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 2

    required_top_keys = {
        "pair_id",
        "card_key",
        "split",
        "pair_type",
        "grade_delta",
        "ref",
        "target",
        "alignment_ok",
        "cv_metrics",
        "artifacts",
    }
    for row in rows:
        assert required_top_keys.issubset(row.keys())
        assert row["alignment_ok"] is True

        m = row["cv_metrics"]
        assert {"alignment_corr", "shift_dx", "shift_dy", "corners", "edges", "surface", "centering"}.issubset(m.keys())
        assert {"tl", "tr", "bl", "br", "mean_wear"}.issubset(m["corners"].keys())
        assert {"top", "bottom", "left", "right", "mean_wear"}.issubset(m["edges"].keys())
        assert {"interior_ssim", "crease_peak", "defect_area_pct", "worst_quadrant"}.issubset(m["surface"].keys())
        assert {"target_lr", "target_tb", "ref_lr", "ref_tb"}.issubset(m["centering"].keys())
        assert m["surface"]["worst_quadrant"] in ("tl", "tr", "bl", "br")

        arts = row["artifacts"]
        assert set(arts.keys()) == {"ref_aligned", "target_aligned", "sheet_png", "corners_png"}
        for key, path_str in arts.items():
            p = Path(path_str)
            assert p.is_file(), f"Missing artifact {key}: {path_str}"
            with Image.open(p) as im:
                im.load()
                w, h = im.size
                assert w >= 640 and h >= 400
                if key == "sheet_png":
                    assert p.name == "comparison_sheet.png"
                    assert w > 1900  # 3 panels side-by-side
                elif key == "corners_png":
                    assert p.name == "corners_sheet.png"
                    assert w > 1000  # 2x2 grid of side-by-side Ref|Target loupes

    # Re-run with --skip-existing: must skip both existing pair_ids and NOT duplicate rows
    stats = cv_diff.run_batch(pairs_jsonl, out_dir, workers=2, skip_existing=True)
    assert stats["skipped_existing"] == 2
    assert stats["processed"] == 0
    rows_after = [json.loads(line) for line in diffs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows_after) == 2


def test_header_truncation_prevents_badge_overlap_and_right_clip() -> None:
    """Long titles/pair_ids must truncate cleanly with >=24px gap before the status badge and no right-edge clip."""
    ref_u8 = np.asarray(make_mint_card(), dtype=np.uint8)
    defect_map = np.zeros(ref_u8.shape[:2], dtype=np.float32)
    metrics = {
        "alignment_corr": 0.964,
        "shift_dx": 0.5,
        "shift_dy": -0.5,
        "scale": 1.0,
        "corners": {"tl": 0.02, "tr": 0.03, "bl": 0.01, "br": 0.04, "mean_wear": 0.025},
        "edges": {"top": 0.01, "bottom": 0.02, "left": 0.01, "right": 0.02, "mean_wear": 0.015},
        "surface": {"interior_ssim": 0.985, "crease_peak": 0.03, "defect_area_pct": 0.1, "worst_quadrant": "tl"},
        "centering": {"target_lr": "52/48", "target_tb": "50/50", "ref_lr": "50/50", "ref_tb": "50/50"},
    }

    cases = [
        (
            "pair_001_long_title",
            "1956 Topps #135 Mickey Mantle Gray Back New York Yankees Hall of Fame Vintage Baseball Card "
            "Extremely Long Auction Listing Title That Would Otherwise Collide With The Right Alignment Status Badge",
        ),
        (
            "pair_" + "very_long_identifier_" * 14,
            "1956 Topps #135 Mickey Mantle",
        ),
    ]

    bg = np.array([22, 24, 30], dtype=np.int16)
    for pair_id, long_title in cases:
        pair = {
            "pair_id": pair_id,
            "card_key": "1956_topps_135_mantle",
            "grade_delta": 4,
            "ref": {"grade": 10, "title": long_title},
            "target": {"grade": 6, "title": long_title},
        }
        sheet = cv_diff.render_comparison_sheet(ref_u8, ref_u8, defect_map, pair, True, metrics)
        arr = np.asarray(sheet, dtype=np.int16)
        # Top title row occupies y in [8, 38] (line2 starts at y=44)
        band = arr[8:38, :, :]
        diff = np.abs(band - bg[None, None, :]).max(axis=2)
        # Left title is neutral white (240, 242, 248); right green badge (100, 225, 130) always has R <= 100
        title_core_cols = np.where((band[..., 0] > 120).any(axis=0))[0]
        badge_core_cols = np.where(((band[..., 1] - band[..., 0]) > 40).any(axis=0))[0]

        assert title_core_cols.size > 0, "Expected rendered left title pixels"
        assert badge_core_cols.size > 0, "Expected rendered right status badge pixels"
        assert int(title_core_cols[-1]) < int(badge_core_cols[0]), "Left title collided with right status badge"

        # Measure true empty background gap (including anti-aliased edge pixels) between title and badge
        ink_cols = np.where((diff > 4).any(axis=0))[0]
        mid_start = int(title_core_cols[-1])
        mid_end = int(badge_core_cols[0])
        is_bg_col = ~(diff > 4).any(axis=0)
        best_gap = 0
        cur_gap = 0
        for is_bg in is_bg_col[mid_start : mid_end + 1]:
            if is_bg:
                cur_gap += 1
                if cur_gap > best_gap:
                    best_gap = cur_gap
            else:
                cur_gap = 0
        assert best_gap >= 24, f"Expected >=24px clear gap between title and badge, got {best_gap}px"
        # Badge must stay cleanly inside right padding (never clipped at right edge)
        assert int(ink_cols[-1]) <= sheet.width - 16

        # Corners sheet header must also never clip off the right edge
        corners_sheet = cv_diff.render_corners_sheet(ref_u8, ref_u8, pair, metrics)
        c_arr = np.asarray(corners_sheet, dtype=np.int16)
        c_band = c_arr[8:38, :, :]
        c_diff = np.abs(c_band - bg[None, None, :]).max(axis=2)
        hdr_cols = np.where((c_diff > 4).any(axis=0))[0]
        assert hdr_cols.size > 0
        assert int(hdr_cols[-1]) <= corners_sheet.width - 16
