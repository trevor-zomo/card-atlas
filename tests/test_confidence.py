"""A scan ceiling is a limit on a prediction. Neither is a human reference grade."""

import json

import pytest
from PIL import Image

from card_grading import app_cards, capture, centering, condition, confidence, grader, prices


def measured(**changes):
    return {"card_id": "one", "front_file": "f.png", "back_file": "b.png", "dpi": "600",
            "corners_seen": "4", "back_corners_seen": "4", "centering_worst": "56", "condition_grade": "8",
            "condition_note": "front top-left corner discoloured", "feed_edge_ceilings": "[]"} | changes


def review(**changes):
    return app_cards.card_view(measured(**changes))["grade_review"]


def test_ceiling_is_never_used_as_a_prediction_or_compared_to_the_owners_grade():
    r = review(own_grade="10")
    assert r["prediction"] is None and r["within_one"] is None and r["ceiling"] == 8
    assert not r["conflict"] and r["level"] == "high" and r["action"] == "inspect"
    assert "discolouration on the front top-left corner" in r["limiter"]
    assert "centring at 74/26" in review(centering_worst="74")["limiter"]


def test_disagreement_only_goes_one_way_and_preserves_the_model_and_catalogue():
    row = measured(ai_grade="9", ai_probs=grader.format_probs({8: .10, 9: .65, 10: .25}), own_grade="6")
    before = row.copy()
    view = app_cards.card_view(row)
    r = view["grade_review"]
    assert row == before and prices.primary_grade(row) == 6
    assert view["ai_grade"] == "9" and view["scan_grade"] == "8"
    assert r["conflict"] and r["level"] == "low" and r["within_one"] == 1
    assert r["action"] == "inspect"
    assert any("exceeds" in warning for warning in r["warnings"])
    lower = review(ai_grade="6", ai_probs=grader.format_probs({5: .2, 6: .4, 7: .2, 8: .2}))
    assert lower["level"] == "high" and not lower["conflict"] and lower["within_one"] == .8
    assert review(ai_grade="6", ai_probs=grader.format_probs({4: .25, 6: .5, 8: .25}))["level"] == "moderate"
    assert review(ai_grade="6", ai_probs=grader.format_probs({4: .3, 6: .4, 8: .3}))["level"] == "low"
    assert review(ai_grade="6", ai_probs="broken")["level"] == "moderate"


@pytest.mark.parametrize(("fields", "level", "action"), [
    ({"dpi": "300"}, "moderate", "optional"),
    ({"corners_seen": "3", "back_corners_seen": "2"}, "moderate", "optional"),
    ({"corners_seen": "1"}, "low", "rescan"),
    ({"back_file": "", "back_corners_seen": ""}, "low", "rescan"),
    ({"back_corners_seen": "0"}, "low", "rescan"),
    ({"feed_edge_ceilings": "null"}, "low", "rescan"),
    ({"feed_edge_ceilings": "[8]"}, "moderate", "inspect"),
    ({"feed_edge_ceilings": "[8,5,null]"}, "low", "rescan"),
    ({"feed_edge_ceilings": ""}, "low", "measure"),
    ({"feed_edge_ceilings": "[7,6]"}, "low", "measure"),
    ({"feed_edge_ceilings": "[false]"}, "low", "measure"),
    ({"feed_edge_ceilings": "malformed"}, "low", "measure"),
    ({"condition_grade": "", "corners_seen": "0"}, "unrated", "rescan"),
    ({"centering_worst": "", "ai_grade": "7", "corners_seen": "1"}, "low", "rescan"),
])
def test_confidence_and_next_step(fields, level, action):
    r = review(**fields)
    assert (r["level"], r["action"]) == (level, action)


def test_unmeasured_or_missing_images_never_create_a_grade():
    new = {"card_id": "one"}
    assert not app_cards.is_stale(new)
    assert app_cards.card_view(new)["grade_review"]["action"] == "rescan"
    r = app_cards.card_view(new | {"front_file": "one.png"})["grade_review"]
    assert r["level"] == "unrated" and r["action"] == "measure" and r["ceiling"] is None
    assert app_cards.is_stale(measured(feed_edge_ceilings=""))
    assert not app_cards.is_stale(measured(feed_edge_ceilings="[8,null]"))


