"""After a repair, the current faces determine scale, the original positions determine grade support."""
import base64
import json

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_cards,
    backup,
    capture,
    capture_quality,
    catalogue,
    evidence_checks,
    grader,
    prices,
    protection,
    recovery_reservations,
    recovery_transfer,
    repairs,
    scan_backing,
)
from card_grading.app_settings import ApiError, read_catalogue
from test_recovery_transfer import images as images
from test_recovery_transfer import only_saved_pages as only_saved_pages
from test_recovery_transfer import pilot as pilot
from test_recovery_transfer import review as review
from test_repairs import card

FIRST, SECOND = "Review-0001", "Review-0002"


@pytest.fixture
def library(tmp_path, review, monkeypatch):
    selected, decision = review
    recovery_transfer.recover(tmp_path, **selected, decision=decision)
    columns, rows = read_catalogue(tmp_path)
    for row in rows:
        row.update(read_by="hand", own_grade="7")
    capture.write_catalogue(tmp_path / "cards.csv", columns, rows)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda *a: None)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(grader, "grade_for_model", lambda *a, **k: pytest.fail("No model on a held pair"))
    api = app.CardApp(tmp_path, url="", grader_url="")
    try:
        yield api
    finally:
        api.close()


def _read(root):
    return {r["card_id"]: r for r in read_catalogue(root)[1]}


def _request(api, cid, side, photo=None):
    detail = repairs.detail(api, cid)
    opts = dict(card_id=cid, side=side, version=detail["card"]["version"])
    if photo:
        return opts | {"photo": "data:image/jpeg;base64," + base64.b64encode(photo).decode()}
    other, = detail["neighbors"]
    return opts | {"other_id": other["card_id"], "other_version": other["version"]}


def _edit(api, cid, side, photo=None):
    options = _request(api, cid, side, photo)
    preview = repairs.preview(api, options)
    return repairs.apply(api, options | {"verified": True, "preview": preview["preview"]})["activity_id"]


def _held(api, cid):
    row = _read(api.library)[cid]
    assert app_cards.intact_sources(api.library, row)
    assert not scan_backing.issue(row) and row.get(scan_backing.COLUMN) != "missing"
    assert not any(i["code"] == "missing" for i in repairs.detail(api, cid)["issues"])
    assert not grader.batch_eligible(row) and not prices.scan_grade(row) and not row.get("scan_grade")
    view = app_cards.card_view(row)
    assert view["own_grade"] == "7" and view["grade_review"]["ai_paused"] and not view["scan_grade"]
    assert not view["condition_grade"] and not view["centring_grade"] and view["grade_review"]["ceiling"] is None
    with pytest.raises(ApiError):
        api.ai_grade_card(cid)
    return view


@pytest.mark.parametrize("photo_side", ("front", "back"))
def test_actual_scan_and_photo_are_intact_but_cannot_grade_or_mask_damage(library, photo_side, tmp_path_factory):
    _edit(library, SECOND, photo_side, capture_quality.jpeg(card(116)))
    library.measure_card(SECOND)
    disk = tmp_path_factory.mktemp("disk")
    backup.back_up(library.library, disk)
    root = disk / library.library.name
    api = app.CardApp(root, url="", grader_url="")
    try:
        api.measure_card(SECOND)
        view = _held(api, SECOND)
        assert view["capture_source"] == "photo" and not view["dpi"] and not view["card_size"]
        assert "photo" in view["grade_review"]["advice"]
        assert not any(site.startswith(photo_side) for site in view["backing_sites"].split("|"))
        rows = _read(root)
        mixed = rows[SECOND]
        scanner = "front" if photo_side == "back" else "back"
        assert api.original_image(SECOND, scanner)
        assert not evidence_checks.problem(root, list(rows.values()), SECOND)
        assert scan_backing.issue(mixed | {scanner + "_backing_sha256": ""}) == "record"
        for change in ({"dpi": 300}, {"paired": False}, {"issue": "dpi"}):
            altered = mixed | {scanner + "_backing": json.dumps(scan_backing.read(mixed, scanner) | change)}
            altered[scanner + "_backing_sha256"] = scan_backing.page_checksum(altered, scanner)
            assert scan_backing.issue(altered) == "dpi"
        (root / mixed[scanner + "_file"]).unlink()
        assert evidence_checks.problem(root, list(rows.values()), SECOND) == "missing"
        assert any(i["code"] == "missing" for i in repairs.detail(api, SECOND)["issues"])
    finally:
        api.close()


