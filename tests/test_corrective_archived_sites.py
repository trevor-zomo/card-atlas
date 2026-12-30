"""Review real file layouts without clearing a missing scanner margin."""

import json
from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    evidence_checks,
    measurement_review,
    protection,
    scan_backing,
    scanner_evidence,
)
from test_changed_measurement_sources import _alter
from test_protection_activity_restore import _open_app
from test_rim_holds import _archived_group
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

MEDIA = scan_backing.MEASURE_MEDIA
CASES = ("clipped", "protected", "joint")


def _fixture(library, case):
    app.save_settings(library, {"auto": False, "notify": False})
    rows = _archived_group(library, "", "front", False, repeat_exposure=0 if case == "joint" else -1)
    first, second = rows
    if case == "joint":
        for row in rows:
            with Image.open(library / row["front_file"]) as image:
                changed, comment = image.convert("RGB"), image.info.get("comment", b"")
            changed.paste((188, 196, 205), (0, 0, 120, 120))
            changed.save(library / row["front_file"], quality=96, dpi=(300, 300), comment=comment)
            scanner_evidence.record_crop(library, row, "front")
    else:
        first["note"] = capture.NOTE_CUT_OFF
        for side in ("front", "back"):
            first[side + "_backing"] = json.dumps(scan_backing.read(first, side) | {"cut": True})
            first[side + "_backing_sha256"] = scan_backing.page_checksum(first, side)
        assert capture.intake_cut(first) and app_cards.intact_sources(library, first)
    if case == "protected":
        app_cards.measure_centering(library, rows, rows)
        assert len(scan_backing.receipt_parts(first[MEDIA])) == 2
        second["protection"] = protection.MANUAL
    else:
        rows = rows if case == "joint" else [first]
        for row in rows:
            row.update(corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9",
                       centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
                       feed_edge_ceilings="[]", measurement_media_sha256="b" * 64,
                       backing_sites="|".join(sorted(scan_backing.SITES)), backing_assessment_sha256="")
        scan_backing.bind_assessment(rows, first)
        for row in rows:
            row[scan_backing.ASSESSMENT] = first[scan_backing.ASSESSMENT]
    app.write_catalogue(library, [], rows)
    return app.read_catalogue(library)[1]


@pytest.mark.parametrize("case", CASES)
def test_disputed_covered_count_can_be_lowered_without_credit_for_missing_backing(tmp_path, case):
    before = _fixture(tmp_path, case)
    cid = before[0]["card_id"]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(cid)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert change["unverified_prior"] and change["after"][MEDIA]
        assert not run["saved"] and run["pending"] == 1, change["reason"]
        assert change["old"] >= change["new"] > 0 and "still needs a rescan" in change["reason"]
        assert app.read_catalogue(tmp_path)[1] == before
    with closing(_open_app(tmp_path)) as service:
        item, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert not item.get("remeasure")
        measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[cid]))
    with closing(_open_app(tmp_path)) as service:
        current = app.read_catalogue(tmp_path)[1]
        owner = current[0]
        measured = ("3", "4") if case == "joint" else ("2", "2")
        assert (owner["corners_seen"], owner["back_corners_seen"]) == measured
        assert len(owner[scan_backing.COLUMN].split("|")) == (7 if case == "joint" else 4)
        assert evidence_checks.joint_measurement(tmp_path, current if case == "joint" else [owner])
        view = next(row for row in service.state()["cards"] if row["card_id"] == cid)
        assert view["grade_review"]["action"] == "rescan" and view["grade_review"]["ai_paused"]
        assert not view.get("submission_eligible") and not view["grading_gain"]
        if case == "protected":
            assert current[1] == ({"measurement_revision": ""} | before[1])
        original, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert original["before"][cid][MEDIA] == before[0][MEDIA]
        if case != "clipped":
            # Never restore a held participant or a bogus joint receipt.
            with pytest.raises(app.ApiError, match="contributing scans") as error:
                measurement_review.decide(service, dict(action="undo", run_id=run["id"], card_ids=[cid]))
            assert error.value.status == 409 and app.read_catalogue(tmp_path)[1] == current
            return
        measurement_review.decide(service, dict(action="undo", run_id=run["id"], card_ids=[cid]))
        restored = app.read_catalogue(tmp_path)[1]
        assert restored[0][MEDIA] == before[0][MEDIA]
        assert evidence_checks.problem(tmp_path, restored, cid, grading=True)


@pytest.mark.parametrize("case", CASES)
def test_correcting_partial_backing_cannot_clear_a_change_in_either_archive(tmp_path, case):
    before = _fixture(tmp_path, case)
    cid = before[0]["card_id"]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(cid)["measurement_run"]
        assert run["pending"] == 1
        _alter(tmp_path / before[-1 if case == "joint" else 0]["back_file"])
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[cid]))
        assert err.value.status == 409
    assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("problem", ["changed", "absent", "unsealed", "route", "pair"])
def test_omitted_repeat_must_still_be_accounted_for(tmp_path, problem):
    before = _fixture(tmp_path, "protected")
    cid = before[0]["card_id"]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(cid)["measurement_run"]
        assert run["pending"] == 1
        cols, rows = app.read_catalogue(tmp_path)
        other = rows[1]
        if problem == "changed":
            _alter(tmp_path / other["front_file"])
        elif problem == "absent":
            rows.pop()
        elif problem == "unsealed":
            other[MEDIA] = ""
        elif problem == "route":
            other["scan_pairing"] = "review"
        else:
            other["capture_checks"] = json.dumps([{"code": "pair"}])
            assert capture.pair_flagged(other)
        app.write_catalogue(tmp_path, cols, rows)
        original = app.read_catalogue(tmp_path)[1]
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[cid]))
        assert err.value.status == 409 and app.read_catalogue(tmp_path)[1] == original
