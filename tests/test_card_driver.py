"""A single local Epson ESC/I-2 conversation. Never discover or use a hardware device."""

import ctypes
import errno
import io
import json
import socket
import struct
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from card_grading import capture, card_driver, sane_client


def _simulate(listener, commands, model=b"FF-680W", overscan=True, raw=False, reject=False, speed=b"",
              maintenance=True, limits=b"", current=b"", pairs=1):
    info = (b"#ADFTYPEFEED#ADFDPLX1SCN#ADFALGNCNTR#ADFAREAd850i0001550#ADFPREF"
            b"#ADFOVSNd010d020#S/Nh008TESTONLY#PRDh007" + model + b"#---")
    capa = (b"#ADFDPLX#ADFCRP #ADFSKEW" + speed + (b"#ADFOVSN" if overscan else b"")
            + b"#COLLISTC024#FMTLIST" + (b"RAW " if raw else b"JPG ") + b"#RSMLISTd300d600#---")
    sides = []
    for face, color, rows in ((b"A", "blue", 782), (b"B", "red", 775)):
        images = []
        im = Image.new("RGB", (1296, rows), color)
        data = io.BytesIO()
        im.save(data, format="JPEG")
        pixels = im.tobytes() if raw else data.getvalue()
        for index in range(0, len(pixels), 65536):
            chunk = pixels[index:index + 65536]
            tokens = b"#typIM0" + face
            if index + len(chunk) == len(pixels):
                tokens += b"#peni0001296i%07d" % rows
            images.append((tokens, chunk))
        sides.append(images)
    # The back finishes first, with pixels and page-end in one reply. An empty poll can
    # retain that side's identity. The front then gets a separate page-end reply.
    last, pixels = sides[0][-1]
    pair = sides[0][:-1] + sides[1] + [(b"", b""), (b"#typIM0A", pixels), (last, b"")]
    images = iter(pair * pairs + [(b"#errADF PE  ", b"")])
    channel, _ = listener.accept()
    with channel, channel.makefile("rb") as stream:
        channel.settimeout(8)

        def send(payload):
            channel.sendall(struct.pack(">2sHHIH", b"IS", 0x2000, 12, len(payload), 0) + payload)

        send(b"HELLO")
        pending = b""
        checking = False
        while header := stream.read(12):
            _, kind, _, size, _ = struct.unpack(">2sHHIH", header)
            body = stream.read(size)
            if kind == 0x2101:
                return
            request = body[8:]
            if kind == 0x2100 or request == b"\x1cX":
                send(b"\x06")
                continue
            if request == b"\x1cZ":
                commands.append(request)
                checking = True
                send(b"\x06" if maintenance else b"\x15")
                continue
            if not request:
                send(pending)
                pending = b""
                continue
            commands.append(request)
            cmd = request[:4]
            tokens = b""
            if cmd == b"PARA":
                send(b"")
                continue
            if cmd == b"#ADF":
                cmd = b"PARA"
                tokens = b"#parFAIL" if reject else b"#parOK  "
            if checking:
                pending = {b"INFO": b"#---", b"CAPA": limits + b"#---",
                           b"RESA": current + b"#---", b"FIN ": b""}[cmd]
            elif cmd == b"INFO":
                pending = info
            elif cmd == b"CAPA":
                pending = capa
            if cmd == b"IMG ":
                tokens, pending = next(images)
            send((cmd + b"x%07x" % len(pending) + tokens + b"#---").ljust(64, b"\0"))


@pytest.fixture
def loopback():
    """Use only the backend's fixed localhost port, and only after binding our own listener."""
    if not card_driver.PLUGIN.is_file():
        pytest.skip("Build drivers/ff680w first to test the compiled backend")
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(5)
        try:
            listener.bind(("127.0.0.1", 1865))
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                pytest.skip("The loopback test port is occupied")
            raise
        listener.listen(1)
        commands = []

        def run(folder=None, mode=None, *, card_speed="default", calibration_cards=1, **options):
            sim = pool.submit(_simulate, listener, commands, **options)
            try:
                if mode is None:
                    return capture.inspect_scanner("epsonds:net:127.0.0.1")
                return capture.scan_pages(folder, device="epsonds:net:127.0.0.1", calibration=True,
                                          calibration_cards=calibration_cards, card_mode=mode, card_speed=card_speed)
            finally:
                sim.result()

        yield run, commands


