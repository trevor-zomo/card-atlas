"""AI inputs and projected values follow the same raw evidence as the physical card."""

import base64
import csv
import io
import json

import pytest
from PIL import Image, ImageDraw

from card_grading import (
    app,
    app_cards,
    capture,
    evidence_checks,
    grade_explanation,
    grader,
    grading_plan,
    measurement_review,
    prices,
    protection,
    rescan_center,
    scan_backing,
    specimens,
    storage,
)
from independent_faces import independent_faces, linked_key
from synthetic_surround import textured_backing


def sample(**changes):
    row = dict(card_id="A-0001", batch="A", position="1", card_code="1991-TOPPS-1-PLAYER", player="TEST PLAYER",
                year="1991", brand="TOPPS", card_number="1", scanned_at="2026-01-03", status="ok",
                front_file="images/front.png", back_file="images/back.png", dpi="600", capture_source="scanner",
                centering_worst="52", corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]",
                condition_grade="10", scan_grade="10", ai_grade="10", ai_model="fixture",
                ai_probs=grader.format_probs({10: 1}), ai_expected="10.00", triage="submit",
                price_product="price guide: TEST PLAYER #1", price_ungraded="4",
                price_psa9="100", price_psa10="200") | changes
    row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    return row


def withheld(view):
    assert view["grade_review"]["ai_paused"] is True
    assert view["grade_review"]["prediction"] is view["grade_review"]["within_one"] is None
    assert view["grade_review"]["ceiling"] != 10 and view["condition_grade"] != "10"
    assert not any(view.get(k) for k in (*grader.AI_GRADE_COLUMNS, "ai_ev", "ai_prob_map", "judged_grade",
                                         "grading_gain", "worth_grading", "long_shot", "long_gain"))
    assert "worth grading" not in view["set_aside"]
    assert view["review_summary"]["interval"] is None
    assert (view["review_summary"]["comparison"] or {}).get("gain") is None
    assert view["review_summary"]["recommendation"] != "Consider grading"
    checks = dict(stale=False, checks=dict.fromkeys(grading_plan.CHECKS, "ok"))
    entry = grading_plan.decision(view, None, checks, None, 2500, 5000, True)
    assert entry["group"] != "ready" and entry["gain"] is None


@pytest.mark.parametrize("change", [
    dict(back_file=""), dict(front_file=""), dict(back_file="images/front.png"), dict(corners_seen="3"),
    dict(back_corners_seen="0"), dict(back_corners_seen="bad"), dict(centering_worst=""), dict(condition_grade=""),
    dict(feed_edge_ceilings=""), dict(feed_edge_ceilings="[10,8]"), dict(feed_edge_ceilings="null"),
    dict(measured_sites="front bottom-right corner"), dict(centering_inferred="right"), dict(centering_cropped="top"),
    dict(capture_source="photo"), dict(dpi=""), dict(dpi="72"), dict(dpi="300"), dict(status="needs_review"),
    dict(note=capture.NOTE_CUT_OFF), dict(backing_conflicts="front centering"), dict(backing_sites="alignment"),
    dict(capture_checks='[{"code":"glare","side":"front"}]'), dict(capture_checks='[{"code":"corner","side":"back"}]'),
    dict(read_front="TEST PLAYER", read_back="WRONG PLAYER"), dict(protection=protection.MANUAL),
    dict(miscut="marked"), dict(second_look="review"), dict(duplicate="rescan", same_as="A-0002"),
])
def test_incomplete_images_cannot_fund_a_submission_or_go_to_the_model(change):
    row = sample(**change)
    before = row.copy()
    assert not grader.batch_eligible(row) and not prices.ai_grade(row)
    assert not prices.judged_grade(row) and not prices.long_shot(row)
    assert grader.expected_grading_ev({10: 1}, row) is None
    withheld(app_cards.card_view(row))
    assert row == before
    assert app_cards.submission([row], 25)["net"] == "-25.00"
    ungraded = row | dict.fromkeys(grader.AI_GRADE_COLUMNS, "")
    assert not prices.judged_grade(ungraded) and not prices.long_shot(ungraded)


def test_conflicting_shadow_cannot_certify_an_affected_corner_or_model_input():
    data = dict(paired=True, dpi=600, cut=False, raw=dict.fromkeys(scan_backing.EDGES, 15),
                saved=dict.fromkeys(scan_backing.EDGES, 4), overhang={"leading": 0, "trailing": 0})
    row = sample(front_backing=json.dumps(data), back_backing=json.dumps(data),
                 backing_sites="|".join(sorted(scan_backing.SITES)))
    assert grader.batch_eligible(row)
    data["shadows"] = ["leading"]
    assert scan_backing._supported(data, "top") == {"bottom-left", "bottom-right"}
    row["back_backing"] = json.dumps(data)
    withheld(app_cards.card_view(row))
    assert not grader.batch_eligible(row)


def test_qualified_estimates_manual_grades_and_wear_remain_distinct():
    row = sample()
    view = app_cards.card_view(row)
    assert grader.batch_eligible(row) and view["grade_review"]["ai_paused"] is False
    assert view["ai_grade"] == view["scan_grade"] == "10" and view["grading_gain"] == "171.00"
    assert view["review_summary"]["recommendation"] == "Consider grading"
    assert app_cards.submission([row], 25)["net"] == "171.00"
    coarse = sample(dpi="300", condition_grade="9", ai_grade="9", ai_expected="9.00",
                    ai_probs=grader.format_probs({9: 1}))
    assert grader.batch_eligible(coarse) and app_cards.card_view(coarse)["grading_gain"] == "71.00"
    wear = sample(condition_grade="7", corners_seen="2", condition_note="front top-left corner worn back 0.31 mm")
    observed = app_cards.card_view(wear)
    withheld(observed)
    assert observed["scan_grade"] == "7" and "0.31 mm" in observed["grade_review"]["limiter"]
    owner = app_cards.card_view(wear | {"own_grade": "9"})
    assert owner["own_grade"] == "9" and owner["review_summary"]["source"] == "owner"
    assert owner["review_summary"]["recommendation"] == "Check the grade" and not owner["ai_grade"]
    owner_prices = app_cards.card_view(row | {"price_product": prices.BY_HAND})
    for result in (view, owner_prices):
        grade_explanation.require_pair(result)
        withheld(result)
    assert row["price_ungraded"] == "4" and row["price_psa10"] == "200"
    assert view["price_unconfirmed"] and not view["price_ungraded"] and not view["price_psa10"]
    assert owner_prices["price_ungraded"] == "4" and owner_prices["price_psa10"] == "200"


