"""Feeder calibration uses generated pages only. No test needs a physical device."""

import hashlib
import json
import threading
from pathlib import Path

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


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import benchmark_scans

    def blocked(*args, **kwargs):
        pytest.fail("offline benchmark attempted to use a device or service")

    monkeypatch.setattr(capture, "scan_pages", blocked)
    monkeypatch.setattr(capture, "find_scanner", blocked)
    monkeypatch.setattr(benchmark_scans.grader, "_request_grade", blocked)
    return benchmark_scans


def test_offline_replay_is_repeatable_and_leaves_only_original_pages(tmp_path, monkeypatch, replay):
    pages = [page(tmp_path / f"page_{i:04d}.tif", seed=i) for i in (1, 2)]
    before = [p.read_bytes() for p in pages]
    report = replay.benchmark(tmp_path, repeats=2)
    assert report["pairs"] == report["prepared_pairs"] == 1 and report["dpi"] == 300
    assert report["repeats"] == 2 and all(ms >= 0 for ms in report["milliseconds"].values())
    assert report["sha256"].keys() == {"crops", "assess", "standard", "v7"}
    assert report["sha256"]["standard"] != report["sha256"]["v7"]
    assert str(tmp_path) not in json.dumps(report) and "front_b64" not in json.dumps(report)
    monkeypatch.setattr(capture, "possible_miscut", lambda pair: True)
    held = replay.benchmark(tmp_path, repeats=1)
    assert held["prepared_pairs"] == 0 and held["milliseconds"]["v7"] == 0
    assert held["source_sha256"] == report["source_sha256"] and held["sha256"]["crops"] != report["sha256"]["crops"]
    assert sorted(tmp_path.iterdir()) == pages and [p.read_bytes() for p in pages] == before


def test_replay_rejects_incomplete_or_mixed_runs_and_unstable_output(tmp_path, replay, monkeypatch):
    with pytest.raises(ValueError, match="at least one"):
        replay.benchmark(tmp_path, repeats=0)
    page(tmp_path / "page_0001.tif")
    with pytest.raises(ValueError, match="complete duplex"):
        replay.benchmark(tmp_path)
    other = page(tmp_path / "page_0003.tif", dpi=600)
    with pytest.raises(ValueError, match="consecutive"):
        replay.benchmark(tmp_path)
    second = other.rename(tmp_path / "page_0002.tif")
    with pytest.raises(ValueError, match="same resolution"):
        replay.benchmark(tmp_path)
    page(second, seed=11)
    calls = iter(range(4))
    monkeypatch.setattr(replay.grader, "prepare_grade_images", lambda *a, **kw: {"front_b64": str(next(calls))})
    with pytest.raises(ValueError, match="different results"):
        replay.benchmark(tmp_path, repeats=2)


def test_sloping_edge_and_tight_crop_are_distinguished(tmp_path, monkeypatch):
    source = page(tmp_path / "page_0001.tif", gap=12, angle=1.5)
    result, _ = calibration._page(source, 1, 300)
    assert abs(result["raw"]["left_mm"] - result["raw"]["right_mm"]) > 1.5
    source = page(source)
    extract = capture.PageAnalysis.isolate

    def overcrop(analysis):
        card, note = extract(analysis)
        return card.crop((0, 0, card.width - 9, card.height)), note

    monkeypatch.setattr(capture.PageAnalysis, "isolate", overcrop)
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
                "overscan_advertised": True, "advertised_modes": ["native", "overscan"],
                "verified_window_px": [625, 0, 1296, 1181],
                "pages": [{"expected_lines": 1182, "received_lines": 1182}] * 2,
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


