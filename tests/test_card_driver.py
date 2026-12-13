"""A single local Epson ESC/I-2 conversation. Never discover or use a hardware device."""

import errno
import io
import json
import socket
import struct
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from card_grading import capture, card_driver


def _simulate(listener, commands, model=b"FF-680W", overscan=True, raw=False, reject=False):
    info = (b"#ADFTYPEFEED#ADFDPLX1SCN#ADFALGNCNTR#ADFAREAd850i0001550#ADFOVSNd000d000#PRDh007" + model + b"#---")
    capa = (b"#ADFDPLX#ADFCRP #ADFSKEW" + (b"#ADFOVSN" if overscan else b"")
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
    images = iter(sides[0][:-1] + sides[1] + [(b"", b""), (b"#typIM0A", pixels), (last, b"")])
    channel, _ = listener.accept()
    with channel, channel.makefile("rb") as stream:
        channel.settimeout(8)

        def send(payload):
            channel.sendall(struct.pack(">2sHHIH", b"IS", 0x2000, 12, len(payload), 0) + payload)

        send(b"HELLO")
        pending = b""
        while header := stream.read(12):
            _, kind, _, size, _ = struct.unpack(">2sHHIH", header)
            body = stream.read(size)
            if kind == 0x2101:
                return
            request = body[8:]
            if kind == 0x2100 or request == b"\x1cX":
                send(b"\x06")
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
            if cmd == b"INFO":
                pending = info
            if cmd == b"CAPA":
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

        def run(folder, mode, **options):
            sim = pool.submit(_simulate, listener, commands, **options)
            try:
                return capture.scan_pages(folder, device="epsonds:net:127.0.0.1", calibration=True, card_mode=mode)
            finally:
                sim.result()

        yield run, commands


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
