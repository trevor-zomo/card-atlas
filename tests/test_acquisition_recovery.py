"""Portable recovery must never cost the collector another feeder pass."""
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import backup, capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402


def forbidden(*args, **kwargs):
    pytest.fail("Recovery must not contact a device or start a new scan")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


def pages(folder, *args, **kwargs):
    folder.mkdir(exist_ok=True, parents=True)
    for n, color in enumerate(("#184f92", "#9f5525"), 1):
        im = Image.new("RGB", (750, 1050), "#f7f5ec")
        im.paste(color, (40, 40, 710, 860))
        im.save(folder / f"page_{n:04d}.tif", dpi=(300, 300))
    return sorted(folder.glob("*.tif"))


def pause(*args):
    raise capture.ReviewStopped("Keep these pages")


def interrupted(lib, monkeypatch, *, request="receipt-123", feeder=pages, **options):
    saved = []

    def stub(folder, *args, **kwargs):
        assert kwargs["operator_confirmed"] is True
        marker = evidence.read_object(folder / "acquisition.json")
        intent = evidence.read_object(lib / ".scan_requests/loads" / (marker["load_id"] + ".json"))
        assert marker["batch"] == intent["batch"] == "Box"
        assert "rescan_target" not in marker
        return feeder(folder, *args, **kwargs)

    with monkeypatch.context() as patch, pytest.raises(capture.ReviewStopped):
        patch.setattr(capture, "scan_pages", stub)
        capture.scan_into_library(lib, "Box", device="offline", request_id=request, operator_confirmed=True,
                                  on_saved=saved.append, on_check=pause, **options)
    name, = saved
    return lib / capture.FAILED_SCANS_DIR / name


def rows(lib):
    return capture.read_catalogue(lib / "cards.csv")[1]


def hashes(folder):
    return {p.name: evidence.digest(p) for p in folder.iterdir() if p.is_file()}


@pytest.mark.parametrize("flip,single", [(True, False), (False, False), (True, True), (False, True)])
def test_copy_first_recovers_the_same_capture_and_can_retire_a_renamed_spool(tmp_path, monkeypatch, flip, single):
    lib, direct = tmp_path / "library", tmp_path / "direct"
    options = dict(flip=flip, single_sided=single)
    with monkeypatch.context() as patch:
        patch.setattr(capture, "scan_pages", pages)
        straight = capture.scan_into_library(direct, "Box", device="stub", operator_confirmed=True, **options)
    saved = interrupted(lib, monkeypatch, request="" if single else "receipt-123", **options)
    receipt = evidence.read_object(saved / "acquisition.json")
    assert receipt["turned_sides"] == ["back" if flip else "front"] and receipt["single_sided"] is single
    archive = lib / evidence.ARCHIVES / receipt["load_id"]
    before = hashes(saved)
    copy = shutil.copytree(saved, tmp_path / "copy")
    added = capture.import_folder(copy, lib, "Other", single_sided=not single, preserve_sides=True, photo=True)
    assert len(added) == len(straight) == (2 if single else 1)
    for actual, expected in zip(added, straight, strict=True):
        assert actual["load_id"] == receipt["load_id"] and actual["batch"] == "Box"
        assert actual["card_id"] == expected["card_id"] and actual["capture_source"] == "scanner"
        for side in ("front_file", "back_file"):
            assert actual[side] == expected[side]
            if actual[side]:
                assert (lib / actual[side]).read_bytes() == (direct / expected[side]).read_bytes()
    moved = saved.rename(saved.with_name("Renamed-20261228-000000-123456"))
    for path in (moved, copy, archive, moved):
        assert capture.import_folder(path, lib, "Other") == []
    capture.retire_saved_scan(lib, moved)
    assert not moved.exists() and not (lib / capture.FAILED_META_FILE).exists()
    assert hashes(copy) == before == evidence.read_object(archive / "manifest.json")["files"]
    assert len(rows(lib)) == len(added) and len(list((lib / evidence.ARCHIVES).iterdir())) == 1


@pytest.mark.parametrize("first_retry", ["renamed", "copy", "archive", "archive_copy"])
def test_identical_confirmed_passes_keep_separate_ids_and_exact_target(tmp_path, monkeypatch, first_retry):
    lib = tmp_path / "lib"
    with monkeypatch.context() as patch:
        patch.setattr(capture, "scan_pages", pages)
        original, = capture.scan_into_library(lib, "Box", operator_confirmed=True, request_id="first-pass")
    target = {"second_look": "yes", "rescan_target": original["card_id"], "rescan_code": "known",
              "rescan_stamp": original["scanned_at"]}
    reservation = {"kind": "scan", "resolution": 300, "batch": "Box"}
    if first_retry != "renamed":
        reservation.update(rescan_target=original["card_id"], flip=True)
    receipt = evidence.reserve_request(lib, "second-pass", reservation)
    saved = interrupted(lib, monkeypatch, request="second-pass", rescan=target, flip=True, reservation=receipt)
    key = evidence.read_object(saved / "acquisition.json")["load_id"]
    archive = lib / evidence.ARCHIVES / key
    moved = saved.rename(saved.with_name("Wrong-20261228-000000"))
    paths = {"renamed": moved, "copy": shutil.copytree(moved, tmp_path / "copy"), "archive": archive,
             "archive_copy": shutil.copytree(archive, tmp_path / "archive-copy")}
    added, = capture.import_folder(paths[first_retry], lib, "Wrong")
    assert added["card_id"] == "Box-0002" and added["load_id"] == key != original["load_id"]
    assert added["source_digest"] == original["source_digest"]
    assert {k: added[k] for k in target} == target
    for source in (*paths.values(), lib / evidence.ARCHIVES / original["load_id"]):
        assert capture.import_folder(source, lib, "Other") == []
    with pytest.raises(capture.CaptureError, match="already requested"):
        capture.scan_into_library(lib, "Box", operator_confirmed=True, request_id="second-pass")
    capture.retire_saved_scan(lib, moved)
    assert not moved.exists() and len(rows(lib)) == 2
    assert {f.name for f in (lib / evidence.ARCHIVES).iterdir()} == {key, original["load_id"]}


