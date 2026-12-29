"""Imported folder bytes, ordering and re-use checks also apply without interactive preflight."""

import base64
import hashlib
import io

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    app_settings,
    capture,
    capture_quality,
    evidence_checks,
    grader,
    identify,
    rescan_center,
    scan_backing,
    scanner_evidence,
)


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected device, network or background job")


@pytest.fixture
def local(tmp_path, monkeypatch):
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)
    service = app.CardApp(tmp_path / "library", "", "")
    service.reader_state = service.grader_state = forbidden
    service.start = lambda name, work, **options: work(app.Job(name, **options))
    try:
        yield service
    finally:
        service.close()


def photo(value, fmt="PNG", *, multi=False):
    image = Image.new("RGB", (375, 525), "ivory")
    image.paste((40 * value, 180 - 30 * value, 60), (23, 24, 345, 494))
    file = io.BytesIO()
    extra = dict(save_all=True, append_images=[Image.new("RGB", image.size, "red")]) if multi else {}
    image.save(file, fmt, dpi=(150, 150), **extra)
    return file.getvalue()


def encoded(value, fmt="PNG"):
    return base64.b64encode(photo(value, fmt)).decode()


@pytest.mark.parametrize("fmt", ["jpg", "png", "bmp", "tif"])
@pytest.mark.parametrize("names", [
    ["page_0001", "page_0003", "page_0004", "page_0006"], ["page1", "page3"],
    ["Page-01", "Page-2", "Page-04", "Page-05"], ["01_front", "02"], ["1", "02_back"],
    ["page_2_back", "page_3_front"], ["page-2-back", "page-3-front"], ["scan_2_back", "scan_3_front"],
    ["page1_back", "page3_back"], ["page_001_back", "page_002_back"], ["001", "003"], ["scan01", "scan03"],
])
def test_import_rejects_number_gaps_and_ambiguous_sides_before_adding_anything(local, tmp_path, names, fmt):
    source = tmp_path / "scans"
    source.mkdir()
    for i, stem in enumerate(names, 1):
        (source / (stem + "." + fmt)).write_bytes(photo(i, {"jpg": "JPEG", "tif": "TIFF"}.get(fmt, fmt.upper())))
    before = {p.name: p.read_bytes() for p in source.iterdir()}
    with pytest.raises(capture.CaptureError, match="page|named"):
        capture.import_folder(source, local.library, "Box")
    assert not app.read_catalogue(local.library)[1]
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before


def test_multiframe_file_cannot_disappear_into_one_side(local, tmp_path):
    first, last = photo(1, "TIFF", multi=True), photo(2, "TIFF")
    source = tmp_path / "scans"
    source.mkdir()
    (source / "sheet1.tif").write_bytes(first)
    (source / "sheet2.tif").write_bytes(last)
    with pytest.raises(capture.CaptureError, match="multiple images"):
        capture.import_folder(source, local.library, "Box")
    local.start = forbidden
    cards = [{"front": base64.b64encode(first).decode(), "back": base64.b64encode(last).decode()}]
    payload = dict(batch="Box", cards=cards, scan_pairing="alternating")
    with pytest.raises(app_settings.ApiError, match="multiple images"):
        local.upload_cards(payload, scan_folder=True)
    with pytest.raises(app_settings.ApiError, match="multiple images"):
        capture_quality.check(local, payload)
    assert not app.read_catalogue(local.library)[1]
    assert (source / "sheet1.tif").read_bytes() == first


def test_unsupported_source_format_cannot_masquerade_as_a_submitted_jpeg(local):
    local.start = forbidden
    with pytest.raises(app_settings.ApiError, match="original JPEG"):
        local.upload_cards(dict(batch="Box", cards=[dict(front=encoded(1, "GIF"))]))
    assert not app.read_catalogue(local.library)[1]


def test_local_folder_archives_all_originals_and_stops_reused_back(local, tmp_path):
    source = tmp_path / "pages"
    source.mkdir()
    for n in (1, 2):
        (source / f"card{n}.jpg").write_bytes(photo(n, "JPEG"))
        (source / f"card{n}_b.jpg").write_bytes(photo(3, "JPEG"))
    rows = capture.import_folder(source, local.library, "Box")
    assert len(rows) == 2
    for row in rows:
        assert capture.reused_source(row) and row["status"] == "needs_review"
        assert not identify.needs_read(row, redo=True)
        with pytest.raises(app_settings.ApiError) as refusal:
            local.device_read_card(row["card_id"], dict(year="2022", brand="Topps", player="Robin Soto",
                                                       card_number="41"))
        assert refusal.value.status == 409
        assert app_cards.intact_sources(local.library, row)
        assert evidence_checks.problem(local.library, rows, row["card_id"]) == "pair"
    originals = {local.library / r[s + "_original"] for r in rows for s in ("front", "back")}
    assert len(originals) == 4
    assert sorted(p.read_bytes() for p in originals) == sorted(p.read_bytes() for p in source.iterdir())


