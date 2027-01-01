"""Known duplex feed contradictions on unregistered blank/uniform faces."""

from __future__ import annotations

import hashlib
import io
from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    rescan_center,
    scan_backing,
    scanner_evidence,
    scans,
)
from card_grading.app_settings import ApiError, read_catalogue, write_catalogue

CREAM = (242, 236, 218)


@pytest.fixture(autouse=True)
def _block_scanner(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware access during offline test")

    for name in (
        "scanner_installed",
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)


def _textured_face(seed: int = 1, size: tuple[int, int] = (750, 1050)) -> Image.Image:
    w, h = size
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), CREAM, dtype=np.uint8)
    img = np.clip(img.astype(np.int16) + rng.integers(-4, 5, img.shape), 0, 255).astype(np.uint8)
    cv2.rectangle(img, (40, 40), (w - 40, h - 40), (190, 50, 40), 18)
    cv2.circle(img, (w // 2, h // 3), min(w, h) // 4, (220, 140, 40), -1)
    cv2.rectangle(img, (80, int(h * 0.65)), (w - 80, h - 70), (35, 90, 165), -1)
    cv2.putText(img, "PETE ROSE", (110, int(h * 0.78)), cv2.FONT_HERSHEY_DUPLEX, 1.5, (245, 240, 220), 4)
    return Image.fromarray(img)


def _uniform_face(size: tuple[int, int] = (750, 1050), *, seed: int | None = None) -> Image.Image:
    w, h = size
    arr = np.full((h, w, 3), CREAM, dtype=np.uint8)
    if seed is not None:
        rng = np.random.default_rng(seed)
        arr = np.clip(arr.astype(np.int16) + rng.integers(-1, 2, arr.shape), 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _symmetric_face(size: tuple[int, int] = (750, 1050)) -> Image.Image:
    """180-degree symmetric textured artwork: detailed, but 0 vs 180 registration ties."""
    w, h = size
    arr = np.full((h, w, 3), CREAM, dtype=np.uint8)
    cv2.rectangle(arr, (60, 60), (w - 60, h - 60), (45, 65, 90), 22)
    cv2.rectangle(arr, (160, 220), (w - 160, h - 220), (165, 70, 55), -1)
    cv2.circle(arr, (w // 2, h // 2), min(w, h) // 5, (235, 225, 195), -1)
    return Image.fromarray(arr)


def _jpeg_bytes(image: Image.Image, *, edge: str = "", dpi: int | None = 300) -> bytes:
    copy = image.copy()
    if edge:
        scans.mark_edge(copy, edge)
    buf = io.BytesIO()
    kw: dict = {"format": "JPEG", "quality": 95}
    if dpi is not None:
        kw["dpi"] = (dpi, dpi)
    if comment := copy.info.get("comment"):
        kw["comment"] = comment
    copy.save(buf, **kw)
    return buf.getvalue()


def _make_library(
    tmp_path: Path,
    c1_f: bytes,
    c1_b: bytes | None,
    c2_f: bytes,
    c2_b: bytes | None,
    *,
    dpi1: str = "300",
    dpi2: str = "300",
    share_back_path: bool = False,
) -> tuple[Path, list[dict]]:
    lib = tmp_path / "lib"
    (lib / "images/Box1").mkdir(parents=True, exist_ok=True)
    (lib / "images/Box1/c1_f.jpg").write_bytes(c1_f)
    (lib / "images/Box1/c2_f.jpg").write_bytes(c2_f)
    b1_rel = b2_rel = ""
    if c1_b is not None:
        b1_rel = "images/Box1/c1_b.jpg"
        (lib / b1_rel).write_bytes(c1_b)
    if c2_b is not None:
        if share_back_path and b1_rel:
            b2_rel = b1_rel
        else:
            b2_rel = "images/Box1/c2_b.jpg"
            (lib / b2_rel).write_bytes(c2_b)

    rows = [
        dict(
            card_id="c1",
            batch="Box1",
            card_code="1981-TOPPS-10-DOE",
            player="JOHN DOE",
            front_file="images/Box1/c1_f.jpg",
            back_file=b1_rel,
            dpi=dpi1,
            scanned_at="2026-01-01",
            second_look="",
        ),
        dict(
            card_id="c2",
            batch="Box1",
            card_code="1981-TOPPS-10-DOE",
            player="JOHN DOE",
            front_file="images/Box1/c2_f.jpg",
            back_file=b2_rel,
            dpi=dpi2,
            scanned_at="2026-01-02",
            second_look=duplicates.SECOND_LOOK_REVIEW,
            rescan_target="c1",
            rescan_stamp="2026-01-01",
            rescan_code="1981-TOPPS-10-DOE",
        ),
    ]
    write_catalogue(lib, list(rows[0]), rows)
    return lib, read_catalogue(lib)[1]


def _file_snapshots(lib: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in sorted((lib / "images").rglob("*.jpg"))}


def _assert_conflict_blocked(
    lib: Path,
    rows: list[dict],
    *,
    check_measured_row: bool = True,
    expected_hold: str = "alignment",
) -> None:
    before_rows = read_catalogue(lib)[1]
    before_files = _file_snapshots(lib)
    with closing(app.CardApp(lib, "", "")) as api:
        align = rescan_center.alignment(api, "c2", "c1")
        assert align.get("unaligned") == ["front", "back"], f"Expected conflict, got {align}"
        assert align.get("half_turn") == []
        assert rescan_center.group_disagreement(lib, rows) == "alignment"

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
        assert read_catalogue(lib)[1] == before_rows
        assert _file_snapshots(lib) == before_files

        if check_measured_row:
            measured = app_cards.measured_row(lib, rows[0], (rows[1],))
            assert measured.get(scan_backing.COLUMN) == "alignment"

        # Already-linked legacy groups must also be held by grading evidence checks.
        linked = [
            rows[0].copy(),
            rows[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""},
        ]
        holds = evidence_checks.holds(lib, linked, grading=True)
        assert holds.get("c1") == expected_hold

        # Separate must flag pair review and retain all original files intact.
        sep = rescan_center.resolve(api, dict(card_id="c2", stamp="2026-01-02", decision="separate"))
        assert sep.get("check_pair") is True
        after_sep = read_catalogue(lib)[1]
        assert capture.pair_flagged(after_sep[1])
        assert not capture.pair_flagged(after_sep[0])
        assert _file_snapshots(lib) == before_files

        activity.undo(api, {"id": sep["activity_id"]})
        assert [{k: v for k, v in r.items() if v} for r in read_catalogue(lib)[1]] == [
            {k: v for k, v in r.items() if v} for r in before_rows
        ]


def _assert_no_feed_conflict(
    lib: Path,
    rows: list[dict],
    *,
    expected_half_turn: list[str] | None = None,
    expect_measured_alignment_hold: bool | None = None,
) -> None:
    before_files = _file_snapshots(lib)
    with closing(app.CardApp(lib, "", "")) as api:
        align = rescan_center.alignment(api, "c2", "c1")
        assert not align.get("unaligned"), f"Unexpected unaligned hold: {align}"
        assert not align.get("print_conflict"), f"Unexpected print conflict: {align}"
        if expected_half_turn is not None:
            assert align.get("half_turn") == expected_half_turn
        assert rescan_center.group_disagreement(lib, rows) == ""

        if expect_measured_alignment_hold is True:
            assert app_cards.measured_row(lib, rows[0], (rows[1],)).get(scan_backing.COLUMN) == "alignment"
        elif expect_measured_alignment_hold is False:
            assert app_cards.measured_row(lib, rows[0], (rows[1],)).get(scan_backing.COLUMN) != "alignment"

        # Separate decision must not falsely flag pair review.
        sep = rescan_center.resolve(api, dict(card_id="c2", stamp="2026-01-02", decision="separate"))
        assert not sep.get("check_pair")
        assert not capture.pair_flagged(read_catalogue(lib)[1][1])
        assert _file_snapshots(lib) == before_files


@pytest.mark.parametrize("front_mode", ["rotated_180_top", "upright_bottom", "sideways_right", "sideways_left"])
@pytest.mark.parametrize("blank_seed", [None, 7])
def test_identical_blank_back_digest_blocks_nonzero_front_feed_change(tmp_path, front_mode, blank_seed):
    """Reusing an identical blank-back file digest cannot bypass a non-zero front feed change."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    if front_mode == "rotated_180_top":
        f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    elif front_mode == "upright_bottom":
        f2 = _jpeg_bytes(front, edge="bottom")
    elif front_mode == "sideways_right":
        f2 = _jpeg_bytes(front, edge="right")
    else:
        f2 = _jpeg_bytes(front, edge="left")

    blank_bytes = _jpeg_bytes(_uniform_face(seed=blank_seed), edge="top")
    assert hashlib.sha256(blank_bytes).hexdigest() == hashlib.sha256(blank_bytes).hexdigest()
    lib, rows = _make_library(tmp_path, f1, blank_bytes, f2, blank_bytes)
    _assert_conflict_blocked(lib, rows)


def test_identical_blank_front_digest_blocks_nonzero_back_feed_change(tmp_path):
    """Symmetry: blank/uniform front with identical file digest cannot bypass a back feed conflict."""
    back = _textured_face(2)
    b1 = _jpeg_bytes(back, edge="top")
    b2 = _jpeg_bytes(back.rotate(180, expand=True), edge="top")
    blank_bytes = _jpeg_bytes(_uniform_face(seed=11), edge="top")
    lib, rows = _make_library(tmp_path, blank_bytes, b1, blank_bytes, b2)
    _assert_conflict_blocked(lib, rows)


def test_repro_5_orthogonal_90_degree_blank_back_blocked(tmp_path):
    """Exact repro_5 blank_diff_noise_90_orthogonal_conflict case must be blocked everywhere."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(_uniform_face(), edge="top")
    b2 = _jpeg_bytes(_uniform_face(seed=7), edge="left")
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    _assert_conflict_blocked(lib, rows)


@pytest.mark.parametrize("front_change", [0, 2])
@pytest.mark.parametrize("bad_size,bad_edge", [
    ((750, 1050), "left"),
    ((750, 1050), "right"),
    ((1050, 750), "top"),
    ((1050, 750), "bottom"),
])
@pytest.mark.parametrize("dpi", [300, None])
def test_impossible_90_degree_blank_back_blocked_all_orientations(tmp_path, front_change, bad_size, bad_edge, dpi):
    """Portrait and landscape blank backs whose leading edge is orthogonal to front are blocked."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top", dpi=dpi)
    f2_img = front.rotate(180, expand=True) if front_change == 2 else front
    f2 = _jpeg_bytes(f2_img, edge="top", dpi=dpi)
    b1 = _jpeg_bytes(_uniform_face((750, 1050), seed=3), edge="top", dpi=dpi)
    b2 = _jpeg_bytes(_uniform_face(bad_size, seed=9), edge=bad_edge, dpi=dpi)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2, dpi1=str(dpi or ""), dpi2=str(dpi or ""))
    _assert_conflict_blocked(lib, rows)


@pytest.mark.parametrize("bad_size,bad_edge", [
    ((750, 1050), "top"),
    ((750, 1050), "bottom"),
    ((1050, 750), "right"),
    ((1050, 750), "left"),
])
@pytest.mark.parametrize("dpi", [300, None])
def test_sideways_front_conflicts_with_short_edge_blank_back(tmp_path, bad_size, bad_edge, dpi):
    """When front switched to long-edge-first (sideways), a short-edge-first blank back is impossible."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top", dpi=dpi)
    f2 = _jpeg_bytes(front, edge="right", dpi=dpi)  # sideways pass cropped upright -> change_f = 1
    b1 = _jpeg_bytes(_uniform_face((750, 1050), seed=3), edge="top", dpi=dpi)
    b2 = _jpeg_bytes(_uniform_face(bad_size, seed=9), edge=bad_edge, dpi=dpi)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2, dpi1=str(dpi or ""), dpi2=str(dpi or ""))
    _assert_conflict_blocked(lib, rows)


def test_pass1_corrupted_90_degree_blank_back_also_blocked(tmp_path):
    """Symmetry across passes: conflict is caught even if Pass 1 has the orthogonal blank marker."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="left")
    b2 = _jpeg_bytes(_uniform_face(seed=9), edge="top")
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    _assert_conflict_blocked(lib, rows)


def test_both_faces_blank_orthogonal_90_degree_blocked(tmp_path):
    """Even when neither face can register artwork, an impossible 90-degree relationship is blocked."""
    f1 = _jpeg_bytes(_uniform_face(seed=1), edge="top")
    f2 = _jpeg_bytes(_uniform_face(seed=2), edge="top")
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="top")
    b2 = _jpeg_bytes(_uniform_face(seed=4), edge="left")
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_conflict_blocked(lib, rows)


def test_blank_front_impossible_90_degree_against_textured_back_blocked(tmp_path):
    """Symmetry: unregistered blank front with orthogonal feed marker against textured back is blocked."""
    back = _textured_face(2)
    b1 = _jpeg_bytes(back, edge="top")
    f1 = _jpeg_bytes(_uniform_face(seed=3), edge="top")
    f2 = _jpeg_bytes(_uniform_face(seed=9), edge="right")
    lib, rows = _make_library(tmp_path, f1, b1, f2, b1)
    _assert_conflict_blocked(lib, rows)


def test_mixed_300_and_600_dpi_impossible_90_degree_blocked(tmp_path):
    """Mixed 300 dpi and 600 dpi passes still catch an impossible 90-degree blank back."""
    front300 = _textured_face(1, (750, 1050))
    front600 = front300.resize((1500, 2100), Image.Resampling.LANCZOS)
    f1 = _jpeg_bytes(front300, edge="top", dpi=300)
    f2 = _jpeg_bytes(front600, edge="top", dpi=600)
    b1 = _jpeg_bytes(_uniform_face((750, 1050), seed=3), edge="top", dpi=300)
    b2 = _jpeg_bytes(_uniform_face((1500, 2100), seed=9), edge="left", dpi=600)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2, dpi1="300", dpi2="600")
    _assert_conflict_blocked(lib, rows)


def test_symmetric_180_artwork_identical_digest_conflict_blocked(tmp_path):
    """A 180-symmetric face whose registration ties (failed=True, a==b) still enforces identical-digest conflicts."""
    front = _textured_face(1)
    sym = _symmetric_face()
    f1 = _jpeg_bytes(front, edge="top")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    s = _jpeg_bytes(sym, edge="top")
    lib, rows = _make_library(tmp_path, f1, s, f2, s)
    _assert_conflict_blocked(lib, rows)


def test_calibrated_both_passes_orthogonal_blocked(tmp_path):
    """When both calibrated passes disagree on short vs long leading edge between front and back, block."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top", dpi=300)
    f2 = _jpeg_bytes(front, edge="right", dpi=300)
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="left", dpi=300)
    b2 = _jpeg_bytes(_uniform_face(seed=9), edge="top", dpi=300)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_conflict_blocked(lib, rows)


def test_physically_unknowable_uniform_back_0_vs_180_not_guessed(tmp_path):
    """Uniform top vs bottom with delta_f=0 is indistinguishable from rotated_card(b1, 180); do not guess."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    b1_img = _uniform_face()
    scans.mark_edge(b1_img, "top")
    b2_img = scans.rotated_card(b1_img, 180)
    assert scans.feed_edge(b2_img) == "bottom"
    b1 = _jpeg_bytes(b1_img, edge="top")
    b2 = _jpeg_bytes(b2_img, edge="bottom")
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    # Alignment abstains on 0 vs 180, while measured_row keeps its strict alignment gate (not relaxed).
    _assert_no_feed_conflict(lib, rows, expected_half_turn=[], expect_measured_alignment_hold=True)


@pytest.mark.parametrize("front_variant", ["rotated_180_top", "upright_bottom"])
@pytest.mark.parametrize("back_edge", ["top", "bottom"])
def test_genuine_opposite_edge_with_distinct_uniform_back_not_blocked(tmp_path, front_variant, back_edge):
    """Distinct uniform back scans in a genuine opposite-edge pass are not blocked by guessing 0 vs 180."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    if front_variant == "rotated_180_top":
        f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
        expected_turn = ["front"]
    else:
        f2 = _jpeg_bytes(front, edge="bottom")
        expected_turn = []
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="top")
    b2 = _jpeg_bytes(_uniform_face(seed=9), edge=back_edge)
    assert hashlib.sha256(b1).hexdigest() != hashlib.sha256(b2).hexdigest()
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    # Measurement gate remains strict (unregistered distinct blank back still holds measured_row).
    _assert_no_feed_conflict(lib, rows, expected_half_turn=expected_turn, expect_measured_alignment_hold=True)


