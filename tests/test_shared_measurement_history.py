"""An earlier assessment may contain damage even when it could not support a grade."""

from contextlib import closing

import pytest
from PIL import ImageDraw

from card_grading import (
    app,
    app_cards,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grader,
    measurement_review,
    scan_backing,
)
from test_centering_integrity import panel
from test_clipped_centering import paper
from test_corrective_archived_sites import _fixture as archived
from test_export_backing import page
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_native_title import _face
from test_protection_activity_restore import _open_app
from test_review_queue_freshness import _make_card_row
from test_review_receipt_migration import prior_receipt
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

MEDIA = scan_backing.MEASURE_MEDIA


def _preserves_damage(library, cid):
    previous = app.read_catalogue(library)[1]
    with closing(_open_app(library)) as service:
        summary = service.measure_card(cid)["measurement_run"]
        change, = measurement_review._load(library, summary["id"])["changes"]
        assert summary["protected"] == 1 and not summary["saved"] and not summary["pending"], change
        assert app.read_catalogue(library)[1] == previous
        # A proposal created before these checks must be safe to reopen too.
        change.update(state="pending", reason="Older review")
        change.pop("unverified_prior", None)
        earlier = measurement_review._new_run("Old calculation", 1, [change])
        catalogue.commit_review(library, lambda db: measurement_review._store(earlier, db))
    with closing(_open_app(library)) as service:
        pending, = measurement_review.history(library, earlier["id"])["changes"]
        assert pending.get("remeasure") and pending["new"] is None
        with pytest.raises(app.ApiError) as error:
            measurement_review.decide(service, dict(action="apply", run_id=earlier["id"], card_ids=[cid]))
        assert error.value.status == 409
    assert app.read_catalogue(library)[1] == previous


@pytest.mark.parametrize("receipt", ["none", "earlier", "current"])
@pytest.mark.parametrize("folder", [True, False])
@pytest.mark.parametrize("prior_grade", ["5", "8"])
def test_upload_receipts_do_not_justify_dropping_earlier_wear(tmp_path, folder, prior_grade, receipt):
    library = tmp_path / "lib"
    photos = tmp_path / "photos"
    photos.mkdir()
    files = photos / "card.jpg", photos / "card_b.jpg"
    for n, path in enumerate(files, 1):
        page(n, (778, 1078)).save(path, quality=98, dpi=(300, 300))
    if folder:
        capture.import_folder(photos, library, "Box1")
    else:
        capture.import_cards([capture.CardScan(*files)], library, "Box1", preserve_sides=True)
    app.save_settings(library, {"auto": False, "notify": False})
    columns, rows = app.read_catalogue(library)
    card, = rows
    assert app_cards.intact_sources(library, card)
    fresh = card.copy()
    app_cards.measure_centering(library, [fresh], [fresh])
    assert fresh["scan_grade"] == "8"
    card.update(fresh, condition_grade=prior_grade, scan_grade=prior_grade, corner_wear="0.31",
                border_marks="0.40", condition_note="front bottom-left corner worn back 0.31 mm")
    card[MEDIA] = ""
    if receipt == "current":
        card[MEDIA] = grader.measurement_seal(grader.measurement_source(library, card), card, card)
    elif receipt == "earlier":
        route = "loose-perimeter-v3:" if folder else "direct-perimeter-v2:"
        card[MEDIA] = prior_receipt(library, card, "stock-frame-v13:" + route)
    if receipt != "none":
        assert grader.measurement_binding(library, card) == (card[MEDIA], receipt == "earlier")
    app.write_catalogue(library, columns, rows)
    _preserves_damage(library, card["card_id"])


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("worn_first", [True, False])
def test_two_independent_scans_cannot_silently_average_out_damage(tmp_path, legacy, worn_first):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    (tmp_path / "images").mkdir()
    rows = []
    for i, cid in enumerate((OWNER, PEER)):
        row = dict(card_id=cid, batch="Box1", status="ok", read_by="hand", dpi="600",
                   card_code=CODE, scanned_at=f"2026-01-0{i + 1}", **FIELDS)
        worn = worn_first == (i == 0)
        for side in ("front", "back"):
            image = paper(136, 64) if side == "front" else paper(100, 100, reverse=True)
            image.paste((50, 165, 85), (700, 956, 1160, 1376))
            image.paste((240, 232, 210), (310, 1550, 860, 1690))
            if worn and not legacy and side == "front":
                w, h = image.size
                draw, bg = ImageDraw.Draw(image), image.getpixel((0, 0))
                draw.polygon([(0, h - 1), (0, h - 35), (34, h - 1)], fill=bg)
                draw.polygon([(w - 1, h - 1), (w - 1, h - 35), (w - 35, h - 1)], fill=bg)
            path = f"images/{cid}_{side}.jpg"
            image.save(tmp_path / path, quality=95, dpi=(600, 600))
            row[side + "_file"] = path
        app_cards.measure_centering(tmp_path, [row], [row])
        if worn and legacy:
            row.update(condition_grade="5", scan_grade="5", corner_wear="0.35", border_marks="0.40",
                       condition_note="front bottom-left corner worn back 0.35 mm")
            row[MEDIA] = prior_receipt(tmp_path, row, "stock-frame-v13:")
        assert row["scan_grade"] == (("5" if legacy else "7") if worn else "8")
        assert grader.measurement_binding(tmp_path, row) == (row[MEDIA], bool(worn and legacy))
        rows.append(row)
    rows[1].update(duplicate=duplicates.RESCAN, same_as=OWNER)
    assert not evidence_checks.joint_measurement(tmp_path, rows)
    app.write_catalogue(tmp_path, [], rows)
    _preserves_damage(tmp_path, OWNER)


