"""A current grade must be independent of every protected peer, even before editing a link."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, evidence_checks, grader, measurement_review, scan_backing
from test_delete_split_swap_guards import _setup_protected_peer_group
from test_protection_activity_restore import _open_app


@pytest.mark.parametrize("merged", [False, True])
def test_legacy_card_with_protected_peer_stays_paused_until_loose_pass_is_measured(tmp_path, merged):
    owner, peer, _ = _setup_protected_peer_group(tmp_path, peer_mode="manual", merged_tips=merged)
    cid = owner["card_id"]
    rows = app.read_catalogue(tmp_path)[1]
    assert not evidence_checks.holds(tmp_path, rows)
    held = evidence_checks.holds(tmp_path, rows, grading=True)
    assert held.get(cid) in scan_backing.MEASUREMENT_RECHECKS
    assert evidence_checks.problem(tmp_path, rows, cid, grading=True) == held[cid]
    assert cid in measurement_review.review_ids(tmp_path, rows, {}, held)
    with closing(_open_app(tmp_path)) as api:
        state = api.state()
        view = next(c for c in state["cards"] if c["card_id"] == cid)
        assert not any(view.get(k) for k in ("scan_grade", "ai_grade", "condition_grade", "corners_seen",
                                             "back_corners_seen", "centering_worst", "grading_gain"))
        assert view["own_grade"] == "7" and view["note"] == "Keep collector note"
        assert not view.get("protection") and view["grade_review"]["ai_paused"]
        assert "protected" in view["grade_review"]["advice"].lower()
        assert view["grade_review"]["action"] != "rescan"
        assert state["submission"]["net"] != "173.00"
        assert app.read_catalogue(tmp_path)[1] == rows
    assert next(r for r in rows if r["card_id"] == peer["card_id"])["protection"]


@pytest.mark.parametrize("copied", [False, True])
def test_independently_measured_loose_pass_can_still_count_with_a_protected_peer(tmp_path, copied):
    owner, _, _ = _setup_protected_peer_group(tmp_path, peer_mode="manual")
    columns, rows = app.read_catalogue(tmp_path)
    single = next(r for r in rows if r["card_id"] == owner["card_id"])
    grader.clear_grade_from_row(single)
    app_cards.measure_centering(tmp_path, [single], [single])
    assert single["scan_grade"] == "8" and single[scan_backing.MEASURE_MEDIA]
    if copied:
        repeat = next(r for r in rows if r["card_id"] != single["card_id"])
        repeat[scan_backing.MEASURE_MEDIA] = single[scan_backing.MEASURE_MEDIA]
    app.write_catalogue(tmp_path, columns, rows)
    saved = app.read_catalogue(tmp_path)[1]
    assert not evidence_checks.problem(tmp_path, saved, single["card_id"], grading=True)
    with closing(_open_app(tmp_path)) as api:
        current = next(r for r in api.state()["cards"] if r["card_id"] == single["card_id"])
        assert current["scan_grade"] == "8"
        assert not current.get("ai_grade")
    assert app.read_catalogue(tmp_path)[1] == saved
    if copied:
        changed = [r | {"scan_grade": "9", "condition_grade": "9"} if r["card_id"] == single["card_id"] else r
                   for r in saved]
        assert evidence_checks.problem(tmp_path, changed, single["card_id"], grading=True)
        with closing(_open_app(tmp_path)) as api:
            api.delete_card(repeat["card_id"])
        loose, = app.read_catalogue(tmp_path)[1]
        assert loose[scan_backing.MEASURE_MEDIA] == single[scan_backing.MEASURE_MEDIA]
        assert loose["scan_grade"] == "8"