@pytest.mark.parametrize("exchange_side", ("front", "back"))
def test_only_returned_scanner_pair_recovers_its_limit(library, exchange_side, tmp_path_factory):
    library.measure_card(FIRST)
    original = _read(library.library)[FIRST]
    assert original["scan_grade"] == "9"
    pins = recovery_reservations.records(library.library)
    _edit(library, SECOND, "front", capture_quality.jpeg(card(241)))
    move = _edit(library, FIRST, exchange_side)
    scanned, mixed = (SECOND, FIRST) if exchange_side == "front" else (FIRST, SECOND)
    full = _held(library, scanned)
    assert (full["capture_source"], full["dpi"], full["card_size"]) == ("scanner", "600", "standard")
    assert "position" in full["grade_review"]["advice"]
    photo = _held(library, mixed)
    assert photo["capture_source"] == "photo" and not photo["dpi"] and "photo" in photo["grade_review"]["advice"]
    crossed = _read(library.library)
    assert not scan_backing.pair_supported(crossed[scanned])
    assert any(item["code"] == "pair" and "position" in item["advice"]
               for item in repairs.detail(library, scanned)["issues"])
    assert any(item["card_id"] == scanned and item["kind"] == "pair"
               for item in repairs.queue(list(crossed.values()), {"items": []}))
    # A future link to another scan must not share this held reading with that card.
    assert scan_backing.coverage([original, crossed[scanned]], [(None, None)] * 2, (set(), set())) == {
        scan_backing.COLUMN: "pair"}
    restore = _edit(library, FIRST, exchange_side)
    disk = tmp_path_factory.mktemp("disk")
    backup.back_up(library.library, disk)
    root = disk / library.library.name
    api = app.CardApp(root, url="", grader_url="")
    try:
        assert recovery_reservations.records(root) == pins
        row = _read(root)[FIRST]
        for side in ("front", "back"):
            for field in ("original", "input_sha256", "crop_sha256", "backing", "backing_sha256"):
                assert row[side + "_" + field] == original[side + "_" + field]
        assert app_cards.intact_sources(root, row)
        assert (row["capture_source"], row["dpi"], row["card_size"], row["scan_grade"]) == (
            "scanner", "600", "standard", "9")
        _held(api, SECOND)
        activity.undo(api, {"id": restore})
        assert _read(root) == crossed
        _held(api, scanned)
        activity.undo(api, {"id": move})
        api.measure_card(FIRST)
        assert _read(root)[FIRST]["scan_grade"] == "9"
    finally:
        api.close()


def test_protected_status_follows_an_exchange_even_when_the_pair_returns(library):
    library.update_card(SECOND, {"protection": protection.MANUAL})
    _edit(library, SECOND, "front", capture_quality.jpeg(card(330)))
    for _ in range(2):
        _edit(library, FIRST, "front")
        for cid in (FIRST, SECOND):
            assert _held(library, cid)["protection"] == protection.MANUAL
            assert not any(_read(library.library)[cid].get(field) for field in app_cards.MEASURE_COLUMNS)
    assert _read(library.library)[FIRST]["capture_source"] == "scanner"


def test_undo_history_crop_is_not_an_independent_replacement(library):
    for raw in (None, capture_quality.jpeg(card(410))):
        if raw:
            _edit(library, FIRST, "front", raw)
        before = _read(library.library)[FIRST]
        crop = (library.library / before["front_file"]).read_bytes()
        library.rotate_card(FIRST, "front", 90)
        assert before["front_crop_sha256"] != _read(library.library)[FIRST]["front_crop_sha256"]
        with pytest.raises(ApiError, match="independent") as refused:
            repairs.preview(library, _request(library, SECOND, "back", crop))
        assert refused.value.status == 409


def test_old_copy_is_held_on_open_and_follows_the_retained_face(library):
    root = library.library
    _edit(library, SECOND, "back", capture_quality.jpeg(card(410)))
    columns, rows = read_catalogue(root)
    # An older build accepted a rotated card's saved JPEG before Undo brought it back.
    # The ordinary retake stores only its input digest and the current working crop.
    rows[1]["back_input_sha256"] = rows[0]["front_crop_sha256"]
    capture.write_catalogue(root / "cards.csv", columns, rows)
    assert app_cards.intact_sources(root, rows[1])
    assert evidence_checks.holds(root, rows, {SECOND}) == {SECOND: "pair"}
    assert not evidence_checks.problem(root, rows, FIRST)
    library.rotate_card(FIRST, "front", 90)
    assert _read(root)[FIRST]["front_crop_sha256"] != rows[1]["back_input_sha256"]
    assert evidence_checks.problem(root, list(_read(root).values()), SECOND) == "pair"
    _edit(library, SECOND, "front", capture_quality.jpeg(card(411)))
    held = _read(root)[SECOND]
    assert capture.reused_source(held) and not held.get("scan_grade")
    _edit(library, SECOND, "back", capture_quality.jpeg(card(412)))
    assert not capture.reused_source(_read(root)[SECOND])
    assert not evidence_checks.problem(root, list(_read(root).values()), SECOND)


