"""Cross-side front/back pairing consistency for linked rescans (adversarial and genuine controls)."""

from __future__ import annotations

import io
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
    prices,
    rescan_center,
    rescan_print,
    scan_backing,
)
from card_grading.app_settings import ApiError, read_catalogue, write_catalogue

BACKING_RGB = (166, 184, 208)
CREAM_RGB = (242, 236, 218)
FRONT_PALETTE = {
    "frame": (180, 92, 78),
    "banner": (165, 96, 78),
    "logo_main": (190, 90, 68),
    "logo_accent": (145, 76, 56),
    "panel": (196, 108, 82),
    "subpanel": (168, 100, 78),
    "footer": (154, 88, 72),
}
BACK_PALETTE = {
    "frame": (72, 128, 182),
    "banner": (88, 136, 176),
    "logo_main": (68, 130, 186),
    "logo_accent": (56, 104, 156),
    "panel": (82, 144, 196),
    "subpanel": (66, 148, 142),
    "footer": (96, 110, 172),
}
TOP_STRIPES = [
    (215, 55, 55),
    (225, 145, 35),
    (55, 175, 65),
    (35, 155, 215),
    (130, 65, 205),
    (215, 65, 155),
]
FRONT_BLOCKS = [
    (920, 420, 1280, 660, (215, 186, 176)),
    (220, 1080, 680, 1320, (218, 190, 178)),
]
BACK_BLOCKS = [
    (220, 420, 640, 600, (186, 206, 218)),
    (840, 1020, 1280, 1240, (190, 208, 220)),
]
SAME_COLOR_FRONT_BLOCKS = [
    (900, 380, 1310, 740, (206, 178, 168)),
    (200, 1020, 700, 1380, (210, 182, 172)),
]
SAME_COLOR_BACK_BLOCKS = [
    (200, 380, 680, 720, (206, 178, 168)),
    (800, 980, 1300, 1340, (210, 182, 172)),
]