@pytest.mark.parametrize("mode,features", [
    ("software-overscan", {"overscan": False, "crop_overscan": True}),
    ("overscan-end", {"overscan": True, "paper_end": True}),
])
def test_new_overscan_settings_need_matching_inspection_and_active_window(tmp_path, monkeypatch, mode, features):
    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "backend.so")
    card_driver.PLUGIN.touch()
    calls = []
    profile = "300-" + mode
    window = None

    def scanner(folder, **options):
        calls.append(options["card_mode"])
        assert options["calibration"] and not options["driver_crop"]
        (folder / "sane.json").write_text(json.dumps({
            "backend": "epsonds-card-v1", "mode": mode, "overscan_requested": True,
            "overscan_advertised": features["overscan"], "advertised_modes": card_driver.supported_modes(features),
            "verified_window_px": window,
            "pages": [{"expected_lines": 1182, "received_lines": 1182}] * 2,
        }))
        return [page(folder / f"page_{n:04d}.tif", seed=25 + n, gap=0) for n in (1, 2)]

    monkeypatch.setattr(capture, "scan_pages", scanner)
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: _check())
    calibration.inspect_hardware(tmp_path, DEVICE)
    assert profile not in {p["id"] for p in calibration.history(tmp_path)["profiles"]}
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: _check() | features)
    other = "epsonds:net:127.0.0.1"
    check = calibration.inspect_hardware(tmp_path, other)
    assert profile in {p["id"] for p in calibration.history(tmp_path)["profiles"]}
    for device in (DEVICE, "epsonds:libusb:001:999"):
        with pytest.raises(capture.CaptureError, match="overscan"):
            calibration.scan_pass(tmp_path, "new", profile, "A", device)
    assert not calls
    for invalid in (None, [625, 1, 1296, 1181], [625, 0, 1296, 1], [625, False, 1296, 1181]):
        window = invalid
        with pytest.raises(capture.CaptureError, match="did not confirm"):
            calibration.scan_pass(tmp_path, "new", profile, "A", other)
    assert not calibration.history(tmp_path)["runs"]
    window = [625, 0, 1296, 1181]
    result = calibration.scan_pass(tmp_path, "new", profile, "A", other)
    assert result["inspection_id"] == check["id"] and result["driver"]["verified_window_px"] == window
    assert result["summary"]["contact"] == 2 and result["summary"]["clear"] == 0
    assert calls == [mode] * 5
    # A later check can remove support. The old result must remain inspectable.
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: _check())
    calibration.inspect_hardware(tmp_path, other)
    saved = calibration.history(tmp_path)
    assert profile in {p["id"] for p in saved["profiles"]}
    assert mode not in saved["inspections"][other]["latest"]["card_modes"]
    with pytest.raises(capture.CaptureError, match="overscan"):
        calibration.scan_pass(tmp_path, result["session"], profile, "B", other)
    assert len(calls) == 5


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


@pytest.mark.parametrize("colour", [(198.5, 207.0, 215.5), (0, 127, 255), (1.5, 254.5, 0.5)])
def test_large_scan_blocks_preserve_original_contrast_thresholds(colour):
    pixels = np.random.default_rng(2).integers(0, 256, (513, 90, 3), dtype=np.uint8)[:, ::-1]
    backing = np.array(colour)
    expected = np.abs(pixels.astype(np.int16) - backing).max(axis=2).astype(np.uint8)
    assert np.array_equal(scans.background_distance(pixels, backing), expected)
    assert np.array_equal(scans.background_distance(pixels.astype(np.int16), backing), expected)


def test_sleeve_mask_preserves_half_step_distance_and_signed_warmth_across_strips():
    # The first stripe is 35.5 levels away, the next 34.5. The last is cool glare.
    pixels = np.empty((2 * scans.STRIP_ROWS + 1, 90, 3), np.uint8)
    pixels[:, :30] = (163, 195, 172)
    pixels[:, 30:60] = (164, 195, 172)
    pixels[:, 60:] = (224, 225, 239)
    backing = capture.FeederBacking(np.array([198.5, 199.0, 200.5]), np.zeros(len(pixels), bool))
    mask = capture._sleeve_card_mask(pixels, backing)
    assert np.all(mask[:, :30] == 255)
    assert np.all(mask[:, 30:] == 0)


def test_feeder_mask_and_clipping_share_one_page_specific_backing(tmp_path, monkeypatch):
    original = capture._backing
    observed = []

    def measure(scan):
        observed.append(scan.shape)
        return original(scan)

    monkeypatch.setattr(capture, "_backing", measure)
    for gap, warning in ((12, ""), (-10, capture.NOTE_CUT_OFF)):
        with Image.open(page(tmp_path / "card.tif", gap=gap)) as scan:
            _, note = capture.isolate_card(scan)
            assert note == warning
    assert len(observed) == 2


