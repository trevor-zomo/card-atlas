"""Fast detail summaries, visual evidence, and collector corrections."""

import copy
import json
from unittest.mock import patch

import pytest

from card_grading import app_cards, card_evidence, finding_reviews, grade_explanation, grader, prices
from card_grading.app_settings import ApiError


def report(**changes):
    row = dict(card_id="card-1", card_code="1976-TOPPS-7-PLAYER", front_file="f.jpg", back_file="b.jpg", dpi="600",
               year="1976", brand="TOPPS", card_number="7", player="TEST PLAYER",
               price_product="price guide: TEST PLAYER #7",
               corners_seen="4", back_corners_seen="4", centering_worst="56", condition_grade="8",
               feed_edge_ceilings="[]", price_ungraded="10.00", price_psa8="100.00", price_psa9="125.00")
    row.update(changes)
    if row.get("ai_grade"):
        row.setdefault("ai_probs", grader.format_probs({int(row["ai_grade"]): 1}))
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    return app_cards.card_view(row)["review_summary"]


def test_each_card_view_reuses_one_outlook_and_refreshes_after_edits():
    row = dict(card_id="one", card_code="CODE", own_grade="7", dpi="300",
               front_file="f.jpg", back_file="b.jpg", corners_seen="4", back_corners_seen="4",
               centering_worst="55", condition_grade="9", feed_edge_ceilings="[]", price_product=prices.BY_HAND,
               price_ungraded="2", price_psa6="90", price_psa7="90", price_psa8="125", price_psa9="200")
    with (patch.object(prices, "judged_grade", wraps=prices.judged_grade) as judged,
          patch.object(prices, "long_shot", wraps=prices.long_shot) as shot):
        view = app_cards.card_view(row)
        assert judged.call_count == shot.call_count == 1
    assert view["judged_grade"] == "7" and view["grading_gain"] == "63.00"
    assert view["long_grade"] == "8" and view["long_gain"] == "98.00"
    assert "PSA 7" in view["set_aside"] and view["closer_look"]
    assert [(r["grade"], r["mark"]) for r in view["ladder"] if r["mark"]] == [("7", "judged"), ("8", "long")]
    missing = app_cards.card_view(row | {"price_psa7": ""})
    assert missing["review_summary"]["comparison"]["price"] is None
    assert not missing["judged_grade"] and not missing["grading_gain"] and not missing["long_gain"]
    assert "PSA 6" not in missing["set_aside"] and not missing["submission_eligible"]

    row.update(own_grade="8", price_psa8="103")
    edited = app_cards.card_view(row, app_cards.DEFAULT_SETTINGS | {"fee": 35})
    assert edited["judged_grade"] == "8" and edited["grading_gain"] == "66.00"
    assert edited["review_summary"]["comparison"]["gain"] == 6600
    assert "PSA 8" in edited["set_aside"] and "PSA 6" not in edited["set_aside"]
    row.update(miscut="review")
    held = app_cards.card_view(row)
    assert not held["judged_grade"] and not held["long_grade"] and not held["closer_look"]
    assert held["review_summary"]["comparison"] is None


def test_owner_model_and_ceiling_are_distinct_and_the_range_is_from_probabilities_only():
    assert report()["source"] == "scan" and report()["interval"] is None
    assert report(centering_worst="")["source"] == "none" and report(centering_worst="")["grade"] is None
    assert report(ai_grade="7", ai_probs="{}")["interval"] is None
    probs = grader.format_probs({4: .05, 6: .10, 7: .11, 8: .71, 10: .03})
    estimate = report(ai_grade="8", ai_probs=probs)
    assert estimate["source"] == "ai" and estimate["grade"] == 8
    assert estimate["interval"] == {"low": 7, "high": 8, "share": .82}
    owner = report(own_grade="6", ai_grade="8", ai_probs=probs)
    assert owner["source"] == "owner" and owner["grade"] == 6 and owner["interval"] == estimate["interval"]
    assert report(ai_grade="1", ai_probs=grader.format_probs({1: .91, 3: .09}))["interval"]["high"] == 1
    assert report(ai_grade="10", ai_probs=grader.format_probs({9: .27, 10: .73}))["interval"]["low"] == 9


