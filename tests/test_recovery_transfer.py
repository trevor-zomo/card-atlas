"""Offline operator decisions for complete pairs in an interrupted pilot."""

import base64
import io
import threading

import pytest
from PIL import Image, ImageDraw

from card_grading import app, app_cards, backup, capture, catalogue, dashboard, evidence_checks, scan_backing, scans
from card_grading import recovery_reservations as reservations
from card_grading import recovery_transfer as transfer
from card_grading import scanner_evidence as evidence
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from synthetic_surround import textured_backing
from test_recovery_archive import _decision
from test_recovery_inventory import _pilot, _request, _short_source, _snapshot
from test_recovery_inventory import images as _frames
from test_recovery_inventory import pilot as pilot


@pytest.fixture(autouse=True)
def only_saved_pages(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recovery cannot reach a scanner, relabel the stopped source or run a normal import")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner", "import_cards", "import_folder",
                 "discard_saved_scan", "retire_saved_scan", "set_aside_saved_scan", "restore_saved_scan"):
        monkeypatch.setattr(capture, name, forbidden)


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    root = _frames.__wrapped__(tmp_path_factory)
    record = evidence.read_object(root / "sane.json")
    for number, entry in enumerate(record["pages"][:4], 1):
        frame = textured_backing((2592, 2362), number)
        draw = ImageDraw.Draw(frame)
        x, y = 545, 98 + number
        draw.rectangle((x, y, x + 1499, y + 2099), (245, 243, 235))
        draw.rectangle((x + 94, y + 94, x + 1405, y + 2005), (15 * number, 32, 59))
        draw.rectangle((x + 109, y + 109, x + 1390, y + 1980), (202, 60 * number, 34))
        draw.ellipse((x + 200, y + 250, x + 920, y + 1140), (56, 210, 40 * number))
        jpg = root / f"page_{number:04d}.jpg"
        tif = jpg.with_suffix(".tif")
        frame.save(jpg, quality=100, subsampling=1)
        with Image.open(jpg) as raw:
            raw.save(tif, compression="tiff_lzw", dpi=(600, 600))
        entry.update(expected_lines=2362, received_lines=2362, jpeg_lines=2362, bytes=jpg.stat().st_size,
                     sha256=evidence.digest(jpg), tiff_sha256=evidence.digest(tif))
    evidence.atomic_json(root / "sane.json", record)
    return root


@pytest.fixture
def review(tmp_path, pilot):
    selected = _short_source(tmp_path, pilot, fragment=True)
    return selected, _decision(inspect_pilot_source(tmp_path, **selected))


def _rows(library):
    return capture.read_catalogue(library / catalogue.CATALOGUE_FILE)[1]


def test_one_recovered_card_keeps_its_place_in_the_requested_ten_without_inflating_receipts(
        tmp_path, images, monkeypatch):
    folder, meta = _pilot(tmp_path, images, 10)
    for path in folder.glob("page_000[3456].*"):
        path.unlink()
    driver = evidence.read_object(folder / "sane.json")
    evidence.atomic_json(folder / "sane.json", driver | {"pilot_cards": 10, "pages": driver["pages"][:2]})
    evidence.record_transfer(tmp_path, folder, meta, None)
    selected = {"name": folder.name, "load_id": meta["load_id"]}
    source = inspect_pilot_source(tmp_path, **selected)
    decision = _decision(source, ("pair",) + ("missing",) * 9)
    transfer.recover(tmp_path, **selected, decision=decision)

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "grader_state", lambda self: {"reachable": False})
    api = app.CardApp(tmp_path, "", "")
    try:
        state = api.state()
    finally:
        api.close()
    card, = state["cards"]
    receipt, = state["home"]["loads"]
    assert (card["load_place"], card["load_size"]) == (1, 10)
    assert (receipt["captured"], receipt["added"], receipt["removed"]) == (1, 1, 0)