def test_listing_and_api_use_confirmed_batch_even_after_an_invalid_folder_rename(tmp_path, monkeypatch):
    from card_grading import app
    from card_grading.app_settings import Job

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    moved = saved.rename(saved.with_name("moved without original name"))
    api = app.CardApp(lib, "", "")
    api.start = lambda name, work, **kw: work(Job(name, **kw))
    try:
        item, = app.list_failed_scans(lib)
        assert item["batch"] == "Box" and item["name"] == moved.name
        api.retry_failed_scan({"name": item["name"]})
        assert not app.list_failed_scans(lib)
        assert [r["card_id"] for r in rows(lib)] == ["Box-0001"]
    finally:
        api.close()


@pytest.mark.parametrize("both", [True, False])
def test_unassigned_fragments_are_kept_but_never_inflate_page_count(tmp_path, monkeypatch, both):
    from card_grading.app_settings import list_failed_scans

    def partial(folder, *args, **kwargs):
        if both:
            pages(folder)
            (folder / "page_0001.jpg").write_bytes(b"first")
            (folder / "page_0003.part").write_bytes(b"third")
            (folder / "page_0004.tif.part").write_bytes(b"fourth")
        (folder / "unassigned.part").write_bytes(b"ambiguous")
        raise capture.CaptureError("ambiguous channel")

    monkeypatch.setattr(capture, "scan_pages", partial)
    with pytest.raises(capture.CaptureError, match="1 unassigned fragment"):
        capture.scan_into_library(tmp_path, "Box", device="stub", operator_confirmed=True)
    item, = list_failed_scans(tmp_path)
    assert (item["pages"], item["incomplete"], item["unassigned"]) == ((4, 2, 1) if both else (0, 0, 1))
    folder = tmp_path / capture.FAILED_SCANS_DIR / item["name"]
    assert evidence.page_count(folder) == item["pages"]
    with pytest.raises(capture.CaptureError):
        capture.import_folder(folder, tmp_path, "Box")
    assert (folder / "unassigned.part").read_bytes() == b"ambiguous"
    assert not rows(tmp_path)


@pytest.mark.parametrize("fragment", ["unassigned.part", ".channel.tmp", "page_0002.tif.part"])
def test_removing_a_fragment_cannot_validate_a_failed_pair(tmp_path, monkeypatch, fragment):
    def partial(folder, *args, **kwargs):
        pages(folder)
        (folder / fragment).write_bytes(b"ambiguous")
        raise capture.CaptureError("conflicting channels")

    saved = []
    monkeypatch.setattr(capture, "scan_pages", partial)
    with pytest.raises(capture.CaptureError, match="conflicting channels"):
        capture.scan_into_library(tmp_path, "Box", device="stub", operator_confirmed=True, on_saved=saved.append)
    folder = tmp_path / capture.FAILED_SCANS_DIR / saved[0]
    copy = shutil.copytree(folder, tmp_path / "copy")
    (copy / fragment).unlink()
    with pytest.raises(capture.CaptureError, match="incomplete pages or unassigned"):
        capture.import_folder(copy, tmp_path, "Box")
    assert not rows(tmp_path) and (folder / fragment).read_bytes() == b"ambiguous"