def test_held_scan_cannot_lead_a_copy_comparison():
    high = app_cards.card_view(sample(corners_seen="3", condition_grade="9"))
    other = app_cards.card_view(sample(card_id="A-0002", condition_grade="8", ai_grade="", ai_probs=""))
    group, = storage._best_copies([high, other], set())
    assert not group["leaders"] and group["measured"] == 1
    third = app_cards.card_view(sample(card_id="A-0003", condition_grade="7", ai_grade="", ai_probs=""))
    group, = storage._best_copies([high, other, third], set())
    assert group["leaders"] == ["A-0002"] and group["measured"] == 2


def rejected(*args, **kwargs):
    pytest.fail("A camera, scanner or model was reached on a held path")


@pytest.fixture
def api(tmp_path, monkeypatch):
    for name in ("find_scanner", "inspect_scanner", "list_scanners", "scan_pages"):
        monkeypatch.setattr(capture, name, rejected)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", rejected)
    (tmp_path / "images").mkdir()
    row = sample() | dict.fromkeys(grader.AI_GRADE_COLUMNS, "")
    for side, color in (("front", "crimson"), ("back", "blue")):
        face = Image.new("RGB", (1556, 2156), (198, 207, 215))
        face.paste((245, 245, 238), (28, 28, 1528, 2128))
        face.paste(color, (108, 108, 1448, 2048))
        face.save(tmp_path / row[side + "_file"], dpi=(600, 600))
    row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(tmp_path, row)
    app.write_catalogue(tmp_path, list(row), [row])
    service = app.CardApp(tmp_path)
    service.start = lambda name, work, **kwargs: work(app.Job(name, False))
    service.grader_state = lambda *a, **k: dict(reachable=True, model="fixture", url=service.settings()["grader_url"])
    service.reader_state = lambda *a, **k: dict(reachable=False, model="", url="")
    try:
        yield service
    finally:
        service.close()


def answer():
    return dict(grade=10, expected_grade=10, probs={10: 1.0}, model="fixture", has_back=True)


@pytest.mark.parametrize("change", [
    {"condition_grade": "9"}, {"corner_wear": "0.01"}, {"centering_worst": "54"},
    {"feed_edge_ceilings": "[7]"}, {"condition_note": ""}, {"measured_sites": ""},
    {"centering_left_right": "49/51"}, {"border_marks": "1.5"},
])
def test_changed_readings_cannot_reuse_a_media_receipt(api, change):
    columns, (row,) = app.read_catalogue(api.library)
    sites = "|".join(f"{name} corner" for name in sorted(scan_backing.SITES))
    row.update(condition_grade="7", scan_grade="7", corner_wear="0.31", measured_sites=sites,
               condition_note="front top-left corner worn back 0.31 mm")
    row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(api.library, row)
    app.write_catalogue(api.library, columns, [row])
    assert api.waiting([row])["grade"]
    changed = row | change
    assert grader.measurement_source(api.library, changed) == grader.measurement_source(api.library, row)
    app.write_catalogue(api.library, columns, [changed])
    verify_api_hold(api)
    assert app.read_catalogue(api.library)[1][0][scan_backing.MEASURE_MEDIA] == row[scan_backing.MEASURE_MEDIA]
    app.write_catalogue(api.library, columns, [row])
    assert api.waiting([row])["grade"]


def verify_api_hold(api):
    row, *_ = rows = app.read_catalogue(api.library)[1]
    state = api.state()
    withheld(state["cards"][0])
    withheld(api._card_result(row, rows))
    assert not api.waiting(rows)["grade"] and state["submission"]["net"] == "-25.00"
    line, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
    assert not any(line[k] for k in ("judged_grade", "est_net_gain", "scan_grade"))
    assert not specimens.detail(api, row["card_id"])["ai_grade"]
    with pytest.raises(app.ApiError):
        api.ai_grade_card(row["card_id"])
    api.ai_grade_batch({"card_ids": [row["card_id"]]})


@pytest.mark.parametrize("decision", ["dismiss", "undo"])
def test_independent_measurements_do_not_authorize_a_grade_on_a_new_link(api, decision):
    library = api.library
    _, (first,) = app.read_catalogue(library)
    other = (first | dict.fromkeys(app_cards.MEASURE_COLUMNS, "")
             | dict(card_id="A-0002", position="2", front_file="images/second_front.png",
                    back_file="images/second_back.png", second_look="review", triage=""))
    for row in (first, other):
        for side, color in (("front", "crimson"), ("back", "navy")):
            face = Image.new("RGB", (1556, 2156), (198, 207, 215))
            radius = 20 if row is other and side == "front" else 0
            ImageDraw.Draw(face).rounded_rectangle((28, 28, 1527, 2127), radius, (245, 245, 238))
            face.paste(color, (108, 108, 1448, 2048))
            face.paste("lime", (390, 583, 904, 1320))
            face.paste("black", (544, 800, 779, 1200))
            face.save(library / row[side + "_file"], dpi=(600, 600))
    app_cards.measure_centering(library, [first])
    assert first["scan_grade"] == "10"
    grader.apply_grade_to_row(first, answer(), media=grader.pair_digest(library, first))
    app.write_catalogue(library, list(first), [first, other])
    link = rescan_center.resolve(api, dict(card_id=other["card_id"], target_id=first["card_id"],
                                        decision="link", stamp=other["scanned_at"],
                                        target_stamp=first["scanned_at"], code=other["card_code"]))
    change = dict(run_id=link["run_id"], card_ids=[first["card_id"]])
    assert measurement_review.history(library, link["run_id"])["pending"] == 1
    verify_api_hold(api)
    if decision == "undo":
        measurement_review.decide(api, change | dict(action="apply"))
        rows = app.read_catalogue(library)[1]
        assert 0 < int(rows[0]["scan_grade"]) < 10
        assert not evidence_checks.holds(library, rows, grading=True)
        assert not api._card_result(rows[0], rows)["ai_grade"]
    measurement_review.decide(api, change | dict(action=decision))
    verify_api_hold(api)
    row, peer = app.read_catalogue(library)[1]
    assert peer["same_as"] == row["card_id"] and row["ai_grade"] == "10"
    assert app.read_catalogue(library)[1][0]["scan_grade"] == "10"
    # A fresh measurement can still be approved and maintained as a group.
    fresh = api.measure_card(row["card_id"])["measurement_run"]
    assert fresh["pending"] == 1
    measurement_review.decide(api, change | dict(action="apply", run_id=fresh["id"]))
    api.rotate_card(peer["card_id"], "front", 180)
    rows = app.read_catalogue(library)[1]
    assert not evidence_checks.holds(library, rows, grading=True)
    assert 0 < int(rows[0]["scan_grade"]) < 10
    assert not api._card_result(rows[0], rows)["ai_grade"]