@pytest.fixture(autouse=True)
def _block_scanner(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware access during offline QA test")

    for name in (
        "scanner_installed",
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)


def _cream_face(
    seed: int,
    palette: dict[str, tuple[int, int, int]],
    blocks: list[tuple[int, int, int, int, tuple[int, int, int]]],
    *,
    top_stripes: list[tuple[int, int, int]] | None = None,
    back_accent: bool = False,
) -> np.ndarray:
    """1500x2100 cream-paper card with shared layout/logo, face palette, and light asymmetric blocks."""
    h, w = 2100, 1500
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), CREAM_RGB, dtype=np.uint8)
    noise = rng.integers(-2, 3, size=(h, w, 3), dtype=np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cv2.rectangle(img, (110, 110), (1390, 1990), palette["frame"], 24)
    if top_stripes:
        stripe_w = (1366 - 134) // len(top_stripes)
        for idx, col in enumerate(top_stripes):
            cv2.rectangle(img, (134 + idx * stripe_w, 134), (134 + (idx + 1) * stripe_w - 4, 290), col, -1)
    else:
        cv2.rectangle(img, (134, 134), (1366, 290), palette["banner"], -1)
    cv2.circle(img, (540, 820), 200, palette["logo_main"], -1)
    cv2.circle(img, (540, 820), 120, CREAM_RGB, -1)
    cv2.rectangle(img, (440, 780), (920, 860), palette["logo_accent"], -1)
    cv2.rectangle(img, (740, 1320), (1260, 1700), palette["panel"], -1)
    cv2.rectangle(img, (240, 1500), (620, 1820), palette["subpanel"], -1)
    cv2.rectangle(img, (220, 1870), (1280, 1945), palette["footer"], -1)
    if back_accent:
        cv2.rectangle(img, (240, 1340), (620, 1460), (74, 158, 120), -1)
    for x1, y1, x2, y2, col in blocks:
        cv2.rectangle(img, (x1, y1), (x2, y2), col, -1)
    return img


def _checklist_face(seed: int, *, last_number: str) -> np.ndarray:
    """Uncut near-identical monochrome checklist layout differing only in one printed entry."""
    rng = np.random.default_rng(seed)
    ink = (50, 55, 65)
    img = np.full((2100, 1500, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(img, (80, 90), (1420, 2010), ink, 26)
    cv2.rectangle(img, (170, 200), (1330, 490), ink, -1)
    cv2.putText(img, "CHECKLIST", (215, 390), cv2.FONT_HERSHEY_DUPLEX, 3.6, CREAM_RGB, 8)
    for row in range(11):
        nums = [str(n) for n in rng.integers(100, 999, 5)]
        if row == 9:
            nums[-1] = last_number
        cv2.putText(img, " ".join(nums), (195, 640 + 108 * row), cv2.FONT_HERSHEY_DUPLEX, 2.6, ink, 6)
    cv2.rectangle(img, (170, 1810), (860, 1930), (115, 120, 130), -1)
    return img


def _page_2400x3200(card: np.ndarray, offset_y: int, *, offset_x: int = 450, seed: int = 10) -> Image.Image:
    rng = np.random.default_rng(seed)
    page = np.full((3200, 2400, 3), BACKING_RGB, dtype=np.uint8)
    noise = rng.integers(-3, 4, size=(3200, 2400, 3), dtype=np.int16)
    page = np.clip(page.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    ch, cw = card.shape[:2]
    src_y0, dst_y0 = max(0, -offset_y), max(0, offset_y)
    dst_y1 = min(3200, offset_y + ch)
    src_y1 = src_y0 + (dst_y1 - dst_y0)
    src_x0, dst_x0 = max(0, -offset_x), max(0, offset_x)
    dst_x1 = min(2400, offset_x + cw)
    src_x1 = src_x0 + (dst_x1 - dst_x0)
    page[dst_y0:dst_y1, dst_x0:dst_x1] = card[src_y0:src_y1, src_x0:src_x1]
    return Image.fromarray(page)


def _apply_wb(
    card: np.ndarray, gains: tuple[float, float, float], bias: tuple[int, int, int] = (0, 0, 0)
) -> np.ndarray:
    arr = card.astype(np.float32) * np.array(gains, dtype=np.float32) + np.array(bias, dtype=np.float32)
    return np.clip(arr, 0, 255).astype(np.uint8)


def _jpeg_roundtrip(image: Image.Image, quality: int = 78) -> Image.Image:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    with Image.open(buf) as decoded:
        return decoded.convert("RGB")


def _import_two_passes(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    preserve_a: bool = False,
    preserve_b: bool = False,
    dpi_a: int = 600,
    dpi_b: int = 600,
) -> tuple[Path, list[dict]]:
    dir_a, dir_b, lib = tmp_path / "pass_a", tmp_path / "pass_b", tmp_path / "lib"
    dir_a.mkdir()
    dir_b.mkdir()
    pass_a[0].save(dir_a / "scan_0001.jpg", quality=95, dpi=(dpi_a, dpi_a))
    pass_a[1].save(dir_a / "scan_0002.jpg", quality=95, dpi=(dpi_a, dpi_a))
    pass_b[0].save(dir_b / "scan_0001.jpg", quality=95, dpi=(dpi_b, dpi_b))
    pass_b[1].save(dir_b / "scan_0002.jpg", quality=95, dpi=(dpi_b, dpi_b))

    rows_a = capture.import_folder(dir_a, lib, "Box1", preserve_sides=preserve_a)
    cols, rows = read_catalogue(lib)
    rows[0].update(
        year="1981",
        brand="TOPPS",
        card_number="10",
        player="JOHN DOE",
        card_code="1981-TOPPS-10-DOE",
        read_by="manual",
    )
    measured = app_cards.measured_row(lib, rows[0])
    rows[0].update(measured)
    rows[0]["scan_grade"] = str(prices.scan_grade(rows[0]) or "")
    write_catalogue(lib, cols, rows)

    capture.import_folder(
        dir_b,
        lib,
        "Box1",
        preserve_sides=preserve_b,
        rescan={
            "second_look": duplicates.SECOND_LOOK_REVIEW,
            "rescan_target": rows_a[0]["card_id"],
            "rescan_stamp": rows_a[0]["scanned_at"],
            "rescan_code": "1981-TOPPS-10-DOE",
        },
    )
    cols, rows = read_catalogue(lib)
    rows[1].update(
        year="1981",
        brand="TOPPS",
        card_number="10",
        player="JOHN DOE",
        card_code="1981-TOPPS-10-DOE",
        read_by="manual",
    )
    write_catalogue(lib, cols, rows)
    return lib, read_catalogue(lib)[1]


def _assert_crossed_rejected(lib: Path, rows: list[dict]) -> None:
    first, second = rows
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, second["card_id"], first["card_id"])
        assert panel.get("unaligned"), f"Expected alignment to flag crossed sides, got {panel}"
        assert app_cards.borders_apart(lib, second, first) is None
        assert rescan_center.group_disagreement(lib, [first, second]) == "alignment"

        before = read_catalogue(lib)[1]
        with pytest.raises(ApiError) as exc:
            rescan_center.resolve(
                api,
                dict(
                    card_id=second["card_id"],
                    target_id=first["card_id"],
                    decision="link",
                    code=first["card_code"],
                    stamp=second["scanned_at"],
                    target_stamp=first["scanned_at"],
                ),
            )
        assert exc.value.status == 409
        assert read_catalogue(lib)[1] == before

        measured = app_cards.measured_row(lib, first, (second,))
        assert measured.get(scan_backing.COLUMN) == "alignment"
        assert not measured.get("corners_seen")
        assert not measured.get("centering_worst")

        # Already-linked legacy groups must also be held by grading evidence checks.
        linked = [
            first.copy(),
            second | {"duplicate": duplicates.RESCAN, "same_as": first["card_id"], "second_look": ""},
        ]
        holds = evidence_checks.holds(lib, linked, grading=True)
        assert holds.get(first["card_id"]) == "alignment"

        separated = rescan_center.resolve(
            api,
            dict(card_id=second["card_id"], stamp=second["scanned_at"], decision="separate"),
        )
        assert separated.get("check_pair") is True
        assert capture.pair_flagged(read_catalogue(lib)[1][1])


def _assert_genuine_allowed(lib: Path, rows: list[dict]) -> None:
    first, second = rows
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, second["card_id"], first["card_id"])
        assert not panel.get("unaligned"), f"Unexpected unaligned hold on genuine rescan: {panel}"
        assert not panel.get("print_conflict"), f"Unexpected print_conflict on genuine rescan: {panel}"
        assert rescan_center.group_disagreement(lib, [first, second]) == ""

        result = rescan_center.resolve(
            api,
            dict(
                card_id=second["card_id"],
                target_id=first["card_id"],
                decision="link",
                code=first["card_code"],
                stamp=second["scanned_at"],
                target_stamp=first["scanned_at"],
            ),
        )
        assert result["linked"] is True
        after = read_catalogue(lib)[1]
        measured = app_cards.measured_row(lib, after[0], (after[1],))
        assert measured.get(scan_backing.COLUMN) not in ("alignment", "print")


def test_clipped_folder_intake_crossed_sides_rejected(tmp_path):
    """Lead observation: 2400x3200 600dpi folder intake, clipped pass B flips picture_score."""
    front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)

    lib, rows = _import_two_passes(
        tmp_path,
        (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11)),
        (_page_2400x3200(front, -280, seed=20), _page_2400x3200(back, -280, seed=21)),
    )
    # Confirm picture_score genuinely swapped pass B's front/back while grayscale single-side checks stay green.
    with (
        Image.open(lib / rows[0]["front_file"]) as fa,
        Image.open(lib / rows[0]["back_file"]) as ba,
        Image.open(lib / rows[1]["front_file"]) as fb,
        Image.open(lib / rows[1]["back_file"]) as bb,
    ):
        fa_rgb = np.asarray(fa)[600:1000, 400:700].mean(axis=(0, 1))
        fb_rgb = np.asarray(fb)[400:800, 400:700].mean(axis=(0, 1))
        assert fa_rgb[0] > fa_rgb[2] + 30  # Pass A front is warm red (true front)
        assert fb_rgb[2] > fb_rgb[0] + 30  # Pass B front is cool blue (true back)
        assert defect_evidence.artwork_registration(fa, fb) == (0, False)
        assert defect_evidence.artwork_registration(ba, bb) == (0, False)
        assert not rescan_print.conflicting_print(fa, fb)
        assert not rescan_print.conflicting_print(ba, bb)

    _assert_crossed_rejected(lib, rows)