def test_unverified_recovery_keeps_receipt_order_but_withholds_stack_directions(tmp_path, review, monkeypatch):
    from card_grading import app_pipeline, cleanup, recovery_archive, repairs

    selected, decision = review
    transfer.recover(tmp_path, **selected, decision=decision)
    sheet = tmp_path / catalogue.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(sheet)
    first, second = (row["card_id"] for row in rows)
    archive = tmp_path / recovery_archive.RECOVERIES / selected["load_id"]
    assert app_cards.load_places(rows) == {first: (1, 0), second: (2, 0)}
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda self: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "grader_state", lambda self: {"reachable": False})
    notices = []
    monkeypatch.setattr(app, "notify", lambda title, text: notices.append(text))
    monkeypatch.setattr(app_pipeline, "set_aside", lambda *args: True)
    monkeypatch.setattr(app_pipeline.rescan_center, "join", lambda *args: [])
    api = app.CardApp(tmp_path, "", "")
    monkeypatch.setattr(api, "_check_and_price", lambda *args, **kwargs: [])
    settings = api.settings() | {"notify": True}
    monkeypatch.setattr(api, "settings", lambda: settings)

    def check(verified):
        state = api.state()
        receipt, = state["home"]["loads"]
        assert receipt["card_ids"] == [first, second]
        assert (receipt["captured"], receipt["added"], receipt["removed"]) == (2, 2, 0)
        detail = repairs.detail(api, second)
        entries = {v["card_id"]: v for v in [detail["card"], *detail["neighbors"]]}
        checks = [{"card_id": second, "kind": "pair", "reason": "Compare both faces"}]
        step = cleanup.view(api, _rows(tmp_path), {"items": []}, checks, {}, None)["current"]
        assert step["scan"] == detail["card"]
        job = app.Job("Check a saved load", writes_catalogue=False)
        api._process(job)
        for card in state["cards"]:
            cid = card["card_id"]
            i = receipt["card_ids"].index(cid) + 1
            assert (card["load_place"], card["load_size"]) == ((i, 3) if cid in verified else ("", ""))
            assert (entries[cid]["place"], entries[cid]["total"]) == ((i, 3) if cid in verified else (0, 0))
            if cid in verified:
                assert f"card {i} of 3" in notices[-1]
            else:
                assert card["receipt_order"] == i
                assert cid in notices[-1] and "Stack position unverified" in notices[-1]
            assert f"card {i} of 2" not in notices[-1] and "of 0" not in notices[-1]
        assert notices[-1] in job.log[-1]

    try:
        moved = archive.rename(tmp_path / "missing-archive")
        check(set())
        moved.rename(archive)
        check({first, second})
        # The CSV position can disappear while the publication roster survives.
        # Do not let the shorter import receipt then stand in for the full stack.
        partial = [rows[0], {**rows[1], "recovery_position": ""}]
        assert app_cards.load_places(partial, tmp_path) == {first: (1, 3), second: (2, 0)}
        stripped = [{**row, "recovery_position": "", "front_original": "", "back_original": ""} for row in rows]
        assert app_cards.load_places(stripped, tmp_path) == {first: (1, 0), second: (2, 0)}
        rows[1]["scanned_at"] = "2025-01-02T03:04:05"
        capture.write_catalogue(sheet, columns, rows[::-1])
        check({first})
    finally:
        api.close()


def test_recovery_verifies_full_pages_keeps_every_physical_position_and_permanent_receipt(
        tmp_path, pilot, review, tmp_path_factory):
    selected, decision = review
    before = _snapshot(pilot[0])
    result = transfer.compare(tmp_path, **selected)
    assert result["source_revision"] == decision["source_revision"] and result["published"] is False
    assert [pos["status"] for pos in result["positions"]] == ["pair", "pair", "partial"]
    assert result["positions"][-1]["pages"] == []
    previews = [page for pos in result["positions"] for page in pos["pages"]]
    assert [p["page"] for p in previews] == [1, 2, 3, 4]
    for preview in previews:
        with Image.open(io.BytesIO(base64.b64decode(preview["preview"].split(",")[1]))) as image:
            assert image.format == "JPEG" and max(image.size) == 960
    rows = transfer.recover(tmp_path, **selected, decision=decision)
    assert len(rows) == 2 and len(_rows(tmp_path)) == 2
    assert app_cards.load_places(rows, tmp_path) == {"Review-0001": (1, 3), "Review-0002": (2, 3)}
    assert app_cards.load_places(rows[1:], tmp_path) == {"Review-0002": (2, 3)}
    assert before == _snapshot(pilot[0])
    published = transfer.compare(tmp_path, **selected)
    assert published["published"] is True and published["card_ids"] == ["Review-0001", "Review-0002"]
    assert "positions" not in published and published["expected_positions"] == 3
    assert not (tmp_path / evidence.ARCHIVES / selected["load_id"]).exists()
    for index, row in enumerate(_rows(tmp_path)):
        assert row["load_id"] == selected["load_id"] and row["recovery_position"] == str(index + 1)
        assert app_cards.intact_sources(tmp_path, row)
        for side, number, marker in zip(("front", "back"), ((1, 2), (4, 3))[index], ("bottom", "right"), strict=True):
            original = pilot[0] / f"page_{number:04d}.tif"
            assert capture.archived_source(tmp_path, row, side).read_bytes() == original.read_bytes()
            assert reservations.original(tmp_path, row, side, jpeg=True).read_bytes() == original.with_suffix(
                ".jpg").read_bytes()
            assert scan_backing.read(row, side)["paired"] is True
            with Image.open(tmp_path / row[side + "_file"]) as image:
                assert scans.feed_edge(image) == marker
    with pytest.raises(CaptureError):
        transfer.recover(tmp_path, **selected, decision=decision)
    assert len(_rows(tmp_path)) == 2
    disk = tmp_path_factory.mktemp("disk")
    saved = disk / tmp_path.name
    backup.back_up(tmp_path, disk)
    assert _rows(saved) == _rows(tmp_path)
    assert all(app_cards.intact_sources(saved, row) for row in _rows(saved))
    assert transfer.compare(saved, **selected) == published
    with pytest.raises(CaptureError):
        transfer.recover(saved, **selected, decision=decision)
    identity = evidence_checks.media_revision(saved, "unchanged")
    fragment = reservations.original(saved, _rows(saved)[0], "front").parent / "page_0005.part.evidence"
    fragment.chmod(0o600)
    fragment.write_bytes(b"changed")
    assert evidence_checks.media_revision(saved, "unchanged") != identity
    assert not any(app_cards.intact_sources(saved, row) for row in _rows(saved))
    with pytest.raises(backup.BackupError):
        backup.back_up(saved, tmp_path_factory.mktemp("broken"))


