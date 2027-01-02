"""A single local Epson ESC/I-2 conversation. Never discover or use a hardware device."""

import ctypes
import errno
import io
import json
import random
import socket
import struct
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageChops

from card_grading import capture, card_driver, sane_client, scanner_evidence

# FF-680W Wi-Fi control-mode responses. The idle format is not a supported color transfer.
CAPTURE_FLAGS = b"#ADFPEDT#ADFDFL1DFL3#ADFLDF #ADFEJCT#ADFRSMSLISTd300d600#JPGRANGd001d100"
IDLE = b"#ADF#COLM008#FMTRAW #JPGd090#GMMUG10#RSMd050#RSSd050#PAGd000#BSZi0065536#ACQd000d000d424d775#---"
# Maintenance CAPA and RESA use ERR for a list of choices and five records, respectively.
POSITION_LIMITS = (b"#ADFORGMi-000050d050#ADFTOPFi-000118d118#ADFTOPBi-000118d118"
                   b"#ERRLISTNONEDCM ERR PJ  OPN PE  CLR ")
POSITION_VALUES = b"#ADFORGMd000#ADFTOPFd%03d#ADFTOPBd%03d#ERRPJ  PJ  PJ  PJ  PJ  "
RESULT = b"RESAx0000000"
COLOR_300 = b"#COLC024#FMTJPG #JPGd090#RSMd300#RSSd300"
WINDOW_300 = b"#ACQd625d000i0001296i0001181"
FRONT, BACK = b"#typIMGA", b"#typIMGB"
START, END = b"#pstd064d000d064", b"#peni0000064i0000064"


def _jpeg(color, **options):
    stream = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(stream, "JPEG", quality=100, subsampling=1, **options)
    return stream.getvalue()


def _frames(raw, pairs, quality=90):
    sides = []
    for face, color, rows in ((b"A", "blue", 782), (b"B", "red", 775)):
        images = []
        im = Image.new("RGB", (1296, rows), color)
        data = io.BytesIO()
        im.save(data, format="JPEG", quality=quality, subsampling=1)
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
    return iter(pair * pairs + [(b"#errADF PE  ", b"")])


def _simulate(listener, commands, model=b"FF-680W", overscan=True, raw=False, reject=False, speed=b"",
              maintenance=True, limits=b"", current=b"", pairs=1, ack=b"#parOK  ", readback=None,
              readback_header=b"", frames=None, idle=b"", quality=90, status=b"", transfer=b"",
              positions=None, serial=b"TESTONLY", area_width=b"d850", tone=None, life=b"", status_code=b"STAT"):
    info = (b"#ADFTYPEFEED#ADFDPLX1SCN#ADFALGNCNTR#ADFAREA" + area_width + b"i0001550#ADFPREF"
            b"#ADFOVSNd010d020#VERh006AB1.23#S/Nh008" + serial + b"#PRDh007" + model + b"#---")
    capa = (b"#ADFDPLX#ADFCRP #ADFSKEW" + speed + (b"#ADFOVSN" if overscan else b"")
            + b"#COLLISTC024#FMTLIST" + (b"RAW " if raw else b"JPG ") + b"#RSMLISTd300d600#---")
    images = _frames(raw, pairs, quality) if frames is None else iter(frames)
    channel, _ = listener.accept()
    with channel, channel.makefile("rb") as stream:
        channel.settimeout(8)

        def send(payload):
            channel.sendall(struct.pack(">2sHHIH", b"IS", 0x2000, 12, len(payload), 0) + payload)

        send(b"HELLO")
        pending = b""
        applied = {}
        checking = False
        while header := stream.read(12):
            _, kind, _, size, _ = struct.unpack(">2sHHIH", header)
            body = stream.read(size)
            if kind == 0x2101:
                return
            request = body[8:]
            if kind == 0x2100 or request == b"\x1cX":
                checking = False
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
            if cmd == b"PARA" or (cmd == b"RESA" and request != RESULT):
                send(b"")
                continue
            if checking and positions is not None:
                reply, tokens, pending = positions(request)
                send((reply + b"x%07x" % len(pending) + tokens + b"#---").ljust(64, b"\0"))
                continue
            if request.startswith(b"#ADF#ACQ"):
                # Actual filtered result lacks the flags, color, resolution and JPEG setting.
                cmd = b"RESA"
                pending = b"#ADF" + applied[b"ACQ"] + b"#---"
            elif cmd == b"#ADF":
                cmd = b"PARA"
                tokens = b"#parFAIL" if reject else ack
                area = request.index(b"#ACQ") + 36
                applied = {part[:3]: b"#" + part for part in request[:area].split(b"#")[1:]}
                # Curves and the color matrix are binary and can contain any byte.
                curves = request[area:]
            if checking:
                pending = {b"INFO": life + b"#---", b"CAPA": limits + b"#---",
                           b"RESA": current + b"#---", b"FIN ": b""}[cmd]
            elif cmd == b"INFO":
                pending = info
            elif cmd == b"CAPA":
                pending = capa
            elif request == RESULT and applied:
                tokens = readback_header
                flags = applied[b"ADF"][4:]
                source = b"#ADF" + b"".join(b"#ADF" + flags[i:i+4] for i in range(0, len(flags), 4))
                fields = b"".join(v for k, v in applied.items() if k != b"ADF")
                fields += curves if tone is None else tone(curves)
                pending = (source + fields if readback is None else readback) + b"#---"
            elif request == RESULT:
                pending = idle
            elif cmd == b"STAT":
                cmd, pending = status_code, status
            elif cmd == b"TRDT":
                tokens = transfer
            if cmd == b"IMG ":
                tokens, pending = next(images)
            send((cmd + b"x%07x" % len(pending) + tokens + b"#---").ljust(64, b"\0"))


@pytest.fixture
def loopback(monkeypatch):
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

        def run(folder=None, mode=None, *, card_speed="default", calibration_cards=1, dpi=300,
                card_options=card_driver.DEFAULT_OPTIONS, pilot_cards=0, **options):
            sim = pool.submit(_simulate, listener, commands, **options)
            try:
                if pilot_cards:
                    return capture.scan_pages(folder, device="epsonds:net:127.0.0.1", resolution=600,
                                              pilot_cards=pilot_cards, operator_confirmed=True)
                if mode is None:
                    return capture.inspect_scanner("epsonds:net:127.0.0.1")
                return capture.scan_pages(folder, device="epsonds:net:127.0.0.1", calibration=True, resolution=dpi,
                                          calibration_cards=calibration_cards, card_mode=mode, card_speed=card_speed,
                                          card_options=card_options, operator_confirmed=True)
            finally:
                sim.result()

        yield run, commands


def _only_replies(folder):
    """A pass without any image leaves nothing but the scanner's own answers."""
    return {path.name for path in folder.iterdir()} <= {"replies.jsonl"}


def _replies(folder):
    return [json.loads(line) for line in (folder / "replies.jsonl").read_text().splitlines()]


