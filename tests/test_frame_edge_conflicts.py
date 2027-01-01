"""Regression and matched-control tests for framed backing, tied header conflicts, and feed trials."""

from __future__ import annotations

import io
import json
from contextlib import closing

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    confidence,
    defects,
    grader,
    identify,
    prices,
    print_frame,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_framed_rotation import BACKING, scan
from test_print_frame import card
from test_set_page_review import _open_app


@pytest.fixture(autouse=True)
def _stub_hardware(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Forbidden hardware/network call")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _to_jpeg(image: Image.Image, *, quality: int = 85, dpi: int = 600) -> Image.Image:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality, dpi=(dpi, dpi))
    buf.seek(0)
    out = Image.open(buf)
    out.load()
    return out


def _spaced_header_letters(cut: Image.Image, colour: tuple[int, int, int], *, full_width: bool = False) -> Image.Image:
    arr = np.asarray(cut).copy()
    _, width, _ = arr.shape
    lo, hi = (int(width * 0.04), int(width * 0.96)) if full_width else (int(width * 0.25), int(width * 0.75))
    count = 10 if full_width else 5
    for idx in range(count):
        x0 = lo + idx * (hi - lo) // count
        x1 = x0 + int((hi - lo) / count * 0.62)
        arr[0:8, x0:x1] = colour
    return Image.fromarray(arr)


def _solid_header_band(cut: Image.Image, colour: tuple[int, int, int], *, edge_to_edge: bool = False) -> Image.Image:
    arr = np.asarray(cut).copy()
    _, width, _ = arr.shape
    if edge_to_edge:
        arr[0:5, :] = colour
    else:
        arr[0:5, int(width * 0.22):int(width * 0.78)] = colour
    return Image.fromarray(arr)


def _crop_to_body(image: Image.Image):
    arr = np.asarray(image)
    bg = arr[0, 0]
    diff = np.abs(arr.astype(int) - bg.astype(int)).max(axis=2) > 15
    ys, xs = np.nonzero(diff)
    return arr, bg, int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())


def _tied_clipped_variants(base: Image.Image) -> dict[str, Image.Image]:
    _, bg, x0, x1, y0, y1 = _crop_to_body(base)
    two_tied = base.crop((0, y0 + 2, x1 - 2, base.height))
    worn = np.asarray(two_tied).copy()
    by = worn.shape[0] - (base.height - 1 - y1) - 1
    for dy in range(18):
        for dx in range(18 - dy):
            worn[by - dy, x0 + dx] = bg
    four_tight = base.crop((x0, y0, x1 + 1, y1 + 1))
    return {
        "two_tied_clipped": two_tied,
        "two_tied_clipped_worn_corner": Image.fromarray(worn),
        "four_tied_tight_crop": four_tight,
    }


