import copy
import hashlib
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import (
    boundary,
    capture,
    centering,
    condition,
    defects,
    frame_review,
    grade_calibration,
    line_review,
    print_frame,
)

BED = (185, 198, 206)
PAPER = (243, 239, 226)


def card(kind="color", margins=(34, 46, 148, 75), *, gaps=False):
    left, right, top, bottom = margins
    image = Image.new("RGB", (700, 980), {"color": (171, 29, 63), "black": (9, 7, 6), "plain": PAPER}[kind])
    if kind == "color":
        image.paste((25, 130, 192), (0, top + round(.6 * (980 - top - bottom)), 700, 980))
    draw = ImageDraw.Draw(image)
    draw.rectangle((left, top, 699 - right, 979 - bottom), fill=(54, 106, 123),
                   outline=PAPER if kind != "plain" else None, width=7)
    if gaps:
        for x in (150, 285, 483):
            draw.rectangle((x, top, x + 44, top + 21), fill=(23, 71, 173))
    return ImageOps.expand(image, 12, BED)


@pytest.mark.parametrize("style, margins, share", [
    ("color", (34, 46, 148, 75), .66),
    ("black", (23, 32, 190, 31), .86),
    ("plain", (30, 50, 40, 45), .5),
])
def test_known_frames_survive_resampling_contrast_and_inversion(style, margins, share):
    image = card(style, margins)
    report = print_frame.review(image)
    assert report["status"] == "provisional" and report["layout"] == style
    assert report["top_share"] == share
    assert report["borders"] == list(margins)
    assert report["worst"] == pytest.approx(centering.Centering(*margins, top_share=share).worst, abs=.01)
    assert all(t["centering"] for t in report["checks"].values())
    assert not report["uncertain"]


def test_sloping_print_is_measured_at_the_middle_of_each_side():
    image = card().rotate(1.1, resample=Image.Resampling.BICUBIC, fillcolor=BED)
    report = print_frame.review(image)
    assert report["borders"] == pytest.approx([34, 46, 148, 75], abs=1)
    start, end = report["paths"]["top"][0]
    assert (end[1] - start[1]) / (end[0] - start[0]) == pytest.approx(-np.tan(np.deg2rad(1.1)), abs=.002)


def test_broken_line_keeps_gaps_and_respects_source_coordinates():
    image = card(gaps=True)
    source = ImageOps.expand(image, (29, 36, 8, 22), (0, 0, 0))
    plan = boundary.Alignment(0, image.size, (1, 0, 29, 0, 1, 36), 0)
    report = print_frame.review(source, plan)
    assert report["status"] == "provisional"
    assert len(report["paths"]["top"]) == 4
    assert all(y == pytest.approx(36 + 12 + 148) for path in report["paths"]["top"] for _, y in path)
    assert report["paths"]["left"][0][0][0] == pytest.approx(29 + 12 + 34)


def test_header_seam_overrides_apparent_wider_end_for_preview_only():
    im = card(margins=(34, 46, 82, 141))
    original = centering.measure_centering(im)
    assert original.top_share < .5
    check = print_frame.check_front(im, None, (), original)
    assert check["conflict"] and check["top_share"] == .66
    assert centering.measure_centering(im) == original
    turned = print_frame.review(im.transpose(Image.Transpose.ROTATE_180))
    assert turned["top_share"] == .34
    assert turned["worst"] == check["worst"]


def test_two_portraits_keep_separate_strokes_and_no_portrait_grade():
    im = Image.new("RGB", (970, 700), (167, 30, 70))
    draw = ImageDraw.Draw(im)
    for x in (45, 590):
        draw.rectangle((x, 135, x + 334, 627), fill=(45, 80, 120), outline=PAPER, width=7)
    report = print_frame.review(ImageOps.expand(im, 10, BED))
    assert report["status"] == "frame" and report["layout"] == "panels"
    assert "worst" not in report and "top_bottom" not in report
    assert len(report["paths"]["top"]) == 2
    assert all(end[0] < 460 or start[0] > 530 for start, end in report["paths"]["top"])


def test_four_lines_alone_cannot_establish_an_intended_offset():
    im = card()
    im.paste((177, 27, 56), (12, 625, 46, 992))
    im.paste((177, 27, 56), (666, 625, 712, 992))
    report = print_frame.review(im)
    assert report["status"] == "frame" and report["reason"] == "design"
    assert "worst" not in report
    report = print_frame.review(card(), candidates=("left", "top"))
    assert report["reason"] == "feed" and report["status"] == "frame"
    assert report["inferred"] is None


def test_black_warp_fill_before_backing_never_becomes_black_stock():
    base = card("black", (23, 32, 190, 31))
    im = ImageOps.expand(base, (0, 0, 0, 6), (0, 0, 0))
    report = print_frame.review(im, candidates=("bottom",))
    assert report["status"] == "provisional"
    assert report["inferred"] is None
    assert report["margins"]["bottom"] == pytest.approx(31)


def test_inconsistent_geometry_and_artwork_are_rejected():
    partial = card()
    partial.paste((177, 27, 56), (12, 12, 112, 992))
    noise = np.random.default_rng(57).integers(0, 256, (850, 620, 3), dtype=np.uint8)
    blank = Image.new("RGB", (750, 1050), (130, 49, 18))
    for image in (partial, blank, Image.fromarray(noise), card().resize((90, 120))):
        assert print_frame.review(image)["status"] == "unresolved"


