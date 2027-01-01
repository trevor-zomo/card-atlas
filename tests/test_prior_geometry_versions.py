"""Saved paper-edge receipts cannot authenticate measurements from a newer perimeter model."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, catalogue, evidence_checks, grader, measurement_review, scan_backing
from prior_seal import prior_seal
from test_clipped_centering import _plain_passes, paper
from test_nested_surround import COOL_BACKING, WHITE_STOCK, _add_noise, _card_face, _nested_card
from test_rim_holds import _archived_group
from test_wide_scan_surround import page


@pytest.mark.parametrize("kind", ["backing", "nested", "cool", "actual"])
@pytest.mark.parametrize("version", [f"stock-frame-v{n}" for n in range(9, 19)])
def test_pre_surround_receipt_cannot_keep_a_fictitious_grade_or_guide(tmp_path, kind, version):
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
    token = prior_seal(grader.measurement_source(tmp_path, row), row, row, version)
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
@pytest.mark.parametrize("version", [
    "old", "previous", "last", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19",
    "omitted", "mixed", "prehistory", "current", "malformed",
])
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
            if version == "v19":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after,
                    "cut-border-v12" if cut else "stock-frame-v19")
            elif version == "v18":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after,
                    "cut-border-v11" if cut else "stock-frame-v18")
            elif version == "v17":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after,
                    "cut-border-v10" if cut else "stock-frame-v17")
            elif version == "v16":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v9" if cut else "stock-frame-v16")
            elif version == "v15":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v8" if cut else "stock-frame-v15")
            elif version == "v14":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v7" if cut else "stock-frame-v14")
            elif version == "v13":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v6" if cut else "stock-frame-v13")
            elif version == "v12":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v5" if cut else "stock-frame-v12")
            elif version == "last":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v4" if cut else "stock-frame-v11")
            elif version == "previous":
                after[scan_backing.MEASURE_MEDIA] = prior_seal(
                    grader.measurement_source(tmp_path, row), row, after, "cut-border-v3" if cut else "stock-frame-v10")
            elif version == "malformed":
                after[scan_backing.MEASURE_MEDIA] = [token]
            elif version == "mixed":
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


@pytest.mark.parametrize("version", [f"stock-frame-v{n}" for n in range(9, 19)])
def test_wide_dark_surround_losing_the_back_outline_retires_an_older_clearance(tmp_path, version):
    front = _add_noise(ImageOps.expand(_card_face(size=(1500, 2100), margins=(100,) * 4, photo=True),
                                       28, COOL_BACKING), 1, 91)
    back = _nested_card(ink=(33, 95, 125), bezel=45, bezel_col=(180, 180, 180),
                        backing=50, backing_col=(16, 16, 18), stock=WHITE_STOCK, rounded_r=80)
    (tmp_path / "images").mkdir()
    for name, image in (("front", front), ("back", back)):
        image.save(tmp_path / f"images/{name}.jpg", dpi=(600, 600), quality=95)
    row = dict(card_id="old", batch="Box", dpi="600", status="ok", front_file="images/front.jpg",
               back_file="images/back.jpg", corners_seen="4", back_corners_seen="4", scan_grade="10",
               centering_worst="50", condition_grade="10", centering_top_bottom="50/50",
               centering_left_right="50/50", corner_wear="0.00", feed_edge_ceilings="[]")
    row[scan_backing.MEASURE_MEDIA] = prior_seal(grader.measurement_source(tmp_path, row), row, row, version)
    app.write_catalogue(tmp_path, [], [row])
    before = app.read_catalogue(tmp_path)[1]
    assert evidence_checks.holds(tmp_path, before, grading=True)["old"] in scan_backing.MEASUREMENT_RECHECKS
    assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("state", ["undone", "dismissed"])
def test_retired_single_pass_decision_cannot_hide_a_new_recheck(tmp_path, state):
    row = _plain_passes(tmp_path, clipped=True)[0]
    row["status"] = "ok"
    app_cards.measure_centering(tmp_path, [row], [row])
    row[scan_backing.MEASURE_MEDIA] = prior_seal(grader.measurement_source(tmp_path, row), row, row, "cut-border-v2")
    cid = row["card_id"]
    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]
    current, = rows
    holds = evidence_checks.holds(tmp_path, rows, grading=True)
    assert holds[cid] in scan_backing.MEASUREMENT_RECHECKS
    change = dict(card_id=cid, batch=row["batch"], player="", old=8, new=9, previous_level="moderate",
                  reason="Prior method", previous_reason="", locations=[], level="moderate", state=state,
                  old_front="2", old_back="2", front="2", back="2", before={cid: measurement_review._snapshot(current)},
                  after={k: current.get(k) or "" for k in app_cards.MEASURE_COLUMNS},
                  signature=measurement_review._signature(tmp_path, rows),
                  _restrictions=measurement_review.restrictions(rows))
    run = measurement_review._new_run("Prior review", 1, [change])
    catalogue.commit_review(tmp_path, lambda db: measurement_review._store(run, db))
    assert measurement_review.review_ids(tmp_path, rows, {}, holds) == {cid}


def test_a_repeated_linked_receipt_is_not_a_single_pass(tmp_path):
    row = _plain_passes(tmp_path, clipped=True)[0]
    row["status"] = "ok"
    app_cards.measure_centering(tmp_path, [row], [row])
    token = grader.measurement_seal(grader.measurement_source(tmp_path, row), row, row, linked=True)
    row[scan_backing.MEASURE_MEDIA] = "|".join((token, token))
    assert grader.measurement_binding(tmp_path, row)[1]
    assert evidence_checks.holds(tmp_path, [row], grading=True)[row["card_id"]] in scan_backing.MEASUREMENT_RECHECKS


@pytest.mark.parametrize("tamper", ["", "missing", "rebound"])
def test_unclipped_archived_preview_requires_the_exact_saved_result(tmp_path, tamper):
    row = _archived_group(tmp_path, "", "front", False)[0]
    cid = row["card_id"]
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        before = app.read_catalogue(tmp_path)[1]
        _, run = measurement_review.measure(api, before, {cid}, "Review", preview=True)
        saved = measurement_review._load(tmp_path, run["id"])
        change, = saved["changes"]
        after = change["after"]
        assert not after.get(scan_backing.MEASURE_MEDIA) and after[scan_backing.ASSESSMENT]
        if tamper:
            after["scan_grade"] = "10" if after.get("scan_grade") != "10" else "9"
            after[scan_backing.ASSESSMENT] = "" if tamper == "missing" else scan_backing.assessment_key(row, after)
            catalogue.commit_review(tmp_path, lambda db: measurement_review._store(saved, db))
        shown, = measurement_review.history(tmp_path, run["id"])["changes"]
        options = dict(run_id=run["id"], action="apply", card_ids=[cid])
        if not tamper:
            assert not shown.get("remeasure")
            measurement_review.decide(api, options)
            return
        assert shown.get("remeasure") and shown["new"] is None
        with pytest.raises(measurement_review.ApiError, match="Measure again"):
            measurement_review.decide(api, options)
        assert app.read_catalogue(tmp_path)[1] == before
