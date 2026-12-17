"""Independent geometry fixtures, grading invariants and private report safeguards."""

import copy
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from card_grading import (
    boundary,
    capture,
    condition,
    defects,
    edge_recovery,
    grade_calibration,
    line_review,
    recovery_review,
)
from card_grading.centering import Centering


def scene(ink=(188, 35, 52), *, flat=False, gap=0, margin=12):
    # A light gradient and a varying neutral shadow on the actual backing.
    y, x = np.indices((840, 640))
    bed = 190 if flat else 180 + (y + x) // 70 - np.minimum(x, 12) * 2
    rgb = np.zeros((*x.shape, 3), dtype=np.uint8)
    rgb[:] = np.asarray(bed)[..., None] + [0, 4, 8]
    card = (x >= margin) & (x < 628) & (y >= 12) & (y < 828)
    card[:gap, :gap] = False
    rgb[card] = ink
    mask = np.where(card, 0., 2 * condition.TOLERANCE).astype(np.float32)
    outline = SimpleNamespace(material=mask, stock=mask, border_kind="plain", wear={})
    view = dict(dpi=254, cut_edge_candidates=[], corners={
        key: dict(point=None, reason="no_backing", wear_mm=None) for key in ("tl", "tr", "bl", "br")})
    return Image.fromarray(rgb), view, outline


@pytest.mark.parametrize("ink,style", [((249, 247, 239), "white"), ((188, 35, 52), "colour"), ((9, 10, 7), "black")])
def test_border_models_on_varying_backing_with_known_intersections(ink, style):
    im, view, outline = scene(ink)
    before = copy.deepcopy(view)
    result = edge_recovery.face(im, view, outline, None)
    expected = {"tl": [12, 12], "tr": [628, 12], "bl": [12, 828], "br": [628, 828]}
    for key, point in expected.items():
        c = result["corners"][key]
        assert c["point"] == point
        assert c["styles"] == [style, style]
        assert c["state"] == "candidate" and 0 <= c["wear_mm"] < .1
    for e in result["edges"].values():
        assert e["paths"] and e["support"] > 85 and e["backing"]
    assert view == before and not outline.wear


def test_partial_corner_projects_but_cannot_supply_wear_or_bridge_the_gap():
    im, view, outline = scene(gap=82)
    result = edge_recovery.face(im, view, outline, None)
    tip = result["corners"]["tl"]
    assert tip["state"] == "projected" and tip["wear_mm"] is None
    assert tip["point"] == [12, 12]
    assert min(pt[0] for path in result["edges"]["top"]["paths"] for pt in path) >= 81
    assert result["corners"]["tr"]["state"] == "candidate"


def test_sloped_edge_can_meet_outside_the_image_without_clamping_or_claiming_wear():
    im, view, outline = scene()
    rgb = np.array(im)
    y, x = np.indices(rgb.shape[:2])
    paper = (x >= 12) & (x < 628) & (y < 12) & (y >= -1.8 + .04 * (x - 12))
    rgb[paper] = (188, 35, 52)
    outline.material[paper] = 0
    tip = edge_recovery.face(Image.fromarray(rgb), view, outline, None)["corners"]["tl"]
    assert tip["state"] == "projected" and tip["wear_mm"] is None
    assert tip["point"][0] == 12 and -2.5 < tip["point"][1] < 0


def test_neutral_stock_followed_by_a_printed_frame_is_not_an_outer_edge():
    im, view, outline = scene()
    outline.material.fill(0)  # The stock continues to the image boundary.
    result = edge_recovery.face(im, view, outline, None)
    assert all(c["state"] == "unknown" and c["point"] is None for c in result["corners"].values())


def test_two_border_colors_on_one_face_and_black_fill_at_the_tip():
    im, view, outline = scene()
    rgb = np.array(im)
    rgb[12:100, 100:540] = (9, 10, 7)
    rgb[11, 11] = 0
    result = edge_recovery.face(Image.fromarray(rgb), view, outline, None)
    assert result["edges"]["top"]["style"] == "black"
    assert result["edges"]["left"]["style"] == "colour"
    assert result["corners"]["tl"]["state"] == "projected"
    assert result["corners"]["tl"]["wear_mm"] is None


def test_missing_backing_and_artificial_matte_abstain():
    im, view, outline = scene(margin=0)
    result = edge_recovery.face(im, view, outline, None)
    assert all(result["corners"][k]["state"] == "unknown" for k in ("tl", "bl"))
    for ink in ((9, 10, 7), (243, 245, 241), (72, 195, 55)):
        im, view, outline = scene(ink, flat=True)
        result = edge_recovery.face(im, view, outline, None)
        assert not any(c["point"] for c in result["corners"].values())
    for fill in (0, 126, 255):
        im = Image.new("RGB", im.size, (fill,) * 3)
        result = edge_recovery.face(im, view, None, None)
        assert not any(c["point"] for c in result["corners"].values())


