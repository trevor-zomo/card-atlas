"""An archived crop may need a new geometry receipt even when its original is intact."""

import json
from contextlib import closing

import pytest
from PIL import Image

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
from prior_seal import prior_seal
from test_clipped_centering import paper
from test_legacy_cut_receipt import single
from test_scan_backing import measured as backing_measured


def clipped_archive(lib):
    key = "1" * 32
    archive = lib / scanner_evidence.ARCHIVES / key
    archive.mkdir(parents=True)
    (lib / "images/Box").mkdir(parents=True)

    front = paper(136, 64, clip="top", amount=20)
    back = paper(100, 100, clip="top", amount=20, reverse=True)
    backing = backing_measured(600, cut=True)
    row = dict(
        card_id="Box-0001", batch="Box", status="ok", capture_source="scanner",
        dpi="600", card_size=scans.STANDARD, sides="checked", note=capture.NOTE_CUT_OFF,
        scanned_at="2026-12-29T12:00:00", load_id=key, source_digest="b" * 64,
        front_backing=json.dumps(backing), back_backing=json.dumps(backing),
    )
    for n, (side, im) in enumerate((("front", front), ("back", back)), 1):
        jpg, tif = archive / f"page_{n:04d}.jpg", archive / f"page_{n:04d}.tif"
        im.save(jpg, dpi=(600, 600), quality=95, comment=im.info["comment"])
        im.save(tif, dpi=(600, 600))
        crop = lib / "images/Box" / f"Box-0001_{side}.jpg"
        crop.write_bytes(jpg.read_bytes())
        row[side + "_file"] = crop.relative_to(lib).as_posix()
        row[side + "_crop_sha256"] = scanner_evidence.digest(crop)
        row[side + "_original"] = tif.relative_to(lib).as_posix()
        row[side + "_input_sha256"] = scanner_evidence.digest(tif)
        row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
    scanner_evidence.atomic_json(archive / "sane.json", {"pages": []})
    manifest = {"load_id": key, "source_digest": row["source_digest"],
                "files": {p.name: scanner_evidence.digest(p) for p in archive.iterdir()}}
    scanner_evidence.atomic_json(archive / "manifest.json", manifest)
    row["manifest_sha256"] = scanner_evidence.digest(archive / "manifest.json")

    assert app_cards.intact_sources(lib, row) and grader.archived_pair(row) and capture.intake_cut(row)
    return row


@pytest.mark.parametrize("receipt", ["", "cut-border-v1", "cut-border-v2", "stock-frame-v9", "corrupt"])
@pytest.mark.parametrize("changed", [False, True])
def test_archived_clipped_measurement_clears_stale_review_on_reopen(tmp_path, changed, receipt):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = clipped_archive(tmp_path)
    cid = row["card_id"]
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert api.measure_card(cid)["measurement_run"]["saved"] == 1
    with closing(app.CardApp(tmp_path, "", "")) as api:
        columns, rows = app.read_catalogue(tmp_path)
        fresh, = rows
        assert fresh["centering_cropped"] == "top" and fresh["scan_grade"] == "9"
        assert fresh[scan_backing.MEASURE_MEDIA]
        assert grader.measurement_binding(tmp_path, fresh) == (fresh[scan_backing.MEASURE_MEDIA], False)
        assert not evidence_checks.holds(tmp_path, rows, grading=True)
        assert api.state()["stale_measurements"] == 0
        assert api.state()["cards"][0]["centering_cropped"] == "top"
        for face in ("front", "back"):
            assert all(fresh[face + field] == row[face + field] for field in (
                "_input_sha256", "_crop_sha256", "_backing_sha256", "_backing"))
        if changed:
            fresh["centering_top_bottom"] = "50/50"
        old = receipt
        if receipt and receipt != "corrupt":
            old = prior_seal(grader.measurement_source(tmp_path, fresh), fresh, fresh, receipt)
        fresh[scan_backing.MEASURE_MEDIA] = old
        scan_backing.bind_assessment(rows, fresh)
        app.write_catalogue(tmp_path, columns, rows)
        prior = app.read_catalogue(tmp_path)[1]
        assert evidence_checks.holds(tmp_path, prior, grading=True) == {cid: scan_backing.RECHECK}
        _, run = measurement_review.measure(api, prior, {cid}, "Refresh clipped receipt", preview=True)
        if changed or receipt == "corrupt":
            assert run["protected"] == 1 and not run["pending"] and not run["saved"]
            assert app.read_catalogue(tmp_path)[1] == prior
            assert api.state()["cards"][0][scan_backing.RECHECK] == "yes"
            return
        assert run["pending"] == 1 and not run["saved"]
        assert app.read_catalogue(tmp_path)[1] == prior
        decision = {"run_id": run["id"], "card_ids": [cid]}
        measurement_review.decide(api, decision | {"action": "apply"})
        updated = app.read_catalogue(tmp_path)[1]
        assert not evidence_checks.holds(tmp_path, updated, grading=True)
        assert not grader.measurement_binding(tmp_path, updated[0])[1]
        assert api.state()["cards"][0]["grade_review"]["action"] == "rescan"
        measurement_review.decide(api, decision | {"action": "undo"})
        undone = app.read_catalogue(tmp_path)[1]
        assert (undone[0].get(scan_backing.MEASURE_MEDIA) or "") == old
        assert evidence_checks.holds(tmp_path, undone, grading=True) == {cid: scan_backing.RECHECK}


@pytest.mark.parametrize("old", [True, False])
def test_photos_cannot_exempt_the_only_loose_pass_from_a_clipped_receipt(tmp_path, old):
    row = single(tmp_path)
    cid = row["card_id"]
    row["card_code"] = "1981-FLEER-1-DOE"
    if old:
        row["centering_cropped"] = ""
        source = grader.measurement_source(tmp_path, row)
        row[scan_backing.MEASURE_MEDIA] = prior_seal(source, row, row, "stock-frame-v9")
    expected = {cid: scan_backing.RECHECK} if old else {}
    assert evidence_checks.holds(tmp_path, [row], grading=True) == expected
    for side, ink in (("front", "red"), ("back", "blue")):
        Image.new("RGB", (200, 280), ink).save(tmp_path / f"images/sleeved_{side}.jpg")
    photo = dict(card_id="sleeved", batch=row["batch"], card_code=row["card_code"],
                 front_file="images/sleeved_front.jpg", back_file="images/sleeved_back.jpg",
                 protection=protection.MANUAL, duplicate=duplicates.RESCAN, same_as=cid,
                 capture_source="photo", status="ok")
    app.write_catalogue(tmp_path, [], [row, photo])
    rows = app.read_catalogue(tmp_path)[1]
    assert evidence_checks.holds(tmp_path, rows, grading=True) == expected
    with closing(app.CardApp(tmp_path, "", "")) as api:
        cards = {item["card_id"]: item for item in api.state()["cards"]}
        assert not cards["sleeved"].get("scan_grade")
        assert bool(cards[cid].get(scan_backing.RECHECK)) == old
        if old:
            assert not cards[cid]["scan_grade"] and not cards[cid]["centring_grade"]
        else:
            assert cards[cid]["centering_cropped"] == "top"