def test_all_tied_edges_are_checked_on_both_sides_and_unavailable_counts_as_an_outcome(monkeypatch):
    f, b = Image.new("RGB", (125, 170)), Image.new("RGB", (125, 170))
    seen = []
    monkeypatch.setattr(centering, "scan_start_candidates",
                        lambda im: ("left", "right") if im is f else ("top", "bottom"))
    centre = centering.Centering(10, 10, 10, 10)
    monkeypatch.setattr(centering, "measure_centering", lambda im, edge: centre)

    def evaluate(scans, dpi, *, feed_edges):
        seen.append(feed_edges[0])
        limit = {("left", "bottom"): 8, ("right", "top"): None, ("right", "bottom"): 5}
        return condition.Condition(limit[feed_edges[0]], (), None, None)

    monkeypatch.setattr(condition, "assess_scans", evaluate)
    scan = (f, b, True, centre, 300)
    outcomes = confidence.check_edges([scan], 300, 8)
    assert seen == [("left", "bottom"), ("right", "top"), ("right", "bottom")]
    assert json.loads(outcomes) == [8, None, 5]
    assert review(feed_edge_ceilings=outcomes)["edge_status"] == "sensitive"
    assert review(condition_grade="", feed_edge_ceilings="[null,8]")["edge_status"] == "sensitive"
    assert confidence.check_edges([scan] * 3, 300, 8) == "null"
    assert len(seen) == 3


def test_duplex_measurement_and_combining_complementary_rescans(tmp_path):
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    card.paste((150, 40, 40), (40, 40, 710, 1010))
    scan = Image.new("RGB", (778, 1078), (198, 207, 215))
    scan.paste(card, (14, 14))
    scan.save(tmp_path / "f.png")
    scan.save(tmp_path / "b.png")
    row = measured()
    app_cards.measure_centering(tmp_path, [row])
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    assert row["feed_edge_ceilings"] == "[]" and prices.scan_grade(row) == 10
    assert app_cards.card_view(row)["grade_review"]["level"] == "high"
    scan.crop((14, 0, 778, 1078)).save(tmp_path / "first.png")
    scan.crop((0, 0, 764, 1078)).save(tmp_path / "second.png")
    first = measured(front_file="first.png", back_file="first.png", note=capture.NOTE_CUT_OFF)
    second = measured(card_id="two", front_file="second.png", back_file="second.png", note=capture.NOTE_CUT_OFF)
    for side in (first, second):
        solo = app_cards.measured_row(tmp_path, side)
        assert solo["back_corners_seen"] == solo["corners_seen"] == "2"
    joined = app_cards.measured_row(tmp_path, first, (second,))
    assert joined["back_corners_seen"] == joined["corners_seen"] == "4"
    assert joined["feed_edge_ceilings"] == "[]"
    app_cards.sides_changed(row, read_again=False)
    assert not row["feed_edge_ceilings"] and not row["back_corners_seen"]


@pytest.mark.parametrize(("worst", "shape", "limits", "binding"), [
    ("76", "8", [6, 8], [True, False]),
    ("70", "8", [8, 8], [True, True]),
    ("60", "7", [10, 7], [False, True]),
    ("54", "10", [10, 10], [False, False]),
    ("", "8", [None, 8], [False, False]),
    ("82", "", [5, None], [False, False]),
    ("", "", [None, None], [False, False]),
    ("nan", "13", [None, None], [False, False]),
    ("inf", "0", [None, None], [False, False]),
    ("75.1", "9", [6, 9], [True, False]),
    ("36", "9", [None, 9], [False, False]),
])
def test_explanation_uses_both_actual_limits_including_ties_and_incomplete_scans(worst, shape, limits, binding):
    result = review(centering_worst=worst, condition_grade=shape)
    factors = result["explanation"]["factors"]
    assert [factor["limit"] for factor in factors] == limits
    assert [factor["binding"] for factor in factors] == binding
    assert result["ceiling"] == (None if None in limits else min(limits))
    assert result["prediction"] is None
    if worst == "76":
        assert "76/24" in factors[0]["detail"] and "Grade 7 needs 75/25" in factors[0]["detail"]
    if None in limits:
        assert "needs both" in result["explanation"]["basis"]


