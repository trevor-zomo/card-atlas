"""Offline pilot regression checks. These tests never load SANE or use a listening socket."""
import ctypes
import io
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from card_grading import card_driver, sane_client, scanner_evidence, strict_jpeg


def _jpeg(size=(256, 256)):
    pixels = random.Random(71).randbytes(size[0] * size[1] * 3)
    out = io.BytesIO()
    Image.frombytes("RGB", size, pixels).save(out, format="JPEG", quality=100, subsampling=1)
    return out.getvalue()


@pytest.mark.parametrize("loss", ["block", "short"])
def test_entropy_loss_keeps_every_supplied_byte_but_cannot_publish_a_pilot_face(tmp_path, loss):
    frame = _jpeg()
    damaged = frame[:65536] + frame[131072:] if loss == "block" else frame[:-4098] + frame[-2:]
    card_driver.check_jpeg_stream(damaged)  # Both markers and all tables survived.
    with Image.open(io.BytesIO(damaged)) as tolerant:
        tolerant.load()
    payload = ctypes.create_string_buffer(damaged)

    def stub(handle, out):
        block = out._obj
        block.data, block.size = ctypes.addressof(payload), len(damaged)
        block.width, block.height, block.jpeg = 256, 256, 1
        return sane_client.SANE_STATUS_EOF

    source = SimpleNamespace(sane_epsonds_card_read_v2=Mock(side_effect=stub))
    report = {"pages": [], "img_reader": "v2", "pilot_cards": 1}
    with pytest.raises(RuntimeError, match="corrupt FF-680W JPEG"):
        card_driver.receive_pair(source, None, tmp_path, 600, report, 0, 0)
    source.sane_epsonds_card_read_v2.assert_called_once()
    part, = tmp_path.iterdir()
    assert part.name == "page_0001.part" and part.read_bytes() == damaged
    assert report["pages"] == [None, None]