@pytest.mark.parametrize("field,value", [("protection", "manual"), ("note", capture.NOTE_CUT_OFF)])
def test_conflicting_independent_wear_stays_protected_and_holds_ai_grade_on_link(api, field, value):
    library = api.library
    _, (first,) = app.read_catalogue(library)
    other = (first | dict.fromkeys(app_cards.MEASURE_COLUMNS, "")
             | dict(card_id="A-0002", position="2", front_file="images/second_front.png",
                    back_file="images/second_back.png", second_look="review", triage=""))
    for row in (first, other):
        for side, color in (("front", "crimson"), ("back", "navy")):
            face = Image.new("RGB", (1556, 2156), (198, 207, 215))
            radius = 20 if row is other and side == "front" else 0
            ImageDraw.Draw(face).rounded_rectangle((28, 28, 1527, 2127), radius, (245, 245, 238))
            face.paste(color, (108, 108, 1448, 2048))
            face.paste("lime", (390, 583, 904, 1320))
            face.paste("black", (544, 800, 779, 1200))
            face.save(library / row[side + "_file"], dpi=(600, 600))
        app_cards.measure_centering(library, [row])
    assert first["scan_grade"] == "10" and int(other["condition_grade"]) < 10
    grader.apply_grade_to_row(first, answer(), media=grader.pair_digest(library, first))
    app.write_catalogue(library, list(first), [first, other])
    link = rescan_center.resolve(api, dict(card_id=other["card_id"], target_id=first["card_id"],
                                        decision="link", stamp=other["scanned_at"],
                                        target_stamp=first["scanned_at"], code=other["card_code"]))
    run = measurement_review.history(library, link["run_id"])
    assert run["protected"] == 1 and not run["pending"] and not run["saved"]
    verify_api_hold(api)
    api.update_card(other["card_id"], {field: value})
    api.update_card(other["card_id"], {field: ""})
    verify_api_hold(api)
    api.rotate_card(other["card_id"], "front", 180)
    verify_api_hold(api)
    assert app.read_catalogue(library)[1][0]["scan_grade"] == "10"
    fresh = api.measure_card(first["card_id"])["measurement_run"]
    assert fresh["protected"] == 1 and not fresh["pending"]
    verify_api_hold(api)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "linked_photo", "cut", "quality"])
def test_new_and_saved_grades_use_current_files_and_the_same_linked_group(api, monkeypatch, fault):
    columns, (row,) = app.read_catalogue(api.library)
    assert api.waiting([row])["grade"]
    row.update(sample())
    path = api.library / row["back_file"]
    rows = [row]
    if fault == "missing":
        path.unlink()
        with pytest.raises(grader.ScanPreparationError):
            grader.prepare_grade_images(api.library / row["front_file"], path)
    elif fault == "duplicate":
        path.write_bytes((api.library / row["front_file"]).read_bytes())
    elif fault == "linked_photo":
        photo = row | dict(card_id="A-0002", capture_source="photo", duplicate="rescan",
                           same_as=row["card_id"], triage="")
        assert evidence_checks.problem(api.library, [row, photo], row["card_id"]) == "pair"
        photo = independent_faces(api.library, photo)
        keys = sorted(linked_key(api.library, r) for r in (row, photo))
        row[scan_backing.MEASURE_MEDIA] = photo[scan_backing.MEASURE_MEDIA] = "|".join(keys)
        rows.append(photo)
    elif fault == "cut":
        row["note"] = capture.NOTE_CUT_OFF
    else:
        row["capture_checks"] = '[{"code":"blur","side":"back"}]'
    app.write_catalogue(api.library, columns, rows)
    if fault == "linked_photo":
        assert not evidence_checks.problem(api.library, rows, row["card_id"])
    verify_api_hold(api)
    restored = app.read_catalogue(api.library)[1]
    assert restored[0]["ai_grade"] == "10"
    for entry in restored:
        grader.clear_grade_from_row(entry)
    app.write_catalogue(api.library, columns, restored)
    verify_api_hold(api)
    if fault == "linked_photo":
        restored[1]["capture_source"] = "scanner"
        keys = sorted(linked_key(api.library, r) for r in restored)
        for entry in restored:
            entry[scan_backing.MEASURE_MEDIA] = "|".join(keys)
        app.write_catalogue(api.library, columns, restored)
        assert api.waiting(restored)["grade"]


@pytest.mark.parametrize("batch", [False, True])
def test_valid_results_bind_to_the_exact_crops_and_measurements(api, monkeypatch, batch):
    cid = "A-0001"
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: answer())
    if batch:
        api.ai_grade_batch({"card_ids": [cid]})
    else:
        api.ai_grade_card(cid)
    monkeypatch.setattr(grader, "grade_for_model", rejected)
    columns, (row,) = app.read_catalogue(api.library)
    assert row[grader.AI_MEDIA] and row[grader.AI_EVIDENCE] and grader.current_estimate(row)
    view = api.state()["cards"][0]
    assert not any(k.endswith("_sha256") for k in view)
    assert view["grading_gain"] == "171.00" and view["ai_grade"] == "10"
    path = api.library / row["back_file"]
    before = path.read_bytes()
    Image.new("RGB", (1556, 2156), "navy").save(path, dpi=(600, 600))
    assert evidence_checks.problem(api.library, [row], cid, grading=True) == scan_backing.RECHECK
    verify_api_hold(api)
    path.write_bytes(before)
    assert api.state()["submission"]["net"] == "171.00"
    for change in ({"centering_worst": "54"}, {"image_revision": "changed"}, {"ai_grade": "8"},
                   {"ai_probs": grader.format_probs({8: 1})}):
        changed = row | change
        assert not grader.current_estimate(changed)
        view = app_cards.card_view(changed)
        assert not view["ai_grade"] and not view["ai_ev"] and not view["grading_gain"]
    assert grader.current_estimate(row | dict(price_psa10="550", own_grade="9"))
    info = specimens.detail(api, cid)
    submitted = specimens.record(api, dict(action="submit", card_id=cid, submitted=info["today"],
                                            version=info["version"]))
    app.write_catalogue(api.library, columns, [row | {"protection": "manual"}])
    assert not specimens.detail(api, cid)["ai_grade"]
    assert submitted["records"][0]["ai_grade"] == "10"
    assert specimens.detail(api, cid)["records"] == submitted["records"]


@pytest.mark.parametrize("batch", [False, True])
def test_measurement_change_during_prediction_discards_the_answer(api, monkeypatch, batch):
    cid = "A-0001"

    def changed(*_):
        columns, (row,) = app.read_catalogue(api.library)
        row["centering_worst"] = "54"
        app.write_catalogue(api.library, columns, [row])
        return answer()

    monkeypatch.setattr(grader, "grade_for_model", changed)
    if batch:
        api.ai_grade_batch({"card_ids": [cid]})
    else:
        with pytest.raises(app.ApiError, match="changed"):
            api.ai_grade_card(cid)
    row, = app.read_catalogue(api.library)[1]
    assert row["centering_worst"] == "54" and not row["ai_grade"]


