"""Saved paper-edge receipts cannot authenticate measurements from a newer perimeter model."""

from contextlib import closing

import pytest

from card_grading import app, app_cards, catalogue, evidence_checks, grader, measurement_review, scan_backing
from prior_seal import prior_seal
from test_clipped_centering import _plain_passes, paper
from test_nested_surround import _nested_card
from test_wide_scan_surround import page


@pytest.mark.parametrize("kind", ["backing", "nested", "cool", "actual"])
def test_pre_surround_receipt_cannot_keep_a_fictitious_grade_or_guide(tmp_path, kind):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    (tmp_path / "images").mkdir()
    if kind == "nested":
        image = _nested_card().resize((750, 1050))
    elif kind == "cool":
        image = page(20, "flat", stock=(194, 209, 220))
    else:
        image = page(50 if kind == "backing" else 14, "flat")
    image.save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=95)
    paper(100, 100, reverse=True).resize((750, 1050)).save(tmp_path / "images/b.jpg", dpi=(300, 300), quality=95)
    row = dict(card_id="oldwide", batch="Box", front_file="images/f.jpg", back_file="images/b.jpg",
               dpi="300", status="ok", centering_left_right="50/50", centering_top_bottom="50/50",
               centering_worst="50", corners_seen="0", back_corners_seen="4", feed_edge_ceilings="[]")
    if kind == "actual":
        app_cards.measure_centering(tmp_path, [row], [row])
        assert row["centering_worst"] and not row.get(scan_backing.PRINT_CONFLICT)
    token = prior_seal(grader.measurement_source(tmp_path, row), row, row, "stock-frame-v9")
    row[scan_backing.MEASURE_MEDIA] = token
    app.write_catalogue(tmp_path, [], [row])
    before = app.read_catalogue(tmp_path)[1]
    assert grader.measurement_binding(tmp_path, before[0]) == (token, True)
    expected = {} if kind == "actual" else {"oldwide": "front_frame_recheck"}
    assert evidence_checks.holds(tmp_path, before, grading=True) == expected
    with closing(app.CardApp(tmp_path, "", "")) as api:
        view, = api.state()["cards"]
        if kind == "actual":
            assert view.get("centering_worst") == row["centering_worst"]
        else:
            assert not view.get("centring_grade") and not view.get("centering_worst")
            assert view.get(scan_backing.RECHECK)
            assert not view.get("scan_grade")
            assert not api.inspect_card("oldwide")["measured"]
        assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("cut", [True, False])
@pytest.mark.parametrize("version", ["old", "omitted", "mixed", "prehistory", "current"])
def test_only_current_single_preview_can_be_applied(tmp_path, cut, version):
    row = _plain_passes(tmp_path, clipped=cut)[0]
    row["status"] = "ok"
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    app.write_catalogue(tmp_path, [], [row])
    cid = row["card_id"]
    before = app.read_catalogue(tmp_path)[1]
    with closing(app.CardApp(tmp_path, "", "")) as api:
        _, run = measurement_review.measure(api, before, {cid}, "Review", preview=True)
        assert run["pending"] == 1
        saved = measurement_review._load(tmp_path, run["id"])
        change, = saved["changes"]
        after = change["after"]
        assert after[scan_backing.MEASURE_MEDIA]
        if version != "current":
            token = prior_seal(grader.measurement_source(tmp_path, row), row, after,
                               "cut-border-v2" if cut else "stock-frame-v9")
            if version == "mixed":
                after[scan_backing.MEASURE_MEDIA] += "|" + token
            elif version == "prehistory":
                for key in measurement_review._OPTIONAL_DEFAULTS:
                    after.pop(key, None)
                after["centering_top_bottom"] = "50/50"
                after["centering_worst"] = "50"
            else:
                after[scan_backing.MEASURE_MEDIA] = token if version == "old" else ""
            catalogue.commit_review(tmp_path, lambda db: measurement_review._store(saved, db))
        shown, = measurement_review.history(tmp_path, run["id"])["changes"]
        options = {"run_id": run["id"], "action": "apply", "card_ids": [cid]}
        if version == "current":
            assert not shown.get("remeasure")
            measurement_review.decide(api, options)
            measured, = app.read_catalogue(tmp_path)[1]
            assert grader.measurement_binding(tmp_path, measured) == (after[scan_backing.MEASURE_MEDIA], False)
            return
        assert shown.get("remeasure") and shown["new"] is None
        with pytest.raises(measurement_review.ApiError, match="Measure again"):
            measurement_review.decide(api, options)
        assert app.read_catalogue(tmp_path)[1] == before
        assert measurement_review._load(tmp_path, run["id"]) == saved
        measurement_review.decide(api, options | {"action": "dismiss"})
        assert app.read_catalogue(tmp_path)[1] == before