def test_why_explains_each_source_and_evidence_independently():
    probs = grader.format_probs({7: .10, 8: .25, 9: .60, 10: .05})
    model = review(ai_grade="9", ai_probs=probs)
    assert "60%" in model["explanation"]["basis"]
    assert "exceeds" in model["explanation"]["support"]
    owner = review(own_grade="10", ai_grade="9", ai_probs=probs)
    assert "You set 10" in owner["explanation"]["basis"]
    assert "exceeds the measured limit of 8" in owner["explanation"]["basis"]
    assert owner["explanation"]["factors"] == model["explanation"]["factors"]
    assert "saved measurements" in review(feed_edge_ceilings="")["explanation"]["support"]
    assert "you already have" in review(feed_edge_ceilings="")["explanation"]["outlook"]
    assert "limit stays at 6" in review(centering_worst="76", corners_seen="2")["explanation"]["outlook"]
    assert "unlikely" in review()["explanation"]["outlook"]


@pytest.mark.parametrize(("face", "name", "code"), [
    ("front", "top-left", "tl"), ("front", "bottom-right", "br"),
    ("back", "top-right", "tr"), ("back", "bottom-left", "bl"),
])
def test_grade_links_the_recorded_corner_not_a_second_or_unknown_finding(face, name, code):
    note = f"{face} {name} corner worn back 0.17 mm; back top-left corner discoloured"
    factor = review(condition_note=note)["explanation"]["factors"][1]
    assert (factor["side"], factor["corner"]) == (face, code)
    assert "corner" not in review(condition_note="back unknown corner discoloured")["explanation"]["factors"][1]
    assert "corner" not in review(condition_grade="10", condition_note=note)["explanation"]["factors"][1]


def test_incomplete_corner_limit_opens_the_face_that_needs_inspection():
    old = review(condition_grade="9", condition_note="only 2 of the front's 4 corners were seen",
                 corners_seen="2", back_corners_seen="", feed_edge_ceilings="")
    factor = old["explanation"]["factors"][1]
    assert factor["detail"] == "Only 2 of 4 front corners measured."
    assert factor["side"] == "front" and factor["binding"]
    assert "back" in old["explanation"]["support"] and old["action"] == "measure"
    reverse = review(condition_grade="9", condition_note=condition.NOTE_CUT_OFF, back_corners_seen="3")
    factor = reverse["explanation"]["factors"][1]
    assert factor["detail"] == "Only 3 of 4 back corners measured." and factor["side"] == "back"
    uncertain = review(condition_grade="9", condition_note=condition.NOTE_CUT_OFF, back_corners_seen="")
    assert uncertain["explanation"]["factors"][1]["side"] == ""
    photo = review(capture_source="photo", feed_edge_ceilings="")
    assert "scanner" not in photo["explanation"]["support"]


def test_grade_provenance_follows_a_mixed_scan_group_and_points_to_the_measured_face():
    wear = "back top-right corner worn back 0.17 mm"
    rows = [measured(condition_note=wear), measured(card_id="other"),
            measured(card_id="camera", capture_source="photo", duplicate="rescan", same_as="one")]
    photos = app_cards.photo_groups(rows)
    assert photos == {"camera", "one"}
    assert "0.17 mm" in review(condition_note=wear)["limiter"]
    for result in (review(condition_note=wear, capture_source="photo"),
                   app_cards.card_view(rows[0], has_photo=True)["grade_review"]):
        assert result["dpi"] is None and result["level"] != "high"
        assert " mm" not in str(result["explanation"]) + result["limiter"]
        factor = result["explanation"]["factors"][1]
        assert factor["side"] == "back" and factor["area"] == "corners"
        assert "wear on the back top-right corner" in factor["detail"]
    assert review(condition_note="front right border marked")["explanation"]["factors"][1]["area"] == "edges"
    assert review(back_corners_seen="")["action"] == "measure"
