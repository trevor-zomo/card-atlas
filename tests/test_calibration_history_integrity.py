"""Stored calibration rankings must follow their original files through a restart."""

import json
import shutil
import threading

import pytest
from PIL import Image

from card_grading import calibration, calibration_files, capture, scanner_evidence
from test_calibration import DEVICE, _ten_pages, jpeg_page, page


@pytest.fixture
def earlier(tmp_path, monkeypatch):
    def offline(folder, **options):
        assert options["calibration"]
        return [page(folder / f"page_{n:04d}.tif", seed=200 + n) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", offline)
    report = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True)
    original, = calibration.history(tmp_path)["runs"]
    assert report["usable"] and original == json.loads(json.dumps(report))
    return tmp_path / "calibration" / report["session"] / report["id"]


@pytest.mark.parametrize("file", ["page_0001.tif", "crop_1.jpg", "request.json", "report.json", "raw_2.png"])
def test_saved_results_need_unchanged_tiffs_crops_and_report(earlier, tmp_path, file):
    path = earlier / file
    original = path.read_bytes()
    if file.endswith(".json"):
        record = json.loads(original)
        if file == "report.json":
            record["summary"]["corners"] = 0
        else:
            record["edge"] = "B"
        path.write_text(json.dumps(record))
    elif file.endswith("tif"):
        page(path, seed=202)
    else:
        path.write_bytes(original[:len(original) // 2])
    before = {p: scanner_evidence.digest(p) for p in earlier.iterdir()}
    data = calibration.history(tmp_path)
    assert not data["runs"] and not data["comparison"]["pairs"]
    kept, = data["unfinished"]
    assert kept["problem"] and tmp_path / kept["folder"] == earlier
    args = tmp_path, earlier.parent.name, earlier.name
    assert calibration.review_edges(*args) is None
    assert calibration.source_view(*args, 1) is None
    assert calibration.artifact(*args, "page_0001.tif") == earlier / "page_0001.tif"
    assert before == {p: scanner_evidence.digest(p) for p in earlier.iterdir()}
    path.write_bytes(original)
    assert calibration.history(tmp_path)["runs"][0]["usable"]
    assert calibration.review_edges(*args)


@pytest.mark.parametrize("error", ["bad_profile", "missing_timestamp", "damaged_report", "missing_page", "bad_gap",
                                  "wrong_order", "missing_report", "bad_summary", "partial_payload"])
def test_unreadable_pass_cannot_hide_a_good_history(earlier, tmp_path, error):
    other = earlier.parent / ("b" * 32)
    shutil.copytree(earlier, other)
    manifest = other / "report.json"
    record = json.loads(manifest.read_text())
    record["id"] = other.name
    if error == "bad_profile":
        record["profile"] = []
    elif error == "missing_timestamp":
        del record["captured"]
    elif error == "missing_page":
        (other / "page_0002.tif").unlink()
    elif error == "wrong_order":
        record["pages"].reverse()
    elif error == "bad_gap":
        record["pages"][0]["tight_mm"] = []
        record.pop("channels", None)
    elif error == "bad_summary":
        record["summary"]["corners"] = -1
    elif error == "partial_payload":
        (other / "page_0003.tif.part").write_bytes(b"unfinished")
    manifest.write_text("{" if error == "damaged_report" else json.dumps(record))
    if error == "missing_report":
        manifest.unlink()
    saved = calibration.history(tmp_path)
    assert [r["id"] for r in saved["runs"]] == [earlier.name]
    kept, = saved["unfinished"]
    assert kept["id"] == other.name


def test_change_while_diagnosing_keeps_raw_files_out_of_rankings(tmp_path, monkeypatch):
    def offline(folder, **options):
        return [page(folder / f"page_{n:04d}.tif", seed=n) for n in (1, 2)]

    analyse = calibration.analyse_pair

    def change(folder, *args, **kwargs):
        result = analyse(folder, *args, **kwargs)
        page(folder / "page_0002.tif", seed=8)
        return result

    monkeypatch.setattr(capture, "scan_pages", offline)
    monkeypatch.setattr(calibration, "analyse_pair", change)
    with pytest.raises(capture.CaptureError, match="changed"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True)
    saved = calibration.history(tmp_path)
    assert not saved["runs"] and saved["unfinished"][0]["pages"] == 2
    assert len(list(tmp_path.glob("calibration/*/*/page_*.tif"))) == 2


def historical(folder):
    # Prior to per-file hashes, the matching request and measurements still
    # identified the pass. No checksum is invented for these older records.
    for name in ("request.json", "report.json"):
        doc = folder / name
        data = json.loads(doc.read_text())
        data.pop("evidence", None)
        data.pop("evidence_version", None)
        doc.write_text(json.dumps(data))
    return data


@pytest.mark.parametrize("change", ["strip_report", "stray_fragment", "missing_request", "stray_page"])
def test_manifest_checks_cannot_be_removed_one_file_at_a_time(earlier, tmp_path, change):
    report = earlier / "report.json"
    if change == "strip_report":
        data = json.loads(report.read_text())
        del data["evidence"], data["evidence_version"]
        report.write_text(json.dumps(data))
    elif change == "missing_request":
        (earlier / "request.json").unlink()
    else:
        (earlier / ("image.part" if change == "stray_fragment" else "page_0003.jpg")).write_bytes(b"fragment")
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["unfinished"][0]["id"] == earlier.name
    assert calibration.review_edges(tmp_path, earlier.parent.name, earlier.name) is None


@pytest.mark.parametrize("change", ["empty_summary", "no_summary", "bad_band", "driver", "no_jpeg", "crop", "truncated",
                                    "copied_crop", "invalid_gap", "unreadable_crop", "bad_request"])
def test_legacy_report_uses_all_surviving_corroboration(earlier, tmp_path, change):
    report = historical(earlier)
    assert calibration.history(tmp_path)["runs"][0]["id"] == earlier.name
    if change == "empty_summary":
        report["summary"] = {}
    elif change == "no_summary":
        del report["summary"]
    elif change == "bad_band":
        report["pages"][0]["bands"] = {"left": {"width": 1, "curve": {}}}
    elif change == "driver":
        report["driver"] = {"pages": [{"page": 1}, {"page": 2}]}
        (earlier / "sane.json").write_text(json.dumps({"pages": [{}, {}]}))
    elif change == "no_jpeg":
        report["driver"] = {"pages": [{"page": 1, "transfer": "JPEG", "bytes": 33}, {"page": 2}]}
    elif change == "bad_request":
        (earlier / "request.json").write_text(json.dumps({"id": "0" * 32}))
    elif change == "invalid_gap":
        report["pages"][0]["tight_mm"]["leading"] = -1
        report["summary"]["min_raw_mm"] = -1
    elif change == "copied_crop":
        shutil.copyfile(earlier / "crop_2.jpg", earlier / "crop_1.jpg")
    elif change == "unreadable_crop":
        (earlier / "crop_1.jpg").write_bytes(b"image")
    else:
        path = earlier / ("crop_1.jpg" if change == "crop" else "page_0001.tif")
        path.write_bytes(path.read_bytes()[:path.stat().st_size // 2])
    (earlier / "report.json").write_text(json.dumps(report))
    saved = calibration.history(tmp_path)
    assert not saved["runs"] and saved["unfinished"][0]["id"] == earlier.name


@pytest.mark.parametrize("flipped", [False, True])
def test_preassigned_card_numbers_do_not_prove_unique_artwork(flipped):
    pairs = [_ten_pages(turn=turn, order=[0, 0, *range(2, 10)]) for turn in (False, True)]
    for pages in pairs:
        if flipped:
            pages[2:4] = pages[2:4][::-1]
        for i, face in enumerate(pages):
            face.update(number=i + 1, card=i // 2 + 1)
    assert "distinct cards" in calibration._orientation_issue(None, "A", pairs[0])
    a = dict(profile="300-card", usable=True, feed="short", edge="A", pages=pairs[0])
    assert calibration._compare_passes(a, dict(a, edge="B", pages=pairs[1])) is None


def test_unfinished_repeat_cannot_silently_restore_an_older_pair(earlier, tmp_path):
    historical(earlier)
    folder = earlier.parent / ("d" * 32)
    shutil.copytree(earlier, folder)
    for name in ("report.json", "request.json"):
        path = folder / name
        content = json.loads(path.read_text())
        content.update(id=folder.name, captured="2099-12-20T10:30:40+00:00")
        path.write_text(json.dumps(content))
    (folder / "crop_1.jpg").unlink()
    state = calibration.history(tmp_path)
    assert len(state["runs"]) == len(state["unfinished"]) == 1
    assert state["comparison"]["paused"] and not state["comparison"]["leaders"]


@pytest.mark.parametrize("face_changed", [False, True])
def test_artwork_turn_is_a_projection_and_never_a_completed_physical_copy(face_changed):
    a = dict(profile="300-card", usable=True, feed="short", edge="A", pages=_ten_pages())
    b = dict(a, edge="B", flipped=face_changed, pages=_ten_pages(turn=True, flip=face_changed))
    compared = calibration._comparison([a, b])
    display = calibration.display_comparison(compared)
    assert not display["complementary"] and not display["leaders"]
    pair, = display["flipped_projections" if face_changed else "pairs"]
    assert not pair["copy_confirmed"] and "unique_corners" not in pair and "complete_cards" not in pair
    assert pair["corners"] == 80 and pair["clear"] == 0 and pair["sides"] == 40
    assert pair["artwork_projection"] == {"corner_positions": 80, "full_sets": 10, "partial_positions": []}
    # Rendering cannot mutate an earlier observation.
    assert (compared["complementary"] or compared["pairs"])[0]["unique_corners"] == 80


def test_artwork_only_reference_does_not_appear_as_a_completed_calibration(earlier, tmp_path):
    report = historical(earlier)
    del report["summary"]
    for path in earlier.iterdir():
        if path.name != "report.json":
            path.unlink()
    (earlier / "report.json").write_text(json.dumps(report))
    history = calibration.history(tmp_path)
    assert not history["runs"] and history["unfinished"][0]["id"] == earlier.name
    diagnostic = calibration.history(tmp_path, include_references=True)
    assert diagnostic["runs"][0]["id"] == earlier.name and not diagnostic["comparison"]["leaders"]


@pytest.mark.parametrize("change", ["", "initial", "full", "jpeg", "unrelated", "extra", "missing",
                                    "receipt", "wrong_marker", "unmatched_codes", "partial_record"])
def test_historical_compact_view_is_bound_to_both_tiffs_and_one_jpeg(tmp_path, change):
    source = tmp_path / "page_0001.jpg"
    full = tmp_path / "page_0001.tif"
    initial = tmp_path / "page_0001.tif.original"
    Image.linear_gradient("L").convert("RGB").save(source, quality=100)
    with Image.open(source) as image:
        image.save(full, dpi=(600, 600))
        image.crop((0, 0, 256, 192)).save(initial, format="TIFF", dpi=(600, 600))
    if change == "unrelated":
        Image.new("RGB", (256, 192)).save(initial, format="TIFF")
    old = {"width": 256, "transfer": "JPEG", "bytes": source.stat().st_size, "expected_lines": 192,
           "received_lines": 192, "jpeg_sha256": scanner_evidence.digest(source),
           "tiff_sha256": scanner_evidence.digest(initial)}
    page = dict(old, initial_lines=192, initial_tiff_sha256=old["tiff_sha256"], received_lines=256,
                tiff_sha256=scanner_evidence.digest(full), backing_checked_from=237, card_crosses_paper_end=True)
    driver = {"pages": [page], "compact_window": True}
    report = {"pages": [{"number": 1, "pixels": [256, 256]}], "summary": {}, "driver": driver,
              "dpi": 600, "trial_top_codes": [-75, -75]}
    if change in ("initial", "jpeg", "full"):
        {"initial": initial, "jpeg": source, "full": full}[change].write_bytes(b"changed")
    elif change == "missing":
        initial.unlink()
    elif change == "receipt":
        old["tiff_sha256"] = "f" * 64
    elif change == "extra":
        shutil.copyfile(initial, tmp_path / "page_0002.tif.original")
    elif change == "wrong_marker":
        page["backing_checked_from"] -= 1
    elif change == "unmatched_codes":
        report["trial_top_codes"][1] = -50
    elif change == "partial_record":
        del page["initial_tiff_sha256"]
    (tmp_path / "sane.json").write_text(json.dumps(driver))
    (tmp_path / "sane.json.original").write_text(json.dumps(dict(driver, pages=[old])))
    before = {path: scanner_evidence.digest(path) for path in tmp_path.iterdir()}
    assert calibration_files.intact(tmp_path, report) == (not change)
    assert {path: scanner_evidence.digest(path) for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("change", [
    "missing_crop", "wrong_crop", "short_crop", "missing_strip", "wrong_strip", "extra",
])
def test_receipt_binds_each_inspection_before_progress_can_change_it(tmp_path, monkeypatch, change):
    originals = {}

    def offline(folder, **_):
        paths = [page(folder / f"page_{n:04d}.tif", seed=50 + n) for n in (1, 2)]
        originals.update({p: scanner_evidence.digest(p) for p in paths})
        return paths

    def changed(step, position, count):
        if step != "measure" or position != count:
            return
        root = next(iter(originals)).parent
        crop = root / "crop_1.jpg"
        if change == "missing_crop":
            crop.unlink()
        elif change == "wrong_crop":
            shutil.copyfile(root / "crop_2.jpg", crop)
        elif change == "short_crop":
            crop.write_bytes(crop.read_bytes()[:64])
        elif change == "missing_strip":
            (root / "raw_2.png").unlink()
        elif change == "wrong_strip":
            shutil.copyfile(root / "raw_1.png", root / "saved_1.png")
        else:
            shutil.copyfile(crop, root / "crop_3.jpg")

    monkeypatch.setattr(capture, "scan_pages", offline)
    with pytest.raises(capture.CaptureError, match="changed"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True, on_progress=changed)
    assert originals and all(scanner_evidence.matches(p, digest) for p, digest in originals.items())
    state = calibration.history(tmp_path)
    assert len(state["unfinished"]) == 1 and not state["runs"]
    assert not any(tmp_path.glob("calibration/*/*/report.json"))


@pytest.mark.parametrize("change", ["contact", "different_art", "gap", "missing_width", "no_dimensions", "status",
                                    "crop_border", "strip", "missing_strip", "extra_output", "corner_count",
                                    "shadows", "corner_views", "surround", "protection"])
def test_historical_measurements_must_still_follow_their_source_after_cache_hit(earlier, tmp_path, change):
    report = historical(earlier)
    args = tmp_path, earlier.parent.name, earlier.name
    assert calibration.history(tmp_path)["runs"] and calibration.review_edges(*args)
    assert calibration.source_view(*args, 1)
    face = report["pages"][0]
    if change in ("contact", "different_art"):
        page(earlier / "page_0001.tif", gap=-10 if change == "contact" else 12,
             seed=201 if change == "contact" else 518)
    elif change == "gap":
        face["tight_mm"]["trailing"] = 0.0
    elif change == "missing_width":
        del next(p for p in report["pages"] if p["side"] == "front")["pixels"]
    elif change == "no_dimensions":
        for p in report["pages"]:
            del p["pixels"]
    elif change == "status":
        face["status"] = "contact"
    elif change in {"shadows", "corner_views", "surround", "protection"}:
        assert change == "protection" or change in face
        face[change] = {"modified": True}
    elif change == "corner_count":
        face["corners"] = 3 if face["corners"] == 4 else 4
        face["reasons"] = {"tl": "unknown"} if face["corners"] == 3 else {}
    elif change == "crop_border":
        path = earlier / "crop_1.jpg"
        with Image.open(path) as image:
            image.paste("white", (0, 0, image.width, 16))
            image.save(path, quality="keep", dpi=(300, 300))
    elif change == "strip":
        shutil.copyfile(earlier / "raw_1.png", earlier / "saved_1.png")
    elif change == "extra_output":
        shutil.copyfile(earlier / "crop_1.jpg", earlier / "crop_3.jpg")
    else:
        (earlier / "raw_2.png").unlink()
    report["summary"] = calibration._summary(report["pages"])
    (earlier / "report.json").write_text(json.dumps(report))
    before = {p: scanner_evidence.digest(p) for p in earlier.iterdir()}
    assert not calibration_files.intact(earlier, report)
    assert calibration.review_edges(*args) is None and calibration.source_view(*args, 2) is None
    saved = calibration.history(tmp_path)
    assert not saved["runs"] and saved["unfinished"][0]["id"] == earlier.name
    assert {p: scanner_evidence.digest(p) for p in earlier.iterdir()} == before


def test_orphaned_later_tiffs_keep_a_previous_winner_paused(tmp_path, monkeypatch):
    session = "new"
    for profile, edge, repeated in [("300-card", "A", False), ("300-card", "B", False),
                                    ("300-full", "A", False), ("300-full", "B", False), ("300-card", "A", True)]:
        def offline(folder, turn=edge == "B", full=profile == "300-full", repeat=repeated, **_):
            return [page(folder / f"page_{n:04d}.tif", seed=50 + n, turn=turn, full=full,
                         gap=-10 if repeat or (full and n == 2) else 12) for n in (1, 2)]

        monkeypatch.setattr(capture, "scan_pages", offline)
        result = calibration.scan_pass(tmp_path, session, profile, edge, DEVICE, operator_confirmed=True)
        session = result["session"]
        if profile == "300-full" and edge == "B":
            assert calibration.history(tmp_path)["comparison"]["leaders"] == ["300-card"]
    folder = tmp_path / "calibration" / session / result["id"]
    assert result["summary"]["contact"] == 2
    assert not calibration.history(tmp_path)["comparison"]["leaders"]
    for name in ("report.json", "request.json"):
        (folder / name).unlink()
        saved = calibration.history(tmp_path)
        assert len(saved["runs"]) == 4 and saved["comparison"]["paused"] and not saved["comparison"]["leaders"]
        assert len(saved["unfinished"]) == 1 and saved["unfinished"][0]["pages"] == 2


def test_legacy_trial_requires_matching_request_and_restoration_without_counting_an_extra_side(earlier, tmp_path):
    doc = historical(earlier)
    request, manifest, restoration = (earlier / name for name in ("request.json", "report.json", "restored.json"))
    codes = [-75, -75]
    doc.update(trial_top_codes=codes, restored_top_codes=[0, 0])
    original = dict(json.loads(request.read_text()), trial_top_codes=codes)
    request.write_text(json.dumps(original))
    manifest.write_text(json.dumps(doc))
    restored = dict(id=doc["id"], device=doc["device"], trial=codes, original=[0, 0])
    restoration.write_text(json.dumps(restored))
    args = tmp_path, earlier.parent.name, earlier.name
    assert calibration.review_edges(*args) and calibration.source_view(*args, 1)
    assert not calibration.history(tmp_path)["runs"]
    for file, data, key in [(request, original, "trial_top_codes"), (restoration, restored, "trial")]:
        for trial in ([-50, -50], [-75.0, -75], None):
            file.write_text(json.dumps(data | {key: trial}))
            assert not calibration_files.intact(earlier, doc)
            assert not calibration.review_edges(*args) and not calibration.source_view(*args, 1)
        file.write_text(json.dumps(data))
    assert calibration.review_edges(*args)
    shutil.copyfile(earlier / "page_0001.tif", earlier / "page_0001.tif.original")
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["unfinished"][0]["pages"] == 2
    assert "Diagnostic trial" in state["unfinished"][0]["problem"]
    assert not calibration.review_edges(*args)


@pytest.mark.parametrize("original", [
    "page_0001.tif.original", "PAGE_0002.TIFF.ORIGINAL", "sane.json.original",
    ".sane.json.original", ".page_0001.tif.original", "page_0001.jpg.original",
])
def test_saved_pass_with_earlier_versions_stays_diagnostic(tmp_path, original):
    folder = tmp_path / "saved"
    folder.mkdir()
    for n in (1, 2):
        page(folder / f"page_{n:04d}.tif", seed=100 + n)
    (folder / original).write_bytes(b"earlier version")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    library = tmp_path / "catalogue"
    library.mkdir()
    with pytest.raises(capture.CaptureError, match="Keep every version together") as error:
        capture.import_folder(folder, library, "audit")
    assert "calibration" in str(error.value).lower()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert not capture.read_catalogue(library / "cards.csv")[1]
    assert not (library / "images").exists()


def test_an_ordinary_unknown_page_does_not_claim_calibration_history(tmp_path):
    (tmp_path / "page_0002.backup").write_bytes(b"unknown")
    with pytest.raises(capture.CaptureError, match="Unexpected or incomplete scanner file"):
        scanner_evidence._pages(tmp_path)


@pytest.mark.parametrize("survivor", ["", ".jpg", ".tif.part", ".jpg.part"])
def test_trial_missing_current_tiff_does_not_create_a_third_side(tmp_path, survivor):
    for name in ("page_0001.tif.original", "page_0002.tif", "page_0002.jpg"):
        (tmp_path / name).write_bytes(b"diagnostic")
    if survivor:
        (tmp_path / ("page_0001" + survivor)).write_bytes(b"partial")
    assert calibration_files.inventory(tmp_path) == (2, 1, 0)


def test_picker_checks_each_session_only_when_selected(earlier, tmp_path, monkeypatch):
    historical(earlier)
    other = earlier.parent.parent / ("c" * 32) / ("d" * 32)
    shutil.copytree(earlier, other)
    for name in ("request.json", "report.json"):
        path = other / name
        data = json.loads(path.read_text())
        data.update(id=other.name, session=other.parent.name, captured="2099-12-20T10:30:40+00:00")
        path.write_text(json.dumps(data))
    checked = []
    original = calibration.analyse_pair

    def replay(folder, *args, **kwargs):
        assert kwargs["replay"] is True
        checked.append(folder)
        return original(folder, *args, **kwargs)

    monkeypatch.setattr(calibration, "analyse_pair", replay)
    first = calibration.history(tmp_path)
    assert checked == [other] and first["session"] == other.parent.name
    assert len(first["sessions"]) == 2 and [r["id"] for r in first["runs"]] == [other.name]
    assert first["sessions"][1].keys() == {"id", "started", "card_count"}
    assert calibration.history(tmp_path) == first and checked == [other]
    assert calibration.history(tmp_path, earlier.parent.name)["runs"] and checked == [other, earlier]
    shutil.copyfile(earlier / "crop_2.jpg", earlier / "crop_1.jpg")
    selected = calibration.history(tmp_path, earlier.parent.name)
    assert checked == [other, earlier, earlier]
    assert not selected["runs"] and selected["comparison"]["paused"] and not selected["comparison"]["leaders"]
    assert selected["unfinished"][0]["id"] == earlier.name and selected["session"] == earlier.parent.name
    assert not calibration.history(tmp_path)["comparison"].get("paused")


@pytest.mark.parametrize("change", ["", "missing", "truncated", "swapped"])
def test_early_manifest_must_not_certify_a_substitution_made_before_its_first_checksum(earlier, tmp_path, change):
    original = earlier / "crop_1.jpg"
    report = json.loads((earlier / "report.json").read_text())
    assert report.pop("inspection_bound") is True
    if change == "missing":
        original.unlink()
    if change == "truncated":
        original.write_bytes(original.read_bytes()[:64])
    if change == "swapped":
        shutil.copyfile(earlier / "crop_2.jpg", original)
    # Reproduce the older writer sealing whatever inspection files remained at the end.
    files = {p.name: scanner_evidence.digest(p) for p in earlier.iterdir() if p.name != "report.json"}
    report["evidence"] = {"sha256": calibration_files._checksum(report, files), "files": files}
    (earlier / "report.json").write_text(json.dumps(report))
    assert calibration_files.intact(earlier, report) == (not change)
    state = calibration.history(tmp_path)
    assert bool(state["runs"]) == (not change)
    assert bool(calibration.review_edges(tmp_path, earlier.parent.name, earlier.name)) == (not change)


def test_failed_legacy_decode_keeps_all_other_history_available(earlier, tmp_path, monkeypatch):
    historical(earlier)

    def invalid(*args, **kwargs):
        raise calibration.cv2.error("invalid pixels")

    monkeypatch.setattr(calibration, "analyse_pair", invalid)
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["comparison"]["paused"]
    assert state["unfinished"][0]["id"] == earlier.name
    assert calibration.review_edges(tmp_path, earlier.parent.name, earlier.name) is None
    assert calibration.source_view(tmp_path, earlier.parent.name, earlier.name, 1) is None


@pytest.mark.parametrize("damage", [
    "missing", "short", "other", "bytes", "height", "width", "jpeg_lines", "dpi", "hash", "jpeg_hash",
    "order", "side", "unclaimed", "trial", "duplicate", "interrupted",
])
def test_calibration_checks_source_inside_even_a_matching_manifest(tmp_path, monkeypatch, damage):
    def offline(folder, **_):
        paths = [page(folder / f"page_{n:04d}.tif", seed=50 + n) for n in (1, 2)]
        (folder / "sane.json").write_text(json.dumps({"pages": [jpeg_page(p) for p in paths]}))
        return paths

    monkeypatch.setattr(capture, "scan_pages", offline)
    report = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True)
    args = tmp_path, report["session"], report["id"]
    folder = tmp_path / "calibration" / report["session"] / report["id"]
    assert report["usable"] and calibration_files.intact(folder, report) and calibration.review_edges(*args)
    first = folder / "page_0001.tif"
    jpeg = first.with_suffix(".jpg")
    info = report["driver"]["pages"][0]
    if damage == "missing":
        jpeg.unlink()
    elif damage in ("short", "other"):
        jpeg.write_bytes(jpeg.read_bytes()[:128] if damage == "short" else (folder / "page_0002.jpg").read_bytes())
        # Even consistent byte counts and hashes cannot prove that these are the TIFF's pixels.
        info.update(bytes=jpeg.stat().st_size, sha256=scanner_evidence.digest(jpeg))
    elif damage == "dpi":
        with Image.open(jpeg) as image:
            image.save(first, dpi=(600, 600))
        info["tiff_sha256"] = scanner_evidence.digest(first)
    elif damage == "interrupted":
        (folder / ".receipt-interrupted").write_bytes(b'{"usable":')
    elif damage == "unclaimed":
        del info["transfer"]
    elif damage == "trial":
        info.update(initial_lines=1150, card_crosses_paper_end=True, backing_checked_from=1180)
    elif damage != "duplicate":
        info.update({"bytes": {"bytes": info["bytes"] + 10}, "height": {"received_lines": 1182},
                     "width": {"width": 1297}, "jpeg_lines": {"jpeg_lines": 1180}, "hash": {"tiff_sha256": "f" * 64},
                     "jpeg_hash": {"jpeg_sha256": "f" * 64}, "order": {"page": 2}, "side": {"side": "back"}}[damage])
    driver = json.dumps(report["driver"])
    (folder / "sane.json").write_text('{"pages": [], ' + driver[1:] if damage == "duplicate" else driver)

    # Older writers signed whatever was present when analysis started, including bad input.
    files = {p.name: scanner_evidence.digest(p) for p in folder.iterdir() if p.name != "report.json"}
    report["evidence"] = {"sha256": calibration_files._checksum(report, files), "files": files}
    (folder / "report.json").write_text(json.dumps(report))
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["comparison"]["paused"] and state["unfinished"][0]["id"] == folder.name
    assert not calibration.review_edges(*args) and not any(calibration.source_view(*args, n) for n in (1, 2))

    # The same inputs must stop a new pass before publication and remain on disk.
    for path in folder.iterdir():
        if path.name.startswith(("raw_", "saved_", "crop_", "report.")):
            path.unlink()
    originals = {p: scanner_evidence.digest(p) for p in folder.iterdir()}
    with pytest.raises(capture.CaptureError):
        calibration.analyse_run(folder, json.loads((folder / "request.json").read_text()),
                                sorted(folder.glob("page_*.tif")), [])
    assert not (folder / "report.json").exists()
    assert all(scanner_evidence.digest(p) == value for p, value in originals.items())


def test_stop_after_last_measurement_keeps_an_unpublished_capture(tmp_path, monkeypatch):
    stop = threading.Event()

    def last(stage, position, count):
        if stage == "measure" and position == count:
            stop.set()

    def offline(folder, **_):
        return [page(folder / f"page_{n:04d}.tif", seed=n) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", offline)
    with pytest.raises(capture.CaptureError, match="stopped"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True,
                              stop_event=stop, on_progress=last)
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["unfinished"][0]["pages"] == 2
    assert not list(tmp_path.rglob("report.json"))


@pytest.mark.parametrize("conflict", ["receipt", "pair", "issues"])
def test_legacy_warnings_and_interrupted_receipts_prevent_ranking(earlier, tmp_path, conflict):
    report = historical(earlier)
    if conflict == "receipt":
        (earlier / ".receipt-incomplete").write_text('{"usable":')
    elif conflict == "pair":
        report["pages"][1]["pair_issue"] = "Different cards"
    else:
        report["issues"] = ["Different cards"]
    (earlier / "report.json").write_text(json.dumps(report))
    state = calibration.history(tmp_path)
    assert not state["runs"] and state["comparison"]["paused"]


@pytest.mark.parametrize("width,hits,allowed", [(0, 0, True), (0, 1, False), (2, 5, False)])
def test_no_legacy_band_and_no_detection_agree_without_clearing_warnings(earlier, monkeypatch, width, hits, allowed):
    report = historical(earlier)
    report.update(usable=False, issues=["Earlier orientation warning"])
    for face in report["pages"]:
        face["bands"] = {}
    original = calibration.analyse_pair

    def replay(*args, **kwargs):
        pair = original(*args, **kwargs)
        for face in pair:
            face["bands"] = {"left": {"width": width, "hits": hits, "mm": width * 25.4 / 300}}
        return pair

    monkeypatch.setattr(calibration, "analyse_pair", replay)
    assert calibration_files.intact(earlier, report) is allowed
    assert not report["usable"] and report["issues"] == ["Earlier orientation warning"]


@pytest.mark.parametrize("warning", ["decoder", "unavailable", "backing"])
def test_coverage_warning_keeps_a_faithful_preview_out_of_recommendations(tmp_path, monkeypatch, warning):
    def offline(folder, **_):
        paths = [page(folder / f"page_{n:04d}.tif", seed=210 + n) for n in (1, 2)]
        receipt = {"pages": [jpeg_page(p) for p in paths], "verified_window_px": [625, 0, 1296, 1181]}
        if warning == "backing":
            receipt["pages"][0]["expected_lines"] = 1130
        (folder / "sane.json").write_text(json.dumps(receipt))
        return paths

    def verify(data, size, *, required, rows):
        assert required
        if warning == "decoder":
            raise RuntimeError("Premature end of data segment")
        if warning == "unavailable":
            raise calibration_files.strict_jpeg.Unavailable("Strict decoder unavailable")

    monkeypatch.setattr(capture, "scan_pages", offline)
    monkeypatch.setattr(calibration_files.strict_jpeg, "verify", verify)
    monkeypatch.setattr(scanner_evidence, "_checked_tail", lambda *a, **k: False)
    report = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, operator_confirmed=True)
    assert not report["usable"] and "inspection only" in report["issues"][0]
    folder = tmp_path / "calibration" / report["session"] / report["id"]
    # Reopening a previously eligible report must apply the same hold without editing the archive.
    previous = historical(folder)
    previous.update(usable=True, issues=[])
    path = folder / "report.json"
    path.write_text(json.dumps(previous))
    before = scanner_evidence.digest(path)
    run, = calibration.history(tmp_path)["runs"]
    assert not run["usable"] and run["issues"] == report["issues"]
    args = tmp_path, report["session"], report["id"]
    assert calibration.review_edges(*args) and all(calibration.source_view(*args, n) for n in (1, 2))
    assert scanner_evidence.digest(path) == before


def test_early_full_width_trial_replays_the_crossing_without_assuming_compact_repairs(tmp_path, monkeypatch):
    from card_grading import epson_trial

    driver = {"verified_window_px": epson_trial.WINDOW, "pages": []}
    for i in (1, 2):
        jpeg = tmp_path / f"page_{i:04d}.jpg"
        Image.new("RGB", (2592, 2362), (i, 20, 30)).save(jpeg, quality=100)
        with Image.open(jpeg) as image:
            image.save(jpeg.with_suffix(".tif"), dpi=(600, 600))
        driver["pages"].append({"transfer": "JPEG", "bytes": jpeg.stat().st_size, "width": 2592,
                                "jpeg_table_match": 100, "expected_lines": 2362, "received_lines": 2362})
    first = driver["pages"][0]
    first.update(expected_lines=2146, initial_lines=2146, card_crosses_paper_end=True, backing_checked_from=2176)
    request = {"id": "a" * 32, "device": DEVICE, "reference": "b" * 32, "trial_top_codes": [-50, -50]}
    report = dict(request, pages=[{"number": i, "pixels": [2592, 2362]} for i in (1, 2)],
                  summary={}, driver=driver, dpi=600, restored_top_codes=[0, 0])
    restored = dict(request, trial=request["trial_top_codes"], original=[0, 0])
    for key, data in (("request", request), ("restored", restored), ("sane", driver)):
        (tmp_path / f"{key}.json").write_text(json.dumps(data))
    assert not calibration_files.intact(tmp_path, report)  # A blank frame cannot prove a crossing.
    monkeypatch.setattr(epson_trial, "crosses_paper_end", lambda image, end: end == 2146)
    assert calibration_files.intact(tmp_path, report)
    first["backing_checked_from"] -= 1
    (tmp_path / "sane.json").write_text(json.dumps(driver))
    assert not calibration_files.intact(tmp_path, report)
    first["backing_checked_from"] += 1
    del first["initial_lines"]
    (tmp_path / "sane.json").write_text(json.dumps(driver))
    assert not calibration_files.intact(tmp_path, report)