@pytest.mark.parametrize("clipped", [False, True])
def test_second_image_180_crossed_sides_rejected(tmp_path, clipped):
    """Opposite-edge 180-degree pass with crossed front/back (uncut and top-clipped)."""
    front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    offset_b = -280 if clipped else 550

    lib, rows = _import_two_passes(
        tmp_path,
        (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11)),
        (
            _page_2400x3200(np.rot90(back, 2), offset_b, seed=20),
            _page_2400x3200(np.rot90(front, 2), offset_b, seed=21),
        ),
        preserve_b=True,
    )
    _assert_crossed_rejected(lib, rows)


def test_mixed_clipping_crossed_sides_rejected(tmp_path):
    """Pass A bottom-clipped, pass B top-clipped, sides crossed via picture_score."""
    front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)

    lib, rows = _import_two_passes(
        tmp_path,
        (_page_2400x3200(front, 1350, seed=10), _page_2400x3200(back, 1350, seed=11)),
        (_page_2400x3200(front, -280, seed=20), _page_2400x3200(back, -280, seed=21)),
    )
    _assert_crossed_rejected(lib, rows)


@pytest.mark.parametrize("variant", ["color_only", "same_color_light_blocks", "mixed_turn_0_180"])
def test_outright_crossed_matched_prints_rejected(tmp_path, variant):
    """Uncut crossed prints covering pure color difference, same-color light blocks, and mixed 0/180 turns."""
    if variant == "color_only":
        front = _cream_face(1, FRONT_PALETTE, [])
        back = _cream_face(2, BACK_PALETTE, [])
        pass_b = (_page_2400x3200(back, 550, seed=20), _page_2400x3200(front, 550, seed=21))
    elif variant == "same_color_light_blocks":
        front = _cream_face(1, FRONT_PALETTE, SAME_COLOR_FRONT_BLOCKS)
        back = _cream_face(2, FRONT_PALETTE, SAME_COLOR_BACK_BLOCKS)
        pass_b = (_page_2400x3200(back, 550, seed=20), _page_2400x3200(front, 550, seed=21))
    else:
        front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
        back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
        pass_b = (_page_2400x3200(back, 550, seed=20), _page_2400x3200(np.rot90(front, 2), 550, seed=21))

    lib, rows = _import_two_passes(
        tmp_path,
        (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11)),
        pass_b,
        preserve_a=True,
        preserve_b=True,
    )
    _assert_crossed_rejected(lib, rows)