@pytest.mark.parametrize("wear, grade", [("0.11", ""), ("0.35", "6")])
@pytest.mark.parametrize("receipt", ["legacy", "none"])
def test_absent_limits_do_not_make_the_earlier_findings_disposable(tmp_path, wear, grade, receipt):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    (tmp_path / "images").mkdir()
    row = dict(card_id=OWNER, batch="Box1", status="ok", read_by="hand", dpi="300", card_size="standard",
               card_code=CODE, front_file="images/front.jpg", back_file="images/back.jpg", **FIELDS)
    for side, img in (("front", _face()), ("back", panel((30, 30, 215, 35), letters=False))):
        img.save(tmp_path / row[side + "_file"], quality=100, subsampling=0, dpi=(300, 300))
    fresh = row.copy()
    app_cards.measure_centering(tmp_path, [fresh], [fresh])
    assert fresh[scan_backing.PRINT_CONFLICT] == "front" and not fresh.get("scan_grade")
    row.update(fresh, scan_grade="", condition_grade=grade, corner_wear=wear,
               condition_note=f"front bottom-left corner worn back {wear} mm")
    row[MEDIA] = prior_receipt(tmp_path, row, "stock-frame-v13:") if receipt == "legacy" else ""
    app.write_catalogue(tmp_path, [], [row])
    _preserves_damage(tmp_path, OWNER)


@pytest.mark.parametrize("case", ["clipped", "joint"])
@pytest.mark.parametrize("receipt_intact", [True, False])
def test_a_smaller_backed_count_requires_review_and_an_intact_original_archive(tmp_path, case, receipt_intact):
    before = archived(tmp_path, case)
    for row in before:
        row[MEDIA] = ""
    # An old archive was signed without a media stamp. Removing that
    # stamp later on a newer archive must still leave it unusable.
    if receipt_intact:
        scan_backing.bind_assessment(before, before[0])
        for row in before:
            row[scan_backing.ASSESSMENT] = before[0][scan_backing.ASSESSMENT]
    app.write_catalogue(tmp_path, [], before)
    cid = before[0]["card_id"]
    assert evidence_checks.problem(tmp_path, before, cid, grading=True) == (
        scan_backing.RECHECK if receipt_intact else "missing")
    with closing(_open_app(tmp_path)) as service:
        summary = service.measure_card(cid)["measurement_run"]
        if not receipt_intact:
            with pytest.raises(app.ApiError) as error:
                measurement_review.decide(service, dict(action="apply", run_id=summary["id"], card_ids=[cid]))
            assert error.value.status == 409 and app.read_catalogue(tmp_path)[1] == before
            return
        pending, = measurement_review.history(tmp_path, summary["id"])["changes"]
        assert summary["pending"] == 1 and not summary["saved"] and not pending.get("remeasure"), pending
        assert app.read_catalogue(tmp_path)[1] == before
        measurement_review.decide(service, dict(action="apply", run_id=summary["id"], card_ids=[cid]))
    with closing(_open_app(tmp_path)) as service:
        rows = app.read_catalogue(tmp_path)[1]
        assert evidence_checks.joint_measurement(tmp_path, rows)
        assert rows[0]["corners_seen"] == ("3" if case == "joint" else "2")
        assert rows[0]["back_corners_seen"] == ("4" if case == "joint" else "2")
        card = next(c for c in service.state()["cards"] if c["card_id"] == cid)
        assert card["grade_review"]["ai_paused"] and card["grade_review"]["action"] == "rescan"
        assert not card["submission_eligible"]

def test_new_sites_do_not_push_old_observations_out_of_the_record(tmp_path):
    owner = _make_card_row(tmp_path, "first", front_clip="top", back_clip="", upside_down=False)
    app_cards.measure_centering(tmp_path, [owner])
    peer = _make_card_row(tmp_path, "second", front_clip="bottom", back_clip="", upside_down=False,
                          shade=2, scanned_at="2026-02-02T10:00:02", duplicate=duplicates.RESCAN, same_as="first")
    original = measurement_review._site_findings(owner)
    assert len(original) == 6
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as service:
        _, run = measurement_review.measure(service, [owner, peer], {"first"}, "Review paired wear", preview=True)
        assert run["pending"] == 1 and not run["saved"]
        measurement_review.decide(service, dict(action="apply", run_id=run["id"], card_ids=["first"]))
    current = app.read_catalogue(tmp_path)[1]
    assert evidence_checks.joint_measurement(tmp_path, current)
    for row in current:
        readings = measurement_review._site_findings(row)
        assert len(readings) == 8 and original.items() <= readings.items()
        assert row["condition_grade"] == owner["condition_grade"]
