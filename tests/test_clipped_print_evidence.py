"""Targeted offline tests for clipped print registration and glyph/dust/wear rules.

All tests use synthetic images only, with scanner hardware and external services stubbed.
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
    prices,
    rescan_center,
    rescan_print,
    scan_backing,
    scans,
)
from card_grading.app_settings import ApiError, Job, read_catalogue, write_catalogue
from test_asymmetric_crossed import (
    CREAM_RGB,
    _apply_wb,
    _checklist_face,
    _jpeg_roundtrip,
    _keep_bottom,
    _vibrant_card,
    _write_photo_pair,
)
from test_clipped_centering import paper
from test_repeated_print_conflict import _dark_badge_card, _gamma, _letter_card
from test_rescan_print import _stat_card


@pytest.fixture(autouse=True)
def _block_hardware_and_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware or external call during offline clipped-print test")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _diff_checklist(seed: int = 99) -> Image.Image:
    """Shared CHECKLIST border and banner with different stat rows across the body."""
    ink = (50, 55, 65)
    rng = np.random.default_rng(seed)
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(img, (40, 45), (710, 1005), ink, 13)
    cv2.rectangle(img, (85, 100), (665, 245), ink, -1)
    cv2.putText(img, "CHECKLIST", (108, 195), cv2.FONT_HERSHEY_DUPLEX, 1.8, CREAM_RGB, 4)
    for row in range(11):
        nums = [str(n) for n in rng.integers(100, 999, 5)]
        cv2.putText(img, " ".join(nums), (98, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, ink, 3)
    return Image.fromarray(img)


def _thin_stat_card(seed: int) -> Image.Image:
    """Independent thin-border stat layout with different numbers per seed."""
    rng = np.random.default_rng(seed)
    g = np.full((896, 640), 215, np.uint8)
    cv2.rectangle(g, (25, 25), (615, 870), 40, 6)
    cv2.putText(g, "STATS 1981", (160, 85), cv2.FONT_HERSHEY_DUPLEX, 1.4, 40, 3)
    for row in range(12):
        txt = " ".join(str(n) for n in rng.integers(100, 999, 5))
        cv2.putText(g, txt, (85, 160 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.2, 40, 2)
    return Image.fromarray(g)


def _repeating_row_card() -> Image.Image:
    """Genuine card with 11 identical repeated text rows under a header."""
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    ink = (50, 55, 65)
    cv2.rectangle(img, (40, 45), (710, 1005), ink, 13)
    cv2.rectangle(img, (85, 100), (665, 245), ink, -1)
    cv2.putText(img, "SERIES 1981", (120, 195), cv2.FONT_HERSHEY_DUPLEX, 1.7, CREAM_RGB, 4)
    for row in range(11):
        cv2.putText(img, "123 456 789 012", (98, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.25, ink, 3)
    return Image.fromarray(img)


def _year_card(year_text: str) -> Image.Image:
    """Independent 4-digit table card with one selectable 4-digit entry."""
    rng = np.random.default_rng(77)
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    ink = (50, 55, 65)
    cv2.rectangle(img, (40, 45), (710, 1005), ink, 13)
    cv2.rectangle(img, (85, 100), (665, 245), ink, -1)
    cv2.putText(img, "RECORDS 1984", (108, 195), cv2.FONT_HERSHEY_DUPLEX, 1.7, CREAM_RGB, 4)
    for row in range(11):
        nums = [str(n) for n in rng.integers(1000, 9999, 4)]
        if row == 8:
            nums[-1] = year_text
        cv2.putText(img, " ".join(nums), (90, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.2, ink, 3)
    return Image.fromarray(img)


def _letter_spur_center(full_ch: str, sub_ch: str) -> tuple[Image.Image, int, int]:
    base_im, sub_im = _letter_card(full_ch), _letter_card(sub_ch)
    ys, xs = np.where((np.asarray(base_im.convert("L")) < 128) & (np.asarray(sub_im.convert("L")) >= 128))
    return base_im, int(xs.mean()), int(ys.mean())


def _assert_e2e_allowed_both_orders(
    root: Path,
    name: str,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    for tag, first, second in (("fwd", pass_a, pass_b), ("rev", pass_b, pass_a)):
        lib, rows = _write_photo_pair(root / f"{name}_{tag}", first, second)
        with closing(app.CardApp(lib, "", "")) as api:
            panel = rescan_center.alignment(api, "c2", "c1")
            assert not panel.get("unaligned") and not panel.get("print_conflict"), f"{name}/{tag}: {panel}"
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


def _assert_e2e_print_blocked_both_orders(
    root: Path,
    name: str,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    require_print_on: tuple[str, ...] = ("fwd", "rev"),
) -> None:
    assert rescan_print.print_disagreement(pass_a[0], pass_b[0]) is True, f"{name} direct fwd"
    assert rescan_print.print_disagreement(pass_b[0], pass_a[0]) is True, f"{name} direct rev"
    for tag, first, second in (("fwd", pass_a, pass_b), ("rev", pass_b, pass_a)):
        lib, rows = _write_photo_pair(root / f"{name}_{tag}", first, second)
        before = read_catalogue(lib)[1]
        with closing(app.CardApp(lib, "", "")) as api:
            panel = rescan_center.alignment(api, "c2", "c1")
            if tag in require_print_on:
                assert panel.get("print_conflict") == ["front"], f"{name}/{tag}: {panel}"
                expected = ("print",)
            else:
                assert panel.get("print_conflict") == ["front"] or panel.get("unaligned") == ["front"], (
                    f"{name}/{tag}: {panel}"
                )
                expected = ("print", "alignment")
            assert rescan_center.group_disagreement(lib, rows) in expected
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
            assert measured.get(scan_backing.COLUMN) in expected
            linked = [rows[0].copy(), rows[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""}]
            assert evidence_checks.holds(lib, linked, grading=True).get("c1") in expected



def test_genuine_mild_clips_do_not_false_reject_both_orders(tmp_path):
    s101 = _checklist_face("101")
    stat8 = _stat_card(8)
    back = _vibrant_card(2, warm=False)

    # Mild clips stay inconclusive (None), never True or False.
    for card, kh, top_clip in (
        (s101, 930, False),
        (s101, 930, True),
        (s101, 956, False),
        (s101, 970, True),
        (stat8, 794, True),
        (stat8, 824, True),
        (stat8, 700, True),
    ):
        clip = card.crop((0, 0, card.width, kh)) if top_clip else _keep_bottom(card, kh)
        assert rescan_print.print_disagreement(card, clip) is None
        assert rescan_print.print_disagreement(clip, card) is None

    # End-to-end link succeeds in both orders for mild clips of repeating/checklist & stat cards.
    _assert_e2e_allowed_both_orders(tmp_path, "s101_bot930", (s101, back), (_keep_bottom(s101, 930), back))
    _assert_e2e_allowed_both_orders(tmp_path, "s101_top930", (s101, back), (s101.crop((0, 0, 750, 930)), back))
    _assert_e2e_allowed_both_orders(tmp_path, "stat8_top794", (stat8, back), (stat8.crop((0, 0, 640, 794)), back))


def test_independent_clipped_same_card_variants_abstain():
    s101 = _checklist_face("101")
    rep = _repeating_row_card()

    # Width clips, quarter-turn invariance, repeating-row cards, opposite-edge same-aspect clips, and drift.
    for kw in (690, 640):
        for clip in (s101.crop((0, 0, kw, 1050)), s101.crop((750 - kw, 0, 750, 1050))):
            assert rescan_print.print_disagreement(s101, clip) is None
            assert rescan_print.print_disagreement(clip, s101) is None

    clip930 = _keep_bottom(s101, 930)
    for deg in (0, 90, 180, 270):
        ra, rb = scans.rotated_card(s101, deg), scans.rotated_card(clip930, deg)
        assert rescan_print.print_disagreement(ra, rb) is None
        assert rescan_print.print_disagreement(rb, ra) is None

    for kh in (930, 880, 750):
        for clip in (_keep_bottom(rep, kh), rep.crop((0, 0, 750, kh))):
            assert rescan_print.print_disagreement(rep, clip) is None
            assert rescan_print.print_disagreement(clip, rep) is None

    # Opposite-edge clips with identical aspect ratios must not false-lock on periodic rows.
    for kh in (980, 930, 880):
        bot, top = _keep_bottom(s101, kh), s101.crop((0, 0, 750, kh))
        assert not rescan_print.conflicting_print(bot, top)
        assert not rescan_print.conflicting_print(top, bot)

    # Routine photographic drift on mild clips.
    drifted = [
        (s101, _jpeg_roundtrip(clip930, 50)),
        (
            s101.rotate(4.5, fillcolor=CREAM_RGB),
            _apply_wb(clip930, (1.08, 1.0, 0.92)).rotate(-4.5, fillcolor=CREAM_RGB),
        ),
        (s101, _gamma(clip930, 0.65)),
        (s101, clip930.filter(ImageFilter.GaussianBlur(1.5))),
        (s101.resize((1500, 2100), Image.Resampling.BICUBIC), clip930),
    ]
    for a, b in drifted:
        assert rescan_print.print_disagreement(a, b) is None
        assert rescan_print.print_disagreement(b, a) is None

    # Blurred clipped images stay inconclusive even when underlying prints differ.
    blur_same = clip930.filter(ImageFilter.GaussianBlur(5))
    blur_diff = _keep_bottom(_checklist_face("109"), 930).filter(ImageFilter.GaussianBlur(5))
    assert rescan_print.print_disagreement(s101, blur_same) is None
    assert rescan_print.print_disagreement(s101, blur_diff) is None



def test_different_printings_on_clipped_overlap_still_rejected(tmp_path):
    stat0, stat1000 = _stat_card(0), _stat_card(1000)
    s101, dchk = _checklist_face("101"), _diff_checklist(99)
    thin0, thin1 = _thin_stat_card(0), _thin_stat_card(1000)
    back = _vibrant_card(2, warm=False)

    for kh in (824, 794, 750, 700, 640):
        top_c, bot_c = stat1000.crop((0, 0, 640, kh)), _keep_bottom(stat1000, kh)
        assert rescan_print.print_disagreement(stat0, top_c) is True
        assert rescan_print.print_disagreement(top_c, stat0) is True
        assert rescan_print.print_disagreement(stat0, bot_c) is True
        assert rescan_print.print_disagreement(bot_c, stat0) is True

    # Opposite-edge clipped different printings, rotated clips, JPEG/tilt, checklist & thin-border layouts.
    extra_diff = [
        (_keep_bottom(stat0, 794), stat1000.crop((0, 0, 640, 794))),
        (stat0, _jpeg_roundtrip(stat1000.crop((0, 0, 640, 794)), 60)),
        (stat0, stat1000.crop((0, 0, 640, 794)).rotate(4, fillcolor=215)),
        (scans.rotated_card(stat0, 180), scans.rotated_card(stat1000.crop((0, 0, 640, 794)), 180)),
        (scans.rotated_card(stat0, 90), scans.rotated_card(stat1000.crop((0, 0, 640, 794)), 90)),
        (s101, dchk.crop((0, 0, 750, 930))),
        (s101, _keep_bottom(dchk, 930)),
        (s101, dchk.crop((0, 0, 750, 750))),
        (thin0, thin1.crop((0, 0, 640, 780))),
        (thin0, _keep_bottom(thin1, 780)),
    ]
    for a, b in extra_diff:
        assert rescan_print.print_disagreement(a, b) is True
        assert rescan_print.print_disagreement(b, a) is True

    # E2E: artwork_registration succeeds on top-794 stat0 vs stat1000, so print_conflict must block link!
    top794 = stat1000.crop((0, 0, 640, 794))
    assert defect_evidence.artwork_registration(stat0, top794) == (0, False)
    _assert_e2e_print_blocked_both_orders(tmp_path, "stat0_vs_stat1000_top794", (stat0, back), (top794, back))



@pytest.mark.parametrize(
    "h,k,require_print_on",
    [
        (1050, 1050, ("fwd", "rev")),
        (880, 1050, ("fwd",)),
        (1050, 930, ("rev",)),
        (640, 640, ("fwd", "rev")),
        (600, 600, ("fwd", "rev")),
    ],
)
def test_adjacent_multi_digit_changes_blocked_e2e_both_orders(tmp_path, h, k, require_print_on):
    s101, s189 = _checklist_face("101"), _checklist_face("189")
    back = _vibrant_card(2, warm=False)
    _assert_e2e_print_blocked_both_orders(
        tmp_path,
        f"101_vs_189_{h}_{k}",
        (_keep_bottom(s101, h), _keep_bottom(back, h)),
        (_keep_bottom(s189, k), _keep_bottom(back, k)),
        require_print_on=require_print_on,
    )


def test_multi_digit_and_independent_layout_variants(tmp_path):
    s101, s189 = _checklist_face("101"), _checklist_face("189")
    s111, s999 = _checklist_face("111"), _checklist_face("999")
    back = _vibrant_card(2, warm=False)
    _assert_e2e_print_blocked_both_orders(tmp_path, "111_vs_999", (s111, back), (s999, back))

    y1981 = _year_card("1981")
    cases = [
        ("111_vs_999_880", _keep_bottom(s111, 880), s999),
        ("111_vs_999_600", _keep_bottom(s111, 600), _keep_bottom(s999, 600)),
        ("101_vs_909_split", s101, _checklist_face("909")),
        ("101_vs_809_split", s101, _checklist_face("809")),
        ("101_vs_189_rot180", scans.rotated_card(s101, 180), scans.rotated_card(s189, 180)),
        ("101_vs_189_rot90_880", scans.rotated_card(_keep_bottom(s101, 880), 90), scans.rotated_card(s189, 90)),
        (
            "101_vs_189_skew_wb_jpg75",
            s101.rotate(4.5, fillcolor=CREAM_RGB),
            _jpeg_roundtrip(_apply_wb(s189, (1.06, 1.0, 0.94), (6, 6, 6)), 75).rotate(-4.5, fillcolor=CREAM_RGB),
        ),
        ("111_vs_999_small320", s111.resize((320, 448)), s999.resize((320, 448))),
        ("dark_badge_101_189", _dark_badge_card("101"), _dark_badge_card("189")),
        ("dark_badge_111_999", _dark_badge_card("111"), _dark_badge_card("999")),
        ("year_1981_vs_1989", y1981, _year_card("1989")),
        ("year_1981_vs_1979", y1981, _year_card("1979")),
        ("year_1981_vs_2024", y1981, _year_card("2024")),
    ]
    for name, a, b in cases:
        assert rescan_print.print_disagreement(a, b) is True, f"{name} fwd"
        assert rescan_print.print_disagreement(b, a) is True, f"{name} rev"



def test_nearby_dust_does_not_mask_digit_conflict(tmp_path):
    s101, s109, s189 = _checklist_face("101"), _checklist_face("109"), _checklist_face("189")
    back = _vibrant_card(2, warm=False)

    # Detached speck, 4px dot at (535, 792) near changed '9'.
    dot_arr = np.asarray(s109).copy()
    cv2.circle(dot_arr, (535, 792), 4, (50, 55, 65), -1)
    s109_dot = Image.fromarray(dot_arr)
    _assert_e2e_print_blocked_both_orders(tmp_path, "101_vs_109_dot", (s101, back), (s109_dot, back))

    # Independent distances, radii, JPEG, clipping, two dust specks, multi-digit + dust, and light dust on dark badge.
    dust_cases = [
        ("dot_jpg75", s101, _jpeg_roundtrip(s109_dot, 75)),
        ("dot_clip880", _keep_bottom(s101, 880), s109_dot),
    ]
    for dist, r in ((8, 3), (12, 4), (18, 3), (18, 5), (25, 4)):
        arr = np.asarray(s109).copy()
        cv2.circle(arr, (517 + dist, 792), r, (50, 55, 65), -1)
        dust_cases.append((f"d{dist}_r{r}", s101, Image.fromarray(arr)))
    two_dots = dot_arr.copy()
    cv2.circle(two_dots, (470, 770), 3, (50, 55, 65), -1)
    dust_cases.append(("two_dots", s101, Image.fromarray(two_dots)))
    dot_189 = np.asarray(s189).copy()
    cv2.circle(dot_189, (535, 792), 4, (50, 55, 65), -1)
    dust_cases.append(("189_dot", s101, Image.fromarray(dot_189)))
    db_dot = np.asarray(_dark_badge_card("109")).copy()
    cv2.circle(db_dot, (555, 855), 4, CREAM_RGB, -1)
    dust_cases.append(("dark_badge_light_dot", _dark_badge_card("101"), Image.fromarray(db_dot)))

    for name, a, b in dust_cases:
        assert rescan_print.print_disagreement(a, b) is True, f"{name} fwd"
        assert rescan_print.print_disagreement(b, a) is True, f"{name} rev"

    # Dust alone on a genuine same card (on paper or on ink) must never false-trigger.
    same_dot = np.asarray(s101).copy()
    cv2.circle(same_dot, (535, 792), 4, (50, 55, 65), -1)
    s100, s108 = _checklist_face("100"), _checklist_face("108")
    y08, x08 = np.where((np.asarray(s108.convert("L")) < 128) & (np.asarray(s100.convert("L")) >= 128))
    dot_on_0 = np.asarray(s100).copy()
    cv2.circle(dot_on_0, (int(x08.mean()), int(y08.mean())), 4, (50, 55, 65), -1)
    for a, b in ((s101, Image.fromarray(same_dot)), (s100, Image.fromarray(dot_on_0))):
        assert not rescan_print.conflicting_print(a, b)
        assert not rescan_print.conflicting_print(b, a)



def test_wear_chips_and_seams_abstain_while_real_letters_block(tmp_path):
    lg, gx, gy = _letter_spur_center("G", "C")
    le, ex, ey = _letter_spur_center("E", "F")
    lc, lf = _letter_card("C"), _letter_card("F")
    back = _vibrant_card(2, warm=False)

    # Wear control, 6px circular cream chip on 'G' spur must allow manual review in both orders.
    chip_g = np.asarray(lg).copy()
    cv2.circle(chip_g, (gx, gy), 6, CREAM_RGB, -1)
    chip_g_im = Image.fromarray(chip_g)
    _assert_e2e_allowed_both_orders(tmp_path, "wear_chip_g6", (lg, back), (chip_g_im, back))

    # Independent wear chips (radii, offsets, ellipses, dirty scuff, JPEG, skew, clipped, E/8 chips, ink blot on C).
    abstain_pairs: list[tuple[str, Image.Image, Image.Image]] = [
        ("g_chip6_jpg75", lg, _jpeg_roundtrip(chip_g_im, 75)),
        ("g_chip6_skew4", lg.rotate(4, fillcolor=CREAM_RGB), chip_g_im.rotate(-4, fillcolor=CREAM_RGB)),
        ("g_chip6_clip880", _keep_bottom(lg, 880), chip_g_im),
    ]
    dirty_g = np.asarray(lg).copy()
    cv2.circle(dirty_g, (gx, gy), 6, (205, 200, 190), -1)
    abstain_pairs.append(("g_dirty_chip6", lg, Image.fromarray(dirty_g)))
    for r in (4, 5, 7, 8):
        arr = np.asarray(lg).copy()
        cv2.circle(arr, (gx, gy), r, CREAM_RGB, -1)
        abstain_pairs.append((f"g_chip_r{r}", lg, Image.fromarray(arr)))
    for dx, dy in ((1, 0), (-1, 0), (1, 1), (-2, 0)):
        arr = np.asarray(lg).copy()
        cv2.circle(arr, (gx + dx, gy + dy), 6, CREAM_RGB, -1)
        abstain_pairs.append((f"g_chip6_off_{dx}_{dy}", lg, Image.fromarray(arr)))
    for rx, ry in ((6, 4), (8, 4), (10, 4), (6, 6), (8, 6)):
        arr = np.asarray(lg).copy()
        cv2.ellipse(arr, (gx, gy), (rx, ry), 0, 0, 360, CREAM_RGB, -1)
        abstain_pairs.append((f"g_ell_{rx}_{ry}", lg, Image.fromarray(arr)))
    for r in (5, 6, 8):
        arr = np.asarray(le).copy()
        cv2.circle(arr, (ex, ey), r, CREAM_RGB, -1)
        abstain_pairs.append((f"e_chip_r{r}", le, Image.fromarray(arr)))
    c_blot = np.asarray(lc).copy()
    cv2.circle(c_blot, (gx, gy), 5, (45, 50, 60), -1)
    abstain_pairs.append(("c_ink_blot", lc, Image.fromarray(c_blot)))

    # Pasted-patch and shade-seam controls remain abstained even with multi-digit support.
    stat0, stat1000 = _stat_card(0), _stat_card(1000)
    pasted_stat = stat0.copy()
    pasted_stat.paste(stat1000.crop((95, 200, 180, 300)), (95, 200))
    s101, s189 = _checklist_face("101"), _checklist_face("189")
    seam2 = np.asarray(s101).copy()
    seam2[770:815, 455:525] = np.clip(np.asarray(s189)[770:815, 455:525].astype(int) - 12, 0, 255).astype(np.uint8)
    abstain_pairs.extend([
        ("pasted_stat", stat0, pasted_stat),
        ("two_digit_seam_neg12", s101, Image.fromarray(seam2)),
        ("anisotropic_stretch_5pct", s101, _checklist_face("109").resize((750, 998))),
    ])

    for name, a, b in abstain_pairs:
        assert not rescan_print.conflicting_print(a, b), f"Unexpected conflict on {name} fwd"
        assert not rescan_print.conflicting_print(b, a), f"Unexpected conflict on {name} rev"

    # Real printed letter differences (C vs G, E vs F) remain rejected symmetrically.
    for name, a, b in (
        ("real_C_vs_G", lc, lg),
        ("real_C_vs_G_jpg75", lc, _jpeg_roundtrip(lg, 75)),
        ("real_E_vs_F", le, lf),
        (
            "real_E_vs_F_skew4_jpg75",
            le.rotate(4, fillcolor=CREAM_RGB),
            _jpeg_roundtrip(lf.rotate(-4, fillcolor=CREAM_RGB), 75),
        ),
    ):
        assert rescan_print.print_disagreement(a, b) is True, f"Missed {name} fwd"
        assert rescan_print.print_disagreement(b, a) is True, f"Missed {name} rev"


def test_no_auto_association_and_measurement_thresholds_unchanged(tmp_path):
    s101 = _checklist_face("101")
    back = _vibrant_card(2, warm=False)
    lib, rows = _write_photo_pair(tmp_path / "join_ctrl", (s101, back), (_keep_bottom(s101, 930), back))
    rows[1]["second_look"] = duplicates.SECOND_LOOK_WAITING
    rows[1]["rescan_target"] = ""
    write_catalogue(lib, list(rows[0]), rows)
    with closing(app.CardApp(lib, "", "")) as api:
        rescan_center.join(api, Job("join", True))
        after = {r["card_id"]: r for r in read_catalogue(lib)[1]}
        assert duplicates.pending(after["c2"])
        assert after["c2"]["duplicate"] != duplicates.RESCAN and after["c2"]["same_as"] == ""

    heavy, light = paper(136, 64, clip="top", amount=84), paper(136, 64, clip="top", amount=10)
    measured = app_cards.measure_images([(heavy, None, True, 600), (light, None, True, 600)], 600)
    assert measured["corners_seen"] == "2" and measured["centering_cropped"] == "top"
    assert not measured.get("centering_inferred") and prices.scan_grade(measured) == 8
    fv = _vibrant_card(1, warm=True)
    assert defect_evidence.align(fv, _keep_bottom(fv, 750), 300, 300, set()) is None