@pytest.mark.parametrize("pairing", ["alternating", "named"])
@pytest.mark.parametrize("review", [True, False])
@pytest.mark.parametrize("repeated", ["front", "back"])
def test_reused_upload_holds_each_candidate_but_does_not_merge_complete_repeats(local, pairing, review, repeated):
    first = dict(front=encoded(1), back=encoded(2))
    second = first | {("back" if repeated == "front" else "front"): encoded(3)}
    independent = dict(front=encoded(4), back=encoded(5))
    cards = [first, second, independent, independent]
    payload = dict(batch="Box", cards=cards, scan_pairing=pairing, check_before_add=review)
    checked = capture_quality.check(local, payload)["items"]
    code = "reuse" if pairing == "named" else "pair"
    assert [any(w["code"] == code for w in item["issues"]) for item in checked] == [True, True, False, False]
    local.upload_cards(payload, scan_folder=True)
    rows = app.read_catalogue(local.library)[1]
    assert len(rows) == 4 and not any(r.get("duplicate") for r in rows)
    for row in rows[:2]:
        assert not identify.needs_read(row, redo=True) and not grader.batch_eligible(row)
        assert app_cards.intact_sources(local.library, row)
        assert evidence_checks.problem(local.library, rows, row["card_id"]) == "pair"
        assert not app_cards.measured_row(local.library, row).get("condition_grade")
    for row in rows[2:]:
        assert not capture.pair_flagged(row) and not capture.reused_source(row)
        assert not evidence_checks.problem(local.library, rows, row["card_id"])


@pytest.mark.parametrize("source", ["front_original", "back_original", "front_file", "back_file"])
def test_original_and_derivative_both_survive_remote_import_and_are_verified(local, source):
    sent = [photo(1, "TIFF"), photo(2, "JPEG")]
    pair = {side: base64.b64encode(page).decode() for side, page in zip(("front", "back"), sent, strict=True)}
    payload = dict(batch="Box", cards=[pair], scan_pairing="named", upload_id="stable-import")
    local.upload_cards(payload, scan_folder=True)
    assert local.upload_cards(payload, scan_folder=True)["already_added"]
    row, = app.read_catalogue(local.library)[1]
    assert row["folder_originals"] == "yes" and not row.get("source_digest")
    assert {(local.library / row[key]).read_bytes() for key in ("front_original", "back_original")} == set(sent)
    assert app_cards.intact_sources(local.library, row)
    capture.swap_sides(local.library, row)
    assert app_cards.intact_sources(local.library, row)
    before = evidence_checks.media_revision(local.library, "unchanged")
    path = local.library / row[source]
    data = path.read_bytes()
    path.write_bytes(photo(3))
    assert evidence_checks.media_revision(local.library, "unchanged") != before
    assert not app_cards.intact_sources(local.library, row)
    assert evidence_checks.problem(local.library, [row], row["card_id"]) == "missing"
    path.write_bytes(data)
    assert app_cards.intact_sources(local.library, row)


def test_folder_copy_failure_preserves_source_and_publishes_nothing(local, tmp_path, monkeypatch):
    source = tmp_path / "box.jpg"
    source.write_bytes(photo(1, "JPEG"))
    digest = scanner_evidence.digest(source)
    monkeypatch.setattr(capture.shutil, "copyfile", lambda a, b: b.write_bytes(b"short"))
    with pytest.raises(capture.CaptureError, match="original image changed"):
        capture.import_cards([capture.CardScan(source, None, "fronts")], local.library, "Box")
    assert not app.read_catalogue(local.library)[1] and scanner_evidence.digest(source) == digest