@pytest.mark.parametrize("front_rot", [0, 90, 180, 270])
def test_harmless_repeat_identical_blank_back_digest_allowed(tmp_path, front_rot):
    """Harmless repeat (delta_f=0 across any front rotation) with identical blank back digest stays allowed."""
    front = _textured_face(1)
    scans.mark_edge(front, "top")
    f1 = _jpeg_bytes(front, edge="top")
    f2_img = scans.rotated_card(front, front_rot)
    f2 = _jpeg_bytes(f2_img, edge=scans.feed_edge(f2_img))
    blank_bytes = _jpeg_bytes(_uniform_face(seed=5), edge="top")
    lib, rows = _make_library(tmp_path, f1, blank_bytes, f2, blank_bytes)
    expected_turn = ["front"] if front_rot == 180 else []
    _assert_no_feed_conflict(lib, rows, expected_half_turn=expected_turn, expect_measured_alignment_hold=False)


@pytest.mark.parametrize("back_rot", [0, 90, 180, 270])
def test_all_four_legitimate_rotations_of_distinct_blank_back_allowed(tmp_path, back_rot):
    """Rotating a distinct blank back by 0/90/180/270 via rotated_card keeps a valid feed relationship."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="top")
    b2_base = _uniform_face(seed=9)
    scans.mark_edge(b2_base, "top")
    b2_rot = scans.rotated_card(b2_base, back_rot)
    b2 = _jpeg_bytes(b2_rot, edge=scans.feed_edge(b2_rot))
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    _assert_no_feed_conflict(lib, rows, expected_half_turn=[])


@pytest.mark.parametrize("back_size,back_edge", [
    ((750, 1050), "right"),
    ((750, 1050), "left"),
    ((1050, 750), "bottom"),
    ((1050, 750), "top"),
])
def test_legitimate_sideways_pass_all_four_blank_back_rotations_allowed(tmp_path, back_size, back_edge):
    """Genuine long-edge-first (sideways) pass with blank back stored in any of 4 rotations stays allowed."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    f2 = _jpeg_bytes(front, edge="right")  # sideways pass turned upright by _page_crop
    b1 = _jpeg_bytes(_uniform_face((750, 1050), seed=3), edge="top")
    b2 = _jpeg_bytes(_uniform_face(back_size, seed=9), edge=back_edge)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_no_feed_conflict(lib, rows, expected_half_turn=[])


