"""Old clipped scans should retain their history, not an unsupported centering badge."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, capture, evidence_checks, grader, measurement_review, scan_backing
from test_clipped_centering import _plain_passes


def single(root):
    app.save_settings(root, {"auto": False, "notify": False})
    row = _plain_passes(root, clipped=True)[0]
    row["status"] = "ok"
    app_cards.measure_centering(root, [row], [row])
    assert row["centering_cropped"] == "top"
    return row


def test_fresh_clipped_intake_does_not_start_in_the_old_measurement_queue(tmp_path):
    row = _plain_passes(tmp_path, clipped=True)[0]
    row["status"] = "ok"
    assert not row.get("scan_grade") and not row.get(scan_backing.MEASURE_MEDIA)
    app.write_catalogue(tmp_path, [], [row])
    _, fresh = app.read_catalogue(tmp_path)
    assert not evidence_checks.holds(tmp_path, fresh, grading=True)


@pytest.mark.parametrize("receipt", ["stock-frame-v9", "cut-border-v1", "stock-frame-v5", "unversioned"])
def test_prior_single_feed_measurement_needs_review_even_without_a_second_scan(tmp_path, receipt):
    row = single(tmp_path)
    if receipt != "cut-border-v1":
        row["centering_cropped"] = ""
    source = grader.measurement_source(tmp_path, row)
    tokens = grader._measurement_tokens(source, row, row)
    prior = {"stock-frame-v9": 2, "cut-border-v1": 1, "stock-frame-v5": -2, "unversioned": -1}[receipt]
    row[scan_backing.MEASURE_MEDIA] = tokens[prior]
    app.write_catalogue(tmp_path, [], [row])
    cid = row["card_id"]
    _, original = app.read_catalogue(tmp_path)
    assert grader.measurement_binding(tmp_path, original[0]) == (tokens[prior], True)
    assert not evidence_checks.holds(tmp_path, original)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        held = evidence_checks.holds(tmp_path, original, grading=True)
        assert held == {cid: scan_backing.RECHECK}
        state = api.state()
        view = state["cards"][0]
        assert state["stale_measurements"] == 1
        assert view[scan_backing.RECHECK] == "yes"
        assert not view.get("scan_grade")
        assert not view.get("centring_grade")
        assert not api.waiting(original)["grade"]
        assert app.read_catalogue(tmp_path)[1] == original
        if receipt == "cut-border-v1":
            run = api.measure_card(cid)["measurement_run"]
            assert run["saved"] == 1
            assert not grader.measurement_binding(tmp_path, app.read_catalogue(tmp_path)[1][0])[1]
            return
        if receipt != "stock-frame-v9":
            return
        _, run = measurement_review.measure(api, original, {cid}, "Review older clipped margins", preview=True)
        assert run["pending"] == 1
        assert app.read_catalogue(tmp_path)[1] == original
        decision = dict(run_id=run["id"], card_ids=[cid])
        measurement_review.decide(api, decision | dict(action="apply"))
        _, fresh = app.read_catalogue(tmp_path)
        assert fresh[0]["centering_cropped"] == "top"
        assert not grader.measurement_binding(tmp_path, fresh[0])[1]
        assert not evidence_checks.holds(tmp_path, fresh, grading=True)
        measurement_review.decide(api, decision | dict(action="undo"))
        _, restored = app.read_catalogue(tmp_path)
        assert restored[0][scan_backing.MEASURE_MEDIA] == original[0][scan_backing.MEASURE_MEDIA]
        assert not restored[0].get("centering_cropped")
    with closing(app.CardApp(tmp_path, "", "")) as reopened:
        assert not reopened.state()["cards"][0].get("scan_grade")
        assert not reopened.waiting(restored)["grade"]


def test_current_single_feed_receipt_still_reports_the_measured_corners(tmp_path):
    row = single(tmp_path)
    app.write_catalogue(tmp_path, [], [row])
    saved = app.read_catalogue(tmp_path)[1]
    assert capture.intake_cut(saved[0])
    assert not grader.measurement_binding(tmp_path, saved[0])[1]
    assert not evidence_checks.holds(tmp_path, saved, grading=True)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        current = api.state()["cards"][0]
        assert current.get("centering_cropped") == "top"
        assert current["corners_seen"] == "2"
        assert current["back_corners_seen"] == "2"
        assert not current.get(scan_backing.RECHECK)
