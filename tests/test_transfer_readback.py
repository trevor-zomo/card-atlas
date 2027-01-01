"""Offline scanner receipts. A saved TIFF or a plausible-looking report alone cannot verify a pass."""

from types import SimpleNamespace

import pytest
from PIL import Image

from card_grading import app, capture, card_driver
from card_grading import scanner_evidence as evidence


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No hardware or models in transfer tests")

    for name in ("list_scanners", "inspect_scanner", "scan_pages", "find_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: True)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)


@pytest.fixture
def pair(tmp_path):
    source = tmp_path / "transfer"
    source.mkdir()
    pages = []
    for i in (1, 2):
        jpeg = source / f"page_{i:04d}.jpg"
        Image.new("RGB", (1296, 1181), (i * 80, 95, 48)).save(jpeg, quality=100)
        with Image.open(jpeg) as frame:
            frame.crop((0, 0, 1296, 1073)).save(jpeg.with_suffix(".tif"), dpi=(300, 300))
        pages.append(dict(transfer="JPEG", expected_lines=1073, received_lines=1073, jpeg_lines=1181,
                          width=1296, bytes=jpeg.stat().st_size, jpeg_table_match=100))
    driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default",
                  advertised_modes=["native", "overscan-end"], overscan_requested=True,
                  verified_window_px=[625, 0, 1296, 1181], verified_dpi=300, verified_color_bits=24,
                  settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100,
                            "resolution": 300, "adf-crp": 0, "adf-skew": 0}, pages=pages,
                  **card_driver.Options(detail=True).fields())
    evidence.atomic_json(source / "sane.json", driver)
    return source, driver


def test_legacy_readback_keeps_originals_but_cannot_certify_untagged_dimensions(pair, tmp_path):
    source, driver = pair
    checked = evidence.archive(source, tmp_path / "good", {})
    assert checked.supports_margins() and checked.verified_transfer
    for key in ("mode", "overscan_requested", "capture_options", "advertised_modes"):
        driver.pop(key)
    for page in driver["pages"]:
        page.pop("expected_lines")
    evidence.atomic_json(source / "sane.json", driver)
    old = evidence.archive(source, tmp_path / "old", {})
    assert old.private and not old.verified_transfer and not old.supports_margins()
    old.verify()


@pytest.mark.parametrize("fault", ["adf-crp", "adf-skew", "tl-y", "br-x", "mode", "report", "paper",
                                   "area", "driver_crop_requested", "pilot", "img_reader", "capture_options"])
def test_disputed_or_mixed_duplex_readback_cannot_certify_files(pair, tmp_path, fault):
    folder, driver = pair
    if fault in driver["settings"]:
        driver["settings"][fault] = 1
    elif fault == "paper":
        driver["pages"][1]["expected_lines"] -= 1
    elif fault == "mode":
        evidence.atomic_json(folder / "request.json", {"profile": "300-native"})
    elif fault == "area":
        evidence.atomic_json(folder / "request.json", {"area_mm": [110, 106]})
    elif fault == "report":
        evidence.atomic_json(folder / "report.json", {"driver": driver})
        for page in driver["pages"]:
            page["expected_lines"] -= 1
    elif fault == "pilot":
        driver["pilot_cards"] = 1
    elif fault == "img_reader":
        driver["img_reader"] = "v1"
    else:
        evidence.atomic_json(folder / "request.json", {fault: True if fault == "driver_crop_requested" else {}})
    evidence.atomic_json(folder / "sane.json", driver)
    with pytest.raises(evidence.CaptureError):
        evidence.archive(folder, tmp_path / "library", {})
    assert not list((tmp_path / "library").rglob("manifest.json"))


@pytest.mark.parametrize("joined", [True, False])
def test_archive_requires_one_complete_epson_stream_even_with_matching_receipt(pair, tmp_path, joined):
    folder, driver = pair
    page = folder / "page_0001.jpg"
    data = page.read_bytes()
    damaged = data * 2 if joined else data[:-2]
    page.write_bytes(damaged)
    driver["pages"][0].update(bytes=len(damaged), sha256=evidence.digest(page))
    evidence.atomic_json(folder / "sane.json", driver)
    with pytest.raises(evidence.CaptureError, match="Invalid Epson JPEG"):
        evidence.archive(folder, tmp_path / "library", {})
    assert page.read_bytes() == damaged


def test_pilot_needs_the_current_normal_exports_before_discovery(tmp_path, monkeypatch):
    binary = tmp_path / "candidate.so"
    binary.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", binary)
    calls = []

    def inspect(args, **kwargs):
        assert args == ["nm", "-g", str(binary)]
        calls.append(args)
        return SimpleNamespace(stdout=binary.read_bytes())

    monkeypatch.setattr(card_driver.subprocess, "run", inspect)
    normal = b"".join(b"0000 T _sane_epsonds_card_" + suffix + b"\n" for suffix in (
        b"prepare_v2", b"window_v1", b"formats_v1", b"options_v1", b"flags_v1", b"read_v2", b"pilot_v1",
        b"applied_v1"))
    binary.write_bytes(normal.replace(b"read_v2", b"read_v1"))
    api = app.CardApp(tmp_path / "library", "", "")
    try:
        assert not api.ping()["ff680w_pilot"]
        with pytest.raises(app.ApiError, match="verified duplex"):
            api.scan(dict(batch="Box", device="epsonds:net:127.0.0.1", resolution=600,
                          single_sided=False, full_area=False, loose_confirmed=True,
                          request_id="no-feed-check", pilot_cards=1), pilot=True)
        assert len(calls) == 1
        binary.write_bytes(normal.replace(b"pilot_v1", b"legacy_v1"))
        assert not api.ping()["ff680w_pilot"]
        binary.write_bytes(normal.replace(b"applied_v1", b"legacy_v1"))
        assert not api.ping()["ff680w_pilot"]
        with pytest.raises(app.ApiError, match="verified duplex"):
            api.scan(dict(batch="Box", device="epsonds:net:127.0.0.1", resolution=600,
                          single_sided=False, full_area=False, loose_confirmed=True,
                          request_id="missing-feeder-readback", pilot_cards=1), pilot=True)
        binary.write_bytes(normal + b"0000 T _sane_epsonds_trial_move_v2\n")
        assert not api.ping()["ff680w_pilot"]
        binary.write_bytes(normal)
        assert api.ping()["ff680w_pilot"]
    finally:
        api.close()


def test_pilot_rejects_contradictory_capabilities_but_allows_unrecorded_legacy_fields():
    driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default", pilot_cards=1,
                  overscan_requested=True, advertised_modes=["overscan-end"], img_reader="v2",
                  verified_dpi=600, verified_color_bits=24, verified_window_px=list(card_driver.PILOT_WINDOW),
                  settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100,
                            "resolution": 600, "adf-crp": 0, "adf-skew": 0},
                  pages=[dict(transfer="JPEG", expected_lines=1600, received_lines=1600)] * 2,
                  **card_driver.Options(detail=True).fields())

    def readback(fields):
        return evidence._private_readback(driver | fields, {}, {}, 600, 2, pilot=True)

    assert readback({})
    assert readback({"formats": ["RAW", "JPEG"], "jpeg_range": [1, 100], "overscan_advertised": True})
    for change in ({"formats": ["RAW"]}, {"formats": "JPEG"}, {"jpeg_range": [1, 90]}, {"jpeg_range": None},
                   {"jpeg_range": [True, 100]}, {"overscan_advertised": False}, {"extended_window": True}):
        with pytest.raises(evidence.CaptureError, match="capabilities"):
            readback(change)
