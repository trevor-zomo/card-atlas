"""A linear pass keeps whites and blacks, and its pages keep the usual look. Never open a scanner."""

import io
import json
import random

import numpy as np
import pytest
from PIL import Image

from card_grading import capture, card_driver, card_tone, scanner_evidence
from test_card_driver import CAPTURE_FLAGS, _only_replies, loopback  # noqa: F401
from test_card_replies import frames, jpeg

LINEAR = card_driver.Options(True, "default", "linear")
STRAIGHT = bytes(range(256))
HEADS = (b"#GMTRED h100", b"#GMTGRN h100", b"#GMTBLU h100")
MATRIX = b"#CMXUM08h009"
NEUTRAL = bytes([32, 0, 0, 0, 32, 0, 0, 0, 32])


def _sent(commands):
    request, = [c for c in commands if c.startswith(b"#ADF")]
    return request


def _parts(request):
    """The three curves and the matrix of a request, and the request without them."""
    parts = []
    for head, size in [(head, 256) for head in HEADS] + [(MATRIX, 9)]:
        start = request.index(head) + len(head)
        parts.append(request[start:start + size])
        request = request[:start] + b"." * size + request[start + size:]
    return parts, request


def _signed(byte):
    return -(byte & 0x7F) if byte & 0x80 else byte


def _scene(size=(1296, 1088)):
    """Many colors, with a white border that the document curve would clip."""
    colors = Image.frombytes("RGB", (54, 45), random.Random(5).randbytes(54 * 45 * 3))
    page = Image.new("RGB", size, (226, 222, 218))
    page.paste(colors.resize((size[0] - 200, size[1] - 200), Image.Resampling.NEAREST), (100, 100))
    return page


def _expected(pixels, look):
    """Written apart from the code under test: matrix, whole levels, then the scanner's own table."""
    red, green, blue = (np.array(row) / 32 for row in zip(*[iter(look["matrix"])] * 3, strict=True))
    levels = np.stack([pixels @ red, pixels @ green, pixels @ blue], -1)
    levels = np.rint(np.clip(levels, 0, 255)).astype(int)
    return np.stack([np.array(list(bytes.fromhex(look[name])))[levels[..., i]]
                     for i, name in enumerate(("red", "green", "blue"))], -1)