def test_horizontal_back_convention_1981_topps_style_allowed(tmp_path):
    """Landscape-rotated back (1050x750, right) paired with portrait raw back (750x1050, top) stays allowed."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    b1 = _jpeg_bytes(_uniform_face((1050, 750), seed=3), edge="right")
    b2 = _jpeg_bytes(_uniform_face((750, 1050), seed=9), edge="top")
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_no_feed_conflict(lib, rows, expected_half_turn=["front"])


@pytest.mark.parametrize("clipped_h", [1400, 900])
def test_severely_clipped_past_square_blank_back_turned_upright_allowed(tmp_path, clipped_h):
    """A top-first blank back clipped past square and turned upright by _page_crop (right) stays allowed."""
    front = _textured_face(1, (1500, 2100))
    f1 = _jpeg_bytes(front, edge="top", dpi=600)
    f2 = _jpeg_bytes(front.crop((0, 550, 1500, 2100)), edge="top", dpi=600)  # 1500x1550 portrait
    b1 = _jpeg_bytes(_uniform_face((1500, 2100), seed=3), edge="top", dpi=600)
    # Raw 1500xclipped_h top-first crop turned 90 CW by _page_crop -> (clipped_h, 1500) with edge="right".
    b2 = _jpeg_bytes(_uniform_face((clipped_h, 1500), seed=9), edge="right", dpi=600)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2, dpi1="600", dpi2="600")
    _assert_no_feed_conflict(lib, rows, expected_half_turn=[])


def test_square_uniform_back_abstains_without_false_90_conflict(tmp_path):
    """Square blank backs cannot rule out a 90-degree turn when file digests differ."""
    front = _textured_face(1, (600, 600))
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(_uniform_face((600, 600), seed=3), edge="top")
    b2 = _jpeg_bytes(_uniform_face((600, 600), seed=9), edge="left")
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    _assert_no_feed_conflict(lib, rows, expected_half_turn=[])


def test_unmarked_photos_and_single_sided_abstain_cleanly(tmp_path):
    """Photos without feed markers and single-sided records must never trigger a feed conflict."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="", dpi=None)
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="", dpi=None)
    blank = _jpeg_bytes(_uniform_face(seed=3), edge="", dpi=None)
    lib, rows = _make_library(tmp_path / "photos", f1, blank, f2, blank, dpi1="", dpi2="")
    _assert_no_feed_conflict(lib, rows, expected_half_turn=["front"])

    # Single-sided scan with feed marker on front only
    f1_m = _jpeg_bytes(front, edge="top")
    f2_m = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    lib2, rows2 = _make_library(tmp_path / "single", f1_m, None, f2_m, None)
    _assert_no_feed_conflict(lib2, rows2, expected_half_turn=["front"])