def test_ambiguous_replay_leaves_no_unlinked_third_archive(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    monkeypatch.setattr(capture, "scan_pages", pages)
    for request in ("first-pass", "second-pass"):
        assert len(capture.scan_into_library(lib, "Box", operator_confirmed=True, request_id=request)) == 1
    before = set((lib / evidence.ARCHIVES).iterdir())
    assert len(before) == 2
    pages(tmp_path / "external")
    with pytest.raises(capture.CaptureError, match="several acquisitions"):
        capture.import_folder(tmp_path / "external", lib, "Other")
    assert set((lib / evidence.ARCHIVES).iterdir()) == before and len(rows(lib)) == 2


def test_expired_guided_step_recovers_saved_transfer_for_copy_review_only(tmp_path, monkeypatch):
    from card_grading import duplicates, rescan_center
    from card_grading.app_settings import DEFAULT_SETTINGS, ApiError

    with monkeypatch.context() as patch:
        patch.setattr(capture, "scan_pages", pages)
        original, = capture.scan_into_library(tmp_path, "Box", operator_confirmed=True, request_id="first-pass")
    cid = original["card_id"]
    target = {"second_look": "yes", "rescan_target": cid, "rescan_stamp": original["scanned_at"],
              "rescan_step": "expired", "rescan_sites": "front top-right corner"}
    saved = interrupted(tmp_path, monkeypatch, rescan=target)
    assert capture.saved_targets(tmp_path, rows(tmp_path)) == {cid}
    with pytest.raises(ApiError, match="capture for this copy"):
        rescan_center.prepare(tmp_path, dict(batch="Box", second_look=True, rescan_target=cid),
                              feeder_settings=DEFAULT_SETTINGS)
    scan, = capture.import_folder(saved, tmp_path, "Box")
    assert scan["second_look"] == duplicates.SECOND_LOOK_REVIEW and scan["rescan_target"] == cid
    assert not scan.get("rescan_step") and not scan.get("same_as") and not scan.get("rescan_sites")
    assert capture.import_folder(saved, tmp_path, "Box") == []
    capture.retire_saved_scan(tmp_path, saved)
    assert not saved.exists() and len(rows(tmp_path)) == 2
    receipt = evidence.read_object(tmp_path / evidence.ARCHIVES / scan["load_id"] / "manifest.json")
    assert all(receipt["settings"][k] == value for k, value in target.items())


def test_concurrent_copies_of_one_request_publish_once(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    copies = [shutil.copytree(saved, tmp_path / f"copy-{n}") for n in range(3)]
    with ThreadPoolExecutor(max_workers=3) as workers:
        assert sorted(workers.map(lambda folder: len(capture.import_folder(folder, lib, "Box")), copies)) == [0, 0, 1]
    assert not capture.import_folder(saved, lib, "Box")
    assert len(rows(lib)) == 1


def test_backup_of_renamed_spool_does_not_need_the_old_folder_index(tmp_path, monkeypatch):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(capture, "scan_pages", pages)
        first, = capture.scan_into_library(lib, "Box", operator_confirmed=True)
    target = {"second_look": "yes", "rescan_target": first["card_id"], "rescan_stamp": first["scanned_at"]}
    saved = interrupted(lib, monkeypatch, rescan=target, flip=True)
    moved = saved.rename(saved.with_name("Other"))
    before = hashes(moved)
    backup.back_up(lib, disk)
    restored = disk / lib.name
    copy = restored / capture.FAILED_SCANS_DIR / moved.name
    assert hashes(copy) == before and not (restored / capture.FAILED_META_FILE).exists()
    added, = capture.import_folder(copy, restored, "Other")
    assert {k: added[k] for k in target} == target
    assert added["load_id"] == evidence.read_object(copy / "acquisition.json")["load_id"] != first["load_id"]
    assert added["card_id"] == "Box-0002" and not capture.import_folder(moved, restored, "Other")
    capture.retire_saved_scan(restored, copy)
    assert not copy.exists() and len(rows(restored)) == 2
    assert hashes(moved) == before and len(rows(lib)) == 1


def test_copied_archive_can_be_retired_only_with_its_unmodified_manifest(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    key = evidence.read_object(saved / "acquisition.json")["load_id"]
    archive = lib / evidence.ARCHIVES / key
    copy = shutil.copytree(archive, saved.with_name("Archive"))
    original = hashes(archive)
    added, = capture.import_folder(copy, lib, "Other")
    assert added["load_id"] == key
    manifest = copy / "manifest.json"
    evidence.atomic_json(manifest, evidence.read_object(manifest) | {"cards": True})
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(lib, copy)
    shutil.copyfile(archive / "manifest.json", manifest)
    capture.retire_saved_scan(lib, copy)
    assert saved.is_dir() and not copy.exists() and hashes(archive) == original
    capture.retire_saved_scan(lib, saved)
    assert not saved.exists() and len(rows(lib)) == 1


@pytest.mark.parametrize("cut", ["transfer", "before", "after"])
def test_process_death_during_transfer_or_catalogue_commit_then_copy_first(tmp_path, cut):
    lib, inputs = tmp_path / "lib", tmp_path / "inputs"
    pages(inputs)
    script = """
import os, shutil, sys
from pathlib import Path
from card_grading import capture
def stub(folder, *a, **kw):
    for source in Path(sys.argv[1]).glob('*.tif'):
        shutil.copyfile(source, folder / source.name)
    if sys.argv[3] == "transfer":
        os._exit(87)
    return sorted(folder.glob('*.tif'))
write = capture.write_catalogue
def cut(*args):
    if sys.argv[3] == 'after':
        write(*args)
    os._exit(87)
capture.scan_pages = stub
capture.write_catalogue = cut
capture.scan_into_library(Path(sys.argv[2]), 'Box', device='offline', request_id='interrupted', operator_confirmed=True)
"""
    result = subprocess.run([sys.executable, "-B", "-c", script, str(inputs), str(lib), cut], timeout=25)
    assert result.returncode == 87 and len(rows(lib)) == (1 if cut == "after" else 0)
    saved, = (lib / capture.FAILED_SCANS_DIR).iterdir()
    copy = shutil.copytree(saved, tmp_path / "copy")
    key = evidence.read_object(copy / "acquisition.json")["load_id"]
    if cut == "transfer":
        assert evidence.read_object(evidence.intent_path(lib, key))["received"] is None
        (copy / "page_0002.tif").unlink()
        with pytest.raises(capture.CaptureError):
            capture.import_folder(copy, lib, "Other")
        shutil.copyfile(saved / "page_0002.tif", copy / "page_0002.tif")
    assert len(capture.import_folder(copy, lib, "Other")) == (0 if cut == "after" else 1)
    if cut == "transfer":
        assert evidence.read_object(evidence.intent_path(lib, key))["received"] is None
        assert not any((copy / name).exists() for name in ("sane.json", "request.json", "transfer.json"))
    assert not capture.import_folder(saved, lib, "Box")
    capture.retire_saved_scan(lib, saved)
    row, = rows(lib)
    assert row["card_id"] == "Box-0001" and row["load_id"] == key
    assert sorted((lib / "images").rglob("*.jpg")) == sorted(lib / row[k] for k in ("front_file", "back_file"))
    assert not list(lib.rglob("*.media.json"))


def test_conflicting_commit_receipt_cannot_be_cleared_by_retiring_or_retrying(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    copy = shutil.copytree(saved, tmp_path / "copy")
    row, = capture.import_folder(copy, lib, "Other")
    receipt = evidence.intent_path(lib, row["load_id"]).with_suffix(".media.json")
    files = {row[k]: evidence.digest(lib / row[k]) for k in ("front_file", "back_file")}
    evidence.atomic_json(receipt, {"source_digest": row["source_digest"], "files": files | {"other.jpg": "wrong"}})
    before = hashes(saved)
    with pytest.raises(capture.CaptureError, match="conflicting"):
        capture.import_folder(copy, lib, "Box")
    with pytest.raises(capture.CaptureError, match="conflicting"):
        capture.retire_saved_scan(lib, saved)
    with pytest.raises(capture.CaptureError, match="outside"):
        capture.retire_saved_scan(lib, copy)
    assert receipt.exists() and hashes(saved) == before == hashes(copy)
    evidence.atomic_json(receipt, {"source_digest": row["source_digest"], "files": files})
    capture.retire_saved_scan(lib, saved)
    assert not receipt.exists() and not saved.exists() and len(rows(lib)) == 1


@pytest.mark.parametrize("fault", [
    "missing_intent", "missing_marker", "linked_intent", "linked_marker", "unknown_version", "unknown_id",
    "path", "replace_target", "injected_target", "extra_field", "mode", "request_id", "orientation", "sidecar",
    "bad_type", "bad_json", "missing_page", "changed_page", "changed_request", "receipt_count",
    "duplicate_field", "redirected_loads", "missing_request", "removed_option", "missing_count",
    "incomplete_intent", "changed_target", "missing_order",
])
def test_unverifiable_or_conflicting_associations_cannot_publish_or_retire(tmp_path, monkeypatch, fault):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch, rescan={"second_look": "yes", "rescan_target": "Box-0007"})
    marker = saved / "acquisition.json"
    receipt = evidence.read_object(marker)
    intent = lib / ".scan_requests/loads" / (receipt["load_id"] + ".json")
    settings = evidence.read_object(intent)
    opts = {}
    if fault == "missing_intent":
        intent.unlink()
    elif fault == "missing_marker":
        marker.unlink()
    elif fault in ("linked_intent", "linked_marker"):
        path = marker if fault == "linked_marker" else intent
        path.symlink_to(path.rename(tmp_path / "elsewhere"))
    elif fault == "sidecar":
        capture._save_failed_meta(lib, saved.name, {"single_sided": True})
    elif fault == "replace_target":
        opts["rescan"] = {"second_look": "yes", "rescan_target": "Box-0009"}
    elif fault == "bad_json":
        marker.write_text('{"load_id":')
    elif fault == "duplicate_field":
        marker.write_text('{"version": 1,' + marker.read_text()[1:])
    elif fault == "redirected_loads":
        directory = intent.parent
        directory.symlink_to(directory.rename(tmp_path / "other-intents"), target_is_directory=True)
    elif fault == "missing_page":
        (saved / "page_0002.tif").unlink()
    elif fault == "changed_page":
        shutil.copyfile(saved / "page_0002.tif", saved / "page_0001.tif")
    elif fault in ("changed_request", "missing_request", "removed_option"):
        request, = (lib / ".scan_requests").glob("*.json")
        if fault == "missing_request":
            request.unlink()
        else:
            data = evidence.read_object(request) | {"batch": "Other"}
            if fault == "removed_option":
                del data["batch"]
            evidence.atomic_json(request, data)
    elif fault in ("receipt_count", "changed_target", "missing_count", "missing_order", "incomplete_intent"):
        if fault == "receipt_count":
            settings["received"]["page_count"] = 4
        elif fault == "missing_count":
            del settings["received"]["page_count"]
        elif fault == "missing_order":
            del settings["received"]["pages"]
        elif fault == "incomplete_intent":
            del settings["received"]
        else:
            settings["rescan_target"] = "Box-0009"
        evidence.atomic_json(intent, settings)
    else:
        change = {"unknown_version": {"version": 2}, "unknown_id": {"load_id": "0" * 32}, "path": {"load_id": "../x"},
                  "injected_target": {"rescan_target": "Box-0009"}, "extra_field": {"extra": 5},
                  "mode": {"single_sided": True}, "request_id": {"request_id": "other-pass"},
                  "orientation": {"turned_sides": ["back"]}, "bad_type": {"single_sided": 0}}[fault]
        evidence.atomic_json(marker, receipt | change)
    before = hashes(saved)
    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, lib, "Box", **opts)
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(lib, saved)
    assert not rows(lib) and not list((lib / "images").rglob("*.jpg"))
    assert hashes(saved) == before


def test_uncatalogued_saved_scan_cannot_be_retired_or_changed_during_review(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    before = hashes(saved)
    with pytest.raises(capture.CaptureError, match="not been added"):
        capture.retire_saved_scan(lib, saved)

    def changed(*args):
        key = evidence.read_object(saved / "acquisition.json")["load_id"]
        (lib / ".scan_requests/loads" / (key + ".json")).unlink()
        return {}

    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, lib, "Box", on_check=changed)
    assert hashes(saved) == before and not rows(lib)


@pytest.mark.parametrize("fault", ["index", "source_manifest"])
def test_changed_settings_during_archive_review_cannot_publish(tmp_path, monkeypatch, fault):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch)
    key = evidence.read_object(saved / "acquisition.json")["load_id"]
    archive = lib / evidence.ARCHIVES / key
    copy = shutil.copytree(archive, tmp_path / "copy")
    before = hashes(archive)

    def changed(*args):
        if fault == "index":
            capture._save_failed_meta(lib, saved.name, {"single_sided": True})
        else:
            manifest = copy / "manifest.json"
            evidence.atomic_json(manifest, evidence.read_object(manifest) | {"load_id": "a" * 32})
        return {}

    with pytest.raises(capture.CaptureError):
        capture.import_folder(copy, lib, "Other", on_check=changed)
    assert hashes(archive) == before and saved.is_dir() and not rows(lib)


def test_copied_spool_cannot_claim_another_library_but_complete_archive_preserves_capture_facts(tmp_path, monkeypatch):
    lib, other = tmp_path / "lib", tmp_path / "other"
    target = {"second_look": "yes", "rescan_target": "Box-0001"}
    saved = interrupted(lib, monkeypatch, rescan=target, flip=True)
    receipt = evidence.read_object(saved / "acquisition.json")
    original = lib / evidence.ARCHIVES / receipt["load_id"]
    copy = shutil.copytree(saved, tmp_path / "copy")
    with pytest.raises(capture.CaptureError, match="library"):
        capture.import_folder(copy, other, "Other", rescan=target)
    with pytest.raises(capture.CaptureError, match="confirmation"):
        capture.import_folder(original, other, "Other", rescan=target)
    assert not rows(other) and saved.exists()
    added, = capture.import_folder(original, other, "Other")
    assert added["batch"] == "Other" and added["load_id"] != receipt["load_id"]
    assert not added.get("rescan_target") and not added.get("second_look")
    restored = other / evidence.ARCHIVES / added["load_id"]
    manifest = evidence.read_object(restored / "manifest.json")
    assert manifest["settings"] == {"dpi": 300, "turned_sides": ["back"], "single_sided": False}
    assert hashes(saved) == manifest["files"]
    for folder in (restored, original):
        assert not capture.import_folder(folder, other, "Other")
    assert len(rows(other)) == 1 and not rows(lib)


def test_legacy_saved_receipt_requires_matching_intent_to_rejoin_target(tmp_path):
    lib = tmp_path / "lib"
    saved = lib / capture.FAILED_SCANS_DIR / "Box-20261227-111111-121212"
    pages(saved)
    meta = {"dpi": 300, "turned_sides": ["front"], "single_sided": False, "request_id": "old-pass",
            "second_look": "yes", "rescan_target": "Box-0002"}
    capture._save_failed_meta(lib, saved.name, meta)
    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, lib, "Box")
    key = capture._load_id_of(saved)
    intent = lib / ".scan_requests/loads" / (key + ".json")
    intent.parent.mkdir(parents=True)
    evidence.atomic_json(intent, meta | {"single_sided": True})
    with pytest.raises(capture.CaptureError):
        capture.import_folder(saved, lib, "Box")
    evidence.atomic_json(intent, meta)
    archive = evidence.archive(saved, lib, meta, key).pages[0].parent
    copy = shutil.copytree(archive, tmp_path / "legacy-copy")
    added, = capture.import_folder(copy, lib, "Box")
    assert added["rescan_target"] == "Box-0002" and added["load_id"] == key
    assert not (saved / "acquisition.json").exists()
    assert not capture.import_folder(saved, lib, "Box")
    assert not capture.import_folder(archive, lib, "Box")
    evidence.atomic_json(intent, meta | {"rescan_target": "Box-0003"})
    with pytest.raises(capture.CaptureError):
        capture.retire_saved_scan(lib, saved)
    evidence.atomic_json(intent, meta)
    capture.retire_saved_scan(lib, saved)
    assert not saved.exists() and len(rows(lib)) == 1
    restored, = capture.import_folder(copy, tmp_path / "other", "Other")
    assert restored["batch"] == "Other" and not restored.get("rescan_target") and restored["load_id"] != key