@pytest.mark.parametrize("signal", ["edge_review", "corner_tip_review", "centering_conflict"])
def test_disputed_observation_pauses_numeric_projections_and_keeps_raw_evidence(signal):
    row = sample(condition_grade="8", corner_wear="0.22", **{signal: "front"})
    assert signal in app_cards.MEASURE_COLUMNS
    assert scan_backing.assessment_key(row, row) != scan_backing.assessment_key(row, row | {signal: ""})
    view = app_cards.card_view(row)
    withheld(view)
    assert view["corner_wear"] == "0.22" and view["corners_seen"] == "4" and view["centering_worst"] == "52"
    assert not any(view[k] for k in ("condition_grade", "scan_grade", "centring_grade"))
    assert not prices.scan_grade(row) and not grader.batch_eligible(row)
    assert not prices.scan_grade({signal: "front", "condition_grade": "10", "centering_worst": "52"})
    review = view["grade_review"]
    assert review["advice"] == review["limiter"] == scan_backing.review_advice(row)
    assert "under review" in review["explanation"]["factors"][0]["detail"]


@pytest.mark.parametrize(("field", "description"), [
    ("centering_inferred", "inferred"), ("centering_cropped", "clipped"),
])
def test_disputed_border_explains_its_origin_without_reinstating_a_grade(field, description):
    row = sample(centering_conflict="front", **{field: "left"})
    view = app_cards.card_view(row)
    withheld(view)
    factor = view["grade_review"]["explanation"]["factors"][0]
    assert not factor["binding"] and factor["limit"] is None
    assert "left" in factor["detail"] and description in factor["detail"]


@pytest.mark.parametrize("fault", ["edge_review", "corner_tip_review", "centering_conflict", "lost_corner"])
def test_a_protected_recheck_preserves_the_original_and_pauses_grading_until_reconfirmed(api, monkeypatch, fault):
    from card_grading import measurement_review

    cid = "A-0001"
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: answer())
    api.ai_grade_card(cid)
    monkeypatch.setattr(grader, "grade_for_model", rejected)
    before, = app.read_catalogue(api.library)[1]
    assert api.state()["submission"]["net"] == "171.00"
    change = {"corners_seen": "3", "condition_grade": "9", "scan_grade": "9"} if fault == "lost_corner" else {
        fault: "front", "scan_grade": ""}
    monkeypatch.setattr(measurement_review, "measure_centering", lambda root, targets, rows: targets[0].update(change))
    result = api.measure_card(cid)
    assert result["measurement_run"]["protected"] == 1
    assert app.read_catalogue(api.library)[1] == [before]
    assert result["corners_seen"] == "4" and result["centering_worst"] == "52"
    withheld(result)
    verify_api_hold(api)
    assert not evidence_checks.problem(api.library, [before], cid)
    assert evidence_checks.problem(api.library, [before], cid, grading=True) == scan_backing.RECHECK
    change.clear()
    restored = api.measure_card(cid)
    assert restored["grade_review"]["ai_paused"] is False
    assert restored["ai_grade"] == "10" and restored["grading_gain"] == "171.00"
    assert api.state()["submission"]["net"] == "171.00"


@pytest.mark.parametrize("changed", ["pixels", "corners_seen", "centering_worst", "receipt"])
def test_a_held_prior_reading_is_history_only_while_its_receipt_is_intact(api, monkeypatch, changed):
    from card_grading import measurement_review

    cid = "A-0001"
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: answer())
    api.ai_grade_card(cid)
    monkeypatch.setattr(grader, "grade_for_model", rejected)
    monkeypatch.setattr(measurement_review, "measure_centering",
                        lambda root, targets, rows: targets[0].update(corners_seen="3", condition_grade="9"))
    before = api.measure_card(cid)
    columns, (row,) = app.read_catalogue(api.library)
    for view in (before, api.state()["cards"][0], api._card_result(row, [row])):
        assert view["measurement_history_only"] and view["measurement_hold"]
        assert (view["corners_seen"], view["back_corners_seen"], view["centering_worst"]) == ("4", "4", "52")
        assert not view["scan_grade"] and not view["condition_grade"]
        withheld(view)
    path = api.library / row["front_file"]
    original = path.read_bytes()
    original_row = row.copy()
    if changed == "pixels":
        with Image.open(path) as face:
            altered = face.copy()
        altered.paste("navy", (200, 300, 470, 571))
        altered.save(path, dpi=(600, 600))
    else:
        if changed == "receipt":
            row[scan_backing.MEASURE_MEDIA] = "c" * 64
        else:
            row[changed] = "3" if changed == "corners_seen" else "50"
        app.write_catalogue(api.library, columns, [row])
    for view in (api.state()["cards"][0], api._card_result(row, [row])):
        assert not any(view.get(key) for key in ("measurement_history_only", "corners_seen", "back_corners_seen",
                                                  "centering_worst", "scan_grade", "condition_grade"))
        withheld(view)
    if changed == "pixels":
        path.write_bytes(original)
    else:
        app.write_catalogue(api.library, columns, [original_row])
    restored = api.state()["cards"][0]
    assert restored["measurement_history_only"] and restored["corners_seen"] == "4"
    withheld(restored)


@pytest.mark.parametrize("batch", [False, True])
def test_dispute_during_grader_health_check_prevents_dispatch(api, monkeypatch, batch):
    cid = "A-0001"

    def changed(*args, **kwargs):
        columns, (row,) = app.read_catalogue(api.library)
        row["edge_review"] = "front"
        app.write_catalogue(api.library, columns, [row])
        return dict(reachable=True, model="fixture", url=api.settings()["grader_url"])

    monkeypatch.setattr(api, "grader_state", changed)
    if batch:
        api.ai_grade_batch({"card_ids": [cid]})
    else:
        with pytest.raises(app.ApiError, match="flagged edges"):
            api.ai_grade_card(cid)
    row, = app.read_catalogue(api.library)[1]
    assert row["edge_review"] and not row["ai_grade"]


def test_a_legacy_pair_needs_provenance_and_a_recheck_cannot_adopt_an_old_prediction(api, monkeypatch):
    cid = "A-0001"
    columns, (row,) = app.read_catalogue(api.library)
    row.update(ai_grade="10", ai_expected="10.00", ai_probs=grader.format_probs({10: 1}), ai_model="prior-model")
    row[scan_backing.MEASURE_MEDIA] = ""
    app.write_catalogue(api.library, columns, [row])
    verify_api_hold(api)
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == "10"
    reviewed = api.measure_card(cid)
    if reviewed["measurement_run"]["pending"]:
        from card_grading import measurement_review
        measurement_review.decide(api, dict(action="apply", run_id=reviewed["measurement_run"]["id"], card_ids=[cid]))
    row, = app.read_catalogue(api.library)[1]
    assert row[scan_backing.MEASURE_MEDIA] and row["ai_model"] == "prior-model"
    view = api.state()["cards"][0]
    assert not view["grade_review"]["ai_paused"]
    assert not view["ai_grade"] and not view["grading_gain"] and view["grade_review"]["prediction"] is None
    path = api.library / row["front_file"]
    before = path.read_bytes()
    Image.new("RGB", (1556, 2156), "black").save(path, dpi=(600, 600))
    verify_api_hold(api)
    path.write_bytes(before)
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: answer())
    fresh = api.ai_grade_card(cid)
    assert fresh["ai_grade"] == "10" and fresh["ai_model"] == "fixture"