def test_inspection_only_reads_the_selected_device(loopback):
    run, commands = loopback
    report = run(speed=b"#ADFFAST", limits=b"#ADFTOPFi-000100i0000200#ADFTOPBd-20d010#ADFORGMd000d250",
                 current=b"#ADFTOPFi-000005#ADFTOPBd000#ADFORGMd020")
    assert commands == [b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"STATx0000000", b"FIN x0000000", b"\x1cZ",
                        b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"FIN x0000000"]
    assert report["duplex"] and report["overscan"] and report["auto_prefeed"]
    assert report["crop_overscan"] is False and report["paper_end"] is False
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
    assert commands == [b"INFOx0000000", b"CAPAx0000000", b"RESAx0000000", b"STATx0000000", b"FIN x0000000", b"\x1cZ"]
    assert report["firmware"] == "AB1.23" and report["counters"] == {}


def test_full_check_keeps_every_reply_except_the_serial_number(loopback):
    run, _ = loopback
    # Longer than any reply seen so far. A gamma table in the active settings can hold any byte.
    flags = CAPTURE_FLAGS + b"#XYZLIST" + b"ABCD" * 5000
    report = run(speed=flags, idle=b"#GMTREDh100" + bytes(range(256)) + IDLE, status=b"#ERRADF PE  #GLSDIRT#---",
                 life=b"#ADFRKITi0200000#S/Nh008TESTONLY", limits=POSITION_LIMITS + b"#ADFJAM RANGd000i0999999",
                 current=POSITION_VALUES % (0, 0) + b"#ADFDCNTx00004d2#ADFJAM x0000003#ADFDFUSx0000001"
                 b"#ADFRKITx0000320#ADFPRTFLOW #GLSNORM")
    assert report["firmware"] == "AB1.23" and report["glass"] == "Dirt reported" and "Clean it" in report["cleaning"]
    assert report["counters"] == {"Duplex scans": 1234, "Paper jams": 3, "Double feeds": 1,
                                  "Roller kit": 800}
    assert report["life_limits"] == {"Roller kit": 200000} and report["paper_protection"] == "Low"
    assert not report["warning"] and report["positions"]["front"]["status"] == "reported"  # An open feeder is no fault.
    normal, maintenance = report["replies"]["normal"], report["replies"]["maintenance"]
    assert flags.decode() in normal["CAPA"] and IDLE.decode() in normal["RESA"]
    assert bytes(range(256)).decode("latin-1") in normal["RESA"]
    assert "#ADFJAM RANGd000i0999999" in maintenance["CAPA"]
    # Only the characters of the number are blanked, in both places that report it.
    assert "#S/N************#PRDh007FF-680W" in normal["INFO"] and "#S/N************#---" in maintenance["INFO"]
    assert "TESTONLY" not in json.dumps(report) and "missing" not in report["replies"]


@pytest.mark.parametrize("code", [b"UNKN", b"INVD"])
def test_refused_status_request_leaves_the_rest_of_a_check(loopback, code):
    run, _ = loopback
    report = run(status_code=code, limits=POSITION_LIMITS, current=POSITION_VALUES % (0, 0) + b"#ADFJAM x0000003")
    assert not report["warning"] and report["positions"]["front"]["status"] == "reported"
    assert report["counters"] == {"Paper jams": 3} and report["glass"] is None


def test_maintenance_error_records_do_not_hide_positions(loopback):
    run, commands = loopback
    report = run(limits=POSITION_LIMITS, current=POSITION_VALUES % (0, 40))
    assert not report["warning"]
    assert report["positions"]["front"] == {"range": [-118, 118], "current": 0, "status": "reported"}
    assert report["positions"]["back"] == {"range": [-118, 118], "current": 40, "status": "reported"}
    assert not any(c[:4] in (b"TRDT", b"PARA") for c in commands)


@pytest.mark.parametrize("field", [b"#ERRADF PJ  ", b"#errADF BUSY", b"#ERRLIST", b"#ERRLISTNONE",
                                   b"#ERRPJ  PJ  ", b"#ERRPJ  PJ  BAD PJ  PE  ", b"#nrdBUSY", b"#dfiDFED"])
def test_maintenance_results_reject_live_malformed_or_misplaced_errors(loopback, field):
    run, _ = loopback
    report = run(limits=POSITION_LIMITS, current=POSITION_VALUES % (0, 0) + field)
    assert "current positions" in report["warning"]
    assert all(p["current"] is None for p in report["positions"].values())


def test_grouped_flags_and_refused_position_read_keep_the_ranges(loopback):
    run, commands = loopback
    report = run(overscan=False, speed=b"#ADFFASTSLOW#ADFOVSNOVTN#ADFPEDT", limits=b"#ADFTOPFd-10d010",
                 current=b"#errADF BUSY")
    assert report["overscan"] and report["speeds"] == ["fast", "slow"]
    assert report["crop_overscan"] and report["paper_end"]
    assert card_driver.supported_modes(report) == list(card_driver.MODES)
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


def test_formats_come_from_capabilities_not_the_idle_response(loopback):
    run, commands = loopback
    result = run(speed=CAPTURE_FLAGS, idle=IDLE)
    assert result["formats"] == ["JPEG"] and result["jpeg_range"] == [1, 100]
    assert result["double_feed"] == ["low", "very-low"]
    assert not any(c.startswith((b"PARA", b"TRDT", b"IMG ")) for c in commands)


@pytest.mark.parametrize("mode,dpi,detail,detection,adf", [
    ("native", 300, True, "default", b"DPLX"),
    ("overscan", 300, False, "very-low", b"DPLXOVSNDFL3"),
    ("overscan-end", 600, True, "low", b"DPLXOVSNPEDTDFL1"),
])
def test_capture_options_are_checked_together_before_feed(loopback, tmp_path, mode, dpi, detail, detection, adf):
    run, commands = loopback
    options = card_driver.Options(detail, detection)
    quality = 100 if detail else 90
    pages = run(tmp_path, mode, card_options=options, dpi=dpi, speed=CAPTURE_FLAGS, idle=IDLE, quality=quality)
    assert len(pages) == 2 and commands.count(b"TRDTx0000000") == 1
    params, = [c for c in commands if c.startswith(b"#ADFDPLX")]
    assert params.startswith(b"#ADF" + adf + b"#COLC024#FMTJPG #JPGd%03d" % quality)
    assert commands.count(RESULT) == 2  # idle on open, then active after PARA
    assert commands[commands.index(params) + 1:][:2] == [RESULT, b"TRDTx0000000"]
    assert commands.count(b"STATx0000000") == 1
    report = json.loads((tmp_path / "sane.json").read_text())
    assert report["capture_options"] == {"detail": detail, "double_feed": detection}
    assert report["verified_dpi"] == dpi and report["verified_color_bits"] == 24
    assert all(p["jpeg_table_match"] == quality and p["jpeg_sampling"] == "4:2:2" for p in report["pages"])
    assert card_driver.confirmed(report, mode, "default", dpi, 1, require_readback=True, options=options)
    assert not card_driver.confirmed(report, mode, "default", dpi, 1, require_readback=True)
    del report["verified_dpi"]
    assert not card_driver.confirmed(report, mode, "default", dpi, 1, require_readback=False, options=options)


