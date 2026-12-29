"""A local warning can veto a direct pair without establishing scanner clearance."""

import csv
import io
from contextlib import closing

import pytest
from PIL import ImageDraw

from card_grading import app, capture, evidence_checks, grader, scan_backing
from test_corner_evidence import BACKING, card
from test_export_backing import page


@pytest.mark.parametrize("mode, warning", [
    ("clear", ""), ("tip", "front top-left corner"), ("mask", "front left edge at 41% from top"),
    ("notch", "front left edge at 41% from top"), ("wear", ""), ("partial", ""),
])
def test_direct_warnings_survive_reopening(tmp_path, monkeypatch, mode, warning):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or grading call")

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    for method in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, method, forbidden)
    library = tmp_path / "library"
    front, back = tmp_path / "front.jpg", tmp_path / "back.jpg"
    image = card(300)
    if mode in ("tip", "wear"):
        fill = BACKING if mode == "wear" else (0, 0, 0)
        ImageDraw.Draw(image).polygon([(0, 0), (38, 0), (0, 38)], fill=fill)
    if mode in ("mask", "notch"):
        image.paste(BACKING if mode == "notch" else (0, 0, 0), (0, 411, 28, 463))
    if mode == "partial":
        image = image.crop((0, 24, image.width, image.height))
    image.save(front, quality=95, dpi=(300, 300))
    page(3017, (762, 1062)).save(back, quality=95, dpi=(300, 300))
    row, = capture.import_cards([capture.CardScan(front, back)], library, "Box", preserve_sides=True)
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        api.measure_card(cid)
        api.update_card(cid, {"triage": "submit"})

    with closing(app.CardApp(library, "", "")) as api:
        api.grader_state = forbidden
        _, rows = app.read_catalogue(library)
        saved, = rows
        view = api._card_result(saved, rows)
        line, = csv.DictReader(io.StringIO(api.submission_csv().decode()))
        assert (saved.get("corner_tip_review") or saved.get("edge_review") or "") == warning
        assert not saved.get("backing_sites") and not saved.get("front_backing")
        assert view["corners_seen"] == ("2" if mode == "partial" else "4")
        assert view["back_corners_seen"] == "4"
        if warning:
            assert not view["scan_grade"] and not line["scan_grade"] and view["grade_review"]["ai_paused"]
            with pytest.raises(app.ApiError):
                api.ai_grade_card(cid)
        else:
            assert view["scan_grade"] and view["grade_review"]["ai_paused"] == (mode == "partial")


def test_unmarked_contact_cannot_confirm_all_eight(tmp_path):
    folder = tmp_path / "images" / "Box"
    folder.mkdir(parents=True)
    image = page(123, (778, 1078))
    image = image.crop((0, 0, image.width, image.height - 14))
    path = folder / "back.jpg"
    image.save(path, dpi=(300, 300), quality=95)
    row = dict(back_file="images/Box/back.jpg", dpi="300", corners_seen="4", back_corners_seen="4")
    assert evidence_checks._editable_margin(tmp_path, row) == scan_backing.UNCLEAR_MARGIN
    assert not evidence_checks._editable_margin(tmp_path, row | {"back_corners_seen": "2"})
    assert not evidence_checks._editable_margin(tmp_path, row | {"capture_source": "photo"})
    assert not evidence_checks._editable_margin(tmp_path, row | {"source_digest": "a" * 64})
