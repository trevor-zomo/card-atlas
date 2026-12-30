"""Focused orientation, invariance, non-authority, and adverse controls for partial artwork.

All tests are synthetic and offline, with scanner hardware and external reader/grader
hooks explicitly stubbed.
"""

from __future__ import annotations

import hashlib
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
    CREAM_RGB,
    _apply_wb,
    _checklist_face,
    _distinct_card,
    _jpeg_roundtrip,
    _keep_bottom,
    _tight_crop,
    _vibrant_card,
    _write_photo_pair,
)
from test_crossed_overlap_evidence import (
    _equal_luma_checklist,
    _ortho_bars_card,
    _rot,
    _smooth_luma_chroma_card,
)
from test_rescan_print import _stat_card


@pytest.fixture(autouse=True)
def _block_hardware_and_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware or external call during offline partial-turn test")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _l_shaped_card() -> Image.Image:
    """Asymmetric L-frame card whose 90-degree correlation tricks two-turn fast-path parity."""
    img = np.full((1050, 750, 3), (240, 235, 220), dtype=np.uint8)
    cv2.rectangle(img, (60, 320), (690, 480), (60, 70, 90), -1)
    cv2.rectangle(img, (60, 320), (220, 980), (60, 70, 90), -1)
    cv2.putText(img, "TOPPS 81", (260, 700), cv2.FONT_HERSHEY_DUPLEX, 1.8, (50, 50, 60), 4)
    return Image.fromarray(img)


def _assert_e2e_link_allowed(
    root: Path,
    name: str,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    both_orders: bool = True,
) -> None:
    orders = [(False, pass_a, pass_b), (True, pass_b, pass_a)] if both_orders else [(False, pass_a, pass_b)]
    for reversed_order, first, second in orders:
        lib, rows = _write_photo_pair(root / f"{name}_{'rev' if reversed_order else 'fwd'}", first, second)
        with closing(app.CardApp(lib, "", "")) as api:
            panel = rescan_center.alignment(api, "c2", "c1")
            assert not panel.get("unaligned") and not panel.get("print_conflict"), (
                f"{name} rev={reversed_order}: {panel}"
            )
            assert rescan_center.group_disagreement(lib, rows) == ""
            measured = app_cards.measured_row(lib, rows[0], (rows[1],))
            assert measured.get(scan_backing.COLUMN) not in ("alignment", "print")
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
            assert not any(c["submission_eligible"] for c in api.state()["cards"])


