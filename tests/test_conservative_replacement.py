"""Only reverified readings can replace a disputed corner count by explicit review."""

from contextlib import closing

import pytest
from PIL import Image, ImageDraw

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
    scanner_evidence,
    scans,
)
from test_changed_measurement_sources import _alter
from test_clipped_centering import _plain_passes, paper
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_protection_activity_restore import _open_app
from test_rim_holds import _archived_group
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

MEDIA = scan_backing.MEASURE_MEDIA
CASES = ("protected", "missing", "unsealed", "two", "archive")


def _former_pair(root, *, protected):
    (root / "images/box").mkdir(parents=True)
    rows = []
    for i, cid in enumerate((OWNER, PEER), 1):
        row = dict(card_id=cid, batch="Box1", status="ok", read_by="hand", dpi="600", card_code=CODE,
                   scanned_at=f"2026-01-0{i}", note=capture.NOTE_CUT_OFF if i == 1 else "", **FIELDS)
        for side in ("front", "back"):
            image = paper(136, 64) if side == "front" else paper(100, 100, reverse=True)
            image.paste((50, 165, 85), (700, 956, 1160, 1376))
            image.paste((240, 232, 210), (310, 1550, 860, 1690))
            if side == "front":
                ImageDraw.Draw(image).polygon([(0, 2127), (0, 2082), (46, 2127)], fill=(198, 207, 215))
            if i == 1:
                image = image.crop((0, 98, image.width, image.height))
                scans.mark_edge(image, "top")
            name = f"images/box/{i}_{side}.jpg"
            image.save(root / name, quality=95, dpi=(600, 600), comment=image.info.get("comment", b""))
            row[side + "_file"] = name
        rows.append(row)
    rows[1].update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app_cards.measure_centering(root, rows, rows)
    assert len(scan_backing.receipt_parts(rows[0][MEDIA])) == 2 and rows[0]["scan_grade"] == "6"
    if protected:
        rows[1]["protection"] = protection.MANUAL
        return rows
    return rows[:1]


def _prior(root, case):
    app.save_settings(root, {"auto": False, "notify": False})
    if case in ("protected", "missing"):
        rows = _former_pair(root, protected=case == "protected")
    else:
        if case == "archive":
            first = _archived_group(root, "", "front", False)[0]
            with Image.open(root / first["front_file"]) as image:
                changed = image.convert("RGB")
                comment = image.info.get("comment", b"")
            changed.paste((188, 196, 205), (0, 0, 120, 120))
            changed.save(root / first["front_file"], quality=96, dpi=(300, 300), comment=comment)
            scanner_evidence.record_crop(root, first, "front")
            first[scan_backing.COLUMN] = "|".join(sorted(scan_backing.SITES))
            rows = [first]
        else:
            rows = _plain_passes(root, clipped=True)[:2 if case == "two" else 1]
        for i, row in enumerate(rows):
            row.update(card_id=PEER if i else OWNER, same_as=OWNER if i else "", batch="Box1",
                       status="ok", read_by="hand", card_code=CODE, **FIELDS,
                       corners_seen="4", back_corners_seen="4", condition_grade="9", scan_grade="9",
                       centering_left_right="50/50", centering_top_bottom="50/50", centering_worst="50",
                       feed_edge_ceilings="[]", measurement_media_sha256="" if case == "unsealed" else "b" * 64)
        if case == "archive":
            scan_backing.bind_assessment(rows, first)
    app.write_catalogue(root, [], rows)
    return app.read_catalogue(root)[1]