def test_calibration_reuses_full_page_fit_but_rechecks_a_long_scan(tmp_path, monkeypatch):
    original = capture.feeder_card_mask
    heights = []

    def measure(scan, found):
        heights.append(len(scan))
        return original(scan, found)

    monkeypatch.setattr(capture, "feeder_card_mask", measure)
    source = page(tmp_path / "page_0001.tif")
    result, _ = calibration._page(source, 1, 300)
    assert result["status"] == "clear" and heights == [1182]

    # Keep the same first card but add a second one below the 120 mm calibration window.
    with Image.open(source) as scan:
        long = Image.new("RGB", (scan.width, 2 * scan.height), "white")
        long.paste(scan, (0, 0))
        long.paste(scan, (0, scan.height))
    long.save(source, dpi=(300, 300))
    result, score = calibration._page(source, 1, 300)
    assert result["status"] == "unknown" and score is None
    assert "2 cards" in result["detail"]


def test_padding_threshold_requires_all_channels_and_allows_two_percent_noise():
    scan = np.full((5, 100, 3), BACKING, dtype=np.uint8)
    scan[1:4] = capture.PADDING_MIN_VALUE
    scan[2, :2, 1] -= 1
    scan[3, :3, 2] -= 1
    found = capture._backing(scan)
    assert found.padding_rows.tolist() == [False, True, True, False, False]
    assert np.array_equal(capture.feeder_card_mask(scan, found), capture.feeder_card_mask(scan))
    assert capture._backing(np.full_like(scan, 255)) is None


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


def test_projected_tip_requires_sustained_contact_without_counting_a_speck():
    pixels = np.full((60, 750, 3), BACKING, np.uint8)
    pixels[14:] = 20
    pixels[0, 4] = 20
    at_end = calibration._clearance(pixels, np.array(BACKING), 300)
    assert at_end["tight_px"] == 14
    pixels[:14, -6:] = 20
    clipped = calibration._clearance(pixels, np.array(BACKING), 300)
    assert clipped["tight_px"] == 0 and clipped["px"] == 14 and not clipped["clear"]
    assert calibration._clearance(pixels[:1], np.array(BACKING), 300) is None


def _ten_pages(*, turn=False, flip=False, order=range(10), feed="short"):
    """Distinct artwork per face, independent of the face and card order in this pass."""
    pages = []
    for card in order:
        for face in ([1, 0] if flip else [0, 1]):
            source = f"card {card} face {face}".encode()
            hashes = [hashlib.sha256(source + suffix).hexdigest() for suffix in (b"A", b"B")]
            pages.append({"number": len(pages) + 1, "pixels": [1296, 1182], "status": "contact", "feed": feed,
                          "fingerprint": hashes[int(turn)], "rotated": hashes[1 - int(turn)],
                          "corners": 2, "reasons": {"tl": "leading_edge", "tr": "leading_edge"}})
    return pages


def _ten_scanner(monkeypatch, pages):
    def scanner(folder, **options):
        assert options["calibration_cards"] == 10 and options["duplex"] and not options["driver_crop"]
        paths = []
        for i in range(1, len(pages) + 1):
            paths.append(folder / f"page_{i:04d}.tif")
            paths[-1].touch()
            if options["on_pages"]:
                options["on_pages"](i)
        return paths

    monkeypatch.setattr(capture, "scan_pages", scanner)
    monkeypatch.setattr(calibration, "analyse_pair", lambda folder, dpi, pos: pages[2 * pos - 2:2 * pos])


def test_ten_pairs_track_reordered_cards_and_distinct_corners(tmp_path, monkeypatch):
    progress = []
    pages = _ten_pages()
    _ten_scanner(monkeypatch, pages)
    options = dict(card_count=10, feed="short", on_progress=lambda *args: progress.append(args))
    a = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, **options)
    assert a["usable"] and a["summary"]["contact"] == 20
    assert ("scan", 10, 10) in progress and progress[-1] == ("measure", 10, 10)
    session = a["session"]
    assert calibration.history(tmp_path)["sessions"][0]["card_count"] == 10
    assert calibration.artifact(tmp_path, session, a["id"], "page_0020.tif")
    folder = tmp_path / "calibration" / session / a["id"]
    for name in ("page_0021.tif", "page_0000.tif", "crop_0.jpg", "raw_21.png", "other.txt"):
        (folder / name).touch()
        assert calibration.artifact(tmp_path, session, a["id"], name) is None
    with pytest.raises(capture.CaptureError, match="same number"):
        calibration.scan_pass(tmp_path, session, "300-card", "B", DEVICE)
    turned = _ten_pages(turn=True, order=reversed(range(10)))
    turned[1].update(corners=1, reasons=dict(tl="leading_edge", tr="leading_edge", br="unclear"), miscut="review")
    _ten_scanner(monkeypatch, turned)
    b = calibration.scan_pass(tmp_path, session, "300-card", "B", DEVICE, **options)
    assert b["usable"] and b["pages"][0]["card"] == 10 and b["summary"]["cut_reviews"] == [10]
    comparison = calibration.history(tmp_path)["comparison"]
    pair, = comparison["pairs"]
    assert (pair["unique_corners"], pair["complete_cards"], pair["incomplete_cards"]) == (79, 9, [10])
    assert not comparison["leaders"] and not comparison["complementary"]
    assert not capture.catalogue_exists(tmp_path)


