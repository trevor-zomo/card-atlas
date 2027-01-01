"""A calibration folder is a measured duplex pass, even outside the source library."""

import pytest

pytest.importorskip("cv2")

from card_grading import app_cards, calibration, capture, evidence_checks  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402
from test_calibration import page  # noqa: E402


def measured_pair(folder, *, versioned=False):
    folder.mkdir()
    pages = [page(folder / f"page_{n:04d}.tif", seed=50 + n) for n in (1, 2)]
    request = dict(session="a" * 32, id="b" * 32, captured="2026-11-15T12:00:00", device="offline:test",
                   profile="300-card", edge="A", dpi=300, flipped=False, feed="long", area_mm=[110, 100],
                   card_count=1, crop_margin_mm=capture.EXTRACT_SURROUND_MM, driver_crop_requested=False)
    if versioned:
        request["evidence_version"] = 1
    evidence.atomic_json(folder / "request.json", request)
    report = calibration.analyse_run(folder, request.copy(), pages, [])
    assert report["usable"]
    return report


def hashes(folder):
    return {p.name: evidence.digest(p) for p in folder.iterdir()}


@pytest.mark.parametrize("versioned", [False, True])
def test_calibration_import_keeps_the_inspections_and_rechecks_the_archive(tmp_path, versioned):
    source, library = tmp_path / "saved", tmp_path / "Box"
    measured_pair(source, versioned=versioned)
    original = hashes(source)
    row, = capture.import_folder(source, library, "Test")
    assert app_cards.intact_sources(library, row) and hashes(source) == original
    root = (library / row["front_original"]).parent
    assert evidence.read_object(root / "manifest.json")["files"] == original
    evidence.archive(root, tmp_path / "copy", {}).verify()
    before = evidence_checks.media_revision(library, "unchanged")
    (root / "raw_2.png").unlink()
    assert evidence_checks.media_revision(library, "unchanged") != before
    assert not app_cards.intact_sources(library, row)


def test_wrong_edge_alone_can_import_but_cannot_hide_a_pair_problem(tmp_path):
    folder = tmp_path / "saved"
    report = measured_pair(folder)
    warning = "The other edge went in first at position 1. Turn it 180° and repeat edge A."
    report.update(usable=False, issues=[warning])
    evidence.atomic_json(folder / "report.json", report)
    load = evidence.archive(folder, tmp_path / "good", {})
    load.verify()
    report["pages"][0]["pair_issue"] = "Two different cards"
    evidence.atomic_json(folder / "report.json", report)
    with pytest.raises(capture.CaptureError):
        load.verify()
    with pytest.raises(capture.CaptureError):
        evidence.archive(folder, tmp_path / "disputed", {})
    del report["pages"][0]["pair_issue"]
    report["issues"] = [warning + " Also, different cards."]
    evidence.atomic_json(folder / "report.json", report)
    with pytest.raises(capture.CaptureError):
        evidence.archive(folder, tmp_path / "ambiguous", {})


@pytest.mark.parametrize("fault", [
    "no-request", "no-report", "missing", "substituted", "staging", "pending", "mixed", "feed", "pair",
    "position", "shadow", "summary", "partial", "single",
])
def test_bad_calibration_cannot_publish_a_card_even_when_marked_usable(tmp_path, fault):
    folder, library = tmp_path / "saved", tmp_path / "Box"
    report = measured_pair(folder)
    first, second = report["pages"]
    if fault in ("no-report", "no-request", "missing"):
        (folder / {"no-report": "report.json", "no-request": "request.json", "missing": "raw_2.png"}[fault]).unlink()
    elif fault == "substituted":
        (folder / "crop_1.jpg").write_bytes((folder / "crop_2.jpg").read_bytes())
    elif fault in ("staging", "pending"):
        (folder / (".receipt-incomplete" if fault == "staging" else "pending.json")).write_text("{}")
    elif fault != "single":
        if fault == "mixed":
            first["side"] = second["side"]
        elif fault == "feed":
            first["feed"] = "short"
        elif fault == "pair":
            first["pair_issue"] = "Different cards on the two faces"
        elif fault == "position":
            first["card"] = 2
        elif fault == "shadow":
            first["shadows"] = {"trailing": {"hits": 21}}
        elif fault == "summary":
            report["summary"]["clear_cards"] = 0
        elif fault == "partial":
            first.update(corners=2, reasons={"br": "unstable", "tr": "leading_edge"})
            report["summary"] = calibration._summary(report["pages"])
        evidence.atomic_json(folder / "report.json", report)
    original = hashes(folder)
    with pytest.raises(capture.CaptureError):
        capture.import_folder(folder, library, "Test", single_sided=fault == "single")
    assert not list(library.rglob("manifest.json")) and hashes(folder) == original