def test_inspection_only_reads_the_selected_device(loopback):
    run, commands = loopback
    report = run(speed=b"#ADFFAST", limits=b"#ADFTOPFi-000100i0000200#ADFTOPBd-20d010#ADFORGMd000d250",
                 current=b"#ADFTOPFi-000005#ADFTOPBd000#ADFORGMd020")
    assert commands == [b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"FIN x0000000", b"\x1cZ",
                        b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"FIN x0000000"]
    assert report["duplex"] and report["overscan"] and report["auto_prefeed"]
    assert report["overscan_size_mm"] == [2.54, 5.08] and report["speeds"] == ["fast"]
    assert report["scanner_id"] and "TESTONLY" not in json.dumps(report)
    assert report["positions"] == {
        "front": {"range": [-100, 200], "current": -5, "status": "reported"},
        "back": {"range": [-20, 10], "current": 0, "status": "reported"},
        "origin": {"range": [0, 250], "current": 20, "status": "reported"},
    }


def test_denied_inspection_does_not_retry_or_write(loopback):
    run, commands = loopback
    report = run(maintenance=False, overscan=False)
    assert report["warning"] and not report["overscan"]
    assert all(p["current"] is None and p["range"] is None for p in report["positions"].values())
    assert commands == [b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"FIN x0000000", b"\x1cZ"]


def test_grouped_flags_and_refused_position_read_keep_the_ranges(loopback):
    run, commands = loopback
    report = run(overscan=False, speed=b"#ADFFASTSLOW#ADFOVSNOVTN", limits=b"#ADFTOPFd-10d010",
                 current=b"#errADF BUSY")
    assert report["overscan"] and report["speeds"] == ["fast", "slow"]
    assert report["positions"]["front"] == {"range": [-10, 10], "current": None, "status": "partial"}
    assert report["warning"] and commands[-1] == b"FIN x0000000"


def test_other_scanners_never_enter_maintenance(loopback):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="FF-680W"):
        run(model=b"DS-0000")
    assert commands == [b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"FIN x0000000"]


def test_partial_and_invalid_positions_are_not_reported_as_zero(loopback):
    run, commands = loopback
    report = run(limits=b"#ADFTOPFd-30d090#ADFTOPBd000d050", current=b"#ADFTOPBd099")
    assert report["positions"]["front"] == {"range": [-30, 90], "current": None, "status": "partial"}
    assert report["positions"]["back"]["status"] == "invalid"
    assert report["positions"]["origin"]["status"] == "unreported"
    assert commands[-1] == b"FIN x0000000"


@pytest.mark.parametrize("value", [b"i0001", b"d00z", b"d-20d030", b"d101", b"d002junk"])
def test_position_decoding_is_strict(value):
    assert card_driver._position(b"d-50d100", value)["status"] == "invalid"


def test_speed_must_be_advertised_at_scan_time(loopback, tmp_path):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="speed"):
        run(tmp_path, "native", card_speed="slow", speed=b"#ADFFAST")
    assert not any(c.startswith((b"PARA", b"TRDT")) for c in commands)


def test_speed_is_sent_only_in_the_scan_request(loopback, tmp_path):
    run, commands = loopback
    run(tmp_path, "overscan", card_speed="fast", speed=b"#ADFFAST")
    assert any(c.startswith(b"#ADFDPLXOVSNFAST#") for c in commands)
    assert b"\x1cZ" not in commands
    assert json.loads((tmp_path / "sane.json").read_text())["speed"] == "fast"


@pytest.mark.parametrize("mode,raw", [("native", True), ("overscan", False)])
def test_one_duplex_feed_uses_actual_page_sizes(loopback, tmp_path, mode, raw):
    run, commands = loopback
    pages = run(tmp_path, mode, raw=raw, overscan=not raw)
    assert commands.count(b"TRDTx0000000") == 1
    params, = [block for block in commands if block.startswith(b"#ADF")]
    assert params.startswith(b"#ADFDPLXOVSN#" if mode == "overscan" else b"#ADFDPLX#")
    assert b"SKEW" not in params and b"CRP " not in params and b"#RSMd300" in params
    assert len(pages) == 2
    for i, rows in enumerate([782, 775]):
        with Image.open(pages[i]) as image:
            assert image.size == (1296, rows)
            assert image.getpixel((0, 0))[2 if i == 0 else 0] >= 250
        assert pages[i].with_suffix(".jpg").is_file() == (not raw)
    report = json.loads((tmp_path / "sane.json").read_text())
    assert report["mode"] == mode
    assert report["overscan_requested"] == (mode == "overscan")
    assert [p["received_lines"] for p in report["pages"]] == [782, 775]


def test_overscan_calibration_stops_at_ten_pairs_in_one_transfer(loopback, tmp_path):
    run, commands = loopback
    pages = run(tmp_path, "overscan", pairs=11, calibration_cards=10)
    assert commands.count(b"TRDTx0000000") == 1
    assert commands.count(b"IMG x0000000") == 40  # four blocks per pair, no read of the extra card
    assert [p.name for p in pages] == [f"page_{n:04d}.tif" for n in range(1, 21)]
    report = json.loads((tmp_path / "sane.json").read_text())
    assert [p["received_lines"] for p in report["pages"]] == [782, 775] * 10
    for n, path in enumerate(pages):
        with Image.open(path) as image:
            assert image.getpixel((0, 0))[2 if n % 2 == 0 else 0] >= 250
        assert path.with_suffix(".jpg").is_file()