def test_twenty_faces_must_agree_before_correcting_an_opposite_face_pass(tmp_path, monkeypatch):
    _ten_scanner(monkeypatch, _ten_pages())
    options = dict(card_count=10, feed="short")
    a = calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, **options)
    opposite = _ten_pages(turn=True, flip=True, order=reversed(range(10)))
    _ten_scanner(monkeypatch, opposite)
    b = calibration.scan_pass(tmp_path, a["session"], "300-card", "B", DEVICE, **options)
    assert b["flipped"] and not b["requested_flipped"] and b["usable"] and b["notice"]
    comparison = calibration.history(tmp_path)["comparison"]
    assert not comparison["pairs"] and not comparison["leaders"]
    match, = comparison["complementary"]
    assert match["unique_corners"] == 80 and match["complete_cards"] == 10
    for changed in ("missing", "one_swap", "wrong_edge", "unknown", "wrong_axis"):
        other = _ten_pages(turn=True, flip=True)
        if changed == "missing":
            other[-1] = _ten_pages(turn=True, flip=True, order=[44])[1]
        elif changed == "one_swap":
            other[-2:] = other[-2:][::-1]
        elif changed == "wrong_edge":
            other[-1] = _ten_pages(flip=True)[-1]
        elif changed == "unknown":
            other[-1]["status"] = "unknown"
        else:
            other[-1]["feed"] = "long"
        _ten_scanner(monkeypatch, other)
        failed = calibration.scan_pass(tmp_path, a["session"], "300-card", "B", DEVICE, **options)
        assert not failed["usable"] and "requested_flipped" not in failed
        assert not any(p.get("card") for p in failed["pages"])


def test_duplicate_partial_or_excess_stack_cannot_score(tmp_path, monkeypatch):
    pages = _ten_pages(order=[0] * 10)
    assert "distinct cards" in calibration._orientation_issue(None, "A", pages)
    assert "uniquely" in calibration._orientation_issue({"pages": _ten_pages(), "feed": "short", "edge": "A"},
                                                       "A", pages)
    for count in (18, 19, 21):
        _ten_scanner(monkeypatch, [None] * count)
        with pytest.raises(capture.CaptureError, match="both sides of ten"):
            calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, card_count=10, feed="short")
    assert not calibration.history(tmp_path)["runs"]
    for count in (0, 2, 9, 11, True, 10.0, "10"):
        assert not calibration.valid_setup(count, "short", False)
    assert not calibration.valid_setup(10, "auto", False)
    assert not calibration.valid_setup(10, "short", "false")


def test_pair_coverage_requires_both_artworks_and_known_corner_locations():
    a = dict(profile="300-card", usable=True, feed="short", edge="A", pages=_ten_pages())
    b = dict(a, edge="B", pages=_ten_pages(turn=True))
    assert calibration._compare_passes(a, b)["unique_corners"] == 80
    b["pages"][-1] = _ten_pages(turn=True)[1]
    assert calibration._compare_passes(a, b) is None  # Right front, wrong back
    b["pages"] = _ten_pages(turn=True)
    b["pages"][-1]["rotated"] = b["pages"][-1]["fingerprint"]
    assert "unique_corners" not in calibration._compare_passes(a, b)
    a["pages"][-1]["rotated"] = a["pages"][-1]["fingerprint"]
    b["pages"][-1] = _ten_pages(turn=True)[1]
    assert "Artwork differs" in calibration._orientation_issue(a, "B", b["pages"])
    a["pages"], b["pages"] = _ten_pages(), _ten_pages(turn=True)
    for reasons in (None, {}, {"tl": "missing", "unknown": "missing"}):
        b["pages"][-1]["reasons"] = reasons
        assert "unique_corners" not in calibration._compare_passes(a, b)
    a["pages"].pop()
    b["pages"].pop()
    assert calibration._compare_passes(a, b) is None