def test_feed_ambiguity_and_outside_are_location_only_even_when_pixels_look_sharp():
    im, view, outline = scene()
    view["cut_edge_candidates"] = ["left", "top"]
    view["corners"]["tl"]["reason"] = "leading_edge"
    view["corners"]["br"]["reason"] = "outside"
    corners = edge_recovery.face(im, view, outline, None)["corners"]
    assert all(c["state"] == "projected" and c["wear_mm"] is None for c in corners.values())


def test_observed_tip_and_alignment_keep_source_coordinates_and_masked_errors():
    im, view, outline = scene()
    source = Image.new("RGB", (900, 955))
    source.paste(im, (67, 43))
    plan = boundary.Alignment(0, im.size, (1, 0, 67, 0, 1, 43), 0)
    outline.wear["top-left"] = .02
    view["corners"]["tl"].update(point=[79, 55], wear_mm=.02, reason=None)
    tip = edge_recovery.face(source, view, outline, plan, controls=True)["corners"]["tl"]
    assert tip["point"] == [79, 55]
    assert tip["state"] == "measured" and tip["wear_mm"] is None
    assert tip["error_mm"] == tip["hidden_error_mm"] == 0
    assert tip["wear_error_mm"] < .05
    assert outline.wear == {"top-left": .02}


def test_triage_respects_one_worn_corner_allowance_and_frame():
    im, view, outline = scene()
    face = edge_recovery.face(im, view, outline, None)
    faces = {"front": face, "back": face}
    centre = Centering(10, 10, 10, 10)
    look = condition.Look(centre, "", {"top-right": .05}, {}, {})
    looks = {"front": look, "back": look}
    data = dict(status="limited", action="check_edges", baseline=7)
    before = copy.deepcopy(looks)
    assert edge_recovery.combine(faces, data, looks, centre)["priority"] == "next"
    data["baseline"] = 8
    assert edge_recovery.combine(faces, data, looks, centre)["priority"] == "first"
    data.update(status="unavailable", baseline=None)
    assert edge_recovery.combine(faces, data, looks, centre)["action"] == "front"
    assert edge_recovery.combine(faces, data, looks, None)["action"] == "frame"
    data.update(status="borderline", baseline=8, action="higher_dpi")
    assert edge_recovery.combine(faces, data, looks, centre)["action"] == "resolution"
    assert looks == before


def test_inspection_is_optional_and_does_not_modify_grading():
    a, b = scene()[0], scene((14, 100, 168))[0]
    original = defects.inspect(a, 254, "front", other=b, with_severity=True)
    run = defects.inspect(a, 254, "front", other=b, with_severity=True, with_recovery=True)
    assert set(run["defects"].pop("recovery")["faces"]) == {"front", "back"}
    assert run == original
    for args in (dict(other=b, suspect_pair=True), dict(missing_pair=True), {}):
        assert "recovery" not in defects.inspect(a, 254, "front", with_recovery=True, **args)["defects"]


def test_report_honors_exclusions_hashes_and_ceiling_and_escapes_data(tmp_path):
    lib = tmp_path / "library"
    (lib / "images").mkdir(parents=True)
    pair = dict(card_id="a", year="1975", brand="Topps", number="7", dpi="254")
    row = dict(pair, player="=</script>Test", status=capture.STATUS_OK, sides=capture.SIDES_CHECKED,
               note="", card_number="7")
    for side, image in (("front", scene()[0]), ("back", scene((15, 115, 160))[0])):
        row[side + "_file"] = "images/" + side + ".png"
        path = lib / row[side + "_file"]
        image.save(path)
        pair[side + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    line_review._csv(lib / "cards.csv", [row], list(row))
    sample, out = tmp_path / "sample.csv", tmp_path / "out"
    line_review._csv(sample, [pair], list(pair))
    with pytest.raises(ValueError, match="No eligible"):
        recovery_review.run(lib, sample, out, exclude=[sample])
    with pytest.raises(ValueError, match="Scan changed"):
        recovery_review._measure((lib, row, pair | {"back_sha256": "wrong"}))
    with pytest.raises(ValueError, match="Baseline changed"):
        recovery_review._measure((lib, row, pair | {"scan_ceiling": "wrong"}))
    data = recovery_review._measure((lib, row, pair))
    data["player"] = row["player"]
    summary = recovery_review._write(out, [data])
    assert sum(summary["states"].values()) == 8
    assert len(grade_calibration._rows(out / "corners.csv")) == 8
    assert grade_calibration._rows(out / "cards.csv")[0]["player"].startswith("'=")
    html = (out / "review.html").read_text()
    assert "</script>Test" not in html and "@@" not in html
    assert json.loads(html.split('id="payload">')[1].split("</script>")[0])["records"] == [data]
    with pytest.raises(ValueError, match="empty output"):
        recovery_review.run(lib, sample, out)
