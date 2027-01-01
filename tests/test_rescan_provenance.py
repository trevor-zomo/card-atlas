"""Only an observed corner can be attributed to a complementary pass."""

import pytest
from PIL import Image

from card_grading import app_cards, confidence, scan_backing


def page(colour, clipped):
    scan = Image.new("RGB", (778, 1078), (198, 207, 215))
    scan.paste((245, 245, 238), (14, 14, 764, 1064))
    scan.paste(colour, (54, 54, 724, 1024))
    return scan.crop((0, 14, *scan.size)) if clipped else scan


def capture(front, back):
    return page("crimson", front), page("navy", back), False, 600


def tips(row, field):
    return set(filter(None, (row.get(field) or "").split("|")))


def row_for(fields):
    return dict(card_id="one", front_file="images/front.jpg", back_file="images/back.jpg",
                capture_source="scanner", status="ok", dpi="600") | fields


FRONT = {"front top-left", "front top-right"}
BACK = {"back top-left", "back top-right"}


@pytest.mark.parametrize("extra,supplied", [
    ([(True, True)], set()),
    ([(True, False)], BACK),
    ([(False, True), (False, True)], FRONT),
    ([(False, True), (True, False)], FRONT | BACK),
])
def test_contribution_is_the_observed_union_minus_the_first_pair(extra, supplied):
    frames = [capture(True, True)] + [capture(*pair) for pair in extra]
    result = app_cards.measure_images(frames, 600)
    missing = (FRONT | BACK) - supplied
    assert tips(result, "merged_corner_sites") == supplied
    assert tips(result, "corner_sites_unverified") == missing
    assert tips(result, "measured_sites") >= {f"{site} corner" for site in supplied}
    assert all(f"{site} corner" not in tips(result, "measured_sites") for site in missing)
    assert int(result["corners_seen"]) + int(result["back_corners_seen"]) == 4 + len(supplied)
    # Even complete joint coverage cannot certify these first two inputs to a model.
    assert confidence.pair_issue(row_for(result))
    assert confidence.pair_issue(row_for(result | dict(corners_seen="4", back_corners_seen="4")))


def test_unavailable_and_supplied_sites_have_distinct_seals():
    result = app_cards.measure_images([capture(True, True), capture(True, False)], 600)
    key = scan_backing.assessment_key(row_for({}), result)
    for field in ("corner_sites_unverified", "merged_corner_sites"):
        assert scan_backing.assessment_key(row_for({}), result | {field: ""}) != key
    # No subsequent addition, and no uncertainty, if the first images measured every site.
    complete = app_cards.measure_images([capture(False, False), capture(True, True)], 600)
    assert not complete.get("corner_sites_unverified") and not complete.get("merged_corner_sites")


@pytest.mark.parametrize("supplied", [set(), {"back top-left"}, FRONT | BACK])
def test_old_combined_record_never_credits_missing_sites_or_modifies_the_saved_observation(supplied):
    observed = (scan_backing.SITES - FRONT - BACK) | supplied
    row = row_for({"merged_corner_sites": "|".join(sorted(FRONT | BACK)),
                   "measured_sites": "|".join(f"{s} corner" for s in sorted(observed)),
                   "corners_seen": str(2 + len(supplied & FRONT)),
                   "back_corners_seen": str(2 + len(supplied & BACK))})
    original = dict(row)
    view = app_cards.card_view(row)
    assert tips(view, "merged_corner_sites") == supplied
    assert tips(view, "corner_sites_unverified") == (FRONT | BACK) - supplied
    assert row == original
    assert confidence.pair_issue(row) and confidence.pair_issue(view)


@pytest.mark.parametrize("key", ["merged_corner_sites", "corner_sites_unverified"])
def test_dropping_image_paths_cannot_remove_a_linked_measurement_hold(key):
    assert confidence.has_capture({"card_id": "cut", key: "back top-right"})


def test_old_record_without_observed_locations_cannot_credit_an_unmeasured_corner():
    row = row_for({"merged_corner_sites": "front top-left", "measured_sites": "front top-left border"})
    view = app_cards.card_view(row)
    assert not view.get("merged_corner_sites")
    assert tips(view, "corner_sites_unverified") == {"front top-left"}
    assert confidence.pair_issue(view)