def test_no_assessment_or_model_output_without_image_columns():
    row = sample()
    for key in ("corners_seen", "back_corners_seen", "front_file", "back_file", "capture_source"):
        del row[key]
    withheld(app_cards.card_view(row))
    assert app_cards.submission([row], 25)["net"] == "-25.00"


def test_qualified_model_disagreement_is_preserved_without_projecting_a_payout():
    row = sample(condition_grade="8")
    before = row.copy()
    view = app_cards.card_view(row)
    assert row == before
    assert view["ai_grade"] == "10" and view["scan_grade"] == "8"
    review = view["grade_review"]
    assert review["conflict"] and not review["ai_paused"] and review["prediction"] == 10
    assert not view["ai_ev"] and not view["grading_gain"] and not view["worth_grading"]
    assert view["review_summary"]["recommendation"] == "Check the grade"
    assert app_cards.submission([row], 25)["net"] == "-25.00"


def test_merged_backing_cannot_repair_the_pair_presented_to_the_model():
    data = dict(paired=True, dpi=600, cut=False, raw=dict.fromkeys(scan_backing.EDGES, 15),
                saved=dict.fromkeys(scan_backing.EDGES, 4), overhang={"leading": 0, "trailing": 0})
    front, back = json.dumps(data), json.dumps(data | {"saved": data["saved"] | {"trailing": 1}})
    row = sample(front_backing=front, back_backing=back, backing_sites="|".join(sorted(scan_backing.SITES)))
    assert not scan_backing.pair_supported(row)
    assert not grader.batch_eligible(row)
    withheld(app_cards.card_view(row))
    assert grader.batch_eligible(row | {"back_backing": front})


def test_a_corner_only_supplied_by_a_second_scan_cannot_certify_the_original_pair():
    def face(color):
        image = Image.new("RGB", (778, 1078), (198, 207, 215))
        image.paste((245, 245, 238), (14, 14, 764, 1064))
        image.paste(color, (54, 54, 724, 1024))
        return image

    front, back = face("crimson"), face("navy")
    combined = app_cards.measure_images([(front, back.crop((0, 14, *back.size)), False, 600),
                                         (front, back, False, 600)], 600)
    assert combined["corners_seen"] == combined["back_corners_seen"] == "4"
    assert set(combined[scan_backing.MERGED_TIPS].split("|")) == {"back top-left", "back top-right"}
    row = sample(**combined)
    assert not grader.batch_eligible(row)
    withheld(app_cards.card_view(row))


@pytest.mark.parametrize("signal", ["edge_review", "corner_tip_review", "centering_conflict"])
def test_a_linked_warning_also_pauses_the_original(api, signal):
    columns, (row,) = app.read_catalogue(api.library)
    other = row | dict(card_id="A-0002", duplicate="rescan", same_as=row["card_id"], triage="")
    assert evidence_checks.problem(api.library, [row, other], row["card_id"]) == "pair"
    assert evidence_checks.problem(api.library, [row, other], other["card_id"]) == "pair"
    other = independent_faces(api.library, other)
    # Both rows carry the approved measurement for this exact pair of passes.
    keys = sorted(linked_key(api.library, r) for r in (row, other))
    row[scan_backing.MEASURE_MEDIA] = other[scan_backing.MEASURE_MEDIA] = "|".join(keys)
    other[signal] = "front"
    app.write_catalogue(api.library, columns, [row, other])
    assert not evidence_checks.problem(api.library, [row, other], row["card_id"])
    verify_api_hold(api)
    other[signal] = ""
    app.write_catalogue(api.library, columns, [row, other])
    assert api.waiting([row, other])["grade"]


CID = "A-0001"


