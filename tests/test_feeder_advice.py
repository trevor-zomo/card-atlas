"""Operator messages must preserve evidence without directing a second pass. No scanner or network."""

from importlib.resources import files
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from card_grading import capture, capture_quality, card_driver, sane_client, scan_backing
from card_grading.app_settings import Job
from test_confidence import review
from test_scan_backing import measured, pair, record


def test_feeder_intro_checks_stock_before_suggesting_any_feed_direction():
    html = files("card_grading").joinpath("app_static", "index.html").read_text(encoding="utf-8")
    intro = html.split('id="from-feeder"', 1)[1].split('id="feed-modes"', 1)[0]
    assert "Short edge first" not in intro and "Long edge first" not in intro
    for label in ("uncoated paper", "thick", "glossy", "protected", "Photos or Folder", "plastic"):
        assert label in intro


def assert_stop(text):
    assert all(word in text for word in ("Stop.", "missing or damaged", "saved originals", "Do not reload",
                                         "No automatic retry", "fresh confirmation"))
    assert text.count("No automatic retry") == 1
    assert "separate the cards" not in text and "try again" not in text.lower()


def test_jam_keeps_pair_number_and_distinguishes_normal_feeder_end(tmp_path, monkeypatch):
    jam = Mock(return_value=sane_client.SANE_STATUS_JAMMED)
    monkeypatch.setattr(card_driver, "_image_reader", lambda *a, **kw: (jam, "v2"))
    with pytest.raises(RuntimeError, match="pair 2") as error:
        card_driver.receive_pair(None, None, tmp_path, 600, {"pages": [{}, {}]}, 0, 0)
    jam.assert_called_once()
    text = str(error.value)
    assert_stop(text)
    assert "jam or double feed" in text and "completed pages were kept" in text
    lib = SimpleNamespace(sane_strstatus=lambda code: b"Jammed" if code == 6 else b"Out of documents")
    assert_stop(sane_client._strstatus(lib, sane_client.SANE_STATUS_JAMMED))
    end = sane_client._strstatus(lib, sane_client.SANE_STATUS_NO_DOCS)
    assert end == "Out of documents" and capture._is_normal_feeder_end(7, end)


def test_interrupted_transfer_keeps_bytes_and_requires_a_new_confirmation(tmp_path, monkeypatch):
    def partial(folder, *args, **kwargs):
        (folder / "page_0001.raw.part").write_bytes(b"interrupted")
        raise capture.CaptureError("Paper jam")

    fake = Mock(side_effect=partial)
    monkeypatch.setattr(capture, "scan_pages", fake)
    options = dict(device="epsonds:net:pretend", operator_confirmed=True, request_id="single-pass")
    with pytest.raises(capture.CaptureError, match="Paper jam") as error:
        capture.scan_into_library(tmp_path, "Box", **options)
    assert_stop(str(error.value))
    folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert (folder / "page_0001.raw.part").read_bytes() == b"interrupted"
    with pytest.raises(capture.CaptureError, match="already requested"):
        capture.scan_into_library(tmp_path, "Box", **options)
    fake.assert_called_once()


def test_feeder_review_never_suggests_feeding_a_sleeve_or_retrying_the_card(tmp_path, monkeypatch):
    codes = ("glare", "corner", "edge", "blur")
    monkeypatch.setattr(capture_quality, "visual", lambda *a: [capture_quality.issue(code, "front") for code in codes])
    images = {"front": Image.new("RGB", (100, 150)), "back": None}
    camera = capture_quality.inspect_pair(tmp_path, images, {}, [])
    assert "light" in camera[0]["advice"] and "Retake" in camera[-1]["advice"]
    feed = capture_quality.inspect_pair(tmp_path, images, {}, [], feeder=True)
    assert [flag["code"] for flag in feed] == [*codes, "missing"]
    for flag in feed:
        assert "saved original" in flag["advice"]
        assert not any(command in flag["advice"] for command in ("tilt the sleeve", "opposite edge", "feed this"))
    assert "plastic out of the feeder" in feed[0]["advice"]
    assert "Do not reload" in feed[-1]["advice"] and "fresh confirmation" in feed[-1]["advice"]


def test_review_keeps_resolution_and_measurement_without_a_handling_instruction():
    for fields in ({"corners_seen": "1"}, {"feed_edge_ceilings": "null"}):
        finding = review(**fields)
        assert finding["action"] == "rescan"
        assert "saved originals" in finding["advice"] and "600 dpi" in finding["advice"]
        assert "opposite edge" not in finding["advice"] and "Rescan both" not in finding["advice"]
    row = record(measured(cut=True))
    coverage = scan_backing.coverage([row], [pair("top")], (scan_backing.SITES,))
    action, detail = scan_backing.advice(row | coverage)
    assert action == "rescan" and "4 of 8" in detail and "0.5 mm" in detail
    assert "original pages" in detail and "opposite edge" not in detail


@pytest.mark.parametrize("kind", ["scan", "import"])
def test_gap_in_a_complete_looking_pair_stops_only_the_feeder(tmp_path, monkeypatch, kind):
    # The missing side can occur before the first apparently complete but mismatched pair.
    monkeypatch.setattr(capture_quality, "visual", lambda *a: [])
    pages = []
    for name, color in (("front", "red"), ("back", "green")):
        file = tmp_path / (name + ".png")
        Image.new("RGB", (100, 150), color).save(file)
        pages.append(capture.CroppedPage(file, "", None, None, "", "", ""))
    job = Job("Check", True, lane="scan", kind=kind)
    job.keep_load.set()
    app = SimpleNamespace(library=tmp_path, _closed=Event())
    check = capture_quality.load_review(app, job, {"check_before_add": True})
    warning, = check([pages], [False], 0)[1]
    assert warning["code"] == "pair" and "A page may be missing" in warning["advice"]
    if kind == "scan":
        assert warning["advice"].startswith("Stop.")
        assert "Do not reload" in warning["advice"] and "saved originals" in warning["advice"]
        assert "fresh confirmation" in warning["advice"] and "No automatic retry" in warning["advice"]
    else:
        assert warning["advice"] == "A page may be missing. Check the order of this load."
