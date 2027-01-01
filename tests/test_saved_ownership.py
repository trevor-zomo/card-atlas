"""Saved pages retain their acquisition identity through uploads, copies and retirement."""
import base64
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, backup, capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Only local saved files may be used here")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app, "make_server", forbidden)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)


def saved(lib, n=1, *, interrupted=False):
    batch = f"Box{n}"
    folder = lib / capture.FAILED_SCANS_DIR / f"{batch}-20261228-120000-00000{n}"
    folder.mkdir(parents=True)
    (lib / ".scan_requests/loads").mkdir(parents=True, exist_ok=True)
    meta = evidence.start_acquisition(lib, folder, {
        "batch": batch, "spool": folder.name, "load_id": str(n) * 32, "single_sided": False,
        "dpi": 300, "turned_sides": ["front"], "request_id": f"offline-load-{n}",
    })
    capture._save_failed_meta(lib, folder.name, meta)
    for i in (1, 2):
        image = Image.new("RGB", (190, 266), (80 * n, 70 * i, 120))
        image.save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    if not interrupted:
        evidence.record_transfer(lib, folder, meta, None)
    return folder


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("scan", [True, False])
def test_saved_page_cannot_be_paired_with_an_unrelated_upload(tmp_path, named, scan):
    lib = tmp_path / "library"
    folder = saved(lib)
    photo = tmp_path / "photo.png"
    Image.new("RGB", (190, 266), "ivory").save(photo)
    page = folder / "page_0001.tif"
    source = page.read_bytes()
    cards = [{"front": base64.b64encode(source).decode(), "back": base64.b64encode(photo.read_bytes()).decode()}]
    options = {"batch": "Other", "cards": cards, "upload_id": "delivery" if named else ""}
    if scan:
        options["scan_pairing"] = "named"
    api = app.CardApp(lib, "", "")
    api.start = lambda name, work, **kw: work(app.Job(name, **kw))
    with pytest.raises(capture.CaptureError, match="saved feeder pass"):
        api.upload_cards(options, scan_folder=scan)
    with pytest.raises(capture.CaptureError, match="saved feeder pass"):
        capture.import_cards([capture.CardScan(page, photo)], lib, "Other")
    assert page.read_bytes() == source and not capture.read_catalogue(lib / "cards.csv")[1]
    row, = capture.import_folder(folder, lib, "Other")
    assert row["batch"] == "Box1" and row["back_file"]


def test_interrupted_markers_cannot_trade_renamed_loads_on_a_backup(tmp_path):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    for n in (1, 2):
        folder = saved(lib, n, interrupted=True)
        folder.rename(folder.with_name(f"renamed{n}"))
    backup.back_up(lib, disk)
    copy = disk / lib.name
    one, two = sorted((copy / capture.FAILED_SCANS_DIR).iterdir())
    a, b = (folder / evidence.ACQUISITION for folder in (one, two))
    before = a.read_bytes(), b.read_bytes()
    a.write_bytes(before[1])
    b.write_bytes(before[0])
    assert all(item.get("review_required") for item in app.list_failed_scans(copy))
    for folder in (one, two):
        with pytest.raises(capture.CaptureError):
            capture.import_folder(folder, copy, "Other")
    assert not capture.read_catalogue(copy / "cards.csv")[1]
    a.write_bytes(before[0])
    b.write_bytes(before[1])
    for n, folder in enumerate((one, two), 1):
        row, = capture.import_folder(folder, copy, "Other")
        assert row["batch"] == f"Box{n}" and row["load_id"] == str(n) * 32
        capture.retire_saved_scan(copy, folder)


def test_pre_token_interruption_needs_original_spool_or_matching_archive(tmp_path):
    folder = saved(tmp_path, interrupted=True)
    intent = evidence.intent_path(tmp_path, "1" * 32)
    meta = evidence.read_object(intent)
    del meta["spool_origin"]
    evidence.atomic_json(intent, meta)
    (folder / evidence.SPOOL_ORIGIN).unlink()
    moved = folder.rename(folder.with_name("moved"))
    with pytest.raises(capture.CaptureError):
        capture.import_folder(moved, tmp_path, "Other")
    moved.rename(folder)
    row, = capture.import_folder(folder, tmp_path, "Other")
    assert row["batch"] == "Box1"
    folder.rename(moved)
    assert not capture.import_folder(moved, tmp_path, "Other")
    capture.retire_saved_scan(tmp_path, moved)