def test_recovered_crop_cannot_silently_inherit_another_positions_backing(tmp_path, review, tmp_path_factory):
    selected, decision = review
    transfer.recover(tmp_path, **selected, decision=decision)
    sheet = tmp_path / catalogue.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(sheet)
    first, second = rows
    key = evidence_checks.media_revision(tmp_path, "before")
    guard = reservations._guard(tmp_path, selected["load_id"])
    moved = guard.rename(guard.with_suffix(".aside"))
    try:
        assert evidence_checks.media_revision(tmp_path, "before") != key
        assert not app_cards.intact_sources(tmp_path, first)
    finally:
        moved.rename(guard)
    # A partial spreadsheet restore keeps a valid page and its own backing
    # checksums, but puts them next to the wrong JPEG.
    for name in ("back_original", "back_input_sha256", "back_backing", "back_backing_sha256"):
        first[name] = second[name]
    capture.write_catalogue(sheet, columns, rows)
    assert not app_cards.intact_sources(tmp_path, first)
    assert not evidence.intact_crop(tmp_path, first, "back")
    with pytest.raises(CaptureError):
        evidence.require_crop(tmp_path, first, "back")
    assert evidence_checks.problem(tmp_path, rows, first["card_id"], grading=True)
    with pytest.raises(backup.BackupError):
        backup.back_up(tmp_path, tmp_path_factory.mktemp("stale"))


def _done(api):
    job = api.jobs["scan"]
    for _ in range(800):
        if job.state != "running":
            return job.as_dict()
        threading.Event().wait(.05)
    pytest.fail("The saved load job did not settle")