def test_own_protected_upload_in_history_is_not_a_reused_crop(library):
    root = library.library
    library.update_card(SECOND, {"protection": protection.MANUAL})
    photo = capture_quality.jpeg(card(420))
    first = _edit(library, SECOND, "front", photo)
    digest = _read(root)[SECOND]["front_input_sha256"]
    activity.undo(library, {"id": first})
    assert catalogue.review_data(root, "SELECT 1 FROM activity_images WHERE digest=?", (digest,))
    _edit(library, SECOND, "front", photo)
    _edit(library, SECOND, "back", capture_quality.jpeg(card(421)))
    rows = _read(root)
    for _ in range(2):
        assert not evidence_checks.reused_photos(root, list(rows.values()))
        assert not capture.reused_source(rows[SECOND])
        assert (root / rows[SECOND]["front_original"]).read_bytes() == photo
    own = rows[SECOND] | {"front_crop_sha256": digest}
    assert not evidence_checks.reused_photos(root, [rows[FIRST], own])


def test_changed_retained_image_rolls_back_the_whole_exchange(library, monkeypatch):
    root = library.library
    before = _read(root)
    options = _request(library, FIRST, "front")
    key = repairs.preview(library, options)["preview"]
    write = activity.write_image

    def change_retained(path, data):
        write(path, data)
        if path == root / before[FIRST]["front_file"] and data != images[path]:
            (root / before[SECOND]["back_file"]).write_bytes(capture_quality.jpeg(card(430)))

    monkeypatch.setattr(activity, "write_image", change_retained)
    files = {root / row["front_file"] for row in before.values()}
    images = {path: path.read_bytes() for path in files}
    with pytest.raises(ApiError, match="Restore") as conflict:
        repairs.apply(library, options | {"verified": True, "preview": key})
    assert conflict.value.status == 409
    assert _read(root) == before and all(path.read_bytes() == data for path, data in images.items())
    assert not catalogue.review_data(root, "SELECT files FROM image_recovery")


@pytest.mark.parametrize("owner", [False, True])
def test_guide_price_cannot_follow_a_recovered_page_to_another_position(library, owner, monkeypatch):
    from card_grading import identify, sets

    monkeypatch.setattr(library, "reader_state", lambda *a, **kw: {"reachable": False})
    monkeypatch.setattr(library, "grader_state", lambda *a, **kw: {"reachable": False})
    _edit(library, FIRST, "front")
    root = library.library
    sets.add_set(root, "1996", "Topps", ["Alex Smith #250|10|||150"], "base")
    columns, rows = read_catalogue(root)
    row = next(r for r in rows if r["card_id"] == FIRST)
    row.update(card_code=identify.card_code("1996", "TOPPS", "250", "ALEX SMITH"),
               player="ALEX SMITH", card_number="250", year="1996", brand="TOPPS",
               read_by=identify.BY_HAND, price_product=prices.BY_HAND if owner else "price guide: ALEX SMITH #250",
               price_ungraded="10.00", price_psa9="150.00", triage="submit")
    assert not prices.unconfirmed_price(row)
    app.write_catalogue(root, columns, rows)
    before = read_catalogue(root)[1]
    saved = _read(root)[FIRST]
    assert scan_backing.moved_pair(saved) and app_cards.intact_sources(root, saved)
    state = library.state()
    assert any(i["kind"] == "pair" and i["card_id"] == FIRST for i in state["scan_repairs"])
    expected = "10.00" if owner else ""
    for view in (app_cards.card_view(saved), library._card_result(saved, before),
                 next(r for r in state["cards"] if r["card_id"] == FIRST)):
        assert view["price_ungraded"] == expected and view["price_unconfirmed"] is not owner
        assert not view["grading_gain"] and not view["submission_eligible"]
    assert state["totals"]["value"] == (expected or "0.00")
    assert state["submission"]["raw_value"] == (expected or "0.00")
    assert read_catalogue(root)[1] == before
    prices.price_library(root, redo=True)
    assert _read(root)[FIRST]["price_ungraded"] == expected


def test_an_entire_other_position_is_held_but_reversing_the_correct_faces_is_safe(library):
    library.swap_card(FIRST)
    assert not scan_backing.moved_pair(_read(library.library)[FIRST])
    library.swap_card(FIRST)
    for side in ("front", "back"):
        _edit(library, FIRST, side)
    for cid in (FIRST, SECOND):
        row = _read(library.library)[cid]
        assert scan_backing.moved_pair(row) and app_cards.intact_sources(library.library, row)
        assert _held(library, cid)["capture_source"] == "scanner"