@pytest.mark.parametrize("missing", [True, False])
def test_previously_editable_operations_now_refuse_changed_folder_crops(local, tmp_path, missing):
    folder = tmp_path / "files"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"page{n}.png").write_bytes(photo(n))
    row, = capture.import_folder(folder, local.library, "Box")
    cid = row["card_id"]
    assert app_cards.intact_sources(local.library, row)
    assert local.inspect_boundary(cid, "front") and local.corner_image(cid, "front", "tl")[0]
    originals = [local.library / row[k + "_original"] for k in ("front", "back")]
    before = [p.read_bytes() for p in originals]
    crop = local.library / row["front_file"]
    if missing:
        crop.unlink()
    else:
        crop.write_bytes(photo(3, "JPEG"))
    for operation, args in ((local.rotate_card, ("front", 180)), (local.swap_card, ()),
                            (local.inspect_boundary, ("front",)), (local.ai_grade_card, ()),
                            (local.card_evidence, ("back",)), (local.inspect_card, ())):
        with pytest.raises(app_settings.ApiError) as caught:
            operation(cid, *args)
        assert caught.value.status in (404, 409)
    assert [p.read_bytes() for p in originals] == before
    assert not app_cards.measured_row(local.library, row).get("condition_grade")
    assert not app.read_catalogue(local.library)[1][0].get("ai_grade")


def test_same_digital_sources_require_both_intact_pairs_and_never_prove_an_acquisition(local, tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"page{n}.jpg").write_bytes(photo(n, "JPEG"))
    first, = capture.import_folder(folder, local.library, "Box")
    again, = capture.import_folder(folder, local.library, "Box")
    assert rescan_center._exact_replay(local.library, first, again)
    for change in ({"source_digest": "1" * 64}, {"back_backing": "{}"}, {"front_original": ""},
                   {"capture_checks": '[{"code":"reuse"}]'}, {"rescan_target": first["card_id"]},
                   {"rescan_step": "guided"}, {"scan_pairing": "fronts"}, {"scan_pairing": "unknown"}):
        assert not rescan_center._exact_replay(local.library, first, again | change)
    legacy, = capture.import_cards(capture.pair_scans(list(folder.iterdir())), local.library, "Box")
    assert not rescan_center._exact_replay(local.library, first, legacy)
    assert not rescan_center._exact_replay(local.library, legacy, again)
    (local.library / again["front_original"]).write_bytes(photo(3, "JPEG"))
    assert not rescan_center._exact_replay(local.library, first, again)


def test_renaming_full_frame_cannot_bypass_its_missing_receipt_or_scale_check(local, tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    for n in (1, 2):
        page = Image.new("RGB", (1296, 1181), "silver")
        page.paste("navy" if n == 1 else "orange", (250, 0, 1000, 1050))
        page.save(folder / f"card{n}.png", dpi=(300, 300) if n == 1 else (600, 600))
    row, = capture.import_folder(folder, local.library, "Box")
    assert row["folder_originals"] == "yes" and app_cards.intact_sources(local.library, row)
    assert scan_backing.unverified(row) and scan_backing.issue(row) == "dpi"
    assert not any(scan_backing.read(row, s).get("paired") for s in ("front", "back"))
    assert not app_cards.measured_row(local.library, row).get("condition_grade")


@pytest.mark.parametrize("failure", ["short", "disk", "collision", "changed", "both"])
def test_damaged_page_is_saved_exactly_or_nothing_is_published(local, tmp_path, monkeypatch, failure):
    folder = tmp_path / "pages"
    folder.mkdir()
    (folder / "page1.png").write_bytes(b"bad front" if failure == "both" else photo(1))
    back = folder / "page2.png"
    back.write_bytes(b"bad back")
    old = local.library / capture.FAILED_SCANS_DIR / "Box-0001_back.png"
    if failure == "collision":
        old.parent.mkdir(exist_ok=True, parents=True)
        old.write_bytes(b"earlier")

    def broken_copy(src, dst):
        if failure == "disk":
            raise OSError("disk full")
        dst.write_bytes(b"half")

    if failure in ("short", "disk"):
        monkeypatch.setattr(capture.shutil, "copy2", broken_copy)
        with pytest.raises((capture.CaptureError, OSError)):
            capture.import_folder(folder, local.library, "Box")
        assert not app.read_catalogue(local.library)[1] and back.read_bytes() == b"bad back"
        return

    def review(*args):
        if failure == "changed":
            back.write_bytes(photo(3))
        return {}

    row, = capture.import_folder(folder, local.library, "Box", on_check=review)
    assert (local.library / row["back_fragment"]).read_bytes() == b"bad back"
    assert row["back_fragment_sha256"] == hashlib.sha256(b"bad back").hexdigest()
    if failure == "collision":
        assert old.read_bytes() == b"earlier"
    if failure == "both":
        assert (local.library / row["front_fragment"]).read_bytes() == b"bad front"
    assert not identify.needs_read(row, redo=True) and not grader.batch_eligible(row)
    assert not app_cards.intact_sources(local.library, row)
    assert evidence_checks.problem(local.library, [row], row["card_id"])


@pytest.mark.parametrize("which", ["front_file", "back_file", "front_original", "back_original"])
def test_changed_folder_image_blocks_device_and_connected_reads(local, tmp_path, monkeypatch, which):
    folder = tmp_path / "scans"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"page{n}.png").write_bytes(photo(n))
    row, = capture.import_folder(folder, local.library, "Box")
    (local.library / row[which]).write_bytes(photo(4))
    monkeypatch.setattr(identify, "_identify_row", forbidden)
    with pytest.raises(app_settings.ApiError) as refusal:
        local.device_read_card(row["card_id"], dict(year="2022", brand="Topps", player="Robin Soto", card_number="4"))
    assert refusal.value.status == 409
    with pytest.raises(identify.IdentifyError, match="Restore the original"):
        identify.identify_library(local.library, redo=True, turn_images=False)
    assert not app.read_catalogue(local.library)[1][0].get("card_code")


