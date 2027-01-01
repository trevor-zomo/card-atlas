"""A saved margin and today's diagnostic must describe the same TIFF."""

import json

import pytest
from PIL import Image

from card_grading import calibration, scanner_evidence
from test_calibration import page

SESSION, RUN = "a" * 32, "b" * 32


@pytest.fixture
def saved(tmp_path):
    folder = tmp_path / "calibration" / SESSION / RUN
    folder.mkdir(parents=True)
    first = page(folder / "page_0001.tif", gap=12)
    page(folder / "page_0002.tif", gap=18, seed=11)
    pages = calibration.analyse_pair(folder, 300)
    for face in pages:
        assert face["status"] == "clear"
        face.pop("fit_overhang_px")
        face.pop("shadows")
    return first, dict(session=SESSION, id=RUN, dpi=300, pages=pages)


def review(library, first, report):
    folder = first.parent
    (folder / "report.json").write_text(json.dumps(report))
    before = {p.name: scanner_evidence.digest(p) for p in folder.iterdir()}
    result = calibration.review_edges(library, SESSION, RUN)
    assert {p.name: scanner_evidence.digest(p) for p in folder.iterdir()} == before
    return result


@pytest.mark.parametrize("padding", [False, True])
def test_shorter_front_cannot_reuse_a_clear_trailing_edge(tmp_path, saved, padding):
    first, report = saved
    assert review(tmp_path, first, report)["channels"][0]["both_clear"] == 1
    with Image.open(first) as page_image:
        # The card ends at row 762. Either stop inside it or replace the missing rows with filler.
        shortened = page_image.crop((0, 0, page_image.width, 755))
        if padding:
            frame = Image.new("RGB", page_image.size, "white")
            frame.paste(shortened)
            shortened = frame
    shortened.save(first, dpi=(300, 300))
    assert review(tmp_path, first, report) is None


def test_recorded_row_count_includes_filler_and_differs_from_the_jpeg_or_paper_end(tmp_path, saved):
    first, report = saved
    width, height = report["pages"][0]["pixels"]
    report["driver"] = {"pages": [
        {"page": i, "width": width, "received_lines": height, "expected_lines": height - 18,
         "jpeg_lines": height + 2, "tiff_sha256": scanner_evidence.digest(first.parent / f"page_{i:04d}.tif")}
        for i in (1, 2)]}
    assert review(tmp_path, first, report)["channels"][0]["both_clear"] == 1
    page(first, gap=12, seed=30)  # Same margins and dimensions but a different image.
    assert review(tmp_path, first, report) is None


@pytest.mark.parametrize("change", ["paper", "count", "received", "order", "partial", "target", "frames"])
def test_inconsistent_source_or_receipt_is_not_a_completed_review(tmp_path, saved, change):
    first, report = saved
    if change == "paper":
        with Image.open(first) as image:
            clipped = image.crop((0, 0, image.width, image.height - 2))
        clipped.save(first, dpi=(300, 300))  # Even when all the missing rows were filler.
    elif change == "count":
        report["card_count"] = 10
    elif change == "received":
        report["driver"] = {"pages": [{}, {"received_lines": 762}]}
    elif change == "order":
        report["driver"] = {"pages": [{"page": 2}, {"page": 1}]}
    elif change == "partial":
        report["driver"] = {"pages": [{}]}
    elif change == "target":
        report["crop_margin_mm"] = 0
    else:
        with Image.open(first) as image:
            frame = image.copy()
        frame.save(first, dpi=(300, 300), save_all=True, append_images=[frame])
    assert review(tmp_path, first, report) is None


def test_legacy_unknown_gaps_remain_unknown(tmp_path, saved):
    first, report = saved
    for face in report["pages"]:
        face.pop("pixels")
        face["tight_mm"].pop("trailing")
        face["tight_mm"]["leading"] = round(face["tight_mm"]["leading"], 2)
        face["status"] = "unknown"
    result = review(tmp_path, first, report)
    assert all(c["leading"]["measured"] == 1 and c["both_measured"] == 0 for c in result["channels"])
    assert all("trailing" not in p["tight_mm"] for p in result["pages"])


def test_replacement_of_an_already_checked_face_cancels_the_review(tmp_path, saved, monkeypatch):
    first, report = saved
    original = calibration.feeder_diagnostics.inspect
    calls = 0

    def inspect(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            first.write_bytes(first.with_name("page_0002.tif").read_bytes())
        return original(*args)

    monkeypatch.setattr(calibration.feeder_diagnostics, "inspect", inspect)
    (first.parent / "report.json").write_text(json.dumps(report))
    assert calibration.review_edges(tmp_path, SESSION, RUN) is None
    assert calls == 2


@pytest.mark.parametrize("failure", ["wrong_stamp", "changed_gap", "different_run", "wrong_dpi", "bad_number",
                                     "short_receipt", "null_receipt", "wrong_channel", "bad_gaps", "damaged_json"])
def test_both_source_views_decline_an_inconsistent_report(tmp_path, saved, failure):
    first, report = saved
    receipt = {"page": 1, "tiff_sha256": scanner_evidence.digest(first)}
    report["driver"] = {"pages": [receipt, {"page": 2}]}
    if failure == "wrong_stamp":
        receipt["tiff_sha256"] = "1" * 64
    elif failure == "changed_gap":
        report["pages"][0]["tight_mm"]["leading"] += 1
    elif failure == "different_run":
        report["id"] = "c" * 32
    elif failure == "wrong_dpi":
        report["dpi"] = 600
    elif failure == "bad_number":
        report["pages"][0]["number"] = True
    elif failure == "short_receipt":
        report["driver"]["pages"].pop()
    elif failure == "null_receipt":
        report["driver"]["pages"][0] = None
    elif failure == "wrong_channel":
        report["driver"]["pages"][1]["page"] = 1
    elif failure == "bad_gaps":
        report["pages"][0]["tight_mm"] = []
    raw = json.dumps(report)
    if failure == "damaged_json":
        raw = raw[:-1]
    (first.parent / "report.json").write_text(raw)
    before = {p: scanner_evidence.digest(p) for p in first.parent.iterdir()}
    assert calibration.review_edges(tmp_path, SESSION, RUN) is None
    for expanded in (False, True):
        assert calibration.source_view(tmp_path, SESSION, RUN, 1, surround=expanded) is None
    assert before == {p: scanner_evidence.digest(p) for p in first.parent.iterdir()}


@pytest.mark.parametrize("changed", ["page_0001.tif", "report.json"])
def test_replacing_an_input_during_preview_cancels_the_view(tmp_path, saved, monkeypatch, changed):
    first, report = saved
    (first.parent / "report.json").write_text(json.dumps(report))
    original = calibration._source_pixels
    replacement = first.parent / "replacement"

    def replace(*args, **kwargs):
        result = original(*args, **kwargs)
        target = first.parent / changed
        replacement.write_bytes(target.read_bytes())
        replacement.replace(target)
        return result

    monkeypatch.setattr(calibration, "_source_pixels", replace)
    assert calibration.source_view(tmp_path, SESSION, RUN, 1) is None
    assert not replacement.exists()