@pytest.mark.parametrize("mode", ["uncut_180", "clipped_180", "mixed_clipping", "dpi_300_vs_600"])
def test_genuine_rescans_with_rotation_clipping_and_dpi_allowed(tmp_path, mode):
    """Genuine non-crossed controls: 180-degree turns, clipping, mixed clipping, and 300-vs-600 dpi."""
    front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    dpi_b = 600
    if mode == "uncut_180":
        pass_a = (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11))
        pass_b = (
            _page_2400x3200(np.rot90(front, 2), 550, seed=20),
            _page_2400x3200(np.rot90(back, 2), 550, seed=21),
        )
    elif mode == "clipped_180":
        pass_a = (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11))
        pass_b = (
            _page_2400x3200(np.rot90(front, 2), -280, seed=20),
            _page_2400x3200(np.rot90(back, 2), -280, seed=21),
        )
    elif mode == "mixed_clipping":
        pass_a = (_page_2400x3200(front, 1350, seed=10), _page_2400x3200(back, 1350, seed=11))
        pass_b = (_page_2400x3200(front, -280, seed=20), _page_2400x3200(back, -280, seed=21))
    else:
        dpi_b = 300
        pass_a = (_page_2400x3200(front, 550, seed=10), _page_2400x3200(back, 550, seed=11))
        pass_b = (
            _page_2400x3200(front, 550, seed=20).resize((1200, 1600), Image.Resampling.LANCZOS),
            _page_2400x3200(back, 550, seed=21).resize((1200, 1600), Image.Resampling.LANCZOS),
        )

    lib, rows = _import_two_passes(tmp_path, pass_a, pass_b, preserve_a=True, preserve_b=True, dpi_b=dpi_b)
    _assert_genuine_allowed(lib, rows)


