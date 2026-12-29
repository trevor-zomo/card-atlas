"""Receipt-only review of synthetic saved pilot folders. No acquisition, publication or service."""
import json
import shutil
import urllib.error
import urllib.request
from unittest.mock import Mock

import pytest
from PIL import Image

from card_grading import capture, card_driver, strict_jpeg
from card_grading import scanner_evidence as evidence
from card_grading.recovery_inventory import inspect_saved_pilot
from card_grading.scanner_guard import CaptureError


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Only saved files can be read during recovery review")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner", "import_cards", "import_folder",
                 "discard_saved_scan", "retire_saved_scan", "set_aside_saved_scan", "restore_saved_scan"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(evidence, "archive", forbidden)


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pilot")
    records = []
    for number in range(1, 7):
        jpeg = folder / f"page_{number:04d}.jpg"
        tif = jpeg.with_suffix(".tif")
        Image.new("RGB", (2592, 256), (number * 40, 72, 121)).save(jpeg, quality=100, subsampling=1)
        with Image.open(jpeg) as raw:
            raw.save(tif, compression="tiff_lzw", dpi=(600, 600))
        records.append(dict(page=number, side="front" if number % 2 else "back", transfer="JPEG", width=2592,
                            expected_lines=256, received_lines=256, jpeg_lines=256, jpeg_table_match=100,
                            bytes=jpeg.stat().st_size, sha256=evidence.digest(jpeg), tiff_sha256=evidence.digest(tif)))
    evidence.atomic_json(folder / "sane.json", {
        "backend": "epsonds-card-v1", "mode": "overscan-end", "speed": "default", "pilot_cards": 3,
        "verified_window_px": list(card_driver.PILOT_WINDOW), "verified_dpi": 600, "verified_color_bits": 24,
        "settings": {"adf-crp": 0, "adf-skew": 0, "resolution": 600, "tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100},
        "img_reader": "v2", "overscan_requested": True, "advertised_modes": ["overscan-end"],
        **card_driver.Options(detail=True).fields(), "pages": records,
    })
    return folder


@pytest.fixture
def pilot(tmp_path, images):
    folder = tmp_path / capture.FAILED_SCANS_DIR / "Review-20261228-120000-000001"
    shutil.copytree(images, folder)
    (tmp_path / ".scan_requests/loads").mkdir(parents=True)
    meta = evidence.start_acquisition(tmp_path, folder, {
        "batch": "Review", "spool": folder.name, "load_id": "a" * 32, "single_sided": False,
        "dpi": 600, "turned_sides": ["back"], "pilot_cards": 3, "request_id": "test-recovery",
    })
    evidence.atomic_json(folder / "request.json", evidence.pilot_request(meta))
    return folder, meta


def _snapshot(root):
    return {p: (evidence.file_stamp(p), evidence.digest(p)) for p in root.rglob("*") if p.is_file()}


def _pages(result):
    return [page for pair in result["positions"] for page in pair["pages"]]


def _stopped(library, pilot):
    folder, meta = pilot
    for page in folder.glob("page_000[56].*"):
        page.unlink()
    driver = evidence.read_object(folder / "sane.json")
    evidence.atomic_json(folder / "sane.json", driver | {"pages": driver["pages"][:4]})
    evidence.record_transfer(library, folder, meta, sorted(folder.glob("*.tif")))
    return {"name": folder.name, "load_id": meta["load_id"]}


def _request(server, action="", body=None, source=None):
    headers = {"Content-Type": "application/json"}
    if source:
        headers["X-Card-Library"] = source
    request = urllib.request.Request(server + "/api/failed_scans" + action,
                                     None if body is None else json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def test_saved_inspection_is_read_only_and_bound_to_the_interrupted_load(tmp_path, pilot, serve_library):
    from card_grading import dashboard

    selected = _stopped(tmp_path, pilot)
    with serve_library(tmp_path, url="", grader_url="") as (api, url):
        status, (saved,) = _request(url)
        assert status == 200 and saved["review_load_id"] == selected["load_id"]
        assert "revision" not in saved and saved["pages"] == 4 and saved["missing"] == 2
        before = _snapshot(pilot[0]), _snapshot(tmp_path / ".scan_requests")
        source = dashboard.source(tmp_path)["key"]
        status, report = _request(url, "/inspect", selected, source)
        assert status == 200 and report == selected | inspect_saved_pilot(tmp_path, selected["name"])
        assert report["verified_positions"] == [1, 2] and report["review_only"] and "revision" not in report
        assert all(_request(url, "/inspect", selected | bad)[0] in (400, 409) for bad in (
            {"load_id": "b" * 32}, {"name": ".."}, {"name": None}, {"load_id": False}, {"library_key": "stale"}))
        assert _request(url, "/inspect", selected, "wrong-library")[0] == 409
        for action in ("/retry", "/delete"):
            assert _request(url, action, selected)[0] in (400, 409)
        assert before == (_snapshot(pilot[0]), _snapshot(tmp_path / ".scan_requests"))
        assert _request(url) == (200, [saved]) and not api.running("scan")


@pytest.mark.parametrize("change", ["session", "source", "parallel", "changed", "exception"])
def test_inspection_ignores_a_stale_selection_and_cannot_start_a_job(tmp_path, pilot, monkeypatch, change):
    from card_grading import app, dashboard, recovery_inventory

    selected = _stopped(tmp_path, pilot)
    api = app.CardApp(tmp_path, url="", grader_url="")
    running = api.running
    try:
        def raced(*args, **kwargs):
            if change == "session":
                monkeypatch.setattr(api, "running", lambda lane: True)
            elif change == "source":
                monkeypatch.setattr(dashboard, "source", lambda _: {"key": "different"})
            elif change == "parallel":
                return api.inspect_failed_scan(selected)
            elif change == "changed":
                pilot[0].rename(pilot[0].with_name("moved"))
            else:
                raise OSError("receipt missing")
            return {"review_only": True}

        monkeypatch.setattr(recovery_inventory, "inspect_saved_pilot", raced)
        with pytest.raises(app.ApiError) as exc:
            api.inspect_failed_scan(selected)
        assert exc.value.status == 409 and not api._inspection_lock.locked()
    finally:
        monkeypatch.setattr(api, "running", running)
        api.close()


def test_complete_load_has_no_interruption_review_action(tmp_path, pilot):
    from card_grading import app

    folder, meta = pilot
    evidence.record_transfer(tmp_path, folder, meta, sorted(folder.glob("*.tif")))
    api = app.CardApp(tmp_path, url="", grader_url="")
    try:
        item, = app.list_failed_scans(tmp_path)
        assert item["revision"] and "review_load_id" not in item
        with pytest.raises(app.ApiError):
            api.inspect_failed_scan({"name": folder.name, "load_id": meta["load_id"]})
    finally:
        api.close()


@pytest.mark.parametrize("back_first", [False, True])
def test_exact_ordinals_fragments_and_unfinished_pair_never_change_a_saved_load(tmp_path, pilot, back_first):
    folder, meta = pilot
    report = evidence.read_object(folder / "sane.json")
    report["pages"] = report["pages"][:2] + ([None, report["pages"][3]] if back_first else [])
    evidence.atomic_json(folder / "sane.json", report)
    for number in (3, 4, 5, 6):
        if back_first and number == 4:
            continue
        (folder / f"page_{number:04d}.jpg").unlink()
        (folder / f"page_{number:04d}.tif").unlink()
        if number in (3, 4):
            (folder / f"page_{number:04d}.part").write_bytes(b"unfinished")
    (folder / "unassigned.part").write_bytes(b"unknown")
    evidence.record_transfer(tmp_path, folder, meta, None)
    before = _snapshot(tmp_path)
    result = inspect_saved_pilot(tmp_path, folder.name)
    assert _snapshot(tmp_path) == before
    assert result["verified_positions"] == [1] and result["verified_prefix"] == 1 and result["unassigned"] == 1
    pages = _pages(result)
    assert [p["page"] for p in pages] == [1, 2, 3, 4, 5, 6]
    assert [p["status"] for p in pages] == [
        "verified", "verified", "partial", "blocked" if back_first else "partial", "missing", "missing"]
    assert [p.get("channel") for p in pages] == ["front", "back", None, None, None, None]
    assert result["review_only"] and "revision" not in result and str(tmp_path) not in json.dumps(result)
    with pytest.raises(CaptureError):
        evidence.saved_revision(tmp_path, folder, meta)


@pytest.mark.parametrize("fault", ["tiff", "decoder", "label", "number", "checksum", "missing", "incomplete"])
def test_failed_middle_position_has_no_channel_and_cannot_shift_the_last_pair(tmp_path, pilot, fault):
    folder, meta = pilot
    report = evidence.read_object(folder / "sane.json")
    info = report["pages"][2]
    jpeg, tiff = folder / "page_0003.jpg", folder / "page_0003.tif"
    if fault == "tiff":
        shutil.copyfile(folder / "page_0002.tif", tiff)
        info["tiff_sha256"] = evidence.digest(tiff)
    if fault == "decoder":
        data = jpeg.read_bytes()
        jpeg.write_bytes(data[:-1024] + data[-2:])
        info.update(sha256=evidence.digest(jpeg), bytes=jpeg.stat().st_size)
    if fault == "label":
        info["side"] = "back"
    if fault == "number":
        info["page"] = 1
    if fault in ("missing", "incomplete"):
        tiff.unlink()
    if fault == "missing":
        jpeg.unlink()
    evidence.atomic_json(folder / "sane.json", report)
    evidence.record_transfer(tmp_path, folder, meta, None)
    if fault == "checksum":
        jpeg.write_bytes(b"replacement")
    result = inspect_saved_pilot(tmp_path, folder.name)
    assert result["verified_positions"] == [1, 3] and result["verified_prefix"] == 1
    pages = _pages(result)
    assert pages[2]["status"] == ("missing" if fault == "missing" else "failed")
    assert pages[3]["status"] == "blocked"
    assert "channel" not in pages[2] and "channel" not in pages[3]
    if fault == "decoder":
        assert "corrupt FF-680W JPEG" in pages[2]["reason"]


@pytest.mark.parametrize("fault", ["unsealed", "changed", "shift", "request", "count", "order", "no_decoder"])
def test_require_independent_receipts_and_the_real_pilot_checks(tmp_path, pilot, monkeypatch, fault):
    folder, meta = pilot
    driver = evidence.read_object(folder / "sane.json")
    if fault == "shift":
        driver["verified_window_px"][0] += 1
    if fault == "count":
        driver["pilot_cards"] = 1
    if fault == "request":
        evidence.atomic_json(folder / "request.json", evidence.pilot_request(meta) | {"flipped": False})
    evidence.atomic_json(folder / "sane.json", driver)
    if fault != "unsealed":
        ordered = sorted(folder.glob("*.tif"), reverse=True) if fault == "order" else None
        evidence.record_transfer(tmp_path, folder, meta, ordered)
    if fault == "changed":
        evidence.atomic_json(folder / evidence.SPOOL_ORIGIN, {"token": "0" * 32})
    if fault == "no_decoder":
        monkeypatch.setattr(strict_jpeg, "decoder", Mock(side_effect=strict_jpeg.Unavailable("No decoder")))
    result = inspect_saved_pilot(tmp_path, folder.name)
    assert result["verified_positions"] == [] and result["verified_prefix"] == 0
    assert all(p["status"] == "blocked" and "channel" not in p and p["reason"] for p in _pages(result))


@pytest.mark.parametrize("name", ["", "../elsewhere", "/outside", "sub/folder", ".retiring", "x\\y", None])
def test_never_inspect_arbitrary_paths(tmp_path, name):
    with pytest.raises(CaptureError):
        inspect_saved_pilot(tmp_path, name)


@pytest.mark.parametrize("extra", ["page_01.jpg", "page_0000.tif", "page_0007.jpg", "other.part", "link", "active"])
def test_never_inspect_live_ambiguous_or_redirected_files(tmp_path, pilot, monkeypatch, extra):
    folder, meta = pilot
    evidence.record_transfer(tmp_path, folder, meta, None)
    monkeypatch.setattr(evidence, "_check_pair", lambda *a, **kw: pytest.fail("Must reject before decoding"))
    if extra == "active":
        with capture._running_scan(folder), pytest.raises(CaptureError):
            inspect_saved_pilot(tmp_path, folder.name)
        return
    if extra == "link":
        page = folder / "page_0001.tif"
        page.unlink()
        page.symlink_to(folder / "page_0002.tif")
    else:
        (folder / extra).touch()
    with pytest.raises(CaptureError):
        inspect_saved_pilot(tmp_path, folder.name)


@pytest.mark.parametrize("changed", ["intent", "late_page", "replace"])
def test_no_stale_result_if_a_file_or_its_receipt_changes_during_review(tmp_path, pilot, monkeypatch, changed):
    folder, meta = pilot
    evidence.record_transfer(tmp_path, folder, meta, None)
    check = evidence._check_pair

    def replace(page, *args, **kwargs):
        check(page, *args, **kwargs)
        if page.name != "page_0006.tif":
            return
        if changed == "intent":
            path = evidence.intent_path(tmp_path, meta["load_id"])
            evidence.atomic_json(path, evidence.read_object(path) | {"received": None})
        elif changed == "late_page":
            (folder / "unassigned.part").touch()
        else:
            (folder / "page_0001.jpg").write_bytes(b"different")

    monkeypatch.setattr(evidence, "_check_pair", replace)
    with pytest.raises(CaptureError):
        inspect_saved_pilot(tmp_path, folder.name)


@pytest.mark.parametrize("legacy", [False, True])
def test_a_sealed_renamed_short_pass_preserves_the_requested_count(tmp_path, pilot, legacy):
    folder, meta = pilot
    for page in folder.glob("page_000[56].*"):
        page.unlink()
    driver = evidence.read_object(folder / "sane.json")
    evidence.atomic_json(folder / "sane.json", driver | {"pages": driver["pages"][:4]})
    evidence.record_transfer(tmp_path, folder, meta, sorted(folder.glob("*.tif")))
    if legacy:
        # A pre-token receipt still records every image and scanner receipt independently.
        (folder / evidence.SPOOL_ORIGIN).unlink()
        path = evidence.intent_path(tmp_path, meta["load_id"])
        intent = evidence.read_object(path)
        del intent["received"]["files"][evidence.SPOOL_ORIGIN]
        evidence.atomic_json(path, intent)
    moved = folder.rename(folder.with_name("renamed"))
    result = inspect_saved_pilot(tmp_path, moved.name)
    assert result["expected_positions"] == 3
    assert result["verified_positions"] == [1, 2] and result["verified_prefix"] == 2
    assert [p["page"] for p in _pages(result) if p["status"] == "missing"] == [5, 6]
    with pytest.raises(CaptureError):
        evidence.saved_revision(tmp_path, moved, meta)


def test_before_the_first_page_receipt_even_a_numbered_fragment_has_no_channel(tmp_path, pilot):
    folder, meta = pilot
    for file in folder.glob("page_*"):
        file.unlink()
    (folder / "sane.json").unlink()
    (folder / "page_0002.part").write_bytes(b"unfinished")
    evidence.record_transfer(tmp_path, folder, meta, None)
    result = inspect_saved_pilot(tmp_path, folder.name)
    assert result["verified_positions"] == [] and result["verified_prefix"] == 0
    assert [p["status"] for p in _pages(result)] == ["missing", "partial"] + ["missing"] * 4
    assert all("channel" not in p for p in _pages(result))


@pytest.mark.parametrize("fault", ["no_confirmation", "no_intent", "token", "foreign", "legacy_unsealed"])
def test_ownership_needs_the_independent_local_record(tmp_path, pilot, fault):
    folder, meta = pilot
    path = evidence.intent_path(tmp_path, meta["load_id"])
    if fault == "no_confirmation":
        evidence._request_path(tmp_path, meta["request_id"]).unlink()
    elif fault == "no_intent":
        path.unlink()
    elif fault == "token":
        evidence.atomic_json(folder / evidence.SPOOL_ORIGIN, {"token": "0" * 32})
    elif fault == "foreign":
        other = tmp_path / "other"
        folder = shutil.copytree(folder, other / capture.FAILED_SCANS_DIR / folder.name)
        tmp_path = other
    else:
        (folder / evidence.SPOOL_ORIGIN).unlink()
        intent = evidence.read_object(path)
        del intent["spool_origin"]
        evidence.atomic_json(path, intent)
        result = inspect_saved_pilot(tmp_path, folder.name)
        assert not result["verified_positions"] and all(p["status"] == "blocked" for p in _pages(result))
        return
    with pytest.raises(CaptureError):
        inspect_saved_pilot(tmp_path, folder.name)
