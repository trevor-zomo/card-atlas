"""Unapplied measurement findings can differ from the saved backed sites."""

import pytest

from card_grading import rescan_center, scan_backing


@pytest.mark.parametrize("saved", [2, 4])
@pytest.mark.parametrize("hold", [{"hold_run": "new", "grading_hold": True}, {"limit": 6, "priority": 0},
                                  {"manual": True, "hold_run": "new", "grading_hold": True}])
def test_recheck_advice_distinguishes_proposed_and_saved_counts(saved, hold):
    sites = sorted(scan_backing.SITES)
    row = dict(card_id="first", scanned_at="a", backing_sites="|".join(sites[:saved]))
    _, previous = scan_backing.advice(row)
    _, proposal = scan_backing.advice(row | {"backing_sites": "|".join(sites[:6])})
    reason = "Check the printed number." if hold.get("manual") else proposal
    record = dict(stamp="a", reason=reason, priority=2) | hold
    review = dict(action="rescan", advice=previous, explanation={"support": previous}, warnings=[previous])
    view = row | dict(grade_review=review, review_summary={})

    item, = rescan_center.center([row], [view], {"first": record})

    expected = reason if hold.get("manual") else "Latest check (not applied) — " + proposal
    assert item["reason"] == view["review_summary"]["reason"] == review["advice"] == expected
    assert review["explanation"]["support"] == review["warnings"][0] == previous
    assert view["backing_sites"] == row["backing_sites"]
    assert record["reason"] == reason
