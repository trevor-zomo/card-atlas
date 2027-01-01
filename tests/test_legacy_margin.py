"""A positive signal on old working media pauses projection without rewriting history."""

import hashlib
import io
from contextlib import closing

import numpy as np
import pytest
from PIL import Image

from card_grading import app, capture, evidence_checks, grader, scan_backing
from test_export_backing import page


@pytest.mark.parametrize("result", [True, False])
def test_working_pair_changes_during_margin_check_cannot_be_cleared(tmp_path, monkeypatch, result):
    path = tmp_path / "images/Box/card_front.jpg"
    path.parent.mkdir(parents=True)
    page(42, (778, 1078)).save(path, dpi=(300, 300))
    row = dict(front_file="images/Box/card_front.jpg", front_input_sha256="a" * 64, back_input_sha256="b" * 64)

    def edit(*args, **kwargs):
        path.write_bytes(b"interrupted replacement")
        return result

    monkeypatch.setattr(scan_backing, "export_hold", edit)
    assert evidence_checks._editable_margin(tmp_path, row) == scan_backing.RECHECK
    assert evidence_checks._editable_margin(tmp_path, row) == "missing"


@pytest.mark.parametrize("retained,variant", [
    (False, ""), (True, ""), (False, "input_hash"), (True, "working_dpi"),
    (True, "marker"), (True, "png"),
])
@pytest.mark.parametrize("repeated", [False, True])
@pytest.mark.parametrize("measurement_seal", [False, True])
def test_legacy_working_jpeg_review_preserves_current_measurements(
        tmp_path, monkeypatch, retained, variant, repeated, measurement_seal):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or model call")

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)

    folder = tmp_path / "images" / "Box"
    folder.mkdir(parents=True)
    row = dict(card_id="Box-0001", load_id="1" * 32, batch="Box", position="1", dpi="300", status="ok", sides="checked")
    # Older direct page imports retained input hashes and re-encoded the working pair at Q95.
    for side, image, quality in (("front", page(1, (778, 1078)), 100), ("back", page(3017, (762, 1062)), 80)):
        encoded = io.BytesIO()
        image.save(encoded, format="JPEG", dpi=(300, 300), quality=quality)
        if retained:
            # These newer direct pairs can keep an unmodified input even if a working JPEG later changes.
            original = tmp_path / "originals" / "Box" / ("Box-0001_source_1.jpg" if side == "front"
                                                        else "Box-0001_source_2.jpg")
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(encoded.getvalue())
            row["scan_pairing"] = "direct"
            row[side + "_original"] = str(original.relative_to(tmp_path))
            row[side + "_input_sha256"] = hashlib.sha256(encoded.getvalue()).hexdigest()
        if side == "back" and repeated:
            trimmed = np.asarray(image)[2:-2, 2:-2]
            image = Image.fromarray(np.pad(trimmed, ((2, 2), (2, 2), (0, 0)), mode="wrap"))
            encoded = io.BytesIO()
            image.save(encoded, format="JPEG", dpi=(300, 300), quality=quality)
        if not retained and not (side == "front" and variant == "input_hash"):
            row[side + "_input_sha256"] = hashlib.sha256(encoded.getvalue()).hexdigest()
        path = folder / f"Box-0001_{side}.jpg"
        with Image.open(encoded) as original:
            # The catalogue retains the calibrated density even when an edited JPEG has lost its tag.
            options = {} if side == "back" and variant == "working_dpi" else {"dpi": (300, 300)}
            if side == "back" and variant == "marker":
                options["comment"] = b"CardAtlas feed edge: top"
            if side == "back" and variant == "png":
                options["format"] = "PNG"
            original.save(path, quality=95, **options)
        row[side + "_file"] = str(path.relative_to(tmp_path))
    app.write_catalogue(tmp_path, list(row), [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.measure_card(row["card_id"])
        columns, rows = app.read_catalogue(tmp_path)
        if not measurement_seal:
            rows[0][scan_backing.MEASURE_MEDIA] = ""
        grader.apply_grade_to_row(rows[0], dict(grade=7, expected_grade=7, probs={7: 1.0}),
                                  media=grader.pair_digest(tmp_path, rows[0]))
        app.write_catalogue(tmp_path, columns, rows)

    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.grader_state = forbidden
        _, rows = app.read_catalogue(tmp_path)
        assert grader.current_estimate(rows[0])
        assert api.waiting(rows)[app.STEP_READ] == rows
        assert not evidence_checks.problem(tmp_path, rows, row["card_id"])
        view = api._card_result(rows[0], rows)
        assert view["corners_seen"] == view["back_corners_seen"] == "4"
        if repeated:
            assert not view["scan_grade"] and not view["ai_grade"] and view["grade_review"]["ai_paused"]
            with pytest.raises(app.ApiError, match="repeating pattern"):
                api.ai_grade_card(row["card_id"])
            api.start = lambda name, work, **kw: work(app.Job(name, False))
            api.ai_grade_batch({"card_ids": [row["card_id"]]})
        else:
            assert view["scan_grade"] and view["ai_grade"] == "7" and not view["grade_review"]["ai_paused"]
        assert app.read_catalogue(tmp_path)[1] == rows

        # Changed working media and lost files have their own, stronger holds.
        unbound = rows[0] | {scan_backing.MEASURE_MEDIA: "", grader.AI_MEDIA: "", grader.AI_EVIDENCE: ""}
        assert evidence_checks.problem(tmp_path, [unbound], row["card_id"], grading=True) == scan_backing.RECHECK
        back = tmp_path / row["back_file"]
        saved = back.read_bytes()
        page(44, (762, 1062)).save(back, dpi=(300, 300), quality=95)
        reason = scan_backing.RECHECK if measurement_seal else "missing"
        assert evidence_checks.problem(tmp_path, rows, row["card_id"], grading=True) == reason
        back.unlink()
        assert evidence_checks.problem(tmp_path, rows, row["card_id"], grading=True) == "missing"
        back.write_bytes(saved)
        assert api._card_result(rows[0], rows)["scan_grade"] == view["scan_grade"]
        measured = api.measure_card(row["card_id"])
        assert measured["grade_review"]["ai_paused"] == repeated