def test_recommendation_uses_fees_missing_quotes_and_model_coverage():
    assert report()["recommendation"] == "Grade needed"
    assert report(card_code="")["recommendation"] == "Check identity"
    assert report(own_grade="8", price_ungraded="")["recommendation"] == "Raw price needed"
    assert report(own_grade="8", price_psa8="", price_psa7="200")["recommendation"] == "Graded price needed"
    assert report(own_grade="8", price_psa8="28")["recommendation"] == "Keep raw"
    assert report(own_grade="8", price_psa8="62")["recommendation"] == "Below your target"
    owner = report(own_grade="8")
    assert owner["recommendation"] == "Consider grading"
    assert "$65.00" in owner["reason"] and "$25.00" in owner["reason"]
    assert report(ai_grade="9")["recommendation"] == "Check the grade"
    probs = grader.format_probs({7: .25, 8: .75})
    assert report(ai_grade="8", ai_probs=probs)["recommendation"] == "Check graded prices"
    weighted = report(ai_grade="8", ai_probs=probs, price_psa7="60", value="12.50")
    assert weighted["recommendation"] == "Consider grading" and "$52.50" in weighted["reason"]
    assert report(own_grade="8", status="needs_review")["recommendation"] == "Review the scan"
    assert report(feed_edge_ceilings="")["recommendation"] == "Check saved scans"
    pending = report(own_grade="8", feed_edge_ceilings="")
    assert pending["recommendation"] == "Check saved scans"
    assert pending["source"] == "owner" and pending["comparison"]["price"] == 10000
    assert pending["comparison"]["gain"] is pending["comparison"]["net"] is None
    assert report(own_grade="8", feed_edge_ceilings="[8,8]")["recommendation"] == "Consider grading"


def test_comparison_prices_the_selected_grade_in_cents_and_keeps_the_limit_separate():
    scan = report()["comparison"]
    assert scan == dict(raw=1000, fee=2500, break_even=3500, grade=None, price=None,
                        net=None, gain=None, above_limit=False)
    actual = report(ai_grade="4", price_psa4="12.00", price_ungraded="4.25", value="11")["comparison"]
    assert actual == dict(raw=425, fee=2500, break_even=2925, grade=4, price=1200, net=-1300,
                          gain=-1725, above_limit=False)
    own = report(own_grade="8", ai_grade="4", price_psa4="12.00", price_psa8="35")
    assert own["comparison"]["grade"] == 8 and own["comparison"]["gain"] == 0
    assert own["recommendation"] == "Keep raw"
    no_raw = report(own_grade="8", price_ungraded="")["comparison"]
    assert no_raw["net"] == 7500 and no_raw["gain"] is no_raw["break_even"] is None
    missing = report(ai_grade="5", price_psa4="150", price_psa6="250")["comparison"]
    assert missing["grade"] == 5 and missing["price"] is missing["net"] is missing["gain"] is None
    row = {"card_id": "test", "card_code": "A", "own_grade": "1", "price_psa1": "9.95", "price_ungraded": "1.99"}
    row["price_product"] = prices.BY_HAND
    free = app_cards.card_view(row, {"fee": 0, "min_gain": 2, "keep_value": 0})["review_summary"]["comparison"]
    assert (free["fee"], free["net"], free["gain"]) == (0, 995, 796)


def test_provisional_cases_cannot_suggest_a_paid_submission():
    for fields in ({"miscut": "review"}, {"miscut": "marked"}, {"duplicate": "rescan"},
                   {"second_look": "review"}, {"card_code": ""}, {"price_note": prices.NOTE_BY_NUMBER}):
        result = report(own_grade="8", **fields)
        assert result["comparison"] is None and result["recommendation"] != "Consider grading"
    for fields in ({"own_grade": "9"}, {"ai_grade": "9"}):
        result = report(**fields)
        assert result["comparison"]["above_limit"] and result["recommendation"] == "Check the grade"
    view = app_cards.card_view(dict(card_id="a", card_code="A", own_grade="7", price_psa7="200"))
    grade_explanation.require_pair(view)
    assert view["review_summary"]["comparison"] is None


def test_incomplete_price_coverage_can_rule_out_an_upside_but_cannot_suggest_submission():
    fields = dict(ai_grade="4", ai_probs=grader.format_probs({1: .02, 3: .26, 4: .65, 5: .07}),
                  condition_grade="5", price_psa3="10", price_psa4="12", price_psa5="14")
    result = report(**fields)
    assert result["recommendation"] == "Keep raw" and "$35.00" in result["reason"]
    for change in ({"price_psa3": ""}, {"price_psa4": ""}, {"price_psa5": "35"}, {"price_psa4": "900"}):
        assert report(**(fields | change))["recommendation"] == "Check graded prices"