@pytest.mark.parametrize("encoded", [90, 100])
def test_real_backend_compares_confirmed_detail_to_the_returned_pixels(loopback, tmp_path, encoded):
    pytest.importorskip("cv2")
    from card_grading import calibration

    run, commands = loopback
    frames = []
    originals = []
    for face in [b"A", b"B"]:
        pixels = random.Random(face).randbytes(16 * 20 * 3)
        art = Image.frombytes("RGB", (16, 20), pixels).resize((670, 970))
        page = Image.new("RGB", (1296, 1088), (198, 207, 215))
        page.paste((250, 245, 233), (273, 12, 1023, 1062))
        page.paste(art, (313, 52))
        stream = io.BytesIO()
        page.save(stream, "JPEG", quality=encoded, subsampling=1)
        data = stream.getvalue()
        originals.append(data)
        for start in range(0, len(data), 65536):
            piece = data[start:start + 65536]
            end = b"#peni0001296i0001088" if start + len(piece) == len(data) else b""
            frames.append((b"#typIMG" + face + end, piece))
    options = card_driver.Options(True, "low")
    pages = run(tmp_path, "native", card_options=options, speed=CAPTURE_FLAGS, idle=IDLE, frames=frames)
    request = {"profile": "300-native", "edge": "A", "feed": "short", "card_count": 1, **options.fields()}
    report = calibration.analyse_run(tmp_path, request, pages, [])
    assert commands.count(b"TRDTx0000000") == 1
    assert [path.with_suffix(".jpg").read_bytes() for path in pages] == originals
    assert report["usable"] is (encoded == 100)
    if encoded == 90:
        assert len(report["issues"]) == 1 and "JPEG tables" in report["issues"][0]


@pytest.mark.parametrize("advertised", [
    b"", b"#JPGRANGd001d090", b"#JPGRANGd001d10", b"#JPGRANGd000d100", b"#JPGRANGd001d100X",
    b"#JPGRANGd101d100", b"#JPGRANGd001d100#JPGRANGd001d090",
])
def test_jpeg_100_requires_an_unambiguous_live_range(loopback, tmp_path, advertised):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="quality 100"):
        run(tmp_path, "native", speed=advertised, card_options=card_driver.Options(True), idle=IDLE)
    assert not any(c.startswith((b"PARA", b"TRDT")) for c in commands)


def test_no_high_sensitivity_inferred_from_two_dfl_tokens(loopback, tmp_path):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="double-feed"):
        run(tmp_path, "native", card_options=card_driver.Options(False, "high"), speed=CAPTURE_FLAGS)
    assert not any(c.startswith((b"PARA", b"TRDT")) for c in commands)


@pytest.mark.parametrize("field,replacement", [
    (b"#JPGd100", b"#JPGd090"), (b"#JPGd100", b""), (b"#JPGd100", b"#JPGd100#JPGd100"),
    (b"DFL1", b"DFL3"), (b"DFL1", b""), (b"DFL1", b"DFL1DFL3"), (b"C024", b"M008"),
    (b"DFL1", b"DFL0DFL1"), (b"DFL1", b"DFL1DFL1"), (b"DFL1", b"DFL1DFLx"),
    (b"JPG ", b"RAW "), (b"RSMd300", b"RSMd600"), (b"RSSd300", b"RSSd300x"),
])
def test_coerced_or_missing_settings_abort_before_native_feed(loopback, tmp_path, field, replacement):
    run, commands = loopback
    applied = b"#ADFDPLXDFL1#ACQd625d000i0001296i0001181#COLC024#RSMd300#RSSd300#FMTJPG #JPGd100"
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "native", card_options=card_driver.Options(True, "low"),
            speed=CAPTURE_FLAGS, readback=applied.replace(field, replacement))
    assert commands.count(RESULT) == 2
    assert not any(c.startswith((b"IMG ", b"TRDT")) for c in commands)


@pytest.mark.parametrize("warning", [b"#dfiDFED", b"#errADF DFED"])
def test_double_feed_with_final_pixels_cannot_complete_a_pair(loopback, tmp_path, warning):
    run, commands = loopback
    jpeg = io.BytesIO()
    Image.new("RGB", (64, 64)).save(jpeg, format="JPEG")
    frames = [(b"#typIMGA#peni0000064i0000064" + warning, jpeg.getvalue())]
    with pytest.raises(capture.CaptureError, match="double feed"):
        run(tmp_path, "native", frames=frames)
    assert commands.count(b"IMG x0000000") == 1 and _only_replies(tmp_path)


@pytest.mark.parametrize("warning", [{"status": b"#ERRADF DFED#---"}, {"transfer": b"#errADF DFED"}])
def test_existing_double_feed_blocks_capture_without_retry(loopback, tmp_path, warning):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="double feed"):
        run(tmp_path, "native", **warning)
    assert commands.count(b"STATx0000000") == 1
    assert commands.count(b"TRDTx0000000") == int("transfer" in warning)
    assert not any(c.startswith(b"IMG ") for c in commands)
    if "status" in warning:
        assert not any(c.startswith(b"PARA") for c in commands)


@pytest.mark.parametrize("flag,expected", [(b"", "unreported"), (b"DFL0", "off")])
def test_speed_alone_requires_active_readback_and_distinguishes_detection(loopback, tmp_path, flag, expected):
    run, commands = loopback
    run(tmp_path, "native", card_speed="slow", speed=b"#ADFSLOW",
        readback=b"#ADFDPLXSLOW" + flag + COLOR_300 + WINDOW_300)
    receipt = json.loads((tmp_path / "sane.json").read_text())
    assert receipt["applied_speed"] == "slow" and receipt["applied_double_feed"] == expected
    assert commands[commands.index(b"TRDTx0000000") - 1] == RESULT
    assert receipt["verified_window_px"] == [625, 0, 1296, 1181]
    assert card_driver.confirmed(receipt, "native", "slow", 300, 1, require_readback=False)
    for key, value in (("applied_speed", "fast"), ("img_reader", "v1"), ("verified_window_px", None)):
        assert not card_driver.confirmed(receipt | {key: value}, "native", "slow", 300, 1, require_readback=False)


def test_coerced_native_speed_does_not_feed(loopback, tmp_path):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "native", card_speed="slow", speed=b"#ADFSLOW",
            readback=b"#ADFDPLXFAST" + COLOR_300 + WINDOW_300)
    assert not any(c.startswith((b"TRDT", b"IMG ")) for c in commands)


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
    params, = [block for block in commands if block.startswith(b"#ADFDPLX")]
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
    assert ("verified_window_px" in report) == (mode == "overscan")
    assert commands.count(RESULT) == 1 + (mode == "overscan")
    assert [p["received_lines"] for p in report["pages"]] == [782, 775]


@pytest.mark.parametrize("mode,features,prefix", [
    ("software-overscan", b"#ADFOVTN", b"#ADFDPLXOVTN#"),
    ("overscan-end", b"#ADFOVSNOVTN#ADFPEDT", b"#ADFDPLXOVSNPEDT#"),
])
@pytest.mark.parametrize("dpi", [300, 600])
def test_border_modes_read_back_the_window_before_one_feed(loopback, tmp_path, mode, features, prefix, dpi):
    run, commands = loopback
    pages = run(tmp_path, mode, overscan=False, speed=features, dpi=dpi)
    params, = [cmd for cmd in commands if cmd.startswith(b"#ADFDPLX")]
    assert params.startswith(prefix) and b"CRP " not in params and b"SKEW" not in params
    assert b"\x1cZ" not in commands and commands.count(b"TRDTx0000000") == 1
    start = commands.index(params)
    assert commands[start + 1:start + 3] == [RESULT, b"TRDTx0000000"]
    report = json.loads((tmp_path / "sane.json").read_text())
    assert report["mode"] == mode and report["overscan_requested"]
    assert mode in report["advertised_modes"]
    if mode == "software-overscan":
        assert report["advertised_modes"] == ["native", "software-overscan"]
    left, top, width, height = report["verified_window_px"]
    assert left > 0 and top == 0 and abs(width * 25.4 / dpi - 110) < 1 and abs(height * 25.4 / dpi - 100) < 1
    assert b"#ACQi%07di%07di%07di%07d" % (left, top, width, height) in params
    assert len(pages) == 2 and [p["received_lines"] for p in report["pages"]] == [782, 775]