def test_separate_receipted_scans_cannot_be_turned_into_a_folder_replay(local, monkeypatch):
    def mock_pages(folder, *args, **kwargs):
        paths = [folder / f"page_{n:04d}.tif" for n in (1, 2)]
        for n, path in enumerate(paths, 1):
            path.write_bytes(photo(n, "TIFF"))
        return paths

    library = local.library
    monkeypatch.setattr(capture, "scan_pages", mock_pages)
    first, = capture.scan_into_library(library, "Box", resolution=150, operator_confirmed=True)
    intent = {"second_look": "yes", "rescan_target": first["card_id"]}
    other, = capture.scan_into_library(library, "Box", resolution=150, operator_confirmed=True, rescan=intent)
    assert first["load_id"] != other["load_id"] and first["source_digest"] == other["source_digest"]
    assert not rescan_center._exact_replay(library, first, other)
    columns, rows = app.read_catalogue(library)
    for row in rows:
        row.update(player="ROBIN SOTO", card_number="1", year="2021", brand="TOPPS", card_code="2021-TOPPS-1-SOTO")
    app.write_catalogue(library, columns, rows)
    rescan_center.join(local, app.Job("Check copy", False))
    original, held = app.read_catalogue(library)[1]
    assert held["second_look"] == "review" and held["rescan_target"] == original["card_id"]
    assert not held.get("same_as") and not held.get("duplicate")
    # Copying ordinary-folder fields into the catalogue cannot change where the physical pages came from.
    markers = dict(source_digest="", manifest_sha256="", folder_originals="yes", scan_pairing="alternating")
    assert not app_cards.intact_sources(library, first | markers)
    assert not rescan_center._exact_replay(library, first | markers, other | markers)


def test_exact_replay_requires_consistent_folder_metadata_on_both_rows(local, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"page{n}.png").write_bytes(photo(n))
    first, = capture.import_folder(folder, local.library, "Box")
    again, = capture.import_folder(folder, local.library, "Box")
    assert rescan_center._exact_replay(local.library, first, again)
    for change in (dict(folder_originals="", front_original="", back_original=""),
                   dict(scan_pairing="fronts"), dict(scan_pairing="unknown")):
        broken = again | change
        assert not app_cards.intact_sources(local.library, broken)
        assert not rescan_center._exact_replay(local.library, first, broken)


@pytest.mark.parametrize("as_photo", [False, True])
def test_prepared_folder_replay_keeps_copy_decision_and_values_separate(local, tmp_path, as_photo):
    folder = tmp_path / "files"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"page{n}.png").write_bytes(photo(n))
    first, = capture.import_folder(folder, local.library, "Box")
    identity = dict(player="ROBIN SOTO", year="2021", brand="TOPPS", card_number="1")
    local.update_card(first["card_id"], identity)
    options = dict(batch="Box", second_look=True, rescan_target=first["card_id"])
    if as_photo:
        local.upload_cards(options | {"cards": [dict(front=encoded(1), back=encoded(2))]})
    else:
        local.import_folder(options | {"folder": str(folder)})
    first, again = app.read_catalogue(local.library)[1]
    assert again["second_look"] == "yes" and again["rescan_target"] == first["card_id"]
    local.update_card(again["card_id"], {"value": "77"})
    proof = dict(front=identity["player"], back=identity["player"], number="1", sure=True, twin=False, warning="")
    local.device_read_card(again["card_id"], identity | {"evidence": proof})
    first, held = app.read_catalogue(local.library)[1]
    assert held["second_look"] == "review" and held["rescan_target"] == first["card_id"]
    assert not held.get("same_as") and not held.get("duplicate")
    assert held["value"] == "77.00" and not first.get("value")


