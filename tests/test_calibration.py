"""Feeder calibration uses generated pages only. No test needs a physical device."""

import hashlib
import json
import threading

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import calibration, capture, card_driver, scans  # noqa: E402

BACKING = (198, 207, 215)
DEVICE = "epsonds:libusb:001:003"


def page(path, gap=12, *, turn=False, seed=10, angle=0, dpi=300, full=False):
    # A deliberately asymmetric print distinguishes turning a card from repeating the first pass.
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    art = Image.fromarray(np.random.default_rng(seed).integers(0, 256, (20, 16, 3), dtype=np.uint8))
    card.paste(art.resize((670, 970)), (40, 40))
    card = card.transpose(Image.Transpose.ROTATE_90 if turn else Image.Transpose.ROTATE_270)
    card = card.resize((round(3.5 * dpi), round(2.5 * dpi))).rotate(
        angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING)
    scan = Image.new("RGB", (round(dpi * (8.5 if full else 4.32)), round(dpi * 3.94)), "white")
    scan.paste(BACKING, (0, 0, scan.width, card.height + 40))
    scan.paste(card, ((scan.width - card.width) // 2, gap))
    scan.save(path, dpi=(dpi, dpi))
    return path


def test_raw_contacts_are_per_face_and_jpeg_counts_follow_grading(tmp_path):
    first = page(tmp_path / "page_0001.tif", -10)
    second = page(tmp_path / "page_0002.tif", 12, seed=11)
    original = [hashlib.sha256(p.read_bytes()).digest() for p in (first, second)]
    left, right = calibration.analyse_pair(tmp_path, 300)
    assert [hashlib.sha256(p.read_bytes()).digest() for p in (first, second)] == original
    assert left["status"] == "contact" and left["flagged"] and left["raw"]["mm"] == 0
    assert right["status"] == "clear" and not right["flagged"]
    assert right["raw"]["mm"] == pytest.approx(12 * 25.4 / 300, abs=0.001)
    assert 0.15 < right["saved"]["mm"] < right["raw"]["mm"]
    assert right["corners"] == 2 and right["excluded_edge"]
    assert all((tmp_path / name).is_file() for name in ("crop_1.jpg", "raw_2.png", "saved_2.png"))


def test_sloping_edge_and_tight_crop_are_distinguished(tmp_path, monkeypatch):
    source = page(tmp_path / "page_0001.tif", gap=12, angle=1.5)
    result, _ = calibration._page(source, 1, 300)
    assert abs(result["raw"]["left_mm"] - result["raw"]["right_mm"]) > 1.5
    source = page(source)
    extract = capture.isolate_card

    def overcrop(image):
        card, note = extract(image)
        return card.crop((0, 0, card.width - 9, card.height)), note

    monkeypatch.setattr(capture, "isolate_card", overcrop)
    result, _ = calibration._page(source, 1, 300)
    assert not result["flagged"] and result["raw"]["clear"]
    assert result["status"] == "crop" and result["saved"]["mm"] == 0


@pytest.mark.parametrize("full,dpi", [(False, 300), (True, 600)])
def test_all_raw_margins_exclude_padded_rows(tmp_path, full, dpi):
    path = page(tmp_path / "page_0001.tif", gap=12, full=full, dpi=dpi)
    result, _ = calibration._page(path, 1, dpi)
    side = (result["pixels"][0] - round(dpi * 3.5)) / 2
    for edge, pixels in {"leading": 12, "trailing": 28, "left": side, "right": side}.items():
        assert result["margins_mm"][edge] == pytest.approx(pixels * 25.4 / dpi, abs=0.001)


def test_blank_pretrimmed_and_wrong_dpi_have_no_invented_measurements(tmp_path):
    path = tmp_path / "page_0001.tif"
    for size, dpi in [((1296, 1181), 300), ((1050, 750), 300), ((1296, 1181), 600)]:
        Image.new("RGB", size, "white").save(path, dpi=(dpi, dpi))
        info, score = calibration._page(path, 1, 300)
        assert info["status"] == "unknown" and score is None and "raw" not in info


def test_reloading_and_turning_the_same_test_card(tmp_path, monkeypatch):
    turn = False

    def scanner(folder, **options):
        assert options["calibration"] and options["duplex"] and not options["driver_crop"]
        assert options["scan_area_mm"] == capture.DEFAULT_SCAN_AREA_MM
        return [page(folder / f"page_{n:04d}.tif", turn=turn, seed=50 + n) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", scanner)
    initial = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE)
    assert initial["usable"]
    session = initial["session"]
    with pytest.raises(capture.CaptureError, match="same scanner"):
        calibration.scan_pass(tmp_path, session, "300-card", "B", "other")
    wrong = calibration.scan_pass(tmp_path, session, "300-card", "B", DEVICE)
    assert not wrong["usable"] and "180" in wrong["issues"][0]
    assert not calibration.history(tmp_path)["comparison"]["pairs"]
    turn = True
    repeat = calibration.scan_pass(tmp_path, session, "300-card", "B", DEVICE)
    assert repeat["usable"]
    after = calibration.history(tmp_path)
    assert after["runs"] == [json.loads(json.dumps(r)) for r in (initial, wrong, repeat)]
    assert len(after["comparison"]["pairs"]) == 1 and not after["comparison"]["leaders"]
    assert not (tmp_path / "cards.csv").exists() and not (tmp_path / "images").exists()


def test_cannot_score_missing_or_unverified_pages(tmp_path, monkeypatch):
    def partial(folder, **options):
        return [page(folder / "page_0001.tif")]

    monkeypatch.setattr(capture, "scan_pages", partial)
    with pytest.raises(capture.CaptureError, match="both sides"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE)
    assert list(tmp_path.glob("calibration/*/*/page_0001.tif"))
    assert calibration.history(tmp_path)["runs"] == []
    stop = threading.Event()
    stop.set()
    with pytest.raises(capture.CaptureError, match="stopped"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, stop_event=stop)

    def ignored_full_area(folder, **options):
        assert options["scan_area_mm"] is None
        return [page(folder / f"page_{n:04d}.tif") for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", ignored_full_area)
    result = calibration.scan_pass(tmp_path, "new", "300-full", "A", DEVICE)
    assert not result["usable"] and "width" in result["issues"][0]


def test_optional_card_driver_history_and_missing_confirmation(tmp_path, monkeypatch):
    plugin = tmp_path / "driver.so"
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    assert len(calibration.history(tmp_path)["profiles"]) == 4
    assert not calibration.available("300-overscan")
    plugin.touch()
    assert calibration.available("300-overscan")
    confirm = False

    def scanner(folder, **options):
        assert options["card_mode"] == "overscan" and options["calibration"]
        assert options["scan_area_mm"] == (110, 100) and not options["driver_crop"]
        if confirm:
            (folder / "sane.json").write_text(json.dumps({
                "backend": "epsonds-card-v1", "mode": "overscan", "overscan_requested": True,
                "overscan_advertised": True, "pages": [{"expected_lines": 1182, "received_lines": 1182}] * 2,
            }))
        return [page(folder / f"page_{n:04d}.tif", seed=50 + n) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", scanner)
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        calibration.scan_pass(tmp_path, "new", "300-overscan", "A", DEVICE)
    assert not calibration.history(tmp_path)["runs"]
    confirm = True
    report = calibration.scan_pass(tmp_path, "new", "300-overscan", "A", DEVICE)
    assert report["usable"]
    plugin.unlink()
    history = calibration.history(tmp_path)
    assert not history["card_driver"] and history["runs"][0]["id"] == report["id"]
    assert "300-overscan" in {p["id"] for p in history["profiles"]}
    assert not calibration.available("300-overscan")


def _check(serial="unit1", value=b"d000", speeds=(), overscan=True):
    return {"model": "FF-680W", "scanner_id": serial, "speeds": list(speeds), "overscan": overscan,
            "positions": {key: card_driver._position(b"d-20d030", value) for key in ("front", "back", "origin")},
            "warning": ""}


def test_hardware_history_keeps_original_positions_by_device_identity(tmp_path, monkeypatch):
    network = "epsonds:net:127.0.0.1"
    replies = iter([_check(value=b""), _check(), _check(value=b"d-05"), _check("other"), _check(None)])
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: next(replies))
    calibration.inspect_hardware(tmp_path, DEVICE)
    assert calibration.history(tmp_path)["inspections"][DEVICE]["baseline"] is None
    original = calibration.inspect_hardware(tmp_path, DEVICE)
    latest = calibration.inspect_hardware(tmp_path, network)
    assert calibration.history(tmp_path)["inspections"][network] == {"baseline": original, "latest": latest}
    replacement = calibration.inspect_hardware(tmp_path, DEVICE)
    assert calibration.history(tmp_path)["inspections"][DEVICE]["baseline"] == replacement
    calibration.inspect_hardware(tmp_path, network)
    folder = tmp_path / "calibration" / "hardware"
    assert len(list(folder.glob("*.json"))) == 5
    (folder / ("a" * 32 + ".json")).write_text("broken")
    (folder / ("b" * 32 + ".json")).symlink_to(folder / (original["id"] + ".json"))
    data = calibration.history(tmp_path)
    assert data["inspections"][network]["baseline"] is None and not data["runs"] and not data["sessions"]
    assert json.loads((folder / (original["id"] + ".json")).read_text()) == original
    assert not (tmp_path / "cards.csv").exists()


def test_calibration_speeds_require_matching_check_and_separate_results(tmp_path, monkeypatch):
    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "backend.so")
    card_driver.PLUGIN.touch()
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: _check(speeds=["fast"], overscan=False))
    calls = []

    def scanner(folder, **options):
        calls.append(options["card_speed"])
        (folder / "sane.json").write_text(json.dumps({
            "backend": "epsonds-card-v1", "mode": "native", "overscan_requested": False, "speed": calls[-1],
            "pages": [{"expected_lines": 1182, "received_lines": 1182}] * 2,
        }))
        return [page(folder / f"page_{n:04d}.tif", turn=len(calls) > 1, seed=50 + n) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", scanner)
    with pytest.raises(capture.CaptureError, match="feed speeds"):
        calibration.scan_pass(tmp_path, "new", "300-native-fast", "A", DEVICE)
    report = calibration.inspect_hardware(tmp_path, DEVICE)
    for profile, selected in [("300-native-slow", DEVICE), ("300-native-fast", "epsonds:net:127.0.0.1"),
                              ("300-overscan-fast", DEVICE)]:
        with pytest.raises(capture.CaptureError):
            calibration.scan_pass(tmp_path, "new", profile, "A", selected)
    assert not calls
    profiles = {p["id"] for p in calibration.history(tmp_path)["profiles"]}
    assert "300-native-fast" in profiles and "300-native-slow" not in profiles
    first = calibration.scan_pass(tmp_path, "new", "300-native-fast", "A", DEVICE)
    assert first["inspection_id"] == report["id"]
    calibration.scan_pass(tmp_path, first["session"], "300-native", "B", DEVICE)
    assert not calibration.history(tmp_path)["comparison"]["pairs"]
    calibration.scan_pass(tmp_path, first["session"], "300-native-fast", "B", DEVICE)
    assert calls == ["fast", "default", "fast"]
    pair, = calibration.history(tmp_path)["comparison"]["pairs"]
    assert pair["profile"] == "300-native-fast"


def test_comparison_requires_both_directions_and_does_not_break_ties():
    def run(profile, edge, status="clear", usable=True):
        return {"profile": profile, "edge": edge, "usable": usable, "pages": [
            {"status": status, "corners": 4}, {"status": "clear", "corners": 4}]}

    runs = [run("300-card", "A"), run("300-card", "B", "contact"), run("600-card", "A")]
    assert not calibration._comparison(runs)["leaders"]
    runs.append(run("600-card", "B"))
    assert calibration._comparison(runs)["leaders"] == ["600-card"]
    runs.append(run("300-card", "B"))
    assert calibration._comparison(runs)["leaders"] == ["300-card", "600-card"]
    runs.append(run("600-card", "B", usable=False))
    assert not calibration._comparison(runs)["leaders"]


def test_large_scan_blocks_preserve_original_contrast_thresholds():
    pixels = np.random.default_rng(2).integers(0, 256, (520, 90, 3), dtype=np.uint8)
    backing = np.array([198.5, 207.0, 215.5])
    expected = np.abs(pixels.astype(np.int16) - backing).max(axis=2).astype(np.uint8)
    assert np.array_equal(scans.background_distance(pixels, backing), expected)


def test_bands_keep_raw_tiff_coordinates_and_track_a_half_turn(tmp_path):
    def pass_with_band(edge, right=False, shift=0):
        for n in (1, 2):
            path = page(tmp_path / f"page_{n:04d}.tif", gap=18, turn=edge == "B", seed=9 + n)
            with Image.open(path) as original:
                image = original.convert("RGB")
            left = (image.width - 1050) // 2
            if shift:
                image.paste(image.crop((left, 18, left + 1050, 768)), (left + shift, 18))
                image.paste(BACKING, (left, 18, left + shift, 768))
            for depth, drop in enumerate((68, 44)):
                x = left + shift + (1049 - depth if right else depth)
                image.paste(tuple(v - drop for v in (245, 245, 238)), (x, 18, x + 1, 768))
            image.save(path, dpi=(300, 300))
        pages = calibration.analyse_pair(tmp_path, 300)
        front = next(p for p in pages if p["side"] == "front")
        assert all(p["side"] == "front" or "bands" not in p for p in pages)
        assert front["bands"]["right" if right else "left"]["width"] == 2
        assert front["bands"]["left"]["page_xy"][0] == pytest.approx(left + shift, abs=1)
        return {"profile": "300-card", "usable": True, "edge": edge, "pages": pages}

    a = pass_with_band("A")
    fixed = pass_with_band("B", shift=3)
    assert not calibration._orientation_issue(a, "B", fixed["pages"])
    pair, = calibration._comparison([a, fixed])["pairs"]
    assert pair["band_checks"] == [{"edge": "left", "result": "page", "offset_px": 3.0}]
    moved = pass_with_band("B", right=True)
    assert calibration._band_checks(a, moved) == [{"edge": "left", "result": "card"}]
    front = next(p for p in moved["pages"] if p["side"] == "front")
    front["bands"]["left"] = front["bands"]["right"]
    uncertain = [{"edge": "left", "result": "inconclusive"}]
    assert calibration._band_checks(a, moved) == uncertain  # Symmetric
    del front["bands"]["left"]
    assert calibration._band_checks(a, moved) == uncertain  # Unseen
    del front["bands"]
    assert calibration._band_checks(a, moved) == uncertain  # A previous format