def _shade(page, left, top, right, rows):
    """A card's shadow on the backing. It is darkest along the card and still visible in its last row."""
    fade = Image.linear_gradient("L").transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((right - left, rows))
    fade = Image.merge("RGB", [fade.point(lambda level: 45 + level // 3)] * 3)
    page.paste(ImageChops.subtract(page.crop((left, top, right, top + rows)), fade), (left, top))


def _paper_end_jpeg(width, rows, end, tail="backing", *, shadow=0, quality=100):
    """The FF-680W can encode the full requested window while reporting an earlier paper end."""
    page = Image.new("RGB", (width, rows), (198, 207, 215))
    noise = random.Random(17).randbytes(width * (rows - end + 16))
    strip = Image.frombytes("L", (width, rows - end + 16), noise).point(lambda level: 199 + level % 15)
    page.paste(strip, (0, end - 16))
    if tail == "repeat":
        page.paste(strip.crop((0, 0, width, 16)), (0, rows - 16))
    elif tail == "sheet":
        page.paste((130, 90, 50), (width // 3, rows - 12, width // 2, rows))
    elif tail == "rails":
        page.paste((172, 181, 193), (0, 0, width // 50, end - 16))
    elif tail != "backing":
        page.paste(tail, (0, end, width, rows))
    if shadow:
        _shade(page, width // 4, end, width * 3 // 4, shadow)
    stream = io.BytesIO()
    page.save(stream, format="JPEG", quality=quality, subsampling=1)
    return stream.getvalue()


@pytest.mark.parametrize("mode,dpi,end", [("overscan-end", 300, 1127), ("overscan-end", 600, 2146),
                                          ("overscan", 300, 1127), ("native", 300, 1127)])
def test_only_verified_paper_end_preserves_extra_backing_per_face(loopback, tmp_path, mode, dpi, end):
    run, commands = loopback
    width, rows = round(110 * dpi / 25.4) & ~7, round(100 * dpi / 25.4)
    frames, originals = [], []
    for face, tail in [(b"A", "backing"), (b"B", "white")]:  # The front also has a shadow past the marker.
        data = _paper_end_jpeg(width, rows, end, tail, shadow=20 if tail == "backing" else 0)
        originals.append(data)
        for offset in range(0, len(data), 65536):
            piece = data[offset:offset + 65536]
            marker = b"#peni%07di%07d" % (width, end) if offset + len(piece) == len(data) else b""
            frames.append((b"#typIMG" + face + marker, piece))
    paths = run(tmp_path, mode, dpi=dpi, speed=CAPTURE_FLAGS, frames=frames, card_options=card_driver.Options(True))
    assert commands.count(b"TRDTx0000000") == 1
    pages = json.loads((tmp_path / "sane.json").read_text())["pages"]
    assert [p["jpeg_lines"] for p in pages] == [rows, rows]
    assert [p["expected_lines"] for p in pages] == [end, end]
    assert [p["received_lines"] for p in pages] == [rows if mode == "overscan-end" else end, end]
    assert [p.get("backing_checked_from") for p in pages] == [end + 20 if mode == "overscan-end" else None, None]
    for path, original, p in zip(paths, originals, pages, strict=True):
        assert path.with_suffix(".jpg").read_bytes() == original
        with Image.open(path) as saved, Image.open(io.BytesIO(original)) as source:
            assert saved.size == (width, p["received_lines"])
            assert saved.tobytes() == source.crop((0, 0, width, saved.height)).tobytes()


@pytest.mark.parametrize("shadow", [0, 20])
@pytest.mark.parametrize("tail", ["white", (198, 207, 215), "repeat", "sheet", "rails"])
def test_uncertain_jpeg_tail_keeps_the_reported_end(tail, shadow):
    data = _paper_end_jpeg(512, 480, 416, tail, shadow=shadow)
    assert card_driver._decode(data, 512, 416, True, 0, paper_window=(512, 480)).height == 416


@pytest.mark.parametrize("quality", [100, 90])
@pytest.mark.parametrize("shadow,kept", [(1, True), (62, True), (108, True), (109, False)])
def test_shadow_past_the_paper_end_needs_as_much_clean_backing_behind_it(shadow, kept, quality):
    data = _paper_end_jpeg(2592, 2362, 2146, shadow=shadow, quality=quality)
    details = {}
    image = card_driver._decode(data, 2592, 2146, True, 0, measurements=details, paper_window=(2592, 2362))
    assert image.height == (2362 if kept else 2146)
    assert details.get("backing_checked_from") == (2146 + shadow if kept else None)
    assert "card_crosses_paper_end" not in details
    with Image.open(io.BytesIO(data)) as original:
        assert image.tobytes() == original.crop((0, 0, *image.size)).tobytes()


@pytest.mark.parametrize("mark,kept", [
    (((40, 40, 45), (1500, 2154, 1540, 2156)), True),  # a hair just past the marker
    (((40, 40, 45), (1500, 2300, 1540, 2302)), False),  # the same hair close to the end
    (((252, 252, 250), (1500, 2154, 1503, 2157)), False),  # Bright marks can be the start of fill or paper.
    (((198, 207, 215), (0, 2200, 2592, 2362)), False),  # fill that only starts behind the shadow
    (((245, 245, 238), (546, 2230, 2046, 2362)), False),  # the next card, with a light or a dark border
    (((40, 45, 60), (546, 2230, 2046, 2362)), False),
])
def test_only_dark_marks_near_the_marker_are_kept(mark, kept):
    with Image.open(io.BytesIO(_paper_end_jpeg(2592, 2362, 2146, shadow=30))) as page:
        page.paste(*mark)
        assert card_driver.clear_from(page, 2146) == (2176 if kept else None)
        assert not card_driver._backing_after_end(page, 2146)


@pytest.mark.parametrize("levels,real", [(3, True), (2, False)])
def test_smooth_backing_at_the_usual_jpeg_quality_is_not_called_fill(levels, real):
    with Image.open(io.BytesIO(_paper_end_jpeg(2592, 2362, 2146))) as page:
        square = Image.new("L", (12, 12), 205)
        square.paste(205 + levels, (4, 4, 8, 8))
        page.paste(square.convert("RGB"), (320, 2240))
        assert card_driver.clear_from(page, 2146) == (2146 if real else None)


def test_extra_rows_require_an_exact_window_and_more_than_block_rounding():
    data = _paper_end_jpeg(512, 480, 416)
    assert card_driver._decode(data, 512, 416, True, 0, paper_window=(512, 480)).height == 480
    for window in (None, (512, 481), (504, 480)):
        assert card_driver._decode(data, 512, 416, True, 0, paper_window=window).height == 416
    assert card_driver._decode(data, 504, 416, True, 0, paper_window=(512, 480)).size == (504, 416)
    assert card_driver._decode(data, 512, 470, True, 0, paper_window=(512, 480)).height == 470


@pytest.mark.parametrize("mode,features", [
    ("software-overscan", b"#ADFOVSN#ADFPEDT"),
    ("software-overscan", b"#ADFOVTN!"),
    ("overscan-end", b"#ADFPEDT"),
    ("overscan-end", b"#ADFOVSNOVTN"),
])
def test_live_capability_must_cover_every_flag(loopback, tmp_path, mode, features):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="does not advertise"):
        run(tmp_path, mode, overscan=False, speed=features)
    assert not any(cmd.startswith((b"PARA", b"TRDT", b"IMG ")) for cmd in commands)
    assert commands[-1] == b"FIN x0000000" and not list(tmp_path.iterdir())


@pytest.mark.parametrize("ack", [b"", b"#parLOST", b"#parFAIL", b"#parOK  #parFAIL", b"#errADF BUSY"])
def test_invalid_or_lost_parameter_ack_aborts_before_readback(loopback, tmp_path, ack):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="did not accept"):
        run(tmp_path, "overscan", ack=ack)
    assert commands.count(RESULT) == 1 and b"TRDTx0000000" not in commands
    assert commands[-1] == b"FIN x0000000" and _only_replies(tmp_path)


@pytest.mark.parametrize("options", [
    {"readback": b""},
    {"readback": b"#ADFDPLXOVSN"},
    {"readback_header": b"#errADF BUSY"},  # Followed by a correct data payload.
    {"readback": b"#ADFDPLX#ACQi0000625i0000000i0001296i0001181"},
    {"readback": b"#ADFDPLXOVSN#ACQi0000625i0000001i0001296i0001181"},
    {"readback": b"#ADFDPLXOVSN#ACQi0000625i0000000i0001296i000118"},
    {"readback": b"#ADFDPLXOVSN#ACQi0000625i0000000i0001296i000118X"},
    {"readback": b"#ADFDPLXOVSN#ACQi0000625i0000000i0001296i0001181#ADFDPLXOVSN"},
])
def test_unconfirmed_overscan_never_transfers_or_retries(loopback, tmp_path, options):
    run, commands = loopback
    if "readback" in options and options["readback"]:
        options = {**options, "readback": options["readback"] + COLOR_300}
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "overscan", **options)
    assert commands.count(RESULT) == 2 and not any(c.startswith((b"TRDT", b"IMG ")) for c in commands)
    assert commands[-1] == b"FIN x0000000" and _only_replies(tmp_path)


@pytest.mark.parametrize("applied", [b"OVTN", b"DPLXOVSN", b"DPLXOVTNSKEW", b"DPLXOVTNCRP ",
                                      b"DPLXOVTNCRPI", b"DPLXOVTNOVSN", b"DPLXOVTNPEDT"])
def test_changed_mode_or_device_edits_block_software_overscan(loopback, tmp_path, applied):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "software-overscan", speed=b"#ADFOVTN",
            readback=b"#ADF" + applied + WINDOW_300 + COLOR_300)
    assert b"TRDTx0000000" not in commands


def test_readback_accepts_reordered_flags_and_decimal_coordinates(loopback, tmp_path):
    run, commands = loopback
    pages = run(tmp_path, "overscan-end", speed=b"#ADFPEDT",
                readback=WINDOW_300 + b"#ADFPEDTOVSNDPLX" + COLOR_300)
    assert len(pages) == 2 and commands.count(b"TRDTx0000000") == 1


def test_wifi_full_result_keeps_binary_color_data_separate_from_the_settings(loopback, tmp_path):
    run, commands = loopback
    # Measured FF-680W field order with synthetic binary tables. The final
    # bytes of a gamma table and the matrix must never be parsed as flags.
    tables = (b"#GMTRED h100" + b"\x00" * 249 + b"#ADFERR" +
              b"#CMXUM08h009#JPGd001\x00\x00\x00\x00")
    reply = (b"#ADF#ADFDPLX#COLC024#FMTJPG #JPGd100#GMMUG18" + tables
             + b"#RSMd300#RSSd300#CRPd000#LAMOFF #PAGd000#BSZi1048576" + WINDOW_300)
    run(tmp_path, "native", card_options=card_driver.Options(True), speed=CAPTURE_FLAGS,
        idle=IDLE, readback=reply, quality=100)
    assert commands.count(RESULT) == 2 and commands.count(b"TRDTx0000000") == 1
    assert commands[commands.index(b"TRDTx0000000") - 1] == RESULT


@pytest.mark.parametrize("source", [
    b"#ADF", b"#ADF#ADF#ADFDPLX", b"#ADF#ADFDPLX#ADFDPLX", b"#ADFDPLX#ADF",
    b"#ADFDPLX#ADFCRP ", b"#ADFDPLX#ADFSKEW", b"#ADFDPLX#ADFOVSN",
    b"#ADFDPLX#ADFDFL0#ADFDFL1", b"#ADFDPLX#ADFFAST#ADFSLOW", b"#ADFDPLX#ADFXXXX",
    b"#ADFDPLX#CMXUM08h0x9", b"#ADFDPLX#GMTRED h100",
])
def test_incomplete_or_conflicting_result_never_feeds(loopback, tmp_path, source):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "native", card_options=card_driver.Options(True), speed=CAPTURE_FLAGS,
            readback=source + COLOR_300.replace(b"d090", b"d100") + WINDOW_300)
    assert commands.count(RESULT) == 2 and commands[-1] == b"FIN x0000000"
    assert not any(cmd.startswith((b"TRDT", b"IMG ")) for cmd in commands)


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


@pytest.mark.parametrize("invalid", [b"#typIM0C", b"#typIM0", b"#errADF PJ  ", b"#errADF"])
def test_unknown_side_or_error_with_page_end_never_becomes_a_front(loopback, tmp_path, invalid):
    run, commands = loopback
    jpeg = io.BytesIO()
    Image.new("RGB", (64, 64)).save(jpeg, format="JPEG")
    frames = [(invalid + b"#peni0000064i0000064", jpeg.getvalue())]
    with pytest.raises(capture.CaptureError, match="transfer failed"):
        run(tmp_path, "software-overscan", speed=b"#ADFOVTN", frames=frames)
    assert commands.count(b"IMG x0000000") == 1
    if invalid.startswith(b"#typ"):
        assert {p.name for p in tmp_path.iterdir()} == {"unassigned.part", "replies.jsonl"}
        assert (tmp_path / "unassigned.part").read_bytes() == jpeg.getvalue()
    else:
        assert _only_replies(tmp_path)


@pytest.mark.parametrize("order", ["front", "back", "interleaved"])
def test_each_reply_identifies_its_own_pixels_or_metadata(loopback, tmp_path, order):
    run, commands = loopback
    front, back = _jpeg("red"), _jpeg("blue")
    a = [(START + FRONT + FRONT, front[:1]), (FRONT, front[1:]), (END + FRONT, b"")]
    b = [(BACK + START, b""), (BACK, back[:-1]), (BACK + END, back[-1:])]
    frames = {"front": a + b, "back": b + a, "interleaved": [a[0], b[0], b[1], a[1], b[2], a[2]]}[order]
    # Empty replies, even ones mentioning the completed side, never assign the next block.
    frames[5:5] = [(b"", b""), (BACK, b"")]
    pages = run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, idle=IDLE, frames=frames)
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == len(frames)
    assert [page.with_suffix(".jpg").read_bytes() for page in pages] == [front, back]
    receipt = json.loads((tmp_path / "sane.json").read_text())
    assert receipt["img_reader"] == "v2"
    assert [page["side"] for page in receipt["pages"]] == ["front", "back"]


@pytest.mark.parametrize("fields", [
    b"", END, FRONT + BACK + END, FRONT + END + BACK, FRONT + END + END,
    FRONT + b"#pend064d063" + END, FRONT + b"#peni0000064", FRONT + b"#pend064d06x",
    FRONT + b"#pend064d064X", FRONT + START + b"#pstd064d001d064",
])
def test_ambiguous_img_never_assigns_pixels_or_reads_again(loopback, tmp_path, fields):
    run, commands = loopback
    payload = _jpeg("red")
    with pytest.raises(capture.CaptureError, match="duplex image headers"):
        run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, idle=IDLE, frames=[(fields, payload)])
    assert commands.count(b"TRDTx0000000") == commands.count(b"IMG x0000000") == 1
    assert {p.name for p in tmp_path.iterdir()} == {"unassigned.part", "replies.jsonl"}
    assert (tmp_path / "unassigned.part").read_bytes() == payload


@pytest.mark.parametrize("fields,payload", [(b"", b"continuation"), (START, b""), (END, b""), (FRONT + BACK, b"")])
def test_missing_or_conflicting_side_never_inherits_a_poll_or_previous_block(loopback, tmp_path, fields, payload):
    run, commands = loopback
    back, prefix = _jpeg("blue"), _jpeg("red")[:74]
    frames = [(BACK + END, back), (FRONT, prefix), (FRONT, b""), (fields, payload)]
    with pytest.raises(capture.CaptureError, match="duplex image headers"):
        run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, idle=IDLE, frames=frames)
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == len(frames)
    assert (tmp_path / "page_0001.part").read_bytes() == prefix
    assert (tmp_path / "page_0002.jpg").read_bytes() == back
    assert json.loads((tmp_path / "sane.json").read_text())["pages"][0] is None
    if payload:
        assert (tmp_path / "unassigned.part").read_bytes() == payload
    with pytest.raises(capture.CaptureError, match="Incomplete"):
        scanner_evidence.archive(tmp_path, tmp_path / "library", {"pilot_cards": 1})


