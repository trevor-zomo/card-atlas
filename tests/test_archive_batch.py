"""Large, ordered transfers under disk and checksum faults. No scanner or discovery."""
import shutil

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import capture, scanner_evidence  # noqa: E402


def bulk_pages(folder, resolution, device, **kw):
    assert device == "offline-stub-only" and kw["operator_confirmed"] is True
    paths = []
    for i in range(1, 11):
        page = folder / f"page_{i:04d}.tif"
        Image.new("RGB", (300, 400), (i * 20, 60, 90)).save(page, dpi=(resolution, resolution))
        paths.append(page)
    return paths


@pytest.mark.parametrize("fault", ["copy", "short", "review", "after_hash", "retire", "manifest", "late_page"])
def test_checked_bulk_transfer_keeps_spool_on_failure(tmp_path, monkeypatch, fault):
    for method in ("list_scanners", "inspect_scanner", "find_scanner"):
        monkeypatch.setattr(capture, method, lambda *a: pytest.fail("Discovery forbidden"))
    monkeypatch.setattr(capture, "scan_pages", bulk_pages)
    copy, digest = shutil.copyfile, scanner_evidence.digest
    target = "page_0008.tif"

    def checked_copy(source, dest, *args, **kwargs):
        result = copy(source, dest, *args, **kwargs)
        if source.name == target and dest.parent.name.startswith(".transfer-"):
            if fault == "copy":
                raise OSError("disk full")
            if fault == "short":
                dest.write_bytes(b"partial")
        return result

    def review(*args):
        if fault == "review":
            page, = (tmp_path / scanner_evidence.ARCHIVES).glob("*/" + target)
            page.write_bytes(b"different")
        return {}

    def checked_digest(path):
        result = digest(path)
        if (path.name == target and path.parent.parent.name == "loads" and (path.parent / "manifest.json").exists()):
            if fault == "after_hash":
                path.write_bytes(b"different after digest")
            elif fault == "manifest":
                (path.parent / "manifest.json").write_text("{}")
            elif fault == "late_page":
                folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
                (folder / "page_0011.tif").write_bytes(b"late block")
        return result

    retire = capture.retire_saved_scan

    def before_removal(library, folder):
        if fault == "retire":
            page, = (library / scanner_evidence.ARCHIVES).glob("*/" + target)
            page.write_bytes(b"different before removal")
        return retire(library, folder)

    monkeypatch.setattr(shutil, "copyfile", checked_copy)
    monkeypatch.setattr(scanner_evidence, "digest", checked_digest)
    monkeypatch.setattr(capture, "retire_saved_scan", before_removal)
    with pytest.raises(capture.CaptureError, match="changed|disk full"):
        capture.scan_into_library(tmp_path, "Stack", resolution=600, device="offline-stub-only",
                                  operator_confirmed=True, request_id="offline-stub-only-" + fault, on_check=review)
    folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    receipt = scanner_evidence.read_object(folder / scanner_evidence.ACQUISITION)
    intent = scanner_evidence.read_object(scanner_evidence.intent_path(tmp_path, receipt["load_id"]))
    assert len(intent["received"]["pages"]) == 10
    assert all(digest(folder / name) == expected for name, expected in intent["received"]["files"].items())
    if fault == "late_page":
        assert (folder / "page_0011.tif").read_bytes() == b"late block"
    assert not list((tmp_path / scanner_evidence.ARCHIVES).glob(".transfer-*"))
    assert len(capture.read_catalogue(tmp_path / "cards.csv")[1]) == (5 if fault == "retire" else 0)