def test_saved_transfer_failing_before_archive_is_bound_to_the_received_files(tmp_path, monkeypatch):
    def lost(folder, *args, **kwargs):
        pages(folder)
        raise capture.CaptureError("scanner interrupted")

    lib = tmp_path / "lib"
    with monkeypatch.context() as patch, pytest.raises(capture.CaptureError, match="scanner interrupted"):
        patch.setattr(capture, "scan_pages", lost)
        capture.scan_into_library(lib, "Box", device="stub", operator_confirmed=True, single_sided=True)
    saved, = (lib / capture.FAILED_SCANS_DIR).iterdir()
    assert not list(lib.rglob("manifest.json"))
    copy = shutil.copytree(saved, tmp_path / "copy")
    shutil.copyfile(copy / "page_0002.tif", copy / "page_0001.tif")
    with pytest.raises(capture.CaptureError, match="changed"):
        capture.import_folder(copy, lib, "Other")
    assert not rows(lib) and not list(lib.rglob("manifest.json"))
    moved = saved.rename(saved.with_name("Other"))
    added = capture.import_folder(moved, lib, "Other")
    assert [r["card_id"] for r in added] == ["Box-0001", "Box-0002"]
    assert not any(r["back_file"] for r in added)
    capture.retire_saved_scan(lib, moved)