def test_linear_request_only_replaces_the_curves_and_the_color_matrix(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    requests = []
    for tone in card_driver.TONES:
        commands.clear()
        run(tmp_path / tone, "overscan-end", dpi=600, card_options=card_driver.Options(True, "low", tone),
            speed=CAPTURE_FLAGS, quality=100)
        requests.append(_parts(_sent(commands)))
        assert commands.count(b"TRDTx0000000") == 1
    (usual, rest), (linear, same) = requests
    assert rest == same and b"#GMMUG18" in rest and rest.endswith(b"\0\0\0")
    assert linear == [STRAIGHT] * 3 + [NEUTRAL]
    # The usual curve cuts off both ends. That is why this setting exists.
    assert all(curve[37] == 0 and curve[210] == 255 for curve in usual[:3]) and usual[3] != NEUTRAL
    # Its place in software is taken by exactly what the usual request holds.
    receipt = json.loads((tmp_path / "linear/sane.json").read_text())
    assert [receipt["look"][name] for name in ("red", "green", "blue")] == [curve.hex() for curve in usual[:3]]
    assert receipt["look"]["matrix"] == [_signed(usual[3][i]) for i in (4, 1, 7, 3, 0, 6, 5, 2, 8)]
    assert all(sum(receipt["look"]["matrix"][row:row + 3]) == 32 for row in (0, 3, 6))  # Greys stay grey.
    assert receipt["capture_options"] == {"detail": True, "double_feed": "low", "tone": "linear"}
    assert receipt["applied_tone"] == ["red", "green", "blue", "matrix"]
    before = json.loads((tmp_path / "standard/sane.json").read_text())
    assert "tone" not in before["capture_options"] and not {"look", "applied_tone"} & before.keys()


@pytest.mark.parametrize("mode,dpi", [("native", 300), ("overscan-end", 600)])
def test_page_gets_the_usual_look_and_the_original_keeps_its_whites(loopback, tmp_path, mode, dpi):  # noqa: F811
    run, commands = loopback
    page = _scene()
    originals = [jpeg(page), jpeg(page.rotate(180))]
    paths = run(tmp_path, mode, dpi=dpi, card_options=LINEAR, speed=CAPTURE_FLAGS,
                frames=frames(originals, page.size))
    receipt = json.loads((tmp_path / "sane.json").read_text())
    assert card_driver.confirmed(receipt, mode, "default", dpi, 1, require_readback=True, options=LINEAR)
    assert [p["jpeg_table_match"] for p in receipt["pages"]] == [100, 100]
    for path, original in zip(paths, originals, strict=True):
        assert path.with_suffix(".jpg").read_bytes() == original
        with Image.open(path) as saved, Image.open(io.BytesIO(original)) as source:
            assert saved.size == source.size == page.size
            pixels, raw = np.asarray(saved).astype(int), np.asarray(source).astype(int)
        expected = _expected(raw, receipt["look"])
        assert np.abs(pixels - expected).max() <= 1
        assert pixels[50, 50].tolist() == [255] * 3 and raw[50, 50].max() < 230
        assert np.abs(raw - expected).mean() > 10  # Not simply unchanged.
    assert commands.count(b"TRDTx0000000") == 1


def _curve(value):
    return b"".join(head + value for head in HEADS)


@pytest.mark.parametrize("echo", [
    lambda sent: _curve(bytes(max(0, min(255, 2 * n - 60)) for n in range(256))),
    lambda sent: sent.replace(STRAIGHT, STRAIGHT[:200] + b"\xc9" + STRAIGHT[201:], 1),
    lambda sent: sent.replace(HEADS[2] + STRAIGHT, HEADS[2] + STRAIGHT[::-1]),
    lambda sent: sent.replace(MATRIX + NEUTRAL, MATRIX + b" \x01\x84\x00\x1f\x00\x00\x00$"),
    lambda sent: sent + HEADS[0] + STRAIGHT,
    lambda sent: sent + b"#CMXUNIT",
    lambda sent: b"#GMTRED h0ff" + STRAIGHT[:255],
    lambda sent: b"#GMTRED ",
    lambda sent: b"#CMXUM08h008" + NEUTRAL[:8],
    lambda sent: b"#CMXUM16",
], ids=["document-curve", "one-level", "blue-only", "other-matrix", "red-twice", "matrix-twice", "short-curve",
        "no-curve", "short-matrix", "unknown-matrix"])
def test_any_other_active_tone_stops_before_the_feed(loopback, tmp_path, echo):  # noqa: F811
    run, commands = loopback
    with pytest.raises(capture.CaptureError, match="did not confirm.*tone.*No feed started"):
        run(tmp_path, "native", card_options=LINEAR, speed=CAPTURE_FLAGS, tone=echo)
    assert not any(c.startswith((b"TRDT", b"IMG ")) for c in commands)
    assert commands[-1] == b"FIN x0000000" and _only_replies(tmp_path)


@pytest.mark.parametrize("echo,applied", [
    (lambda sent: b"", []), (lambda sent: HEADS[0] + STRAIGHT, ["red"]), (lambda sent: b"#CMXUNIT", ["matrix"]),
    # A color scan does not use the grey table, whatever it holds.
    (lambda sent: b"#GMTMONOh100" + b"\0" * 256 + HEADS[1] + STRAIGHT, ["green"]),
], ids=["nothing", "red", "neutral-by-name", "grey-table"])
def test_receipt_only_lists_what_the_scanner_reported_back(loopback, tmp_path, echo, applied):  # noqa: F811
    run, commands = loopback
    run(tmp_path, "native", card_options=LINEAR, speed=CAPTURE_FLAGS, tone=echo, quality=100)
    receipt = json.loads((tmp_path / "sane.json").read_text())
    assert receipt["applied_tone"] == applied and commands.count(b"TRDTx0000000") == 1
    assert card_driver.confirmed(receipt, "native", "default", 300, 1, require_readback=True, options=LINEAR)


def test_standard_pass_ignores_the_tables_that_the_scanner_reports(loopback, tmp_path):  # noqa: F811
    run, commands = loopback
    run(tmp_path, "native", card_options=card_driver.Options(True), speed=CAPTURE_FLAGS, quality=100,
        tone=lambda sent: _curve(STRAIGHT[::-1]) * 2)
    assert commands.count(b"TRDTx0000000") == 1


def test_older_driver_refuses_linear_tone_before_any_setting():
    class Old:
        """Anything else that is called fails the test."""

        sane_epsonds_card_applied_v1 = sane_epsonds_card_tone_v1 = None

    settings = {"tl-x": 0, "tl-y": 0, "br-x": 110.0, "br-y": 100.0, "resolution": 600}
    with pytest.raises(RuntimeError, match="Rebuild.*linear tone. No feed started"):
        card_driver.prepare(Old, None, "native", settings, options=LINEAR)


def test_tone_is_one_more_strict_option():
    assert LINEAR and card_driver.Options(tone="linear") and not card_driver.Options(tone="standard")
    assert card_driver.Options(tone="linear").fields() == {
        "capture_options": {"detail": False, "double_feed": "default", "tone": "linear"}}
    for options in (LINEAR, card_driver.Options(True, "low"), card_driver.Options()):
        assert card_driver.Options.from_request(options.fields()) == options
    for tone in ("Linear", "", None, True, 1, ["linear"]):
        with pytest.raises(ValueError):
            card_driver.Options(tone=tone)


def test_incomplete_receipt_never_passes_as_linear():
    look = {name: STRAIGHT.hex() for name in card_tone.COLORS} | {"matrix": [32, 0, 0, 0, 32, 0, 0, 0, 32]}
    receipt = {"applied_tone": ["red"], "look": look}
    assert card_tone.valid(receipt)
    for bad in ({"applied_tone": None}, {"applied_tone": ["mono"]}, {"look": None}, {"look": look | {"red": "00"}},
                {"look": look | {"blue": 7}}, {"look": look | {"matrix": [32] * 8}},
                {"look": look | {"matrix": [32.0] * 9}}, {"look": look | {"matrix": [200] * 9}}):
        assert not card_tone.valid(receipt | bad), bad
    assert not card_tone.valid({"applied_tone": []}) and not card_tone.valid({"look": look})


def test_straight_look_changes_nothing():
    look = {name: STRAIGHT.hex() for name in card_tone.COLORS} | {"matrix": [32, 0, 0, 0, 32, 0, 0, 0, 32]}
    page = _scene((300, 700))  # More than one strip.
    assert card_tone.Look(look).apply(page).tobytes() == page.tobytes()


def test_clipped_counts_only_the_card():
    pixels = np.full((100, 100, 3), 255, np.uint8)  # The bed may be white.
    pixels[20:80, 20:80] = 128
    pixels[20:35, 20:80] = (255, 200, 200)  # One color at its limit is enough.
    pixels[74:80, 20:80] = (0, 9, 9)
    corners = np.array([[20, 20], [79, 20], [79, 79], [20, 79]], float)
    assert card_tone.clipped(pixels, corners) == {"white": 0.25, "black": 0.1}
    assert card_tone.clipped(pixels, np.array([[-9, -9], [-5, -9], [-5, -5], [-9, -5]], float)) == {}


def test_difference_ignores_grain_and_reports_the_worst_color():
    page = _scene((600, 840))
    pixels = np.asarray(page).astype(int)
    grain = np.random.default_rng(1).integers(-6, 7, pixels.shape)
    noisy = Image.fromarray(np.clip(pixels + grain, 0, 255).astype(np.uint8))
    shifted = Image.fromarray(np.clip(pixels + (0, 0, 20), 0, 255).astype(np.uint8))
    assert card_tone.difference(page, page) == 0
    assert card_tone.difference(page, noisy) <= 1 < 15 < card_tone.difference(page, shifted) <= 20


def _scanner(tone):
    """Answer like a scanner: apply a matrix and curves to a card, then make the JPEG."""
    curves, matrix = tone()[:3], tone()[3]
    look = {name: curve.hex() for name, curve in zip(card_tone.COLORS, curves, strict=True)}
    look["matrix"] = [_signed(matrix[i]) for i in (4, 1, 7, 3, 0, 6, 5, 2, 8)]
    images = []
    for face in range(2):
        page = Image.new("RGB", (1296, 1088), (166, 173, 180))  # The feeder backing, before any curve.
        page.paste((226, 222, 218), (273, 12, 1023, 1062))
        art = Image.frombytes("RGB", (16, 20), random.Random(face).randbytes(16 * 20 * 3))
        page.paste(art.resize((670, 970)).point(lambda level: 20 + level * 5 // 6), (313, 52))
        page.paste((30, 28, 26), (400, 300, 900, 500))
        images.append(jpeg(Image.fromarray(_expected(np.asarray(page).astype(int), look).astype(np.uint8))))
    yield from frames(images, (1296, 1088))


@pytest.mark.parametrize("obeys", [True, False])
def test_calibration_shows_what_linear_tone_recovers_and_checks_the_look(
        loopback, tmp_path, monkeypatch, obeys):  # noqa: F811
    from card_grading import app_cards, calibration

    run, commands = loopback
    scan_pages, usual = capture.scan_pages, None

    def tone():
        return _parts(_sent(commands))[0] if obeys or not usual else usual

    def scan(folder, card_options, **_):
        with monkeypatch.context() as patch:
            patch.setattr(capture, "scan_pages", scan_pages)
            # This scanner does not report its tone back, so only the pictures can tell.
            return run(folder, "native", card_options=card_options, speed=CAPTURE_FLAGS, tone=lambda sent: b"",
                       frames=_scanner(tone))

    monkeypatch.setattr(capture, "scan_pages", scan)
    reports = []
    for name in card_driver.TONES:
        commands.clear()
        reports.append(calibration.scan_pass(
            tmp_path, reports[0]["session"] if reports else "new", "300-native", "A", "epsonds:net:127.0.0.1",
            feed="short", card_options=card_driver.Options(True, "default", name), operator_confirmed=True))
        usual = usual or _parts(_sent(commands))[0]
    standard, linear = reports
    assert standard["usable"] and linear["usable"], (standard["issues"], linear["issues"])
    before, result = standard["tone"], linear["tone"]
    assert before == {"clipped": before["clipped"]} and min(before["clipped"].values()) > 0.1
    assert result["reference"] == standard["id"] and result["before"] == before["clipped"] and result["limit"] == 6
    if obeys:
        assert max(result["clipped"].values()) < 0.01 and result["difference"] <= 1
    else:  # The curve is in the picture twice.
        assert min(result["clipped"].values()) > 0.1 and result["difference"] > 2 * result["limit"]
    # Both stay valid when they are read again, and A and B must share a tone.
    saved = calibration.history(tmp_path, linear["session"])
    assert saved["runs"] == json.loads(json.dumps(reports)) and not saved["unfinished"]
    assert saved["comparison"]["pairs"] == []
    folder = tmp_path / "calibration" / linear["session"] / linear["id"]
    row, = capture.import_folder(folder, tmp_path / "Box", "Test")
    assert app_cards.intact_sources(tmp_path / "Box", row)


@pytest.mark.parametrize("change", ["look", "standard", "page"])
def test_page_must_be_its_original_with_the_recorded_look(loopback, tmp_path, change):  # noqa: F811
    run, _ = loopback
    folder, page = tmp_path / "pass", _scene()
    folder.mkdir()
    paths = run(folder, "native", card_options=LINEAR, speed=CAPTURE_FLAGS, frames=frames([jpeg(page)] * 2, page.size))
    assert scanner_evidence.archive(folder, tmp_path / "Box", {}).verified_transfer
    receipt = json.loads((folder / "sane.json").read_text())
    if change == "look":
        receipt["look"]["red"] = STRAIGHT.hex()
    elif change == "standard":
        del receipt["capture_options"]["tone"]
    else:  # The scanner's linear image in place of the page, with a checksum to match.
        with Image.open(paths[0].with_suffix(".jpg")) as raw:
            raw.save(paths[0], dpi=(300, 300))
        receipt["pages"][0]["tiff_sha256"] = scanner_evidence.digest(paths[0])
    (folder / "sane.json").write_text(json.dumps(receipt))
    with pytest.raises(capture.CaptureError):
        scanner_evidence.archive(folder, tmp_path / "Other", {})