@pytest.mark.parametrize("when", ["before_discard", "at_rename", "late_page"])
def test_retirement_cannot_remove_a_replacement_or_late_page(tmp_path, monkeypatch, when):
    folder = saved(tmp_path)
    capture.import_folder(folder, tmp_path, "Other")
    confirm, rename = evidence.confirm_publication, Path.rename

    def replace():
        if when != "late_page":
            rename(folder, tmp_path / "preserved")
            folder.mkdir()
        (folder / "page_0003.tif").write_bytes(b"new arrival")

    def checked(*args):
        confirm(*args)
        if when != "at_rename":
            replace()

    def move(path, dest):
        if path == folder and when == "at_rename":
            replace()
        return rename(path, dest)

    monkeypatch.setattr(evidence, "confirm_publication", checked)
    monkeypatch.setattr(Path, "rename", move)
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(tmp_path, folder)
    assert (folder / "page_0003.tif").read_bytes() == b"new arrival"


@pytest.mark.parametrize("same_directory", [False, True])
def test_retry_cannot_retire_another_published_load_after_adding(tmp_path, monkeypatch, same_directory):
    first, second = saved(tmp_path), saved(tmp_path, 2)
    capture.import_folder(second, tmp_path, "Other")
    first = first.rename(first.with_name("renamed"))
    selected, = [item for item in app.list_failed_scans(tmp_path) if item["name"] == first.name]
    original = tmp_path / "preserved"

    def replace(*args):
        if same_directory:
            original.mkdir()
            for file in first.iterdir():
                file.rename(original / file.name)
            for file in second.iterdir():
                file.rename(first / file.name)
        else:
            first.rename(original)
            second.rename(first)

    api = app.CardApp(tmp_path, "", "")
    api.start = lambda name, work, **kw: work(app.Job(name, **kw))
    monkeypatch.setattr(api, "_added", replace)
    with pytest.raises(capture.CaptureError):
        api.retry_failed_scan(selected)
    assert all((folder / "page_0001.tif").is_file() for folder in (first, original))


def test_late_bytes_in_a_retiring_directory_remain_available_to_backup(tmp_path, monkeypatch):
    folder = saved(tmp_path)
    capture.import_folder(folder, tmp_path, "Other")
    unlink = Path.unlink

    def late(path, *args, **kw):
        if path.name == "page_0001.tif" and path.parent.name.startswith("."):
            (path.parent / "late.tif").write_bytes(b"late arrival")
        return unlink(path, *args, **kw)

    monkeypatch.setattr(Path, "unlink", late)
    with pytest.raises(capture.CaptureError, match="retained"):
        capture.retire_saved_scan(tmp_path, folder)
    extra, = (tmp_path / "originals/interrupted-removals").rglob("late.tif")
    assert extra.read_bytes() == b"late arrival"


def test_an_unconfirmed_manifest_or_direct_folder_receipt_cannot_claim_a_saved_page(tmp_path):
    lib, other, source = tmp_path / "library", tmp_path / "other", tmp_path / "incoming"
    pending = saved(lib)
    source.mkdir()
    front = source / "page_0001.tif"
    front.write_bytes((pending / front.name).read_bytes())
    back = source / "page_0002.tif"
    Image.new("RGB", (190, 266), "olive").save(back, dpi=(300, 300))
    row, = capture.import_folder(source, other, "Elsewhere")
    archive = other / evidence.ARCHIVES / row["load_id"]
    with pytest.raises(capture.CaptureError, match="saved feeder pass"):
        capture.import_folder(archive, lib, "Another")
    with pytest.raises(capture.CaptureError, match="saved feeder pass"):
        capture.import_cards([capture.CardScan(front, back)], lib, "Another",
                             receipt=capture.ImportSession(lib, "folder", source))
    assert not capture.read_catalogue(lib / "cards.csv")[1] and not list(lib.rglob("manifest.json"))
    original, = capture.import_folder(pending, lib, "Other")
    assert original["batch"] == "Box1" and original["back_file"]
