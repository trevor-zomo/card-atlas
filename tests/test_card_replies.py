"""Keep every answer of the scanner, and read a calibration stack on after a damaged image. Never open a scanner."""

import ctypes
import hashlib
import io
import json

import pytest
from PIL import Image

from card_grading import capture, card_driver, card_replies, scanner_evidence
from card_grading.recovery_source import inspect_pilot_source
from test_card_driver import CAPTURE_FLAGS, IDLE, RESULT, _only_replies, _replies, loopback  # noqa: F401

NATIVE = card_driver.Options(True)


def jpeg(image, quality=100):
    stream = io.BytesIO()
    image.save(stream, "JPEG", quality=quality, subsampling=1)
    return stream.getvalue()


def frames(images, size=(1296, 300), block=65536):
    """Fronts and backs in turn, as the scanner sends them. The last block has the page end."""
    out = []
    for n, data in enumerate(images):
        for start in range(0, len(data), block):
            piece = data[start:start + block]
            end = b"#peni%07di%07d" % size if start + len(piece) == len(data) else b""
            out.append((b"#typIMG" + (b"B" if n % 2 else b"A") + end, piece))
    return out


def _stack(cards, cut=()):
    """Distinct images. The numbered ones stop two bytes short, yet the scanner calls them finished."""
    images = [jpeg(Image.new("RGB", (1296, 300), (10 * n, 90, 200))) for n in range(1, 2 * cards + 1)]
    return [data[:-2] if n in cut else data for n, data in enumerate(images, 1)]


def _headers(folder):
    return [entry["header"] for entry in _replies(folder) if "header" in entry]


class _Backend:
    """Hands over ready image blocks, then loses the connection. No socket and no driver."""

    def __init__(self, images, answered=lambda: None):
        self.blocks, self.answered = iter(frames(images)), answered

    def sane_epsonds_card_read_v2(self, handle, out):
        self.answered()
        tokens, data = next(self.blocks, (b"", b""))
        if not data:
            return 9
        self.data = ctypes.create_string_buffer(data, len(data))
        block = out._obj
        block.data, block.size = ctypes.addressof(self.data), len(data)
        block.back, block.jpeg, block.dummy, block.width, block.height = tokens[7:8] == b"B", 1, -1, 1296, 300
        return 5 if b"#pen" in tokens else 0

    @staticmethod
    def sane_strstatus(status):
        return b"Error during device I/O"


def _receipt(folder):
    return json.loads((folder / "sane.json").read_text())


