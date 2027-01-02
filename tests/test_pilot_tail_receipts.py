"""Check 600 dpi pilot tails entirely from saved JPEGs and TIFFs."""
import io
import random

import pytest
from PIL import Image

from card_grading import card_driver, scanner_evidence

WINDOW = list(card_driver.PILOT_WINDOW)
WIDTH, HEIGHT = WINDOW[2:]
END = 2154


def _sample(defect):
    # A standard card ending before PEN, with continuous backing across the end marker.
    raw = Image.new("RGB", (WIDTH, HEIGHT), (198, 207, 215))
    strip = Image.frombytes("L", (WIDTH, HEIGHT - END + 64),
                           random.Random(41).randbytes(WIDTH * (HEIGHT - END + 64)))
    raw.paste(strip.point(lambda v: 199 + v % 15), (0, END - 64))
    bottom = END + 10 if defect == "crossing" else END - 20
    raw.paste((246, 245, 240), (546, bottom - 2100, 2046, bottom))
    if defect == "shadow":
        behind = (546, bottom, 2046, END + 30)
        raw.paste(raw.crop(behind).point(lambda v: v - 60), behind)
    elif defect == "paint":
        raw.paste((201, 205, 209), (1200, END + 12, 1300, END + 40))
    elif defect == "repeat":
        raw.paste(raw.crop((0, END - 16, WIDTH, END)), (0, END + 32))
    elif defect == "sheet":
        raw.paste((248, 243, 239), (546, END + 30, 2046, HEIGHT))
    out = io.BytesIO()
    raw.save(out, "JPEG", quality=100, subsampling=1)
    return out.getvalue()


def _receive(tmp_path, defect):
    data = _sample(defect)
    jpeg, tiff = tmp_path / "page_0001.jpg", tmp_path / "page_0001.tif"
    info = {"width": WIDTH, "expected_lines": END, "transfer": "JPEG", "bytes": len(data)}
    jpeg.write_bytes(data)
    page = card_driver._decode(bytearray(data), WIDTH, END, True, 0, measurements=info,
                               paper_window=(WIDTH, HEIGHT), pilot=True)
    info["received_lines"] = page.height
    page.save(tiff, dpi=(600, 600))
    with Image.open(jpeg) as raw:
        assert page.tobytes() == raw.crop((0, 0, *page.size)).tobytes()
    assert jpeg.read_bytes() == data
    scanner_evidence._check_pair(tiff, jpeg, info, 600, pilot=True, window=WINDOW)
    return tiff, jpeg, info


@pytest.mark.parametrize("defect", ["backing", "crossing", "paint", "repeat", "sheet"])
def test_pilot_replay_checks_the_same_tail_as_decode(tmp_path, defect):
    tiff, jpeg, info = _receive(tmp_path, defect)
    assert info["jpeg_lines"] == HEIGHT
    assert info["received_lines"] == (HEIGHT if defect == "backing" else END)
    if defect != "backing":
        with Image.open(jpeg) as full:
            full.save(tiff, dpi=(600, 600))
        with pytest.raises(scanner_evidence.CaptureError, match="beyond paper end"):
            scanner_evidence._check_pair(tiff, jpeg, info | {"received_lines": HEIGHT}, 600,
                                         pilot=True, window=WINDOW)


def test_pilot_keeps_the_rows_behind_a_shadow_only_with_the_same_clean_start(tmp_path):
    tiff, jpeg, info = _receive(tmp_path, "shadow")
    assert info["received_lines"] == HEIGHT and info["backing_checked_from"] == END + 30
    plain = {k: v for k, v in info.items() if k != "backing_checked_from"}
    for changed in (plain, info | {"backing_checked_from": END}, info | {"backing_checked_from": END + 31}):
        with pytest.raises(scanner_evidence.CaptureError, match="beyond paper end"):
            scanner_evidence._check_pair(tiff, jpeg, changed, 600, pilot=True, window=WINDOW)


@pytest.mark.parametrize("claim", [
    {"card_crosses_paper_end": True, "initial_lines": END, "backing_checked_from": END + 30},
    {"card_crosses_paper_end": 1},
    {"initial_lines": END},
    {"initial_tiff_sha256": "0" * 64},
    {"backing_checked_from": END + 45},
])
def test_pilot_prefix_cannot_carry_a_trial_crossing_claim(tmp_path, claim):
    tiff, jpeg, info = _receive(tmp_path, "crossing")
    with pytest.raises(scanner_evidence.CaptureError, match="trial"):
        scanner_evidence._check_pair(tiff, jpeg, info | claim, 600, pilot=True, window=WINDOW)


def test_trial_settings_cannot_certify_an_ordinary_pilot():
    profile = {"backend": "epsonds-card-v1", "mode": "overscan-end", "img_reader": "v2",
               "pilot_cards": 1, "verified_dpi": 600, "verified_window_px": WINDOW, "verified_color_bits": 24,
               "overscan_requested": True, "advertised_modes": ["overscan-end"],
               "settings": {"adf-crp": 0, "adf-skew": 0, "resolution": 600, "tl-x": 0,
                            "tl-y": 0, "br-x": 110, "br-y": 100},
               **card_driver.Options(detail=True).fields(),
               "pages": [{"transfer": "JPEG", "expected_lines": END, "received_lines": END}] * 2}
    readback = scanner_evidence._private_readback
    assert readback(profile, {}, {}, 600, 2, pilot=True)
    for trial in ({"compact_window": True}, {"extended_window": True}, {"compact_batch": True},
                  {"compact_batch": 0}, {"trial_top_codes": [-50, -50]}, {"trial_top_codes": [-75, -75]}):
        for driver, request, report in ((profile | trial, {}, {}), (profile, trial, {}), (profile, {}, trial)):
            with pytest.raises(scanner_evidence.CaptureError, match="pilot"):
                readback(driver, request, report, 600, 2, pilot=True)