def _assert_e2e_hard_veto(
    root: Path,
    name: str,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, rows = _write_photo_pair(root / name, pass_a, pass_b)
    before = read_catalogue(lib)[1]
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert panel.get("unaligned") or panel.get("print_conflict"), f"{name}: expected hold, got {panel}"
        assert rescan_center.group_disagreement(lib, rows) in ("alignment", "print")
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


# --- Exact square, portrait partials (750x750..930), 90-degree turns & order symmetry ---


@pytest.mark.parametrize("height", [600, 750, 751, 780, 840, 880, 930])
@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_near_square_portrait_and_600px_fragments_resolve_all_turns_and_orders(height, turn):
    for face in (_vibrant_card(1, warm=True), _checklist_face("101")):
        clipped = _keep_bottom(face, height)
        rotated = scans.rotated_card(clipped, turn * 90)
        assert defect_evidence.artwork_registration(face, rotated) == (turn, False)
        assert defect_evidence.artwork_registration(rotated, face) == ((-turn) % 4, False)


def test_exact_square_and_portrait_partials_allow_manual_link_in_both_orders(tmp_path):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    sa, sb = _checklist_face("111"), _checklist_face("999")

    _assert_e2e_link_allowed(
        tmp_path,
        "sq750_rot90",
        (fv, bv),
        (scans.rotated_card(_keep_bottom(fv, 750), 90), scans.rotated_card(_keep_bottom(bv, 750), 270)),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "chk_780_800",
        (sa, sb),
        (_keep_bottom(sa, 780), _keep_bottom(sb, 800)),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "chk_880_order_sym",
        (sa, sb),
        (_keep_bottom(sa, 880), _keep_bottom(sb, 880)),
    )


def test_full_quarter_turn_and_order_invariance_matrix():
    fv = _vibrant_card(1, warm=True)
    sa = _checklist_face("101")
    pairs = [
        (fv, _keep_bottom(fv, 750)),
        (_keep_bottom(fv, 780), _keep_bottom(fv, 640)),
        (
            _tight_crop(sa, 0.08).rotate(4.5, fillcolor=CREAM_RGB),
            _keep_bottom(sa, 640).rotate(-4.5, fillcolor=CREAM_RGB),
        ),
    ]
    for first, second in pairs:
        for ra in (0, 1, 2, 3):
            a_rot = scans.rotated_card(first, ra * 90)
            for rb in (0, 1, 2, 3):
                b_rot = scans.rotated_card(second, rb * 90)
                expected = (rb - ra) % 4
                assert partial_artwork.fragment_turns(a_rot, b_rot) == expected
                assert partial_artwork.fragment_turns(b_rot, a_rot) == (-expected) % 4


def test_l_shaped_card_never_takes_wrong_two_turn_parity():
    card = _l_shaped_card()
    for height in (600, 640, 680, 750, 780, 880):
        clipped = _keep_bottom(card, height)
        for turn in (0, 1, 2, 3):
            rot_im = scans.rotated_card(clipped, turn * 90)
            assert defect_evidence.artwork_registration(card, rot_im) == (turn, False)
            assert defect_evidence.artwork_registration(rot_im, card) == ((-turn) % 4, False)
    c780, c640 = _keep_bottom(card, 780), _keep_bottom(card, 640)
    for turn in (0, 1, 2, 3):
        rot_im = scans.rotated_card(c640, turn * 90)
        assert defect_evidence.artwork_registration(c780, rot_im) == (turn, False)
        assert defect_evidence.artwork_registration(rot_im, c780) == ((-turn) % 4, False)


# --- Deep valid crops, straddling square, paired mild skew, modest WB/exposure ---


def test_straddling_square_600px_skew_and_wb_allow_manual_link_in_both_orders(tmp_path):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    sa, sb = _checklist_face("111"), _checklist_face("999")

    _assert_e2e_link_allowed(
        tmp_path,
        "chk_tight8_skew45",
        (
            _tight_crop(sa, 0.08).rotate(4.5, fillcolor=CREAM_RGB),
            _tight_crop(sb, 0.08).rotate(-4.5, fillcolor=CREAM_RGB),
        ),
        (
            _keep_bottom(sa, 640).rotate(-4.5, fillcolor=CREAM_RGB),
            _keep_bottom(sb, 680).rotate(4.5, fillcolor=CREAM_RGB),
        ),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "vib_skew4",
        (_rot(fv, 4.0, CREAM_RGB), _rot(bv, -4.0, CREAM_RGB)),
        (_rot(_keep_bottom(fv, 640), -4.0, CREAM_RGB), _rot(_keep_bottom(bv, 680), 4.0, CREAM_RGB)),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "vib_wb_and_exposure",
        (fv, bv),
        (
            _apply_wb(_keep_bottom(fv, 640), (1.04, 1.0, 0.96), (6, 6, 6)),
            _apply_wb(_keep_bottom(bv, 680), (0.96, 1.0, 1.04), (-6, -6, -6)),
        ),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "vib_600px",
        (fv, bv),
        (_keep_bottom(fv, 600), _keep_bottom(bv, 600)),
    )
    _assert_e2e_link_allowed(
        tmp_path,
        "straddle_780_vs_640_combined",
        (_rot(_keep_bottom(fv, 780), 4.0, CREAM_RGB), _rot(_keep_bottom(bv, 800), -4.0, CREAM_RGB)),
        (
            scans.rotated_card(
                _apply_wb(_rot(_keep_bottom(fv, 640), -4.0, CREAM_RGB), (1.04, 1.0, 0.96), (6, 6, 6)),
                90,
            ),
            scans.rotated_card(
                _apply_wb(_rot(_keep_bottom(bv, 640), 4.0, CREAM_RGB), (0.96, 1.0, 1.04), (-6, -6, -6)),
                270,
            ),
        ),
    )


def test_all_four_clip_edges_and_mixed_dpi_resolve_symmetrically():
    fv = _vibrant_card(1, warm=True)
    fv_hi = _vibrant_card(1, warm=True, size=(1500, 2100))
    for crop in (
        fv.crop((0, 0, 750, 640)),
        fv.crop((0, 410, 750, 1050)),
        fv.crop((0, 0, 500, 1050)),
        fv.crop((250, 0, 750, 1050)),
    ):
        rot90 = scans.rotated_card(crop, 90)
        assert defect_evidence.artwork_registration(fv, rot90) == (1, False)
        assert defect_evidence.artwork_registration(rot90, fv) == (3, False)
    for height in (600, 640, 750, 780):
        rot90 = scans.rotated_card(_keep_bottom(fv, height), 90)
        assert defect_evidence.artwork_registration(fv_hi, rot90) == (1, False)
        assert defect_evidence.artwork_registration(rot90, fv_hi) == (3, False)


# --- 3. Adverse & deliberate hold controls (slivers, patterns, reflections, prints, parallels) ---


@pytest.mark.parametrize(
    "case",
    [
        "sliver_455",
        "sliver_500",
        "sliver_520",
        "sliver_crop_order_43pct",
        "sliver_half_width_48pct",
        "sliver_rotated_500",
        "too_small_310",
        "excessive_turn_15",
        "excessive_turn_23",
        "stretch_5pct",
        "stretch_15pct",
        "mirror_lr",
        "mirror_tb",
        "mirror_transpose",
        "mirror_rot90",
        "different_face",
        "different_card",
        "equal_luma_box_recolor",
        "gold_border_parallel",
        "sepia_parallel",
        "extreme_dark",
        "extreme_wb",
    ],
)
def test_adverse_geometry_color_and_sliver_controls_stay_held(case):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    ref = fv
    if case == "sliver_455":
        cand = _keep_bottom(fv, 455)
    elif case == "sliver_500":
        cand = _keep_bottom(fv, 500)
    elif case == "sliver_520":
        cand = _keep_bottom(fv, 520)
    elif case == "sliver_crop_order_43pct":
        cand = _tight_crop(_keep_bottom(fv, 640), 0.08)
    elif case == "sliver_half_width_48pct":
        cand = fv.crop((390, 0, 750, 1050))
    elif case == "sliver_rotated_500":
        ref = _rot(fv, 4.0, CREAM_RGB)
        cand = _rot(_keep_bottom(fv, 500), -4.0, CREAM_RGB)
    elif case == "too_small_310":
        cand = _keep_bottom(fv, 640).resize((310, 265))
    elif case == "excessive_turn_15":
        cand = _keep_bottom(fv, 640).rotate(15, fillcolor=CREAM_RGB)
    elif case == "excessive_turn_23":
        cand = _keep_bottom(fv, 640).rotate(23, fillcolor=CREAM_RGB)
    elif case == "stretch_5pct":
        cand = _keep_bottom(fv, 640).resize((750, 608))
    elif case == "stretch_15pct":
        cand = _keep_bottom(fv, 640).resize((750, 548))
    elif case == "mirror_lr":
        cand = ImageOps.mirror(_keep_bottom(fv, 640))
    elif case == "mirror_tb":
        cand = ImageOps.flip(_keep_bottom(fv, 640))
    elif case == "mirror_transpose":
        cand = _keep_bottom(fv, 640).transpose(Image.Transpose.TRANSPOSE)
    elif case == "mirror_rot90":
        cand = scans.rotated_card(ImageOps.mirror(_keep_bottom(fv, 640)), 90)
    elif case == "different_face":
        cand = _keep_bottom(bv, 640)
    elif case == "different_card":
        cand = _keep_bottom(_distinct_card(3, green=True), 640)
    elif case == "equal_luma_box_recolor":
        arr = np.asarray(fv).copy()
        arr[660:850, 370:630] = (85, 134, 85)
        cand = _keep_bottom(Image.fromarray(arr), 640)
    elif case == "gold_border_parallel":
        arr = np.asarray(fv).copy()
        mask = np.zeros((1050, 750), bool)
        mask[:55, :] = mask[-55:, :] = mask[:, :55] = mask[:, -55:] = True
        arr[mask] = (235, 200, 95)
        cand = _keep_bottom(Image.fromarray(arr), 640)
    elif case == "sepia_parallel":
        cand = _apply_wb(_keep_bottom(fv, 640), (1.08, 0.98, 0.86))
    elif case == "extreme_dark":
        cand = _apply_wb(_keep_bottom(fv, 640), (1.0, 1.0, 1.0), (-30, -30, -30))
    elif case == "extreme_wb":
        cand = _apply_wb(_keep_bottom(fv, 640), (1.15, 1.0, 0.85))
    else:
        raise ValueError(case)

    assert partial_artwork.fragment_turns(ref, cand) is None
    assert partial_artwork.fragment_turns(cand, ref) is None
    assert defect_evidence.artwork_registration(ref, cand) == (None, True)


def test_smooth_repeated_noisy_and_symmetric_patterns_never_resolve_orientation():
    # 1. Smooth gradient (bare and with crisp shared outer border)
    sl_f, _ = _smooth_luma_chroma_card()
    sl_border = np.asarray(sl_f).copy()
    cv2.rectangle(sl_border, (35, 35), (715, 1015), (45, 50, 60), 12)
    sl_border_im = Image.fromarray(sl_border)
    assert partial_artwork.fragment_turns(sl_f, _keep_bottom(sl_f, 640)) is None
    assert partial_artwork.fragment_turns(sl_border_im, _keep_bottom(sl_border_im, 640)) is None

    # 2. Spatially incoherent white noise with crisp shared outer border
    rng = np.random.default_rng(7)
    noise = np.clip(180 + rng.normal(0, 25, (1050, 750, 3)), 0, 255).astype(np.uint8)
    cv2.rectangle(noise, (35, 35), (715, 1015), (45, 50, 60), 12)
    noise_im = Image.fromarray(noise)
    assert partial_artwork.fragment_turns(noise_im, _keep_bottom(noise_im, 640)) is None

    # 3. 1D bars, periodic identical checklist rows, and tiled wallpaper grid
    of, _ = _ortho_bars_card()
    assert partial_artwork.fragment_turns(of, _keep_bottom(of, 640)) is None

    rep_chk = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(rep_chk, (40, 45), (710, 1005), (50, 55, 65), 13)
    for row in range(14):
        cv2.putText(rep_chk, "123 456 789 234 567", (98, 120 + 62 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, (50, 55, 65), 3)
    rep_chk_im = Image.fromarray(rep_chk)
    assert partial_artwork.fragment_turns(rep_chk_im, _keep_bottom(rep_chk_im, 640)) is None

    tile = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    for y in range(60, 990, 90):
        for x in range(60, 690, 90):
            cv2.putText(tile, "A7", (x, y + 55), cv2.FONT_HERSHEY_DUPLEX, 1.2, (50, 55, 65), 3)
    tile_im = Image.fromarray(tile)
    assert partial_artwork.fragment_turns(tile_im, _keep_bottom(tile_im, 640)) is None

    # 4. Mirror-symmetric and 4-fold 90-degree symmetric artwork
    msym = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(msym, (80, 100), (670, 260), (180, 60, 60), -1)
    cv2.circle(msym, (375, 580), 140, (55, 120, 180), -1)
    cv2.rectangle(msym, (150, 780), (290, 960), (65, 150, 85), -1)
    cv2.rectangle(msym, (460, 780), (600, 960), (65, 150, 85), -1)
    msym_im = Image.fromarray(msym)
    assert partial_artwork.fragment_turns(msym_im, _keep_bottom(msym_im, 640)) is None

    q4 = np.full((750, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(q4, (40, 40), (710, 710), (50, 55, 65), 14)
    for x, y in ((120, 120), (530, 120), (530, 530), (120, 530)):
        cv2.rectangle(q4, (x, y), (x + 100, y + 100), (180, 60, 60), -1)
    cv2.circle(q4, (375, 375), 90, (55, 120, 180), -1)
    q4_im = Image.fromarray(q4)
    assert partial_artwork.fragment_turns(q4_im, q4_im) is None
    assert defect_evidence.artwork_registration(q4_im, q4_im) == (None, True)


def test_changed_print_and_different_stat_card_remain_held_under_skew_and_wb():
    s101, s109 = _checklist_face("101"), _checklist_face("109")
    # Changed digit under WB + exposure drift, paired skew, exact square, and portrait partial
    wb_diff = _apply_wb(_keep_bottom(s109, 640), (1.04, 1.0, 0.96), (6, 6, 6))
    assert partial_artwork.fragment_turns(s101, wb_diff) is None
    assert partial_artwork.fragment_turns(
        _tight_crop(s101, 0.08).rotate(4.5, fillcolor=CREAM_RGB),
        _keep_bottom(s109, 640).rotate(-4.5, fillcolor=CREAM_RGB),
    ) is None
    for height in (640, 750, 780):
        c101, c109 = _keep_bottom(s101, height), _keep_bottom(s109, height)
        for turn in (0, 1, 2, 3):
            r109 = scans.rotated_card(c109, turn * 90)
            assert partial_artwork.fragment_turns(c101, r109) is None
            assert defect_evidence.artwork_registration(s101, r109) == (None, True)
            if height >= 750:
                assert defect_evidence.artwork_registration(c101, r109) == (None, True)
    assert defect_evidence.artwork_registration(_keep_bottom(s101, 780), _keep_bottom(s109, 640)) == (None, True)
    assert partial_artwork.fragment_turns(_stat_card(8), _keep_bottom(_stat_card(14), 640)) is None


def test_crossed_sides_and_changed_digit_hard_veto_e2e_across_new_regimes(tmp_path):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    s101, s109 = _checklist_face("101"), _checklist_face("109")

    _assert_e2e_hard_veto(
        tmp_path,
        "crossed_sq750_rot90",
        (fv, bv),
        (scans.rotated_card(_keep_bottom(bv, 750), 90), scans.rotated_card(_keep_bottom(fv, 750), 90)),
    )
    _assert_e2e_hard_veto(
        tmp_path,
        "crossed_straddle_780v640",
        (_keep_bottom(fv, 780), _keep_bottom(bv, 780)),
        (_keep_bottom(bv, 640), _keep_bottom(fv, 640)),
    )
    _assert_e2e_hard_veto(
        tmp_path,
        "crossed_600px",
        (fv, bv),
        (_keep_bottom(bv, 600), _keep_bottom(fv, 600)),
    )
    _assert_e2e_hard_veto(
        tmp_path,
        "crossed_wb_skew4",
        (_rot(fv, 4.0, CREAM_RGB), _rot(bv, -4.0, CREAM_RGB)),
        (
            _apply_wb(_rot(_keep_bottom(bv, 640), -4.0, CREAM_RGB), (1.04, 1.0, 0.96)),
            _apply_wb(_rot(_keep_bottom(fv, 680), 4.0, CREAM_RGB), (1.04, 1.0, 0.96)),
        ),
    )
    _assert_e2e_hard_veto(
        tmp_path,
        "diff_digit_sq750",
        (_keep_bottom(s101, 750), bv),
        (scans.rotated_card(_keep_bottom(s109, 750), 90), _keep_bottom(bv, 750)),
    )


def test_equal_luma_abstains_symmetrically_even_on_near_square():
    ec1 = _equal_luma_checklist("111")
    for a, b in (
        (ec1, _keep_bottom(ec1, 750)),
        (_keep_bottom(ec1, 780), _keep_bottom(ec1, 640)),
    ):
        assert defect_evidence.artwork_registration(a, b) == (None, False)
        assert defect_evidence.artwork_registration(b, a) == (None, False)


# --- 4. Non-authority & pixel-preservation controls (orientation never links or grades) ---


def test_partial_orientation_never_auto_links_or_aligns_for_defect_grading(tmp_path):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    # 1. defect_evidence.align and fragments=False strictly refuse partial & near-square crops
    for height in (600, 640, 750, 780):
        clip = _jpeg_roundtrip(_keep_bottom(fv, height), quality=95)
        scans.mark_edge(clip, "bottom")
        turned = scans.rotated_card(clip, 90)
        assert defect_evidence.artwork_turns(fv, turned, fragments=False) is None
        assert defect_evidence.align(fv, turned, 300, 300, set()) is None
        restored = app_cards._same_way_up(fv, turned)
        assert restored.tobytes() == clip.tobytes()
        assert scans.feed_edge(restored) == "bottom"

    # 2. rescan_center.join NEVER auto-links partial fragments; holds for manual copy decision
    lib, rows = _write_photo_pair(
        tmp_path / "join_hold",
        (fv, bv),
        (scans.rotated_card(_keep_bottom(fv, 750), 90), scans.rotated_card(_keep_bottom(bv, 750), 270)),
    )
    rows[1]["second_look"] = duplicates.SECOND_LOOK_WAITING
    rows[1]["rescan_target"] = ""
    write_catalogue(lib, list(rows[0]), rows)
    with closing(app.CardApp(lib, "", "")) as api:
        rescan_center.join(api, Job("join", True))
        after = {r["card_id"]: r for r in read_catalogue(lib)[1]}
        assert duplicates.pending(after["c2"])
        assert after["c2"]["duplicate"] != duplicates.RESCAN
        assert after["c2"]["same_as"] == ""

    # 3. Contradictory duplex feed edges still veto even when partial artwork orientation resolves
    lib_feed, _ = _write_photo_pair(
        tmp_path / "feed_conflict",
        (fv, bv),
        (_keep_bottom(fv, 750), _keep_bottom(bv, 750)),
    )
    for rel, edge in (
        ("images/Box1/c1_f.jpg", "top"),
        ("images/Box1/c1_b.jpg", "top"),
        ("images/Box1/c2_f.jpg", "top"),
        ("images/Box1/c2_b.jpg", "left"),
    ):
        path = lib_feed / rel
        with Image.open(path) as im:
            copy = im.copy()
        scans.mark_edge(copy, edge)
        copy.save(path, quality=95, comment=copy.info.get("comment", b""))
    with closing(app.CardApp(lib_feed, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert panel.get("unaligned") == ["front", "back"]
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


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "CMYK"])
def test_pair_ordering_preserves_exact_channel_counts_and_breaks_ties(mode):
    face = _l_shaped_card().convert(mode)
    pixels = np.asarray(face.convert("RGB"))
    counts = np.concatenate([np.bincount(pixels[:, :, c].ravel(), minlength=256) for c in range(3)])
    expected = hashlib.sha256(counts.astype(np.int64).tobytes()).digest()
    for turn in (0, 90, 180, 270):
        candidate = face.rotate(turn, expand=True)
        thumb, _, key = partial_artwork._prepare_thumbnail(candidate, same_size=True)
        assert key == (*sorted(face.size), expected)
        assert partial_artwork._prepare_thumbnail(candidate, same_size=False)[2] == (*sorted(face.size), b"")
        key = partial_artwork._print_key(thumb)
        assert key == partial_artwork._print_key(np.rot90(thumb))
        assert key != partial_artwork._print_key(np.roll(thumb, 20, axis=1))