def test_genuine_supported_opposite_textured_scan_still_links_and_measures(tmp_path):
    """Genuine opposite-edge scan with textured front and back continues to link and measure cleanly."""
    front = _textured_face(1)
    back = _textured_face(2)
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(back, edge="top")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    b2 = _jpeg_bytes(back.rotate(180, expand=True), edge="top")
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    with closing(app.CardApp(lib, "", "")) as api:
        align = rescan_center.alignment(api, "c2", "c1")
        assert align == {"half_turn": ["front", "back"]}
        assert rescan_center.group_disagreement(lib, rows) == ""
        linked = rescan_center.resolve(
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
        assert linked["linked"] is True
        after = read_catalogue(lib)[1]
        assert app_cards.measured_row(lib, after[0], (after[1],)).get(scan_backing.COLUMN) not in ("alignment", "print")


def test_shared_blank_back_path_blocks_nonzero_front_feed_change(tmp_path):
    """Sharing the exact same blank-back file path cannot bypass a non-zero front feed change."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    blank_bytes = _jpeg_bytes(_uniform_face(seed=5), edge="top")
    lib, rows = _make_library(tmp_path, f1, blank_bytes, f2, blank_bytes, share_back_path=True)
    # Shared working paths trigger the stricter "pair" hold in evidence_checks.holds.
    _assert_conflict_blocked(lib, rows, expected_hold="pair")


def test_opposite_long_edge_sideways_pass_distinguishes_genuine_from_digest_and_90_conflicts(tmp_path):
    """Opposite long-edge passes allow distinct uniform backs, while blocking identical digests or short-edge backs."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="right")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="right")  # change_f = 2
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="right")
    b2_distinct = _jpeg_bytes(_uniform_face(seed=9), edge="right")
    b2_short = _jpeg_bytes(_uniform_face(seed=9), edge="top")

    lib_ok, rows_ok = _make_library(tmp_path / "ok", f1, b1, f2, b2_distinct)
    _assert_no_feed_conflict(lib_ok, rows_ok, expected_half_turn=["front"], expect_measured_alignment_hold=True)

    lib_dup, rows_dup = _make_library(tmp_path / "dup", f1, b1, f2, b1)
    _assert_conflict_blocked(lib_dup, rows_dup)

    lib_ortho, rows_ortho = _make_library(tmp_path / "ortho", f1, b1, f2, b2_short)
    _assert_conflict_blocked(lib_ortho, rows_ortho)


