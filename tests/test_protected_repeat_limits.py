"""A withdrawn image must not improve a limit or erase a genuine finding."""

import json
from contextlib import closing

import pytest
from PIL import ImageDraw

from card_grading import (
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    grader,
    measurement_review,
    protection,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


def _pair(library, top=136, crop=14):
    app.save_settings(library, {"auto": False, "notify": False})
    (library / "images/box").mkdir(parents=True)
    rows = []
    for i, cid in enumerate((OWNER, PEER), 1):
        r = dict(card_id=cid, batch="Box1", status="ok", read_by="hand", dpi="600",
                 card_code=CODE, scanned_at=f"2026-01-0{i}", note=capture.NOTE_CUT_OFF if i == 1 else "", **FIELDS)
        for side in ("front", "back"):
            img = paper(top, 200 - top) if side == "front" else paper(100, 100, reverse=True)
            img.paste((50, 165, 85), (700, 956, 1160, 1376))
            img.paste((240, 232, 210), (310, 1550, 860, 1690))
            if i == 2 and side == "front":
                ImageDraw.Draw(img).polygon([(28, 28), (28, 36), (36, 28)], fill=(198, 207, 215))
            if i == 1:
                img = img.crop((0, crop, img.width, img.height))
                scans.mark_edge(img, "top")
            name = f"images/box/{i}_{side}.jpg"
            img.save(library / name, quality=95, dpi=(600, 600), comment=img.info.get("comment", b""))
            r[side + "_file"] = name
        rows.append(r)
    rows[1].update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app_cards.measure_centering(library, rows, rows)
    rows[1]["protection"] = protection.MANUAL
    return rows


def _stamp(library, rows):
    seal = "|".join(sorted(grader.measurement_seal(grader.measurement_source(library, row), row, row, linked=True)
                           for row in rows))
    for row in rows:
        row[scan_backing.MEASURE_MEDIA] = seal
    assert evidence_checks.joint_measurement(library, rows)


def _decide(service, run):
    return measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))


@pytest.mark.parametrize("top", [100, 120, 136])
def test_only_subthreshold_signals_on_a_withdrawn_repeat_are_kept_in_review(tmp_path, top):
    rows = _pair(tmp_path, top)
    assert rows[0]["corner_wear"] == "0.07" and rows[0]["border_marks"] == "0.01"
    assert rows[0]["condition_grade"] == "10" and rows[0]["condition_note"] == "seen in 2 scans"
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert run["pending"] == 1 and not run["saved"], change["reason"]
        assert change["after"]["centering_top_bottom"] == before[0]["centering_top_bottom"]
        assert change["unverified_prior"] and "0.07 mm" in change["reason"] and "1%" in change["reason"]
        assert app.read_catalogue(tmp_path)[1] == before
    with closing(_open_app(tmp_path)) as service:
        shown, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert not shown.get("remeasure")
        _decide(service, run)
    with closing(_open_app(tmp_path)) as service:
        owner, peer = app.read_catalogue(tmp_path)[1]
        assert owner["condition_grade"] == "9" and int(owner["scan_grade"]) <= (8 if top == 136 else 9)
        assert owner["corners_seen"] == owner["back_corners_seen"] == "2"
        assert owner["corner_wear"] == "0.05" and owner["border_marks"] == "0.00"
        assert grader.measurement_binding(tmp_path, owner) == (owner[scan_backing.MEASURE_MEDIA], False)
        assert peer == ({"measurement_revision": ""} | before[1])
        saved, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert saved["before"][OWNER]["corner_wear"] == "0.07"
        assert saved["before"][OWNER]["border_marks"] == "0.01"
        view = next(c for c in service.state()["cards"] if c["card_id"] == OWNER)
        assert view["grade_review"]["ai_paused"] and not view.get("submission_eligible")


@pytest.mark.parametrize("problem", [
    "wear", "marks", "site", "ceiling", "changed", "no_receipt", "uplift", "disputed", "missing_margin",
    "inferred", "cropped", "sensitive", "blur", "check_first", "check_peer", "ambiguous", "unknown_edges",
    "peer_scale", "peer_photo", "untied",
])
def test_a_protected_repeat_does_not_authorize_losing_other_evidence(tmp_path, problem):
    rows = _pair(tmp_path, crop=98 if problem == "uplift" else 14)
    change = {
        "wear": {"corner_wear": "0.08"},
        "marks": {"border_marks": "0.02"},
        "site": {"condition_note": "front top-left corner worn back 0.07 mm"},
        "ceiling": {"condition_grade": "8"},
        "uplift": {"corner_wear": "0.02", "border_marks": "0.00"},
        "disputed": {scan_backing.CONFLICT: "front centering"},
        "missing_margin": {scan_backing.COLUMN: "|".join(sorted(scan_backing.SITES)[:-1])},
        "inferred": {"centering_inferred": "top"},
        "cropped": {"centering_cropped": "top"},
        "sensitive": {"feed_edge_ceilings": "[8,9]"},
        "unknown_edges": {"feed_edge_ceilings": ""},
        "ambiguous": {scan_backing.PRINT_CONFLICT: "front"},
        "untied": {scan_backing.UNVERIFIED_TIPS: "back top-right"},
    }.get(problem)
    if change:
        for row in rows:
            row.update(change)
        _stamp(tmp_path, rows)
    if problem == "blur":
        rows[0]["capture_checks"] = json.dumps([{"code": "blur", "side": "front", "title": "Blurry front"}])
    if problem in ("check_first", "check_peer"):
        rows[int(problem == "check_peer")]["status"] = capture.STATUS_REVIEW
    if problem in ("peer_scale", "peer_photo"):
        if problem == "peer_scale":
            rows[1]["dpi"] = "300"
        else:
            rows[1]["capture_source"] = "photo"
        _stamp(tmp_path, rows)
    if problem == "no_receipt":
        rows[1][scan_backing.MEASURE_MEDIA] = ""
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        if problem == "changed":
            assert run["pending"] == 1
            path = tmp_path / rows[1]["front_file"]
            path.write_bytes(path.read_bytes() + b"change")
        else:
            assert run["protected"] == 1 and not run["saved"]
        with pytest.raises(app.ApiError) as error:
            _decide(service, run)
        assert error.value.status == 409
    assert app.read_catalogue(tmp_path)[1] == before
