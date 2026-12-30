"""Stored grade limits cannot be strengthened by an omitted historical CSV header."""

import csv
import io
from contextlib import closing

import pytest

from card_grading import app, app_cards, prices
from test_clipped_centering import _plain_passes
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


@pytest.mark.parametrize("grade", ["9", "10"])
@pytest.mark.parametrize("keep_files", [True, False])
def test_missing_front_count_in_legacy_catalogue_is_not_a_measured_corner(tmp_path, grade, keep_files):
    row = _plain_passes(tmp_path, clipped=False)[0]
    row.update(year="1981", brand="TOPPS", card_number="10", status="ok",
               centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
               condition_grade=grade, scan_grade=grade, price_product=prices.BY_HAND, price_ungraded="10.00",
               price_psa9="250.00", price_psa10="1000.00", triage="submit")
    row.pop("corners_seen", None)
    if not keep_files:
        for key in ("front_file", "back_file", "dpi"):
            row.pop(key)
    path = tmp_path / "cards.csv"
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
    before = path.read_bytes()
    columns, (saved,) = app.read_catalogue(tmp_path)
    assert "corners_seen" not in columns and "corners_seen" not in saved
    with closing(_open_app(tmp_path)) as service:
        view, = service.state()["cards"]
        submission, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    assert not view["condition_grade"] and not view["scan_grade"]
    assert not view.get("corners_seen")
    assert view["centring_grade"] == ("10" if keep_files else "")
    assert view["grade_review"]["ceiling"] is None and view["review_summary"]["grade"] is None
    assert not view["judged_grade"] and not view["grading_gain"]
    assert not submission["scan_grade"] and not submission["scan_limit"]
    assert prices.condition_grade(saved) is None and prices.scan_grade(saved) is None
    assert path.read_bytes() == before and app.read_catalogue(tmp_path)[1] == [saved]


def test_unknown_coverage_preserves_adverse_limits_and_standalone_comparisons():
    row = dict(card_id="box-1", dpi="600", condition_grade="7", centering_worst="50")
    assert prices.scan_grade(row) == 7
    assert app_cards.card_view(row)["scan_grade"] == "7"
    assert prices.scan_grade(dict(condition_grade="9", centering_worst="50")) == 9
    assert prices.scan_grade(row | {"condition_grade": "9", "corners_seen": "2"}) == 9