def test_signed_stability_does_not_accept_a_flip_just_because_worst_share_agrees():
    image = card()
    report = print_frame.inspect(image)
    changed = copy.deepcopy(report)
    changed["left_right"] = "/".join(reversed(changed["left_right"].split("/")))
    check = print_frame._compare(report, changed, image.size, image.size, False)
    assert check["frame"] and not check["centering"]


def test_replay_requires_original_front_evidence_and_leaves_looks_intact():
    frame = print_frame.review(card())
    looks = {"front": condition.Look(None, "", {"top-right": .07}, {}, {}), "back": None}
    original = copy.deepcopy(looks)
    assert frame_review._trial(frame, looks, 300, False, ()) is not None
    assert looks == original
    assert frame_review._trial(frame, {"front": None}, 300, False, ()) is None
    assert frame_review._trial(frame | {"uncertain": ["left"]}, looks, 300, True, ("bottom",)) is None
    assert frame_review._trial({"status": "frame"}, looks, 300, False, ()) is None


def test_defect_preview_only_uses_checked_fronts_and_preserves_the_existing_ceiling():
    image = card(margins=(34, 46, 112, 111))
    back = card("plain", (34, 46, 48, 52))
    default = defects.inspect(image, 300, "front", other=back)["defects"]
    checked = defects.inspect(image, 300, "front", other=back, with_recovery=True)["defects"]
    assert checked["print_frame"]["status"] == "provisional"
    assert checked["ceiling"] == default["ceiling"] is None
    assert "print_frame" not in default
    assert "print_frame" not in defects.inspect(image, 300, "front", with_recovery=True)["defects"]
    assert "print_frame" not in defects.inspect(image, 300, "back", other=back, with_recovery=True)["defects"]


def test_private_report_protects_holdouts_and_baselines(tmp_path):
    lib = tmp_path / "library"
    (lib / "images").mkdir(parents=True)
    pair = dict(card_id="x", year="1975", brand="Example", number="3", dpi="300")
    row = dict(pair, status=capture.STATUS_OK, note="", sides=capture.SIDES_CHECKED, card_number="3", player="Player")
    for side, im in (("front", card(margins=(34, 46, 112, 111))), ("back", card("plain", (34, 46, 48, 52)))):
        row[side + "_file"] = "images/" + side + ".png"
        path = lib / row[side + "_file"]
        im.save(path)
        pair[side + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    line_review._csv(lib / "cards.csv", [row], list(row))
    pairs, out = tmp_path / "checked.csv", tmp_path / "study"
    line_review._csv(pairs, [pair], list(pair))
    with pytest.raises(ValueError, match="No eligible"):
        frame_review.run(lib, pairs, out, exclude=[pairs])
    with pytest.raises(ValueError, match="Scan changed"):
        frame_review._measure((lib, row, pair | {"back_sha256": "wrong"}))
    with pytest.raises(ValueError, match="Baseline changed"):
        frame_review._measure((lib, row, pair | {"scan_ceiling": "wrong"}))
    record = frame_review._measure((lib, row, pair))
    record["player"] = "=</script>Test"
    summary = frame_review._write(out, [record])
    assert summary["missing"] == 1 and summary["compared"] == 0
    assert grade_calibration._rows(out / "missed.csv")[0]["player"].startswith("'=")
    html = (out / "review.html").read_text()
    assert "</script>Test" not in html and "@@" not in html
    assert json.loads(html.split('id="payload">')[1].split("</script>")[0])["records"] == [record]
    with pytest.raises(ValueError, match="empty output"):
        frame_review.run(lib, pairs, out)


def test_conflicting_header_withholds_numeric_assessments_on_both_faces_and_trials():
    from card_grading import app_cards, grader, prices, scan_backing

    front = card(margins=(34, 46, 82, 141))
    back = card("plain", (34, 46, 48, 52))
    columns = app_cards.measure_images([(front, back, False, 600)], 600)
    assert columns[scan_backing.PRINT_CONFLICT] == "front"
    assert columns["centering_left_right"] == "42/58" and columns["centering_top_bottom"] == "58/42"
    assert columns["corners_seen"] == columns["back_corners_seen"] == "4"
    assert prices.scan_grade(columns) is None
    row = dict(card_id="one", front_file="f.jpg", back_file="b.jpg", dpi="600") | columns
    assert not grader.batch_eligible(row) and app_cards.card_view(row)["grade_review"]["ai_paused"]
    checked = defects.inspect(front, 600, "front", other=back, with_severity=True, with_recovery=True)["defects"]
    assert checked["print_frame"]["conflict"] and checked["precision"]["baseline"] is None
    assert checked["severity"]["scores"] == [None]
    for result in (checked, defects.inspect(back, 600, "back", other=front)["defects"]):
        assert result["ceiling"] is result["without_shadows"] is None
        assert result["limiters"] == [] and result["corners"]["tl"]["without_wear"] is None
    control = app_cards.measure_images([(card(), back, False, 600)], 600)
    assert not control.get(scan_backing.PRINT_CONFLICT)
    assert prices.scan_grade(control) == 10 and grader.batch_eligible(row | {scan_backing.PRINT_CONFLICT: ""} | control)