def test_genuine_uncut_near_identical_with_duplex_sensor_drift_allowed(tmp_path):
    """Near-identical front/back with opposite duplex WB drift, skew, blur and JPEG stays allowed."""
    side_a = _checklist_face(42, last_number="111")
    side_b = _checklist_face(42, last_number="999")
    # Pass A: sensor 1 warm (+8% R / -8% B) on front, sensor 2 cool on back.
    # Pass B (face-down, correctly ordered): sensor 2 cool on front, sensor 1 warm on back, plus skew & JPEG.
    fa_img = Image.fromarray(_apply_wb(side_a, (1.08, 1.0, 0.92), (6, 0, -6)))
    ba_img = Image.fromarray(_apply_wb(side_b, (0.92, 1.0, 1.08), (-6, 0, 6)))
    fb_img = _jpeg_roundtrip(
        Image.fromarray(_apply_wb(side_a, (0.92, 1.0, 1.08), (-6, 0, 6))).rotate(2.0, fillcolor=CREAM_RGB)
    )
    bb_img = _jpeg_roundtrip(
        Image.fromarray(_apply_wb(side_b, (1.08, 1.0, 0.92), (6, 0, -6)))
        .rotate(-2.0, fillcolor=CREAM_RGB)
        .filter(ImageFilter.GaussianBlur(1.5))
    )

    lib = tmp_path / "lib"
    (lib / "images").mkdir(parents=True)
    rows = []
    for idx, (f_im, b_im) in enumerate(((fa_img, ba_img), (fb_img, bb_img))):
        f_rel, b_rel = f"images/f{idx}.jpg", f"images/b{idx}.jpg"
        f_im.save(lib / f_rel, quality=95)
        b_im.save(lib / b_rel, quality=95)
        rows.append(
            dict(
                card_id=f"c-{idx}",
                batch="Box1",
                position=str(idx + 1),
                card_code="1981-TOPPS-99-CHECKLIST",
                player="CHECKLIST",
                front_file=f_rel,
                back_file=b_rel,
                capture_source="photo",
                scanned_at=f"2026-01-0{idx + 1}",
                second_look=duplicates.SECOND_LOOK_REVIEW if idx else "",
            )
        )
    write_catalogue(lib, list(rows[0]), rows)
    _assert_genuine_allowed(lib, read_catalogue(lib)[1])


def test_shared_back_different_fronts_reports_front_conflict_without_false_cross(tmp_path):
    """Two distinct cards sharing an identical generic back must still fail on front, not claim crossed."""
    front_a = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    front_b = _cream_face(
        7,
        FRONT_PALETTE,
        [(240, 440, 700, 720, (190, 90, 68)), (820, 960, 1260, 1240, (160, 70, 55))],
        top_stripes=TOP_STRIPES,
    )
    shared_back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)

    lib, rows = _import_two_passes(
        tmp_path,
        (_page_2400x3200(front_a, 550, seed=10), _page_2400x3200(shared_back, 550, seed=11)),
        (_page_2400x3200(front_b, 550, seed=20), _page_2400x3200(shared_back, 550, seed=21)),
        preserve_a=True,
        preserve_b=True,
    )
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, rows[1]["card_id"], rows[0]["card_id"])
        assert panel.get("unaligned") == ["front"] or panel.get("print_conflict") == ["front"]
        with pytest.raises(ApiError) as exc:
            rescan_center.resolve(
                api,
                dict(
                    card_id=rows[1]["card_id"],
                    target_id=rows[0]["card_id"],
                    decision="link",
                    code=rows[0]["card_code"],
                    stamp=rows[1]["scanned_at"],
                    target_stamp=rows[0]["scanned_at"],
                ),
            )
        assert exc.value.status == 409