@pytest.mark.parametrize("case", CASES)
def test_fewer_confirmed_sites_require_a_current_review_and_a_still_supported_limit(tmp_path, case):
    before = _prior(tmp_path, case)
    assert evidence_checks.problem(tmp_path, before, OWNER, grading=True) in (
        scan_backing.RECHECK, scan_backing.PROTECTED_PEER)
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert run["pending"] == 1 and run["saved"] == run["protected"] == 0
        assert change["unverified_prior"] and change["new"] <= change["old"]
        assert change["front"] == ("3" if case == "archive" else "2") and change["old_front"] == "4"
        assert app.read_catalogue(tmp_path)[1] == before
    with closing(_open_app(tmp_path)) as service:
        shown, = measurement_review.history(tmp_path, run["id"])["changes"]
        assert not shown.get("remeasure") and "could not be verified" in shown["reason"]
        measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    with closing(_open_app(tmp_path)) as service:
        current = app.read_catalogue(tmp_path)[1]
        owner = current[0]
        assert owner["corners_seen"] == change["front"] and owner["scan_grade"] == str(change["new"])
        rendered = next(r for r in service.state()["cards"] if r["card_id"] == OWNER)
        assert rendered["grade_review"]["ai_paused"] and not rendered.get("submission_eligible")
        if case == "archive":
            assert not owner[MEDIA] and owner[scan_backing.ASSESSMENT] == scan_backing.assessment_key(owner, owner)
            assert "still needs a rescan" in shown["reason"]
            assert rendered["grade_review"]["action"] == "rescan"
            assert "7 of 8" in rendered["grade_review"]["advice"]
            assert not grader.batch_eligible(owner)
        elif case == "two":
            assert evidence_checks.joint_measurement(tmp_path, current)
            assert all(r["corners_seen"] == r["back_corners_seen"] == "2" for r in current)
        else:
            assert grader.measurement_binding(tmp_path, owner) == (owner[MEDIA], False)
        if case in ("missing", "protected"):
            assert owner["corner_wear"] == before[0]["corner_wear"]
            assert "bottom-left corner worn back" in owner["condition_note"]
            # The review adds the new measurement_revision column to the
            # catalogue. All fields on the protected copy stay untouched.
            for old, retained in zip(before[1:], current[1:], strict=True):
                assert retained == ({"measurement_revision": ""} | old)
        assert measurement_review._load(tmp_path, run["id"])["changes"][0]["before"][OWNER][MEDIA] == before[0][MEDIA]


@pytest.mark.parametrize("case", CASES)
def test_corrective_review_cannot_reauthorize_a_changed_face(tmp_path, case):
    saved = _prior(tmp_path, case)
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        assert run["pending"] == 1
        _alter(tmp_path / saved[-1 if case == "two" else 0]["back_file"])
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert err.value.status == 409
    assert app.read_catalogue(tmp_path)[1] == saved


@pytest.mark.parametrize("key,value", [
    ("corner_wear", "0.35"),
    ("condition_note", "front top-right corner discoloured"),
    ("condition_grade", "6"),
])
def test_disputed_joint_result_must_keep_damage_on_either_pass(tmp_path, key, value):
    rows = _prior(tmp_path, "two")
    rows[1][key] = value
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert run["protected"] == 1 and "Another pass" in change["reason"]
        with pytest.raises(app.ApiError):
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert app.read_catalogue(tmp_path)[1] == before


def test_newly_lost_corner_count_cannot_override_an_authenticated_older_measurement(tmp_path):
    rows = _prior(tmp_path, "unsealed")
    owner, = rows
    owner[MEDIA] = grader.measurement_key(tmp_path, owner)
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert run["protected"] == 1 and not change["unverified_prior"]
        assert "Fewer corners" in change["reason"]
        assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.parametrize("evidence", ["receipt", "sites", "input"])
@pytest.mark.parametrize("index", [0, 1], ids=["original", "repeat"])
def test_disputed_count_cannot_erase_a_supported_count_on_either_pass(tmp_path, evidence, index):
    rows = _prior(tmp_path, "two")
    supported = rows[index]
    if evidence == "receipt":
        supported[MEDIA] = grader.measurement_key(tmp_path, supported)
        assert supported[MEDIA] and app_cards.intact_measure_media(tmp_path, supported)
    elif evidence == "sites":
        supported["measured_sites"] = "front top-left corner"
    else:
        supported["front_input_sha256"] = scanner_evidence.digest(tmp_path / supported["front_file"])
    app.write_catalogue(tmp_path, [], rows)
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as service:
        run = service.measure_card(OWNER)["measurement_run"]
        assert run["protected"] == 1
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        # A pending decision created by an older version must fail the same check on apply.
        assert measurement_review._cut_preview_outdated(tmp_path, change | {"state": "pending"}, before)
        with pytest.raises(app.ApiError) as err:
            measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
        assert err.value.status == 409
    assert app.read_catalogue(tmp_path)[1] == before
