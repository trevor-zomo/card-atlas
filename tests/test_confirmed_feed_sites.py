"""A wear warning on a possible feed edge cannot prove a measured site was captured."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, capture, condition, confidence, defects, grader, prices, scans
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_nested_surround import COOL_BACKING, _card_face
from test_print_frame import card


def pair(padding, *, worn=False):
    body = _card_face((168, 45, 32), size=(750, 1050), margins=(50,) * 4, photo=True)
    if worn:
        body = _wear_corner(body, "top-left", 24, COOL_BACKING)
    front = ImageOps.expand(body, padding, COOL_BACKING)
    back = paper(100, 100, reverse=True).resize(front.size)
    scans.mark_edge(back, "top")
    return front, back


@pytest.mark.parametrize("turn,site", [(0, "bottom-left"), (90, "top-left"), (180, "top-right"), (270, "bottom-right")])
@pytest.mark.parametrize("worn", [False, True])
def test_only_sites_independent_of_the_tie_count_toward_coverage(turn, site, worn):
    front, back = (scans.rotated_card(i, turn) for i in pair((14, 3, 3, 14), worn=worn))
    result = condition.assess_scans([(front, back, True, None)], 300)
    assert result.corners_seen == 1 and result.back_corners_seen == 2
    assert [s for s in result.observed if s.startswith("front ") and s.endswith(" corner")] == [f"front {site} corner"]
    assert {s for s in result.pass_corners[0] if s.startswith("front ")} == {f"front {site}"}
    report = condition.inspect_boundary(front, 300, "front", True)
    assert len(report["cut_edge_candidates"]) == 2
    assert report["confirmed_corners_seen"] == 1 and len(report["provisional_corners"]) == 1
    assert report["corners_seen"] == 2 and report["corners"][report["provisional_corners"][0]]["provisional"]
    assert {code for code, point in report["corners"].items()
            if point["point"] and code not in report["provisional_corners"]} == {
        "".join(word[0] for word in site.split("-"))
    }
    if worn:
        assert result.grade == 5 and result.corner_wear > 1
        assert "possible feed edge" in " ".join(result.notes).lower()


@pytest.mark.parametrize("margin", [(3, 14, 3, 14), (3, 3, 3, 3), (14, 14, 14, 14)])
@pytest.mark.parametrize("worn", [False, True])
def test_no_guaranteed_tip_keeps_only_the_conservative_wear_warning(margin, worn):
    front, back = pair(margin, worn=worn)
    row = app_cards.measure_images([(front, back, True, 300)], 300)
    assert row["corners_seen"] == "0" and not any(
        s.startswith("front ") and s.endswith(" corner") for s in row["measured_sites"].split("|"))
    report = defects.inspect(front, 300, "front", cut_off=True, other=back, with_severity=True)
    assert report["confirmed_corners_seen"] == 0 and len(report["provisional_corners"]) == 2
    assert report["corners_seen"] == 2
    assert all(report["defects"]["corner_analysis"][k]["confidence"] == "low" for k in report["provisional_corners"])
    if worn:
        assert prices.scan_grade(row) == 5 and float(row["corner_wear"]) > 1
    else:
        assert prices.scan_grade(row) is None and not row["condition_grade"]


def test_intersection_within_each_pass_precedes_union_across_passes():
    front, back = pair((14, 3, 3, 14))
    a, b = pair((3, 14, 14, 3))
    result = condition.assess_scans([(front, back, True, None), (a, b, True, None)], 300)
    assert result.corners_seen == 2
    assert [{s for s in sites if s.startswith("front ")} for sites in result.pass_corners] == [
        {"front bottom-left"}, {"front top-right"}]
    assert result.grade != 10


@pytest.mark.parametrize("padding,count", [((14, 1, 1, 14), 1), ((1, 14, 1, 14), 0), ((1,) * 4, 0)])
@pytest.mark.parametrize("worn", [True, False])
def test_one_pixel_strip_cannot_verify_a_tip_even_provisionally(padding, count, worn):
    front, back = pair(padding, worn=worn)
    row = app_cards.measure_images([(front, back, True, 300)], 300)
    view = condition.inspect_boundary(front, 300, "front", True)
    assert view["corners_seen"] == int(row["corners_seen"]) == count
    assert not view["provisional_corners"]
    assert sum(tip["point"] is not None for tip in view["corners"].values()) == count
    if not count:
        assert prices.scan_grade(row) is None


def test_app_counts_only_confirmed_tips_and_shows_provisional_setback(tmp_path):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    (tmp_path / "images").mkdir()
    front, back = pair((14, 3, 3, 14), worn=True)
    front.save(tmp_path / "images/f.png", dpi=(300, 300))
    back.save(tmp_path / "images/b.png", dpi=(300, 300))
    row = dict(card_id="tie", batch="B", front_file="images/f.png", back_file="images/b.png", dpi="300",
               note=capture.NOTE_CUT_OFF)
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        for with_defects in (False, True):
            view = api.inspect_boundary("tie", "front", with_defects=with_defects)
            assert view["corners_seen"] == 1 and view["provisional_corners"] == ["tl"]
            assert view["corners"]["tl"]["wear_mm"] > 1.0
        report = api.card_evidence("tie", "front")
        assert report["corners_seen"] == 1
        finding = next(f for f in report["findings"] if "top-left" in f["title"].lower())
        assert "does not count toward coverage" in finding["detail"] and finding["confidence"] == "low"


def test_an_intact_frame_is_a_provisional_limit_only_when_no_tip_is_certain():
    front = card()
    back = paper(100, 100, reverse=True).resize(front.size)
    measured = app_cards.measure_images([(front, back, True, 600)], 600)
    assert measured["corners_seen"] == "0" and measured["condition_grade"] == ""
    assert prices.scan_grade(measured) is None and prices.centring_grade(measured) == 10
    assert measured[confidence.EDGE_COLUMN] == "[null,9]"
    row = dict(measured, card_id="test", front_file="images/f", back_file="images/b", dpi="600",
               price_psa9="200", price_ungraded="1", note=capture.NOTE_CUT_OFF)
    assert not grader.batch_eligible(row)
    rev = confidence.review(row, 600, None)
    assert rev["ai_paused"] and rev["edge_status"] == "sensitive" and rev["ceiling"] is None
    view = app_cards.card_view(row)
    assert not view["submission_eligible"] and not view["worth_grading"] and not view["judged_grade"]

    # A provisional defect at or below MAX_GRADE_FRONT_UNSEEN still caps the card provisionally.
    worn_body = _wear_corner(front.crop((12, 12, front.width - 12, front.height - 12)), "top-left", 48,
                             front.getpixel((0, 0)))
    worn_front = ImageOps.expand(worn_body, 28, front.getpixel((0, 0)))
    worn_back = paper(100, 100, reverse=True).resize(worn_front.size)
    scans.mark_edge(worn_back, "top")
    measured_worn = app_cards.measure_images([(worn_front, worn_back, True, 600)], 600)
    assert measured_worn["corners_seen"] == "0" and measured_worn["condition_grade"] == "5"
    assert prices.scan_grade(measured_worn) == 5
    assert "provisional limit only" in measured_worn["condition_note"]
    worn_row = dict(measured_worn, card_id="test-worn", front_file="images/f", back_file="images/b", dpi="600",
                    price_psa9="200", price_ungraded="1", note=capture.NOTE_CUT_OFF)
    assert not grader.batch_eligible(worn_row)
    assert confidence.review(worn_row, 600, None)["ai_paused"]
    worn_view = app_cards.card_view(worn_row)
    assert not worn_view["submission_eligible"] and not worn_view["worth_grading"] and not worn_view["judged_grade"]