@pytest.mark.parametrize("named", [True, False])
def test_local_check_before_add_discloses_conflicting_backs(local, tmp_path, named):
    folder = tmp_path / "folder"
    folder.mkdir()
    names = ("card1", "card1_b", "card2", "card2_b") if named else ("page1", "page2", "page3", "page4")
    for stem, n in zip(names, (1, 3, 2, 3), strict=True):
        (folder / f"{stem}.png").write_bytes(photo(n))
    shown = []

    def start(name, work, **kwargs):
        job = app.Job(name, **kwargs)

        def keep(timeout):
            shown.extend(job.quality_review["items"])
            return True

        job.keep_load.wait = keep
        return work(job)

    local.start = start
    result = local.import_folder(dict(batch="Box", folder=str(folder), check_before_add=True))
    code = "reuse" if named else "pair"
    assert [i["index"] for i in shown if any(w["code"] == code for w in i["issues"])] == [1, 2]
    rows = app.read_catalogue(local.library)[1]
    assert len(rows) == 2 and all(row["status"] == "needs_review" for row in rows)
    assert "2 to review" in result


@pytest.mark.parametrize("exchange", [False, True])
def test_repair_cannot_assign_one_raw_back_to_two_different_fronts(local, tmp_path, exchange):
    import random

    from card_grading import repairs

    folder = tmp_path / "files"
    folder.mkdir()
    names = ("card1", "card1_b", "card2", "card2_b")
    for stem, n in zip(names, (1, 3, 2, 3 if exchange else 4), strict=True):
        # Distinct printed faces with enough detail to avoid unrelated blur and duplicate warnings.
        rng = random.Random(n)
        card = Image.new("RGB", (375, 525), "ivory")
        for x in range(21, 341, 20):
            for y in range(21, 481, 20):
                card.paste(tuple(rng.randrange(40, 200) for _ in range(3)), (x, y, x + 20, y + 20))
        card.save(folder / f"{stem}.png", dpi=(150, 150))
    first, other = capture.import_folder(folder, local.library, "Box")
    a, b = first["card_id"], other["card_id"]
    assert capture.reused_source(first) == capture.reused_source(other) == exchange
    details = repairs.detail(local, a)
    options = dict(card_id=a, side="back", version=details["card"]["version"], readings={a: {}})
    if exchange:
        options.update(other_id=b, other_version=details["neighbors"][0]["version"])
        options["readings"][b] = {}
    else:
        options.update(photo=base64.b64encode((folder / "card2_b.png").read_bytes()).decode())
    try:
        shown = repairs.preview(local, options)
    except app_settings.ApiError as error:
        assert error.status in (400, 409)
        return
    assert all(any(issue["code"] in ("reuse", "pair") for issue in item["issues"]) for item in shown["checks"])
    repairs.apply(local, options | dict(preview=shown["preview"], verified=True))
    rows = app.read_catalogue(local.library)[1]
    assert evidence_checks.problem(local.library, rows, a) == "pair"
    if exchange:
        assert evidence_checks.problem(local.library, rows, b) == "pair"


@pytest.mark.parametrize("fmt", ["png", "jpg", "tif"])
@pytest.mark.parametrize("dpi", [300, 600])
def test_orientation_tag_cannot_hide_an_unreceipted_full_frame(local, tmp_path, fmt, dpi):
    folder = tmp_path / "files"
    folder.mkdir()
    orientation = Image.Exif()
    orientation[0x0112] = 6
    for n, color in enumerate(("navy", "orange"), 1):
        page = Image.new("RGB", (1296, 1181), "silver")
        page.paste("white", (250, 45, 1000, 1095))
        page.paste(color, (282, 89, 968, 1051))
        page.save(folder / f"card{n}.{fmt}", dpi=(dpi, dpi), exif=orientation)
    row, = capture.import_folder(folder, local.library, "Box")
    assert scan_backing.unverified(row)
    assert not grader.batch_eligible(row)
    if dpi == 600:
        assert scan_backing.issue(row) == "dpi"
        assert evidence_checks.problem(local.library, [row], row["card_id"]) == "missing"