def test_http_comparison_requires_the_reviewed_library_one_decision_and_each_position(
        tmp_path, review, serve_library, monkeypatch):
    selected, decision = review
    key = dashboard.source(tmp_path)["key"]
    request = selected | {"add_pairs": True, "decision": decision}
    with serve_library(tmp_path, url="", grader_url="") as (api, url):
        monkeypatch.setattr(api, "_go_on", lambda: None)
        for action, body in (("/compare", selected), ("/recover", request)):
            for header in (None, "stale"):
                assert _request(url, action, body, header)[0] == 409
            assert _request(url, action, body | {"protected": False}, key)[0] == 400
            assert _request(url, action, body | {"library_key": "wrong"}, key)[0] == 409
        assert _request(url, "/recover", request | {"add_pairs": 1}, key)[0] == 400
        assert _request(url, "/recover", request | {"load_id": "b" * 32}, key)[0] == 400
        assert _request(url, "/compare", selected | {"load_id": "b" * 32}, key)[0] == 409
        assert api.jobs["scan"] is None
        status, report = _request(url, "/compare", selected, key)
        assert status == 200 and report["source_revision"] == decision["source_revision"]
        assert not report["published"] and not (tmp_path / "images").exists()
        tampered = decision | {"positions": decision["positions"][:2]}
        assert _request(url, "/recover", request | {"decision": tampered}, key)[0] == 200
        assert _done(api)["state"] == "failed" and not reservations.records(tmp_path)
        assert not _rows(tmp_path)
        waiting, allow = threading.Event(), threading.Event()
        original = transfer.recover

        def pause(*args, **kwargs):
            waiting.set()
            assert allow.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(transfer, "recover", pause)
        try:
            status, job = _request(url, "/recover", request, key)
            assert status == 200 and job["kind"] == "import" and job["lane"] == "scan" and waiting.wait(5)
            assert job["load_id"] == selected["load_id"] and "request_id" not in job
            assert _request(url, "/compare", selected, key)[0] == 409
            assert _request(url, "/recover", request, key)[0] == 409
            assert not _rows(tmp_path)
        finally:
            allow.set()
        added = _done(api)
        assert added["state"] == "done" and added["card_ids"] == ["Review-0001", "Review-0002"]
        assert added["load_id"] == selected["load_id"] and "request_id" not in added
        assert "1 position stays outside the catalogue" in added["message"]
        assert len(_rows(tmp_path)) == 2
        shown = api.original_image("Review-0001", "front")
        assert shown == reservations.original(tmp_path, _rows(tmp_path)[0], "front", jpeg=True).read_bytes()
    # The caller may have lost the first acknowledgement. A new client sees
    # the published positions and cannot add them again under any rotation.
    with serve_library(tmp_path, url="", grader_url="") as (api, url):
        status, receipt = _request(url, "/compare", selected, key)
        assert status == 200 and receipt["card_ids"] == added["card_ids"] and "positions" not in receipt
        assert _request(url, "/recover", request, key)[0] in (200, 409)
        if api.jobs["scan"]:
            assert _done(api)["state"] == "failed"
        assert len(_rows(tmp_path)) == 2


@pytest.mark.parametrize("fault", ["pending", "source", "stop", "package", "intent"])
def test_recovery_failure_never_publishes_crops_or_consumes_a_second_feed(
        tmp_path, pilot, review, monkeypatch, fault):
    selected, decision = review
    stop = threading.Event()
    original = capture._stage_images

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        if fault == "stop":
            stop.set()
        elif fault == "source":
            (pilot[0] / "page_0005.part").write_bytes(b"new fragment")
        elif fault == "intent":
            evidence.intent_path(tmp_path, selected["load_id"]).touch()
        elif fault == "package":
            target = tmp_path / "originals" / "recoveries" / selected["load_id"] / "sane.json.evidence"
            target.chmod(0o600)
            target.write_bytes(b"{}")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(capture, "_stage_images", change)
        if fault == "pending":
            def fail(db, package, rows):
                raise CaptureError("simulated rollback")
            patch.setattr(reservations, "mark_added", fail)
        with pytest.raises(CaptureError):
            transfer.recover(tmp_path, **selected, decision=decision, stop_event=stop)
    assert not _rows(tmp_path) and not list((tmp_path / "images").rglob("*.jpg"))
    assert not catalogue.review_data(tmp_path, "SELECT slot FROM import_publications")
    assert not reservations.records(tmp_path)[selected["load_id"]].published
    assert not list((tmp_path / ".scan_requests/loads").glob("*.recovery"))
    assert len(list(pilot[0].glob("page_*"))) == 9
    if fault in ("stop", "pending"):
        assert len(transfer.recover(tmp_path, **selected, decision=decision)) == 2
        assert len(_rows(tmp_path)) == 2


def test_unpublished_claim_blocks_normal_numbered_replay_and_edited_working_crop_fails(
        tmp_path, pilot, review, tmp_path_factory):
    import shutil

    selected, decision = review
    source = inspect_pilot_source(tmp_path, **selected)
    reservations.reserve(tmp_path, source, decision)
    external = tmp_path_factory.mktemp("moved-frames")
    for original in pilot[0].glob("*.tif"):
        shutil.copyfile(original, external / original.name)
    with pytest.raises(CaptureError, match="overlap"):
        evidence.archive(external, tmp_path, {})
    assert not _rows(tmp_path)
    transfer.recover(tmp_path, **selected, decision=decision)
    first, second = _rows(tmp_path)
    assert app_cards.intact_sources(tmp_path, first)
    for key in ("recovery_position", "load_id", "manifest_sha256", "scanned_at", "source_digest", "front_original",
                "front_input_sha256", "front_crop_sha256", "front_backing"):
        assert not app_cards.intact_sources(tmp_path, first | {key: ""}), key
    assert not app_cards.intact_sources(tmp_path, first | {"card_id": second["card_id"]})
    (tmp_path / first["front_file"]).write_bytes(b"changed")
    assert not app_cards.intact_sources(tmp_path, first)
    assert app_cards.intact_sources(tmp_path, second)