def test_damaged_image_does_not_stop_a_calibration_stack_halfway(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    images = _stack(10, cut={2})
    sent = frames(images)
    with pytest.raises(capture.CaptureError) as error:
        run(tmp_path, "native", calibration_cards=10, card_options=NATIVE, speed=CAPTURE_FLAGS, frames=sent)
    text = str(error.value)
    assert "Incomplete JPEG" in text and "pair 1, channel 2" in text and "no fault" in text
    assert text.count("Keep the stack in order") == 1
    # One transfer, every image, and the usual cancel at the end. No second feed.
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == len(sent)
    assert commands[-2:] == [b"CAN x0000000", b"FIN x0000000"]
    good = [n for n in range(1, 21) if n != 2]
    assert sorted(p.name for p in tmp_path.glob("page_*.tif")) == [f"page_{n:04d}.tif" for n in good]
    assert all((tmp_path / f"page_{n:04d}.jpg").read_bytes() == images[n - 1] for n in good)
    assert [p.name for p in tmp_path.glob("*.part")] == ["page_0002.part"]
    assert (tmp_path / "page_0002.part").read_bytes() == images[1]
    receipt = _receipt(tmp_path)
    assert [n for n, page in enumerate(receipt["pages"], 1) if page] == good
    details, = receipt["damaged"]
    assert (details["page"], details["where"], details["bytes"]) == (2, "pair 1, channel 2", len(images[1]))
    assert details["sha256"] == hashlib.sha256(images[1]).hexdigest() and "Incomplete JPEG" in details["error"]
    log = _replies(tmp_path)
    assert log[-1]["error"] in text and "Incomplete JPEG" in log[-1]["error"]


@pytest.mark.parametrize("answer,expected", [
    (b"#errADF PJ  ", "jam or double feed"), (b"#errADF DFED", "jam or double feed"),
    (b"#dfiDFED", "jam or double feed"), (b"#errADF PE  ", "out of documents"), (b"#errADF OPN ", "cover"),
])
def test_later_fault_is_reported_with_the_damaged_image(loopback, tmp_path, answer, expected):  # noqa: F811
    run, commands = loopback
    sent = frames(_stack(2, cut={2})[:3]) + [(answer, b"")]
    with pytest.raises(capture.CaptureError) as error:
        run(tmp_path, "native", calibration_cards=10, card_options=NATIVE, speed=CAPTURE_FLAGS, frames=sent)
    text = str(error.value)
    assert "Incomplete JPEG" in text and "pair 1, channel 2" in text and "no fault" not in text
    assert "ended early" in text and expected in text.lower()
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == len(sent)
    assert sorted(p.name for p in tmp_path.glob("page_*.tif")) == ["page_0001.tif", "page_0003.tif"]
    fault, = [entry for entry in _replies(tmp_path) if "result" in entry]
    assert answer.decode() in fault["header"] and expected.split()[-1] in fault["result"].lower() + "feed"
    receipt = _receipt(tmp_path)
    assert [page["page"] for page in receipt["damaged"]] == [2]
    assert [page and page["page"] for page in receipt["pages"]] == [1, None, 3, None]


def test_last_page_notice_ends_a_short_load_without_another_request(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    sent = frames(_stack(1, cut={1}))
    sent[-1] = (sent[-1][0] + b"#lftd000", sent[-1][1])
    with pytest.raises(capture.CaptureError, match="pair 1, channel 1.*ended before pair 2 was complete"):
        run(tmp_path, "native", calibration_cards=10, card_options=NATIVE, speed=CAPTURE_FLAGS, frames=sent)
    assert commands.count(b"IMG x0000000") == len(sent) and commands[-1] == b"FIN x0000000"
    assert b"CAN x0000000" not in commands  # The scanner had finished by itself.
    assert (tmp_path / "page_0002.tif").is_file() and "#lftd000" in _headers(tmp_path)[-2]


def test_lost_connection_still_reports_the_damaged_image(tmp_path):
    images = _stack(2, cut={2})[:3]
    with pytest.raises(RuntimeError, match="pair 1, channel 2.*ended early.*device I/O"):
        card_driver.receive_load(_Backend(images), None, tmp_path, 300, {"pages": []}, 0, 0, 10)
    assert (tmp_path / "page_0002.part").read_bytes() == images[1]
    receipt = _receipt(tmp_path)
    assert [page["page"] for page in receipt["damaged"]] == [2]
    assert [page and page["page"] for page in receipt["pages"]] == [1, None, 3, None]


def test_every_damaged_image_is_kept_apart(loopback, tmp_path):  # noqa: F811
    run, _ = loopback
    images = _stack(10, cut={1, 4, 20})
    with pytest.raises(capture.CaptureError, match="pair 1, channel 1.*2 more images were damaged"):
        run(tmp_path, "native", calibration_cards=10, card_options=NATIVE, speed=CAPTURE_FLAGS, frames=frames(images))
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.part")} == {
        f"page_{n:04d}.part": images[n - 1] for n in (1, 4, 20)}
    receipt = _receipt(tmp_path)
    assert [page["page"] for page in receipt["damaged"]] == [1, 4, 20]
    assert [n for n, page in enumerate(receipt["pages"], 1) if not page] == [1, 4, 20]
    assert len(list(tmp_path.glob("page_*.tif"))) == 17


def test_stopping_after_a_damaged_image_does_not_claim_a_complete_load(tmp_path):
    answers = []
    backend = _Backend(_stack(1, cut={2}), lambda: answers.append(1))
    with pytest.raises(RuntimeError, match="was stopped") as error:
        card_driver.receive_load(backend, None, tmp_path, 300, {"pages": []}, 0, 0, 10, stopped=lambda: bool(answers))
    assert "no fault" not in str(error.value)


def _pilot_load(cards, cut=()):
    """Full-width faces, as one pilot load sends them."""
    size = card_driver.PILOT_WINDOW[2], 256
    images = [jpeg(Image.new("RGB", size, (10 * n, 90, 200))) for n in range(1, 2 * cards + 1)]
    images = [data[:-2] if n in cut else data for n, data in enumerate(images, 1)]
    return images, frames(images, size)


def _scan_pilot(monkeypatch, run, library, **options):
    """Put one simulated load of three cards through the ordinary intake."""
    scan_pages = capture.scan_pages

    def scan(folder, *args, **kwargs):
        monkeypatch.setattr(capture, "scan_pages", scan_pages)  # The simulator starts the real command.
        return run(folder, pilot_cards=kwargs["pilot_cards"], speed=CAPTURE_FLAGS, idle=IDLE, **options)

    monkeypatch.setattr(capture, "scan_pages", scan)
    confirmed = scanner_evidence.reserve_request(library, "damaged-pilot", {
        "kind": "ff680w", "batch": "Box", "pilot_cards": 3, "loose_confirmed": True})
    return capture.scan_into_library(library, "Box", 600, "epsonds:net:127.0.0.1", pilot_cards=3,
                                     operator_confirmed=True, request_id="damaged-pilot", reservation=confirmed)


def test_pilot_stops_at_a_damaged_image_so_its_finished_pairs_can_be_recovered(
        loopback, tmp_path, monkeypatch):  # noqa: F811
    run, commands = loopback
    images, sent = _pilot_load(3, cut={4})
    with pytest.raises(capture.CaptureError, match="Incomplete JPEG.*pair 2, channel 2"):
        _scan_pilot(monkeypatch, run, tmp_path, frames=sent)
    # A later face behind the gap would rule out recovery of the pairs before it.
    assert commands.count(b"TRDTx0000000") == 1 and commands.count(b"IMG x0000000") == len(sent[:-2])
    folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert sorted(p.name for p in folder.glob("page_*.tif")) == ["page_0001.tif", "page_0002.tif", "page_0003.tif"]
    assert (folder / "page_0004.part").read_bytes() == images[3] and "damaged" not in _receipt(folder)
    assert "pair 2, channel 2" in _replies(folder)[-1]["error"]
    load_id = json.loads((folder / "acquisition.json").read_text())["load_id"]
    source = inspect_pilot_source(tmp_path, folder.name, load_id=load_id)
    assert source.page_pairs == ((1, 2),) and card_replies.FILE in dict(source.sealed)
    (folder / card_replies.FILE).write_text("{}\n")  # The log is part of the sealed scan.
    with pytest.raises(capture.CaptureError):
        inspect_pilot_source(tmp_path, folder.name, load_id=load_id)


@pytest.mark.parametrize("options,error", [
    ({"readback": b"#ADFDPLX#COLC024#RSMd300#RSSd300#FMTJPG #JPGd090#ACQi0000625i0000000i0001296i0001181"}, "confirm"),
    ({"frames": [(b"#errADF PJ  ", b"")]}, "jam"),
], ids=["refused", "jam-before-any-image"])
def test_pilot_without_pages_leaves_nothing_to_review(loopback, tmp_path, monkeypatch, options, error):  # noqa: F811
    run, _ = loopback
    with pytest.raises(capture.CaptureError, match=error):
        _scan_pilot(monkeypatch, run, tmp_path, **options)
    assert not list(tmp_path.glob(capture.FAILED_SCANS_DIR + "/*"))


def test_complete_pilot_keeps_no_log(loopback, tmp_path):  # noqa: F811
    run, _ = loopback
    run(tmp_path, pilot_cards=3, speed=CAPTURE_FLAGS, idle=IDLE, frames=_pilot_load(3)[1])
    assert len(list(tmp_path.glob("page_*.tif"))) == 6 and not (tmp_path / card_replies.FILE).exists()


def test_log_has_every_answer_in_order_but_no_pixels_or_serial(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    images = _stack(1)
    polls = [(b"", b"")] * 3
    run(tmp_path, "native", card_options=NATIVE, speed=CAPTURE_FLAGS, frames=polls + frames(images, block=2048))
    log = _replies(tmp_path)
    codes = [entry["header"][:4] for entry in log]
    blocks = len(frames(images, block=2048))
    assert codes == ["STAT", "PARA", "RESA", "TRDT"] + ["IMG "] * (1 + blocks) + ["CAN ", "FIN "]
    # Three empty answers while the first image was not ready.
    assert log[4]["header"] == "IMG x0000000#---" and log[4]["repeats"] == 2 and log[4]["last_ms"] >= log[4]["ms"]
    settings = log[2]["data"]
    assert settings.startswith("#ADF#ADFDPLX") and "#JPGd100" in settings and "#GMTRED h100" in settings
    assert log[1]["header"] == "PARAx0000000#parOK  #---"
    assert [e for e in log if "data" in e] == [log[2]] and not any("error" in e or "result" in e for e in log)
    text = (tmp_path / "replies.jsonl").read_text()
    assert "TESTONLY" not in text and "JFIF" not in text and max(map(len, text.splitlines())) < 8000
    assert [e["ms"] for e in log] == sorted(e["ms"] for e in log) and log[0]["ms"] >= 0
    assert commands.count(RESULT) == 2  # The log asks the scanner for nothing extra.


def test_refused_setting_leaves_the_answer_that_shows_why(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    actual = (b"#ADFDPLX#COLC024#RSMd300#RSSd300#FMTJPG #JPGd090#ACQi0000625i0000000i0001296i0001181")
    with pytest.raises(capture.CaptureError, match="did not confirm"):
        run(tmp_path, "native", card_options=NATIVE, speed=CAPTURE_FLAGS, readback=actual)
    assert b"TRDTx0000000" not in commands and _only_replies(tmp_path)
    refused = _replies(tmp_path)[2]
    assert refused["data"] == actual.decode() + "#---" and refused["result"]


def test_refused_calibration_setting_says_why_without_pausing_the_comparison(
        loopback, tmp_path, monkeypatch):  # noqa: F811
    from card_grading import calibration

    run, _ = loopback
    scan_pages, answers = capture.scan_pages, {}

    def scan(folder, card_options, **_):
        with monkeypatch.context() as patch:
            patch.setattr(capture, "scan_pages", scan_pages)
            return run(folder, "native", card_options=card_options, speed=CAPTURE_FLAGS, **answers)

    monkeypatch.setattr(capture, "scan_pages", scan)
    setup = tmp_path, "new", "300-native", "A", "epsonds:net:127.0.0.1"
    with pytest.raises(capture.CaptureError):  # These plain pages show no card.
        answers["frames"] = [(b"#errADF PJ  ", b"")]
        calibration.scan_pass(*setup, card_options=NATIVE, operator_confirmed=True)
    answers = {"readback": b"#ADFDPLX#COLC024#RSMd300#RSSd300#FMTJPG #JPGd090#ACQi0000625i0000000i0001296i0001181"}
    with pytest.raises(capture.CaptureError, match="No feed started") as error:
        calibration.scan_pass(*setup, card_options=NATIVE, operator_confirmed=True)
    jammed, refused = sorted((tmp_path / "calibration").glob("*/*"), key=lambda folder: folder.stat().st_ctime)
    assert str(refused) not in str(error.value)
    for folder in (jammed, refused):
        assert {p.name for p in folder.iterdir()} == {"request.json", card_replies.FILE}
        saved = calibration.history(tmp_path, folder.parent.name)
        assert not saved["comparison"].get("paused") and saved["unfinished"]


def test_unwritable_folder_never_hides_the_scan_error(tmp_path, capsys):
    replies = card_replies.Replies(object())
    replies.entries.append({"ms": 1, "header": "FIN x0000000#---"})
    replies.keep(tmp_path / "missing", RuntimeError("Jammed"))
    assert "Could not save the scanner's answers" in capsys.readouterr().err
    replies.keep(tmp_path, RuntimeError("Jammed"))
    assert _replies(tmp_path) == [*replies.entries, {"error": "Jammed"}]
    replies.keep(tmp_path)  # Never in place of an earlier log.
    assert _replies(tmp_path)[-1] == {"error": "Jammed"} and "Could not save" in capsys.readouterr().err


class _Driver:
    """Stands in for the compiled buffer."""

    def __init__(self, *batches):
        batches = iter([b"", *batches])

        def take(room, size):
            data = next(batches)
            room.raw = data.ljust(size, b"\0")
            return len(data)

        self.sane_epsonds_card_replies_v1 = take


def _record(kind, data):
    return kind + len(data).to_bytes(2, "big") + data


def test_reply_log_reports_gaps_and_keeps_both_ends_of_a_long_wait():
    header = b"IMG x0000000#typIMGA#---".ljust(64, b"\0")
    other = b"IMG x0000000#typIMGB#---".ljust(64, b"\0")
    waits = [_record(b"H", header if n % 2 else other) for n in range(5000)]
    replies = card_replies.Replies(_Driver(_record(b"H", b"PARAx0000000#parOK  #---") + _record(b"!", b""), *waits,
                                           _record(b"H", b"IMG x0000000#errADF PJ  #---")))
    for _ in range(5001):
        replies.collect()
    replies.collect("Document feeder jammed")
    assert replies.entries[0]["header"].startswith("PARA") and replies.entries[1]["missing"]
    assert replies.entries[-1]["result"] == "Document feeder jammed" and "PJ" in replies.entries[-1]["header"]
    omitted, = [e["omitted"] for e in replies.entries if "omitted" in e]
    assert len(replies.entries) - 1 + omitted == 5003 and len(replies.entries) <= 3 * card_replies.KEEP


def test_driver_without_a_log_changes_nothing(tmp_path):
    replies = card_replies.Replies(object())
    replies.collect()
    replies.keep(tmp_path)
    assert not list(tmp_path.iterdir())


def test_compiled_buffer_checks_the_space_it_is_given():
    if not card_driver.PLUGIN.is_file():
        pytest.skip("Build drivers/ff680w first to test the compiled backend")
    take = ctypes.CDLL(str(card_driver.PLUGIN)).sane_epsonds_card_replies_v1
    take.argtypes = [ctypes.c_void_p, ctypes.c_int]
    assert take(None, 100) == -1 and take(ctypes.create_string_buffer(2), 2) == -1
    assert take(ctypes.create_string_buffer(3), 3) == 0
