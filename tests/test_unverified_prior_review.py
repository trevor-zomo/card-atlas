"""An unverifiable count is history, never proof that fewer sites cannot be reported."""

from contextlib import closing

import pytest

from card_grading import app, duplicates, evidence_checks, grader, measurement_review, protection, scan_backing
from test_changed_measurement_sources import _alter
from test_clipped_centering import _plain_passes
from test_independent_decisions import CODE, FIELDS, OWNER, PEER, row
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id

MEDIA = scan_backing.MEASURE_MEDIA


def _prepare(root, variant):
    app.save_settings(root, {"auto": False, "notify": False})
    saved = _plain_passes(root, clipped=True)[0]
    saved.update(card_id=OWNER, batch="Box1", status="ok", read_by="hand", card_code=CODE, **FIELDS,
                 corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9",
                 centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
                 feed_edge_ceilings="[]", ai_grade="9", ai_expected="9.00", ai_model="previous",
                 ai_probs=grader.format_probs({9: 1.0}), measurement_media_sha256="b" * 64)
    if variant == "merged":
        saved[scan_backing.MERGED_TIPS] = "front top-left|front top-right"
    if variant == "pruned":
        saved["measurement_revision"] = "old-run"
    if variant == "worn":
        saved["corner_wear"] = "0.31"
        saved["condition_note"] = "front top-left corner worn back 0.31 mm"
    if variant == "lower":
        saved.update(condition_grade="5", scan_grade="5")
    if variant == "bound":
        saved[MEDIA] = grader.measurement_key(root, saved)
    peer = row(root, PEER, shade=10, same_as=OWNER, duplicate=duplicates.RESCAN,
               protection=protection.MANUAL, read_by="hand")
    peer[MEDIA] = saved[MEDIA]
    app.write_catalogue(root, [], [saved, peer])
    with closing(_open_app(root)) as service:
        service.delete_card(PEER)
    return _by_id(root)[OWNER]


@pytest.mark.parametrize("variant", ["empty", "merged", "pruned"])
def test_a_clipped_corrective_measurement_needs_review_even_when_limits_are_equal(tmp_path, variant):
    saved = _prepare(tmp_path, variant)
    assert saved[MEDIA] == "b" * 64
    with closing(_open_app(tmp_path)) as service:
        result = service.measure_card(OWNER)
        run = result["measurement_run"]
        assert run["pending"] == 1 and not run["protected"] and not run["saved"]
        assert not result["corners_seen"] and not result["ai_grade"] and not result["scan_grade"]
        assert _by_id(tmp_path)[OWNER] == saved
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert "could not be verified" in change["reason"]
        assert change["front"] == change["back"] == "2"
        assert len(change["locations"]) == 4
        assert change["old"] == change["new"] == 9
        measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    with closing(_open_app(tmp_path)) as service:
        fresh = _by_id(tmp_path)[OWNER]
        assert fresh["corners_seen"] == fresh["back_corners_seen"] == "2"
        assert grader.measurement_binding(tmp_path, fresh) == (fresh[MEDIA], False)
        shown, = service.state()["cards"]
        assert not shown.get("ai_grade") and not shown.get("grading_gain") and shown["grade_review"]["ai_paused"]
        assert shown["corners_seen"] == shown["back_corners_seen"] == "2"
        if variant == "merged":
            # The history is intact, but the recorded contributor is no longer present.
            with pytest.raises(app.ApiError, match="contributing scans"):
                measurement_review.decide(service, dict(action="undo", run_id=run["id"], card_ids=[OWNER]))
            assert _by_id(tmp_path)[OWNER] == fresh
            assert measurement_review._load(tmp_path, run["id"])["changes"][0]["before"][OWNER][MEDIA] == saved[MEDIA]
            return
        measurement_review.decide(service, dict(action="undo", run_id=run["id"], card_ids=[OWNER]))
        restored = _by_id(tmp_path)[OWNER]
        assert restored[MEDIA] == saved[MEDIA] and restored["corners_seen"] == "4"
        assert evidence_checks.problem(tmp_path, [restored], OWNER, grading=True)
        assert not service.state()["cards"][0]["corners_seen"]


@pytest.mark.parametrize("variant", ["bound", "worn", "lower"])
def test_a_current_count_lost_wear_or_higher_limit_cannot_be_overridden(tmp_path, variant):
    saved = _prepare(tmp_path, variant)
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        assert run["protected"] == 1 and not run["pending"] and not run["saved"]
        with pytest.raises(app.ApiError):
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert _by_id(tmp_path)[OWNER] == saved


def test_changed_source_cannot_be_approved_from_a_corrective_preview(tmp_path):
    saved = _prepare(tmp_path, "empty")
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        assert run["pending"] == 1
        _alter(tmp_path / saved["front_file"])
        with pytest.raises(app.ApiError):
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert _by_id(tmp_path)[OWNER] == saved