def test_first_block_cannot_inherit_the_last_side_of_an_earlier_pair(loopback, tmp_path):
    run, commands = loopback
    front, back, unknown = _jpeg("red"), _jpeg("blue"), _jpeg("green")
    frames = [(FRONT + END, front), (BACK + END, back), (END, unknown)]
    with pytest.raises(capture.CaptureError, match="duplex image headers"):
        run(tmp_path, pilot_cards=3, speed=CAPTURE_FLAGS, idle=IDLE, frames=frames)
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == 3
    assert [p.read_bytes() for p in sorted(tmp_path.glob("*.jpg"))] == [front, back]
    assert (tmp_path / "unassigned.part").read_bytes() == unknown
    assert not (tmp_path / "page_0004.part").exists()


@pytest.mark.parametrize("warning,error", [(b"#dfiDFED", "double feed"), (b"#atnCAN ", "cancel")])
def test_ambiguous_header_cannot_mask_device_errors(loopback, tmp_path, warning, error):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match=f"(?i){error}"):
        run(tmp_path, "native", frames=[(FRONT + BACK + END + warning, _jpeg("red"))])
    assert commands.count(b"TRDTx0000000") == commands.count(b"IMG x0000000") == 1
    assert _only_replies(tmp_path)


@pytest.mark.parametrize("first_complete", [True, False])
def test_missing_end_cannot_join_two_same_side_jpegs(loopback, tmp_path, first_complete):
    run, commands = loopback
    front, back, other = _jpeg("red"), _jpeg("blue"), _jpeg("green")
    first = front if first_complete else front[:-2]
    frames = [(FRONT, first), (BACK + END, back), (FRONT + END, other)]
    with pytest.raises(capture.CaptureError, match="JPEG"):
        run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, idle=IDLE, frames=frames)
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == 3
    assert (tmp_path / "page_0001.part").read_bytes() == first + other
    assert (tmp_path / "page_0002.jpg").read_bytes() == back
    assert not (tmp_path / "page_0001.tif").exists()
    assert json.loads((tmp_path / "sane.json").read_text())["pages"][0] is None


