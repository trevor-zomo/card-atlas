"""Only retire a saved scan if all its original pages and current crops are accounted for."""
import shutil

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recovery must not start discovery or a scan")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


def saved_load(library, *, legacy=False, count=4, single=False):
    evidence.storage_ready(library, "Box", 0)
    folder = library / capture.FAILED_SCANS_DIR / "Box-20261228-111111-123456"
    folder.mkdir()
    if not legacy:
        settings = evidence.start_acquisition(library, folder, {
            "batch": "Box", "spool": folder.name, "load_id": "a" * 32, "request_id": "offline-request",
            "dpi": 300, "turned_sides": ["back"], "single_sided": single,
        })
    for i in range(1, count + 1):
        Image.new("RGB", (190, 266), (i * 30, 60, 90)).save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    if not legacy:
        evidence.record_transfer(library, folder, settings, sorted(folder.glob("*.tif")))
    return folder


@pytest.mark.parametrize("fault", [
    "missing", "erased", "duplicate", "crossed", "manifest", "input",
    "missing_crop", "changed_crop", "shared_crop", "replacement",
])
def test_replay_and_retirement_require_each_archived_page_once(tmp_path, fault):
    saved = saved_load(tmp_path)
    capture.import_folder(saved, tmp_path, "Box")
    catalogue = tmp_path / "cards.csv"
    columns, rows = capture.read_catalogue(catalogue)
    first, second = rows
    if fault == "missing":
        first["back_original"] = ""
    elif fault == "erased":
        first.update(back_original="", back_input_sha256="", back_file="", back_crop_sha256="")
    elif fault == "duplicate":
        first["back_original"] = first["front_original"]
        first["back_input_sha256"] = first["front_input_sha256"]
    elif fault == "crossed":
        for field in ("back_original", "back_input_sha256"):
            first[field] = second[field]
    elif fault == "manifest":
        first["manifest_sha256"] = ""
    elif fault == "input":
        first["back_input_sha256"] = ""
    elif fault == "missing_crop":
        (tmp_path / first["back_file"]).unlink()
    elif fault == "changed_crop":
        shutil.copyfile(tmp_path / first["front_file"], tmp_path / first["back_file"])
    elif fault == "shared_crop":
        first["back_file"] = second["back_file"]
        first["back_crop_sha256"] = second["back_crop_sha256"]
    else:
        # A collector deliberately replaced the back. Preserve the repair and the original transfer.
        first.update(back_original="", capture_source="photo", back_input_sha256="b" * 64)
        Image.new("RGB", (190, 266), "blue").save(tmp_path / first["back_file"])
        evidence.record_crop(tmp_path, first, "back")
    capture.write_catalogue(catalogue, columns, rows)
    edited = capture.read_catalogue(catalogue)
    before = {p: evidence.digest(p) for p in [*saved.iterdir(), *(tmp_path / "images").rglob("*.jpg")]}
    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, tmp_path, "Box")
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(tmp_path, saved)
    assert capture.read_catalogue(catalogue) == edited
    assert all(evidence.digest(p) == expected for p, expected in before.items())


def test_rotation_swap_and_exchange_keep_one_copy_of_every_page(tmp_path):
    saved = saved_load(tmp_path)
    capture.import_folder(saved, tmp_path, "Box")
    catalogue = tmp_path / "cards.csv"
    columns, rows = capture.read_catalogue(catalogue)
    a, b = rows
    capture.swap_sides(tmp_path, a)
    capture.rotate_saved(tmp_path / a["front_file"], 90)
    evidence.record_crop(tmp_path, a, "front")
    # As in a confirmed exchange, each original follows its image to the other catalogue position.
    one, two = (tmp_path / r["back_file"] for r in rows)
    first = one.read_bytes()
    one.write_bytes(two.read_bytes())
    two.write_bytes(first)
    for field in ("back_original", "back_input_sha256", "back_crop_sha256"):
        a[field], b[field] = b[field], a[field]
    capture.write_catalogue(catalogue, columns, rows)
    edited = capture.read_catalogue(catalogue)
    assert capture.import_folder(saved, tmp_path, "Box") == []
    capture.retire_saved_scan(tmp_path, saved)
    assert not saved.exists() and capture.read_catalogue(catalogue) == edited


@pytest.mark.parametrize("single", [True, False])
def test_odd_or_front_only_load_still_retires(tmp_path, single):
    saved = saved_load(tmp_path, count=3, single=single)
    assert len(capture.import_folder(saved, tmp_path, "Box")) == (3 if single else 2)
    assert capture.import_folder(saved, tmp_path, "Box") == []
    capture.retire_saved_scan(tmp_path, saved)
    assert not saved.exists()


def test_legacy_scan_needs_a_committed_catalogue_before_retirement(tmp_path):
    saved = saved_load(tmp_path, legacy=True)
    evidence.archive(saved, tmp_path, {}, capture._load_id_of(saved), retry=True)
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(tmp_path, saved)
    assert saved.is_dir() and not capture.read_catalogue(tmp_path / "cards.csv")[1]
    assert len(capture.import_folder(saved, tmp_path, "Box")) == 2
    capture.retire_saved_scan(tmp_path, saved)
    assert not saved.exists()


def test_legacy_replay_checks_the_archive_that_the_catalogue_actually_uses(tmp_path):
    original = saved_load(tmp_path)
    a, b = capture.import_folder(original, tmp_path, "Box")
    capture.retire_saved_scan(tmp_path, original)
    saved = saved_load(tmp_path, legacy=True)
    for page in saved.glob("*.tif"):
        page.rename(saved / page.name.replace("000", ""))
    assert capture.import_folder(saved, tmp_path, "Other") == []
    linked = tmp_path / b["back_original"]
    contents = linked.read_bytes()
    linked.write_bytes((tmp_path / a["back_original"]).read_bytes())
    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, tmp_path, "Other")
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(tmp_path, saved)
    assert saved.exists()
    linked.write_bytes(contents)
    capture.retire_saved_scan(tmp_path, saved)
    assert not saved.exists()
