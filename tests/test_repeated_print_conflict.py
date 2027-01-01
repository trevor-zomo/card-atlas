"""Targeted tests for corroborated isolated printed-glyph conflict detection (C82).

All tests are synthetic and offline with scanner hardware and external services stubbed.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageFilter

from card_grading import (
    app,
    app_cards,
    capture,
    defect_evidence,
    duplicates,
    evidence_checks,
    grader,
    identify,
    rescan_center,
    rescan_print,
    scan_backing,
    scans,
)
from card_grading.app_settings import ApiError, read_catalogue
from test_asymmetric_crossed import (
    CREAM_RGB,
    _apply_wb,
    _checklist_face,
    _jpeg_roundtrip,
    _keep_bottom,
    _tight_crop,
    _vibrant_card,
    _write_photo_pair,
)
from test_rescan_print import _stat_card

_ALL_NINE_PAIRS = (
    (1050, 1050),
    (880, 1050),
    (640, 640),
    (600, 600),
    (1050, 930),
    (1050, 880),
    (750, 750),
    (640, 1050),
    (1050, 640),
)
_PREVIOUSLY_LEAKED = ((1050, 1050), (880, 1050), (640, 640), (600, 600))


@pytest.fixture(autouse=True)
def _block_hardware_and_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware or external call during offline print-conflict test")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _dark_badge_card(num: str) -> Image.Image:
    """Cream checklist with a dark top banner and compact dark badge holding light text."""
    img = np.asarray(_checklist_face("101")).copy()
    cv2.rectangle(img, (85, 100), (665, 245), (50, 55, 65), -1)
    cv2.putText(img, "195 910 819", (105, 195), cv2.FONT_HERSHEY_DUPLEX, 1.5, CREAM_RGB, 3)
    cv2.rectangle(img, (410, 825), (580, 880), (45, 50, 60), -1)
    cv2.putText(img, num, (435, 867), cv2.FONT_HERSHEY_DUPLEX, 1.5, CREAM_RGB, 3)
    return Image.fromarray(img)


def _letter_card(ch: str) -> Image.Image:
    rng = np.random.default_rng(9)
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(img, (40, 45), (710, 1005), (45, 50, 60), 13)
    letters = list("ABCDEFGHJKLMNPQRST")
    for row in range(11):
        word = " ".join("".join(rng.choice(letters, 3)) for _ in range(4))
        if row == 8:
            word = word[:-1] + ch
        cv2.putText(img, word, (98, 220 + 62 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, (45, 50, 60), 3)
    return Image.fromarray(img)


def _binary_high_contrast(im: Image.Image) -> Image.Image:
    return Image.fromarray(np.where(np.asarray(im.convert("L")) < 128, 0, 255).astype(np.uint8))


def _add_noise(im: Image.Image, rng: np.random.Generator, sd: float) -> Image.Image:
    arr = np.asarray(im, dtype=np.float32)
    return Image.fromarray(np.clip(arr + rng.normal(0, sd, arr.shape), 0, 255).astype(np.uint8))


def _low_contrast(im: Image.Image, delta: float) -> Image.Image:
    arr = 185.0 + (np.asarray(im, dtype=np.float32) - 240.0) * (delta / 190.0)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _gamma(im: Image.Image, g: float) -> Image.Image:
    arr = np.clip((np.asarray(im, dtype=np.float32) / 255.0) ** g * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _assert_e2e_blocked(
    root: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    expect_print_conflict: bool = False,
) -> None:
    lib, rows = _write_photo_pair(root, pass_a, pass_b)
    before = read_catalogue(lib)[1]
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        if expect_print_conflict:
            assert panel.get("print_conflict") == ["front"], f"Expected print_conflict hold, got {panel}"
        else:
            assert panel.get("print_conflict") or panel.get("unaligned"), f"Expected hold, got {panel}"
        assert rescan_center.group_disagreement(lib, rows) in ("print", "alignment")
        with pytest.raises(ApiError) as exc:
            rescan_center.resolve(
                api,
                dict(
                    card_id="c2",
                    target_id="c1",
                    decision="link",
                    code="1981-TOPPS-10-DOE",
                    stamp="2026-01-02",
                    target_stamp="2026-01-01",
                ),
            )
        assert exc.value.status == 409
        assert read_catalogue(lib)[1] == before
        measured = app_cards.measured_row(lib, rows[0], (rows[1],))
        assert measured.get(scan_backing.COLUMN) in ("print", "alignment")
        linked = [rows[0].copy(), rows[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""}]
        assert evidence_checks.holds(lib, linked, grading=True).get("c1") in ("print", "alignment")


def _assert_e2e_allowed(
    root: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, rows = _write_photo_pair(root, pass_a, pass_b)
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned") and not panel.get("print_conflict"), f"Unexpected hold: {panel}"
        assert rescan_center.group_disagreement(lib, rows) == ""
        res = rescan_center.resolve(
            api,
            dict(
                card_id="c2",
                target_id="c1",
                decision="link",
                code="1981-TOPPS-10-DOE",
                stamp="2026-01-02",
                target_stamp="2026-01-01",
            ),
        )
        assert res["linked"] is True


# --- 1. Exact failing checklist matrix across all 9 (h, k) pairs, both orders, and all turns ---


@pytest.mark.parametrize("h,k", _ALL_NINE_PAIRS)
def test_checklist_101_vs_109_blocked_all_nine_pairs_both_orders(tmp_path, h, k):
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    back = _vibrant_card(7, warm=True)
    fwd_leaked = (h, k) in _PREVIOUSLY_LEAKED
    _assert_e2e_blocked(
        tmp_path / f"fwd_{h}_{k}",
        (_keep_bottom(s101, h), _keep_bottom(back, h)),
        (_keep_bottom(s109, k), _keep_bottom(back, k)),
        expect_print_conflict=fwd_leaked,
    )
    _assert_e2e_blocked(
        tmp_path / f"rev_{k}_{h}",
        (_keep_bottom(s109, k), _keep_bottom(back, k)),
        (_keep_bottom(s101, h), _keep_bottom(back, h)),
        expect_print_conflict=(k, h) in _PREVIOUSLY_LEAKED,
    )


@pytest.mark.parametrize("h,k", [(1050, 1050), (880, 1050), (1050, 880), (640, 640), (600, 600)])
def test_checklist_101_vs_109_blocked_across_all_quarter_turns_and_orders(h, k):
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    for im_a, im_b in ((s101, s109), (s109, s101)):
        f1, f2 = _keep_bottom(im_a, h), _keep_bottom(im_b, k)
        for ra in (0, 1, 2, 3):
            a = scans.rotated_card(f1, ra * 90)
            for rb in (0, 1, 2, 3):
                b = scans.rotated_card(f2, rb * 90)
                turns, failed = defect_evidence.artwork_registration(a, b)
                if not failed and turns is not None:
                    aligned = scans.rotated_card(b, -90 * turns) if turns else b
                    assert rescan_print.conflicting_print(a, aligned) is True


def test_clipped_checklist_changed_interior_strokes_are_still_one_glyph(tmp_path):
    # The center of 0 / 8 leaves three small islands of strong differences
    # separated by real lower-contrast pixels from the same printed glyph.
    one, two = _checklist_face("106"), _checklist_face("186")
    back = _vibrant_card(7, warm=True)
    clipped = _keep_bottom(one, 880)
    _assert_e2e_blocked(tmp_path / "different", (clipped, _keep_bottom(back, 880)), (two, back),
                        expect_print_conflict=True)
    _assert_e2e_allowed(tmp_path / "same", (clipped, _keep_bottom(back, 880)), (one, back))
    for a, b in [(clipped, two), (_jpeg_roundtrip(clipped, 95), _jpeg_roundtrip(two, 95))]:
        assert rescan_print.print_disagreement(a, b) is True
        assert rescan_print.print_disagreement(b, a) is True


def test_direct_print_disagreement_turn_order_and_mode_invariance():
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    for h, k in _ALL_NINE_PAIRS:
        f1, f2 = _keep_bottom(s101, h), _keep_bottom(s109, k)
        assert rescan_print.print_disagreement(f1, f2) is True
        assert rescan_print.print_disagreement(f2, f1) is True
    # Quarter-turn invariance on native asymmetric pair (880, 1050)
    a880, b1050 = _keep_bottom(s101, 880), s109
    for turn in (0, 90, 180, 270):
        ra, rb = scans.rotated_card(a880, turn), scans.rotated_card(b1050, turn)
        assert rescan_print.print_disagreement(ra, rb) is True
        assert rescan_print.print_disagreement(rb, ra) is True
    # Non-RGB modes and input non-mutation
    for mode in ("RGBA", "L", "CMYK"):
        ma, mb = a880.convert(mode), b1050.convert(mode)
        snap = (ma.tobytes(), mb.tobytes())
        assert rescan_print.conflicting_print(ma, mb) is True
        assert (ma.tobytes(), mb.tobytes()) == snap


# --- 2. Corroborated isolated glyph variants (digits, letters, bright/dark inverted, high-contrast, drift) ---


def test_corroborated_isolated_glyph_variants_block_symmetrically():
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    yy, xx = np.mgrid[0:1050, 0:750].astype(np.float32)
    ramp = np.clip(
        np.asarray(s109, np.float32) + (30.0 * (xx / 750.0 - 0.5) + 20.0 * (yy / 1050.0 - 0.5))[..., None],
        0, 255,
    ).astype(np.uint8)
    rng = np.random.default_rng(123)
    noisy_a, noisy_b = _add_noise(s101, rng, 5.0), _add_noise(s109, rng, 5.0)
    inv101 = Image.fromarray(255 - np.asarray(s101))
    inv109 = Image.fromarray(255 - np.asarray(s109))

    cases = [
        ("0_vs_8", _checklist_face("100"), _checklist_face("108")),
        ("3_vs_8", _checklist_face("103"), _checklist_face("108")),
        ("5_vs_6", _checklist_face("105"), _checklist_face("106")),
        ("1_vs_7", _checklist_face("101"), _checklist_face("107")),
        ("middle_digit", _checklist_face("191"), s101),
        # Independently repeated glyphs on both cards corroborate both adjacent changes.
        ("adjacent_two_digits", s101, _checklist_face("189")),
        ("letters_E_vs_F", _letter_card("E"), _letter_card("F")),
        ("letters_C_vs_G", _letter_card("C"), _letter_card("G")),
        ("inverted_full", inv101, inv109),
        (
            "inverted_skew_jpg",
            inv101.rotate(4.0, fillcolor=(13, 19, 37)),
            _jpeg_roundtrip(inv109.rotate(-4.0, fillcolor=(13, 19, 37)), 75),
        ),
        ("compact_dark_badge", _dark_badge_card("101"), _dark_badge_card("109")),
        ("high_contrast_binary", _binary_high_contrast(s101), _binary_high_contrast(s109)),
        (
            "skew_wb_jpg75",
            s101.rotate(4.5, fillcolor=CREAM_RGB),
            _jpeg_roundtrip(_apply_wb(s109, (1.06, 1.0, 0.94), (6, 6, 6)), 75).rotate(-4.5, fillcolor=CREAM_RGB),
        ),
        ("lighting_ramp", s101, Image.fromarray(ramp)),
        ("exposure_gain", s101, s109.point(lambda v: 20 + v * 0.72)),
        ("gamma_075", s101, _gamma(s109, 0.75)),
        ("tight8_vs_640", _tight_crop(s101, 0.08), _keep_bottom(s109, 640)),
        ("mixed_600_vs_300", s101.resize((1500, 2100), Image.Resampling.BICUBIC), s109),
        ("small_320x448", s101.resize((320, 448)), s109.resize((320, 448))),
        ("sensor_noise_jpg75", _jpeg_roundtrip(noisy_a, 75), _jpeg_roundtrip(noisy_b, 75)),
    ]
    for name, a, b in cases:
        assert rescan_print.print_disagreement(a, b) is True, f"Missed conflict on {name} (fwd)"
        assert rescan_print.print_disagreement(b, a) is True, f"Missed conflict on {name} (rev)"


# --- 3. Genuine same-card controls (no false holds, rejection-only semantics preserved) ---


def test_genuine_same_card_controls_never_false_hold(tmp_path):
    s101 = _checklist_face("101")
    back = _vibrant_card(7, warm=True)
    # E2E genuine link approvals across all four previously-leaked geometries
    for h, k in _PREVIOUSLY_LEAKED:
        _assert_e2e_allowed(
            tmp_path / f"same_{h}_{k}",
            (_keep_bottom(s101, h), _keep_bottom(back, h)),
            (_keep_bottom(s101, k), _keep_bottom(back, k)),
        )
    # Rejection-only semantics: partial clips where base _print_mismatch abstains stay None (never False)
    assert rescan_print.print_disagreement(_keep_bottom(s101, 880), s101) is None
    assert rescan_print.print_disagreement(s101, _keep_bottom(s101, 880)) is None
    assert rescan_print.print_disagreement(_keep_bottom(s101, 640), s101) is None

    rng = np.random.default_rng(456)
    noisy1, noisy2 = _add_noise(s101, rng, 6.0), _add_noise(s101, rng, 6.0)
    hc = _binary_high_contrast(s101)
    inv = Image.fromarray(255 - np.asarray(s101))
    badge = _dark_badge_card("101")

    genuine_pairs = [
        ("jpg50", s101, _jpeg_roundtrip(s101, 50)),
        (
            "blur_jpg70_skew_wb",
            s101.rotate(4.5, fillcolor=CREAM_RGB),
            _jpeg_roundtrip(_apply_wb(s101, (1.08, 1.0, 0.92), (8, 0, -8)), 70)
            .rotate(-4.5, fillcolor=CREAM_RGB)
            .filter(ImageFilter.GaussianBlur(1.8)),
        ),
        ("gamma_065", s101, _gamma(s101, 0.65)),
        ("gamma_150", s101, _gamma(s101, 1.50)),
        ("sensor_noise_jpg70", _jpeg_roundtrip(noisy1, 70), _jpeg_roundtrip(noisy2, 70)),
        ("inverted_jpg70", inv, _jpeg_roundtrip(inv, 70)),
        ("compact_dark_badge_jpg75", badge, _jpeg_roundtrip(badge, 75)),
        ("high_contrast_jpg60", hc, _jpeg_roundtrip(hc, 60)),
        (
            "letters_skew_jpg70",
            _letter_card("E"),
            _jpeg_roundtrip(_letter_card("E").rotate(3, fillcolor=CREAM_RGB), 70),
        ),
    ]
    for name, a, b in genuine_pairs:
        assert not rescan_print.conflicting_print(a, b), f"False hold on {name} (fwd)"
        assert not rescan_print.conflicting_print(b, a), f"False hold on {name} (rev)"


# --- 4. Adverse abstain controls: scuffs, wear, pasted patches, missing edges, uncorroborated, bounds ---


def test_adverse_local_changes_scuffs_wear_patches_edges_and_bounds_abstain():
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    a_st, b_st = _stat_card(0), _stat_card(1000)

    # 1. Exact pasted patch from test_rescan_print::test_weak_detail_small_image_and_local_change_abstain
    pasted_stat = a_st.copy()
    pasted_stat.paste(b_st.crop((95, 200, 180, 300)), (95, 200))

    # 2. Scuffs, smudges, oval blob, faint '9'-shaped smudge
    scuff_r14 = np.asarray(s101).copy()
    cv2.circle(scuff_r14, (502, 792), 14, (90, 88, 82), -1)
    scuff_r10 = np.asarray(s101).copy()
    cv2.circle(scuff_r10, (502, 792), 10, (55, 58, 66), -1)
    scuff_oval = np.asarray(s101).copy()
    cv2.ellipse(scuff_oval, (502, 792), (11, 14), 10, 0, 360, (50, 55, 65), -1)
    faint_smudge = np.asarray(s101).copy().astype(np.float32)
    m9 = (np.asarray(s109.convert("L")) < 128) & (np.asarray(s101.convert("L")) >= 128)
    faint_smudge[m9] = 0.65 * faint_smudge[m9] + 0.35 * np.array([50, 55, 65])

    # 3. Mere wear: scratch, chip, erasure, fade, ink bleed
    scratch = np.asarray(s109).copy()
    cv2.line(scratch, (485, 808), (520, 775), CREAM_RGB, 5)
    chip = np.asarray(s109).copy()
    cv2.ellipse(chip, (497, 788), (8, 9), 15, 0, 360, CREAM_RGB, -1)
    erased = np.asarray(s109).copy()
    erased[776:810, 488:520] = CREAM_RGB
    faded = np.asarray(s109).copy().astype(np.float32)
    faded[776:810, 488:520] = 0.55 * faded[776:810, 488:520] + 0.45 * np.array(CREAM_RGB)
    bleed = np.asarray(s109).copy()
    bleed[776:810, 488:520] = cv2.erode(bleed[776:810, 488:520], np.ones((3, 3), np.uint8))

    # 4. Pasted patches with shade steps & two-digit cluster
    seam_neg = np.asarray(s101).copy()
    seam_neg[770:815, 485:525] = np.clip(np.asarray(s109)[770:815, 485:525].astype(int) - 12, 0, 255).astype(np.uint8)
    seam_pos = np.asarray(s101).copy()
    seam_pos[770:815, 485:525] = np.clip(np.asarray(s109)[770:815, 485:525].astype(int) + 15, 0, 255).astype(np.uint8)

    # 5. Missing edges / torn corner / cropped row 9
    torn_edge = np.asarray(s109).copy()
    torn_edge[750:1050, 510:750] = (180, 192, 204)

    # 6. Uncorroborated unique symbol & low-contrast control
    uniq_x = np.asarray(s101).copy()
    uniq_x[776:810, 488:520] = CREAM_RGB
    cv2.putText(uniq_x, "X", (491, 806), cv2.FONT_HERSHEY_DUPLEX, 1.3, (50, 55, 65), 3)
    low_a, low_b = _low_contrast(s101, 25.0), _low_contrast(s109, 25.0)

    abstain_cases = [
        ("stat_card_pasted_patch", a_st, pasted_stat),
        ("dark_scuff_r14", s101, Image.fromarray(scuff_r14)),
        ("ink_scuff_r10", s101, Image.fromarray(scuff_r10)),
        ("solid_oval_scuff", s101, Image.fromarray(scuff_oval)),
        ("faint_9_smudge", s101, Image.fromarray(faint_smudge.astype(np.uint8))),
        ("diagonal_scratch", s109, Image.fromarray(scratch)),
        ("wear_chip", s109, Image.fromarray(chip)),
        ("erased_digit", s109, Image.fromarray(erased)),
        ("faded_wear", s109, Image.fromarray(faded.astype(np.uint8))),
        ("ink_bleed", s109, Image.fromarray(bleed)),
        ("pasted_patch_neg12", s101, Image.fromarray(seam_neg)),
        ("pasted_patch_pos15", s101, Image.fromarray(seam_pos)),
        ("torn_right_edge", s101, Image.fromarray(torn_edge)),
        ("missing_bottom_edge", s101.crop((0, 0, 750, 800)), s109.crop((0, 0, 750, 800))),
        ("uncorroborated_X", s101, Image.fromarray(uniq_x)),
        ("low_contrast_delta25", low_a, low_b),
        ("insufficient_overlap_sliver", _keep_bottom(s101, 500), s109),
        ("excessive_turn_15deg", s101, s109.rotate(15, fillcolor=CREAM_RGB)),
        ("anisotropic_stretch_5pct", s101, s109.resize((750, 998))),
        ("too_small_319", s101, s109.resize((319, 447))),
    ]
    for name, a, b in abstain_cases:
        assert not rescan_print.conflicting_print(a, b), f"Unexpected conflict on {name} (fwd)"
        assert not rescan_print.conflicting_print(b, a), f"Unexpected conflict on {name} (rev)"
