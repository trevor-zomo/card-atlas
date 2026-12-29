"""Withdraw only the disputed current ratios. Preserve ordinary flags and the complete saved evidence."""

import csv
import io

import pytest

from card_grading import app, app_cards, assess, evidence_checks, prices, scan_backing
from test_export_backing import api as service_fixture
from test_review_receipt_migration import previous, prior_receipt
from test_rim_holds import _archived_group

service = service_fixture

RATIO = "back off centre (48/52 or 75/25)"
WEAR = "front bottom-right corner worn back 0.26 mm"


@pytest.mark.parametrize("sides", ["front", "back", "back|front"])
def test_new_frame_conflict_withdraws_only_the_disputed_measurements(service, monkeypatch, sides):
    row = previous(service)
    lib, cid = service.library, row["card_id"]
    row.update(centering_left_right="52/48", centering_top_bottom="49/51", centering_worst="52",
               condition_note=f"{WEAR}; {RATIO}; back right border marked", note=f"collector retained {RATIO}",
               own_grade="7", price_product=prices.BY_HAND, price_psa7="30.00", price_note="personal quote")
    row[scan_backing.MEASURE_MEDIA] = prior_receipt(lib, row, "direct-perimeter-v2:")
    app.write_catalogue(lib, list(row), [row])
    saved, = app.read_catalogue(lib)[1]
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: {scan_backing.PRINT_CONFLICT: sides})
    assert not evidence_checks.holds(lib, [saved])
    hold = evidence_checks.problem(lib, [saved], cid, grading=True)
    assert hold in scan_backing.PROJECTION_HOLDS and hold in scan_backing.MEASUREMENT_RECHECKS
    assert scan_backing.FRAME_RECHECKS[hold] == set(sides.split("|"))
    from card_grading import measurement_review

    # Saved corner and edge fields can look complete even though the
    # measurement receipt cannot support one of the two printed frames.
    assert not app_cards.is_stale(saved)
    for waiting in (False, True):
        assert measurement_review.review_ids(lib, [saved], {}, {cid: hold}, waiting=waiting) == {cid}
    projected = app_cards.for_review(saved, hold)
    for view in (service._card_result(saved, [saved]), app_cards.card_view(projected)):
        assert view[scan_backing.RECHECK] == "yes" and view["grade_review"]["ai_paused"]
        assert not any(view.get(k) for k in ("scan_grade", "ai_grade", "condition_grade", "grading_gain"))
        for key in assess.CENTERING_COLUMNS:
            assert view[key] == ("" if "front" in sides else saved[key])
        note = RATIO if "back" not in sides else "check the printed frame on the back"
        assert view["condition_note"] == f"{WEAR}; {note}; back right border marked"
        for key in ("note", "corner_wear", "own_grade", "price_psa7", "price_note"):
            assert view[key] == saved[key]
    line, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    for key in ("centering_left_right", "centering_top_bottom"):
        assert line[key] == ("" if "front" in sides else saved[key])
    assert line["note"] == saved["note"]
    assert not line["scan_grade"] and not line["judged_grade"] and not line["est_net_gain"]
    assert app.read_catalogue(lib)[1] == [saved]


@pytest.mark.parametrize("hold,signals", [
    (scan_backing.RECHECK, {}), ("", {scan_backing.RECHECK: "yes"}),
    ("", {scan_backing.PRINT_CONFLICT: "front"}), ("", {"edge_review": "front left edge at 42% from top"}),
])
def test_ordinary_flags_preserve_the_existing_raw_readings(hold, signals):
    row = dict(card_id="a", centering_left_right="52/48", centering_top_bottom="49/51",
               centering_worst="52", condition_note=RATIO) | signals
    view = app_cards.card_view(row, hold=hold)
    assert all(view[k] == row[k] for k in (*assess.CENTERING_COLUMNS, "condition_note"))


def test_different_linked_passes_can_dispute_opposite_faces(tmp_path, monkeypatch):
    rows = _archived_group(tmp_path, "", "front", False, repeat_exposure=-1)
    columns = app_cards.measured_row(tmp_path, rows[0], (rows[1],))
    columns[scan_backing.MEASURE_MEDIA] = "|".join(sorted(prior_receipt(tmp_path, row | columns, "") for row in rows))
    scan_backing.bind_assessment(rows, columns)
    for row in rows:
        row.update(columns)
    assert not evidence_checks.holds(tmp_path, rows)

    def recheck(*args, sources, **kwargs):
        side = "front" if sources[0]["card_id"] == rows[0]["card_id"] else "back"
        return {scan_backing.PRINT_CONFLICT: side}

    monkeypatch.setattr(app_cards, "measure_images", recheck)
    for order in (rows, rows[::-1]):
        holds = evidence_checks.holds(tmp_path, order, grading=True)
        assert set(holds) == {r["card_id"] for r in rows}
        assert all(scan_backing.FRAME_RECHECKS[k] == {"front", "back"} for k in holds.values())
