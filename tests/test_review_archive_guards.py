"""A loose scan can be reviewed without borrowing any evidence from a protected repeat."""

import json
import shutil
from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    catalogue,
    evidence_checks,
    grader,
    measurement_review,
    protection,
    scan_backing,
    scanner_evidence,
)
from test_clipped_centering import _plain_passes
from test_delete_split_swap_guards import _setup_protected_peer_group
from test_measurement_commit_media import snapshot
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id


def _archive(root):
    app.save_settings(root, {"auto": False, "notify": False})
    row = _plain_passes(root, clipped=False)[0]
    spool = root / "failed_scans" / "Box1-20261228-120000-000001"
    spool.mkdir(parents=True)
    (root / ".scan_requests/loads").mkdir(parents=True, exist_ok=True)
    key = "a" * 32
    receipt = scanner_evidence.start_acquisition(
        root, spool, dict(batch="Box1", spool=spool.name, load_id=key, dpi=600, single_sided=False,
                          turned_sides=["front"]))
    pages = []
    for number, side in enumerate(("front", "back"), 1):
        working = root / row[side + "_file"]
        row[side + "_crop_sha256"] = scanner_evidence.digest(working)
        pages.append(spool / f"page_{number:04d}.tif")
        with Image.open(working) as face:
            face.save(pages[-1], format="TIFF", compression="tiff_lzw", dpi=(600, 600))
    scanner_evidence.record_transfer(root, spool, receipt, pages)
    load = scanner_evidence.archive(spool, root, {})
    manifest = load.pages[0].parent / "manifest.json"
    row.update(card_id="Box1-0001", batch="Box1", position="1", scanned_at="2026-12-28T12:00:00",
               status="ok", dpi="600", capture_source="scanner", load_id=key,
               source_digest=load.record["source_digest"], manifest_sha256=scanner_evidence.digest(manifest))
    for side, page in zip(("front", "back"), load.pages, strict=True):
        row[side + "_original"] = page.relative_to(root).as_posix()
        row[side + "_input_sha256"] = load.record["files"][page.name]
        margins = dict.fromkeys(("leading", "right", "trailing", "left"), 0)
        row[side + "_backing"] = json.dumps(dict(dpi=600, cut=True, paired=False, raw=margins, saved=margins,
                                                 shadows=[], overhang={"leading": 0, "trailing": 0}))
        row[side + "_backing_sha256"] = scan_backing.page_checksum(row, side)
    assert app_cards.intact_sources(root, row)
    app.write_catalogue(root, [], [row])
    return manifest, row["card_id"]


@pytest.mark.parametrize("operation", ["measure", "preview", "apply", "undo"])
def test_a_missing_manifest_at_commit_cancels_the_entire_review(tmp_path, monkeypatch, operation):
    path, cid = _archive(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        rows = app.read_catalogue(tmp_path)[1]
        req = dict(card_ids=[cid])
        if operation in ("apply", "undo"):
            _, run = measurement_review.measure(api, rows, {cid}, "Archived", preview=True)
            req["run_id"] = run["id"]
            if operation == "undo":
                measurement_review.decide(api, req | dict(action="apply"))
        before = snapshot(tmp_path)
        module, name = (catalogue, "_mark_changed") if operation == "preview" else (activity, "_event")
        real = getattr(module, name)

        def remove_receipt(*args, **kwargs):
            value = real(*args, **kwargs)
            path.unlink(missing_ok=True)
            return value

        with monkeypatch.context() as sub:
            sub.setattr(module, name, remove_receipt)
            with pytest.raises(app.ApiError) as error:
                if operation == "measure":
                    api.measure_card(cid)
                elif operation == "preview":
                    measurement_review.measure(api, rows, {cid}, "Archived", preview=True)
                else:
                    measurement_review.decide(api, req | dict(action=operation))
            assert error.value.status == 409
        assert not path.exists() and snapshot(tmp_path) == before


@pytest.mark.parametrize("delete_source", [False, True])
@pytest.mark.parametrize("preview", [False, True])
def test_protected_reuse_cannot_supply_or_block_loose_measurement(tmp_path, delete_source, preview):
    owner, peer, source = _setup_protected_peer_group(tmp_path, peer_mode="reused_live")
    columns, rows = app.read_catalogue(tmp_path)
    repeat = next(r for r in rows if r["card_id"] == peer["card_id"])
    donor = next(r for r in rows if r["card_id"] == source["card_id"])
    shutil.copy2(tmp_path / repeat["back_file"], tmp_path / donor["back_file"])
    donor["back_input_sha256"] = repeat["back_input_sha256"]
    repeat["protection"] = protection.REUSED
    repeat["measurement_revision"] = ""
    grader.clear_grade_from_row(repeat)
    protection.withdraw_measurements(rows, {repeat["card_id"]})
    app.write_catalogue(tmp_path, columns, rows)
    cid = owner["card_id"]
    with closing(_open_app(tmp_path)) as api:
        if delete_source:
            api.delete_card(donor["card_id"])
        rows = app.read_catalogue(tmp_path)[1]
        assert repeat["card_id"] in protection.shared(tmp_path, rows)
        assert evidence_checks.problem(tmp_path, rows, cid, grading=True) == scan_backing.PROTECTED_PEER
        original = _by_id(tmp_path)[repeat["card_id"]]
        if preview:
            _, run = measurement_review.measure(api, rows, {cid}, "Loose scan only", preview=True)
        else:
            run = api.measure_card(cid)["measurement_run"]
        assert run["pending"] == 1 and not run["saved"]
        pending = _by_id(tmp_path)
        pending_hold = evidence_checks.problem(tmp_path, list(pending.values()), cid, grading=True)
        assert pending_hold == scan_backing.PROTECTED_PEER
        measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[cid]))
        after = _by_id(tmp_path)
        assert after[repeat["card_id"]] == original
        assert after[cid]["scan_grade"] == "8"
        assert not grader.current_estimate(after[cid])
        assert not next(r for r in api.state()["cards"] if r["card_id"] == cid).get("ai_grade")
        assert len(after[cid][scan_backing.MEASURE_MEDIA]) == 64
        assert not evidence_checks.problem(tmp_path, list(after.values()), cid, grading=True)
        measurement_review.decide(api, dict(action="undo", run_id=run["id"], card_ids=[cid]))
        restored = _by_id(tmp_path)
        assert restored[repeat["card_id"]] == original
        hold = evidence_checks.problem(tmp_path, list(restored.values()), cid, grading=True)
        assert hold == scan_backing.PROTECTED_PEER