def test_single_sided_and_uniform_faces_abstain_without_false_cross(tmp_path):
    """Missing back or uniform-interior faces must abstain cleanly rather than trigger cross-side holds."""
    front = Image.fromarray(_cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES))
    uniform = Image.new("RGB", (600, 840), CREAM_RGB)

    lib = tmp_path / "lib"
    (lib / "images").mkdir(parents=True)
    front.save(lib / "images/f0.jpg", quality=95)
    front.save(lib / "images/f1.jpg", quality=95)
    uniform.save(lib / "images/u0.jpg", quality=95)
    uniform.save(lib / "images/u1.jpg", quality=95)
    rows = [
        dict(
            card_id="s-0",
            batch="Box1",
            position="1",
            card_code="1981-TOPPS-10-DOE",
            player="JOHN DOE",
            front_file="images/f0.jpg",
            back_file="images/u0.jpg",
            capture_source="photo",
            scanned_at="2026-01-01",
            second_look="",
        ),
        dict(
            card_id="s-1",
            batch="Box1",
            position="2",
            card_code="1981-TOPPS-10-DOE",
            player="JOHN DOE",
            front_file="images/f1.jpg",
            back_file="images/u1.jpg",
            capture_source="photo",
            scanned_at="2026-01-02",
            second_look=duplicates.SECOND_LOOK_REVIEW,
        ),
    ]
    write_catalogue(lib, list(rows[0]), rows)
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "s-1", "s-0")
        assert not panel.get("unaligned") and not panel.get("print_conflict")


def test_one_side_rotated_despite_identical_feed_markers(tmp_path):
    """Matching fronts and matching backs can still contradict a physical duplex turn."""
    front = _cream_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _cream_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    first = (_page_2400x3200(front, 550, seed=31), _page_2400x3200(back, 550, seed=32))
    later = (_page_2400x3200(front, 550, seed=33), _page_2400x3200(np.rot90(back, 2), 550, seed=34))
    lib, rows = _import_two_passes(tmp_path, first, later, preserve_a=True, preserve_b=True)
    assert app_cards.measured_row(lib, rows[0], (rows[1],)) == {scan_backing.COLUMN: "alignment"}
    _assert_crossed_rejected(lib, rows)


@pytest.mark.parametrize("which", range(4))
def test_crossed_comparison_rechecks_each_file_and_caches_only_the_verdict(tmp_path, monkeypatch, which):
    files = [tmp_path / f"{idx}.png" for idx in range(4)]
    for idx, path in enumerate(files):
        Image.new("RGB", (460, 600), (80 + idx, 95, 95)).save(path)
    rows = [dict(front_file=front.name, back_file=back.name)
            for front, back in ((files[0], files[1]), (files[2], files[3]))]
    calls, opened_files = [], []
    open_image = Image.open

    def record(path, *a, **kw):
        opened_files.append(path)
        return open_image(path, *a, **kw)

    monkeypatch.setattr(Image, "open", record)

    def veto(*opened):
        calls.append([face.getpixel((0, 0))[0] for face in opened])
        return 150 in calls[-1]

    monkeypatch.setattr(app_cards.crossed_sides, "crossed_sides", veto)
    for _ in range(2):
        assert rescan_center._compare_sources(tmp_path, *rows) == {"half_turn": []}
    assert calls == [[80, 81, 82, 83]]
    assert sorted(opened_files) == sorted(files)
    Image.new("RGB", (460, 600), (150, 95, 95)).save(files[which])
    assert rescan_center._compare_sources(tmp_path, *rows) == {"half_turn": [], "unaligned": ["front", "back"]}
    assert len(calls) == 2 and calls[-1][which] == 150
    assert sorted(opened_files) == sorted(2 * files)


def test_reject_mid_comparison_file_change_before_display_or_link(tmp_path, monkeypatch):
    files = [tmp_path / f"{idx}.png" for idx in range(4)]
    for path in files:
        Image.new("RGB", (460, 600), (80, 95, 95)).save(path)
    rows = [dict(front_file=front.name, back_file=back.name)
            for front, back in ((files[0], files[1]), (files[2], files[3]))]

    def change(*opened):
        Image.new("RGB", (460, 600), (150, 95, 95)).save(files[0])
        return False

    monkeypatch.setattr(app_cards.crossed_sides, "crossed_sides", change)
    with pytest.raises(ApiError, match="changed while comparing") as error:
        rescan_center._compare_sources(tmp_path, *rows)
    assert error.value.status == 409