def test_active_pass_cannot_be_recovered_by_copying_the_folder(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    lib = tmp_path / "lib"

    def during(folder, *args, **kwargs):
        files = pages(folder)
        copy = shutil.copytree(folder, tmp_path / "copy")
        with pytest.raises(capture.CaptureError, match="in progress"):
            capture.import_folder(copy, lib, "Other")
        return files

    saved = interrupted(lib, monkeypatch, feeder=during)
    assert not rows(lib) and saved.is_dir()


@pytest.mark.parametrize("change", [{"flip": True}, {"single_sided": 0}, {"rescan_target": "Other-0001"},
                                    {"card_count": True}, {"card_count": -1},
                                    {"loose_confirmed": 1}, {"resolution": 600}, {"kind": "calibration"}])
def test_mismatched_confirmation_does_not_reach_the_feeder(tmp_path, change):
    receipt = evidence.reserve_request(tmp_path, "reserved-123", {"kind": "scan", "batch": "Box"} | change)
    with pytest.raises(capture.CaptureError, match="confirmation"):
        capture.scan_into_library(tmp_path, "Box", device="stub", operator_confirmed=True, request_id="reserved-123",
                                  reservation=receipt)
    assert not list(tmp_path.rglob("acquisition.json")) and not rows(tmp_path)


@pytest.mark.parametrize("single,declared", [(False, 2), (True, 1)])
def test_declared_count_cannot_override_actual_page_count(tmp_path, monkeypatch, single, declared):
    receipt = evidence.reserve_request(tmp_path, "declared-123", {
        "kind": "scan", "batch": "Box", "card_count": declared})
    with monkeypatch.context() as patch, pytest.raises(capture.CaptureError, match="confirmed count"):
        patch.setattr(capture, "scan_pages", pages)
        capture.scan_into_library(tmp_path, "Box", operator_confirmed=True, request_id="declared-123",
                                  single_sided=single, reservation=receipt)
    saved, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    meta = capture._load_failed_meta(tmp_path, saved)
    assert evidence.saved_inventory(tmp_path, saved, meta) == (2, 0, 0, 0 if single else 2)
    with pytest.raises(capture.CaptureError, match="confirmed count"):
        capture.import_folder(saved, tmp_path, "Other", single_sided=not single)
    assert not rows(tmp_path) and not list(tmp_path.rglob("manifest.json"))


@pytest.mark.parametrize("name", ["acquisition.json", "request.json"])
def test_changed_receipts_cannot_start_a_feeder_pass(tmp_path, name):
    def changed():
        path, = (tmp_path / capture.FAILED_SCANS_DIR).glob("*/" + name)
        evidence.atomic_json(path, evidence.read_object(path) | {"flipped": False})

    with pytest.raises(capture.CaptureError):
        capture.scan_into_library(tmp_path, "Box", device="stub", operator_confirmed=True, resolution=600,
                                  pilot_cards=1, flip=True, before_feed=changed)
    assert not list(tmp_path.rglob("*.tif")) and not rows(tmp_path)


@pytest.mark.parametrize("returned", [(0,), (1, 0), (0, 0)])
def test_scanner_count_and_order_mismatch_stays_blocked_on_retry(tmp_path, monkeypatch, returned):
    def incomplete(folder, *args, **kwargs):
        files = pages(folder)
        return [files[i] for i in returned]

    with monkeypatch.context() as patch, pytest.raises(capture.CaptureError):
        patch.setattr(capture, "scan_pages", incomplete)
        capture.scan_into_library(tmp_path, "Box", device="stub", operator_confirmed=True)
    saved, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    before = hashes(saved)
    with pytest.raises(capture.CaptureError):
        capture.import_folder(shutil.copytree(saved, tmp_path / "copy"), tmp_path, "Box")
    assert hashes(saved) == before and not rows(tmp_path) and not list(tmp_path.rglob("manifest.json"))


def pilot(folder, resolution, device, **kwargs):
    """Two generated JPEG100 test frames and a stubbed driver readback. No device or driver is opened."""
    assert resolution == 600 and kwargs["duplex"] is True and kwargs["pilot_cards"] == 1
    request = evidence.read_object(folder / "request.json")
    assert request["flipped"] is True and request["readback_required"] is True
    driver = {"backend": "epsonds-card-v1", "mode": "overscan-end", "speed": "default", "pilot_cards": 1,
              "overscan_requested": True, "advertised_modes": ["overscan-end"], "verified_dpi": 600,
              "verified_color_bits": 24, "verified_window_px": [1251, 0, 2592, 2362],
              "img_reader": "v2", "settings": {"adf-crp": 0, "adf-skew": 0, "resolution": 600,
                                               "tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100},
              "capture_options": {"detail": True, "double_feed": "default"}, "pages": []}
    for n, color in enumerate(("#22639f", "#a34d22"), 1):
        frame = Image.new("RGB", (2592, 1600), (194, 201, 207))
        frame.paste("#f8f6ee", (246, 50, 2346, 1550))
        frame.paste(color, (320, 120, 2240, 1490))
        jpeg = folder / f"page_{n:04d}.jpg"
        tiff = jpeg.with_suffix(".tif")
        frame.save(jpeg, quality=100)
        with Image.open(jpeg) as decoded:
            decoded.save(tiff, dpi=(600, 600), compression="tiff_lzw")
        driver["pages"].append({"page": n, "side": "front" if n == 1 else "back", "transfer": "JPEG",
                                "bytes": jpeg.stat().st_size, "width": 2592, "expected_lines": 1600,
                                "received_lines": 1600, "jpeg_table_match": 100, "sha256": evidence.digest(jpeg),
                                "tiff_sha256": evidence.digest(tiff)})
    evidence.atomic_json(folder / "sane.json", driver)
    return sorted(folder.glob("*.tif"))


def test_pilot_request_and_original_readback_remain_mandatory_after_copy(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    saved = interrupted(lib, monkeypatch, feeder=pilot, resolution=600, pilot_cards=1, flip=True)
    copy = shutil.copytree(saved, tmp_path / "copy")
    request, driver = copy / "request.json", copy / "sane.json"
    before = hashes(copy)
    for path, fields in ((request, {"flipped": False}), (request, {"flipped": 1}), (request, {"card_count": 3}),
                         (request, {"readback_required": False}), (request, {"dpi": 300}),
                         (driver, {"verified_dpi": 300}), (driver, {"pilot_cards": True}),
                         (request, None), (driver, None)):
        if fields is None:
            path.unlink()
        else:
            evidence.atomic_json(path, evidence.read_object(path) | fields)
        with pytest.raises(capture.CaptureError):
            capture.import_folder(copy, lib, "Box")
        assert not rows(lib)
        shutil.copyfile(saved / path.name, path)
    added, = capture.import_folder(copy, lib, "Box")
    assert added["dpi"] == 600 and added["back_file"] and not capture.import_folder(saved, lib, "Box")
    archive = lib / evidence.ARCHIVES / added["load_id"]
    manifest = evidence.read_object(archive / "manifest.json")
    assert manifest["settings"]["pilot_cards"] == 1 and manifest["settings"]["turned_sides"] == ["back"]
    assert manifest["files"] == before == hashes(saved) == hashes(copy)
    assert evidence.intact_pages(lib, added["load_id"], added, set(manifest["pages"]))


def test_pre_portable_pilot_keeps_its_recorded_orientation_without_minting_an_acquisition(tmp_path):
    folder, lib = tmp_path / "legacy", tmp_path / "lib"
    folder.mkdir()
    request = evidence.pilot_request({"pilot_cards": 1, "turned_sides": ["back"]})
    evidence.atomic_json(folder / "request.json", request)
    pilot(folder, 600, "offline", duplex=True, pilot_cards=1)
    before = hashes(folder)
    added, = capture.import_folder(folder, lib, "Legacy")
    archive = lib / evidence.ARCHIVES / added["load_id"]
    record = evidence.read_object(archive / "manifest.json")
    assert record["settings"]["turned_sides"] == ["back"]
    assert record["files"] == before and hashes(folder) == before
    assert not list(tmp_path.rglob("acquisition.json")) and not capture.import_folder(archive, lib, "Other")


@pytest.mark.parametrize("names", [
    ("A.jpg", "A.tif", "A_b.jpg"),
    ("A.jpg", "A_b.jpg", "A_b.tif"),
    ("A.jpg", "A.tif", "A_b.jpg", "A_b.tif"),
    ("A.jpg", "a_A.tif", "A_a.jpg", "a_b.jpg"),
    ("A.jpg", "a_b.jpg", "a_b_b.jpg"),
    ("A.jpg", "A_b.jpg", "B_a.jpg", "B_b.jpg"),
    ("A.jpg", "A_b.jpg", "B_front.jpg", "B_back.jpg"),
    ("A_front.jpg", "A_back.jpg", "B_front.jpg", "B_back.jpg", "C1.jpg", "C2.jpg"),
    ("A_front.jpg", "A_front.tif", "A_back.jpg"),
    ("A_front.jpg", "B_back.jpg"),
    ("A_front.jpg", "A_back.jpg", "B_front.jpg", "C_back.jpg"),
    ("scan_1_front.jpg", "scan_4_back.jpg"),
    ("scan_1_front.jpg", "scan_2_back.jpg", "scan_3_back.jpg", "scan_4_front.jpg"),
    ("page-0001.tif", "page-0004.tif"),
    ("page-0001.jpg", "page_0002.jpg"),
    ("page-0001.jpg", "page-0002.jpg", "A.jpg", "A_B.JPG"),
])
def test_ambiguous_names_never_reuse_ignore_or_cross_pair_a_file(tmp_path, names):
    folder, lib = tmp_path / "input", tmp_path / "lib"
    folder.mkdir()
    for n, name in enumerate(names):
        Image.new("RGB", (160, 224), (30 * n, 90, 70)).save(folder / name)
    before = hashes(folder)
    with pytest.raises(capture.CaptureError):
        capture.pair_scans(list(folder.iterdir()))
    with pytest.raises(capture.CaptureError):
        capture.pair_scans(list(folder.iterdir()), single_sided=True)
    with pytest.raises(capture.CaptureError):
        capture.import_folder(folder, lib, "Box")
    assert hashes(folder) == before and not rows(lib)
    assert not list(lib.rglob("*.jpg")) and not list(lib.rglob("manifest.json"))


@pytest.mark.parametrize("single", [True, False])
def test_casefolded_fastfoto_pairs_use_each_original_once(tmp_path, single):
    names = ["A.JPG", "a_A.JPG", "A_B.JPG", "b.tif", "B_b.jpeg", "B_A.jpg", "Unpaired.jpg"]
    pairs = capture.pair_scans([Path(name) for name in reversed(names)], single_sided=single)
    assert [(p.front.name, p.back.name if p.back else None) for p in pairs] == [
        ("A.JPG", None if single else "A_B.JPG"), ("b.tif", None if single else "B_b.jpeg"), ("Unpaired.jpg", None)]
    folder, lib = tmp_path / "input", tmp_path / "lib"
    folder.mkdir()
    for n, name in enumerate(names):
        Image.new("RGB", (750, 1050), (30 * n, 90, 70)).save(folder / name, dpi=(300, 300))
    before = hashes(folder)
    added = capture.import_folder(folder, lib, "Box", single_sided=single)
    assert len(added) == 3 and [bool(r["back_file"]) for r in added] == [not single, not single, False]
    assert {r[k] for r in added for k in ("front_input_sha256", "back_input_sha256") if r.get(k)} == {
        before[p.name] for pair in pairs for p in (pair.front, pair.back) if p}
    assert before == hashes(folder) and not list(lib.rglob("acquisition.json"))


@pytest.mark.parametrize("fragment", [False, True])
def test_backup_before_the_first_catalogue_preserves_a_stopped_load(tmp_path, monkeypatch, fragment):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()

    def jam(folder, *args, **kwargs):
        pages(folder)
        if fragment:
            (folder / "page_0003.raw.part").write_bytes(b"unfinished")
        raise capture.CaptureError("Paper jam")

    monkeypatch.setattr(capture, "scan_pages", jam)
    with pytest.raises(capture.CaptureError, match="Paper jam"):
        capture.scan_into_library(lib, "Box", operator_confirmed=True, request_id="first-jam")
    monkeypatch.setattr(capture, "scan_pages", forbidden)
    saved, = (lib / capture.FAILED_SCANS_DIR).iterdir()
    before = hashes(saved)
    restored = disk / lib.name
    copy = restored / saved.relative_to(lib)
    for _ in range(2):
        backup.back_up(lib, disk)
        assert not capture.catalogue_exists(lib) and not rows(restored)
        assert hashes(copy) == hashes(saved) == before
    if fragment:
        with pytest.raises(capture.CaptureError, match="Incomplete"):
            capture.import_folder(copy, restored, "Other")
        assert hashes(copy) == before and not rows(restored)
    else:
        row, = capture.import_folder(copy, restored, "Other")
        assert row["card_id"] == "Box-0001"
        assert row["load_id"] == evidence.read_object(copy / "acquisition.json")["load_id"]
        assert not capture.import_folder(copy, restored, "Other")
        capture.retire_saved_scan(restored, copy)
        assert not copy.exists() and hashes(saved) == before


def test_no_catalogue_backup_excludes_a_live_spool(tmp_path):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    active = lib / capture.FAILED_SCANS_DIR / "Box-20261228-010101"
    pages(active)
    with capture._running_scan(active), pytest.raises(backup.BackupError, match="no catalogue"):
        backup.back_up(lib, disk)
    assert not capture.catalogue_exists(lib) and not list(disk.rglob("page_*"))


@pytest.mark.parametrize("fragment", [False, True])
def test_tiff_copy_cannot_steal_an_unpublished_pass(tmp_path, monkeypatch, fragment):
    lib, external = tmp_path / "library", tmp_path / "tiffs"

    def jam(folder, *args, **kwargs):
        pages(folder)
        if fragment:
            (folder / "page_0003.raw.part").write_bytes(b"partial")
        raise capture.CaptureError("Paper jam")

    monkeypatch.setattr(capture, "scan_pages", jam)
    with pytest.raises(capture.CaptureError, match="Paper jam"):
        capture.scan_into_library(lib, "Box", request_id="save-first", operator_confirmed=True, flip=True)
    saved, = (lib / capture.FAILED_SCANS_DIR).iterdir()
    before = hashes(saved)
    external.mkdir()
    for path in saved.glob("*.tif"):
        shutil.copyfile(path, external / path.name)
    for _ in range(2):
        with pytest.raises(capture.CaptureError, match="saved feeder pass"):
            capture.import_folder(external, lib, "Other", single_sided=True)
        assert not rows(lib) and not list((lib / evidence.ARCHIVES).iterdir())
        assert hashes(saved) == before
    if not fragment:
        first, = capture.import_folder(saved, lib, "Other")
        assert first["card_id"] == "Box-0001"
        assert first["load_id"] == evidence.read_object(saved / "acquisition.json")["load_id"]
        capture.retire_saved_scan(lib, saved)
        assert not capture.import_folder(external, lib, "Other")
        monkeypatch.setattr(capture, "scan_pages", pages)
        second, = capture.scan_into_library(lib, "Box", operator_confirmed=True, request_id="fresh-pass")
        assert first["load_id"] != second["load_id"] and second["card_id"] == "Box-0002"
        assert len(rows(lib)) == 2


@pytest.mark.parametrize("numbered", [False, True])
def test_appended_folder_cannot_duplicate_an_unacknowledged_load(tmp_path, numbered):
    lib, source = tmp_path / "library", tmp_path / "incoming"
    source.mkdir()

    def more(start):
        for index in (start, start + 1):
            path = source / (f"page_{index:04d}.tif" if numbered else f"scan_{index:04d}.png")
            Image.new("RGB", (190, 266), (index * 30, 80, 120)).save(path, dpi=(300, 300))

    more(1)
    more(3)
    receipt = capture.ImportSession(lib, "folder", source, activity=True)
    first = capture.import_folder(source, lib, "Box", receipt=receipt)
    assert len(first) == 2
    archives = set(lib.rglob("manifest.json"))
    more(5)
    for _ in range(2):
        with pytest.raises(capture.CaptureError, match="changed after an interrupted import"):
            capture.import_folder(source, lib, "Box")
        assert len(rows(lib)) == 2 and set(lib.rglob("manifest.json")) == archives

    # The operator separates the new pair and acknowledges the original delivery.
    later = tmp_path / "later"
    later.mkdir()
    for index, path in enumerate(sorted(source.iterdir())[4:], 1):
        path.rename(later / (f"page_{index:04d}.tif" if numbered else f"scan_{index:04d}.png"))
    assert not capture.import_folder(source, lib, "Box")
    third, = capture.import_folder(later, lib, "Box")
    assert third["card_id"] == "Box-0003" and len(rows(lib)) == 3
    if not numbered:
        assert len(capture.import_folder(source, lib, "Box")) == 2  # an intentional new import
    assert not capture.catalogue_store.review_data(lib, "SELECT slot FROM import_publications")


@pytest.mark.parametrize("fault,counts", [
    ("stopped", (3, 0, 0)), ("truncated", (3, 1, 0)), ("gap", (3, 0, 1)), ("lost_last", (2, 0, 1)),
    ("lost_tiff", (3, 1, 0)),
])
def test_saved_counts_distinguish_missing_and_incomplete_pages(tmp_path, monkeypatch, fault, counts):
    from card_grading.app_settings import list_failed_scans

    lib = tmp_path / "library"

    def jam(folder, *args, **kwargs):
        pages(folder)
        number = 4 if fault == "gap" else 3
        Image.new("RGB", (190, 266), "#723120").save(folder / f"page_{number:04d}.tif", dpi=(300, 300))
        raise capture.CaptureError("Paper jam")

    monkeypatch.setattr(capture, "scan_pages", jam)
    with pytest.raises(capture.CaptureError, match="Paper jam"):
        capture.scan_into_library(lib, "Box", request_id="stopped-first", operator_confirmed=True)
    monkeypatch.setattr(capture, "scan_pages", forbidden)
    item, = list_failed_scans(lib)
    assert item["pages"] == 3 and not item.get("incomplete")
    folder = lib / capture.FAILED_SCANS_DIR / item["name"]
    last = folder / "page_0003.tif"
    if fault == "truncated":
        last.write_bytes(last.read_bytes()[:-3000])
    elif fault == "lost_last":
        last.unlink()
    elif fault == "lost_tiff":
        last.rename(last.with_suffix(".jpg"))
    before = hashes(folder)
    for _ in range(2):
        item, = list_failed_scans(lib)
        assert (item["pages"], item.get("incomplete", 0), item.get("missing", 0)) == counts
    if fault == "stopped":
        first, last = capture.import_folder(folder, lib, "Other")
        assert first["back_file"] and not last["back_file"] and last["status"] == "needs_review"
        assert not capture.import_folder(folder, lib, "Other")
        capture.retire_saved_scan(lib, folder)
        assert not list_failed_scans(lib) and len(rows(lib)) == 2
    else:
        with pytest.raises(capture.CaptureError):
            capture.import_folder(folder, lib, "Other")
        assert hashes(folder) == before and not rows(lib)


def test_empty_catalogue_backup_stays_with_the_original_library(tmp_path, monkeypatch):
    one, two, disk = tmp_path / "first/library", tmp_path / "second/library", tmp_path / "disk"
    disk.mkdir()
    first = interrupted(one, monkeypatch, request="first-jam")
    interrupted(two, monkeypatch, request="second-jam")
    backup.back_up(one, disk)
    copy = disk / one.name / first.relative_to(one)
    before = hashes(copy)
    with pytest.raises(backup.BackupError, match="another library"):
        backup.back_up(two, disk)
    assert hashes(copy) == before and not rows(disk / one.name)
    assert len(capture.import_folder(first, one, "Box")) == 1
    capture.retire_saved_scan(one, first)
    backup.back_up(one, disk)
    assert not copy.exists() and len(rows(disk / one.name)) == 1


def test_renamed_tiff_copy_cannot_bypass_a_stopped_load(tmp_path, monkeypatch):
    lib, source = tmp_path / "library", tmp_path / "incoming"
    saved = interrupted(lib, monkeypatch)
    before = hashes(saved)
    source.mkdir()
    for i, path in enumerate(sorted(saved.glob("*.tif")), 1):
        shutil.copyfile(path, source / f"scan_{i:04d}.tif")
    with pytest.raises(capture.CaptureError, match="saved feeder pass"):
        capture.import_folder(source, lib, "Other")
    assert hashes(saved) == before and not rows(lib)
    assert len(capture.import_folder(saved, lib, "Box")) == 1


@pytest.mark.parametrize("move", ["plain", "numbered", "renamed", "lost_index", "same_bytes"])
def test_lost_marker_does_not_turn_a_saved_acquisition_into_another_load(tmp_path, monkeypatch, move):
    lib = tmp_path / "library"
    if move == "same_bytes":
        earlier = tmp_path / "earlier"
        pages(earlier)
        assert len(capture.import_folder(earlier, lib, "Earlier")) == 1
    saved = interrupted(lib, monkeypatch, flip=True)
    key = evidence.read_object(saved / "acquisition.json")["load_id"]
    marker = (saved / "acquisition.json").read_bytes()
    (saved / "acquisition.json").unlink()
    if move in ("plain", "numbered"):
        source = tmp_path / "incoming"
        source.mkdir()
        for i, path in enumerate(sorted(saved.glob("*.tif")), 1):
            shutil.copyfile(path, source / (path.name if move == "numbered" else f"file_{i:04d}.tif"))
    elif move == "lost_index":
        (lib / capture.FAILED_META_FILE).unlink()
        source = saved
    else:
        source = saved = saved.rename(saved.with_name("renamed"))
    before = hashes(saved)
    archives = set(lib.rglob("manifest.json"))
    for _ in range(2):
        with pytest.raises(capture.CaptureError, match="saved feeder pass"):
            capture.import_folder(source, lib, "Other")
    assert len(rows(lib)) == int(move == "same_bytes")
    assert hashes(saved) == before and set(lib.rglob("manifest.json")) == archives
    (saved / "acquisition.json").write_bytes(marker)
    row, = capture.import_folder(saved, lib, "Box")
    assert row["load_id"] == key and row["batch"] == "Box"
    assert not capture.import_folder(saved, lib, "Box")


@pytest.mark.parametrize("arguments", [
    ["--library", "", "--batch", "Box"], ["-l", "lib", "-b", "Box", "--from_folder", " "],
    ["-l", "lib", "--library=other", "-b", "Box"], ["-l", "lib", "-bBox", "--batch", "Wrong"],
    ["-l", "lib", "-b", "Box", "--from_folder", "source", "--from_folder=other"],
    ["-l", "lib", "-b", "Box", "--device", ""],
    ["-l", "lib", "-b", "Box", "--device", "first", "--device=second"],
    ["-l", "lib", "-b", "Box", "--resolution", "300", "--resolution=600"],
    ["-l", "lib", "-b", "Box", "--scan_area", "110", "100", "--scan_area", "100", "90"],
])
def test_cli_rejects_ambiguous_load_before_scanning_or_importing(tmp_path, monkeypatch, arguments):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(capture, "scan_into_library", forbidden)
    monkeypatch.setattr(capture, "import_folder", forbidden)
    with pytest.raises(SystemExit) as error:
        capture.main(["--confirm-loose", *arguments])
    assert error.value.code == 2 and not list(tmp_path.iterdir())


def test_cli_reports_original_batch_when_recovering_a_saved_load(tmp_path, monkeypatch, capsys):
    library = tmp_path / "lib"
    saved = interrupted(library, monkeypatch)
    monkeypatch.setattr(capture, "scan_into_library", forbidden)
    capture.main(["-l", str(library), "-b", "Other", "--from_folder", str(saved)])
    row, = rows(library)
    assert row["batch"] == "Box" and "added to batch Box:" in capsys.readouterr().out