def test_private_short_load_keeps_completed_pages_without_restarting(loopback, tmp_path):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="transfer failed"):
        run(tmp_path, "native", pairs=3, calibration_cards=10)
    assert commands.count(b"TRDTx0000000") == 1
    assert len(list(tmp_path.glob("page_*.tif"))) == 6


@pytest.mark.parametrize("count", [1, 10])
def test_standard_wifi_calibration_caps_the_reader_and_cancels(tmp_path, monkeypatch, count):
    class Reader:
        starts = 0
        cancelled = False

        def sane_init(self, *args):
            return 0

        def sane_open(self, device, handle):
            handle._obj.value = 1
            return 0

        def sane_start(self, handle):
            self.starts += 1
            assert self.starts <= 2 * count
            return 0

        def sane_get_parameters(self, handle, params):
            params._obj.format, params._obj.depth = sane_client.SANE_FRAME_RGB, 8
            params._obj.lines, params._obj.pixels_per_line, params._obj.bytes_per_line = 1, 1, 3
            return 0

        def sane_read(self, handle, buf, size, length):
            ctypes.memmove(buf, bytes([self.starts, 10, 20]), 3)
            length._obj.value = 3
            return sane_client.SANE_STATUS_EOF

        def sane_cancel(self, handle):
            self.cancelled = True

        def sane_close(self, handle):
            assert self.cancelled

        def sane_exit(self):
            pass

    reader = Reader()
    monkeypatch.setattr(sane_client, "_load_libsane", lambda: reader)
    monkeypatch.setattr(sane_client, "_read_options", lambda *a: {})
    monkeypatch.setattr(sane_client, "_set_option", lambda *a, **kw: {})
    args = ["scan", "--device", "epsonds:net:127.0.0.1", "--output-dir", str(tmp_path)]
    if count == 10:
        args += ["--calibration-cards", "10"]
        assert sane_client.main(args) == 1 and reader.starts == 0
    assert sane_client.main([*args, "--calibration"]) == 0
    assert reader.starts == 2 * count and reader.cancelled
    assert len(json.loads((tmp_path / "sane.json").read_text())["pages"]) == 2 * count
    with Image.open(tmp_path / f"page_{2 * count:04d}.tif") as page:
        assert page.getpixel((0, 0)) == (2 * count, 10, 20)


@pytest.mark.parametrize("options,error", [
    ({"overscan": False}, "does not advertise"),
    ({"model": b"DS-0000"}, "FF-680W"),
    ({"reject": True}, "sane_start"),
])
def test_refusal_never_starts_feed_or_falls_back(loopback, tmp_path, options, error):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match=error):
        run(tmp_path, "overscan", **options)
    assert b"TRDTx0000000" not in commands and not list(tmp_path.iterdir())
    assert commands[-1] == b"FIN x0000000"


def test_private_driver_is_restricted_to_calibration(tmp_path, monkeypatch):
    device = "epsonds:net:127.0.0.1"
    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "missing.so")
    with pytest.raises(capture.CaptureError, match="Speed"):
        capture.scan_pages(tmp_path, device=device, card_speed="fast")
    for values in ({}, {"calibration": True, "driver_crop": True}, {"calibration": True, "resolution": 400},
                   {"calibration": True, "scan_area_mm": None}, {"calibration": True}):
        with pytest.raises(capture.CaptureError):
            capture.scan_pages(tmp_path, device=device, card_mode="overscan", **values)


def test_decode_checks_strides_and_truncation():
    frame = bytearray(b"abcDxyzE")
    image = card_driver._decode(frame, 1, 2, False, 1)
    assert image.tobytes() == b"abcxyz"
    with pytest.raises(RuntimeError, match="RGB data"):
        card_driver._decode(frame[:-1], 1, 2, False, 1)
    jpeg = io.BytesIO()
    Image.new("RGB", (32, 32)).save(jpeg, format="JPEG")
    data = bytearray(jpeg.getvalue())
    with pytest.raises(RuntimeError, match="Incomplete JPEG"):
        card_driver._decode(data[:-2], 32, 32, True, 0)
    with pytest.raises(RuntimeError, match="dimensions disagree"):
        card_driver._decode(data, 32, 33, True, 0)
    with pytest.raises(RuntimeError, match="page size"):
        card_driver._decode(data, card_driver.MAX_EDGE + 1, 32, True, 0)
