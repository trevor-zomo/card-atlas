"""Delayed files in external imports and interrupted acquisitions with renamed spools."""
import shutil

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Reading a saved transfer must not start discovery or a scan")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


def pages(folder):
    folder.mkdir(parents=True)
    for i in range(1, 5):
        Image.new("RGB", (190, 266), (i * 30, 60, 90)).save(folder / f"page_{i:04d}.tif", dpi=(300, 300))


@pytest.mark.parametrize("fault", ["truncated", "swapped", "incomplete"])
def test_interrupted_copy_cannot_contradict_a_renamed_spool(tmp_path, fault):
    library = tmp_path / "library"
    evidence.storage_ready(library, "Box", 0)
    saved = library / capture.FAILED_SCANS_DIR / "Box-20261228-111111-123456"
    pages(saved)
    key = "a" * 32
    # Process death before record_transfer. The surviving marker identifies the acquisition
    # even though there is no receipt yet for the final page count or file hashes.
    evidence.start_acquisition(library, saved, {
        "batch": "Box", "spool": saved.name, "load_id": key, "request_id": "offline-request",
        "dpi": 300, "turned_sides": ["back"], "single_sided": False,
    })
    moved = saved.rename(saved.with_name("Moved"))
    copy = shutil.copytree(moved, tmp_path / "copy")
    if fault == "truncated":
        for name in ("page_0003.tif", "page_0004.tif"):
            (copy / name).unlink()
    elif fault == "swapped":
        for a, b in ((2, 4), (4, 2)):
            shutil.copyfile(moved / f"page_{a:04d}.tif", copy / f"page_{b:04d}.tif")
    else:
        (moved / "unassigned.part").write_bytes(b"unknown side")

    before = {path: evidence.digest(path) for folder in (copy, moved) for path in folder.iterdir()}
    with pytest.raises(capture.CaptureError):
        capture.import_folder(copy, library, "Other")
    assert not capture.read_catalogue(library / "cards.csv")[1]
    assert not (library / evidence.ARCHIVES / key).exists()
    assert all(evidence.digest(path) == expected for path, expected in before.items())
    if fault != "incomplete":
        assert len(capture.import_folder(moved, library, "Other")) == 2
        capture.retire_saved_scan(library, moved)
        assert not moved.exists()
    assert evidence.read_object(evidence.intent_path(library, key))["received"] is None


@pytest.mark.parametrize("when", ["copy", "review", "hash"])
@pytest.mark.parametrize("fault", ["request", "jpeg", "manifest"])
def test_external_import_rechecks_all_scanner_files(tmp_path, monkeypatch, when, fault):
    source, library = tmp_path / "incoming", tmp_path / "library"
    pages(source)
    digest = evidence.digest
    changed = []

    def inject():
        if fault == "request":
            evidence.atomic_json(source / "request.json", {"card_count": 20})
        elif fault == "manifest":
            evidence.atomic_json(source / "manifest.json", {"version": 1})
        else:
            for path in source.glob("*.tif"):
                path.with_suffix(".jpg").write_bytes(b"incomplete stream")
        changed.append(True)

    def after_digest(path):
        result = digest(path)
        if path == source / "page_0003.tif":
            inject()
        return result

    def review(*args):
        if when == "review":
            inject()
        elif when == "hash":
            monkeypatch.setattr(evidence, "digest", after_digest)
        return {}

    if when == "copy":
        monkeypatch.setattr(evidence, "digest", after_digest)
    with pytest.raises(capture.CaptureError, match="changed"):
        capture.import_folder(source, library, "Box", on_check=review)
    assert changed == [True]
    if when == "copy":
        assert not list((library / evidence.ARCHIVES).iterdir())
    assert not capture.read_catalogue(library / "cards.csv")[1]
    assert not list((library / "images").rglob("*.jpg"))
    assert len(list(source.glob("*.tif"))) == 4


def test_external_import_allows_unrelated_files_during_review(tmp_path):
    source, library = tmp_path / "incoming", tmp_path / "library"
    pages(source)

    def review(*args):
        (source / "notes.txt").write_text("Operator notes")
        return {}

    assert len(capture.import_folder(source, library, "Box", on_check=review)) == 2
    assert capture.import_folder(source, library, "Box") == []