def test_archived_overscan_confirmation_cannot_replace_a_verified_pass():
    report = {"backend": "epsonds-card-v1", "mode": "overscan", "overscan_requested": True,
              "overscan_advertised": True, "pages": [{"expected_lines": 1080, "received_lines": 1080}] * 2}
    args = ("overscan", "default", 300, 1)
    assert card_driver.confirmed(report, *args, require_readback=False)
    assert not card_driver.confirmed(report, *args, require_readback=True)
    report.update(verified_window_px=[625, 0, 1296, 1181], advertised_modes=["native"])
    assert not card_driver.confirmed(report, *args, require_readback=True)
    report["advertised_modes"].append("overscan")
    assert card_driver.confirmed(report, *args, require_readback=True)
    for pages in (None, [None, None], [{}, {}], [{"expected_lines": 1080}] * 2):
        assert not card_driver.confirmed(report | {"pages": pages}, *args, require_readback=True)


@pytest.mark.parametrize("speed,level", [("slow", "default"), ("default", "low")])
def test_old_reader_cannot_apply_unverified_feeder_settings(speed, level):
    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": 600}
    lib = SimpleNamespace(sane_epsonds_card_read_v2=Mock(), sane_epsonds_card_prepare_v2=Mock())
    with pytest.raises(RuntimeError, match="verify feeder controls.*No feed"):
        card_driver.prepare(lib, None, "native", settings, speed, card_driver.Options(double_feed=level))
    lib.sane_epsonds_card_prepare_v2.assert_not_called()


@pytest.mark.parametrize("flags,expected", [((2, -1), "unreported"), ((2, 0), "off"), ((2, 128), "low")])
def test_native_receipt_checks_applied_feed_fields(flags, expected):
    def window(handle, values):
        values[:] = card_driver.PILOT_WINDOW
        return 1

    def applied(handle, values):
        values[:] = flags
        return 0

    lib = SimpleNamespace(sane_epsonds_card_window_v1=Mock(side_effect=window),
                          sane_epsonds_card_applied_v1=Mock(side_effect=applied))
    options = card_driver.Options(double_feed="low" if expected == "low" else "default")
    report = {"backend": "epsonds-card-v1", "mode": "native", "speed": "slow", "img_reader": "v2",
              "overscan_requested": False, "advertised_modes": ["native"], "settings": {"resolution": 600},
              **options.fields(), "pages": [{"expected_lines": 1080, "received_lines": 1080}] * 2}
    card_driver.record_window(lib, None, report, True)
    assert report["applied_speed"] == "slow" and report["applied_double_feed"] == expected
    args = ("native", "slow", 600, 1)
    assert card_driver.confirmed(report, *args, require_readback=False, options=options)
    for key, value in (("applied_speed", "fast"), ("applied_double_feed", "high"), ("verified_window_px", None)):
        assert not card_driver.confirmed(report | {key: value}, *args, require_readback=False, options=options)


