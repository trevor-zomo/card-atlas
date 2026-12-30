"""Orientation of clipped scans and independent checks on low-contrast and unevenly lit artwork.

All tests are synthetic and offline, with scanner hardware and external reader/grader
hooks explicitly stubbed.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    defect_evidence,
    duplicates,
    grader,
    identify,
    partial_artwork,
    rescan_center,
    scan_backing,
    scans,
)
from card_grading.app_settings import ApiError, Job, read_catalogue, write_catalogue
from test_asymmetric_crossed import (
    _apply_wb,
    _checklist_face,
    _jpeg_roundtrip,
    _keep_bottom,
    _sub_rms_pastel_pair,
    _vibrant_card,
    _write_photo_pair,
)
from test_crossed_overlap_evidence import (
    _equal_luma_checklist,
    _ortho_bars_card,
    _rot,
    _smooth_luma_chroma_card,
)
from test_partial_turn_evidence import _l_shaped_card


@pytest.fixture(autouse=True)
def _block_hardware_and_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware or external call in an offline orientation test")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _gamma(image: Image.Image, gamma: float) -> Image.Image:
    arr = np.clip((np.asarray(image, dtype=np.float32) / 255.0) ** gamma * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _lamp_ramp(image: Image.Image, rx: float = 25.0, ry: float = 20.0) -> Image.Image:
    h, w = image.height, image.width
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    delta = rx * (xx / w - 0.5) + ry * (yy / h - 0.5)
    arr = np.clip(np.asarray(image, dtype=np.float32) + delta[..., None], 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _double_l_card() -> Image.Image:
    """Adversarial L-frame whose 550px bottom clip matches at 90 deg in both directions on stretched fast path."""
    img = np.full((1050, 750, 3), (240, 235, 220), dtype=np.uint8)
    cv2.rectangle(img, (180, 180), (320, 960), (50, 60, 80), -1)
    cv2.rectangle(img, (180, 660), (680, 800), (50, 60, 80), -1)
    cv2.putText(img, "ADV81", (360, 540), cv2.FONT_HERSHEY_DUPLEX, 1.5, (50, 60, 80), 4)
    return Image.fromarray(img)


def _e2e_attempt(
    root: Path,
    name: str,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    edges: dict[str, str] | None = None,
    dpi: int | None = None,
) -> dict:
    lib = root / name / "lib"
    (lib / "images/Box1").mkdir(parents=True)
    files = {
        "images/Box1/c1_f.jpg": pass_a[0],
        "images/Box1/c1_b.jpg": pass_a[1],
        "images/Box1/c2_f.jpg": pass_b[0],
        "images/Box1/c2_b.jpg": pass_b[1],
    }
    for rel, im in files.items():
        cp = im.copy()
        if edges and rel in edges:
            scans.mark_edge(cp, edges[rel])
        kw: dict = {"quality": 95, "comment": cp.info.get("comment", b"")}
        if dpi:
            kw["dpi"] = (dpi, dpi)
        cp.save(lib / rel, **kw)
    code = "1981-TOPPS-10-DOE"
    rows = [
        dict(
            card_id="c1",
            batch="Box1",
            card_code=code,
            player="JOHN DOE",
            front_file="images/Box1/c1_f.jpg",
            back_file="images/Box1/c1_b.jpg",
            capture_source="photo",
            scanned_at="2026-01-01",
            second_look="",
        ),
        dict(
            card_id="c2",
            batch="Box1",
            card_code=code,
            player="JOHN DOE",
            front_file="images/Box1/c2_f.jpg",
            back_file="images/Box1/c2_b.jpg",
            capture_source="photo",
            scanned_at="2026-01-02",
            second_look=duplicates.SECOND_LOOK_REVIEW,
            rescan_target="c1",
            rescan_stamp="2026-01-01",
            rescan_code=code,
        ),
    ]
    write_catalogue(lib, list(rows[0]), rows)
    rows = read_catalogue(lib)[1]
    before = [r.copy() for r in rows]
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        gd = rescan_center.group_disagreement(lib, rows)
        measured = app_cards.measured_row(lib, rows[0], (rows[1],)).get(scan_backing.COLUMN)
        try:
            res = rescan_center.resolve(
                api,
                dict(
                    card_id="c2",
                    target_id="c1",
                    decision="link",
                    code=code,
                    stamp="2026-01-02",
                    target_stamp="2026-01-01",
                ),
            )
            return dict(panel=panel, gd=gd, measured=measured, linked=res["linked"], status=200)
        except ApiError as exc:
            assert read_catalogue(lib)[1] == before
            return dict(panel=panel, gd=gd, measured=measured, linked=False, status=int(exc.status))


# A long-side cut can change the longer axis without changing the print orientation.


@pytest.mark.parametrize("height", [535, 540, 550, 560, 570, 575])
@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_l_shaped_past_square_axis_flip_resolves_true_turn_symmetrically(height, turn):
    lc = _l_shaped_card()
    clipped = _keep_bottom(lc, height)
    rotated = scans.rotated_card(clipped, turn * 90)
    assert defect_evidence.artwork_registration(lc, rotated) == (turn, False)
    assert defect_evidence.artwork_registration(rotated, lc) == ((-turn) % 4, False)
    assert defect_evidence.artwork_turns(lc, rotated, fragments=False) is None
    assert defect_evidence.artwork_turns(rotated, lc, fragments=False) is None


def test_l_shaped_550_preserves_feed_edge_and_links_symmetrically_e2e(tmp_path):
    lc = _l_shaped_card()
    bv = _vibrant_card(2, warm=False)
    c550 = _keep_bottom(lc, 550)
    scans.mark_edge(c550, "top")
    for turn in (0, 1, 2, 3):
        turned = scans.rotated_card(c550, turn * 90)
        restored = app_cards._same_way_up(lc, turned)
        assert restored.size == (750, 550)
        assert restored.tobytes() == c550.tobytes()
        assert scans.feed_edge(restored) == "top"
        assert defect_evidence.align(lc, turned, 300, 300, set()) is None

    edges = {f"images/Box1/c{i}_{s}.jpg": "top" for i in (1, 2) for s in ("f", "b")}
    fwd = _e2e_attempt(tmp_path, "lc550_fwd", (lc, bv), (_keep_bottom(lc, 550), bv), edges=edges, dpi=300)
    rev = _e2e_attempt(tmp_path, "lc550_rev", (_keep_bottom(lc, 550), bv), (lc, bv), edges=edges, dpi=300)
    assert fwd["status"] == 200 and fwd["linked"] is True and not fwd["panel"].get("unaligned")
    assert rev["status"] == 200 and rev["linked"] is True and not rev["panel"].get("unaligned")


def test_adversarial_double_l_mixed_dpi_and_straddling_square_avoid_wrong_turn():
    adv = _double_l_card()
    c550 = _keep_bottom(adv, 550)
    for turn in (0, 1, 2, 3):
        rot = scans.rotated_card(c550, turn * 90)
        assert defect_evidence.artwork_registration(adv, rot) == (turn, False)
        assert defect_evidence.artwork_registration(rot, adv) == ((-turn) % 4, False)
        # Even with fragments=False, cross-axis competition must hold rather than return a wrong 90-deg turn.
        assert defect_evidence.artwork_registration(adv, rot, fragments=False) == (None, True)
        assert defect_evidence.artwork_registration(rot, adv, fragments=False) == (None, True)

    lc = _l_shaped_card()
    lc_hi = lc.resize((1500, 2100), Image.Resampling.BICUBIC)
    lc550 = _keep_bottom(lc, 550)
    assert defect_evidence.artwork_registration(lc_hi, lc550) == (0, False)
    assert defect_evidence.artwork_registration(lc550, lc_hi) == (0, False)

    # Two clips straddling square with nearly identical min/max aspect ratios (750/950 vs 600/750).
    c950, c600 = _keep_bottom(lc, 950), _keep_bottom(lc, 600)
    assert defect_evidence.artwork_registration(c950, c600) == (0, False)
    assert defect_evidence.artwork_registration(c600, c950) == (0, False)


@pytest.mark.parametrize("height", [455, 500, 520])
def test_sub_50pct_slivers_stay_held_in_both_orders_direct_and_e2e(tmp_path, height):
    lc = _l_shaped_card()
    adv = _double_l_card()
    bv = _vibrant_card(2, warm=False)
    for card in (lc, adv):
        sliver = _keep_bottom(card, height)
        for turn in (0, 1, 2, 3):
            rot = scans.rotated_card(sliver, turn * 90)
            assert partial_artwork.fragment_turns(card, rot) is None
            assert partial_artwork.fragment_turns(rot, card) is None
            assert defect_evidence.artwork_registration(card, rot) == (None, True)
            assert defect_evidence.artwork_registration(rot, card) == (None, True)

    if height == 520:
        c520 = _keep_bottom(lc, 520)
        fwd = _e2e_attempt(tmp_path, "sliver520_fwd", (lc, bv), (c520, bv))
        rev = _e2e_attempt(tmp_path, "sliver520_rev", (c520, bv), (lc, bv))
        assert fwd["status"] == 409 and fwd["panel"].get("unaligned") == ["front"]
        assert rev["status"] == 409 and rev["panel"].get("unaligned") == ["front"]

    # Sub-50% width sliver (360/750 = 48%) stays symmetrically held.
    w_sliver = lc.crop((390, 0, 750, 1050))
    assert defect_evidence.artwork_registration(lc, w_sliver) == (None, True)
    assert defect_evidence.artwork_registration(w_sliver, lc) == (None, True)


# The matching area must contain enough corroborating detail under a lighting change.


@pytest.mark.parametrize("height", [750, 640])
def test_achromatic_gamma_and_linear_lamp_ramp_recover_symmetrically(tmp_path, height):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    s101 = _checklist_face("101")
    for name, ref, cand in (
        ("gam080_fv", fv, _keep_bottom(_gamma(fv, 0.80), height)),
        ("gam125_fv", fv, _keep_bottom(_gamma(fv, 1.25), height)),
        ("gam080_s101", s101, _keep_bottom(_gamma(s101, 0.80), height)),
        ("ramp_fv", fv, _keep_bottom(_lamp_ramp(fv, 25.0, 20.0), height)),
        ("ramp_bv", bv, _keep_bottom(_lamp_ramp(bv, -25.0, 20.0), height)),
        ("ramp_s101", s101, _keep_bottom(_lamp_ramp(s101, 25.0, -20.0), height)),
    ):
        for turn in (0, 1, 2, 3):
            rot = scans.rotated_card(cand, turn * 90)
            assert defect_evidence.artwork_registration(ref, rot) == (turn, False), (name, height, turn)
            assert defect_evidence.artwork_registration(rot, ref) == ((-turn) % 4, False), (name, height, turn)

    if height == 750:
        for tag, mod in (("gam080", _gamma(fv, 0.80)), ("ramp", _lamp_ramp(fv, 25.0, 20.0))):
            fwd = _e2e_attempt(tmp_path, f"{tag}_fwd", (fv, bv), (_keep_bottom(mod, 750), bv))
            rev = _e2e_attempt(tmp_path, f"{tag}_rev", (_keep_bottom(mod, 750), bv), (fv, bv))
            assert fwd["status"] == 200 and fwd["linked"] is True
            assert rev["status"] == 200 and rev["linked"] is True


def test_clean_sub_rms_pastel_18_recovers_symmetrically_without_authority(tmp_path):
    pf, pb = _sub_rms_pastel_pair(18)
    for face in (pf, pb):
        for height in (750, 640):
            clip = _keep_bottom(face, height)
            for turn in (0, 1, 2, 3):
                rot = scans.rotated_card(clip, turn * 90)
                assert defect_evidence.artwork_registration(face, rot) == (turn, False)
                assert defect_evidence.artwork_registration(rot, face) == ((-turn) % 4, False)
            # Non-authority: fragments=False and align strictly refuse partial pastel clips.
            rot90 = scans.rotated_card(clip, 90)
            assert partial_artwork.fragment_turns(face, rot90) == 1
            assert partial_artwork.fragment_turns(rot90, face) == 3
            assert defect_evidence.artwork_turns(face, rot90, fragments=False) is None
            assert defect_evidence.align(face, rot90, 300, 300, set()) is None

    # JPEG q95, mild WB (1.04/0.96), and mild opposing skew (+-3 deg) recover cleanly.
    for cand in (
        _jpeg_roundtrip(_keep_bottom(pf, 750), 95),
        _apply_wb(_keep_bottom(pf, 750), (1.04, 1.0, 0.96)),
    ):
        assert defect_evidence.artwork_registration(pf, cand) == (0, False)
        assert defect_evidence.artwork_registration(cand, pf) == (0, False)
    skew_a = _rot(pf, 3.0, (236, 232, 220))
    skew_b = _rot(_keep_bottom(pf, 640), -3.0, (236, 232, 220))
    assert defect_evidence.artwork_registration(skew_a, skew_b) == (0, False)
    assert defect_evidence.artwork_registration(skew_b, skew_a) == (0, False)

    # E2E manual link allowed in both orders, crossed pastel pair refused, join never auto-links.
    fwd = _e2e_attempt(tmp_path, "pastel_fwd", (pf, pb), (_keep_bottom(pf, 750), _keep_bottom(pb, 750)))
    rev = _e2e_attempt(tmp_path, "pastel_rev", (_keep_bottom(pf, 750), _keep_bottom(pb, 750)), (pf, pb))
    assert fwd["status"] == 200 and fwd["linked"] is True
    assert rev["status"] == 200 and rev["linked"] is True

    crossed_f = _e2e_attempt(tmp_path, "pastel_cross_f", (pf, pb), (_keep_bottom(pb, 750), _keep_bottom(pf, 750)))
    crossed_r = _e2e_attempt(tmp_path, "pastel_cross_r", (_keep_bottom(pb, 750), _keep_bottom(pf, 750)), (pf, pb))
    assert crossed_f["status"] == 409 and crossed_r["status"] == 409

    lib_j, rows_j = _write_photo_pair(
        tmp_path / "pastel_join", (pf, pb), (_keep_bottom(pf, 750), _keep_bottom(pb, 750))
    )
    rows_j[1]["second_look"] = duplicates.SECOND_LOOK_WAITING
    rows_j[1]["rescan_target"] = ""
    write_catalogue(lib_j, list(rows_j[0]), rows_j)
    with closing(app.CardApp(lib_j, "", "")) as api:
        rescan_center.join(api, Job("join", True))
        after = {r["card_id"]: r for r in read_catalogue(lib_j)[1]}
        assert duplicates.pending(after["c2"]) and after["c2"]["duplicate"] != duplicates.RESCAN


def test_880px_scuff_links_symmetrically_while_changed_digits_still_print_conflict(tmp_path):
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    s106, s186 = _checklist_face("106"), _checklist_face("186")
    bv = _vibrant_card(2, warm=False)
    scuff_arr = np.asarray(s101).copy()
    cv2.circle(scuff_arr, (502, 792), 10, (55, 58, 66), -1)
    scuff880 = _keep_bottom(Image.fromarray(scuff_arr), 880)

    # partial_artwork stays conservative on ink-colored spot over a digit; isotropic fast path is symmetric.
    assert partial_artwork.fragment_turns(s101, scuff880) is None
    assert partial_artwork.fragment_turns(scuff880, s101) is None
    for turn in (0, 1, 2, 3):
        rot = scans.rotated_card(scuff880, turn * 90)
        assert defect_evidence.artwork_registration(s101, rot) == (turn, False)
        assert defect_evidence.artwork_registration(rot, s101) == ((-turn) % 4, False)

    fwd = _e2e_attempt(tmp_path, "scuff880_fwd", (s101, bv), (scuff880, bv))
    rev = _e2e_attempt(tmp_path, "scuff880_rev", (scuff880, bv), (s101, bv))
    assert fwd["status"] == 200 and fwd["linked"] is True
    assert rev["status"] == 200 and rev["linked"] is True

    # Changed digits at 880px resolve orientation symmetrically and hit HTTP 409 print_conflict in BOTH orders.
    for tag, a_full, b_clip in (
        ("101_109", s109, _keep_bottom(s101, 880)),
        ("106_186", s186, _keep_bottom(s106, 880)),
    ):
        r_f = _e2e_attempt(tmp_path, f"pc_{tag}_f", (b_clip, _keep_bottom(bv, 880)), (a_full, bv))
        r_r = _e2e_attempt(tmp_path, f"pc_{tag}_r", (a_full, bv), (b_clip, _keep_bottom(bv, 880)))
        assert r_f["status"] == 409 and r_f["panel"].get("print_conflict") == ["front"]
        assert r_r["status"] == 409 and r_r["panel"].get("print_conflict") == ["front"]


# --- 3. Documented symmetric holds & adverse non-regression controls ---


def test_ambiguous_exposure_wb_and_scuff_remain_symmetric_holds_without_fast_path_leak(tmp_path):
    """Strong exposure gain/offset, heavy warm WB, and local dark scuffs overlap protected adverse regimes."""
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    gain072 = fv.point(lambda v: round(20 + v * 0.72))
    wb108 = _apply_wb(fv, (1.08, 1.0, 0.92), (8, 0, -8))
    scuff_arr = np.asarray(fv).copy()
    cv2.circle(scuff_arr, (375, 700), 12, (60, 60, 60), -1)
    scuff12 = Image.fromarray(scuff_arr)

    for tag, mod in (("gain072", gain072), ("wb108", wb108), ("scuff12", scuff12)):
        for height in (750, 640):
            clip = _keep_bottom(mod, height)
            assert partial_artwork.fragment_turns(fv, clip) is None
            assert partial_artwork.fragment_turns(clip, fv) is None
            assert defect_evidence.artwork_registration(fv, clip) == (None, True)
            assert defect_evidence.artwork_registration(clip, fv) == (None, True)
        rf = _e2e_attempt(tmp_path, f"hold_{tag}_f", (fv, bv), (_keep_bottom(mod, 750), bv))
        rr = _e2e_attempt(tmp_path, f"hold_{tag}_r", (_keep_bottom(mod, 750), bv), (fv, bv))
        assert rf["status"] == 409 and rr["status"] == 409
        assert rf["panel"].get("unaligned") == ["front"] and rr["panel"].get("unaligned") == ["front"]


def test_adverse_chromatic_extreme_recolored_and_low_contrast_controls_stay_held():
    fv = _vibrant_card(1, warm=True)
    pf, pb = _sub_rms_pastel_pair(18)
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    yy, xx = np.mgrid[0:1050, 0:750].astype(np.float32)

    # Chromatic gradient (warm top, cool bottom) must never be absorbed by achromatic lamp plane.
    cr = np.asarray(fv, dtype=np.float32).copy()
    cr[..., 0] += 25.0 * (yy / 1050.0 - 0.5)
    cr[..., 2] -= 25.0 * (yy / 1050.0 - 0.5)
    chroma_ramp = Image.fromarray(np.clip(cr, 0, 255).astype(np.uint8))

    # Per-channel gamma tint must never be absorbed by scalar achromatic gamma.
    pcg = np.asarray(fv, dtype=np.float32) / 255.0
    pcg[..., 0] = pcg[..., 0] ** 0.78
    pcg[..., 2] = pcg[..., 2] ** 1.25
    per_ch_gamma = Image.fromarray(np.clip(pcg * 255.0, 0, 255).astype(np.uint8))

    # Pastel equal-luma recolored block and erased block.
    pf_recol = np.asarray(pf).copy()
    pf_recol[700:920, 420:650] = (205, 224, 205)
    pf_erased = np.asarray(pf).copy()
    pf_erased[700:920, 420:650] = (236, 232, 220)

    # Blurred pastel, sinusoidal smooth field, low-amplitude white noise, smooth gradient, 1D bars.
    blur_pf = Image.fromarray(cv2.GaussianBlur(np.asarray(pf), (0, 0), 25.0))
    sine = np.clip(
        200.0 + (10.0 * np.sin(2 * np.pi * xx / 200.0) * np.sin(2 * np.pi * yy / 200.0))[..., None],
        0, 255,
    ).astype(np.uint8)
    sine_im = Image.fromarray(np.repeat(sine, 3, axis=2))
    noise5 = Image.fromarray(
        np.clip(180 + np.random.default_rng(11).normal(0, 5, (1050, 750, 3)), 0, 255).astype(np.uint8)
    )
    sl_f, _ = _smooth_luma_chroma_card()
    of, _ = _ortho_bars_card()

    # Mirror-symmetric and 4-fold 90-degree symmetric low-contrast pastel patterns must stay held.
    p_msym = np.full((1050, 750, 3), (236, 232, 220), dtype=np.uint8)
    p_col = (218, 214, 202)
    cv2.rectangle(p_msym, (80, 100), (670, 260), p_col, -1)
    cv2.circle(p_msym, (375, 580), 140, p_col, -1)
    cv2.rectangle(p_msym, (150, 780), (290, 960), p_col, -1)
    cv2.rectangle(p_msym, (460, 780), (600, 960), p_col, -1)
    p_msym_im = Image.fromarray(p_msym)

    p_q4 = np.full((750, 750, 3), (236, 232, 220), dtype=np.uint8)
    for x0, y0 in ((120, 120), (510, 120), (510, 510), (120, 510)):
        cv2.rectangle(p_q4, (x0, y0), (x0 + 120, y0 + 120), p_col, -1)
    cv2.circle(p_q4, (375, 375), 110, p_col, -1)
    p_q4_im = Image.fromarray(p_q4)

    held_pairs = [
        ("chroma_ramp_750", fv, _keep_bottom(chroma_ramp, 750)),
        ("chroma_ramp_640", fv, _keep_bottom(chroma_ramp, 640)),
        ("strong_ramp_pm55", fv, _keep_bottom(_lamp_ramp(fv, 55.0, 45.0), 750)),
        ("extreme_gamma_055", fv, _keep_bottom(_gamma(fv, 0.55), 750)),
        ("extreme_gamma_170", fv, _keep_bottom(_gamma(fv, 1.70), 750)),
        ("per_channel_gamma", fv, _keep_bottom(per_ch_gamma, 750)),
        ("sepia_parallel_640", fv, _apply_wb(_keep_bottom(fv, 640), (1.08, 0.98, 0.86))),
        ("extreme_dark_640", fv, _apply_wb(_keep_bottom(fv, 640), (1.0, 1.0, 1.0), (-30, -30, -30))),
        ("extreme_wb_640", fv, _apply_wb(_keep_bottom(fv, 640), (1.15, 1.0, 0.85))),
        ("changed_digit_640", s101, _keep_bottom(s109, 640)),
        ("changed_digit_750", s101, _keep_bottom(s109, 750)),
        ("changed_digit_780", s101, _keep_bottom(s109, 780)),
        ("pastel_cross_750", pf, _keep_bottom(pb, 750)),
        ("pastel_cross_640", pf, _keep_bottom(pb, 640)),
        ("pastel_recolor_block", pf, _keep_bottom(Image.fromarray(pf_recol), 750)),
        ("pastel_erased_block", pf, _keep_bottom(Image.fromarray(pf_erased), 750)),
        ("pastel_sliver_520", pf, _keep_bottom(pf, 520)),
        ("pastel_sliver_48w", pf, pf.crop((390, 0, 750, 1050))),
        ("pastel_mirror_lr", pf, ImageOps.mirror(_keep_bottom(pf, 750))),
        ("pastel_stretch_5pct", pf, _keep_bottom(pf, 640).resize((750, 608))),
        ("pastel_rot_15deg", pf, _keep_bottom(pf, 640).rotate(15, fillcolor=(236, 232, 220))),
        ("pastel_sepia", pf, _apply_wb(_keep_bottom(pf, 750), (1.08, 0.98, 0.86))),
        ("pastel_extreme_dark", pf, _apply_wb(_keep_bottom(pf, 750), (1.0, 1.0, 1.0), (-30, -30, -30))),
        ("pastel_mirror_sym", p_msym_im, _keep_bottom(p_msym_im, 750)),
        ("pastel_q4_sym", p_q4_im, p_q4_im),
        ("blurred_pastel", blur_pf, _keep_bottom(blur_pf, 750)),
        ("smooth_sine", sine_im, _keep_bottom(sine_im, 750)),
        ("low_amp_noise", noise5, _keep_bottom(noise5, 750)),
        ("smooth_luma", sl_f, _keep_bottom(sl_f, 640)),
        ("ortho_bars", of, _keep_bottom(of, 640)),
    ]
    for name, a, b in held_pairs:
        assert partial_artwork.fragment_turns(a, b) is None, f"{name} fwd"
        assert partial_artwork.fragment_turns(b, a) is None, f"{name} rev"
        if name not in ("blurred_pastel", "smooth_sine", "low_amp_noise"):
            assert defect_evidence.artwork_registration(a, b) == (None, True), f"{name} reg fwd"
            assert defect_evidence.artwork_registration(b, a) == (None, True), f"{name} reg rev"

    # Equal-luma checklist continues to abstain cleanly (None, False) in both orders.
    ec = _equal_luma_checklist("111")
    assert defect_evidence.artwork_registration(ec, _keep_bottom(ec, 750)) == (None, False)
    assert defect_evidence.artwork_registration(_keep_bottom(ec, 750), ec) == (None, False)