@pytest.mark.parametrize("back", [0, 1])
@pytest.mark.parametrize("failure", ["late", "malformed", "limit"])
def test_stopped_second_channel_keeps_complete_first_and_exact_rejected_bytes(
        tmp_path, monkeypatch, failure, back):
    frame = _jpeg((128, 128))
    stopped = frame[:-1] if failure == "malformed" else frame + b"\0"
    blocks = iter([(1 - back, frame, True), (back, stopped[:500], False), (back, stopped[500:], True)])
    buffers = []

    def stub(handle, out):
        side, data, finished = next(blocks)
        block = out._obj
        buffers.append(ctypes.create_string_buffer(data))
        block.data, block.size, block.back = ctypes.addressof(buffers[-1]), len(data), side
        block.width, block.height, block.jpeg = 128, 128, 1
        return sane_client.SANE_STATUS_EOF if finished else sane_client.SANE_STATUS_GOOD

    ticks = iter([0, 1, 2, 92 if failure == "late" else 3])
    monkeypatch.setattr(card_driver, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    if failure == "limit":
        monkeypatch.setattr(card_driver, "MAX_BYTES", len(frame))
    source = SimpleNamespace(sane_epsonds_card_read_v2=Mock(side_effect=stub))
    report = {"pages": [], "img_reader": "v2", "pilot_cards": 5}
    with pytest.raises(RuntimeError) as problem:
        card_driver.receive_pair(source, None, tmp_path, 600, report, 0, 0)
    assert source.sane_epsonds_card_read_v2.call_count == 3
    assert report["pages"][back] is None
    assert (tmp_path / f"page_{2-back:04d}.jpg").read_bytes() == frame
    assert (tmp_path / f"page_{2-back:04d}.tif").is_file()
    assert not (tmp_path / f"page_{1+back:04d}.tif").exists()
    part = (tmp_path / f"page_{1+back:04d}.part").read_bytes()
    if failure == "limit":
        assert part == stopped[:500]
        part += (tmp_path / "unassigned.part").read_bytes()
    assert part == stopped
    assert f"pair 1, channel {back + 1}" in str(problem.value)
    assert scanner_evidence.page_inventory(tmp_path) == (2, 1, int(failure == "limit"))


def _announce(frame, rows):
    """Let the header announce more rows than the data holds, as the FF-680W does when a card ends early."""
    at = frame.index(b"\xff\xc0") + 5
    return frame[:at] + rows.to_bytes(2, "big") + frame[at + 2:]


def _unstuffed(size):
    """A complete image whose last data byte is FF, without the 00 that the FF-680W leaves out after it."""
    for seed in range(200):
        out = io.BytesIO()
        Image.frombytes("RGB", size, random.Random(seed).randbytes(size[0] * size[1] * 3)).save(
            out, format="JPEG", quality=100, subsampling=1)
        if out.getvalue().endswith(b"\xff\0\xff\xd9"):
            return out.getvalue()[:-3] + b"\xff\xd9"
    raise AssertionError("No image ends in FF")


@pytest.mark.parametrize("quirk", ["early end", "unstuffed end", "both"])
def test_the_scanners_own_endings_are_complete_but_any_loss_still_counts(tmp_path, quirk):
    width, sent = 256, 192
    frame = _jpeg((width, sent)) if quirk == "early end" else _unstuffed((width, sent))
    rows = sent if quirk == "unstuffed end" else 256
    frame = _announce(frame, rows)
    for damaged in (frame[:-600] + frame[-2:], frame[:32768] + frame[98304:], frame[:32768] + frame[49152:]):
        with pytest.raises(RuntimeError, match="corrupt FF-680W JPEG"):
            strict_jpeg.verify(damaged, (width, rows), required=True, rows=189)
    # The data ends with the block row that holds the paper end. Neither more nor less is accepted.
    for end, complete in ((184, False), (185, True), (192, True), (193, False), (None, False)):
        if complete or quirk == "unstuffed end":
            assert strict_jpeg.verify(frame + bytes(3), (width, rows), required=True, rows=end) is (rows == sent)
        else:
            with pytest.raises(RuntimeError, match="corrupt FF-680W JPEG"):
                strict_jpeg.verify(frame, (width, rows), required=True, rows=end)

    page = card_driver._decode(bytearray(frame), width, 189, True, 0, pilot=True)
    assert page.size == (width, 189)
    tif, jpeg = tmp_path / "page_0001.tif", tmp_path / "page_0001.jpg"
    page.save(tif, dpi=(600, 600))
    jpeg.write_bytes(frame)
    receipt = {"transfer": "JPEG", "bytes": len(frame), "width": width, "expected_lines": 189, "received_lines": 189,
               "jpeg_lines": rows, "jpeg_table_match": 100}
    scanner_evidence._check_pair(tif, jpeg, receipt, 600, pilot=False, window=[0, 0, width, rows], detail=True)


def test_rows_that_the_scanner_never_sent_cannot_become_backing(monkeypatch):
    """A decoder fills missing rows with even grey. Do not even ask whether they look like the feeder."""
    monkeypatch.setattr(card_driver, "_backing_after_end", lambda *args: True)
    whole = _jpeg((64, 64))
    short = _announce(_jpeg((64, 48)), 64)
    for frame, height in ((whole, 64), (short, 45)):
        page = card_driver._decode(bytearray(frame), 64, 45, True, 0, pilot=True, paper_window=(64, 64))
        assert page.size == (64, height)


def test_strict_check_keeps_progressive_images_and_allowed_padding():
    stream = io.BytesIO()
    Image.new("RGB", (32, 32)).save(stream, "JPEG", quality=100, progressive=True)
    frame = stream.getvalue() + bytes(24)
    assert card_driver._decode(bytearray(frame), 32, 32, True, 0, pilot=True).size == (32, 32)


def test_preflight_rejects_an_old_extension_and_an_unavailable_or_tolerant_decoder(monkeypatch):
    with pytest.raises(RuntimeError, match="exact pilot window.*No feed"):
        card_driver.arm_pilot(object(), None)
    lib = SimpleNamespace(sane_epsonds_card_pilot_v1=Mock(return_value=0))
    monkeypatch.setattr(strict_jpeg, "_native", lambda _: lambda *args: True)
    monkeypatch.setattr(strict_jpeg, "_command", lambda _: lambda *args: True)
    monkeypatch.setattr(strict_jpeg, "_opencv", lambda *args: True)
    monkeypatch.setattr(strict_jpeg, "decoder", strict_jpeg.decoder.__wrapped__)
    with pytest.raises(RuntimeError, match="Strict JPEG validation is unavailable.*No feed"):
        card_driver.arm_pilot(lib, None)
    lib.sane_epsonds_card_pilot_v1.assert_not_called()
    # Calibration remains available without the optional pilot dependency.
    assert card_driver._decode(bytearray(_jpeg()), 256, 256, True, 0).size == (256, 256)


def test_pilot_requires_the_guard_even_if_the_plugin_exports_it():
    lib = SimpleNamespace(sane_epsonds_card_pilot_v1=Mock(return_value=1))
    with pytest.raises(RuntimeError, match="window check.*No feed"):
        card_driver.arm_pilot(lib, None)
    lib.sane_epsonds_card_pilot_v1.assert_called_once()


def test_isolated_codec_rejects_premature_entropy_even_when_a_tolerant_reader_returns_pixels(monkeypatch):
    monkeypatch.setattr(strict_jpeg, "_native", lambda _: lambda *args: True)
    monkeypatch.setattr(strict_jpeg, "_command", lambda _: lambda *args: True)
    check = strict_jpeg.decoder.__wrapped__()
    assert check is strict_jpeg._opencv
    frame = _jpeg()
    size = (256, 256)
    assert check(frame, size)
    assert not check(frame, (256, 257))
    for damaged in (frame[:65536] + frame[131072:], frame[:-4098] + frame[-2:]):
        assert not check(damaged, size)
    with pytest.raises(strict_jpeg.Unavailable):
        monkeypatch.setattr(strict_jpeg.subprocess, "run", Mock(side_effect=OSError("cannot start")))
        strict_jpeg.decoder.__wrapped__()


def test_archived_pilot_requires_exact_origin_and_strict_data_even_if_hashes_agree(tmp_path, monkeypatch):
    folder = tmp_path / "source"
    folder.mkdir()
    receipt = {
        "backend": "epsonds-card-v1", "mode": "overscan-end", "speed": "default", "pilot_cards": 1,
        "verified_window_px": [1251, 0, 2592, 2362], "verified_dpi": 600, "verified_color_bits": 24,
        "settings": {"adf-crp": 0, "adf-skew": 0, "resolution": 600, "tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100},
        "img_reader": "v2", "overscan_requested": True, "advertised_modes": ["overscan-end"],
        **card_driver.Options(detail=True).fields(), "pages": [],
    }

    def page(index, data):
        jpeg = folder / f"page_{index:04d}.jpg"
        tif = jpeg.with_suffix(".tif")
        jpeg.write_bytes(data)
        with Image.open(jpeg) as raw:
            raw.save(tif, dpi=(600, 600), compression="tiff_lzw")
        return {"page": index, "side": "front" if index == 1 else "back", "transfer": "JPEG",
                "bytes": len(data), "width": 2592, "expected_lines": 1600, "received_lines": 1600,
                "jpeg_table_match": 100, "sha256": scanner_evidence.digest(jpeg),
                "tiff_sha256": scanner_evidence.digest(tif)}

    for i, color in enumerate(("navy", "orange"), 1):
        stream = io.BytesIO()
        Image.new("RGB", (2592, 1600), color).save(stream, "JPEG", quality=100, subsampling=1)
        receipt["pages"].append(page(i, stream.getvalue()))

    def archive(name):
        scanner_evidence.atomic_json(folder / "sane.json", receipt)
        return scanner_evidence.archive(folder, tmp_path / name, {"dpi": 600, "pilot_cards": 1})

    assert archive("valid").verified_transfer
    with monkeypatch.context() as patch:
        patch.setattr(strict_jpeg, "decoder", Mock(side_effect=strict_jpeg.Unavailable("Install jpeg-turbo")))
        with pytest.raises(scanner_evidence.CaptureError, match="Install jpeg-turbo"):
            archive("unavailable")
    receipt["verified_window_px"][0] = 1250
    with pytest.raises(scanner_evidence.CaptureError, match="exact centered"):
        archive("shift")
    receipt["verified_window_px"][0] = 1251
    frame = (folder / "page_0001.jpg").read_bytes()
    damaged = frame[:-2048] + frame[-2:]
    receipt["pages"][0] = page(1, damaged)
    with pytest.raises(scanner_evidence.CaptureError, match="corrupt FF-680W JPEG"):
        archive("lost")
    assert (folder / "page_0001.jpg").read_bytes() == damaged
    assert not list((tmp_path / "lost").rglob("manifest.json"))


@pytest.mark.parametrize("symbol", ["trial_move_v1", "trial_move_v2", "trial_control_v1"])
def test_inspection_rejects_a_trial_module_before_initialization(monkeypatch, capsys, symbol):
    lib = SimpleNamespace(sane_init=Mock(return_value=0), sane_open=Mock(return_value=0),
                          sane_epsonds_card_inspect_v1=Mock(), sane_close=Mock(), sane_exit=Mock())
    trial = Mock(side_effect=AssertionError("No adjustment calls"))
    setattr(lib, "sane_epsonds_" + symbol, trial)
    monkeypatch.setattr(sane_client, "_load_libsane", lambda path: lib)
    monkeypatch.setattr(card_driver, "inspect_device", Mock(return_value={}))
    assert sane_client.main(["inspect", "--device", "epsonds:libusb:stub"]) == 1
    assert "normal FF-680W driver" in capsys.readouterr().err
    lib.sane_init.assert_not_called()
    lib.sane_open.assert_not_called()
    card_driver.inspect_device.assert_not_called()
    trial.assert_not_called()


@pytest.mark.parametrize("fault", ["adf-crp", "adf-skew", "trial_move_v1", "trial_move_v2", "trial_control_v1",
                                   "missing_readback"])
def test_pilot_requires_explicit_crop_readings_and_normal_loaded_driver(
        tmp_path, monkeypatch, capsys, sane_profile, fault):
    def open_stub(device, handle):
        handle._obj.value = 1
        return 0

    def formats(handle, limits):
        limits[0], limits[1] = 1, 100
        return card_driver.FORMATS["JPEG"]

    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": 600, "adf-crp": 0, "adf-skew": 0}
    lib = SimpleNamespace(sane_init=Mock(return_value=0), sane_open=open_stub, sane_close=Mock(), sane_exit=Mock(),
                          sane_start=Mock(side_effect=AssertionError("No feed without a verifiable pilot profile")),
                          sane_epsonds_card_prepare_v2=Mock(return_value=7), sane_epsonds_card_window_v1=Mock(),
                          sane_epsonds_card_formats_v1=Mock(side_effect=formats),
                          sane_epsonds_card_options_v1=Mock(return_value=0), sane_epsonds_card_read_v2=Mock(),
                          sane_epsonds_card_pilot_v1=Mock(return_value=0), sane_epsonds_card_applied_v1=Mock())
    if fault.startswith("trial"):
        setattr(lib, "sane_epsonds_" + fault, Mock(side_effect=AssertionError("No adjustment calls")))
    elif fault == "missing_readback":
        del lib.sane_epsonds_card_applied_v1
    else:
        del settings[fault]
    monkeypatch.setattr(sane_client, "_load_libsane", lambda path: lib)
    monkeypatch.setattr(sane_client, "_calibration_settings", lambda *args: settings)
    monkeypatch.setattr(strict_jpeg, "decoder", Mock())
    args = ["scan", "--confirm-loose", "--device", "epsonds:libusb:stub", "--output-dir", str(tmp_path),
            "--width-mm", "110", "--height-mm", "100", "--calibration", "--resolution", "600",
            "--card-driver", "overscan-end", "--card-detail", "--pilot-cards", "1"]
    assert sane_client.main(args) == 1
    assert "No feed started" in capsys.readouterr().err
    lib.sane_start.assert_not_called()
    lib.sane_epsonds_card_pilot_v1.assert_not_called()
    if fault.startswith("trial") or fault == "missing_readback":
        lib.sane_init.assert_not_called()
    else:
        lib.sane_close.assert_called_once()
        lib.sane_exit.assert_called_once()
    assert not list(tmp_path.iterdir())