@pytest.mark.parametrize("held", (False, True))
def test_identical_jpeg_belongs_only_to_its_original_face_or_a_verified_move(library, held):
    root = library.library
    if held:
        library.update_card(FIRST, {"protection": protection.MANUAL})
    # Solid blocks aligned to the JPEG grid survive the ordinary crop byte-for-byte.
    image = Image.new("RGB", (400, 560), (245,) * 3)
    image.paste((64,) * 3, (48, 48, 352, 512))
    image.paste((192,) * 3, (80, 80, 320, 224))
    raw = capture_quality.jpeg(image)
    first = _edit(library, FIRST, "front", raw)
    row = _read(root)[FIRST]
    assert row["front_input_sha256"] == row["front_crop_sha256"]
    activity.undo(library, {"id": first})
    for cid, side in ((FIRST, "back"), (SECOND, "front"), (SECOND, "back")):
        with pytest.raises(ApiError, match="independent") as conflict:
            repairs.preview(library, _request(library, cid, side, raw))
        assert conflict.value.status == 409
    again = _edit(library, FIRST, "front", raw)
    exchange = _edit(library, FIRST, "front")
    swap = library.swap_card(SECOND)["activity_id"]
    for change in (swap, exchange, again):
        current = list(_read(root).values())
        assert not evidence_checks.reused_photos(root, current)
        assert not any(capture.reused_source(row) for row in current)
        activity.undo(library, {"id": change})
    with pytest.raises(ApiError, match="independent"):
        repairs.preview(library, _request(library, SECOND, "front", raw))


def test_crop_history_looks_up_exact_matches_once_and_refreshes_after_rotation(library, monkeypatch):
    root = library.library
    before = _read(root)
    candidates = tuple((SECOND, side, before[FIRST][side + "_crop_sha256"]) for side in ("front", "back"))
    read = catalogue.review_data
    lookups = []

    def count(library, query, args=()):
        if query.startswith(("SELECT digest FROM activity_images", "SELECT payload FROM activity WHERE instr")):
            lookups.append(query)
        return read(library, query, args)

    monkeypatch.setattr(catalogue, "review_data", count)
    for _ in range(3):
        assert not evidence_checks.historical_copies(root, candidates)
    assert len(lookups) == 1
    for side in ("front", "back"):
        library.rotate_card(FIRST, side, 90)
    lookups.clear()
    for _ in range(3):
        assert evidence_checks.historical_copies(root, candidates) == {(SECOND, "front"), (SECOND, "back")}
    assert len(lookups) == 2 and not any("body" in query for query in lookups)


def test_legacy_mixed_result_needs_current_file_verification_before_hiding_a_missing_hold(library):
    root = library.library
    _edit(library, SECOND, "back", capture_quality.jpeg(card(550)))
    columns, rows = read_catalogue(root)
    row = rows[1]
    # The former shared-DPI check saved a missing-image result on an intact retake.
    row.update(dict.fromkeys(app_cards.MEASURE_COLUMNS, ""))
    row[scan_backing.COLUMN] = "missing"
    capture.write_catalogue(root / "cards.csv", columns, rows)
    _, rows = read_catalogue(root)
    row = rows[1]
    assert app_cards.card_view(row)[scan_backing.COLUMN] == "missing"
    home = library.review_cards(rows, library.settings(), app_cards.load_places(rows, root))[0]
    for view in (next(item for item in home if item["card_id"] == SECOND), library._card_result(row, rows)):
        assert not view[scan_backing.COLUMN] and "photo" in view["grade_review"]["advice"]
        assert view["grade_review"]["ai_paused"] and view["grade_review"]["ceiling"] is None
        assert view["edit_version"] == activity.version(row)
    assert _read(root)[SECOND] == row and row[scan_backing.COLUMN] == "missing"
    copied = row | {"back_input_sha256": rows[0]["front_crop_sha256"]}
    pair = [rows[0], copied]
    assert app_cards.intact_sources(root, copied) and evidence_checks.problem(root, pair, SECOND) == "pair"
    disputed = library._card_result(copied, pair)
    assert disputed[scan_backing.COLUMN] == "pair" and disputed["grade_review"]["action"] == "verify"
    assert disputed["grade_review"]["ai_paused"] and not disputed["scan_grade"]
    (root / row["front_file"]).unlink()
    missing = library._card_result(row, rows)
    assert missing[scan_backing.COLUMN] == "missing" and "missing" in missing["grade_review"]["advice"]
