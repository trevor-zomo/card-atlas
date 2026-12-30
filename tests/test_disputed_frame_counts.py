"""An earlier optimistic reading stays in history, outside the active face totals."""

import pytest

from card_grading import app, app_cards, evidence_checks, load_history, scan_backing
from test_export_backing import api as fixture
from test_review_receipt_migration import previous, prior_receipt

service = fixture


@pytest.mark.parametrize("sides", ["front", "back", "back|front"])
def test_disputed_frame_withdraws_current_face_coverage_only(service, monkeypatch, sides):
    row = previous(service)
    lib, cid = service.library, row["card_id"]
    row.update(corners_seen="4", back_corners_seen="4", condition_note="back right border marked",
               corner_wear="0.35", note="Keep this note", own_grade="6")
    sites = "|".join(sorted(scan_backing.SITES))
    row["measured_sites"] = "|".join(f"{s} corner" for s in sorted(scan_backing.SITES))
    row[scan_backing.COLUMN] = sites
    row[scan_backing.MERGED_TIPS] = sites
    row[scan_backing.MEASURE_MEDIA] = prior_receipt(lib, row, "direct-perimeter-v2:")
    app.write_catalogue(lib, list(row), [row])
    saved, = app.read_catalogue(lib)[1]
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: {scan_backing.PRINT_CONFLICT: sides})
    hold = evidence_checks.problem(lib, [saved], cid, grading=True)
    disputed = set(sides.split("|"))
    assert scan_backing.FRAME_RECHECKS[hold] == disputed
    for view in (app_cards.card_view(saved, hold=hold), service._card_result(saved, [saved]),
                 app_cards.card_view(app_cards.for_review(saved, hold))):
        grade = view["grade_review"]
        assert not view["scan_grade"] and grade["ai_paused"]
        for face, column in (("front", "corners_seen"), ("back", "back_corners_seen")):
            if face in disputed:
                assert not view.get(column)
                assert grade[face + "_corners"] is None
                for key in (scan_backing.COLUMN, scan_backing.MERGED_TIPS, scan_backing.EXTRA):
                    assert face + " " not in (view.get(key) or "")
            else:
                assert view[column] == "4" and grade[face + "_corners"] == 4
        progress = load_history._coverage([view], {})
        assert progress["unknown"] == [cid] and progress["backing"].get(cid) != 8
        assert grade["action"] == "inspect"
        assert grade["advice"] == scan_backing.FRAME_ADVICE + " Measure again to review any change."
        for key in ("note", "corner_wear", "condition_note", "own_grade"):
            assert view[key] == saved[key]
    assert app.read_catalogue(lib)[1] == [saved]
