import base64
import csv
import os
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter, ImageOps

pytest.importorskip("cv2")

from card_grading import capture  # noqa: E402

BACKGROUND = (25, 25, 28)
BORDER = (245, 245, 238)


def make_card(color, size=(750, 1050), border=40):
    card = Image.new("RGB", size, BORDER)
    card.paste(color, (border, border, size[0] - border, size[1] - border))
    return card


def on_scanner_background(card, margin=80, angle=3):
    """The card as a feeder scans it when nothing crops it: slightly crooked, with background around it."""
    rotated = card.rotate(angle, expand=True, fillcolor=BACKGROUND, resample=Image.BICUBIC)
    scan = Image.new("RGB", (rotated.width + 2 * margin, rotated.height + 2 * margin), BACKGROUND)
    scan.paste(rotated, (margin, margin))
    return scan


BACKING = (198, 207, 215)


def as_fed(card, angle=1.5):
    """The card as a sheet-fed scanner shows it: sideways and slightly crooked in front of the
    scanner's light backing, with white padding where the scan area is longer than the card."""
    sideways = card.rotate(-90, expand=True).rotate(angle, expand=True, fillcolor=BACKING, resample=Image.BICUBIC)
    scan = Image.new("RGB", (1296, 1181), "white")
    scan.paste(BACKING, (0, 0, 1296, sideways.height + 30))
    scan.paste(sideways, ((1296 - sideways.width) // 2, 8))
    return scan


def save(image, path, dpi=300):
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, dpi=(dpi, dpi))


def read_catalogue(library):
    with open(library / capture.CATALOGUE_FILE, newline="") as f:
        return list(csv.DictReader(f))


def names(card_scans):
    return [(scan.front.name, scan.back.name if scan.back else None) for scan in card_scans]


def test_fastfoto_files_are_paired_by_their_suffix():
    files = ["box_0002.jpg", "box_0010.jpg", "box_0001_b.jpg", "box_0001.jpg", "box_0001_a.jpg", "box_0002_b.jpg"]
    assert names(capture.pair_scans([Path(name) for name in files])) == [
        ("box_0001.jpg", "box_0001_b.jpg"), ("box_0002.jpg", "box_0002_b.jpg"), ("box_0010.jpg", None)]


def test_alternating_pages_are_paired_in_page_order():
    files = ["page_10.png", "page_2.png", "page_1.png", "page_11.png", "page_12.png"]
    paths = [Path(name) for name in files]
    assert names(capture.pair_scans(paths)) == [
        ("page_1.png", "page_2.png"), ("page_10.png", "page_11.png"), ("page_12.png", None)]
    assert names(capture.pair_scans(paths, single_sided=True))[1] == ("page_2.png", None)


def test_image_of_exactly_one_card_is_only_turned_upright():
    upright = make_card((200, 40, 40))
    upright.info["dpi"] = (300, 300)
    assert capture.isolate_card(upright)[0].size == (750, 1050)

    sideways = upright.rotate(90, expand=True)
    sideways.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(sideways)
    assert (card.size, note) == ((750, 1050), "")

    without_resolution = make_card((200, 40, 40), size=(500, 700))
    assert capture.isolate_card(without_resolution) == (without_resolution, "")


@pytest.mark.parametrize("angle", [-0.8, 0.8])
@pytest.mark.parametrize("sideways", [True, False])
def test_already_card_sized_feeder_image_is_levelled_without_changing_the_input(angle, sideways):
    card = make_card((40, 160, 60))
    scan = ImageOps.expand(card, 16, fill=BACKING).rotate(angle, Image.Resampling.BICUBIC, fillcolor=BACKING)
    if sideways:
        scan = scan.transpose(Image.Transpose.ROTATE_90)
    scan.info["dpi"] = (300, 300)
    before = scan.tobytes()
    result, note = capture.isolate_card(scan)
    assert note == "" and capture.size_of(result, 300) == "standard"
    assert result.size == pytest.approx((758, 1058), abs=1)
    assert scan.tobytes() == before
    for y in (100, result.height // 2, result.height - 100):
        assert result.getpixel((0, y)) == pytest.approx(BACKING, abs=10)
        assert result.getpixel((42, y))[0] > 200
        assert result.getpixel((46, y))[0] < 100


def test_card_with_scanner_background_around_it_is_cropped_and_straightened():
    scan = on_scanner_background(make_card((40, 160, 60)))
    scan.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(scan)
    assert note == ""
    assert abs(card.width - 750) <= 8 and abs(card.height - 1050) <= 8
    assert max(abs(a - b) for a, b in zip(card.getpixel((375, 12)), BORDER, strict=True)) < 40


def test_image_without_a_recognisable_card_is_kept_and_flagged():
    blank = Image.new("RGB", (1700, 2200), BACKGROUND)
    blank.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(blank)
    assert card.size == (1700, 2200)
    assert "no card" in note


def test_folder_from_scanner_software_is_imported_and_a_batch_can_be_added_to(tmp_path):
    folder, library = tmp_path / "fastfoto", tmp_path / "library"
    save(make_card((200, 40, 40)), folder / "box_0001.jpg")
    save(make_card((60, 60, 60)), folder / "box_0001_b.jpg")
    save(make_card((200, 40, 40)), folder / "box_0001_a.jpg")                      # enhanced copy: not needed
    save(on_scanner_background(make_card((40, 160, 60))), folder / "box_0002.jpg")
    save(make_card((60, 60, 60)).rotate(90, expand=True), folder / "box_0002_b.jpg")
    save(make_card((50, 80, 200)), folder / "box_0003.jpg")                         # its back is missing
    (folder / "notes.txt").write_text("not a scan")

    capture.main(["--library", str(library), "--batch", "box01", "--from_folder", str(folder)])

    rows = read_catalogue(library)
    assert [row["card_id"] for row in rows] == ["box01-0001", "box01-0002", "box01-0003"]
    assert [row["status"] for row in rows] == ["ok", "ok", "needs_review"]
    assert rows[2]["note"] == "no back image" and rows[2]["back_file"] == ""
    assert rows[0]["front_file"] == "images/box01/box01-0001_front.jpg" and rows[0]["dpi"] == "300"
    for row in rows[:2]:
        for side in ("front_file", "back_file"):
            with Image.open(library / row[side]) as image:
                assert abs(image.width - 750) <= 8 and abs(image.height - 1050) <= 8   # cropped and upright
                assert round(image.info["dpi"][0]) == 300

    # the next feeder load of the same box continues the numbering
    capture.main(["--library", str(library), "--batch", "box01", "--from_folder", str(folder)])
    all_rows = read_catalogue(library)
    assert [row["card_id"] for row in all_rows][3:] == ["box01-0004", "box01-0005", "box01-0006"]
    assert all_rows[0]["load_id"] and all_rows[0]["load_id"] != all_rows[3]["load_id"]
    assert len({r["load_id"] for r in all_rows}) == 2


def test_card_in_front_of_the_feeder_backing_is_cropped():
    # a white border differs little from the light backing, and the padding is as white as the border
    for color in ((200, 40, 40), (150, 135, 130)):
        scan = as_fed(make_card(color))
        scan.info["dpi"] = (300, 300)
        card, note = capture.isolate_card(scan)
        assert note == ""
        assert abs(card.width - 750) <= 12 and abs(card.height - 1050) <= 12

    empty = Image.new("RGB", (1296, 1181), "white")
    empty.info["dpi"] = (300, 300)
    assert capture.isolate_card(empty)[1] == "no card could be told apart from the background"


def test_fronts_of_fed_cards_are_turned_the_right_way_up(tmp_path, monkeypatch):
    def one_sided(top, bottom):
        card = make_card(top)
        card.paste(bottom, (40, 525, 710, 1010))
        return card

    # the top of the card (red) is at the right of the scan of its front and at the left of that of its back
    front = as_fed(one_sided((200, 40, 40), (40, 40, 200)), angle=0)
    back = as_fed(one_sided((200, 40, 40), (40, 40, 200)).rotate(180), angle=0)
    for arguments, expected_tops in (([], ("red", "red")), (["--flip"], ("blue", "blue"))):
        library = tmp_path / ("flipped" if arguments else "plain")
        run, _ = fake_scanimage([front, back])
        monkeypatch.setattr(capture.subprocess, "run", run)
        capture.main(["--library", str(library), "--batch", "box06", *arguments])
        (row,) = read_catalogue(library)
        assert row["status"] == "ok"
        tops = []
        for side in ("front", "back"):
            with Image.open(library / row[f"{side}_file"]) as image:
                red, _, blue = image.getpixel((375, 260))
            tops.append("red" if red > blue else "blue")
        assert tuple(tops) == expected_tops


def fake_scanimage(pages, stderr="scanimage: sane_start: Document feeder out of documents", devices=(),
                   page_dpi=300):
    """Stands in for scanimage: writes the given pages to the --batch pattern and records the scan command.

    ``devices`` are the scanners it lists; ``page_dpi`` is the resolution the pages state (None: none).
    """
    calls = []

    def run(command, **kwargs):
        class Result:
            returncode = 7
            stdout = ""
        if "-f" in command:   # the list of scanners
            Result.returncode, Result.stdout, Result.stderr = 0, "".join(f"{name}\n" for name in devices), ""
            return Result()
        calls.append(command)
        pattern = next(option for option in command if option.startswith("--batch=")).split("=", 1)[1]
        for number, page in enumerate(pages, start=1):
            page.save(pattern % number, **({"dpi": (page_dpi, page_dpi)} if page_dpi else {}))
        Result.stderr = stderr
        return Result()

    return run, calls


def test_scanning_the_feeder_fills_the_library(tmp_path, monkeypatch):
    front, back = make_card((200, 40, 40), size=(750, 1050), border=40), make_card((60, 60, 60), size=(750, 1050))
    run, calls = fake_scanimage([front, back, front, back])
    monkeypatch.setattr(capture.subprocess, "run", run)

    capture.main(["--library", str(tmp_path), "--batch", "box02", "--device", "epsonds:libusb:001:004",
                  "--scanimage_option=--depth=8"])

    (command,) = calls
    assert command[:3] == ["scanimage", "--device-name", "epsonds:libusb:001:004"]
    assert command[command.index("--source") + 1] == "ADF Duplex"
    # the fast settings: 300 dpi, a card-sized scan area, uncompressed pages, no driver cropping
    assert command[command.index("--resolution") + 1] == "300"
    assert command[command.index("-x") + 1] == "110" and command[command.index("-y") + 1] == "100"
    assert {"--format=tiff", "--depth=8"} <= set(command)
    assert "--adf-crp=yes" not in command
    rows = read_catalogue(tmp_path)
    assert [(row["card_id"], row["status"], row["dpi"]) for row in rows] == [
        ("box02-0001", "ok", "300"), ("box02-0002", "ok", "300")]
    assert sorted(path.name for path in (tmp_path / "images" / "box02").iterdir()) == [
        "box02-0001_back.jpg", "box02-0001_front.jpg", "box02-0002_back.jpg", "box02-0002_front.jpg"]


def test_scanimage_calibration_caps_the_pair_and_leaves_stack_commands_alone(tmp_path, monkeypatch):
    card = make_card((200, 40, 40))
    run, commands = fake_scanimage([card, card])
    monkeypatch.setattr(capture.subprocess, "run", run)
    device = "epsonds:libusb:001:004"
    capture.scan_pages(tmp_path, device=device, calibration=True, scan_area_mm=None, resolution=600)
    capture.scan_pages(tmp_path, device=device)
    test, ordinary = commands
    assert "--batch-count=2" in test and "ADF Duplex" in test and "600" in test
    assert "-x" not in test and "-y" not in test and "--adf-crp=yes" not in test
    assert not any(flag.startswith("--batch-count") for flag in ordinary)
    for options in ({"duplex": False}, {"driver_crop": True}, {"extra_options": ("--adf-crp=yes",)}):
        with pytest.raises(capture.CaptureError):
            capture.scan_pages(tmp_path, device=device, calibration=True, **options)
    assert len(commands) == 2


def test_ten_card_calibration_is_explicit_and_capped_even_on_scanimage(tmp_path, monkeypatch):
    run, commands = fake_scanimage([make_card((170, 60, 40))] * 2)
    monkeypatch.setattr(capture.subprocess, "run", run)
    device = "epsonds:libusb:001:004"
    for count in (0, 2, 11, 10.0, True, "10"):
        with pytest.raises(capture.CaptureError, match="one or ten"):
            capture.scan_pages(tmp_path, device=device, calibration=True, calibration_cards=count)
    with pytest.raises(capture.CaptureError):
        capture.scan_pages(tmp_path, device=device, calibration_cards=10)
    with pytest.raises(capture.CaptureError):
        capture.scan_pages(tmp_path, calibration=True, calibration_cards=10)
    capture.scan_pages(tmp_path, device=device, calibration=True, calibration_cards=10)
    command, = commands
    assert "--batch-count=20" in command and "ADF Duplex" in command


def test_wifi_fallback_checks_a_new_address_after_the_quick_probe(monkeypatch):
    from card_grading import sane_client

    monkeypatch.setattr(capture, "_configured_epsonds_ips", lambda extra: ["192.0.2.1"])
    monkeypatch.setattr(sane_client, "discover_epson_wifi_ips", lambda: ["192.0.2.2", "192.0.2.2"])
    probes = []

    def check(hosts, timeout):
        probes.append((hosts, timeout))
        return [ip for ip in hosts if ip.endswith(".2") and timeout >= 1]

    monkeypatch.setattr(sane_client, "filter_reachable_tcp", check)
    with capture._epsonds_sane_env(filter_reachable=True, discover_wifi=True) as env:
        conf = (Path(env["SANE_CONFIG_DIR"]) / "epsonds.conf").read_text()
        assert "192.0.2.1" not in conf and conf.count("net 192.0.2.2") == 1
    assert probes == [(["192.0.2.1", "192.0.2.2"], 1.5)]


def test_fronts_only_full_area_and_driver_crop(tmp_path, monkeypatch):
    run, calls = fake_scanimage([make_card((200, 40, 40), size=(1500, 2100))] * 3, page_dpi=600)
    monkeypatch.setattr(capture.subprocess, "run", run)
    capture.main(["--library", str(tmp_path), "--batch", "box03", "--single_sided", "--resolution", "600",
                  "--full_area", "--driver_crop"])
    rows = read_catalogue(tmp_path)
    assert len(rows) == 3 and all(row["note"] == "no back image" for row in rows)
    (command,) = calls
    assert command[command.index("--source") + 1] == "ADF Front"
    assert command[command.index("--resolution") + 1] == "600"
    assert "-x" not in command and "-y" not in command
    assert {"--adf-crp=yes", "--adf-skew=yes"} <= set(command)


def test_the_card_scanner_is_preferred_over_other_scanners(tmp_path, monkeypatch):
    card = make_card((200, 40, 40), size=(750, 1050))
    run, calls = fake_scanimage([card, card], devices=["pixma:MF741C_192.168.4.32", "epsonds:libusb:000:014"])
    monkeypatch.setattr(capture.subprocess, "run", run)
    capture.main(["--library", str(tmp_path), "--batch", "box04"])
    assert calls[0][:3] == ["scanimage", "--device-name", "epsonds:libusb:000:014"]

    # without an Epson document scanner the choice is left to scanimage
    run, calls = fake_scanimage([card, card], devices=["pixma:MF741C_192.168.4.32"])
    monkeypatch.setattr(capture.subprocess, "run", run)
    capture.main(["--library", str(tmp_path), "--batch", "box04"])
    assert "--device-name" not in calls[0]


def test_pages_that_state_no_resolution_get_the_scan_resolution(tmp_path, monkeypatch):
    card = make_card((200, 40, 40), size=(750, 1050))
    run, _ = fake_scanimage([card, card], page_dpi=None)
    monkeypatch.setattr(capture.subprocess, "run", run)
    capture.main(["--library", str(tmp_path), "--batch", "box05"])
    assert [(row["status"], row["dpi"]) for row in read_catalogue(tmp_path)] == [("ok", "300")]


def test_problems_are_reported_plainly(tmp_path, monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError("scanimage")

    monkeypatch.setattr(capture.subprocess, "run", missing)
    with pytest.raises(SystemExit, match="--from_folder"):
        capture.main(["--library", str(tmp_path), "--batch", "box01"])

    run, _ = fake_scanimage([], stderr="scanimage: no SANE devices found")
    monkeypatch.setattr(capture.subprocess, "run", run)
    with pytest.raises(SystemExit, match="no SANE devices found"):
        capture.main(["--library", str(tmp_path), "--batch", "box01"])

    with pytest.raises(SystemExit, match="600 dpi"):
        capture.main(["--library", str(tmp_path), "--batch", "box01", "--resolution", "1200"])
    with pytest.raises(SystemExit, match="batch name"):
        capture.main(["--library", str(tmp_path), "--batch", "../elsewhere", "--from_folder", str(tmp_path)])
    assert not (tmp_path / capture.CATALOGUE_FILE).exists()


def test_batch_name_is_checked_before_the_scanner_runs(tmp_path, monkeypatch):
    run, calls = fake_scanimage([make_card((200, 40, 40))])
    monkeypatch.setattr(capture.subprocess, "run", run)
    with pytest.raises(SystemExit, match="batch name"):
        capture.main(["--library", str(tmp_path), "--batch", "my box"])
    assert calls == []


@pytest.mark.parametrize("shape", [(1, 3), (21, 37), (160, 117)])
def test_front_colour_count_agrees_with_the_original_filter_at_the_edges(shape):
    pixels = np.random.default_rng(5).integers(0, 256, (*shape, 3), dtype=np.uint8)
    small = Image.fromarray(pixels)
    steps = capture.SIDE_COLOUR_STEPS
    reference = small.filter(ImageFilter.MedianFilter(capture.SIDE_TYPE_SIZE))
    levels = np.asarray(reference, dtype=int) * steps // 256
    counts = np.bincount((levels * (steps ** 2, steps, 1)).sum(axis=2).ravel())
    assert capture._colour_count(small) == (counts >= capture.SIDE_COLOUR_SHARE * counts.sum()).sum()


def photo_card(seed):
    """A card whose inside is a picture of many colours, as a front is."""
    card = make_card((0, 0, 0))
    hues = Image.linear_gradient("L").rotate(seed * 37).resize((670, 970))
    full = Image.new("L", hues.size, 255)
    card.paste(Image.merge("HSV", (hues, full, full)).convert("RGB"), (40, 40))
    return card


def print_card():
    """A card whose inside is lines of small print in one ink, as a back is."""
    card = make_card((215, 190, 60))
    for top in range(60, 990, 12):
        card.paste((30, 30, 30), (70, top, 680, top + 5))
    return card


def test_cards_that_were_loaded_face_down_get_their_sides_the_right_way(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    one_ink = make_card((215, 190, 60))
    for number in range(3):                                                     # back first, then front
        save(print_card(), folder / f"page_{2 * number + 1:03d}.png")
        save(photo_card(number), folder / f"page_{2 * number + 2:03d}.png")
    # a card with as little to see on one side as on the other is taken to lie as the others of the load do
    save(one_ink, folder / "page_007.png")
    save(make_card((60, 60, 60)), folder / "page_008.png")

    rows = capture.import_folder(folder, library, "down01")

    assert [row["status"] for row in rows] == ["ok"] * 4
    assert {row["sides"] for row in read_catalogue(library)} == {"checked"}
    for row in rows[:3]:
        with Image.open(library / row["front_file"]) as front, Image.open(library / row["back_file"]) as back:
            assert capture.picture_score(front) > capture.picture_score(back) + capture.SIDE_CLEAR_MARGIN
    with Image.open(library / rows[3]["front_file"]) as front:
        assert front.getpixel((375, 525))[0] < 100                              # the grey side: scanned second


def test_every_card_of_a_load_is_told_by_itself(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    # the first, third and fourth card lie face up, the second and fifth face down
    for number, face_down in enumerate([False, True, False, False, True]):
        sides = [photo_card(number), print_card()]
        for page, side in enumerate(reversed(sides) if face_down else sides, start=1):
            save(side, folder / f"page_{2 * number + page:03d}.png")

    rows = capture.import_folder(folder, library, "mixed01")

    for row in rows:
        with Image.open(library / row["front_file"]) as front, Image.open(library / row["back_file"]) as back:
            assert capture.picture_score(front) > capture.picture_score(back) + capture.SIDE_CLEAR_MARGIN


def test_cards_from_before_the_sides_were_told_apart_are_put_right(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    for number in range(2):
        save(photo_card(number), folder / f"page_{2 * number + 1:03d}.png")
        save(print_card(), folder / f"page_{2 * number + 2:03d}.png")
    capture.import_folder(folder, library, "old01")
    rows = read_catalogue(library)
    # as the first card was saved before: its back as its front, and no word about its sides
    for row in rows:
        row["sides"] = ""
    front, back = (library / rows[0][side] for side in ("front_file", "back_file"))
    front.rename(front.with_suffix(".tmp"))
    back.rename(front)
    front.with_suffix(".tmp").rename(back)
    as_scanned = front.read_bytes()

    assert [row["card_id"] for row in capture.fix_sides(library, rows)] == ["old01-0001"]

    assert [row["sides"] for row in rows] == ["checked", "checked"]
    with Image.open(front) as now_front, Image.open(back) as now_back:
        assert capture.picture_score(now_front) > capture.picture_score(now_back) + capture.SIDE_CLEAR_MARGIN
    assert back.read_bytes() == as_scanned                                      # only its name changed
    assert (library / "originals/old01/old01-0001_front.jpg").is_file()         # the front was turned: kept as it was
    assert capture.fix_sides(library, rows) == []                               # looked at once


def add_cards(tmp_path, library, batch, cards=1, name="pages"):
    """Import ``cards`` cards (a front and a back each) into a library. Returns their rows."""
    folder = tmp_path / f"{name}{len(list(tmp_path.iterdir()))}"
    for number in range(cards):
        save(photo_card(number), folder / f"page_{2 * number + 1:03d}.png")
        save(print_card(), folder / f"page_{2 * number + 2:03d}.png")
    return capture.import_folder(folder, library, batch)


def test_a_batch_typed_with_other_capitals_is_the_same_batch(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "box01")
    first = (library / "images/box01/box01-0001_front.jpg").read_bytes()

    rows = add_cards(tmp_path, library, "Box01")

    # on a Mac's disk "Box01" is the folder "box01": numbered from 1 again, it would overwrite the first card
    assert [(row["card_id"], row["batch"]) for row in rows] == [("box01-0002", "box01")]
    assert (library / "images/box01/box01-0001_front.jpg").read_bytes() == first
    assert [path.name for path in (library / "images").iterdir()] == ["box01"]


def test_a_card_never_takes_the_name_of_images_that_are_still_there(tmp_path):
    library = tmp_path / "library"
    rows = add_cards(tmp_path, library, "box01", cards=2)
    capture.keep_original(library, rows[1]["front_file"])
    # the catalogue lost its last card (it was edited by hand); the card's images are still in the library
    columns, catalogue = capture.read_catalogue(library / capture.CATALOGUE_FILE)
    capture.write_catalogue(library / capture.CATALOGUE_FILE, columns, catalogue[:1])
    lost = (library / rows[1]["front_file"]).read_bytes()

    (row,) = add_cards(tmp_path, library, "box01")

    assert row["card_id"] == "box01-0003"
    assert (library / rows[1]["front_file"]).read_bytes() == lost


def test_a_catalogue_that_was_edited_by_hand_can_still_be_added_to(tmp_path):
    library = tmp_path / "library"
    add_cards(tmp_path, library, "box01")
    # saved by a spreadsheet: without the note column, with a cell beyond the last column and no position
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    columns.remove("note")
    lines = [",".join(columns), ",".join("" if column == "position" else rows[0][column] for column in columns) + ",x"]
    path.write_text("\n".join(lines) + "\n")

    (row,) = add_cards(tmp_path, library, "box01")

    assert row["card_id"] == "box01-0002"
    assert [row["note"] for row in read_catalogue(library)] == ["", ""]
    assert None not in read_catalogue(library)[0]


def test_a_page_that_cannot_be_read_costs_its_card_a_side_and_not_the_load(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    for number in range(2):
        save(photo_card(number), folder / f"page_{2 * number + 1:03d}.png")
        save(print_card(), folder / f"page_{2 * number + 2:03d}.png")
    last = folder / "page_004.png"
    last.write_bytes(last.read_bytes()[:300])                                   # the feeder jammed on it

    rows = capture.import_folder(folder, library, "jam01")

    assert [row["status"] for row in rows] == ["ok", "needs_review"]
    assert rows[1]["front_file"] and not rows[1]["back_file"]
    assert "back: the scan could not be read" in rows[1]["note"]
    assert (library / capture.FAILED_SCANS_DIR / "jam01-0002_back.png").is_file()
    # an image of the library that cannot be read later does not stop the next load either
    front = library / rows[0]["front_file"]
    front.write_bytes(front.read_bytes()[:300])
    columns, catalogue = capture.read_catalogue(library / capture.CATALOGUE_FILE)
    catalogue[0]["fingerprint"] = catalogue[0]["sides"] = ""
    capture.write_catalogue(library / capture.CATALOGUE_FILE, columns, catalogue)
    assert len(add_cards(tmp_path, library, "jam01", name="more")) == 1
    assert capture.fix_sides(library, catalogue) == []


def test_pages_are_kept_when_they_cannot_be_added_to_the_library(tmp_path, monkeypatch):
    run, _ = fake_scanimage([photo_card(1), print_card()])
    monkeypatch.setattr(capture.subprocess, "run", run)

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(capture, "write_catalogue", full_disk)
    with pytest.raises(capture.CaptureError, match="No space left on device.*were kept in"):
        capture.scan_into_library(tmp_path, "box01")
    (kept,) = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert sorted(page.name for page in kept.iterdir()) == ["page_0001.tif", "page_0002.tif"]


def test_a_page_that_is_missing_in_the_middle_of_a_load_is_noticed(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    pages = [side for number in range(4) for side in (photo_card(number), print_card())]
    del pages[3]                                                                # the back of the second card
    for number, page in enumerate(pages, start=1):
        save(page, folder / f"page_{number:03d}.png")

    rows = capture.import_folder(folder, library, "gap01")

    # from the second card on every front is paired with the back of another card
    assert [row["status"] for row in rows] == ["ok", "needs_review", "needs_review", "needs_review"]
    assert all("a page of this feeder load is missing" in row["note"] for row in rows[1:])
    # a load that ends on a card without a back is only that
    rows = capture.import_folder(folder, library, "gap02", single_sided=True)
    assert {row["status"] for row in rows} == {"needs_review"} and "missing" not in rows[0]["note"]
    for path in sorted(folder.iterdir())[3:]:
        path.unlink()
    rows = capture.import_folder(folder, library, "gap03")
    assert [row["note"] for row in rows] == ["", "no back image"]


def test_remote_folder_checks_odd_sequences_before_and_after_queuing(tmp_path, monkeypatch):
    from card_grading import app, capture_quality

    library = tmp_path / "library"
    api = app.CardApp(library)
    monkeypatch.setattr(api, "start", lambda name, work, **kw: work(app.Job(name, **kw)))
    monkeypatch.setattr(api, "_go_on", lambda: None)
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("unexpected scanner call"))
    pages = [base64.b64encode(capture_quality.jpeg(side, dpi=(300, 300))).decode()
             for number in range(4) for side in (photo_card(number), print_card())]
    del pages[3]
    cards = [{"front": p[0], "back": p[1] if len(p) > 1 else None}
             for p in (pages[i:i + 2] for i in range(0, len(pages), 2))]
    payload = {"cards": cards, "scan_pairing": "alternating", "batch": "duplex", "check_before_add": True}
    checked = capture_quality.check(api, payload)
    assert [any(w["code"] == "pair" for w in i["issues"]) for i in checked["items"]] == [False, True, True, True]
    api.upload_cards(payload, scan_folder=True)
    rows = app.read_catalogue(library)[1]
    assert [capture_quality.pair_flagged(r) for r in rows] == [False, True, True, True]
    assert all(r["scan_pairing"] == "alternating" for r in rows)
    api.upload_cards(payload | {"scan_pairing": "named", "check_before_add": False}, scan_folder=True)
    rows = app.read_catalogue(library)[1]
    assert not any(capture_quality.pair_flagged(r) for r in rows[4:])
    api.upload_cards(payload | {"scan_pairing": "split_odd", "cards": cards[:2]}, scan_folder=True)
    rows = app.read_catalogue(library)[1]
    assert all(capture_quality.pair_flagged(r) for r in rows[8:])


def test_a_card_with_narrow_borders_keeps_them(monkeypatch):
    def cropped(border):
        scan = as_fed(make_card((200, 40, 40), border=border))
        scan.info["dpi"] = (300, 300)
        card, note = capture.isolate_card(scan)
        assert note == ""
        return card.size

    # against the backing the picture alone passes for a card: what was cropped to it had lost its borders
    for border in (22, 24, 26, 40):
        width, height = cropped(border)
        assert abs(width - 750) <= 12 and abs(height - 1050) <= 12
    # Reproduce the generic crop, without a second candidate from the feeder mask.
    mask = capture.feeder_card_mask
    monkeypatch.setattr(capture, "feeder_card_mask", lambda scan, found: mask(scan, found) * 0)
    assert min(cropped(border)[0] for border in (22, 24, 26)) < 730


def test_a_swap_that_was_interrupted_is_finished_and_not_begun_again(tmp_path):
    library = tmp_path / "library"
    (row,) = add_cards(tmp_path, library, "box01")
    front, back = library / row["front_file"], library / row["back_file"]
    spare = front.with_name(front.name + ".swap")
    was_front, was_back = front.read_bytes(), back.read_bytes()

    os.replace(front, spare)                                                    # it ended after its first step
    capture.swap_sides(library, row)
    assert (front.read_bytes(), back.read_bytes(), spare.exists()) == (was_back, was_front, False)

    os.replace(front, spare)                                                    # ... after its second step
    os.replace(back, front)
    capture.swap_sides(library, row)
    assert (front.read_bytes(), back.read_bytes(), spare.exists()) == (was_front, was_back, False)


def test_a_copy_that_was_cut_short_is_not_kept_as_the_original(tmp_path, monkeypatch):
    library = tmp_path / "library"
    (row,) = add_cards(tmp_path, library, "box01")

    def cut_short(source, target):
        Path(target).write_bytes(b"half")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(capture.shutil, "copy2", cut_short)
        with pytest.raises(OSError):
            capture.keep_original(library, row["front_file"])
    assert not [path for path in (library / capture.ORIGINALS_DIR).rglob("*") if path.is_file()]
    capture.keep_original(library, row["front_file"])
    kept = library / capture.ORIGINALS_DIR / "box01" / "box01-0001_front.jpg"
    assert kept.read_bytes() == (library / row["front_file"]).read_bytes()


def test_the_catalogue_is_held_by_one_at_a_time(tmp_path):
    entered = []

    def other():
        with capture.catalogue_lock(tmp_path):
            entered.append("other")

    thread = threading.Thread(target=other)
    with capture.catalogue_lock(tmp_path):
        with capture.catalogue_lock(tmp_path):                                  # the one inside may enter again
            thread.start()
            thread.join(0.3)
            assert thread.is_alive() and entered == []
    thread.join(5)
    assert entered == ["other"]


def fed_short_edge_first(card, angle=1.5, lost=85):
    """The card as the feeder shows it when it goes in short edge first: the page begins after
    the card's leading edge, so that end of the card is not in the picture (7 mm of it, as seen)."""
    upright = card.rotate(angle, expand=True, fillcolor=BACKING, resample=Image.BICUBIC)
    scan = Image.new("RGB", (1296, 1181), "white")
    scan.paste(BACKING, (0, 0, 1296, upright.height - lost + 6))
    scan.paste(upright, ((1296 - upright.width) // 2, -lost))
    return scan


def test_a_card_that_went_in_short_edge_first_is_said_to_be_cut_off():
    scan = fed_short_edge_first(make_card((200, 40, 40)))
    scan.info["dpi"] = (300, 300)
    assert capture.isolate_card(scan)[1] == capture.NOTE_CUT_OFF

    # a card that begins a few rows into the page is whole, however it went in
    whole = fed_short_edge_first(make_card((200, 40, 40)), angle=0, lost=-8)
    whole.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(whole)
    assert note == "" and abs(card.height - 1050) <= 12


def mini(card):
    """The same card at the size of the 1975 Topps Mini: 2.25 x 3.125 inches."""
    return card.resize((675, 938))


def test_a_card_of_the_mini_size_is_a_card(tmp_path):
    scan = as_fed(mini(make_card((200, 40, 40))))
    scan.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(scan)
    assert note == "" and abs(card.width - 675) <= 12 and abs(card.height - 938) <= 12
    assert capture.size_of(card, 300) == "mini" and capture.size_of(make_card((0, 0, 0)), 300) == "standard"
    assert capture.size_of(make_card((0, 0, 0)), None) == ""                        # no resolution, no size

    # ... its size is in its row, and so is that of a mini that went in short edge first, of which a part is seen
    folder, library = tmp_path / "pages", tmp_path / "library"
    pages = [as_fed(mini(photo_card(1))), as_fed(mini(print_card())), as_fed(photo_card(2)), as_fed(print_card()),
             as_fed(mini(photo_card(3))), as_fed(mini(print_card())),
             fed_short_edge_first(mini(photo_card(4)), lost=20), fed_short_edge_first(mini(print_card()), lost=20)]
    for number, page in enumerate(pages, start=1):
        save(page, folder / f"page_{number:03d}.png")
    rows = capture.import_folder(folder, library, "box01")
    assert [row["card_size"] for row in rows] == ["mini", "standard", "mini", "mini"]
    assert [row["status"] for row in rows] == ["ok", "ok", "ok", "ok"]
    assert capture.is_cut_off(rows[3]) and not capture.is_cut_off(rows[0])
    with Image.open(library / rows[3]["front_file"]) as seen:                       # cropped to what there is of it
        # Exclude actual trailing backing when checking the height of the remaining stock.
        end = seen.height
        while end:
            pixel = seen.getpixel((seen.width // 2, end - 1))
            if max(abs(v - b) for v, b in zip(pixel, BACKING, strict=True)) >= 20:
                break
            end -= 1
        assert 2 <= seen.height - end <= 7
        assert abs(seen.width - 675) <= 12 and 938 - 20 - 12 <= end <= 938


def test_cards_whose_leading_edge_the_scan_does_not_show_are_added_all_the_same(tmp_path, monkeypatch):
    # a whole load of them: they are cropped to what there is, their sides are told apart, and they are no
    # cards to look at (they are read and priced like any other)
    run, _ = fake_scanimage([fed_short_edge_first(photo_card(1)), fed_short_edge_first(print_card()),
                             fed_short_edge_first(print_card()), fed_short_edge_first(photo_card(2))])
    monkeypatch.setattr(capture.subprocess, "run", run)
    library = tmp_path / "library"
    rows = capture.scan_into_library(library, "box01")
    assert [(row["status"], row["note"]) for row in rows] == [("ok", capture.NOTE_CUT_OFF)] * 2
    assert all(capture.is_cut_off(row) for row in rows) and not (library / capture.FAILED_SCANS_DIR).exists()
    for row in rows:
        with Image.open(library / row["front_file"]) as front, Image.open(library / row["back_file"]) as back:
            assert capture.picture_score(front) > capture.picture_score(back) + capture.SIDE_CLEAR_MARGIN
            assert abs(front.width - 750) <= 12 and 1050 - 85 - 12 <= front.height <= 1050

    # among whole cards such a card is added like them, with its note
    folder = tmp_path / "pages"
    pages = [fed_short_edge_first(photo_card(3)), fed_short_edge_first(print_card()),
             as_fed(photo_card(5)), as_fed(print_card()), as_fed(photo_card(6)), as_fed(print_card())]
    for number, page in enumerate(pages, start=1):
        save(page, folder / f"page_{number:03d}.png")
    rows = capture.import_folder(folder, library, "box01")
    assert [row["status"] for row in rows] == ["ok", "ok", "ok"]
    assert [capture.is_cut_off(row) for row in rows] == [True, False, False]


def test_a_back_of_two_inks_on_brown_card_is_told_from_the_front():
    # as 1975 Topps: the back has as many hues as the front, whose border is of two strong colours
    front = make_card((0, 0, 0), border=0)
    front.paste((230, 90, 30), (0, 0, 750, 525))
    front.paste((40, 170, 230), (0, 525, 750, 1050))
    hues = Image.linear_gradient("L").resize((560, 760))
    shades = Image.linear_gradient("L").rotate(90).resize((560, 760))
    front.paste(Image.merge("HSV", (hues, shades, Image.new("L", hues.size, 230))).convert("RGB"), (95, 150))
    back = make_card((150, 125, 100), border=0)
    back.paste((190, 60, 60), (60, 60, 690, 300))
    back.paste((30, 110, 50), (60, 330, 690, 360))
    for top in range(380, 980, 14):
        back.paste((30, 110, 50), (70, top, 680, top + 6))
    assert capture.picture_score(front) > capture.picture_score(back) + capture.SIDE_CLEAR_MARGIN


def test_the_size_of_a_cropped_card_is_the_size_that_it_is_nearest_to():
    # a crop holds a little of what lies around the card: 60.0 x 82.3 mm is a mini (57.2 x 79.4), not no card at all
    for size, name in (((1417, 1944), "mini"), ((1350, 1875), "mini"), ((1500, 2100), "standard"),
                       ((1560, 2160), "standard"), ((1200, 1700), ""), ((1800, 2500), "")):
        assert capture.size_of(Image.new("RGB", size), 600) == name, size
    assert capture.size_of(Image.new("RGB", (1500, 2100)), None) == ""


def test_black_bordered_feeder_card_keeps_surround_margin_for_condition():
    from card_grading import condition

    black = Image.new("RGB", (750, 1050), (4, 4, 6))
    black.paste((250, 250, 248), (30, 215, 720, 1015))
    black.paste((60, 110, 70), (38, 223, 712, 1007))
    scan = as_fed(black, angle=0)
    scan.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(scan)
    assert note == ""
    assert card.width > 750 and card.height > 1050
    found = condition.assess(card, None, dpi=300)
    assert found.grade is not None and found.grade >= 8


def test_sleeved_black_bordered_card_isolates_inside_sleeve():
    # Card inside a larger pale translucent sleeve with bright glare on a feeder backing
    sleeve = Image.new("RGB", (820, 1120), (218, 224, 232))
    sleeve.paste((245, 248, 252), (0, 0, 820, 30))   # bright plastic top glare
    black = Image.new("RGB", (750, 1050), (4, 4, 6))
    black.paste((250, 250, 248), (30, 215, 720, 1015))
    black.paste((60, 110, 70), (38, 223, 712, 1007))
    sleeve.paste(black, (35, 35))
    scan = as_fed(sleeve, angle=0)
    scan.info["dpi"] = (300, 300)
    card, note = capture.isolate_card(scan)
    assert note == ""
    assert abs(card.width - 750) <= 16 and abs(card.height - 1050) <= 16


def test_dropped_first_page_flags_whole_load_as_mispaired(tmp_path):
    folder, library = tmp_path / "pages", tmp_path / "library"
    pages = [side for number in range(4) for side in (photo_card(number), print_card())]
    del pages[0]   # card 1's front dropped: every remaining pair is (back_i, front_{i+1}) and last is orphan back
    for number, page in enumerate(pages, start=1):
        save(page, folder / f"page_{number:03d}.png")
    rows = capture.import_folder(folder, library, "drop1")
    assert all(row["status"] == capture.STATUS_REVIEW for row in rows)
    assert all("a page of this feeder load is missing" in row["note"] for row in rows)


def test_list_scanners_handles_spaces_and_scan_pages_detects_jams_and_cancel(tmp_path, monkeypatch):
    def fake_list(command, **kwargs):
        class Res:
            returncode = 0
            stdout = "airscan:e0:HP OfficeJet Pro 9010\nepsonds:libusb:001:004\n"
            stderr = ""
        return Res()

    monkeypatch.setattr(capture.subprocess, "run", fake_list)
    scanners = capture.list_scanners()
    assert scanners[0]["device"] == "epsonds:libusb:001:004" and scanners[0]["preferred"] is True
    assert scanners[1]["device"] == "airscan:e0:HP OfficeJet Pro 9010" and scanners[1]["preferred"] is False

    # Paper jam after 1 page is reported as CaptureError instead of silently succeeding
    jam_run, _ = fake_scanimage([make_card((200, 40, 40))], stderr="scanimage: sane_read: Document feeder jammed")
    monkeypatch.setattr(capture.subprocess, "run", jam_run)
    with pytest.raises(capture.CaptureError, match="jammed"):
        capture.scan_pages(tmp_path, device="epsonds:libusb:001:004")

    # Cooperative cancellation via Popen + stop_event terminates the process cleanly
    terminated = []

    class FakeProc:
        returncode = -15

        def poll(self):
            return None if not terminated else -15

        def terminate(self):
            terminated.append(True)

        def wait(self, timeout=None):
            return -15

        def communicate(self):
            return "", ""

    monkeypatch.setattr(capture.subprocess, "Popen", lambda *a, **kw: FakeProc())
    stop = threading.Event()
    stop.set()
    seen_procs = []
    with pytest.raises(capture.CaptureError, match="stopped"):
        capture.scan_pages(tmp_path, device="epsonds:libusb:001:004", on_process=seen_procs.append, stop_event=stop)
    assert terminated == [True] and seen_procs[-1] is None


def test_failed_scan_metadata_restored_on_reimport_and_blank_speck_rejected(tmp_path, monkeypatch):
    # Blank page with a tiny dark speck touching row 0 must not pass as status="ok"
    speck = Image.new("RGB", (1296, 1181), "white")
    speck.paste(BACKING, (0, 0, 1296, 400))
    speck.paste((10, 10, 10), (500, 0, 520, 20))
    speck.info["dpi"] = (300, 300)
    _, note = capture.isolate_card(speck)
    assert "no card" in note

    # Failed scan saves metadata sidecar outside failed_scans/ and import_folder restores dpi + orientation
    run, _ = fake_scanimage([photo_card(1), print_card()], page_dpi=None)
    monkeypatch.setattr(capture.subprocess, "run", run)
    orig_write = capture.write_catalogue
    monkeypatch.setattr(capture, "write_catalogue", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    saved = []
    with pytest.raises(capture.CaptureError, match="kept in"):
        capture.scan_into_library(tmp_path, "retry01", resolution=600, on_saved=saved.append)
    monkeypatch.setattr(capture, "write_catalogue", orig_write)
    (kept,) = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert saved == [kept.name] and capture.failed_batch(kept.name) == "retry01"
    rows = capture.import_folder(kept, tmp_path, "retry01")
    assert len(rows) == 1 and str(rows[0]["dpi"]) == "600"


def test_scanner_parsing_and_wifi_sane_client_helpers(tmp_path, monkeypatch):
    from card_grading import sane_client

    parsed = capture._parse_scanner_lines(
        "pixma:MF741C\tCanon MF741C\n"
        "epsonds:net:192.168.4.20\tEpson FF-680W\n"
        "epsonds:libusb:000:010\tEpson FF-680W\n"
    )
    assert [item["label"] for item in parsed] == [
        "Epson FF-680W (Wi-Fi)",
        "Epson FF-680W (USB)",
        "Canon MF741C",
    ]
    assert [item["preferred"] for item in parsed] == [True, True, False]

    fake_conf = tmp_path / "epsonds.conf"
    fake_conf.write_text("# comment\nnet 192.168.4.20 # scanner\nnet autodiscovery\n", encoding="utf-8")
    monkeypatch.setattr(capture, "EPSONDS_CONF_CANDIDATES", (fake_conf,))
    monkeypatch.setenv("CARD_GRADING_SCANNER_IP", "10.0.0.5, 192.168.4.20")
    assert capture._configured_epsonds_ips(["10.0.0.9"]) == ["10.0.0.9", "10.0.0.5", "192.168.4.20"]

    assert sane_client._parse_extra_option("--depth=8") == ("depth", "8")
    assert sane_client._parse_extra_option("--adf-crp") == ("adf-crp", True)

    # Dynamic height (lines == -1) with padded RGB rows decodes cleanly to a PIL Image
    params = sane_client._SaneParameters(
        format=sane_client.SANE_FRAME_RGB, last_frame=1, bytes_per_line=8, pixels_per_line=2, lines=-1, depth=8
    )
    row = bytes([255, 0, 0, 0, 255, 0, 0, 0])  # 2 RGB pixels + 2 pad bytes
    img = sane_client._frame_to_image(params, row * 3)
    assert img is not None and img.size == (2, 3)
    assert img.getpixel((0, 0)) == (255, 0, 0) and img.getpixel((1, 2)) == (0, 255, 0)


@pytest.mark.parametrize("angle", [-5, 5])
def test_a_tilted_tip_can_be_cut_even_with_a_gap_at_the_other_end(angle):
    import numpy as np

    card = make_card((175, 58, 68)).rotate(-90, expand=True)
    for lost, expected in [(3, capture.NOTE_CUT_OFF), (-3, "")]:
        page = fed_short_edge_first(card, angle=angle, lost=lost)
        page.info["dpi"] = (300, 300)
        crop, note = capture.isolate_card(page)
        assert note == expected
        if lost < 0:
            # A real sliver of backing must not turn into a black wedge during straightening.
            assert np.asarray(crop).max(axis=2).min() > 25


def test_a_few_dirty_pixels_at_the_start_do_not_flag_a_whole_card():
    page = as_fed(make_card((175, 58, 68)), angle=0)
    page.info["dpi"] = (300, 300)
    page.paste((0, 0, 0), (301, 0, 303, 9))
    assert capture.isolate_card(page)[1] == ""


@pytest.mark.parametrize("scale", [1, 2])
def test_a_worn_tip_connected_to_the_card_reaches_row_zero(scale):
    import numpy as np

    scan = np.full((80 * scale, 140 * scale, 3), BACKING, dtype=np.uint8)
    mask = np.zeros(scan.shape[:2], dtype=np.uint8)
    scan[12 * scale:, 15 * scale:125 * scale] = 15
    mask[12 * scale:, 15 * scale:125 * scale] = 255
    # A strip of worn stock has strong contrast for the first rows,
    # then the same colour as the backing at several points.
    tip = slice(15 * scale, 23 * scale)
    scan[:12 * scale, tip] = (184, 166, 132)
    scan[7 * scale:9 * scale, tip] = BACKING
    mask[:12 * scale, tip] = 255
    assert capture._cut_off(scan, mask, 300 * scale)
    mask[7 * scale:9 * scale, tip] = 0  # A detached mark
    assert not capture._cut_off(scan, mask, 300 * scale)
    mask[:12 * scale, tip] = 255
    scan[:scale, tip] = BACKING  # A real gap
    assert not capture._cut_off(scan, mask, 300 * scale)


def test_jpeg_noise_where_the_feeder_pads_the_tail_is_not_real_backing():
    import numpy as np

    page = as_fed(make_card((160, 35, 50)), angle=0)
    page.paste((248, 248, 249), (200, 780, 1060, 784))
    _, padding = capture._backing(np.asarray(page))
    assert not padding[:780].any() and padding[780:].all()


@pytest.mark.parametrize("long_first,start,turned", [(False, "top", "bottom"), (True, "right", "left")])
def test_leading_edge_follows_the_jpeg_through_orientation_and_side_changes(tmp_path, long_first, start, turned):
    from card_grading import centering, scans

    def fed(card):
        if long_first:
            card = card.transpose(Image.Transpose.ROTATE_270)
        return fed_short_edge_first(card, angle=1, lost=12)

    folder, library = tmp_path / "pages", tmp_path / "library"
    save(fed(photo_card(1)), folder / "page_01.tif")
    save(fed(print_card()), folder / "page_02.tif")
    row, = capture.import_cards(capture.pair_scans(sorted(folder.glob("*.tif"))), library, "box",
                                turned_sides=("front",))
    assert capture.is_cut_off(row)
    for side, edge in [("front", turned), ("back", start)]:
        with Image.open(library / row[side + "_file"]) as image:
            assert scans.feed_edge(image) == edge
            assert centering.scan_start_candidates(image) == (edge,)
    capture.swap_sides(library, row)
    path = library / row["front_file"]
    clockwise = "bottom" if long_first else "right"
    capture.rotate_saved(path, 90)
    with Image.open(path) as image:
        assert centering.scan_start_candidates(image) == (clockwise,)
    capture.rotate_saved(path, -90)
    with Image.open(path) as image:
        assert scans.feed_edge(image) == start
        assert scans.stated_dpi(image) == 300