def test_mildly_clipped_impossible_90_degree_blank_back_blocked(tmp_path):
    """A mildly clipped blank back (1500x1800) with orthogonal left edge still conflicts with top-first front."""
    front = _textured_face(1, (1500, 2100))
    f1 = _jpeg_bytes(front, edge="top", dpi=600)
    f2 = _jpeg_bytes(front.crop((0, 300, 1500, 2100)), edge="top", dpi=600)  # 1500x1800 portrait
    b1 = _jpeg_bytes(_uniform_face((1500, 2100), seed=3), edge="top", dpi=600)
    b2 = _jpeg_bytes(_uniform_face((1500, 1800), seed=9), edge="left", dpi=600)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2, dpi1="600", dpi2="600")
    _assert_conflict_blocked(lib, rows)


def test_pure_dpi_scale_error_does_not_masquerade_as_orthogonal_alignment_conflict(tmp_path):
    """A half-size DPI/scale error with matching top feed edges is left to scale checks, not 90-deg alignment."""
    front = _textured_face(1, (750, 1050))
    f1 = _jpeg_bytes(front, edge="top", dpi=300)
    b1 = _jpeg_bytes(_uniform_face((750, 1050), seed=3), edge="top", dpi=300)
    b2 = _jpeg_bytes(_uniform_face((750, 1050), seed=9), edge="top", dpi=600)  # wrong DPI tag: 1.25" x 1.75"
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2, dpi1="300", dpi2="300")
    assert rescan_center._compare_sources(lib, rows[0], rows[1]) == {"half_turn": []}
    assert app_cards.measured_row(lib, rows[0], (rows[1],)) == {scan_backing.COLUMN: "scale"}


