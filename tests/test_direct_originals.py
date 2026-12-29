"""A loose pair of external inputs gets a byte archive without scanner or replay authority."""

from contextlib import closing

import pytest

from card_grading import (
    app,
    app_cards,
    capture,
    evidence_checks,
    grader,
    measurement_review,
    rescan_center,
    scan_backing,
    scanner_evidence,
)
from test_export_backing import page


@pytest.fixture
def pages(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or model call")

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    source = tmp_path / "external"
    source.mkdir()
    pair = source / "card.jpg", source / "card_b.jpg"
    for n, path in enumerate(pair, 1):
        page(n, (778, 1078)).save(path, quality=98, dpi=(300, 300), comment=b"original upload")
    return pair


@pytest.mark.parametrize("damage", ["missing", "trimmed", "working"])
def test_direct_sources_survive_review_and_changed_files_pause_grading(tmp_path, pages, damage):
    library = tmp_path / "library"
    originals = [path.read_bytes() for path in pages]

    def pause(loaded, swaps, mispaired):
        # The client can change its files while reviewing. The import must own a stable snapshot.
        for path in pages:
            path.unlink()
        return {}

    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box", preserve_sides=True, on_check=pause)
    assert row["scan_pairing"] == "direct" and not row.get("capture_source") and not row.get("source_digest")
    assert not row.get("folder_originals") and not grader.archived_pair(row)
    assert len(list((library / "originals").rglob("*.jpg"))) == 2
    cid = row["card_id"]
    for side, saved in zip(("front", "back"), originals, strict=True):
        source = library / row[side + "_original"]
        assert source.read_bytes() == saved and scanner_evidence.matches(source, row[side + "_input_sha256"])
        assert (library / row[side + "_file"]).read_bytes() != saved
    with closing(app.CardApp(library, "", "")) as api:
        assert api.measure_card(cid)["scan_grade"]

    with closing(app.CardApp(library, "", "")) as api:
        api.grader_state = lambda: pytest.fail("A withheld pair reached model discovery")
        _, rows = app.read_catalogue(library)
        row, = rows
        assert row[scan_backing.MEASURE_MEDIA] and app_cards.intact_sources(library, row)
        assert api.original_image(cid, "back")
        revision = api.library_revision()
        snapshot = measurement_review.initial_sources(library, rows, {cid})
        path = library / row["back_file" if damage == "working" else "back_original"]
        saved = path.read_bytes()
        if damage == "missing":
            path.unlink()
        elif damage == "trimmed":
            path.write_bytes(saved[:-4])
        else:
            page(112, (778, 1078)).save(path, quality=95, dpi=(300, 300))
        assert api.library_revision() != revision
        assert measurement_review.initial_sources(library, rows, {cid}) != snapshot
        problem = evidence_checks.problem(library, rows, cid, grading=True)
        assert problem == (scan_backing.RECHECK if damage == "working" else "missing")
        assert not api._card_result(row, rows)["scan_grade"]
        with pytest.raises(app.ApiError):
            api.ai_grade_card(cid)
        if damage != "working":
            with pytest.raises(app.ApiError, match="original transfer"):
                api.original_image(cid, "back")
        assert app.read_catalogue(library)[1] == rows
        path.write_bytes(saved)
        assert app_cards.intact_sources(library, row)
        assert api._card_result(row, rows)["scan_grade"] and api.original_image(cid, "back")


def test_retained_pages_do_not_grant_a_direct_import_a_folder_replay(tmp_path, pages):
    library = tmp_path / "library"
    direct, = capture.import_cards(capture.pair_scans(list(pages)), library, "Box")
    again, = capture.import_cards(capture.pair_scans(list(pages)), library, "Box")
    folder, = capture.import_folder(pages[0].parent, library, "Box")
    repeat, = capture.import_folder(pages[0].parent, library, "Box")
    assert not rescan_center._exact_replay(library, direct, again)
    assert not rescan_center._exact_replay(library, folder, direct)
    assert rescan_center._exact_replay(library, folder, repeat)
    assert len(list((library / "originals").rglob("*.jpg"))) == 8
    assert not app_cards.intact_sources(library, direct | {"folder_originals": "yes"})


@pytest.mark.parametrize("kind", ["local", "single", "photo", "benchmark", "protected", "folder"])
def test_other_owners_do_not_gain_an_extra_archive(tmp_path, pages, kind):
    library = tmp_path if kind == "local" else tmp_path / "library"
    mode = {"photo": kind == "photo", "protected": kind == "protected"}
    if kind == "benchmark":
        mode["receipt"] = capture.ImportSession(library, "benchmark", pages[0].parent)
    if kind == "folder":
        row, = capture.import_folder(pages[0].parent, library, "Box")
    else:
        card = capture.CardScan(pages[0], None if kind == "single" else pages[1])
        row, = capture.import_cards([card], library, "Box", **mode)
    assert row.get("scan_pairing") != "direct"
    assert len(list((library / "originals").rglob("*.jpg"))) == (2 if kind in ("protected", "folder") else 0)


def test_automatic_side_correction_moves_the_source_with_its_file(tmp_path, pages, monkeypatch):
    library = tmp_path / "library"
    monkeypatch.setattr(capture, "backs_first", lambda margins: [True])
    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box")
    for original, side in zip(pages, ("back", "front"), strict=True):
        assert original.read_bytes() == (library / row[side + "_original"]).read_bytes()
        assert scanner_evidence.matches(original, row[side + "_input_sha256"])
    assert app_cards.intact_sources(library, row)


def test_changed_staging_cannot_publish_mismatched_originals(tmp_path, pages):
    library = tmp_path / "library"

    def corrupt(loaded, swaps, mispaired):
        original = loaded[0][0].source
        assert original != pages[0]
        original.write_bytes(original.read_bytes()[:-4])
        return {}

    with pytest.raises(capture.CaptureError, match="staged original"):
        capture.import_cards([capture.CardScan(*pages)], library, "Box", on_check=corrupt)
    assert not app.read_catalogue(library)[1]
    assert not list((library / "originals").rglob("*.jpg"))
    assert not list((library / "images").rglob("*.jpg"))