def example():
    return {"width": 500, "height": 700, "side": "front", "image_sha256": "a" * 64, "corners_seen": 1,
            "corners": {"bl": {"point": [10, 680], "wear_mm": .3}},
            "corner_marks_pct": {}, "edge_marks_pct": {"top": 9},
            "defects": {"matrix": [1, 0, 3, 0, 1, 6], "ceiling": 7,
                        "corners": {"bl": {"without_wear": 8}}, "corner_analysis": {"bl": {"confidence": "high"}},
                        "limiters": [{"side": "front", "metric": "wear", "location": "bottom-left"}],
                        "edges": {"top": {"focus": [50, 10], "count": 25, "runs": [[1, 2, 3]]}},
                        "lines": {"findings": [{"assessment": "both", "path": [[80, 70], [100, 100]],
                                                "length_mm": 1.2, "front": "private image"}]},
                        "texture": {"spots": [{"assessment": "both", "focus": [190, 150]}]},
                        "ink": {"edges": {}, "surface": {"findings": [{"focus": [12, 32], "box": [11, 30, 2, 4],
                                                                       "assessment": "possible_scratch"}]}}}}


def test_project_uses_native_points_and_transforms_aligned_marks_once():
    data = example()
    before = copy.deepcopy(data)
    result = card_evidence.project(data)
    assert data == before and "private image" not in json.dumps(result)
    findings = {f["title"]: f for f in result["findings"]}
    corner = findings["Bottom-left corner"]
    assert corner["limited"] and "would be 8" in corner["impact"] and corner["point"] == [10, 680]
    assert findings["Top edge"]["point"] == [53, 16]
    assert findings["Possible crease"]["point"] == [90, 85]
    assert findings["Possible pressure mark"]["point"] == [190, 150]
    scratch = findings["Possible scratch"]
    assert scratch["point"] == [15, 38] and scratch["path"][0] == [14, 36]
    assert all(not f["limited"] and "review only" in f["impact"]
               for f in findings.values() if f["category"] == "surface")
    data["defects"]["limiters"].append({"side": "back", "metric": "marks", "location": "bottom-left"})
    data["defects"]["corners"]["bl"]["without_wear"] = 7
    updated = card_evidence.project(data)
    assert updated["other_limited"] and "unchanged" in updated["findings"][0]["impact"]


def test_ink_texture_and_print_are_not_promoted_to_damage():
    data = example()
    edge = {"patches": [{"kind": "chip", "focus": [12, 57], "depth_mm": .6},
                        {"kind": "chip", "focus": [12, 307], "depth_mm": .5}],
            "wear": {"primary": 1, "level": "minor", "sites": ["texture", "whitening"]}}
    data["defects"]["ink"]["edges"]["left"] = edge
    def detected():
        return [f for f in card_evidence.project(data)["findings"] if "left edge" in f["title"]]

    assert len(detected()) == 1 and detected()[0]["point"] == [15, 313]
    edge["wear"].update(level="texture", sites=["texture", "texture"])
    assert not detected()
    edge["wear"].update(level="minor", sites=["chip", "print"])
    assert not detected()


def test_corrections_are_scoped_atomic_and_cannot_follow_symlinks(tmp_path):
    data = card_evidence.project(example())
    digest = data["image_sha256"]
    body = dict(finding_id=data["findings"][0]["id"], decision="scan", image_sha256=digest, revision="", side="front")
    finding_reviews.validate(body)
    outside = tmp_path / "outside"
    outside.mkdir()
    folder = tmp_path / "finding-reviews"
    folder.symlink_to(outside)
    with pytest.raises(ApiError):
        finding_reviews.save(tmp_path, "one", digest, data, body)
    assert not list(outside.iterdir())
    folder.unlink()
    saved = finding_reviews.save(tmp_path, "one", digest, data, body)
    assert saved["decisions"] == {body["finding_id"]: "scan"}
    for card_id, side, sha in [("two", "front", digest), ("one", "back", digest), ("one", "front", "b" * 64)]:
        assert not finding_reviews.load(tmp_path, card_id, side, sha)["decisions"]
    for change in [{"side": "elsewhere"}, {"decision": ["wear"]}, {"image_sha256": "../"}, {"extra": "field"}]:
        with pytest.raises(ApiError):
            finding_reviews.validate(body | change)
    with pytest.raises(ApiError):
        finding_reviews.save(tmp_path, "one", digest, data, body | {"finding_id": "1" * 24})
    with pytest.raises(ApiError):
        finding_reviews.save(tmp_path, "one", "b" * 64, data, body)
    path, = folder.glob("*.json")
    path.write_text("broken")
    with pytest.raises(ApiError):
        finding_reviews.load(tmp_path, "one", "front", digest)