def test_join_never_auto_links_conflicting_blank_back_scan(tmp_path):
    """Automatic second-look join never associates a scan with an unregistered blank-back feed conflict."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="top")
    b2 = _jpeg_bytes(_uniform_face(seed=9), edge="left")
    lib, rows = _make_library(tmp_path, f1, b1, f1, b2)
    rows[1]["second_look"] = duplicates.SECOND_LOOK_WAITING
    write_catalogue(lib, list(rows[0]), rows)
    before_files = _file_snapshots(lib)
    with closing(app.CardApp(lib, "", "")) as api:
        rescan_center.join(api, app.Job("Check", False))
        after = read_catalogue(lib)[1]
        assert after[1]["second_look"] == duplicates.SECOND_LOOK_REVIEW
        assert not after[1].get("same_as")
        assert _file_snapshots(lib) == before_files


def test_mid_comparison_file_change_raises_conflict_without_caching(tmp_path, monkeypatch):
    """Mutating an unregistered blank file during comparison must raise 409 and never cache a verdict."""
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top")
    f2 = _jpeg_bytes(front.rotate(180, expand=True), edge="top")
    b_same = _jpeg_bytes(_uniform_face(seed=5), edge="top")
    b_other = _jpeg_bytes(_uniform_face(seed=9), edge="top")
    lib, rows = _make_library(tmp_path, f1, b_same, f2, b_same)

    real_digest = scanner_evidence._digest_at
    mutated = False

    def mutate_once(path: Path, stamp: tuple) -> str:
        nonlocal mutated
        if not mutated and path.name == "c2_b.jpg":
            mutated = True
            path.write_bytes(b_other)
        return real_digest(path, stamp)

    monkeypatch.setattr(scanner_evidence, "_digest_at", mutate_once)
    with pytest.raises(ApiError, match="changed while comparing") as exc:
        rescan_center._compare_sources(lib, rows[0], rows[1])
    assert exc.value.status == 409
    assert mutated is True
    # After mutation to distinct blank back, fresh comparison sees the new file cleanly.
    assert rescan_center._compare_sources(lib, rows[0], rows[1]) == {"half_turn": ["front"]}