def test_old_binary_cannot_silently_run_unverified_overscan():
    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100}
    for mode in ("overscan", *card_driver.EXTRA_MODES):
        with pytest.raises(RuntimeError, match="Rebuild"):
            card_driver.prepare(object(), None, mode, settings)


def test_previous_reader_cannot_start_a_new_verified_pass_or_upgrade_an_old_receipt():
    lib = SimpleNamespace(sane_epsonds_card_read_v1=Mock(), sane_epsonds_card_prepare_v2=Mock(return_value=7),
                          sane_epsonds_card_window_v1=Mock(), sane_epsonds_card_options_v1=Mock())
    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": 600}
    for mode in ("native", "overscan", "overscan-end"):
        with pytest.raises(RuntimeError, match="Rebuild.*duplex.*No feed started"):
            card_driver.prepare(lib, None, mode, settings, options=card_driver.Options(True))
    lib.sane_epsonds_card_prepare_v2.assert_not_called()
    lib.sane_epsonds_card_options_v1.assert_not_called()
    lib.sane_epsonds_card_read_v1.assert_not_called()
    control = card_driver.prepare(lib, None, "native", settings)
    assert control["img_reader"] == "v1"
    control.update(verified_window_px=[1251, 0, 2592, 2362], pages=[{"expected_lines": 1, "received_lines": 1}] * 2)
    args = ("native", "default", 600, 1)
    assert card_driver.confirmed(control, *args, require_readback=False)
    assert not card_driver.confirmed(control, *args, require_readback=True)
    # A saved receipt predating this change is still measurable as before.
    del control["img_reader"]
    assert card_driver.confirmed(control, *args, require_readback=True)


def test_pilot_with_a_previously_capable_v1_plugin_stops_before_start(tmp_path, monkeypatch, capsys, sane_profile):
    def open_stub(device, handle):
        handle._obj.value = 1
        return 0

    def formats(handle, limits):
        limits[0], limits[1] = 1, 100
        return card_driver.FORMATS["JPEG"]

    lib = SimpleNamespace(sane_init=Mock(return_value=0), sane_open=open_stub, sane_close=Mock(), sane_exit=Mock(),
                          sane_start=Mock(side_effect=AssertionError("No feed with the previous reader")),
                          sane_epsonds_card_prepare_v2=Mock(return_value=7), sane_epsonds_card_window_v1=Mock(),
                          sane_epsonds_card_formats_v1=Mock(side_effect=formats),
                          sane_epsonds_card_options_v1=Mock(return_value=0), sane_epsonds_card_read_v1=Mock(),
                          sane_epsonds_card_applied_v1=Mock())
    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": 600, "adf-crp": 0, "adf-skew": 0}
    monkeypatch.setattr(sane_client, "_load_libsane", lambda path: lib)
    monkeypatch.setattr(sane_client, "_calibration_settings", lambda *args: settings)
    args = ["scan", "--confirm-loose", "--device", "epsonds:net:127.0.0.1", "--output-dir", str(tmp_path),
            "--width-mm", "110", "--height-mm", "100", "--calibration", "--resolution", "600",
            "--card-driver", "overscan-end", "--card-detail", "--pilot-cards", "1"]
    assert sane_client.main(args) == 1
    assert "No feed started" in capsys.readouterr().err
    lib.sane_start.assert_not_called()
    lib.sane_epsonds_card_read_v1.assert_not_called()
    lib.sane_close.assert_called_once()
    lib.sane_exit.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("completed", [True, False])
def test_repeated_side_or_changed_padding_preserves_both_blocks_without_reassignment(tmp_path, completed):
    original, unrelated = _jpeg("red"), _jpeg("green")
    payloads = [ctypes.create_string_buffer(data) for data in (original, unrelated)]
    responses = iter([(sane_client.SANE_STATUS_EOF if completed else sane_client.SANE_STATUS_GOOD, 0),
                      (sane_client.SANE_STATUS_GOOD, 1)])

    def read(handle, output):
        rc, index = next(responses)
        chunk = output._obj
        chunk.data = ctypes.addressof(payloads[index])
        chunk.size = len(payloads[index].raw) - 1
        chunk.back, chunk.jpeg, chunk.dummy = 0, 1, index
        chunk.width = chunk.height = 64
        return rc

    lib = SimpleNamespace(sane_epsonds_card_read_v2=Mock(side_effect=read))
    receipt = {"pages": [], "img_reader": "v2"}
    with pytest.raises(RuntimeError, match="Unexpected page" if completed else "row padding"):
        card_driver.receive_pair(lib, None, tmp_path, 600, receipt, 0, 0)
    assert lib.sane_epsonds_card_read_v2.call_count == 2
    assert (tmp_path / ("page_0001.jpg" if completed else "page_0001.part")).read_bytes() == original
    assert (tmp_path / "unassigned.part").read_bytes() == unrelated
    assert receipt["pages"][1] is None


def test_private_short_load_keeps_completed_pages_without_restarting(loopback, tmp_path):
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="transfer failed"):
        run(tmp_path, "native", pairs=3, calibration_cards=10)
    assert commands.count(b"TRDTx0000000") == 1
    assert len(list(tmp_path.glob("page_*.tif"))) == 6


@pytest.mark.parametrize("count", [1, 10])
def test_standard_wifi_calibration_caps_the_reader_and_cancels(tmp_path, monkeypatch, count, sane_profile):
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
    args = ["scan", "--confirm-loose", "--device", "epsonds:net:127.0.0.1", "--output-dir", str(tmp_path)]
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
    assert b"TRDTx0000000" not in commands and _only_replies(tmp_path)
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


@pytest.mark.parametrize("progressive", [True, False])
def test_single_jpeg_framing_skips_embedded_thumbnails_but_not_a_second_stream(progressive):
    thumbnail = _jpeg("blue")
    image = _jpeg("red", progressive=progressive)
    # A length-delimited APP segment may contain a complete nested JPEG.
    metadata = b"\xff\xef" + struct.pack(">H", len(thumbnail) + 2) + thumbnail
    frame = image[:2] + metadata + image[2:]
    assert frame.count(b"\xff\xd8") == frame.count(b"\xff\xd9") == 2
    for valid in (frame, bytearray(frame + b"\0" * 124)):
        assert card_driver._decode(valid, 64, 64, True, 0).getpixel((0, 0))[0] >= 250
    for invalid in (frame + thumbnail, frame[:-2] + thumbnail, frame + b"\0\1\xff\xd9",
                    frame[:-1], frame[:4] + b"\0\1" + frame[6:], frame[:4] + b"\xff\xff" + frame[6:]):
        with pytest.raises(RuntimeError, match="JPEG"):
            card_driver._decode(invalid, 64, 64, True, 0)


def test_jpeg_framing_accepts_stuffed_bytes_restart_markers_and_marker_fill(monkeypatch):
    # A framing-only fixture. Image decompression is a separate check.
    framed = b"\xff\xd8\xff\xda\x00\x02\x03\xff\x00\xd9\xff\xd2\x04\xff\xff\xd9"
    card_driver.check_jpeg_stream(framed)
    with pytest.raises(RuntimeError, match="Incomplete JPEG"):
        card_driver.check_jpeg_stream(framed[:-1])
    monkeypatch.setattr(card_driver, "MAX_BYTES", len(framed))
    with pytest.raises(RuntimeError, match="size"):
        card_driver.check_jpeg_stream(framed + b"\0")