@pytest.mark.parametrize("kind", ["spaced", "cream"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_clipped_edge_lettering_with_black_fill_stays_inferred_in_every_turn(kind, turn):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    cut = whole.crop((0, 80, whole.width, whole.height))
    faced = (
        _spaced_header_letters(cut, (232, 232, 224))
        if kind == "spaced"
        else _solid_header_band(cut, (242, 236, 220))
    )
    padded = ImageOps.expand(faced, (0, 12, 0, 0), (0, 0, 0))
    img = scans.rotated_card(padded, turn)
    back = scans.rotated_card(paper(100, 100, clip="top", amount=20, reverse=True).resize(padded.size), turn)
    cands = centering.scan_start_candidates(img)
    expected_edge = ("top", "right", "bottom", "left")[turn // 90]
    assert cands == (expected_edge,)

    centre = centering.measure_centering(img, expected_edge)
    assert centre is not None and centre.made_up == expected_edge
    assert getattr(centre.visible, expected_edge) == (330, 342)

    res = app_cards.measure_images([(img, back, True, 600)], 600)
    assert res.get("centering_inferred") == expected_edge
    assert prices.centring_grade(res) == prices.scan_grade(res) == 5

    pf = print_frame.inspect(img, candidates=cands)
    if turn in (0, 180):
        assert pf["status"] == "provisional" and pf["inferred"] == expected_edge


@pytest.mark.parametrize("variant", [
    "no_fill_spaced",
    "no_fill_cream",
    "wide_cream_black_fill",
    "aged_cream_black_fill",
    "cool_flanked_letters",
    "spaced_cool_full_width",
    "jpeg_spaced_q85",
    "jpeg_cream_q85",
    "jpeg_cream_q75",
])
def test_clipped_edge_lettering_adversarial_variants_never_upgrade_grade(variant):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    cut = whole.crop((0, 80, whole.width, whole.height))
    builders = {
        "no_fill_spaced": lambda: _spaced_header_letters(cut, (232, 232, 224)),
        "no_fill_cream": lambda: _solid_header_band(cut, (242, 236, 220)),
        "wide_cream_black_fill": lambda: ImageOps.expand(_solid_header_band(cut, (242, 236, 220), edge_to_edge=True),
                                                         (0, 12, 0, 0), 0),
        "aged_cream_black_fill": lambda: ImageOps.expand(_solid_header_band(cut, (210, 205, 188), edge_to_edge=True),
                                                         (0, 12, 0, 0), 0),
        "cool_flanked_letters": lambda: ImageOps.expand(_solid_header_band(cut, BACKING), (0, 12, 0, 0), 0),
        "spaced_cool_full_width": lambda: ImageOps.expand(
            _spaced_header_letters(cut, BACKING, full_width=True), (0, 12, 0, 0), 0),
        "jpeg_spaced_q85": lambda: _to_jpeg(
            ImageOps.expand(_spaced_header_letters(cut, (232, 232, 224)), (0, 12, 0, 0), 0), quality=85),
        "jpeg_cream_q85": lambda: _to_jpeg(
            ImageOps.expand(_solid_header_band(cut, (242, 236, 220)), (0, 12, 0, 0), 0), quality=85),
        "jpeg_cream_q75": lambda: _to_jpeg(
            ImageOps.expand(_solid_header_band(cut, (242, 236, 220)), (0, 12, 0, 0), 0), quality=75),
    }
    img = builders[variant]()
    cands = centering.scan_start_candidates(img)
    assert cands == ("top",)
    centre = centering.measure_centering(img, "top")
    assert centre is not None and centre.made_up == "top"
    assert prices.centring_grade({"centering_worst": f"{centre.worst:.0f}"}) == 5


def test_real_backing_positive_controls_remain_unclipped():
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    cut = whole.crop((0, 80, whole.width, whole.height))
    letters_at_edge = _solid_header_band(cut, (242, 236, 220))
    intact_backed = ImageOps.expand(letters_at_edge, (0, 20, 0, 0), BACKING)
    for sample in (
        intact_backed,
        ImageOps.expand(intact_backed, (0, 12, 0, 0), 0),
        _to_jpeg(ImageOps.expand(intact_backed, (0, 12, 0, 0), 0), quality=85),
    ):
        measured = centering.measure_centering(sample, "top")
        assert measured is not None and measured.made_up == ""
        assert measured.visible.top[0] == pytest.approx(330, abs=2)

    tilted = card().rotate(1.1, resample=Image.Resampling.BICUBIC, fillcolor=(185, 198, 206))
    for edge in ("left", "right", "top", "bottom"):
        measured = centering.measure_centering(tilted, edge)
        assert measured is not None and measured.made_up == ""

    tinted = ImageOps.expand(whole.crop((20, 20, whole.width - 20, whole.height - 20)), 6, (161, 146, 141))
    assert centering.frame_backing(np.asarray(tinted), "top", 6)


@pytest.mark.parametrize("quality,pad", [(85, 8), (92, 12), (75, 8)])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_dark_frame_jpeg_black_fill_outside_backing_preserves_real_edge(quality, pad, turn):
    whole = scan("black", scale=2, margins=(35, 35, 260, 40))
    intact = centering.measure_centering(whole, "")
    assert intact is not None and intact.top_bottom == "53/47" and not intact.made_up

    padded = _to_jpeg(ImageOps.expand(whole, (0, pad, 0, 0), 0), quality=quality)
    rotated = scans.rotated_card(padded, turn)
    cands = centering.scan_start_candidates(rotated)
    measured = centering.measure_centering(rotated, cands[0])
    assert measured is not None and measured.made_up == ""
    assert round(measured.worst) == round(intact.worst)
    if turn in (0, 180):
        pf = print_frame.inspect(rotated, candidates=cands)
        if pf.get("status") == "provisional":
            assert pf.get("inferred") is None


def test_clipped_dark_frame_with_grey_photo_inside_rule_stays_inferred():
    whole = scan("black", scale=1, margins=(30, 30, 215, 35))
    arr = np.asarray(whole).copy()
    arr[10 + 215 + 6 : 10 + 1050 - 35 - 6, 10 + 30 + 6 : 10 + 750 - 30 - 6] = (160, 168, 175)
    clipped = Image.fromarray(arr).crop((0, 0, whole.width, whole.height - 30))
    scans.mark_edge(clipped, "bottom")
    measured = centering.measure_centering(clipped, "bottom")
    assert measured is not None and measured.made_up == "bottom"
    pf = print_frame.inspect(clipped, candidates=("bottom",))
    if pf.get("status") == "provisional":
        assert pf["inferred"] == "bottom"


@pytest.mark.parametrize("case", ["two_tied_clipped", "two_tied_clipped_worn_corner", "four_tied_tight_crop"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_tied_clipped_inverted_header_keeps_conflict_across_measurement_defects_and_inspect(tmp_path, case, turn):
    src = _tied_clipped_variants(card(margins=(34, 46, 82, 141)))[case]
    front = scans.rotated_card(src, turn)
    back = scans.rotated_card(paper(100, 100, reverse=True).resize(src.size), turn)

    cands = centering.scan_start_candidates(front)
    assert len(cands) == (4 if case == "four_tied_tight_crop" else 2)

    res = app_cards.measure_images([(front, back, True, 600)], 600)
    assert res.get(scan_backing.PRINT_CONFLICT) == "front"
    assert not res.get("centering_worst") and not res.get("centering_inferred")
    assert prices.scan_grade(res) is None and prices.condition_grade(res) is None
    assert json.loads(res[confidence.EDGE_COLUMN]) == [None]
    if case == "two_tied_clipped_worn_corner":
        assert res["condition_grade"] == "5"
    else:
        assert res["condition_grade"] == ""

    row = dict(card_id="c1", front_file="images/f.jpg", back_file="images/b.jpg", dpi="600",
               note=capture.NOTE_CUT_OFF) | res
    assert not grader.batch_eligible(row)
    view_row = app_cards.card_view(row)
    assert view_row["condition_grade"] == "" and view_row["scan_grade"] == ""
    assert view_row["grade_review"]["ai_paused"]

    det_front = defects.inspect(front, 600, "front", cut_off=True, other=back,
                                with_severity=True, with_recovery=True)["defects"]
    assert det_front["print_frame"]["conflict"] is True
    assert det_front["ceiling"] is det_front["without_shadows"] is None
    assert det_front["limiters"] == []
    assert det_front["precision"]["baseline"] is None
    assert det_front["severity"]["scores"] == [None]

    det_back = defects.inspect(back, 600, "back", cut_off=True, other=front)["defects"]
    assert det_back["ceiling"] is det_back["without_shadows"] is None
    assert det_back["limiters"] == []

    (tmp_path / "images").mkdir()
    front.save(tmp_path / "images/f.jpg", dpi=(600, 600), quality=100, subsampling=0)
    app.write_catalogue(tmp_path, [], [dict(card_id="c1", batch="B", front_file="images/f.jpg",
                                           dpi="600", note=capture.NOTE_CUT_OFF)])
    with closing(_open_app(tmp_path)) as api:
        inspected = api.inspect_card("c1")
    assert inspected["measured"] is False
    assert inspected["print_frame"]["conflict"] is True
    assert not {"left_ratio", "top_ratio", "feed_edge", "inferred_edge"} & inspected.keys()


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_legitimate_upside_down_framed_card_controls_remain_unflagged(tmp_path, turn):
    upside_down = scans.rotated_card(card(), (180 + turn) % 360)
    back_intact = scans.rotated_card(paper(100, 100, reverse=True).resize(upside_down.size), turn)
    intact = app_cards.measure_images([(upside_down, back_intact, False, 600)], 600)
    assert not intact.get(scan_backing.PRINT_CONFLICT)
    assert intact["corners_seen"] == "4" and intact["back_corners_seen"] == "4"
    assert prices.scan_grade(intact) == 10

    edge = ("top", "right", "bottom", "left")[turn // 90]
    marked_front, marked_back = upside_down.copy(), back_intact.copy()
    scans.mark_edge(marked_front, edge)
    scans.mark_edge(marked_back, edge)
    single_cut = app_cards.measure_images([(marked_front, marked_back, True, 600)], 600)
    assert not single_cut.get(scan_backing.PRINT_CONFLICT)
    assert single_cut["corners_seen"] == "2" and prices.scan_grade(single_cut) == 9

    tied_all = app_cards.measure_images([(upside_down, back_intact, True, 600)], 600)
    assert not tied_all.get(scan_backing.PRINT_CONFLICT)
    assert tied_all["corners_seen"] == "0" and tied_all["centering_worst"] == "58"
    assert tied_all["condition_grade"] == "" and prices.scan_grade(tied_all) is None
    assert tied_all[confidence.EDGE_COLUMN] == "[null,9]"

    two_tied = _tied_clipped_variants(upside_down)["two_tied_clipped"]
    back_tied = paper(100, 100, reverse=True).resize(two_tied.size)
    res = app_cards.measure_images([(two_tied, back_tied, True, 600)], 600)
    assert not res.get(scan_backing.PRINT_CONFLICT)
    assert res["condition_grade"] == "" and prices.scan_grade(res) is None

    det = defects.inspect(two_tied, 600, "front", cut_off=True, other=back_tied,
                          with_severity=True, with_recovery=True)["defects"]
    assert not det.get("print_frame", {}).get("conflict")

    (tmp_path / "images").mkdir()
    two_tied.save(tmp_path / "images/f.jpg", dpi=(600, 600), quality=100, subsampling=0)
    app.write_catalogue(tmp_path, [], [dict(card_id="c1", batch="B", front_file="images/f.jpg",
                                           dpi="600", note=capture.NOTE_CUT_OFF)])
    with closing(_open_app(tmp_path)) as api:
        inspected = api.inspect_card("c1")
    assert inspected["measured"] is False and inspected.get("uncertain_edge") is True
    assert not inspected.get("print_frame", {}).get("conflict")


@pytest.mark.parametrize("style,margins,clip_r,clip_b,expected", [
    ("colour", (30, 60, 165, 85), 35, 35, "[null,7,8]"),
    ("colour", (45, 45, 145, 105), 35, 45, "[null,8,9]"),
    ("black", (22, 42, 225, 25), 20, 15, "[null,6,7]"),
])
def test_tied_clipped_framed_feed_ceilings_are_rotation_invariant(style, margins, clip_r, clip_b, expected):
    whole = scan(style, scale=1, margins=margins, split=margins[2] + 480) if style == "colour" else scan(
        style, scale=1, margins=margins)
    clipped = whole.crop((0, 0, whole.width - clip_r, whole.height - clip_b))
    reviews = []
    for turn in (0, 90, 180, 270):
        front = scans.rotated_card(clipped, turn)
        back = scans.rotated_card(paper(100, 100, reverse=True).resize(clipped.size), turn)
        res = app_cards.measure_images([(front, back, True, 300)], 300)
        assert prices.scan_grade(res) is None and not res.get("centering_worst") and not res.get("condition_grade")
        assert res[confidence.EDGE_COLUMN] == expected
        solo = app_cards.measure_images([(front, None, True, 300)], 300)
        assert solo[confidence.EDGE_COLUMN] == expected
        rev = confidence.review({"card_id": "c1", "front_file": "f.jpg", "back_file": "b.jpg", "dpi": "300"} | res,
                                300, {})
        assert rev["edge_status"] == "sensitive"
        reviews.append([w for w in rev["warnings"] if "excluded feed edge" in w])
    assert len({tuple(w) for w in reviews}) == 1


def test_asymmetric_one_valid_edge_and_tied_framed_back_are_rotation_invariant():
    # Asymmetric 2-tied clipped front: one hypothesis yields a grade, the other fails centering.
    asym_whole = scan("colour", scale=1, margins=(40, 50, 165, 85), split=165 + 480)
    asym_clip = asym_whole.crop((0, 0, asym_whole.width - 40, asym_whole.height - 20))
    asym_results = set()
    for turn in (0, 90, 180, 270):
        front = scans.rotated_card(asym_clip, turn)
        back = scans.rotated_card(paper(100, 100, reverse=True).resize(asym_clip.size), turn)
        res = app_cards.measure_images([(front, back, True, 300)], 300)
        assert prices.scan_grade(res) is None
        asym_results.add(res[confidence.EDGE_COLUMN])
    assert asym_results == {"[null,9]"}

    # Tied clipped framed back with a 1-choice plain front: one back hypothesis limits to 8, the other to 9.
    back_whole = scan("colour", scale=1, margins=(18, 92, 165, 85), split=165 + 480)
    back_clip = back_whole.crop((18, 0, back_whole.width, back_whole.height - 25))
    plain_front = paper(100, 100).resize(back_clip.size)
    back_results = set()
    for turn in (0, 90, 180, 270):
        front = plain_front.copy()
        scans.mark_edge(front, "top")
        front = scans.rotated_card(front, turn)
        back = scans.rotated_card(back_clip, turn)
        res = app_cards.measure_images([(front, back, True, 300)], 300)
        limits = set()
        for edge in centering.scan_start_candidates(back):
            known = back.copy()
            scans.mark_edge(known, edge)
            trial = app_cards.measure_images([(front, known, True, 300)], 300)
            limits.add(prices.scan_grade(trial))
        assert limits == {8, 9}
        # The primary value comes first and must bound every plausible feed.
        assert prices.scan_grade(res) == min(limits)
        assert res["condition_grade"] == "8" and res["back_corners_seen"] == "1"
        back_results.add(res[confidence.EDGE_COLUMN])
    assert back_results == {"[8,9]"}

    # Matched intact unclipped control still produces no feed-edge tie across all turns.
    intact = scan("colour", scale=1, margins=(30, 60, 165, 85), split=165 + 480)
    for turn in (0, 90, 180, 270):
        front = scans.rotated_card(intact, turn)
        back = scans.rotated_card(paper(100, 100, reverse=True).resize(intact.size), turn)
        res = app_cards.measure_images([(front, back, False, 300)], 300)
        assert res[confidence.EDGE_COLUMN] == "[]"
        assert prices.scan_grade(res) == 8