def estimate(api, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(grader, "grade_for_model", lambda *_: answer())
        view = api.ai_grade_card(CID)
        assert view["grading_gain"] == "171.00"
        return app.read_catalogue(api.library)[1][0]


def recheck(api, monkeypatch, **update):
    def measure(root, rows, whole):
        rows[0].update(update)
        rows[0][scan_backing.MEASURE_MEDIA] = grader.measurement_key(root, rows[0])

    with monkeypatch.context() as patch:
        patch.setattr(measurement_review, "measure_centering", measure)
        return api.measure_card(CID)


@pytest.mark.parametrize("fault", ["missing", "protected_recheck", "replaced", "linked_photo", "shared_image"])
def test_cli_uses_the_same_grade_gate_as_state(api, monkeypatch, capsys, fault):
    before = estimate(api, monkeypatch)
    api.update_card(CID, {"price_ungraded": "4", "price_psa9": "100", "price_psa10": "200"})
    if fault == "missing":
        (api.library / before["back_file"]).unlink()
    elif fault == "replaced":
        (api.library / before["front_file"]).write_bytes((api.library / before["back_file"]).read_bytes())
    elif fault == "linked_photo":
        cols, (row,) = app.read_catalogue(api.library)
        photo = row | dict(card_id="A-0002", capture_source="photo", duplicate="rescan", same_as=CID, triage="")
        assert evidence_checks.problem(api.library, [row, photo], CID) == "pair"
        photo = independent_faces(api.library, photo)
        keys = sorted(linked_key(api.library, r) for r in (row, photo))
        row[scan_backing.MEASURE_MEDIA] = photo[scan_backing.MEASURE_MEDIA] = "|".join(keys)
        assert not evidence_checks.problem(api.library, [row, photo], CID)
        app.write_catalogue(api.library, cols, [row, photo])
    elif fault == "shared_image":
        cols, (row,) = app.read_catalogue(api.library)
        other = row | dict(card_id="A-0002", triage="")
        app.write_catalogue(api.library, cols, [row, other])
    else:
        assert recheck(api, monkeypatch, edge_review="front", scan_grade="")["measurement_run"]["protected"] == 1
    assert api.state()["submission"]["net"] == "-25.00"
    assert not api.state()["cards"][0]["worth_grading"]
    capsys.readouterr()
    prices.main(["--library", str(api.library)])
    out = capsys.readouterr().out
    assert CID not in out, out


def test_a_newer_protected_recheck_invalidates_an_older_apply(api, monkeypatch):
    before = estimate(api, monkeypatch)
    assert api.update_card(CID, {"own_grade": "9"})["own_grade"] == "9"
    with monkeypatch.context() as patch:
        patch.setattr(measurement_review, "measure_centering", lambda root, rows, whole: rows[0].update(
            centering_worst="51"))
        _, old = measurement_review.measure(api, app.read_catalogue(api.library)[1], {CID}, "older preview")
    assert old["pending"] == 1
    refusal = recheck(api, monkeypatch, edge_review="front", scan_grade="")
    assert refusal["measurement_run"]["protected"] == 1
    assert refusal["grade_review"]["ai_paused"]
    assert not refusal["ai_grade"] and not refusal["grading_gain"]
    assert refusal["own_grade"] == "9"
    with pytest.raises(app.ApiError):
        measurement_review.decide(api, {"run_id": old["id"], "action": "apply", "card_ids": [CID]})
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == before["ai_grade"]
    assert not api.state()["cards"][0]["grading_gain"]


def test_cap_cannot_fund_a_grade_the_measurements_rule_out():
    row = sample(ai_grade="9", ai_expected="9.20", ai_probs=grader.format_probs({9: .8, 10: .2}),
                 condition_grade="9", scan_grade="9", price_psa9="10", price_psa10="2000", triage="")
    view = app_cards.card_view(row)
    checks = dict(stale=False, checks=dict.fromkeys(grading_plan.CHECKS, "ok"))
    entry = grading_plan.decision(view, None, checks, None, 2500, 5000, True)
    assert view["grade_review"]["ceiling"] == view["grade_review"]["prediction"] == 9
    assert view["ai_ev"]["above_limit"] and view["ai_ev"]["expected_net"] == 379
    assert entry["gain"] is None and view["review_summary"]["recommendation"] == "Check the grade"
    assert view["price_psa10"] == "2000"
    assert entry["group"] != "ready", (view["review_summary"], view["long_gain"], view["ai_ev"], entry)
    assert not view["long_shot"] and not view["long_gain"]


def test_accepted_change_reopens_the_next_batch_for_fresh_grading(api, monkeypatch):
    before = estimate(api, monkeypatch)
    # The same PSA limit but a change in measured centering, accepted by a one-card measure.
    result = recheck(api, monkeypatch, centering_worst="54")
    assert result["measurement_run"]["saved"] == 1
    assert not result["ai_grade"] and not result["grade_review"]["ai_paused"]
    assert result["price_psa10"] == before["price_psa10"] and not result["grading_gain"]
    row, = app.read_catalogue(api.library)[1]
    assert row["ai_grade"] == "10" and not grader.current_estimate(row)
    assert not evidence_checks.problem(api.library, [row], CID, grading=True)
    called = []
    monkeypatch.setattr(grader, "grade_for_model", lambda *_: called.append(CID) or answer())
    message = api.ai_grade_batch({"batch": "A"})
    assert called == [CID], (message, api.waiting([row])["grade"])
    assert api.state()["cards"][0]["ai_grade"] == "10"


def test_recheck_persists_across_manual_changes_and_reopen(api, monkeypatch):
    before = estimate(api, monkeypatch)
    refusal = recheck(api, monkeypatch, edge_review="front", scan_grade="")
    assert refusal["measurement_run"]["protected"] == 1
    after = api.update_card(CID, {"own_grade": "9", "price_psa9": "80", "note": "owner inspection"})
    assert after["own_grade"] == "9" and not after["ai_grade"] and not after["grading_gain"]
    with pytest.raises(app.ApiError):
        api.ai_grade_card(CID)
    again = app.CardApp(api.library)
    again.grader_state = api.grader_state
    again.reader_state = api.reader_state
    try:
        view = again.state()["cards"][0]
        assert not view["ai_grade"] and not view["grading_gain"] and not view["worth_grading"]
        assert view["own_grade"] == "9" and view["review_summary"]["source"] == "owner"
        assert view["price_psa9"] == "80.00"
        row, = app.read_catalogue(api.library)[1]
        assert row["ai_grade"] == before["ai_grade"] and row["condition_grade"] == before["condition_grade"]
        assert not specimens.detail(api, CID)["ai_grade"]
    finally:
        again.close()


def test_same_limit_preview_cannot_lift_a_later_refusal(api, monkeypatch):
    before = estimate(api, monkeypatch)
    assert recheck(api, monkeypatch, edge_review="front", scan_grade="")["measurement_run"]["protected"] == 1
    # Clean recheck preview. The operator has not accepted it yet.
    with monkeypatch.context() as patch:
        patch.setattr(measurement_review, "measure_centering", lambda root, rows, whole: None)
        _, pending = measurement_review.measure(api, [before], {CID}, "confirmation")
    assert pending["pending"] == 1
    again = recheck(api, monkeypatch, corner_tip_review="back", scan_grade="")
    assert again["measurement_run"]["protected"] == 1
    assert api.state()["submission"]["net"] == "-25.00"
    try:
        measurement_review.decide(api, {"run_id": pending["id"], "action": "apply", "card_ids": [CID]})
    except app.ApiError:
        pass
    assert api.state()["submission"]["net"] == "-25.00"


def test_undo_does_not_remove_a_later_refusal(api, monkeypatch):
    before = estimate(api, monkeypatch)
    older = recheck(api, monkeypatch, centering_worst="54")["measurement_run"]
    assert older["saved"] == 1
    again = recheck(api, monkeypatch, corner_tip_review="back", scan_grade="")
    assert again["measurement_run"]["protected"] == 1
    assert api.state()["submission"]["net"] == "-25.00"
    try:
        measurement_review.decide(api, {"run_id": older["id"], "action": "undo", "card_ids": [CID]})
    except app.ApiError:
        pass
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == before["ai_grade"]
    assert api.state()["submission"]["net"] == "-25.00"


def test_cli_does_not_resubmit_an_in_transit_copy(api, monkeypatch, capsys):
    estimate(api, monkeypatch)
    api.update_card(CID, {"price_ungraded": "4", "price_psa10": "200"})
    detail = specimens.detail(api, CID)
    specimens.record(api, {"action": "submit", "card_id": CID, "submitted": detail["today"],
                           "version": detail["version"]})
    assert not api.state()["cards"][0]["worth_grading"]
    capsys.readouterr()
    prices.main(["--library", str(api.library)])
    assert CID not in capsys.readouterr().out


@pytest.mark.parametrize("change", [
    *[dict(capture_checks=json.dumps([dict(code=issue, side="back")]))
      for issue in ("glare", "blur", "corner", "edge", "missing")],
    dict(status=capture.STATUS_REVIEW), dict(miscut="marked"),
])
def test_a_warning_on_a_linked_pass_cannot_certify_a_saved_estimate(api, change):
    columns, (first,) = app.read_catalogue(api.library)
    peer = first | dict(card_id="A-0002", duplicate="rescan", same_as=CID, triage="")
    assert evidence_checks.problem(api.library, [first, peer], CID) == "pair"
    peer = independent_faces(api.library, peer)
    keys = sorted(linked_key(api.library, row) for row in (first, peer))
    first[scan_backing.MEASURE_MEDIA] = peer[scan_backing.MEASURE_MEDIA] = "|".join(keys)
    grader.apply_grade_to_row(first, answer(), media=grader.pair_digest(api.library, first))
    app.write_catalogue(api.library, columns, [first, peer | change])
    verify_api_hold(api)
    assert not evidence_checks.problem(api.library, [first, peer | change], CID)
    assert app.read_catalogue(api.library)[1][0]["ai_grade"] == "10"
    peer["capture_checks"] = '[{"code":"duplicate","side":""}]'
    app.write_catalogue(api.library, columns, [first, peer])
    assert api.state()["submission"]["net"] == "171.00"


def _upload_face(side, repeat, *, matte=False):
    size = 778, 1078
    if matte:
        face = Image.new("RGB", size, (198, 207, 215))
    else:
        # The supported control needs independent detail in the scanner surround.
        face = textured_backing(size, side + str(repeat))
    face.paste((245, 245, 238), (14, 14, 764, 1064))
    front = side == "front"
    face.paste("crimson" if front else "navy", (54, 54, 724, 1024))
    if front:
        for y in range(90, 760, 26):
            face.paste("gold", (489, y, 631, y + 7))
    else:
        for y in range(72, 868, 22):
            face.paste("gold", (104, y, 458, y + 5))
        face.paste("white" if repeat else (230, 230, 230), (513, 499, 654, 630))
    face.paste("lime" if front else "darkred", (195, 292, 452, 660))
    face.paste("black" if front else "orange", (272, 400, 390, 600))
    if repeat:
        face.putpixel((340, 849), (125, 21, 42))  # Distinct source bytes on both passes.
    data = io.BytesIO()
    face.save(data, format="PNG", dpi=(300, 300))
    return base64.b64encode(data.getvalue()).decode()


def test_imported_flat_matte_cannot_support_a_grading_gain(api):
    app.write_catalogue(api.library, [], [])
    api.start = lambda name, work, **kw: work(app.Job(name, False, kind=kw.get("kind", "tool")))
    card = {side: _upload_face(side, False, matte=True) for side in ("front", "back")}
    api.upload_cards(dict(batch="A", cards=[card], scan_pairing="named", check_before_add=True), scan_folder=True)
    row, = app.read_catalogue(api.library)[1]
    cid = row["card_id"]
    api.update_card(cid, dict(year="1991", brand="TOPPS", card_number="1", player="TEST PLAYER",
                              price_ungraded="4", price_psa9="100", triage="submit"))
    view = api.measure_card(cid)
    assert not view["scan_grade"] and view["grade_review"]["ai_paused"] and not view["grading_gain"]


def test_folder_glare_survives_link_and_edit_until_the_copy_is_separated(api):
    app.write_catalogue(api.library, [], [])
    api.start = lambda name, work, **kw: work(app.Job(name, False, kind=kw.get("kind", "tool")))
    for repeat in (False, True):
        card = {side: _upload_face(side, repeat) for side in ("front", "back")}
        api.upload_cards(dict(batch="A", cards=[card], scan_pairing="named", second_look=repeat,
                              check_before_add=True), scan_folder=True)
        row = app.read_catalogue(api.library)[1][-1]
        cid = row["card_id"]
        api.update_card(cid, dict(year="1991", brand="TOPPS", card_number="1", player="TEST PLAYER",
                                  price_ungraded="4", price_psa9="100", triage="" if repeat else "submit"))
        if not repeat:
            assert not api.measure_card(cid)["grading_gain"]
            api.update_card(cid, {"own_grade": "9"})
            assert not row.get("capture_checks") and api.measure_card(cid)["grading_gain"] == "71.00"
    first, peer = app.read_catalogue(api.library)[1]
    assert json.loads(peer["capture_checks"]) == [{"code": "glare", "side": "back"}]
    result = rescan_center.resolve(api, dict(decision="link", card_id=cid, target_id=first["card_id"],
                                             stamp=peer["scanned_at"], target_stamp=first["scanned_at"],
                                             code=peer["card_code"]))
    change, = measurement_review.history(api.library, result["run_id"])["changes"]
    assert change["level"] == "low" and "glare" in change["reason"]
    verify_api_hold(api)
    api.update_card(first["card_id"], {"note": "owner review"})
    again = app.CardApp(api.library)
    again.start, again.grader_state, again.reader_state = api.start, api.grader_state, api.reader_state
    try:
        verify_api_hold(again)
        again.update_card(cid, {"duplicate": "copy"})
        assert again.state()["submission"]["net"] == "71.00"
    finally:
        again.close()


@pytest.mark.parametrize("decision", ["apply", "dismiss", "undo", "original_cut"])
def test_editing_a_linked_feed_note_cannot_hide_corner_wear(api, decision, capsys):
    from card_grading import confidence, scans

    library = api.library
    _, (first,) = app.read_catalogue(library)
    first.update(price_product=prices.BY_HAND)
    other = first | dict(card_id="A-0002", position="2", second_look="review", triage="")
    for row in (first, other):
        for side, color in (("front", "crimson"), ("back", "navy")):
            face = Image.new("RGB", (1556, 2156), (198, 207, 215))
            face.paste((245, 245, 238), (28, 28, 1528, 2128))
            face.paste(color, (108, 108, 1448, 2048))
            face.paste("lime", (390, 583, 904, 1320))
            face.paste("black", (544, 800, 779, 1200))
            if decision == "original_cut":
                row["note"] = capture.NOTE_CUT_OFF
                if row is other:
                    face = face.rotate(180)
                face = face.crop((0, 28, *face.size))
            elif row is first:
                row["note"] = capture.NOTE_CUT_OFF
                face = face.crop((0, 28, *face.size))
            elif row is other and side == "front":
                for x, step in ((28, 28), (1527, -28)):
                    ImageDraw.Draw(face).polygon([(x, 28), (x + step, 28), (x, 56)], (198, 207, 215))
            scans.mark_edge(face, "top")
            path = f"images/{row['card_id']}-{side}.jpg"
            face.save(library / path, quality=98, dpi=(600, 600), comment=face.info["comment"])
            row[side + "_file"] = path
        app_cards.measure_centering(library, [row])
    app.write_catalogue(library, list(first), [first, other])
    link = rescan_center.resolve(api, dict(card_id=other["card_id"], target_id=first["card_id"],
                                           decision="link", stamp=other["scanned_at"],
                                           target_stamp=first["scanned_at"], code=other["card_code"]))
    change = dict(run_id=link["run_id"], card_ids=[first["card_id"]])
    run = measurement_review.history(library, link["run_id"])
    if decision == "original_cut":
        assert first["corners_seen"] == other["corners_seen"] == "2"
        assert run["changes"][0]["front"] == run["changes"][0]["back"] == "4"
        assert not confidence.linked_capture_issue(other)
        return
    assert run["pending"] == 1 and run["changes"][0]["new"] < 9
    if decision != "dismiss":
        measurement_review.decide(api, change | dict(action="apply"))
    if decision != "apply":
        measurement_review.decide(api, change | dict(action=decision))
    api.update_card(other["card_id"], {"note": capture.NOTE_CUT_OFF})
    verify_api_hold(api)
    run = api.measure_card(first["card_id"])["measurement_run"]
    assert not run["saved"]
    verify_api_hold(api)
    assert "corner worn back" in app.read_catalogue(library)[1][1]["condition_note"]
    prices.main(["--library", str(library)])
    assert first["card_id"] not in capsys.readouterr().out
    api.update_card(other["card_id"], {"note": "checked"})
    rows = app.read_catalogue(library)[1]
    assert not confidence.linked_capture_issue(rows[1])
    assert bool(evidence_checks.holds(library, rows, grading=True)) == (decision != "apply")


@pytest.mark.parametrize(("edge", "confirmed"), [("", "0"), ("top", "2"), ("bottom", "2")])
def test_a_removed_intake_warning_cannot_supply_the_lost_tips(api, edge, confirmed):
    from card_grading import scans

    library = api.library
    columns, (card,) = app.read_catalogue(library)
    # The unmarked fixture is symmetric. Each candidate feed edge leaves two
    # tips, but no particular tip is visible under both hypotheses. A recorded
    # edge resolves that ambiguity and must preserve the two trailing tips.
    if edge:
        for side in ("front", "back"):
            key = side + "_file"
            with Image.open(library / card[key]) as image:
                scans.mark_edge(image, edge)
                card[key] = f"images/{side}.jpg"
                image.save(library / card[key], quality=98, dpi=(600, 600), comment=image.info["comment"])
        card[scan_backing.MEASURE_MEDIA] = grader.measurement_key(library, card)
    card["note"] = capture.NOTE_CUT_OFF
    app_cards.measure_centering(library, [card])
    assert card["corners_seen"] == card["back_corners_seen"] == confirmed
    app.write_catalogue(library, columns, [card])
    for note in ("", "check original"):
        api.update_card(card["card_id"], {"note": note})
        _, (current,) = app.read_catalogue(library)
        assert capture.is_cut_off(current) and current["feed_cut_before_edit"] == "cut"
        assert not grader.batch_eligible(current)
        measured = app_cards.measured_row(library, current)
        assert measured["corners_seen"] == measured["back_corners_seen"] == confirmed
        assert current["corners_seen"] == current["back_corners_seen"] == confirmed
    api.update_card(card["card_id"], {"note": capture.NOTE_CUT_OFF})
    _, (restored,) = app.read_catalogue(library)
    assert not restored["feed_cut_before_edit"] and capture.is_cut_off(restored)
    assert restored["corners_seen"] == restored["back_corners_seen"] == confirmed
    assert not grader.batch_eligible(restored)


@pytest.mark.parametrize("change", ["turn", "swap", "assess"])
def test_a_disputed_pair_survives_orientation_changes(api, monkeypatch, change):
    from card_grading import activity, app_pipeline, identity_review, sets

    root = api.library
    columns, (row,) = app.read_catalogue(root)
    row.update(card_code="", identify_note="uncertain")
    fields = {key: row[key] for key in app_cards.CODE_FIELDS}
    if change == "assess":
        row.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
        monkeypatch.setattr(app_pipeline, "fix_sides", rejected)
    app.write_catalogue(root, columns, [row])
    sets.add_set(root, row["year"], row["brand"], ["Test Player #1|4|100|200", "Wrong Player #2|30"], "test")
    assert prices.price_library(root) == (1, 1)
    proof = dict(front="TEST PLAYER", back="WRONG PLAYER", number="1", warning="", sure=False, twin=False)
    staged = identity_review.decide(api, dict(card_id=CID, action="stage", reading=fields | {"evidence": proof},
                                              version=identity_review.detail(api, CID)["version"]))
    assert not staged["confirmed"] and not staged["price"]
    if change == "turn":
        edit = api.rotate_card(CID, "front", 90)
    elif change == "swap":
        edit = api.swap_card(CID)
    else:
        api.assess({"redo": True})
    for _ in range(2 if change != "assess" else 1):
        assert prices.price_library(root, redo=True) == (0, 0)
        stored = app.read_catalogue(root)[1]
        assert not stored[0]["price_product"] and not stored[0]["price_ungraded"]
        assert evidence_checks.problem(root, stored, CID, grading=True) == "pair"
        assert identity_review.detail(api, CID)["check_pair"]
        with pytest.raises(app.ApiError):
            api.ai_grade_card(CID)
        if change != "assess" and _ == 0:
            activity.undo(api, {"id": edit["activity_id"]})
    shown = identity_review.detail(api, CID)
    assert "Back name · Wrong Player" in shown["facts"]
    choice = dict(card_id=CID, action="confirm", version=shown["version"], fields=fields)
    with pytest.raises(app.ApiError, match="physical card"):
        identity_review.decide(api, choice)
    assert identity_review.decide(api, choice | {"checked_pair": True})["price"] == "4.00"


@pytest.mark.parametrize("signal", ["raw", "draft", "pair", "glare", "clear"])
def test_protected_peer_only_blocks_grading_for_a_pair_dispute(api, monkeypatch, signal):
    from card_grading import identity_review

    columns, (row,) = app.read_catalogue(api.library)
    row["card_code"] = ""
    peer = (row | dict.fromkeys(app_cards.MEASURE_COLUMNS, "")
            | dict(card_id="A-0002", protection=protection.MANUAL, capture_source="photo", triage=""))
    assert evidence_checks.problem(api.library, [row, peer], CID) == "pair"
    peer = independent_faces(api.library, peer)
    if signal == "raw":
        peer.update(read_source="device", read_front="TEST PLAYER", read_back="WRONG PLAYER")
    elif signal in {"pair", "glare"}:
        peer["capture_checks"] = json.dumps([{"code": signal, "side": "back"}])
    elif signal == "draft":
        app.write_catalogue(api.library, columns, [row, peer])
        proof = dict(front="TEST PLAYER", back="WRONG PLAYER", number="1")
        identity_review.decide(api, dict(action="stage", card_id="A-0002", reading={"evidence": proof},
                                         version=identity_review.detail(api, "A-0002")["version"]))
    # A pre-existing link may predate the pair check.
    peer.update(duplicate="rescan", same_as=CID)
    app.write_catalogue(api.library, columns, [row, peer])
    if signal in {"clear", "glare"}:
        monkeypatch.setattr(grader, "grade_for_model", lambda *args: answer())
        assert api.ai_grade_card(CID)["ai_grade"] == "10"
    else:
        assert evidence_checks.problem(api.library, [row, peer], CID, grading=True) == "pair"
        with pytest.raises(app.ApiError):
            api.ai_grade_card(CID)