@pytest.mark.parametrize("count", [1, 3, 4, 5, 10])
def test_pilot_uses_one_fixed_transfer_and_never_requests_an_extra_page(loopback, tmp_path, count):
    run, commands = loopback
    pages = run(tmp_path, pilot_cards=count, speed=CAPTURE_FLAGS, quality=100, pairs=count + 1, idle=IDLE)
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == 4 * count
    parameters, = [c for c in commands if c.startswith(b"#ADFDPLX")]
    assert parameters.startswith(b"#ADFDPLXOVSNPEDT#COLC024#FMTJPG #JPGd100")
    assert b"#RSMd600" in parameters and b"#RSSd600" in parameters
    assert not any(token in parameters for token in (b"FAST", b"SLOW", b"DFL", b"SKEW", b"CRP "))
    report = json.loads((tmp_path / "sane.json").read_text())
    assert report["verified_window_px"] == [1251, 0, 2592, 2362]
    assert b"#ACQi0001251i0000000i0002592i0002362" in parameters
    assert len(pages) == 2 * count and scanner_evidence.page_count(tmp_path) == 2 * count
    for i, (page, receipt) in enumerate(zip(pages, report["pages"], strict=True)):
        assert receipt["page"] == i + 1
        assert receipt["side"] == ("front" if i % 2 == 0 else "back")
        assert receipt["sha256"] == scanner_evidence.digest(page.with_suffix(".jpg"))
        assert receipt["tiff_sha256"] == scanner_evidence.digest(page)
    # The default simulator uses undersized 300 dpi payloads. Correct control flags
    # cannot certify that these files contain the requested frame.
    with pytest.raises(capture.CaptureError, match="disagrees"):
        scanner_evidence.archive(tmp_path, tmp_path / "library", {"dpi": 600, "pilot_cards": count})


@pytest.mark.parametrize("where", ["request", "readback"])
def test_pilot_rejects_an_off_center_origin_before_transfer(loopback, tmp_path, where):
    run, commands = loopback
    if where == "request":
        # A different bed width can move left even with the same 110 mm request.
        options = {"area_width": b"d840"}
    else:
        options = {"readback": (b"#ADFDPLXOVSNPEDT#ACQi0001250d000i0002592i0002362"
                                b"#COLC024#RSMd600#RSSd600#FMTJPG #JPGd100")}
    with pytest.raises(capture.CaptureError, match="No feed started"):
        run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, quality=100, idle=IDLE, **options)
    assert commands.count(RESULT) == (1 if where == "request" else 2)
    assert not any(c.startswith((b"TRDT", b"IMG ")) for c in commands)
    assert not list(tmp_path.iterdir())


def test_pilot_full_resolution_prefix_and_archive(loopback, tmp_path):
    run, commands = loopback
    folder = tmp_path / "transfer"
    folder.mkdir()
    frames = []
    for face, tail, shadow in ((b"A", "backing", 62), (b"B", "white", 0)):
        data = _paper_end_jpeg(2592, 2362, 2146, tail, shadow=shadow)
        for offset in range(0, len(data), 65536):
            piece = data[offset:offset + 65536]
            marker = b"#peni0002592i0002146" if offset + len(piece) == len(data) else b""
            frames.append((b"#typIMG" + face + marker, piece))
    run(folder, pilot_cards=1, speed=CAPTURE_FLAGS, quality=100, frames=frames, idle=IDLE)
    assert commands.count(b"TRDTx0000000") == 1
    transfer = scanner_evidence.archive(folder, tmp_path / "catalogue", {"dpi": 600, "pilot_cards": 1})
    assert transfer.private and transfer.verified_transfer and transfer.dpi == 600
    receipts = json.loads((folder / "sane.json").read_text())["pages"]
    assert [p.get("backing_checked_from") for p in receipts] == [2208, None]
    for path, height in zip(transfer.pages, (2362, 2146), strict=True):
        with Image.open(path) as page, Image.open(path.with_suffix(".jpg")) as raw:
            assert page.size == (2592, height) and raw.size == (2592, 2362)
            assert page.tobytes() == raw.crop((0, 0, *page.size)).tobytes()
    with pytest.raises(capture.CaptureError, match="Expected 6 pages"):
        scanner_evidence.archive(folder, tmp_path / "missing", {"dpi": 600, "pilot_cards": 3})


def test_jpeg_cut_short_is_kept_verbatim_without_a_second_start(loopback, tmp_path):
    run, commands = loopback
    chunk = b"\xff\xd8incomplete source"
    with pytest.raises(capture.CaptureError, match="Incomplete JPEG"):
        run(tmp_path, pilot_cards=1, speed=CAPTURE_FLAGS, quality=100, idle=IDLE,
            frames=[(b"#typIMG" + b"A#peni0002592i0002146", chunk)])
    assert (tmp_path / "page_0001.part").read_bytes() == chunk
    assert not list(tmp_path.glob("*.tif"))
    assert commands.count(b"TRDTx0000000") == 1


@pytest.mark.parametrize("options", [
    {"operator_confirmed": False}, {"resolution": 300}, {"duplex": False}, {"calibration": True},
    {"driver_crop": True}, {"card_speed": "fast"}, {"pilot_cards": True}, {"pilot_cards": 20},
    {"extra_options": ("--mode=Gray",)}, {"device": None}, {"scan_area_mm": None},
])
def test_invalid_pilot_never_looks_for_a_feeder(tmp_path, monkeypatch, options):
    def forbidden(*a, **kw):
        pytest.fail("Do not discover a scanner or issue a command.")
    monkeypatch.setattr(capture, "find_scanner", forbidden)
    monkeypatch.setattr(capture.subprocess, "run", forbidden)
    params = {"pilot_cards": 1, "operator_confirmed": True, "resolution": 600, "device": "epsonds:net:127.0.0.1"}
    with pytest.raises(capture.CaptureError):
        capture.scan_pages(tmp_path, **(params | options))


@pytest.mark.parametrize("shadow", [0, 62])
@pytest.mark.parametrize("tail", ["repeat", "flat_patch", "mirror_patch", "backing"])
def test_obscured_parts_of_a_full_size_captured_tail_are_a_veto_only(tail, shadow):
    width, height, end = 2592, 2362, 2146
    encoded = _paper_end_jpeg(width, height, end, "repeat" if tail == "repeat" else "backing", shadow=shadow)
    with Image.open(io.BytesIO(encoded)) as frame:
        if tail == "flat_patch":
            frame.paste((205, 205, 205), (320, end + 25, 332, end + 37))
        elif tail == "mirror_patch":
            patch = frame.crop((1485, end - 16, 1497, end))
            frame.paste(patch.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (1485, end + 85))
        if tail.endswith("_patch"):
            out = io.BytesIO()
            frame.save(out, format="JPEG", quality=100, subsampling=1)
            encoded = out.getvalue()
    received = card_driver._decode(bytearray(encoded), width, end, True, 0, paper_window=(width, height))
    assert received.height == (height if tail == "backing" else end)
