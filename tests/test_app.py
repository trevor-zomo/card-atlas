import base64
import copy
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest
from PIL import Image, ImageOps

from synthetic_surround import scanner_surround

pytest.importorskip("cv2")

from card_grading import app, backup, capture, card_driver, grader, identify, prices  # noqa: E402
from independent_faces import linked_key

BORDER = (245, 245, 238)


def make_card(color, size=(750, 1050), left=30, right=50):
    card = Image.new("RGB", size, BORDER)
    card.paste(color, (left, 40, size[0] - right, size[1] - 40))
    return card


@pytest.fixture
def library(tmp_path, request):
    """A library with three scanned cards, and the folder their scans were imported from."""
    scans = tmp_path / "scans"
    scans.mkdir()
    fixture = getattr(request, "param", "")
    dpi = 600 if fixture == "fine" else 300
    saving = dict(dpi=(dpi, dpi))
    if fixture == "fine":
        saving.update(quality=99, subsampling=0)

    def page(color):
        if fixture == "fine":
            return scanner_surround(make_card(color, size=(1500, 2100), left=80, right=80), 28, str(color))
        if fixture in ("measured", "backed", "legacy_duplex"):
            return scanner_surround(make_card(color), 30, str(color))
        return make_card(color)

    for number, color in enumerate([(180, 40, 40), (40, 90, 170), (60, 140, 70)], start=1):
        page(color).save(scans / f"card{number}.jpg", **saving)
        # Give each pair its own back. Reusing a single digital file now puts all three on hold.
        page((90 + (number - 1) * 3,) * 3).save(scans / f"card{number}_b.jpg", **saving)
    library = tmp_path / "library"
    if fixture in ("legacy", "legacy_duplex"):
        # These tests replace working JPEGs directly to simulate an older, editable library.
        capture.import_cards(capture.pair_scans(list(scans.iterdir())), library, "box01")
        columns, rows = app.read_catalogue(library)
        for row in rows:
            for side in ("front", "back"):
                assert row.pop(side + "_crop_sha256")
        app.write_catalogue(library, columns, rows)
    else:
        capture.import_folder(scans, library, "box01")
    # the tests say themselves when cards are to be read after a scan, and nothing is to pop up on the Mac
    app.save_settings(library, {"auto": False, "notify": False})
    if fixture == "measured":
        measure_for_grading(library)
    return library


def measure_for_grading(library):
    from card_grading import app_cards

    columns, rows = app.read_catalogue(library)
    app_cards.measure_centering(library, rows, rows)
    assert all(grader.batch_eligible(row) for row in rows)
    app.write_catalogue(library, columns, rows)


def shared_fixture_readings(library, original, repeat):
    """Model an approved combined measurement for pricing and CSV fixtures."""
    from card_grading import app_cards, scan_backing

    repeat.update({key: original.get(key, "") for key in app_cards.MEASURE_COLUMNS})
    keys = sorted(linked_key(library, r) for r in (original, repeat))
    assert all(keys) and keys[0] != keys[1]
    original[scan_backing.MEASURE_MEDIA] = repeat[scan_backing.MEASURE_MEDIA] = "|".join(keys)


# where the app of the tests has its card reader: nothing answers there (and see conftest.py)
NO_READER = "http://127.0.0.1:9"


@pytest.fixture
def server(library, serve_library):
    with serve_library(library, url=NO_READER) as (_, address):
        yield address


def confirmed_load(server, settings):
    """Fresh simulated consent for one operation on the scanner stub."""
    revision = call(server + "/api/jobs")[1]["feeder_revision"]
    return settings | {"loose_confirmed": True, "request_id": uuid.uuid4().hex, "feeder_revision": revision}


def call(url, body=None, headers=None, method=None):
    """The status and the JSON answer of a request (a POST when it has a body)."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, headers or {}, method=method)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def wait_for_job(server, lane=None):
    """The job that ended last, once nothing is running in either lane; with a ``lane``, the job of that lane."""
    for _ in range(400):
        jobs = call(server + "/api/jobs")[1]
        if not any(jobs[name] and jobs[name]["state"] == "running" for name in app.LANES):
            return jobs[lane] if lane else call(server + "/api/job")[1]
        threading.Event().wait(0.05)
    raise AssertionError("the job did not finish")


def test_clean_field():
    assert app.clean_field("value", "$1,234.5") == "1234.50"
    assert app.clean_field("price_psa8", "175,00") == "175.00"   # all that many a phone's keypad offers
    assert app.clean_field("own_grade", "08") == "8"
    assert app.clean_field("player", "  nolan   ryan ") == "NOLAN RYAN"
    for typed, number in (("#371", "371"), ("No. 371", "371"), ("no 371", "371"), ("98t", "98T"), ("NNO", "NNO"),
                          ("No-1", "NO-1"), ("#", "#")):
        assert app.clean_field("card_number", typed) == number
    assert app.clean_field("rarity", "") == ""
    for field, value in [("value", "a lot"), ("value", "-1"), ("own_grade", "11"), ("own_grade", "7.5"),
                         ("year", "81"), ("status", "fine"), ("status", ""), ("note", "x" * 500)]:
        with pytest.raises(app.ApiError):
            app.clean_field(field, value)


def test_state_and_page(server, library):
    status, state = call(server + "/api/state")
    assert status == 200
    assert [card["card_id"] for card in state["cards"]] == ["box01-0001", "box01-0002", "box01-0003"]
    with urllib.request.urlopen(server + "/") as response:
        page = response.read()
        assert b"<title>CardAtlas</title>" in page
        assert b"<h1>CardAtlas</h1>" in page


def test_update_card_gives_it_a_code_and_an_alert(server, library):
    url = server + "/api/card/box01-0002"
    status, card = call(url, {"player": "nolan ryan", "year": "1981", "brand": "Fleer", "card_number": "57"})
    assert status == 200
    assert card["card_code"] == "1981-FLEER-57-RYAN"
    assert card["alert"]   # Nolan Ryan is on the starter watchlist

    status, card = call(url, {"own_grade": "8", "value": "12.5", "rarity": "Rare", "category": "Keep"})
    assert (card["own_grade"], card["value"], card["rarity"], card["category"]) == ("8", "12.50", "Rare", "Keep")
    assert card["card_code"] == "1981-FLEER-57-RYAN"

    _, rows = app.read_catalogue(library)
    assert rows[1]["value"] == "12.50" and rows[0]["value"] == ""

    assert call(url, {"value": "a lot"})[0] == 400
    assert call(url, {"card_id": "other"})[0] == 400
    assert call(server + "/api/card/box01-0099", {"value": "1"})[0] == 404
    # an edit of a card that has changed since is refused, and the page is told how the card stands
    shown = call(url, {"note": "from grandpa"})[1]
    now = call(url, {"own_grade": "9"})[1]
    status, answer = call(url, {"note": "from grandma", "_version": shown["edit_version"]})
    assert status == 409 and "another device" in answer["error"]
    assert answer["card"] == {key: value for key, value in now.items() if key != "activity_id"}
    assert answer["card"]["own_grade"] == "9" and answer["card"]["note"] == "from grandpa"


def test_images_and_rotation(server, library):
    path = "/image/images/box01/box01-0001_front.jpg"
    with urllib.request.urlopen(server + path + "?w=100") as response:
        assert Image.open(response).size == (100, 140)
    assert call(server + "/image/cards.csv")[0] == 404
    assert call(server + "/image/images/../cards.csv")[0] == 404

    status, _ = call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 90})
    assert status == 200
    with Image.open(library / "images/box01/box01-0001_front.jpg") as image:
        assert image.size == (1050, 750)
    assert call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 45})[0] == 400


def test_requests_from_other_sites_are_refused(server):
    assert call(server + "/api/card/box01-0001", {"value": "1"}, {"Origin": "http://evil.example"})[0] == 403
    assert call(server + "/api/state", headers={"Host": "evil.example"})[0] == 403


def test_assess_measures_centring(server, library):
    status, job = call(server + "/api/assess", {})
    assert status == 200
    assert wait_for_job(server)["state"] == "done"
    _, rows = app.read_catalogue(library)
    assert [row["centering_left_right"] for row in rows] == ["38/62"] * 3


def test_scan_adds_cards(server, library, monkeypatch):
    def fake_scan_pages(folder, *args, **kwargs):
        pages = [folder / "page_0001.tif", folder / "page_0002.tif"]
        make_card((150, 60, 150)).rotate(90, expand=True).save(pages[0])
        make_card((90, 90, 90)).rotate(90, expand=True).save(pages[1])
        return pages

    monkeypatch.setattr(capture, "scan_pages", fake_scan_pages)
    assert call(server + "/api/scan", {"batch": "bad name"})[0] == 400
    # without the card scanner nothing is scanned (not with a printer that happens to be on the network either)
    monkeypatch.setattr(capture, "find_scanner", lambda: None)
    assert call(server + "/api/scan", confirmed_load(server, {"batch": "box01"}))[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and "The card scanner was not found" in job["message"]
    monkeypatch.setattr(capture, "find_scanner", lambda: "epsonds:libusb:001:004")
    assert call(server + "/api/scan", confirmed_load(server, {"batch": "box01"}))[0] == 200
    job = wait_for_job(server, "scan")
    assert job["state"] == "done" and job["message"].startswith("1 card added to box01")
    assert (job["lane"], job["kind"]) == ("scan", "scan")
    assert job["card_ids"] == ["box01-0004"]
    # the cards are measured behind the scenes, in the other lane: the scan does not wait for that
    measuring = call(server + "/api/jobs")[1]["work"]
    assert (measuring["name"], measuring["state"], measuring["automatic"]) == ("Measure", "done", True)
    assert measuring["message"] == "4 cards measured"      # the new one, and the three that never were
    _, rows = app.read_catalogue(library)
    assert len(rows) == 4 and rows[3]["centering_worst"]


def test_a_failed_job_says_why(server, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert call(server + "/api/import", {"batch": "box02", "folder": str(empty)})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and "No scans found" in job["message"]
    assert call(server + "/api/import", {"batch": "box02", "folder": str(tmp_path / "missing")})[0] == 400


@pytest.mark.usefixtures("csv_mirror")
def test_a_job_that_finds_the_catalogue_unusable_repeats_what_it_says(library):
    api = app.CardApp(library, url=NO_READER)

    def work(job):
        (library / "cards.csv").write_text("no,cards\n1,2\n")
        app.read_catalogue(library)

    api.start("Assess", work)
    job = api.jobs["work"]
    wait_until(lambda: job.state != "running")
    assert job.state == "failed" and job.message.startswith(str(library / "cards.csv")) and not job.log


def test_legacy_train_endpoint_is_removed(server):
    status, state = call(server + "/api/state")
    assert status == 200
    assert "tensorflow" not in state and "models" not in state
    assert state["failed_scans"] == []
    assert call(server + "/api/train", {})[0] == 404


def test_prices_can_be_typed_in(server, library):
    status, card = call(server + "/api/card/box01-0001", {"price_psa10": "$110", "price_ungraded": "2"})
    assert status == 200
    assert (card["price_psa10"], card["price_ungraded"], card["price_product"]) == ("110.00", "2.00", "entered by hand")
    assert call(server + "/api/card/box01-0001", {"price_psa9": "a lot"})[0] == 400
    card = call(server + "/api/card/box01-0001", {"price_psa10": "", "price_ungraded": ""})[1]
    assert (card["price_product"], card["priced_at"]) == ("", "")


def test_price_tools_only_update_the_selected_box(server, library):
    columns, rows = capture.read_catalogue(library / "cards.csv")
    for index, row in enumerate(rows):
        row.update(year="1981", brand="FLEER", card_number="200", player="TOM SEAVR" if index == 2 else "TOM SEAVER",
                   card_code="1981-FLEER-200", price_product=app.prices.BY_HAND if index else "",
                   price_ungraded="63.25" if index else "", batch="box02" if index == 2 else "box01")
    capture.write_catalogue(library / "cards.csv", columns + list(rows[-1]), rows)
    app.sets.add_set(library, "1981", "Fleer", ["Tom Seaver #200|1.44|13.28|40.84"])
    protected = capture.read_catalogue(library / "cards.csv")[1][-1]
    assert call(server + "/api/prices/box", {"redo": True})[0] == 400
    for path, redo in (("/api/prices", False), ("/api/prices/box", True)):
        assert call(server + path, {"batch": "box01", "redo": redo})[0] == 200
        assert wait_for_job(server)["state"] == "done"
        first, hand, other = capture.read_catalogue(library / "cards.csv")[1]
        assert first["price_ungraded"] == "1.44"
        assert hand["price_ungraded"] == ("1.44" if redo else "63.25")
        assert {k: v for k, v in other.items() if v} == {k: v for k, v in protected.items() if v}


def photo_card(seed):
    """A card whose inside is a picture of many colours, as a front is."""
    hues = Image.linear_gradient("L").rotate(seed * 37).resize((670, 970))
    full = Image.new("L", hues.size, 255)
    card = make_card((0, 0, 0))
    card.paste(Image.merge("HSV", (hues, full, full)).convert("RGB"), (30, 40))
    return card


def print_card(index):
    """A card whose inside is lines of small print in one ink, as a back is."""
    card = make_card((215, 190, 60))
    for top in range(60, 990, 12):
        card.paste((30, 30, 30), (70, top, 680, top + 5))
    # The two backs look alike, but each is an independent page in this orientation test.
    card.paste((30, 30, 30), (80, 80, 120 + index * 30, 84))
    return card


def test_sides_can_be_swapped_by_hand(server, library):
    front = (library / "images/box01/box01-0002_front.jpg").read_bytes()
    back = (library / "images/box01/box01-0002_back.jpg").read_bytes()
    call(server + "/api/card/box01-0002", {"year": "1981", "brand": "Fleer", "card_number": "5", "player": "Schmidt"})

    status, card = call(server + "/api/card/box01-0002/swap", {})

    assert status == 200 and card["sides"] == "by hand"
    assert (library / "images/box01/box01-0002_front.jpg").read_bytes() == back
    assert (library / "images/box01/box01-0002_back.jpg").read_bytes() == front
    assert card["card_code"] == "1981-FLEER-5-SCHMIDT"                        # what you typed in stays
    assert call(server + "/api/card/nothing/swap", {})[0] == 404


def test_assess_puts_cards_right_that_were_saved_back_first(server, library, tmp_path):
    scans = tmp_path / "more"
    scans.mkdir()
    for number in range(2):
        photo_card(number).save(scans / f"card{number}.jpg", dpi=(300, 300))
        print_card(number).save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    capture.import_cards(capture.pair_scans(list(scans.iterdir())), library, "box02")
    # as a version before this one saved them: back first, read by the model, and no word about the sides
    columns, rows = app.read_catalogue(library)
    for row in rows[3:]:
        capture.swap_sides(library, row)
        row.update(sides="", fingerprint="", same_as="", card_code="1981-FLEER-1-WRONG", player="WRONG")
    rows[4].update(same_as="box02-0001")                                       # the two backs looked alike
    app.write_catalogue(library, columns, rows)

    assert call(server + "/api/assess", {})[0] == 200
    job = wait_for_job(server)

    assert job["state"] == "done" and "2 cards had the back as the front" in job["message"]
    _, rows = app.read_catalogue(library)
    for row in rows[3:]:
        with Image.open(library / row["front_file"]) as front, Image.open(library / row["back_file"]) as back:
            assert capture.picture_score(front) > capture.picture_score(back) + capture.SIDE_CLEAR_MARGIN
        assert row["sides"] == "checked" and row["fingerprint"] and row["centering_worst"]
        assert (row["card_code"], row["player"], row["same_as"]) == ("", "", "")   # to be read again
    assert [row["sides"] for row in rows[:3]] == ["checked"] * 3

    # the next time there is nothing to put right
    call(server + "/api/assess", {})
    assert "had the back" not in wait_for_job(server)["message"]


def damage(path):
    """Write over the first pages of a database, as a disk or a sync program that goes wrong does."""
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    data = path.read_bytes()
    path.write_bytes(b"\xff" * 4096 + data[4096:])


@pytest.mark.usefixtures("csv_mirror")
def test_a_library_whose_database_is_damaged_opens_with_its_cards(library, serve_library):
    before = app.read_catalogue(library)
    damage(library / "cards.db")
    with serve_library(library, url=NO_READER) as (_, server):
        assert call(server + "/api/card/box01-0002", {"own_grade": "8"})[0] == 200
        (event,) = [item for item in call(server + "/api/activity")[1]["items"] if item["kind"] == "notice"]
        assert event["title"] == "Rebuilt the damaged card database" and event["count"] == 3
        assert not event["can_undo"] and event["status"] == "Old file kept"
        columns, rows = app.read_catalogue(library)
        assert [row.pop("own_grade") for row in rows] == ["", "8", ""]
        assert [{key: row[key] for key in before[0]} for row in rows] == before[1]
        assert len(list(library.glob("cards.db.damaged-*"))) == 1

        # ... and also when that happens while it is open
        damage(library / "cards.db")
        assert call(server + "/api/card/box01-0003", {"own_grade": "7"})[0] == 200
    assert [row["own_grade"] for row in app.read_catalogue(library)[1]] == ["", "8", "7"]


@pytest.mark.usefixtures("csv_mirror")
def test_a_library_that_cannot_be_read_ends_the_app_with_a_sentence(library):
    damage(library / "cards.db")
    (library / "cards.csv").write_text("no,cards\n1,2\n")
    with pytest.raises(SystemExit) as ended:
        app.main(["--library", str(library), "--port", "0", "--no_browser"])
    said = str(ended.value)
    assert said.startswith(str(library / "cards.db")) and said.endswith("Restore the library from a backup")


@pytest.mark.usefixtures("csv_mirror")
def test_a_damaged_database_without_a_usable_file_beside_it_is_left_as_it_is(library, monkeypatch):
    damage(library / "cards.db")
    (library / "cards.csv").write_text("Name,Price\nNolan Ryan,12\n")
    before = {path.name: path.read_bytes() for path in library.iterdir() if path.is_file()}
    with pytest.raises(SystemExit) as ended:
        app.main(["--library", str(library), "--port", "0"])
    assert "Restore the library from a backup" in str(ended.value)
    assert before.items() <= {path.name: path.read_bytes() for path in library.iterdir() if path.is_file()}.items()


@pytest.mark.usefixtures("csv_mirror")
def test_an_edit_that_meets_a_spreadsheet_is_refused_with_a_plain_sentence(server, library, monkeypatch):
    from card_grading import catalogue

    path = library / "cards.csv"
    real = catalogue._require_seen

    def saved_meanwhile(conn, csv_path):   # between the reading of the rows and the writing of them
        monkeypatch.setattr(catalogue, "_require_seen", real)
        path.write_bytes(path.read_bytes().replace(b"box01-0001,", b'box01-0001 ,'))
        real(conn, csv_path)

    monkeypatch.setattr(catalogue, "_require_seen", saved_meanwhile)
    status, answer = call(server + "/api/card/box01-0002", {"own_grade": "8"})
    assert (status, answer["error"]) == (409, "cards.csv was changed by another program in the meantime. "
                                              "This change was not saved: try again")
    assert call(server + "/api/card/box01-0002", {"own_grade": "8"})[0] == 200


def test_the_app_can_be_started_with_model_servers_of_its_own(library):
    servers = "http://localhost:8001,http://localhost:8002"
    state = app.CardApp(library, servers).state()
    assert state["defaults"]["url"] == state["settings"]["reader_url"] == state["reader"]["url"] == servers
    assert app.CardApp(library).state()["defaults"]["url"] == "http://localhost:8001"

    # what the library's settings name goes before what the app was started with
    app.save_settings(library, {"reader_url": " http://10.0.0.5:8001/ , http://10.0.0.6:8001", "reader_model": "qwen"})
    state = app.CardApp(library, servers).state()
    assert state["settings"]["reader_url"] == "http://10.0.0.5:8001,http://10.0.0.6:8001"
    assert (state["reader"]["url"], state["reader"]["model"]) == ("http://10.0.0.5:8001,http://10.0.0.6:8001", "qwen")
    assert state["defaults"]["url"] == servers
    # ... and set to nothing, they are the app's own again; other settings do not fix them
    app.save_settings(library, {"reader_url": "", "reader_model": "", "fee": 20})
    assert "reader_url" not in (library / "settings.json").read_text()
    assert app.CardApp(library, servers).settings()["reader_url"] == servers
    with pytest.raises(app.ApiError):
        app.save_settings(library, {"reader_url": "localhost:8001"})


def test_a_corrected_card_loses_the_prices_of_the_card_it_was_taken_for(server, library):
    columns, rows = app.read_catalogue(library)
    rows[0].update(year="1981", brand="FLEER", card_number="140", player="FERNANDO VALENZUELA",
                   card_code="1981-FLEER-140-VALENZUELA", price_psa9="60.00", price_psa10="668.81",
                   price_product="price guide: FERNANDO VALENZUELA #140", priced_at="2026-11-16",
                   own_grade="9")
    rows[1]["own_grade"] = "9"
    app.write_catalogue(library, columns, rows)
    # An explicit grade on each card isolates price correction from scan coverage.
    card = call(server + "/api/state")[1]["cards"][0]
    assert (card["judged_grade"], card["judged_price"], card["centring_grade"]) == ("9", "60.00", "")

    card = call(server + "/api/card/box01-0001", {"card_number": "371"})[1]
    assert card["card_code"] == "1981-FLEER-371-VALENZUELA" and card["read_by"] == "hand"
    assert card["price_psa10"] == card["price_product"] == card["judged_price"] == ""

    # prices that were typed in are the card's own, whatever it is
    call(server + "/api/card/box01-0002", {"price_psa9": "90"})
    card = call(server + "/api/card/box01-0002", {"card_number": "5"})[1]
    assert (card["price_psa9"], card["judged_grade"]) == ("90.00", "9")


def test_identify_can_be_stopped_and_cards_worked_on_meanwhile(server, library, monkeypatch):
    started, go_on = threading.Event(), threading.Event()

    def read(row, *args, **more):
        started.set()
        go_on.wait(5)
        return dict.fromkeys(identify.IDENTITY_COLUMNS, "") | {"identify_note": "nothing could be read"}, False, ""

    monkeypatch.setattr(identify, "_identify_row", read)
    assert call(server + "/api/identify", {})[0] == 200
    assert started.wait(5)
    assert call(server + "/api/job")[1]["cancellable"]
    assert call(server + "/api/card/box01-0003", {"note": "mine"})[0] == 200    # not held up by the run
    assert call(server + "/api/cancel", {})[0] == 200
    go_on.set()
    job = wait_for_job(server)
    assert job["state"] == "done" and job["message"].startswith("Stopped")
    _, rows = app.read_catalogue(library)
    assert rows[2]["note"] == "mine" and rows[2]["identify_note"]


def test_assess_on_a_library_from_before_the_sides_column_keeps_its_shape(server, library):
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    columns.remove("sides")
    for row in rows:
        del row["sides"]
    capture.write_catalogue(path, columns, rows)

    call(server + "/api/assess", {})
    assert wait_for_job(server)["state"] == "done"

    columns, rows = app.read_catalogue(library)
    assert columns.count("sides") == 1 and len(columns) == len(set(columns))
    assert {row["sides"] for row in rows} == {"checked"}


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_a_request_that_is_too_large_or_meets_a_missing_file_is_answered(server, library, monkeypatch, capsys):
    (library / "images/box01/box01-0001_front.jpg").unlink()
    status, answer = call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 180})
    assert status == 500 and "FileNotFoundError" in answer["error"]
    # ... and so is one that meets a mistake of the app: without an answer, the queue of an app never gets past it
    monkeypatch.setattr(app.CardApp, "state", lambda self: object().encode)
    assert call(server + "/api/state") == (500, {"error": "AttributeError: 'object' object has no attribute 'encode'"})
    assert "Traceback" in capsys.readouterr().err
    # refused before it is read: what the request says of its own length is enough
    assert call(server + "/api/card/box01-0002", {"note": "x"}, {"Content-Length": "2000000"})[0] == 413
    assert call(server + "/api/card/box01-0002", {"note": "x"}, {"Content-Length": "-1"})[0] == 413


def test_settings_are_kept_with_the_library(server, library):
    assert call(server + "/api/state")[1]["settings"] == app.DEFAULT_SETTINGS | {
        "auto": False, "notify": False, "reader_url": NO_READER, "reader_model": "card-reader",
        "grader_url": grader.DEFAULT_GRADER_URL}
    status, settings = call(server + "/api/settings", {"keep_value": 2, "auto": True})
    assert status == 200 and (settings["keep_value"], settings["auto"], settings["fee"]) == (2.0, True, 25.0)
    assert app.load_settings(library)["keep_value"] == 2.0
    assert call(server + "/api/settings", {"fee": -1})[0] == 400
    assert call(server + "/api/settings", {"auto": "yes"})[0] == 400
    assert call(server + "/api/settings", {"colour": 3})[0] == 400

    # the card reader's address and model are settings as well
    status, settings = call(server + "/api/settings", {"reader_url": "http://127.0.0.1:1", "reader_model": "reader-2"})
    assert status == 200 and (settings["reader_url"], settings["reader_model"]) == ("http://127.0.0.1:1", "reader-2")
    assert call(server + "/api/state")[1]["reader"]["url"] == "http://127.0.0.1:1"
    assert call(server + "/api/settings", {"reader_url": "not an address"})[0] == 400
    assert call(server + "/api/settings", {"reader_url": 8001})[0] == 400


def test_new_cards_are_read_priced_and_named_for_setting_aside(server, library, tmp_path, monkeypatch):
    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64", "Dave Frost #275|0.99|7.46|42.11",
                                            "Tom Seaver #200|1.44|13.28|40.84"])
    names = {"1": "DAVE FROST", "2": "NOLAN RYAM", "3": "TOM SEAVER"}
    numbers = {"DAVE FROST": "275", "NOLAN RYAM": "57", "TOM SEAVER": "200"}

    def read(row, *args, **more):
        if row["batch"] != "box02":
            return dict.fromkeys(identify.IDENTITY_COLUMNS, "") | {"identify_note": "nothing could be read"}, False, ""
        player = names[row["position"]]
        return identify.identity({"player": player}, {"player": player, "team": "A", "card_number": numbers[player],
                                                      "year": "1981", "brand": "FLEER"}), False, ""

    shown = []
    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(app, "notify", lambda title, text: shown.append((title, text)))
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    app.save_settings(library, {"auto": True, "notify": True})

    scans = tmp_path / "more"
    scans.mkdir()
    for number in range(3):
        make_card((30 + 60 * number, 90, 170)).save(scans / f"card{number}.jpg", dpi=(300, 300))
        make_card((110 + number * 5,) * 3).save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    # (an address or a model in the request is no longer looked at: the reader is the library's setting)
    assert call(server + "/api/import", {"batch": "box02", "folder": str(scans), "url": "http://localhost:1"})[0] == 200
    job = wait_for_job(server, "work")
    assert call(server + "/api/jobs")[1]["scan"]["message"] == "3 cards added to box02"

    # one press: scanned; and behind the scenes read (also the cards of box01 that were never read), held
    # against the set (RYAM is Ryan), priced, and the card of value named by its place
    assert (job["name"], job["state"], job["automatic"]) == ("Label and score", "done", True)
    assert job["message"].startswith("3 of 6 identified")
    assert job["problem"] == ""
    assert job["message"].endswith("1 to set aside") and "To set aside: card 2 of 3 Nolan Ryan #57" in job["log"]
    assert shown == [("1 card to set aside from box02", "card 2 of 3 Nolan Ryan #57")]
    state = call(server + "/api/state")[1]
    ryan = next(card for card in state["cards"] if card["card_number"] == "57")
    assert (ryan["player"], ryan["price_ungraded"]) == ("NOLAN RYAN", "12.00")
    assert (ryan["load_place"], ryan["load_size"]) == (2, 3)
    assert ryan["set_aside"] == "sells for about $12 as it is"
    (fleer,) = state["sets"]
    assert (fleer["have"], fleer["cards"], fleer["missing"]) == (3, 3, [])

    # taken out of the box: it is no longer on the list
    card = call(server + "/api/card/" + ryan["card_id"], {"kept_apart": "yes"})[1]
    assert card["kept_apart"] == "yes" and card["set_aside"]
    assert call(server + "/api/card/" + ryan["card_id"], {"kept_apart": "maybe"})[0] == 400
    call(server + "/api/process", {})
    assert "to set aside" not in wait_for_job(server)["message"]


def test_a_scan_is_kept_when_the_cards_cannot_be_read_afterwards(server, library, tmp_path, monkeypatch):
    """The reader said that it was there, and was gone when the cards were sent to it: nothing answers there."""
    monkeypatch.setattr(identify, "RETRY_PAUSE_SECONDS", 0)
    app.save_settings(library, {"auto": True})
    scans = tmp_path / "more"
    scans.mkdir()
    make_card((30, 90, 170)).save(scans / "card.jpg", dpi=(300, 300))
    call(server + "/api/import", {"batch": "box02", "folder": str(scans), "single_sided": True})
    job = wait_for_job(server, "work")
    scan = call(server + "/api/jobs")[1]["scan"]
    assert scan["state"] == "done" and scan["message"].startswith("1 card added to box02") and not scan["problem"]
    # (the new card and the three of box01 that were never read)
    assert job["state"] == "done"
    assert "4 cards could not be read yet, as the card readers did not answer" in job["message"]
    assert job["problem"] == "4 cards could not be read: the card readers did not answer"
    _, rows = app.read_catalogue(library)
    assert len(rows) == 4 and not rows[3].get("card_code") and not rows[3].get("identify_note")   # for the next time


def test_a_reader_that_does_not_answer_is_found_at_once_and_the_rest_is_done(server, library, monkeypatch):
    """226 cards sat unread behind jobs that ended "done": a read that does not happen is a failure, and is said."""
    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64"])
    call(server + "/api/card/box01-0001",
         {"player": "NOLAN RYAN", "year": "1981", "brand": "FLEER", "card_number": "57"})
    gone = "http://127.0.0.1:9 does not answer (Connection refused)"
    asked = []

    def check(url, model=identify.DEFAULT_MODEL, timeout=0.0):
        asked.append((url, model))
        return False, gone

    def never(*args, **more):
        raise AssertionError("the cards are not sent to a reader that does not answer")

    monkeypatch.setattr(identify, "check_reader", check)
    monkeypatch.setattr(identify, "identify_library", never)

    assert call(server + "/api/process", {})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "done" and "prices found for 1 of 1" in job["message"]      # the rest is done
    assert job["message"].startswith("2 cards not read, as the card reader does not answer")
    assert job["problem"] == f"2 cards not read: the card reader does not answer ({gone})"
    assert (NO_READER, "card-reader") in asked
    _, rows = app.read_catalogue(library)
    assert sum(app.is_unread(row) for row in rows) == 2
    reader = call(server + "/api/state")[1]["reader"]
    assert (reader["url"], reader["model"], reader["reachable"], reader["detail"]) == (
        NO_READER, "card-reader", False, gone)
    assert reader["checked_at"].startswith("20")

    # "Only read the cards" has nothing else to do: it fails, at once
    assert call(server + "/api/identify", {})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and job["message"] == f"The card reader does not answer ({gone}): 2 cards not read"

    # what is known of the reader is what was found last, until it is asked again
    monkeypatch.setattr(identify, "check_reader", lambda url, model="", timeout=0.0: (True, "it answers"))
    assert call(server + "/api/reader")[1]["reachable"] is False
    status, reader = call(server + "/api/reader?refresh=1")
    assert status == 200 and (reader["reachable"], reader["detail"]) == (True, "it answers")
    assert call(server + "/api/state")[1]["reader"]["reachable"] is True


def test_the_state_does_not_wait_for_the_reader(library, monkeypatch):
    """The app's state is asked for every few seconds: it hands out what was found last, and asks behind the scenes."""
    asked, answer = [], threading.Event()

    def slow(url, model=identify.DEFAULT_MODEL, timeout=0.0):
        asked.append(url)
        answer.wait(5)
        return True, "it answers"

    monkeypatch.setattr(identify, "check_reader", slow)
    card_app = app.CardApp(library, NO_READER)
    assert card_app.state()["reader"] == {"url": NO_READER, "model": "card-reader", "reachable": None, "detail": "",
                                          "checked_at": ""}
    assert card_app.state()["reader"]["reachable"] is None        # still being asked: it is not asked twice
    answer.set()
    for _ in range(100):
        if card_app.reader_state()["reachable"]:
            break
        threading.Event().wait(0.02)
    assert card_app.reader_state()["reachable"] is True and asked == [NO_READER]
    # another address in the settings: nothing is known of that reader until it has answered
    answer.clear()
    app.save_settings(library, {"reader_url": "http://127.0.0.1:1"})
    assert card_app.reader_state() == {"url": "http://127.0.0.1:1", "model": "card-reader", "reachable": None,
                                       "detail": "", "checked_at": ""}
    answer.set()


def test_after_a_scan_the_unread_cards_of_every_box_are_read(server, library, tmp_path, monkeypatch):
    """Cards that were left unread stay so until someone thinks of them, unless the next scan takes them along."""
    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64", "Dave Frost #275|0.99|7.46|42.11"])
    cards = {"box01-0001": ("NOLAN RYAN", "57"), "box02-0001": ("DAVE FROST", "275")}

    def read(row, *args, **more):
        if row["card_id"] not in cards:
            return dict.fromkeys(identify.IDENTITY_COLUMNS, "") | {"identify_note": "nothing could be read"}, False, ""
        player, number = cards[row["card_id"]]
        return identify.identity({"player": player}, {"player": player, "team": "A", "card_number": number,
                                                      "year": "1981", "brand": "FLEER"}), False, ""

    shown = []
    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    monkeypatch.setattr(app, "notify", lambda title, text: shown.append((title, text)))
    app.save_settings(library, {"auto": True, "notify": True})
    scans = tmp_path / "more"
    scans.mkdir()
    make_card((30, 90, 170)).save(scans / "card.jpg", dpi=(300, 300))
    call(server + "/api/import", {"batch": "box02", "folder": str(scans), "single_sided": True})
    job = wait_for_job(server, "work")

    assert job["state"] == "done" and job["problem"] == ""
    assert call(server + "/api/jobs")[1]["scan"]["message"].startswith("1 card added to box02")
    assert job["message"].startswith("2 of 4 identified; ")
    state = call(server + "/api/state")[1]
    ryan = state["cards"][0]
    assert (ryan["card_code"], ryan["price_ungraded"]) == ("1981-FLEER-57-RYAN", "12.00")   # of box01, read and priced
    # ... but the list of cards to pull is of the stack that just went through
    assert ryan["set_aside"] and job["message"].endswith("none to set aside") and not shown


def test_reading_that_goes_wrong_leaves_the_cards_unread_and_the_rest_is_done(server, library, monkeypatch):
    """A scan of 26 cards ended "failed: InterfaceError" while its cards were read, and nothing was priced."""
    import sqlite3

    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64"])

    def read(row, *args, **more):
        if row["card_id"] != "box01-0001":
            raise sqlite3.InterfaceError("bad parameter or other API misuse")
        return identify.identity({"player": "NOLAN RYAN"}, {"player": "NOLAN RYAN", "team": "A", "card_number": "57",
                                                            "year": "1981", "brand": "FLEER"}), False, ""

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    assert call(server + "/api/process", {"url": "http://localhost:1"})[0] == 200
    job = wait_for_job(server)

    # the job goes on to the prices, and says what went wrong: it is not shown as a success
    assert job["state"] == "done" and "prices found for 1 of 1" in job["message"]
    assert job["problem"] == ("2 cards could not be read: reading the cards stopped with InterfaceError: "
                              "bad parameter or other API misuse")
    assert "InterfaceError" in "".join(job["log"])
    _, rows = app.read_catalogue(library)
    assert (rows[0]["card_code"], rows[0]["price_ungraded"]) == ("1981-FLEER-57-RYAN", "12.00")
    assert not any(row.get("card_code") or row.get("identify_note") for row in rows[1:])   # for the next time

    # a job that did all it had to do has no problem
    monkeypatch.setattr(identify, "_identify_row", lambda row, *args, **more: (
        dict.fromkeys(identify.IDENTITY_COLUMNS, "") | {"identify_note": "nothing could be read"}, False, ""))
    call(server + "/api/process", {"url": "http://localhost:1"})
    assert wait_for_job(server)["problem"] == ""


@pytest.mark.parametrize(("library", "supported"), [("measured", True), ("legacy", False)], indirect=["library"])
def test_grade_review_uses_current_images_and_keeps_the_owners_grade(server, library, supported):
    columns, rows = app.read_catalogue(library)
    rows[0].update(own_grade="7", ai_grade="8", ai_probs=grader.format_probs({8: 1}), ai_model="test")
    app.write_catalogue(library, columns, rows)
    route = server + "/api/card/box01-0001"
    first = call(route + "/measure", {})[1]
    review = first["grade_review"]
    assert review["prediction"] == (8 if supported else None) and review["edge_status"] == "clear"
    assert review["back_corners"] == (4 if supported else 0) and review["ai_paused"] == (not supported)
    assert app.read_catalogue(library)[1][0]["ai_grade"] == "8" and first["own_grade"] == "7"
    assert call(server + "/api/state")[1]["cards"][0]["grade_review"] == first["grade_review"]
    assert "feed_edge_ceilings" not in first
    cut = call(route, {"note": capture.NOTE_CUT_OFF})[1]["grade_review"]
    assert cut["edge_status"] == ("clear" if supported else "stable")
    assert cut["ai_paused"] and cut["prediction"] is None
    restored = call(route, {"note": ""})[1]["grade_review"]
    assert restored["edge_status"] == "clear" and restored["prediction"] == (8 if supported else None)
    turned = call(route + "/rotate", {"side": "front", "degrees": 180})[1]
    assert turned["grade_review"]["prediction"] is None and turned["ai_grade"] == ""
    assert turned["own_grade"] == "7"


def test_a_second_look_is_joined_to_its_first_scan_and_measured_with_it(server, library, tmp_path, monkeypatch):
    from card_grading import duplicates, sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64", "Dave Frost #275|0.99|7.46|42.11",
                                            "Tom Seaver #200|1.44|13.28|40.84"])
    cards = [("DAVE FROST", "275"), ("NOLAN RYAN", "57"), ("TOM SEAVER", "200")]

    def read(row, *args, **more):
        player, number = cards[(int(row["position"]) - 1) % 3]
        return identify.identity({"player": player}, {"player": player, "team": "A", "card_number": number,
                                                      "year": "1981", "brand": "FLEER"}), False, ""

    measured, assess_scans = [], app.condition.assess_scans

    def spy(scans, dpi=300.0, **kwargs):
        measured.append(len(scans))
        assert len(kwargs["review_sources"]) == len(scans)
        return assess_scans(scans, dpi, **kwargs)

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    monkeypatch.setattr(app.condition, "assess_scans", spy)
    call(server + "/api/process", {"url": "http://localhost:1"})
    assert wait_for_job(server)["state"] == "done"
    app.save_settings(library, {"auto": True, "notify": False})

    # the same three cards go through once more, as a second look
    assert call(server + "/api/import", {"batch": "box01", "folder": str(tmp_path / "scans"), "second_look": True,
                                         "url": "http://localhost:1"})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done", job
    assert "3 of 3 cards of the second look joined to their first scans and measured on both" in job["message"]
    assert "to set aside" not in job["message"].replace("none to set aside", "")      # a second scan is no further card
    rows = capture.read_catalogue(library / "cards.csv")[1]
    assert [(row["same_as"], row["duplicate"], row[duplicates.SECOND_LOOK_COLUMN]) for row in rows[3:]] == [
        ("box01-0001", "rescan", ""), ("box01-0002", "rescan", ""), ("box01-0003", "rescan", "")]
    # the first scans, which never were measured, and the new ones, each by itself; then each card on both its scans
    assert measured == [1, 1, 1, 1, 1, 1, 2, 2, 2]
    state = call(server + "/api/state")[1]
    assert state["sets"][0]["have"] == 3 and state["sets"][0]["copies"] == 3            # still three cards

    # said to be another copy after all: each scan is measured by itself again
    call(server + "/api/duplicates", {"card_ids": ["box01-0004"], "duplicate": "copy"})
    assert measured[9:] == [1, 1] and capture.read_catalogue(library / "cards.csv")[1][3]["duplicate"] == "copy"


def test_single_card_duplicate_toggle_remeasures_both_scans(server, library, tmp_path, monkeypatch):
    scans = tmp_path / "again"
    scans.mkdir()
    make_card((180, 40, 40)).save(scans / "card1.jpg", dpi=(300, 300))
    make_card((90, 90, 90)).save(scans / "card1_b.jpg", dpi=(300, 300))
    capture.import_folder(scans, library, "box01")
    columns, rows = app.read_catalogue(library)
    rows[3]["same_as"] = "box01-0001"
    app.write_catalogue(library, columns, rows)

    measured, assess_scans = [], app.condition.assess_scans

    def spy(scans_arg, dpi=300.0, **kwargs):
        measured.append(len(scans_arg))
        assert len(kwargs["review_sources"]) == len(scans_arg)
        return assess_scans(scans_arg, dpi, **kwargs)

    monkeypatch.setattr(app.condition, "assess_scans", spy)
    status, card = call(server + "/api/card/box01-0004", {"duplicate": "rescan"})
    assert status == 200 and card["duplicate"] == "rescan" and measured == [2]
    status, card = call(server + "/api/card/box01-0004", {"duplicate": "copy"})
    assert status == 200 and card["duplicate"] == "copy" and measured[1:] == [1, 1]


def test_concurrent_hand_edit_is_not_overwritten_by_identify(server, library, monkeypatch):
    started, go_on = threading.Event(), threading.Event()

    def read(row, *args, **more):
        started.set()
        go_on.wait(5)
        return identify.identity({"player": "MODEL GUESS"}, {"player": "MODEL GUESS", "year": "1981",
                                                             "brand": "FLEER", "card_number": "1"}), False, ""

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    assert call(server + "/api/identify", {})[0] == 200
    assert started.wait(5)
    assert call(server + "/api/card/box01-0001", {"player": "NOLAN RYAN", "year": "1981", "brand": "FLEER",
                                                  "card_number": "57"})[0] == 200
    go_on.set()
    assert wait_for_job(server)["state"] == "done"
    _, rows = app.read_catalogue(library)
    assert rows[0]["player"] == "NOLAN RYAN" and rows[0]["read_by"] == identify.BY_HAND


def test_hardened_inputs_and_lock_cleanup(server, library, monkeypatch):
    # non-positive image width and invalid scan resolution are rejected cleanly
    assert call(server + "/image/images/box01/box01-0001_front.jpg?w=-10")[0] == 400
    assert call(server + "/image/images/box01/box01-0001_front.jpg?w=0")[0] == 400
    assert call(server + "/api/scan", {"batch": "box01", "resolution": 9999})[0] == 400
    assert call(server + "/api/scan", {"batch": "box01", "resolution": -300})[0] == 400
    # malformed IPv6 Host is refused with 403 rather than raising ValueError
    assert call(server + "/api/state", headers={"Host": "[::1"})[0] == 403
    # settings.json with invalid types falls back to defaults
    (library / app.SETTINGS_FILE).write_text(json.dumps({"fee": True, "min_gain": -5, "auto": 1, "notify": False}))
    loaded = app.load_settings(library)
    assert (loaded["fee"], loaded["min_gain"], loaded["auto"], loaded["notify"]) == (25.0, 50.0, True, False)
    # LibraryLock releases its thread lock when catalogue_lock fails on enter
    lock = app.LibraryLock(library)

    def broken(_lib):
        class _Ctx:
            def __enter__(self):
                raise OSError("disk unavailable")

            def __exit__(self, *args):
                pass
        return _Ctx()

    monkeypatch.setattr(capture, "catalogue_lock", broken)
    with pytest.raises(OSError):
        with lock:
            pass
    # acquiring from another thread must succeed immediately (no leaked RLock)
    acquired = []
    worker = threading.Thread(target=lambda: acquired.append(lock._threads.acquire(blocking=False)))
    worker.start()
    worker.join(2)
    assert acquired == [True]
    # model server URLs must use http:// or https://
    with pytest.raises(identify.IdentifyError, match="http://"):
        identify._ask([], "hi", {"type": "object"}, "file:///etc/passwd", "card-reader")


def test_test_server_starts_without_any_hardware(server):
    assert call(server + "/api/scanners") == (200, {"installed": False, "scanners": []})
    assert call(server + "/api/state")[1]["scanner"] is False


def test_scanners_endpoint(server, monkeypatch):
    monkeypatch.setattr(capture, "list_scanners", lambda: [
        {"device": "epsonds:libusb:001:004", "label": "epsonds:libusb:001:004", "preferred": True},
    ])
    status, data = call(server + "/api/scanners")
    assert status == 200
    assert data["scanners"][0]["device"] == "epsonds:libusb:001:004"


def test_scanner_inspection_is_explicit_read_only_and_exclusive(server, library, monkeypatch):
    url = server + "/api/calibration/inspect"
    device = "epsonds:libusb:001:004"
    before = app.read_catalogue(library), app.load_settings(library)
    started, proceed = threading.Event(), threading.Event()

    def check(selected):
        assert selected == device
        started.set()
        assert proceed.wait(5)
        return {"model": "FF-680W", "scanner_id": None, "speeds": [], "overscan": True,
                "positions": {key: card_driver._position(b"", b"") for key in ("front", "back", "origin")},
                "warning": "Position readings unavailable"}

    plugin = library / "test-plugin.so"
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    assert call(url, {"device": device})[0] == 400
    plugin.touch()
    monkeypatch.setattr(capture, "inspect_scanner", check)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": device, "preferred": True}])
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("Unexpected scan"))
    for invalid in ({}, {"device": ""}, {"device": "epsonds:net:"}, {"device": [device]},
                    {"device": device, "offset": 3}, {"device": "another:device"}):
        assert call(url, invalid)[0] == 400
    assert call(url, {"device": "epsonds:net:127.0.0.1"})[0] == 200
    assert wait_for_job(server, "scan")["state"] == "failed" and not started.is_set()
    assert call(url, {"device": device})[0] == 200 and started.wait(5)
    assert call(server + "/api/scan", confirmed_load(server, {"batch": "box02"}))[0] == 409
    assert call(server + "/api/calibration", confirmed_load(server, {"edge": "A", "profile": "300-card"}))[0] == 409
    assert call(url, {"device": device})[0] == 409
    proceed.set()
    job = wait_for_job(server, "scan")
    assert (job["kind"], job["state"], job["problem"]) == ("inspection", "done", "Position readings unavailable")
    data = call(server + "/api/calibration")[1]
    assert data["inspections"][device]["latest"]["overscan"]
    assert not data["runs"] and not data["sessions"] and call(server + "/api/jobs")[1]["work"] is None
    assert before == (app.read_catalogue(library), app.load_settings(library))


def test_calibration_uses_the_scanner_lane_without_importing(server, library, monkeypatch):
    url = server + "/api/calibration"
    device = "epsonds:libusb:001:004"
    options = {"profile": "300-card", "edge": "A", "device": device}
    before = app.read_catalogue(library), app.load_settings(library)
    started, proceed = threading.Event(), threading.Event()
    originals = []

    def scanner(folder, **kw):
        started.set()
        assert proceed.wait(5) and kw["device"] == device
        assert kw["calibration"] and kw["duplex"] and not kw["driver_crop"]
        paths = [folder / f"page_{n:04d}.tif" for n in (1, 2)]
        card = make_card((200, 40, 40))
        card.paste((250, 240, 220), (130, 190, 510, 505))
        for path in paths:
            scan = Image.new("RGB", (1296, 1181), (198, 207, 215))
            scan.paste(card.transpose(Image.Transpose.ROTATE_270), (120, 12))
            scan.save(path, dpi=(300, 300))
            originals.append(path.read_bytes())
        return paths

    monkeypatch.setattr(capture, "scan_pages", scanner)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": device, "preferred": True}])
    assert call(url)[1]["session"] == "new"
    for invalid in ({"edge": "C"}, {"session": "../other"}, {"profile": "invalid"}):
        assert call(url, options | invalid)[0] == 400
    for invalid in [None, "100", {"detail": 1}, {"double_feed": []}, {"quality": 100}, {"detail": True}]:
        assert call(url, options | {"capture_options": invalid})[0] == 400
    assert not started.is_set()
    assert call(url, confirmed_load(server, options))[0] == 200 and started.wait(5)
    assert call(url, confirmed_load(server, options))[0] == 409
    assert call(server + "/api/scan", confirmed_load(server, {"batch": "box02"}))[0] == 409
    proceed.set()
    job = wait_for_job(server, "scan")
    assert (job["kind"], job["state"]) == ("calibration", "done")
    assert before == (app.read_catalogue(library), app.load_settings(library))
    assert call(server + "/api/jobs")[1]["work"] is None
    report, = call(url)[1]["runs"]
    base = url + f"/{report['session']}/{report['id']}/"
    assert call(base + "report.json")[1] == report
    with urllib.request.urlopen(base + "page_0001.tif") as response:
        assert response.headers["Content-Type"] == "image/tiff" and response.read() == originals[0]
    with urllib.request.urlopen(base + "saved_2.png") as response:
        assert response.headers["Content-Type"] == "image/png"
    with urllib.request.urlopen(base + "source_1.png") as response:
        assert response.headers["Content-Type"] == "image/png"
        with Image.open(io.BytesIO(response.read())) as view:
            assert 1050 < view.width < 1296 and 750 < view.height < 1181
    assert call(base + "source_3.png")[0] == 404
    assert call(base + "source_01.png")[0] == 404
    with urllib.request.urlopen(base + "surround_1.png") as response:
        assert response.headers["Content-Type"] == "image/png"
        assert response.headers["Cache-Control"] == "private, no-store"
        with Image.open(io.BytesIO(response.read())) as wide:
            assert view.width < wide.width <= 1296 and view.height < wide.height <= 1181
    assert call(base + "surround_3.png")[0] == 404
    assert call(base + "surround_01.png")[0] == 404
    status, review = call(base + "edges.json")
    assert status == 200 and review["channels"] == report["channels"]
    assert call(base + "report.json")[1] == report
    assert call(base + "request.json")[0] == 404 and call(base + "..%2Fcards.csv")[0] == 404
    sample = library / "calibration" / report["session"] / report["id"] / "crop_1.jpg"
    sample.unlink()
    sample.symlink_to(library / "cards.csv")
    assert call(base + sample.name)[0] == 404
    tiff = sample.with_name("page_0001.tif")
    tiff.unlink()
    tiff.symlink_to(sample.with_name("page_0002.tif"))
    assert call(base + "source_1.png")[0] == 404
    assert call(base + "surround_1.png")[0] == 404
    assert call(base + "edges.json")[0] == 404


def test_bulk_kept_apart(server, library):
    status, data = call(server + "/api/kept_apart", {"card_ids": ["box01-0001", "box01-0002"], "kept_apart": "yes"})
    assert status == 200 and data == {"changed": 2}
    _, rows = app.read_catalogue(library)
    assert [row["kept_apart"] for row in rows] == ["yes", "yes", ""]
    status, data = call(server + "/api/kept_apart", {"card_ids": ["box01-0001"], "kept_apart": ""})
    assert status == 200 and data == {"changed": 1}
    assert call(server + "/api/kept_apart", {"card_ids": [], "kept_apart": "yes"})[0] == 400
    assert call(server + "/api/kept_apart", {"card_ids": ["box01-0001"], "kept_apart": "maybe"})[0] == 400


def test_measure_single_card(server, library):
    status, card = call(server + "/api/card/box01-0001/measure", {})
    assert status == 200
    assert card["centering_left_right"] == "38/62" and card["centring_grade"] == "9" and card["condition_note"]
    _, rows = app.read_catalogue(library)
    assert rows[0]["centering_left_right"] == "38/62" and rows[1]["centering_left_right"] == ""
    assert call(server + "/api/card/box01-9999/measure", {})[0] == 404


def test_delete_card_removes_row_images_and_clears_same_as(server, library):
    columns, rows = app.read_catalogue(library)
    rows[1]["same_as"] = "box01-0001"
    rows[1]["duplicate"] = "rescan"
    app.write_catalogue(library, columns, rows)
    capture.keep_original(library, rows[0]["front_file"])
    assert (library / "originals/box01/box01-0001_front.jpg").is_file()

    status, result = call(server + "/api/card/box01-0001", method="DELETE")
    assert status == 200 and result == {"deleted": "box01-0001"}
    assert not (library / "images/box01/box01-0001_front.jpg").exists()
    assert not (library / "images/box01/box01-0001_back.jpg").exists()
    assert not (library / "originals/box01/box01-0001_front.jpg").exists()
    _, remaining = app.read_catalogue(library)
    assert [row["card_id"] for row in remaining] == ["box01-0002", "box01-0003"]
    assert remaining[0]["same_as"] == "" and remaining[0]["duplicate"] == ""
    assert call(server + "/api/card/box01-0001", method="DELETE")[0] == 404


def test_discard_cannot_remove_saved_pages_during_retry(server, library, monkeypatch):
    kept = library / capture.FAILED_SCANS_DIR / "box02-20261119-120000-123456"
    kept.mkdir(parents=True)
    page = kept / "page_0001.tif"
    make_card((40, 120, 160)).save(page, dpi=(300, 300))
    original = page.read_bytes()
    meta = {"dpi": 300, "turned_sides": ["front"], "single_sided": True}
    capture._save_failed_meta(library, kept.name, meta)
    arrived = threading.Event()

    def pause(folder, target, batch, *args, stop_event, **kwargs):
        assert (folder, target, batch) == (kept, library, "box02")
        arrived.set()
        assert stop_event.wait(10)
        raise capture.ReviewStopped("Stopped before adding cards.")

    monkeypatch.setattr(capture, "import_folder", pause)
    options = {"name": kept.name}
    assert call(server + "/api/failed_scans/retry", options)[0] == 200
    assert arrived.wait(3)
    try:
        assert call(server + "/api/failed_scans/delete", options)[0] == 409
        assert call(server + "/api/failed_scans/retry", options)[0] == 409
    finally:
        assert call(server + "/api/cancel", {"lane": "scan"})[0] == 200
    assert wait_for_job(server, "scan")["step"] == "stopped"
    assert page.read_bytes() == original and capture._load_failed_meta(library, kept) == meta
    assert call(server + "/api/failed_scans/delete", options)[0] == 200


def wait_until(happened, seconds=10.0):
    for _ in range(int(seconds / 0.02)):
        if happened():
            return
        time.sleep(0.02)
    raise AssertionError("it did not happen")


SCANNING_APP = """
import subprocess, sys
from PIL import Image
from card_grading import app, capture

def feeder(folder, *args, on_process, on_pages, stop_event, **kwargs):
    scanner = subprocess.Popen(["sleep", "30"])
    on_process(scanner)
    print("scanner", scanner.pid, flush=True)
    for number, color in enumerate([(200, 40, 40), (90, 90, 90), (40, 90, 170), (90, 90, 90)], start=1):
        page = Image.new("RGB", (1050, 750), (245, 245, 238))
        page.paste(color, (40, 40, 1010, 710))
        page.save(folder / f"page_{number:04d}.tif")
    on_pages(number)
    stop_event.wait(30)          # the next card, which takes its time
    raise capture.CaptureError("Scan was stopped")

capture.find_scanner = lambda *a, **kw: "epsonds:libusb:001:004"
capture.scan_pages = feeder
nobody = "http://127.0.0.1:9"
app.main(["--library", sys.argv[1], "--port", "0", "--no_browser", "--url", nobody, "--grader-url", nobody])
"""


@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGKILL])   # the Mac app or a container; a power cut
def test_an_app_that_is_ended_during_a_scan_has_its_pages_the_next_time(tmp_path, serve_library, ending):
    library = tmp_path / "library"
    library.mkdir()
    app.save_settings(library, {"auto": False, "notify": False})
    program = subprocess.Popen([sys.executable, "-c", SCANNING_APP, str(library)], stdout=subprocess.PIPE, text=True)
    scanner = None
    try:
        address = re.search(r"http://localhost:\d+", program.stdout.readline())[0]
        assert call(address + "/api/scan", confirmed_load(address, {"batch": "box07"}))[0] == 200
        scanner = int(program.stdout.readline().removeprefix("scanner "))
        wait_until(lambda: call(address + "/api/jobs")[1]["scan"]["done"] == 2)   # (cards)
        assert call(address + "/api/failed_scans")[1] == []
        program.send_signal(ending)
        assert program.wait(10) == (0 if ending == signal.SIGTERM else -ending)
        if ending == signal.SIGTERM:          # a feeder that went on would take in cards that nobody keeps
            wait_until(lambda: subprocess.run(["ps", "-p", str(scanner)], capture_output=True, check=False).returncode)
    finally:
        program.kill()
        program.stdout.close()
        program.wait()
        if scanner:
            subprocess.run(["kill", "-9", str(scanner)], capture_output=True, check=False)

    with serve_library(library, url=NO_READER) as (_, address):
        (saved,) = call(address + "/api/failed_scans")[1]
        assert (saved["batch"], saved["pages"], saved["dpi"]) == ("box07", 4, 300)
        folder = library / capture.FAILED_SCANS_DIR / saved["name"]
        assert capture._load_failed_meta(library, folder)["turned_sides"] == ["front"]
        assert call(address + "/api/failed_scans/retry", {"name": saved["name"]})[0] == 200
        job = wait_for_job(address, "scan")
        assert job["state"] == "done" and job["message"].startswith("2 cards added to box07")
        assert call(address + "/api/failed_scans")[1] == [] and not folder.exists()


def test_a_scan_that_still_runs_is_no_saved_scan(server, library, tmp_path, monkeypatch):
    fed, go = threading.Event(), threading.Event()

    def feeder(folder, *args, **kwargs):
        pages = [folder / "page_0001.tif", folder / "page_0002.tif"]
        for page, color in zip(pages, [(150, 60, 150), (90, 90, 90)], strict=True):
            make_card(color).rotate(90, expand=True).save(page)
        fed.set()
        assert go.wait(10)
        return pages

    monkeypatch.setattr(capture, "find_scanner", lambda: "epsonds:libusb:001:004")
    monkeypatch.setattr(capture, "scan_pages", feeder)
    assert call(server + "/api/scan", confirmed_load(server, {"batch": "box02"}))[0] == 200
    try:
        assert fed.wait(5)
        (folder,) = (library / capture.FAILED_SCANS_DIR).iterdir()
        assert call(server + "/api/failed_scans")[1] == [] and call(server + "/api/state")[1]["failed_scans"] == []
        # another program on the library, such as a second app, leaves it alone too
        other = app.CardApp(library, url=NO_READER)
        for refused in (other.delete_failed_scan, other.retry_failed_scan):
            with pytest.raises(app.ApiError, match="still being scanned"):
                refused({"name": folder.name})
        copies = tmp_path / "copies"
        copies.mkdir()
        backup.back_up(library, copies)
        assert (copies / library.name / "cards.db").is_file()
        assert not (copies / library.name / capture.FAILED_SCANS_DIR).exists()
    finally:
        go.set()
    assert wait_for_job(server, "scan")["message"].startswith("1 card added to box02")
    assert not (library / capture.FAILED_SCANS_DIR).exists() and not (library / capture.FAILED_META_FILE).exists()


def test_a_scan_that_is_in_the_library_is_not_added_a_second_time(server, library, monkeypatch):
    def feeder(folder, *args, **kwargs):
        pages = [folder / f"page_{number:04d}.tif" for number in range(1, 5)]
        for page, color in zip(pages, [(150, 60, 150), (90, 90, 90), (40, 90, 170), (90, 90, 90)], strict=True):
            make_card(color).rotate(90, expand=True).save(page)
        return pages

    monkeypatch.setattr(capture, "find_scanner", lambda: "epsonds:libusb:001:004")
    monkeypatch.setattr(capture, "scan_pages", feeder)
    with monkeypatch.context() as ended:      # the app is ended when the cards are saved, and their pages still there
        ended.setattr(capture, "discard_saved_scan", lambda *_: None)
        assert call(server + "/api/scan", confirmed_load(server, {"batch": "box02"}))[0] == 200
        assert wait_for_job(server, "scan")["message"].startswith("2 cards added to box02")
    cards = [row["card_id"] for row in app.read_catalogue(library)[1]]
    assert cards[-2:] == ["box02-0001", "box02-0002"]
    ((saved,), folder) = call(server + "/api/failed_scans")[1], library / capture.FAILED_SCANS_DIR

    with pytest.raises(SystemExit, match=f"^{capture.ALREADY_ADDED}$"):
        capture.main(["--library", str(library), "--batch", "box02", "--from_folder", str(folder / saved["name"])])
    # (page and app have the cards checked before they are added: nobody is asked about "possible duplicates" here)
    for path, options in (("/api/import", {"batch": "box02", "folder": str(folder / saved["name"])}),
                          ("/api/failed_scans/retry", {"name": saved["name"], "check_before_add": True})):
        assert call(server + path, options)[0] == 200
        job = wait_for_job(server, "scan")
        assert (job["state"], job["message"], job.get("quality_review")) == ("done", capture.ALREADY_ADDED, None)
    assert [row["card_id"] for row in app.read_catalogue(library)[1]] == cards
    assert call(server + "/api/failed_scans")[1] == [] and not folder.exists()


def test_a_saved_scan_can_be_added_again_once_its_cards_were_deleted(server, library, monkeypatch):
    kept = library / capture.FAILED_SCANS_DIR / "box02-20261119-120000-123456"
    kept.mkdir(parents=True)
    make_card((120, 40, 160)).save(kept / "page_0001.tif", dpi=(300, 300))
    monkeypatch.setattr(capture, "discard_saved_scan", lambda *_: None)
    for _ in range(2):
        assert call(server + "/api/failed_scans/retry", {"name": kept.name})[0] == 200
        assert wait_for_job(server, "scan")["message"].startswith("1 card added to box02")
        (card,) = (row["card_id"] for row in app.read_catalogue(library)[1] if row["batch"] == "box02")
        assert call(server + f"/api/card/{card}", method="DELETE")[0] == 200


def test_what_is_left_of_a_scan_that_was_being_removed_is_no_saved_scan(library, tmp_path):
    root = library / capture.FAILED_SCANS_DIR
    for name in (".box01-20261119-120000", "box02-20261119-120500"):
        (root / name).mkdir(parents=True)
        make_card((120, 40, 160)).save(root / name / "page_0003.tif", dpi=(300, 300))
    assert [scan["name"] for scan in app.list_failed_scans(library)] == ["box02-20261119-120500"]
    copies = tmp_path / "copies"
    copies.mkdir()
    backup.back_up(library, copies)
    assert [path.name for path in (copies / library.name / root.name).iterdir()] == ["box02-20261119-120500"]
    # and it goes with the next one
    capture.discard_saved_scan(library, root / "box02-20261119-120500")
    assert not root.exists() and app.list_failed_scans(library) == []


def test_the_cards_that_wait_are_not_looked_for_while_another_job_runs(library, monkeypatch):
    api = app.CardApp(library, url=NO_READER)
    looks, go = [], threading.Event()
    monkeypatch.setattr(api, "_go_on", lambda: looks.append(time.monotonic()))
    api.start("Assess", lambda job: "done" if go.wait(10) else "", writes_catalogue=False)
    api.watch()
    try:
        api._try_again_in(0)                  # a model server that was gone is to be tried again now
        time.sleep(0.3)
        during = len(looks)
        assert during < 5
        go.set()                              # ... which happens as soon as the lane is free
        wait_until(lambda: len(looks) > during)
    finally:
        go.set()
        api.close()


@pytest.mark.parametrize("fault", ["broken", "missing", "zero", "duplicate", "fragment", "metadata", "mixed jpeg"])
def test_interrupted_load_cannot_be_retried_or_discarded(server, library, fault):
    folder = library / capture.FAILED_SCANS_DIR / "Box-20261119-120000"
    folder.mkdir(parents=True)
    first = folder / "page_0001.tif"
    second = folder / "page_0002.tif"
    make_card((120, 40, 160)).save(first, dpi=(300, 300))
    make_card((100, 60, 40)).save(second, dpi=(300, 300))
    if fault == "broken":
        second.write_bytes(second.read_bytes()[:-30])
    elif fault == "missing":
        first.unlink()
    elif fault == "zero":
        first.rename(folder / "page_0.tif")
    elif fault == "duplicate":
        shutil.copyfile(first, folder / "page_1.tiff")
    elif fault == "fragment":
        (folder / "unidentified.part").write_bytes(b"fragment")
    elif fault == "metadata":
        (library / capture.FAILED_META_FILE).write_bytes(b"{")
    else:
        make_card((120, 40, 160)).save(folder / "page_0001.jpg")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    saved, = call(server + "/api/failed_scans")[1]
    assert "revision" not in saved
    assert any(saved.get(key) for key in ("incomplete", "missing", "unassigned", "review_required"))
    for action in ("retry", "delete"):
        assert call(server + "/api/failed_scans/" + action, {"name": folder.name})[0] == 409
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert not (library / "originals/set-aside").exists()


def test_saved_scan_decisions_track_bytes_and_set_aside_keeps_an_original(server, library):
    folder = library / capture.FAILED_SCANS_DIR / "Box-20261119-120000"
    folder.mkdir(parents=True)
    first = folder / "page_0001.tif"
    make_card((120, 40, 160)).save(first, dpi=(300, 300))
    capture._save_failed_meta(library, folder.name, {"dpi": 300})
    initial, = call(server + "/api/failed_scans")[1]
    assert re.fullmatch("[a-f0-9]{64}", initial["revision"])
    make_card((100, 40, 160)).save(first, dpi=(300, 300))
    original = first.read_bytes()
    for action in ("retry", "delete"):
        assert call(server + "/api/failed_scans/" + action, initial)[0] == 409
        assert first.read_bytes() == original
    current, = call(server + "/api/failed_scans")[1]
    assert current["revision"] != initial["revision"]
    assert call(server + "/api/failed_scans/delete", current)[0] == 200
    assert call(server + "/api/failed_scans")[1] == [] and not folder.exists()
    aside, = (library / "originals/set-aside").iterdir()
    assert (aside / "pages" / first.name).read_bytes() == original
    assert json.loads((aside / "recovery.json").read_text()) == {
        "version": 1, "settings": {"dpi": 300}, "name": folder.name, "revision": current["revision"]}
    retained, = call(server + "/api/state")[1]["set_aside_scans"]
    assert retained == {"name": folder.name, "pages": 1, "revision": current["revision"], "id": aside.name}
    restore = server + "/api/failed_scans/restore"
    assert call(restore, retained | {"revision": initial["revision"]})[0] == 409
    assert call(restore, retained | {"id": "../images"})[0] == 409
    folder.mkdir()
    assert call(restore, retained)[0] == 409
    folder.rmdir()
    assert call(restore, retained) == (200, {"restored": folder.name})
    assert call(restore, retained)[0] == 409
    assert call(server + "/api/failed_scans")[1] == [current]
    assert call(server + "/api/state")[1]["set_aside_scans"] == []
    assert first.read_bytes() == original


def test_saved_retry_detects_replaced_page_after_reservation(server, library, monkeypatch):
    folder = library / capture.FAILED_SCANS_DIR / "Box-20261119-120000"
    folder.mkdir(parents=True)
    page = folder / "page_0001.tif"
    make_card((120, 40, 160)).save(page, dpi=(300, 300))
    initial, = call(server + "/api/failed_scans")[1]
    archive = capture.scanner_evidence.archive

    def substitute(*args, **kwargs):
        make_card((60, 80, 170)).save(page, dpi=(300, 300))
        return archive(*args, **kwargs)

    monkeypatch.setattr(capture.scanner_evidence, "archive", substitute)
    before = app.read_catalogue(library)
    assert call(server + "/api/failed_scans/retry", initial)[0] == 200
    job = wait_for_job(server, "scan")
    assert job["state"] == "failed" and "selected pages changed" in job["message"]
    assert page.exists() and app.read_catalogue(library) == before
    assert not list((library / "originals/loads").glob("*/manifest.json"))


def test_failed_scans_list_retry_and_delete(server, library):
    kept = library / capture.FAILED_SCANS_DIR / "box02-20261119-120000"
    kept.mkdir(parents=True)
    make_card((120, 40, 160)).save(kept / "page_0001.tif", dpi=(300, 300))
    make_card((90, 90, 90)).save(kept / "page_0002.tif", dpi=(300, 300))
    capture._save_failed_meta(library, kept.name, {"dpi": 300, "turned_sides": ["front"], "single_sided": False})

    extra = library / capture.FAILED_SCANS_DIR / "box03-20261119-120500"
    extra.mkdir(parents=True)
    make_card((40, 120, 160)).save(extra / "page_0001.tif", dpi=(300, 300))

    for newer, older in ((extra, kept), (kept, extra)):
        for folder, day in ((older, 1), (newer, 2)):
            os.utime(folder, (day * 86400,) * 2)
        status, listed = call(server + "/api/failed_scans")
        assert status == 200 and [item["name"] for item in listed] == [newer.name, older.name]
    assert call(server + "/api/failed_scans/delete", {"name": "../images"})[0] == 400

    status, deleted = call(server + "/api/failed_scans/delete", {"name": extra.name})
    assert status == 200 and deleted == {"deleted": extra.name} and not extra.exists()

    status, _ = call(server + "/api/failed_scans/retry", {"name": kept.name})
    assert status == 200
    job = wait_for_job(server, "scan")
    assert job["state"] == "done" and "1 card added to box02" in job["message"]
    assert not kept.exists()
    assert call(server + "/api/failed_scans")[1] == []


def test_update_card_looks_up_local_price_db(server, library):
    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64"])
    status, card = call(server + "/api/card/box01-0001", {
        "year": "1981", "brand": "Fleer", "card_number": "57", "player": "Nolan Ryan",
    })
    assert status == 200
    assert (card["price_ungraded"], card["price_psa9"], card["price_psa10"]) == ("12.00", "50.00", "363.64")


def test_reader_receives_the_original_jpeg_when_the_scan_fits(server, library):
    relative = "images/box01/box01-0001_front.jpg"
    url = server + "/image/" + relative
    original = (library / relative).read_bytes()
    with urllib.request.urlopen(url) as response:
        source_tag = response.headers["ETag"]
        assert response.read() == original
    for width in (750, 1600):
        with urllib.request.urlopen(f"{url}?w={width}") as response:
            assert response.headers["ETag"] == source_tag
            assert response.read() == original
    with urllib.request.urlopen(url + "?w=360") as response:
        assert response.headers["ETag"] != source_tag
        assert Image.open(response).size == (360, 504)
    # A tall scan must still respect the maximum height.
    Image.new("RGB", (100, 600)).save(library / relative)
    with urllib.request.urlopen(url + "?w=100") as response:
        assert Image.open(response).size == (50, 300)


def test_image_etag_304_not_modified(server):
    url = server + "/image/images/box01/box01-0001_front.jpg?w=120"
    with urllib.request.urlopen(url) as response:
        etag = response.headers.get("ETag")
        assert response.status == 200 and etag
    request = urllib.request.Request(url, headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(request)
    assert exc.value.code == 304


def test_writer_conflict_returns_409(server, monkeypatch):
    started, go_on = threading.Event(), threading.Event()

    def slow_price(*args, **kwargs):
        started.set()
        go_on.wait(5)
        return 0, 0

    monkeypatch.setattr(app.prices, "price_library", slow_price)
    assert call(server + "/api/prices", {})[0] == 200
    assert started.wait(5)
    assert call(server + "/api/card/box01-0001", {"note": "blocked"})[0] == 409
    assert call(server + "/api/card/box01-0001/measure", {})[0] == 409
    assert call(server + "/api/card/box01-0001", method="DELETE")[0] == 409
    go_on.set()
    assert wait_for_job(server)["state"] == "done"


def test_assess_is_cancellable_and_supports_batch_scope(server, library, tmp_path):
    extra = tmp_path / "box02_scans"
    extra.mkdir()
    make_card((100, 120, 40)).save(extra / "card1.jpg", dpi=(300, 300))
    capture.import_folder(extra, library, "box02", single_sided=True)

    status, _ = call(server + "/api/assess", {"batch": "box02", "redo": True})
    assert status == 200
    job = wait_for_job(server)
    assert job["state"] == "done" and "1 of 1 card" in job["message"]
    _, rows = app.read_catalogue(library)
    by_batch = {row["batch"]: row["centering_worst"] for row in rows}
    assert by_batch["box02"] and not by_batch["box01"]


def _web_ui_source() -> str:
    """All web UI assets (HTML, CSS, and split JS modules) concatenated for contract checks."""
    root = app.STATIC_DIR
    parts = [p.read_text(encoding="utf-8") for p in sorted(root.rglob("*"))
             if p.suffix in {".js", ".ts", ".html", ".css", ".svg"}]
    return "\n".join(parts)


def test_index_html_api_and_field_contract():
    html = _web_ui_source()
    fields = set(re.findall(r'data-field="([^"]+)"', html))
    assert fields and fields <= set(app.EDITABLE_FIELDS)
    assert "/api/train" not in html
    assert "grade_estimate" not in html
    assert "tensorflow" not in html.lower()
    # Every static /api/... endpoint referenced in the web UI must be registered in app*.py
    static_endpoints = set(re.findall(r'["\'](/api/[a-z_/]+)["\']', html))
    app_source = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(app.INDEX_FILE.parent.parent.glob("app*.py"))
    )
    for endpoint in static_endpoints:
        assert endpoint in app_source, f"{endpoint} referenced in web UI but missing from app*.py"
    # nothing of the grades and scores that were not measured is shown, nor asked for
    for gone in ("ai_inspect", "/api/ai/", "/api/embeddings", "surface_sweep", "surface_relief", "/image/heatmap",
                 "opportunity", "scarcity_tags", "variation_hint", "upside_grade", "ev_net", "grade_probs"):
        assert gone not in html, gone


def test_static_assets_and_traversal_guard(server):
    types = {".css": "text/css", ".svg": "image/svg+xml", ".js": "application/javascript"}
    with urllib.request.urlopen(server + "/") as page:
        html = page.read().decode()
        assert "data-revision" not in html
        assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert sorted(Path(asset).suffix for asset in assets) == sorted(types)
    for asset in assets:
        mime = types[Path(asset).suffix]
        req = urllib.request.Request(server + asset)
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            assert mime in resp.headers.get("Content-Type", "")
            data = resp.read()
            assert len(data) > 100
            if asset != "/static/cards.svg":
                assert asset == f"/static/app.{hashlib.sha256(data).hexdigest()[:16]}{Path(asset).suffix}"
    for name in ("../app.py", "%2e%2e/app.py", "js/core.js", "js/progress.ts", "app.js", "styles.css",
                 "js/recovery.js", "precision.css", "js/severity.js",
                 "compiled/manifest.json", "compiled/app.css.gz", "app.0000000000000000.js", "cards.svg/.."):
        assert call(server + "/static/" + name)[0] == 404


def test_web_assets_revalidate_and_negotiate_compression(server):
    with urllib.request.urlopen(server + "/") as response:
        paths = re.findall(r'(?:src|href)="(/static/[^"]+)"', response.read().decode())
    with urllib.request.urlopen(server + next(p for p in paths if p.endswith(".js"))) as response:
        lazy = re.findall(r"/static/[a-z-]+\.[a-f0-9]{16}\.js", response.read().decode())
        assert any(path.startswith("/static/guide-worker.") for path in lazy)
    for path in ["/", *paths, *lazy]:
        url = server + path
        immutable = path.endswith((".js", ".css"))
        cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept-Encoding": "gzip;q=0"})) as plain:
            body = plain.read()
            tag = plain.headers["ETag"]
            assert tag == f'W/"{hashlib.sha256(body).hexdigest()}"'
            assert plain.headers["Cache-Control"] == cache
            assert "Content-Encoding" not in plain.headers
        headers = {"Accept-Encoding": "br;q=0.4, GZip; q=0.8"}
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as encoded:
            packed = encoded.read()
            assert int(encoded.headers["Content-Length"]) == len(packed)
            assert encoded.headers["ETag"] == tag and encoded.headers["Cache-Control"] == cache
            if path.endswith(".svg"):
                assert packed == body and "Content-Encoding" not in encoded.headers
            else:
                assert encoded.headers["Content-Encoding"] == "gzip"
                assert encoded.headers["Vary"] == "Accept-Encoding"
                assert gzip.decompress(packed) == body and len(packed) < len(body)
        if not path.endswith(".svg"):
            filename = re.sub(r"\.[a-f0-9]{16}\.", ".", Path(path).name) if immutable else "index.html"
            for offered in ("br", "gzip, br", "Br;q=1, gzip;q=0.2"):
                req = urllib.request.Request(url, headers={"Accept-Encoding": offered})
                with urllib.request.urlopen(req) as encoded:
                    assert encoded.headers["Content-Encoding"] == "br" and encoded.headers["ETag"] == tag
                    assert encoded.headers["Vary"] == "Accept-Encoding"
                    assert encoded.read() == (app.STATIC_DIR / "compiled" / (filename + ".br")).read_bytes()
        headers["If-None-Match"] = f'"old", {tag.removeprefix("W/")}'
        with pytest.raises(urllib.error.HTTPError) as unchanged:
            urllib.request.urlopen(urllib.request.Request(url, headers=headers))
        with unchanged.value as response:
            assert response.code == 304 and response.read() == b""
            assert response.headers["ETag"] == tag and response.headers["Cache-Control"] == cache
            if not path.endswith(".svg"):
                assert response.headers["Vary"] == "Accept-Encoding"


def _load_page(js_runtime, server, tmp_path, *flags):
    """What comes of loading the page's scripts against the state of ``server`` (see page_harness.js)."""
    return _run_page(js_runtime, tmp_path, call(server + "/api/state")[1], *flags)


def _run_page(js_runtime, tmp_path, state, *flags):
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(state))
    done = subprocess.run(
        [js_runtime, Path(__file__).with_name("page_harness.js"), app.STATIC_DIR, state_file, *flags],
        capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr or done.stdout
    return json.loads(done.stdout)


def test_local_reader_selects_cards_before_reading_and_keeps_the_box(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--local-reader")
    assert report["errors"] == []
    assert report["localReader"] == {
        "box": {"batch": "A", "targets": [{"card_id": "local-1", "version": "v1"},
                                         {"card_id": "local-3", "version": "v3"}]},
        "stop": {"lane": "work", "number": 31}, "localOnly": True, "failedReceipts": 6, "limit": 500,
    }


def test_the_page_loads_and_shows_the_cards(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path)
    assert report["errors"] == [], "\n".join(report["errors"])
    assert report["scripts"] == ["app.js"]
    # nothing went wrong on the way (an error while the page fills is shown as a toast), and a tab is open
    assert report["toast"] == ""
    assert report["cards"] == 3 and report["tiles"] == 3
    assert report["shown"] == ["home"]


def test_progress_display_uses_server_job_fields(js_runtime, server, tmp_path):
    state = call(server + "/api/state")[1]
    job = app.Job("Scan", True, lane=app.SCAN_LANE, kind="scan")
    job.at("scan")
    samples = [job.as_dict()]
    job.at("scan", 1)
    samples.append(job.as_dict())
    work = app.Job("Grade", True)
    work.say("Reading 3 of 10\nMore details")
    samples.append(work.as_dict())
    work.at(app.STEP_GRADE, 4, 12)
    samples.append(work.as_dict())
    state["progressSamples"] = samples
    state["queue"].update(waiting={app.STEP_GRADE: 0, app.STEP_READ: 2},
                          blocked=[{"step": app.STEP_GRADE}, {"step": app.STEP_READ}])
    result = _run_page(js_runtime, tmp_path, state, "--progress")
    assert result["progress"] == [["Starting the feeder …", None], ["1 card through the feeder so far", None],
                                  ["Reading 3 of 10", [3, 10]], ["AI grading 4 of 12", [4, 12]]]
    assert result["blocked"] == ["card reader"]


def test_gallery_and_home_keep_scan_sides_with_their_own_copy(js_runtime, server, tmp_path):
    data = _load_page(js_runtime, server, tmp_path, "--sides")["sides"]
    assert data["count"] == 3 and data["empty"]
    assert data["backs"] == ["/image/images/box01/box01-0001_back.jpg", "/image/images/box01/box01-0003_back.jpg"]
    assert data["filtered"] == ["box01-0002"]
    assert data["front"] == ["/image/images/box01/box01-0002_front.jpg"]
    assert data["retained"] == ["missingback", "box01", "true"]
    assert data["restored"] == [3, True]
    assert data["single"] == data["backOnly"] == ["IMG", True]
    assert data["flipped"] and not (data["other"] or data["replaced"] or data["switched"])


def test_browse_large_collection_and_scope_older_measurements(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--browse")
    assert report["errors"] == []
    result = report["browse"]
    assert result["revalidation"] == [["", 1, False], ["a", 1, False], ["a", 2, False], ["", 3, False]]
    assert result["order"] == ["1975", "1981", "1968"]
    assert result["filter"] == ["1975 O-Pee-Chee"]
    assert result["missing"] == "#58A  Nolan Ryan" and result["noExport"]
    assert result["guide"] == {
        "makers": ["Topps USFL", "SPx (SPX1-SPX50)", "Be a Player", "Bowman's Best", "NBA Hoops"],
        "titles": ["1979–80 O-Pee-Chee Hockey", "1979–80 Topps Hockey"],
        "baseball": ["1979 Topps Baseball", "1981 Topps Baseball"],
        "both": ["1.99", "3.25"], "issuer": ["1.99"], "one": ["3.25"],
        "panel": "34-174-139", "region": "M67", "ambiguous": 0, "partial": 0,
        "aliases": [["M67"], ["M67"], ["W67"], ["W67", "67W"], ["W67"]],
        "plain": ["O-PEE-CHEE HOCKEY"],
        "updates": [["27"], ["U-27"], ["U-27"], ["U-1"], ["SPX1"], []],
        "decimals": [["305.3"], []],
        "triples": [["136A", "136B", "136C"], ["136C"], ["136C"]],
        "quotes": [["$0.20", "NM ask"], ["$8.00"], ["—"]],
        "pairs": [["57A", "57B", "57"], ["57B"], ["57B"], []],
    }
    assert result["first"] == [48, 52, False] and result["more"] == [52, 52, True]
    assert result["last"] == ["item-51"]
    assert result["collapsed"] == ["52 cards", 0] and result["preview"] == 6
    assert result["idle"] == [0, "52 cards waiting for AI grading."]
    assert "failed" in result["failed"]
    assert result["scoped"] == "9 cards have older measurements."
    assert result["request"] == {"scope": "stale", "batch": "box"} and result["noOlder"]


def test_another_library_with_the_same_cards_rejects_an_old_edit_before_dispatch(library, serve_library, tmp_path):
    other = shutil.copytree(library, tmp_path / "new" / "library")
    with serve_library(library, url=NO_READER) as (_, first), serve_library(other, url=NO_READER) as (_, second):
        old = call(first + "/api/state")[1]
        current = call(second + "/api/state")[1]
        assert old["cards"][0]["edit_version"] == current["cards"][0]["edit_version"]
        headers = {"X-Card-Library": old["home"]["source"]["key"]}
        edit = {"note": "My copy", "_version": old["cards"][0]["edit_version"]}
        url = "/api/card/" + old["cards"][0]["card_id"]
        assert call(first + url, edit, headers)[0] == 200
        for path, body, method in [(url, edit, "POST"), (url, None, "DELETE"),
                                   ("/api/prices", {"redo": True}, "POST"), ("/api/jobs", None, "GET")]:
            status, result = call(second + path, body, headers, method)
            assert status == 409 and result["library_changed"]
        assert call(second + "/api/state")[1]["cards"] == current["cards"]
        assert call(second + "/api/jobs")[1]["work"] is None


def test_bulk_actions_reject_wrong_library_incomplete_or_stale_selection_before_any_write(server, library):
    state = call(server + "/api/state")[1]
    versions = {card["card_id"]: card["edit_version"] for card in state["cards"]}
    ids = list(versions)
    request = {"card_ids": ids, "_versions": versions, "library_key": state["home"]["source"]["key"]}
    assert call(server + "/api/cards/delete", request | {"library_key": "another"})[0] == 409
    for bad in ({}, {ids[0]: "missing"}, versions | {ids[1]: None}):
        assert call(server + "/api/cards/delete", request | {"_versions": bad})[0] == 400
    assert call(server + "/api/card/" + ids[-1], {"value": "42"})[0] == 200
    assert call(server + "/api/cards/delete", request)[0] == 409
    assert call(server + "/api/duplicates/confirm", request | {"duplicate": "copy"})[0] == 409
    current = call(server + "/api/state")[1]
    assert len(current["cards"]) == len(ids) and float(current["cards"][-1]["value"]) == 42
    for card in current["cards"]:
        assert (library / card["front_file"]).exists() and (library / card["back_file"]).exists()


def test_bulk_delete_freezes_selection_and_refreshes_after_conflict(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--bulk")
    assert not report["errors"]
    outcome = report["bulk"]
    assert outcome["indexed"] and outcome["removed"]
    assert outcome["stale"] and outcome["conflict"] and outcome["verified"] and outcome["success"]
    assert outcome["legacy"] == 0 and len(outcome["calls"]) == 2


def test_idle_edits_and_acknowledged_triage_recover_after_failed_refresh(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--sync")
    assert not report["errors"]
    result = report["sync"]
    assert result["external"] and result["advance"] and result["pending"] and result["recovered"]
    assert result["table"] and result["writes"] == 2
    assert result["destination"] and result["held"] and result["reconnected"]
    assert result["locked"] and result["stayed"] and result["sameVisit"]
    assert result["repeatsBlocked"] and result["gradeBlocked"]


def test_web_workspace_keeps_step_and_confirms_only_the_four_fields(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--workspace")
    assert not report["errors"]
    result = report["workspace"]
    assert result["matches"] == result["confirmed"] == 1 and result["typingSafe"]
    assert result["draft"] and result["draftCleared"]
    assert result["conflictSafe"] and result["decision"]["checked_pair"] is True
    assert result["decision"]["version"] == "photo-revision"
    assert result["decision"]["action"] == "confirm"
    assert result["decision"]["fields"] == dict(year="1971", brand="TOPPS", card_number="72",
                                                player="STRIKEOUT LEADERS")
    for key in ("scan", "photo", "folder"):
        assert result[key]["rescan_step"] == "one-use"
        assert result[key]["rescan_target"] == result["decision"]["card_id"]
    assert result["scan"]["resolution"] == 600
    assert result["scan"]["second_look"] and not result["scan"]["single_sided"]
    assert result["scan"]["check_before_add"]


def test_guided_cleanup_stays_on_one_copy_and_resumes_skipped_work(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--cleanup")
    assert not report["errors"], report["errors"]
    result = report["cleanup"]
    assert result["actions"] == [dict(action="start", version="first"), dict(action="skip", version="started"),
                                 dict(action="revisit", version="saved")]
    assert result["protected"] and result["returned"]
    assert result["clue"] == "1971 Topps #54A · N.L. RBI Leaders"
    assert result["saved"] == "box01-0002" and result["revisited"] == "box01-0001"


def test_web_checks_before_saving_and_opens_the_right_review(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--collection")
    assert not report["errors"], report["errors"]
    result = report["collection"]
    assert result["lastVisit"] == "Since your last visit · 2 captures saved · 1 change"
    assert result["rescanVisit"] == "Since your last visit · 1 capture saved"
    assert result["sameSession"] == result["lastVisit"] and result["newSource"] == result["newPosition"] == ""
    assert result["resume"] == ["review", "box01-0002"]
    assert result["bookmark"] and result["rescanPhoto"] and result["session"] == "session"
    assert result["filtered"] == [["box01-0002"], ["box01-0003"]]
    assert result["currentFaces"]
    assert result["preview"] and result["manualCheck"] and result["undo"]
    assert result["dismissedQuality"] and result["reminderRestored"]
    assert result["paused"] and result["choices"] == [{"token": "one", "action": "keep"}]
    assert result["flagged"] and result["checks"] == 1 and result["uploads"] == 1
    assert result["replaced"] and result["reset"]


def test_http_recovery_and_activity_receipts(server):
    original = call(server + "/api/state")[1]
    card = original["cards"][0]
    cid, version = card["card_id"], card["edit_version"]
    url = server + "/api/card/" + cid
    saved = call(url, {"value": "4.21", "_version": version})[1]
    assert saved["edit_version"] != version
    assert call(url + "/swap", {"_version": version})[0] == 409
    assert call(url + "/rotate", {"_version": version, "side": "front", "degrees": 90})[0] == 409
    assert call(url + "/delete", {"_version": version})[0] == 409
    change = call(server + "/api/activity?id=" + saved["activity_id"])[1]
    assert change["cards"][0]["card_id"] == cid
    assert any(c["field"] == "value" and c["after"] == "4.21" for c in change["cards"][0]["changes"])
    deleted = call(url + "/delete", {"_version": saved["edit_version"]})[1]
    history = call(server + "/api/activity?deleted=1")[1]["items"]
    assert [h["id"] for h in history] == [deleted["activity_id"]]
    assert call(server + "/api/activity/undo", {"id": saved["activity_id"]})[0] == 409
    for key in (deleted, saved):
        assert call(server + "/api/activity/undo", {"id": key["activity_id"]})[0] == 200
    assert not call(server + "/api/activity?deleted=1")[1]["items"]
    state = call(server + "/api/state")[1]
    assert state["cards"][0]["edit_version"] == version
    assert state["activity"]["edits"] == 4 and state["activity"]["added"] == 0
    assert len(call(server + "/api/activity?card_id=" + cid)[1]["items"]) == 4
    assert state["home"]["boxes"] == original["home"]["boxes"]


def test_grading_desk_keeps_each_measurement_with_its_face(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--desk")
    assert not report["errors"]
    desk = report["desk"]
    assert desk["coverage"] == ["4/4 front · 0/4 back", "Check tips", "0/4 back"]
    assert desk["front"] == [["front", "back"], "Front corners", "Saved · 4 of 4 measured"]
    assert desk["back"] == [["front", "back"], True, "Back corners", "Saved · 0 of 4 measured", True]
    assert desk["single"] == ["back"] and desk["surface"] == "front"
    assert desk["limiting"] == dict(side="back", available=True, limit=8, limitSide="back")
    assert desk["locations"] == [None, {"side": "back", "code": "tr"}, None, None, None]
    assert desk["tipLabels"] == ["This scan 2/4 · Saved result 4/4 · 300 dpi", "This back scan · 0 of 4 measured"]
    assert "Back · limit 8" in desk["measured"] and "Max wear 0.25 mm" in desk["measured"]
    assert "Limit 8" in desk["unknown"] and "Back · limit" not in desk["unknown"] and "mm" not in desk["unknown"]
    assert "Your grade" not in desk["staleOwner"] and "AI estimate 7" in desk["staleOwner"]
    assert "Your grade" in desk["owner"] and "AI estimate 7" in desk["owner"]
    held, limit = desk["held"]
    assert "Check the scan pair" in held and "Your grade" not in held and "$" not in held and limit is None
    assert desk["miscut"] == ["card", None]
    assert desk["missing"] == [["front"], False, "DIV"]
    assert desk["backOnly"] == [["back"], "card", False]
    assert desk["empty"] == ["No scan available", 0, True, 0, "card"]


@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_card_review_distinguishes_grade_sources_and_ignores_a_late_scan(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--review")
    assert not report["errors"]
    review = report["review"]
    assert "Scan limit" in review["limit"] and "AI estimate" not in review["limit"]
    assert "AI estimate" in review["estimate"] and "7–9" in review["estimate"] and "86%" in review["estimate"]
    assert "Saved estimate 8 · Mean 8.07" in review["archive"] and "probabilities weren’t saved" in review["archive"]
    assert "If grade 4 $12.00" in review["comparison"] and "Grading fee $25.00" in review["comparison"]
    assert "After fee −$13.00" in review["comparison"] and "Gain vs. raw −$17.25" in review["comparison"]
    assert "If PSA 4 $12.00" in review["quickPrice"] and "vs. raw −$17.25" in review["quickPrice"]
    assert "Break-even sale $29.25" in review["unpriced"] and "If grade" not in review["unpriced"]
    assert review["marks"] == "13%"
    assert "3 of 4 front corners" in review["coverage"] and "used 2 of 4" in review["coverage"]
    assert "Measure scans" in review["coverage"] and "saved limit" not in review["coverage"]
    assert review["sameBack"] == ""
    assert "Front centering" in review["evidence"] and "Condition" in review["evidence"]
    assert "Would another scan help?" in review["evidence"] and "Legacy limit" in review["legacy"]
    assert review["areas"] == [["centering", "all", "front"], ["findings", "corners", "back"]]
    assert "Check pair" in review["verify"] and "Compare both faces" in review["verify"] and review["hiddenAI"]
    fallback, prediction, high = review["quotes"]
    assert "AI estimate" not in fallback and "AI estimate" in prediction
    assert "Above limit" in high and "179.99" in high and "hypothetical" in high
    assert "154.00" not in high and "net" not in high
    assert "179.99" in review["possible"] and "154.00" in review["possible"] and "hypothetical" in review["possible"]
    assert "Long shot" not in high and not review["aboveHighlighted"]
    assert review["saving"] and review["stayed"] and review["canClose"]
    assert review["side"] == "front" and review["photo"].endswith("&sha256=" + "d" * 64)
    saved, cleared = review["posts"]
    assert saved == dict(side="front", image_sha256="d" * 64, revision="", finding_id="a" * 24, decision="print")
    assert cleared == saved | {"decision": "", "revision": "saved"}
    assert "Printed detail" in review["saved"]
    assert "supports up to 6" in review["saved"] and "saved limit is 8" in review["saved"]
    assert "Measure scans" in review["saved"]
    assert "Printed detail" not in review["cleared"] and "Limits grade" in review["cleared"] and review["closed"]


def test_protected_card_import_and_review_controls(js_runtime, server, tmp_path):
    state = call(server + "/api/state")[1]
    state["cards"][0].update(protection="detected", front_original="front.tif", back_original="back.tif",
                             review_summary={"source": "none", "grade": None}, grade_review={"action": "inspect"})
    report = _run_page(js_runtime, tmp_path, state, "--protection")
    assert not report["errors"]
    result = report["protection"]
    assert result["tiles"] == 1 and result["paused"] and result["loose"]
    assert "Automatic grading paused" in result["summary"] and "Original back" in result["summary"]
    assert "Review identity" in result["summary"]
    assert result["correction"] == "Confirm loose card"
    assert result["held"] and result["hidden"] and result["reset"]
    assert result["auto"] == "Automatically identify and price cards" and result["graderIgnored"]
    assert result["regularAuto"] == "Automatically identify and grade cards"
    assert result["posts"] == [{"url": route, "protected": True, "second": False}
                               for route in ("/api/upload/v1", "/api/import/v1")]


def test_prepared_rescan_applies_to_one_box_source_and_capture(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--rescan")
    assert not report["errors"]
    rescan = report["rescan"]
    assert rescan["prepared"] == ["600", False, True, False]
    assert rescan["request"]["resolution"] == 600 and rescan["request"]["second_look"]
    assert rescan["waiting"] == rescan["afterFailure"] == rescan["prepared"]
    assert rescan["firstAttempt"] == rescan["request"]
    assert rescan["afterRecovery"] == rescan["afterScan"]
    card = call(server + "/api/state")[1]["cards"][0]
    assert rescan["request"]["rescan_target"] == card["card_id"]
    assert rescan["request"]["rescan_stamp"] == card["scanned_at"]
    assert all(rescan["locked"]) and rescan["extraBlocked"] and rescan["completed"]
    assert rescan["retryTarget"] == card["card_id"]
    upload, retry = rescan["photos"]
    assert upload == retry and len(upload["cards"]) == 1
    for body in (rescan["folder"], upload):
        assert body["second_look"] and body["rescan_target"] == card["card_id"]
        assert body["rescan_stamp"] == card["scanned_at"]
    assert not rescan["request"]["single_sided"] and rescan["saved"] == "300"
    ordinary = ["300", True, False, False]
    assert rescan["afterScan"] == rescan["afterSwitch"] == rescan["afterBox"] == ordinary
    assert rescan["controlsRestored"]
    assert rescan["photo"] == ["300", True, False, True] and rescan["promptHidden"]


def test_web_rescan_center_records_pull_and_only_previews_older_cards(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--center")
    assert not report["errors"]
    assert report["center"]["faces"] == ["Scan limit 7 · 2/4 front corners", "Scan limit 7 · 0/4 back corners"]
    result = report["center"]
    card = call(server + "/api/state")[1]["cards"][0]
    assert result["turn"] and result["alignment"].endswith(f"card_id=again&target_id={card['card_id']}")
    assert "/front/tl" in result["corners"][0] and "/front/br" in result["corners"][1]
    assert "/front/tl" in result["reset"][1]
    assert result["measurements"] == 2  # changing the displayed region reuses the two scan readings
    assert result["beforeTurn"][0] in ("Measured", "0.27 mm") and result["beforeTurn"][1] == "Feed edge"
    assert result["afterTurn"] == [result["beforeTurn"][0]] * 2
    assert result["pull"] == {"card_id": card["card_id"], "stamp": card["scanned_at"], "pulled": True}
    assert result["pulled"] and result["preview"] == {"scope": "stale"}
    assert result["inOrder"] and result["synced"]
    assert "Slot 2" in result["waiting"] and "Slot 1" not in result["waiting"]
    state = call(server + "/api/state")[1]
    assert result["sharedPull"] == {
        "action": "pull", "card_id": card["card_id"], "library_key": state["home"]["source"]["key"],
        "_versions": {card["card_id"]: card["edit_version"]}, "kinds": ["rescan", "review"], "version": "current",
    }
    assert "Kept 6 · Proposed 9" in result["review"] and "Missing back corner" in result["review"]
    assert "Apply" not in result["review"] and "Prepare rescan" in result["review"]
    pending, saved, dismissed, undone, protected = result["results"]
    assert pending == saved and "2 → 3/4" in pending["facts"] and pending["more"][0] == "2 corners"
    assert dismissed == undone and undone["label"] == "Discarded measurement"
    assert undone["limits"] == "Scan limit unchanged · 9"
    assert undone["facts"] == "Front 2/4 · Back — · Low confidence" and undone["reason"] == "2 corners"
    assert "Moderate confidence" in undone["more"][1] and protected["facts"] == undone["facts"]


def test_first_card_can_be_paired_and_retried_without_a_scanner(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--first-card")
    assert report["errors"] == [] and report["toast"] == ""
    assert report["shown"] == ["scan"]
    first = report["first"]
    assert (first["source"], first["box"], first["feederDisabled"]) == ("photos", "box01", True)
    assert (first["separate"], first["paired"]) == (2, 1)
    assert first["invalid"] and first["fixed"] == "1981-Fleer"
    assert first["afterFailure"] == 1 and first["afterRetry"] == 0
    assert first["emptyTools"] and first["addFromTools"] == ["scan"]
    attempt, retry = first["posts"]
    assert attempt == retry and attempt["upload_id"] and attempt["preserve_sides"]
    assert attempt["batch"] == "1981-Fleer"
    assert attempt["cards"] == [{"front": "data:image/jpeg;base64,front", "back": "data:image/jpeg;base64,back"}]


def test_card_edits_keep_the_latest_input_and_the_failed_draft(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--edits")
    assert report["errors"] == []
    edits = report["edits"]
    assert edits["inFlight"] == 1
    assert edits["saved"] == edits["visible"] == "12.34"
    assert edits["unsaved"] == edits["retried"] == "42.00"
    assert edits["posts"] == ["24.12", "12.34", "42.00", "42.00"]
    assert edits["afterSlowRefresh"] == "18.00"
    assert edits["versions"] == ["original", "changed"]
    assert edits["conflict"] and edits["confirmed"]


def test_card_search_and_attention_use_the_cards_they_claim(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--library")
    assert report["errors"] == []
    result = report["library"]
    assert result["number"] == ["box01-0001"] and result["suffix"] == ["box01-0003"]
    assert len(result["partial"]) == 3
    assert result["attention"] == ["box01-0001", "box01-0002"]
    assert result["unpriced"] and result["zero"]
    assert result["copies"] == ["box01-0001", "box01-0002"]
    assert result["doubled"] == result["copies"]
    assert result["priceRequests"] == [["/api/prices/box", {"batch": "B", "redo": True}],
                                       ["/api/prices/box", {"batch": "A", "redo": False}]]


def test_check_button_only_posts_inspection_and_blocks_feeding(js_runtime, server, library, tmp_path, monkeypatch):
    from card_grading import calibration

    plugin = tmp_path / "test-plugin.so"
    plugin.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    monkeypatch.setattr(capture, "inspect_scanner", lambda device: {
        "model": "FF-680W", "scanner_id": None, "speeds": ["fast"], "overscan": False,
        "positions": {key: card_driver._position(b"", b"") for key in ("front", "back", "origin")},
        "warning": "",
    })
    device = "epsonds:net:127.0.0.1"
    calibration.inspect_hardware(library, device)
    # A saved A pass loads before scanner discovery. Reconnecting must keep its
    # speed and offer B, even if the first request saw no connected device.
    data = call(server + "/api/calibration")[1]
    stamp = data["inspections"][device]["latest"]["checked_at"]
    session = "a" * 32
    data.update(session=session, sessions=[{"id": session, "started": stamp, "device": device}],
                runs=[{"session": session, "id": "b" * 32, "captured": stamp, "profile": "300-native-fast",
                       "edge": "A", "issues": [], "usable": True, "pages": []}])
    history = tmp_path / "history.json"
    history.write_text(json.dumps(data))
    report = _load_page(js_runtime, server, tmp_path, "--inspection", str(history))
    assert not report["errors"]
    inspection = report["inspection"]
    assert inspection["offline"] and inspection["blocked"]
    assert inspection["posts"] == [["/api/calibration/inspect/v1", {"device": device}]]
    assert inspection["choices"] == ["default", "fast"]
    assert "Fast" in inspection["choice"] and "Edge B" in inspection["choice"]
    assert inspection["progress"] == "One pass at a time"


def test_scanner_check_shows_its_warnings_and_what_changed(js_runtime, server, library, tmp_path, monkeypatch):
    from card_grading import calibration

    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "driver.so")
    card_driver.PLUGIN.touch()
    device = "epsonds:net:127.0.0.1"
    older = {"model": "FF-680W", "scanner_id": "unit1", "speeds": [], "overscan": True, "crop_overscan": False,
             "positions": {key: card_driver._position(b"d-20d030", b"d000") for key in ("front", "back", "origin")},
             "warning": ""}
    facts = {"firmware": "AB1.23", "glass": "No dirt reported", "cleaning": "", "paper_protection": None,
             "life_limits": {"Roller kit": 900}, "replies": {"normal": {}, "maintenance": {}},
             "counters": {"Duplex scans": 100, "One-sided scans": 0, "Paper jams": 2, "Double feeds": 0,
                          "Roller kit": 890}}
    later = {"glass": "Dirt reported", "cleaning": "The scanner sees dirt on its glass.",
             "counters": facts["counters"] | {"Duplex scans": 110, "Paper jams": 3, "Roller kit": 10,
                                              "Cleaning warnings": 1}}

    def shown(report):
        monkeypatch.setattr(capture, "inspect_scanner", lambda _: dict(report))
        calibration.inspect_hardware(library, device)
        history = tmp_path / "history.json"
        history.write_text(json.dumps(call(server + "/api/calibration")[1]))
        page = _load_page(js_runtime, server, tmp_path, "--inspection", str(history))
        assert not page["errors"]
        return " ".join(page["inspection"]["readings"].split())

    text = shown(older)
    assert "Rebuild the card driver and check the scanner again" in text and "Counter" not in text
    text = shown(older | facts)
    assert "Firmware · AB1.23 Glass · No dirt reported Paper protection · Not reported" in text
    assert "Counter Total Duplex scans 100 Paper jams 2 Double feeds 0 Roller kit 890 of 900" in text
    assert "Change" not in text and "Rebuild" not in text and "Front start 0 -20 to 30" in text
    text = shown(older | facts | later)
    assert "Glass · Dirt reported" in text and "The scanner sees dirt on its glass." in text
    assert ("Counter Total Change Duplex scans 110 +10 Paper jams 3 +1 Double feeds 0 0 Roller kit 10 of 900 Reset "
            "Cleaning warnings 1 — Change since the check on") in text


def test_calibration_uses_the_selected_scanner_and_shows_the_measured_gap(
        js_runtime, server, library, tmp_path, monkeypatch):
    from card_grading import calibration

    device = "epsonds:net:127.0.0.1"
    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "driver.so")
    card_driver.PLUGIN.touch()
    monkeypatch.setattr(capture, "inspect_scanner", lambda selected: {
        "model": "FF-680W", "scanner_id": None, "speeds": [], "overscan": selected != device,
        "formats": ["JPEG"], "jpeg_range": [1, 100], "double_feed": ["low", "very-low"],
        "crop_overscan": selected == device, "paper_end": selected != device,
        "positions": {key: card_driver._position(b"", b"") for key in ("front", "back", "origin")}, "warning": "",
    })
    check = calibration.inspect_hardware(library, device)
    calibration.inspect_hardware(library, "epsonds:libusb:001:002")
    data = call(server + "/api/calibration")[1]
    session = "c" * 32
    setup = dict(session=session, profile="300-software-overscan", edge="A", device=device, card_count=1,
                 feed="short", flipped=False)
    pages = [dict(number=n, status="contact", pixels=[1296, 1080], corners=2, tight_mm={"leading": gap})
             for n, gap in ((1, 0.12), (2, 0.0))]
    driver = dict(backend="epsonds-card-v1", mode="software-overscan", overscan_requested=True,
                  verified_window_px=[625, 0, 1296, 1181], pages=[])
    data.update(session=session, sessions=[dict(id=session, started=check["checked_at"], device=device)],
                runs=[dict(**setup, id="d" * 32, captured=check["checked_at"], pages=pages, driver=driver,
                           issues=[], usable=True)])
    history = tmp_path / "borders.json"
    history.write_text(json.dumps(data))
    ui = _load_page(js_runtime, server, tmp_path, "--borders", str(history))
    assert not ui["errors"]
    result = ui["borders"]
    assert result["firstBorder"] and not result["firstEnd"] and result["otherEnd"]
    assert "0.00 mm on page 2" in result["summary"] and "confirmed Extra border" in result["summary"]
    assert result["savedOnly"] and result["attempts"] == 0
    assert result["sensitivity"] == ["default", "low", "very-low"] and result["qualityBlocked"]
    assert result["reset"] and "JPEG 100" in result["optionsLabel"] and "Low sensitivity" in result["optionsLabel"]
    request = setup | {"capture_options": {"detail": True, "double_feed": "low"}}
    assert result["posts"] == [["/api/calibration/v1", request]]


def test_tone_is_a_separate_test_setting_with_a_readable_result(js_runtime, server, library, tmp_path, monkeypatch):
    monkeypatch.setattr(card_driver, "PLUGIN", tmp_path / "driver.so")
    card_driver.PLUGIN.touch()
    data = call(server + "/api/calibration")[1]
    device, session = "epsonds:net:127.0.0.1", "c" * 32
    setup = dict(session=session, profile="300-native", edge="A", device=device, card_count=1, feed="short",
                 flipped=False)
    runs = []
    for run_id, tone, status in (("a" * 32, "standard", "contact"), ("b" * 32, "linear", "clear")):
        options = card_driver.Options(True, "default", tone).fields()
        white = {"white": 0.0004 if tone == "linear" else 0.127, "black": 0.0 if tone == "linear" else 0.0681}
        page = dict(status=status, pixels=[1296, 1080], corners=4, clipped=white)
        transfer = dict(transfer="JPEG", first_bytes_ms=1, received_ms=2)
        driver = dict(backend="epsonds-card-v1", mode="native", overscan_requested=False, verified_dpi=300,
                      verified_color_bits=24, pages=[transfer, transfer], **options)
        run = dict(**setup, **options, id=run_id, captured="2026-12-29T09:00:00-08:00", driver=driver, issues=[],
                   usable=True, pages=[dict(page, number=n) for n in (1, 2)], tone={"clipped": white})
        if tone == "linear":
            driver.update(applied_tone=["red"])
            run["tone"].update(reference="a" * 32, before=runs[0]["tone"]["clipped"], difference=1.2, limit=6.0)
        runs.append(run)
    data.update(session=session, sessions=[dict(id=session, started=runs[0]["captured"], device=device)], runs=runs)
    history = tmp_path / "tone.json"
    history.write_text(json.dumps(data))
    ui = _load_page(js_runtime, server, tmp_path, "--tone", str(history))
    assert not ui["errors"]
    result = ui["tone"]
    linear, standard = result["linear"], result["standard"]
    # The latest pass was linear, so its setting is selected again and only its own passes count.
    assert linear["tone"] == "linear" and "JPEG 100 · Linear tone" in linear["choice"]
    assert "Standard tone first" in linear["hint"] and linear["slot"].endswith("Clear")
    assert "Pure white 12.7% → 0.0% · Pure black 6.8% → 0.0%" in linear["report"]
    assert "keeps the look" in linear["report"] and "1.2 levels" in linear["report"]
    assert "reported back red." in linear["report"] and "Linear JPEG" in linear["report"]
    assert "does not look like" in result["mismatch"] and "14.2 levels" in result["mismatch"]
    assert "keeps the look" not in result["mismatch"]
    assert "Linear" not in standard["choice"] and "Linear" not in standard["hint"]
    assert standard["slot"].endswith("No gap") and "Scanner JPEG" in standard["report"]
    assert "Pure white 12.7% · Pure black 6.8%" in standard["report"] and "look" not in standard["report"]
    options = {"detail": True, "double_feed": "default", "tone": "linear"}
    assert "Linear tone" in result["reviewed"]
    assert result["posts"] == [["/api/calibration/v1", setup | {"edge": "B", "capture_options": options}]]
    curved = confirmed_load(server, setup | {"capture_options": {"tone": "curved"}})
    assert call(server + "/api/calibration", curved)[0] == 400


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_boundary_drawer_aligns_the_loupe_and_ignores_a_late_front(js_runtime, server, library, tmp_path):
    scan = ImageOps.expand(make_card((180, 40, 40)), 14, fill=(198, 207, 215))
    scan.crop((14, 0, scan.width, scan.height)).save(library / "images/box01/box01-0001_back.jpg", quality=95)
    path = "/api/card/box01-0001/boundary?side="
    responses = tmp_path / "boundary.json"
    responses.write_text(json.dumps({side: call(server + path + side)[1] for side in ("front", "back")}))
    report = _load_page(js_runtime, server, tmp_path, "--boundary", str(responses))
    assert not report["errors"]
    view = report["boundary"]
    assert view["requests"] == [path + "front", path + "back"]
    assert view["layers"] == 1 and view["frame"] == "0 0 764 1078"
    assert view["meta"] == "This back scan · 2 of 4 measured · 300 dpi"
    assert view["pins"] == ["boundary-pin unknown", "boundary-pin measured"] * 2
    assert view["brFrame"] == "596 910 168 168" and view["brPins"] == 1


def test_the_page_shows_a_tab_when_the_server_does_not_answer_at_first(js_runtime, server, tmp_path):
    report = _load_page(js_runtime, server, tmp_path, "--fail-first")
    assert report["errors"] == [], "\n".join(report["errors"])
    assert report["offline"] and report["retry"] == "Retry"
    assert report["shown"] == ["scan"]          # (every tab starts hidden: one is shown all the same)
    # ... and once the server answers, the page fills in and opens where it would have
    assert report["reconnected"] and report["cards"] == 3 and report["shownAfter"] == ["home"]


def _encode_card(color):
    buf = io.BytesIO()
    make_card(color).save(buf, "JPEG", quality=92, dpi=(300, 300))
    return base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.mark.parametrize("route", ["/api/import/v1", "/api/upload/v1", "/api/upload/scans/v1"])
def test_protected_routes_require_a_bound_library_and_an_explicit_declaration(server, library, route, tmp_path):
    info = call(server + "/api/ping")[1]
    assert info["protected_cards"] is True and info["protected_routes_v1"] is True
    headers = {"X-Card-Library": info["library_key"]}
    payload = {"protected": True, "batch": "covered"}
    if route == "/api/import/v1":
        folder = tmp_path / "protected"
        folder.mkdir()
        for side in (1, 2):
            make_card((40, 70, 90 + side)).save(folder / f"page_{side:04d}.tif", dpi=(300, 300))
        payload["folder"] = str(folder)
    else:
        payload["cards"] = [{"front": _encode_card((40, 70, 91)), "back": _encode_card((40, 70, 92))}]
        if route == "/api/upload/scans/v1":
            payload.update(scan_pairing="named", upload_id="protected-scans")
    assert call(server + route, payload)[0] == 409
    assert call(server + route, payload | {"library_key": "other"}, headers)[0] == 409
    for wrong in (False, None, "true", 1, []):
        assert call(server + route, payload | {"protected": wrong}, headers)[0] == 400
    assert call(server + route, {k: v for k, v in payload.items() if k != "protected"}, headers)[0] == 400
    assert len(app.read_catalogue(library)[1]) == 3
    assert call(server + route, payload, headers)[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    row, = [r for r in app.read_catalogue(library)[1] if r["batch"] == "covered"]
    assert row["protection"] == "manual" and not row["condition_grade"] and not row["ai_grade"]
    assert all((library / row[side + "_original"]).is_file() for side in ("front", "back"))


@pytest.mark.parametrize("action", ["retry", "delete"])
def test_saved_actions_pin_the_revision_and_retain_both_original_pages(server, library, action):
    info = call(server + "/api/ping")[1]
    assert info["saved_scan_routes_v1"] is True and info["protected_retries"] is True
    headers = {"X-Card-Library": info["library_key"]}
    folder = library / capture.FAILED_SCANS_DIR / "replay-20261119-120000"
    folder.mkdir(parents=True)
    for i in (1, 2):
        make_card((100, 45, i + 80)).save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    capture._save_failed_meta(library, folder.name, {"dpi": 300})
    current, = call(server + "/api/failed_scans")[1]
    payload = {"name": folder.name, "revision": current["revision"]}
    if action == "retry":
        payload["protected"] = True
    pages = {p.name: p.read_bytes() for p in folder.glob("*.tif")}
    route = server + f"/api/failed_scans/{action}/v1"
    assert call(route, payload)[0] == 409
    assert call(route, payload | {"library_key": "other"}, headers)[0] == 409
    assert call(route, {"name": folder.name}, headers)[0] == 409
    for invalid in ("", None, "7", [current["revision"]], "d" * 64):
        assert call(route, payload | {"revision": invalid}, headers)[0] == 409
    assert {p.name: p.read_bytes() for p in folder.glob("*.tif")} == pages
    assert call(route, payload, headers)[0] == 200
    if action == "retry":
        assert wait_for_job(server, "scan")["state"] == "done"
        row, = [r for r in app.read_catalogue(library)[1] if r["batch"] == "replay"]
        assert row["protection"] == "manual" and not row["condition_grade"] and not row["ai_grade"]
        archived = [library / row[side + "_original"] for side in ("front", "back")]
    else:
        aside, = (library / "originals/set-aside").iterdir()
        archived = list((aside / "pages").glob("*.tif"))
    assert {p.name: p.read_bytes() for p in archived} == pages
    assert not folder.exists()
    assert call(route, payload, headers)[0] == 404


def test_remote_scan_sizes_require_valid_calibration_and_untouched_faces(server, library):
    from card_grading import match_evidence

    def mini(dpi):
        buf = io.BytesIO()
        make_card((160, 60, 40), size=(675, 938)).save(buf, "JPEG", dpi=dpi)
        return base64.b64encode(buf.getvalue()).decode()

    face, skew, small = mini((300, 300)), mini((300, 150)), mini((72, 72))
    pair = {"front": face, "back": face}
    payload = {"batch": "remote", "scan_pairing": "named", "upload_id": "folder-test",
               "cards": [pair, pair | {"replacement": True}, {"front": skew, "back": small}]}
    route = server + "/api/upload/scans"
    assert call(server + "/api/upload", payload)[0] == 400
    assert call(route, payload | {"scan_pairing": "bad"})[0] == 400
    assert call(route, payload | {"scan_pairing": "fronts", "single_sided": True})[0] == 400
    assert call(route, payload | {"scan_pairing": "alternating", "cards": [{"front": face}, pair]})[0] == 400
    assert call(route, payload)[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    assert call(route, payload)[1]["already_added"]
    assert call(server + "/api/upload", {"batch": "camera", "cards": [pair]})[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    rows = [r for r in app.read_catalogue(library)[1] if r["batch"] in {"remote", "camera"}]
    assert [r["capture_source"] for r in rows] == ["scanner", "photo", "scanner", "photo"]
    assert [match_evidence.scan_size(library, r) for r in rows] == ["mini", "", "", ""]
    assert not rows[2]["dpi"] and not rows[2]["card_size"]


def test_ping_and_upload_cards(server, library):
    status, ping = call(server + "/api/ping")
    assert status == 200
    assert ping["ok"] is True and ping["app"] == "card-grading" and ping["cards"] == 3 and not ping["auth_required"]
    assert ping["protected_cards"] is True
    assert ping["targeted_rescans"] is True
    assert ping["guided_rescans"] is True
    assert ping["library_key"] == call(server + "/api/state")[1]["home"]["source"]["key"]
    wrong = {"batch": "ios01", "library_key": "previous-library", "cards": [{"front": "ignored"}]}
    assert call(server + "/api/upload", wrong)[0] == 412
    assert call(server + "/api/jobs")[1]["scan"] is None

    # Reject bad uploads cleanly before starting a job
    assert call(server + "/api/upload", {"batch": "box02", "cards": []})[0] == 400
    assert call(server + "/api/upload", {"batch": "box02", "cards": [{"front": "not-base64!!!"}]})[0] == 400

    # Duplex upload (front + back) with data URI prefix
    front_b64 = "data:image/jpeg;base64," + _encode_card((170, 50, 50))
    back_b64 = _encode_card((85, 85, 85))
    status, _ = call(server + "/api/upload", {"batch": "ios01", "library_key": ping["library_key"],
                                               "cards": [{"front": front_b64, "back": back_b64}]})
    assert status == 200
    job = wait_for_job(server, "scan")
    assert job["state"] == "done" and "1 card added to ios01" in job["message"] and job["kind"] == "upload"
    _, rows = app.read_catalogue(library)
    uploaded = [row for row in rows if row["batch"] == "ios01"]
    assert len(uploaded) == 1 and uploaded[0]["front_file"] and uploaded[0]["back_file"]

    # Single-sided upload (front only)
    status, _ = call(server + "/api/upload", {"batch": "ios01", "cards": [{"front": _encode_card((50, 120, 180))}]})
    assert status == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    _, rows = app.read_catalogue(library)
    assert len([row for row in rows if row["batch"] == "ios01"]) == 2


def test_explicit_upload_sides_and_receipt_match_the_saved_cards(server, library, monkeypatch):
    # A feeder can be loaded backwards. A user who reviewed the pairs has the final say.
    monkeypatch.setattr(capture, "backs_first", lambda margins: [margin is not None for margin in margins])
    pair = {"front": _encode_card((190, 50, 60)), "back": _encode_card((60, 80, 150))}
    upload = {"batch": "box01", "upload_id": "first-photos", "preserve_sides": True,
              "cards": [pair, {"front": _encode_card((50, 160, 80))}]}
    assert call(server + "/api/upload", upload)[0] == 200
    job = wait_for_job(server, "scan")
    assert job["state"] == "done"
    assert job["card_ids"] == ["box01-0004", "box01-0005"]
    assert "1 front only" in job["message"]
    first, second = app.read_catalogue(library)[1][-2:]
    assert first["back_file"] and not second["back_file"] and second["front_file"]
    with Image.open(library / first["front_file"]) as front, Image.open(library / first["back_file"]) as back:
        assert front.getpixel((300, 300))[0] > 150 and back.getpixel((300, 300))[2] > 125
    _, receipt = call(server + "/api/upload", upload)
    assert receipt["already_added"] and receipt["card_ids"] == job["card_ids"]
    assert len(app.read_catalogue(library)[1]) == 5

    # An ordinary folder still uses automatic front/back detection and reports just this load.
    status, _ = call(server + "/api/import", {"batch": "box01", "folder": str(library.parent / "scans")})
    assert status == 200
    assert wait_for_job(server, "scan")["card_ids"] == [f"box01-{n:04d}" for n in range(6, 9)]
    with Image.open(library / app.read_catalogue(library)[1][-1]["front_file"]) as front:
        assert front.getpixel((300, 300))[1] < 115


def test_photo_upload_keeps_horizontal_backs_as_previewed(server, library):
    # The same landscape back, photographed edge-to-edge and on a dark table.
    # The phone encoded the second one sideways and set its EXIF orientation.
    back = make_card((50, 80, 160), size=(1050, 750))
    back.paste((200, 50, 40), (60, 60, 240, 220))
    table = Image.new("RGB", (1500, 1200), (20, 20, 20))
    table.paste(back, (225, 225))
    cards = []
    for image, orientation in [(back, 1), (table.transpose(Image.Transpose.ROTATE_90), 6)]:
        buf = io.BytesIO()
        exif = Image.Exif()
        exif[274] = orientation
        image.save(buf, "JPEG", quality=95, dpi=(300, 300), exif=exif)
        cards.append({"front": _encode_card((40, 150, 50)), "back": base64.b64encode(buf.getvalue()).decode()})
    upload = {"batch": "horizontal", "preserve_sides": True, "cards": cards}
    assert call(server + "/api/upload", upload)[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    for card in app.read_catalogue(library)[1][-2:]:
        with Image.open(library / card["back_file"]) as stored:
            assert stored.size == pytest.approx(back.size, abs=8)
            assert stored.getpixel((100, 100))[0] > 150
            assert stored.getpixel((900, 600))[2] > 120


def test_box_and_photo_errors_prevent_an_unusable_upload(server, library):
    for box in ["bad name", "bad..name", "a" * 121]:
        status, body = call(server + "/api/upload", {"batch": box, "cards": [{"front": "AA=="}]})
        assert status == 400 and "box name" in body["error"]
    bad = {"batch": "box01", "cards": [{"front": _encode_card((180, 50, 90)), "back": "AA=="}]}
    status, body = call(server + "/api/upload", bad)
    assert status == 400 and "card 1 back" in body["error"] and "JPG" in body["error"]
    assert len(app.read_catalogue(library)[1]) == 3


def test_optional_bearer_token_protects_lan_server(library, serve_library):
    with serve_library(library, token="secret-123") as (_, base):
        # /api/ping remains reachable for Bonjour discovery and advertises auth_required=True
        status, ping = call(base + "/api/ping")
        assert status == 200 and ping["auth_required"] is True
        # Protected endpoints require Authorization: Bearer <token>
        assert call(base + "/api/state")[0] == 401
        assert call(base + "/api/state", headers={"Authorization": "Bearer wrong"})[0] == 401
        status, state = call(base + "/api/state", headers={"Authorization": "Bearer secret-123"})
        assert status == 200 and len(state["cards"]) == 3
        from urllib.request import Request, urlopen
        req = Request(base + "/api/session", data=b"{}", headers={"Authorization": "Bearer secret-123"})
        with urlopen(req) as response:
            cookie = response.headers["Set-Cookie"]
        assert "HttpOnly" in cookie and "secret-123" not in cookie and "SameSite=Strict" in cookie
        headers = {"Cookie": cookie.split(";")[0]}
        assert call(base + "/api/state", headers=headers)[0] == 200
        with urlopen(Request(base + "/image/" + state["cards"][0]["front_file"], headers=headers)) as image:
            assert image.status == 200 and image.headers["Content-Type"] == "image/jpeg"
        assert call(base + "/api/state", headers={"Cookie": headers["Cookie"] + "x"})[0] == 401


def test_the_token_guards_the_scans_too_and_a_session_ends(library, serve_library, monkeypatch):
    with serve_library(library, token="secret-123") as (_, base):
        scan = "/image/images/box01/box01-0001_front.jpg"

        def status(path, body=None, **headers):
            request = urllib.request.Request(base + path, body, headers)
            try:
                with urllib.request.urlopen(request) as response:
                    return response.status, response.headers.get("Set-Cookie", "").split(";")[0]
            except urllib.error.HTTPError as error:
                return error.code, ""

        assert status(scan)[0] == 401
        assert status("/api/state", Authorization="Bearer secret")[0] == 401    # a part of the token
        assert status("/api/session?token=secret-123", b"{}")[0] == 401         # a link does not open a session
        ok, cookie = status("/api/session", b"{}", Authorization="Bearer secret-123")
        assert ok == 200 and status(scan, Cookie=cookie)[0] == 200
        assert status(scan, Cookie=cookie, Authorization="Bearer wrong")[0] == 401
        assert status(scan, Cookie=cookie, Host=base[7:].replace("127.0.0.1", "localhost"))[0] == 401
        later = time.time() + 8 * 60 * 60 + 1
        monkeypatch.setattr(time, "time", lambda: later)
        assert status(scan, Cookie=cookie)[0] == 401


def test_a_page_of_another_program_on_this_computer_cannot_change_the_library(server):
    for origin in ("http://127.0.0.1:1", "http://localhost:1"):
        assert call(server + "/api/triage", {"card_ids": ["box01-0001"], "triage": "submit"},
                    {"Origin": origin})[0] == 403


def test_triage_bulk_endpoint(server, library, monkeypatch):
    # clean_field validation for triage
    for valid in ("", "evaluate", "submit", "pass", "SUBMIT"):
        assert app.clean_field("triage", valid) == valid.lower()
    # "rescan_600" is no mark any more: the closer-look list is worked out, not ticked off by hand
    for gone in ("invalid_stage", "rescan_600"):
        with pytest.raises(app.ApiError):
            app.clean_field("triage", gone)
    assert call(server + "/api/triage", {"card_ids": ["box01-0001"], "triage": "rescan_600"})[0] == 400
    assert call(server + "/api/card/box01-0001", {"triage": "rescan_600"})[0] == 400
    # ... and a card that bears it from before is sent without it
    columns, rows = app.read_catalogue(library)
    rows[2]["triage"] = "rescan_600"
    app.write_catalogue(library, columns, rows)
    assert [card["triage"] for card in call(server + "/api/state")[1]["cards"]] == ["", "", ""]

    status, state = call(server + "/api/state")
    assert status == 200 and state["cards"][0]["triage"] == ""

    # Single-card triage edit and bulk POST /api/triage
    status, updated = call(server + "/api/card/box01-0001", {"triage": "evaluate"})
    assert status == 200 and updated["triage"] == "evaluate"
    status, bulk = call(server + "/api/triage", {"card_ids": ["box01-0001", "box01-0002"], "triage": "submit"})
    assert status == 200 and bulk == {"changed": 2}
    status, repeat = call(server + "/api/triage", {"card_ids": ["box01-0001"], "triage": "submit"})
    assert status == 200 and repeat == {"changed": 0}
    assert call(server + "/api/triage", {"card_ids": [], "triage": "submit"})[0] == 400
    assert call(server + "/api/triage", {"card_ids": ["box01-0001"], "triage": "bogus"})[0] == 400

    # Writer conflict returns 409 on /api/triage
    started, go_on = threading.Event(), threading.Event()

    def slow_price(*args, **kwargs):
        started.set()
        go_on.wait(5)
        return 0, 0

    monkeypatch.setattr(app.prices, "price_library", slow_price)
    assert call(server + "/api/prices", {})[0] == 200
    assert started.wait(5)
    assert call(server + "/api/triage", {"card_ids": ["box01-0003"], "triage": "pass"})[0] == 409
    go_on.set()
    assert wait_for_job(server)["state"] == "done"


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
@pytest.mark.usefixtures("csv_mirror")
def test_card_evidence_follows_the_pixels_and_preserves_machine_grades(server, library):
    url = server + "/api/card/box01-0001/evidence"
    columns, rows = app.read_catalogue(library)
    row = rows[0]
    row.update(dpi="300", sides=capture.SIDES_CHECKED, status=capture.STATUS_OK, note="", own_grade="8", ai_grade="7")
    app.write_catalogue(library, columns, rows)
    path = library / row["front_file"]
    scan = ImageOps.expand(make_card((180, 40, 40)), 14, fill=(198, 207, 215))
    scan.paste((70, 56, 45), (14, 14, 26, 27))
    scan.save(path, quality=95)
    before = path.read_bytes(), (library / "cards.csv").read_bytes()
    assert call(url + "?side=bad")[0] == 400
    status, report = call(url)
    assert status == 200 and report["side"] == "front" and report["findings"]
    item = report["findings"][0]
    assert report["image_sha256"] == hashlib.sha256(before[0]).hexdigest()
    body = dict(side="front", image_sha256=report["image_sha256"], finding_id=item["id"],
                decision="print", revision=report["revision"])
    assert call(url, body | {"decision": "invented"})[0] == 400
    status, saved = call(url, body)
    assert status == 200 and saved["decisions"] == {item["id"]: "print"}
    assert call(url, body)[1] == saved  # Replaying a lost response.
    assert call(url)[1]["decisions"] == saved["decisions"]
    assert not call(url + "?side=back")[1]["decisions"]
    assert call(url, body | {"decision": "wear"})[0] == 409
    status, cleared = call(url, body | {"revision": saved["revision"], "decision": ""})
    assert status == 200 and cleared["decisions"] == {}
    assert (path.read_bytes(), (library / "cards.csv").read_bytes()) == before
    assert call(server + "/api/state")[1]["cards"][0]["review_summary"]["source"] == "owner"
    scan.transpose(Image.Transpose.ROTATE_90).save(path, quality=95)
    assert call(url, body)[0] == 409
    assert call(url)[1]["revision"] == ""


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
@pytest.mark.usefixtures("csv_mirror")
def test_boundary_inspection_is_per_scan_and_read_only(server, library):
    url = server + "/api/card/box01-0001/boundary"
    columns, rows = app.read_catalogue(library)
    front, back = (library / rows[0][key] for key in ("front_file", "back_file"))
    def page(color):
        card = make_card(color, size=(1500, 2100), left=60, right=100)
        return ImageOps.expand(card, 28, fill=(198, 207, 215))

    scan = page((180, 40, 40))
    scan.save(front, dpi=(600, 600), quality=95)
    page((60, 90, 170)).transpose(Image.Transpose.ROTATE_270).save(back, quality=95)
    rows[0].update(dpi="", note="", sides=capture.SIDES_CHECKED, status=capture.STATUS_OK)
    app.write_catalogue(library, columns, rows)
    files = [library / "cards.csv", front, back]
    before = [file.read_bytes() for file in files]
    for side, suffix, size in (("front", "", scan.size), ("back", "?side=back", scan.size[::-1])):
        status, view = call(url + suffix)
        assert "defects" not in view
        assert status == 200 and view["side"] == side and view["dpi"] == 600
        assert (view["width"], view["height"]) == size
        assert view["corners_seen"] == 4 and all(view["edges"].values())
        with urllib.request.urlopen(f"{server}/image/corner/box01-0001/{side}/br") as response:
            with Image.open(io.BytesIO(response.read())) as crop:
                assert crop.size == (view["corner_size"],) * 2
        status, inspected = call(url + "?side=" + side + "&defects=1")
        analysis = inspected.pop("defects")
        assert status == 200 and inspected == view
        assert analysis["scope"] == "pair" and analysis["ceiling"] is not None
        assert ("lines" in analysis) == (side == "front")
        assert ("texture" in analysis) == (side == "front")
        assert ("severity" in analysis) == (side == "front")
        assert ("precision" in analysis) == (side == "front")
        assert ("recovery" in analysis) == (side == "front")
        if side == "front":
            assert analysis["severity"]["scores"][0] == analysis["ceiling"]
            assert analysis["precision"]["baseline"] == analysis["ceiling"]
            assert len(analysis["precision"]["corners"]) == 8
            assert analysis["recovery"]["measured"] == analysis["precision"]["measured"]
        pair = analysis["duplex"]
        assert set(pair["options"]) == {"diagonal", "anti_diagonal"}
        other = back if side == "front" else front
        assert pair["other_sha256"] == hashlib.sha256(other.read_bytes()).hexdigest()
        assert set(analysis["corners"]) == {"tl", "tr", "bl", "br"}
        assert analysis["corner_analysis"].keys() == analysis["corners"].keys()
        for tip in analysis["corner_analysis"].values():
            assert tip["contour"] and tip["wear_cap"] is not None
            assert (tip["marks_cap"] is not None) == (side == "front")
        assert bool(analysis["edges"]) == (side == "front")
    assert [file.read_bytes() for file in files] == before

    # A replaced back cannot silently be shown beside the old measurements.
    old_back = hashlib.sha256(back.read_bytes()).hexdigest()
    back.write_bytes(front.read_bytes())
    assert call(server + "/image/" + rows[0]["back_file"] + "?sha256=" + old_back)[0] == 409
    status, same = call(url + "?side=front&defects=1")
    assert status == 200 and same["defects"]["duplex"] == {"status": "pair_warning"}
    assert same["defects"]["ceiling"] is None
    assert "lines" not in same["defects"]
    assert "texture" not in same["defects"]
    assert "severity" not in same["defects"]
    assert "precision" not in same["defects"]
    assert "recovery" not in same["defects"]

    rows[0].update(dpi="300", note=capture.NOTE_CUT_OFF)
    app.write_catalogue(library, columns, rows)
    scan = ImageOps.expand(make_card((180, 40, 40)), 14, fill=(198, 207, 215))
    scan.crop((14, 0, scan.width, scan.height)).save(front, dpi=(300, 300), quality=95)
    status, view = call(url + "?side=front")
    assert status == 200 and view["cut_edge"] == "left" and view["dpi"] == 300
    assert view["corners_seen"] == 2 and view["corners"]["tl"]["reason"] == "leading_edge"
    assert not view["edges"]["left"]
    assert call(url + "?side=")[0] == 400
    assert call(url + "?side=left")[0] == 400
    assert call(server + "/api/card/box01-9999/boundary")[0] == 404
    back.unlink()
    assert call(url + "?side=back")[0] == 404
    status, view = call(url + "?side=front&defects=1")
    assert status == 200 and view["defects"]["scope"] == "unavailable"
    assert view["defects"]["ceiling"] is None
    assert not view["defects"]["limiters"]
    assert view["defects"]["duplex"] == {"status": "missing_pair"}
    assert view["defects"]["corner_analysis"]["bl"]["flags"] == ["leading_edge"]


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_sides_that_were_set_by_hand_are_inspected_like_checked_ones(server, library):
    columns, rows = app.read_catalogue(library)
    for side, colour in (("front", (180, 40, 40)), ("back", (60, 90, 160))):
        card = make_card(colour, size=(1500, 2100), left=40, right=40)
        ImageOps.expand(card, 28, fill=(198, 207, 215)).save(library / rows[0][side + "_file"], quality=95)
    checks = {"severity", "precision", "recovery", "lines", "texture"}
    for sides, ran in ((capture.SIDES_CHECKED, checks), (capture.SIDES_BY_HAND, checks), ("", set())):
        rows[0].update(dpi="", note="", sides=sides, status=capture.STATUS_OK)
        app.write_catalogue(library, columns, rows)
        view = call(server + "/api/card/box01-0001/boundary?side=front&defects=1")[1]
        assert checks.intersection(view["defects"]) == ran, sides
        # The file states no resolution: the card is the ruler, here as for the saved limit, and shows no 10
        assert view["dpi"] == pytest.approx(2156 / 3.5)
        assert view["defects"]["ceiling"] == 9 and [n["metric"] for n in view["defects"]["limiters"]] == ["resolution"]
        assert call(server + "/api/card/box01-0001/measure", {})[1]["scan_grade"] == "9"


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_inspector_only_consults_confirmed_and_independent_rescans(server, library):
    columns, rows = app.read_catalogue(library)
    for index, row in enumerate(rows):
        photo = ImageOps.expand(make_card((150, 40, 40)), 14, fill=(198, 207, 215))
        photo.paste((245, 198, 16), (172, 185, 308, 499))
        photo.paste((22, 11, 82), (370, 190, 561, 440))
        photo.paste((224, 181, 133), (25, 25, 35, 35))
        if index:
            photo.paste((63, 49, 103), (390, 307, 441, 333))
            photo = photo.transpose(Image.Transpose.ROTATE_90)
        photo.save(library / row["front_file"], quality=100, subsampling=0)
        row.update(dpi="600", status=capture.STATUS_OK, note="", back_file="")
    first, second, third = rows
    for row in [second, third]:
        row.update(duplicate="copy", same_as=first["card_id"])

    # A direct duplex receipt cannot become a single face by dropping the back.
    assert all(r["scan_pairing"] == "direct" and r["back_original"] for r in rows)
    app.write_catalogue(library, columns, rows)
    assert call(server + "/api/card/" + first["card_id"] + "/boundary?defects=1")[0] == 409
    # Exercise the original inspection contract on pre-archive, editable single faces.
    for row in rows:
        row.update(scan_pairing="", front_original="", back_original="", back_input_sha256="")

    def inspect():
        app.write_catalogue(library, columns, rows)
        status, result = call(server + "/api/card/" + first["card_id"] + "/boundary?defects=1")
        assert status == 200
        return result["defects"]

    original = inspect()
    assert original.pop("evidence")["linked"] == 0
    second["duplicate"] = "rescan"
    compared = inspect()
    evidence = compared.pop("evidence")
    assert compared == original
    assert evidence["linked"] == evidence["aligned"] == 1
    assert evidence["regions"]["tl"][0]["support"] == "corroborated"
    third["duplicate"] = "rescan"
    assert inspect()["evidence"]["aligned"] == 1  # identical decoded pixels
    (library / second["front_file"]).unlink()
    third["front_file"] = "../unrelated.jpg"
    assert inspect()["evidence"]["aligned"] == 0


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_tilted_centering_guides_match_the_print_frame_on_the_scan(server, library):
    columns, rows = app.read_catalogue(library)
    front = library / rows[0]["front_file"]
    scan = ImageOps.expand(make_card((180, 40, 40)), 14, fill=(198, 207, 215))
    tilted = scan.rotate(-3.2, Image.Resampling.BICUBIC, expand=True, fillcolor=(198, 207, 215))
    tilted.save(front, dpi=(300, 300), quality=95)
    rows[0].update(note="")
    app.write_catalogue(library, columns, rows)
    url = server + "/api/card/box01-0001"
    status, geom = call(url + "/inspect")
    assert status == 200 and geom["measured"]
    assert geom["left_ratio"] == pytest.approx(37.5, abs=1)
    assert (geom["width"], geom["height"]) == tilted.size
    assert geom["alignment"]["width"] == pytest.approx(750, abs=1)
    a, c, b, d, u, v = geom["alignment"]["matrix"]
    left, top = geom["left"], geom["top"]
    projected = [a * left + b * top + u, c * left + d * top + v]
    view = call(url + "/boundary")[1]
    assert view["deskewed"] and view["print_path"][0] == pytest.approx(projected, abs=0.8)


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
@pytest.mark.usefixtures("csv_mirror")
def test_boundary_reviews_follow_the_image_and_preserve_the_library(server, library):
    url = server + "/api/card/box01-0001/boundary"
    columns, rows = app.read_catalogue(library)
    front = library / rows[0]["front_file"]
    scan = ImageOps.expand(make_card((180, 40, 40)), 14, fill=(198, 207, 215))
    scan.save(front, dpi=(300, 300), quality=95)
    rows[0].update(note="", own_grade="8", condition_grade="7")
    app.write_catalogue(library, columns, rows)
    before = [(p, p.read_bytes()) for p in (library / "cards.csv", front, library / rows[0]["back_file"])]
    status, view = call(url)
    assert status == 200 and view["review"] is None and view["comparison"] is None
    digest = hashlib.sha256(front.read_bytes()).hexdigest()
    assert view["image_sha256"] == digest
    x, y = view["corners"]["tl"]["point"]
    labels = {"tl": [round(x + 3, 2), round(y + 4, 2)], "br": None}
    request = {"side": "front", "labels": labels, "revision": None, "image_sha256": digest}
    status, saved = call(url, request)
    assert status == 200 and saved["labels"] == labels
    review_file, = (library / "boundary-reviews").glob("*.json")
    assert json.loads(review_file.read_text()) == saved
    status, view = call(url)
    assert status == 200 and view["review"] == saved
    assert view["comparison"] == {"distance_px": {"tl": 5}, "missed": [], "unexpected": ["br"]}
    assert call(url + "?side=back")[1]["review"] is None
    assert call(url, request)[0] == 409
    request.update(revision=saved["revision"], labels={"tl": None})
    status, updated = call(url, request)
    assert status == 200 and saved["revision"] != updated["revision"]
    assert all(p.read_bytes() == original for p, original in before)
    # Replacing the image under the same name cannot transfer annotations.
    request["revision"] = updated["revision"]
    make_card((10, 50, 90)).save(front, quality=95)
    assert call(url, request)[0] == 409
    assert call(url)[1]["review"] is None
    assert call(server + "/image/" + rows[0]["front_file"] + "?sha256=" + digest)[0] == 409
    assert json.loads(review_file.read_text()) == updated


def test_boundary_reviews_reject_invalid_marks_and_count_missed_tips(server, library, tmp_path):
    url = server + "/api/card/box01-0001/boundary"
    view = call(url)[1]
    request = {"side": "front", "image_sha256": view["image_sha256"], "revision": None, "labels": {"tl": [1, 1]}}
    for bad in ({"side": "left"}, {"image": "file"}, {"labels": {"top": None}}, {"labels": [1, 2]},
                {"labels": {"tl": [True, 5]}}, {"labels": {"tl": [-1, 5]}}, {"labels": {"br": [1, 1]}},
                {"labels": {"tl": [374.999, 5]}}, {"labels": {"tl": [1]}}, {"labels": {"br": [751, 1050]}}):
        assert call(url, request | bad)[0] == 400
    assert call(url, request | {"side": "back"})[0] == 409
    folder = library / "boundary-reviews"
    assert not folder.exists()
    folder.symlink_to(tmp_path, target_is_directory=True)
    assert call(url, request)[0] == 400
    folder.unlink()
    assert call(url, request)[0] == 200
    assert call(url)[1]["comparison"] == {"distance_px": {}, "missed": ["tl"], "unexpected": []}


@pytest.mark.parametrize("library", ["legacy"], indirect=True)
def test_corner_loupe_inspect_geometry_and_submission_csv(server, library):
    # Corner loupe crop: 22% square of 750x1050 => 165x165 JPEG with ETag + 304 support
    for side in ("front", "back"):
        for corner in ("tl", "tr", "bl", "br"):
            url = f"{server}/image/corner/box01-0001/{side}/{corner}"
            with urllib.request.urlopen(url) as response:
                assert response.status == 200
                assert response.headers.get("Content-Type") == "image/jpeg"
                etag = response.headers.get("ETag")
                assert etag
                with Image.open(io.BytesIO(response.read())) as img:
                    assert img.size == (165, 165)
            req_304 = urllib.request.Request(url, headers={"If-None-Match": etag})
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req_304)
            assert exc.value.code == 304

    assert call(server + "/image/corner/box01-0001/left/tl")[0] == 400
    assert call(server + "/image/corner/box01-0001/front/center")[0] == 400
    assert call(server + "/image/corner/box01-9999/front/tl")[0] == 404
    (library / "images/box01/box01-0003_back.jpg").unlink()
    assert call(server + "/image/corner/box01-0003/back/tl")[0] == 404

    # Inspect endpoint: measured front returns pixel borders & 0..100 ratios
    status, geom = call(server + "/api/card/box01-0001/inspect")
    assert status == 200
    assert geom == {
        "measured": True, "width": 750, "height": 1050,
        "left": 30, "right": 50, "top": 40, "bottom": 40,
        "left_ratio": 37.5, "top_ratio": 50.0,
        "observed_borders": True, "left_right": "38/62", "top_bottom": "50/50",
    }
    assert call(server + "/api/card/box01-9999/inspect")[0] == 404

    # Unmeasurable full-bleed card returns measured: False with width & height
    Image.new("RGB", (750, 1050), (120, 40, 40)).save(library / "images/box01/box01-0003_front.jpg", dpi=(300, 300))
    status, unmeasured = call(server + "/api/card/box01-0003/inspect")
    assert status == 200 and unmeasured == {"measured": False, "width": 750, "height": 1050}

    # The geometry inputs above had no scanner backing. Give this distinct CSV case a complete pair.
    from card_grading import app_cards

    columns, rows = app.read_catalogue(library)
    for side, color in (("front", (175, 60, 85)), ("back", (60, 165, 95))):
        page = ImageOps.expand(make_card(color, left=40, right=40), 14, (198, 207, 215))
        for r in rows[:2]:
            page.save(library / r[side + "_file"], dpi=(300, 300), quality=99, subsampling=0)
    app_cards.measure_centering(library, [rows[0]])
    assert grader.batch_eligible(rows[0])
    # Submission CSV: exports only non-rescan cards with triage == "submit"
    rows[0].update(
        year="1975", brand="TOPPS MINI", card_number="228", player="GEORGE BRETT",
        card_code="1975-TOPPSMINI-228-BRETT",
        centering_left_right="48/52", centering_top_bottom="50/50", centering_worst="52",
        condition_grade="8", own_grade="8", price_ungraded="75.00", price_psa8="1150.00", price_product=prices.BY_HAND,
        triage="submit", note="clean corners",
    )
    rows[1].update(
        year="1975", brand="TOPPS MINI", card_number="228", player="GEORGE BRETT",
        duplicate="rescan", same_as="box01-0001", triage="submit",
    )
    rows[2].update(year="1981", brand="FLEER", card_number="650", player="REGGIE JACKSON", triage="evaluate")
    shared_fixture_readings(library, rows[0], rows[1])
    app.write_catalogue(library, columns, rows)

    import csv as csv_mod

    with urllib.request.urlopen(server + "/api/submission.csv") as response:
        assert response.status == 200
        assert response.headers.get("Content-Type") == "text/csv; charset=utf-8"
        assert response.headers.get("Content-Disposition") == 'attachment; filename="psa-submission.csv"'
        parsed = list(csv_mod.DictReader(io.StringIO(response.read().decode("utf-8"))))

    assert len(parsed) == 1
    assert list(parsed[0].keys()) == app.SUBMISSION_COLUMNS
    assert parsed[0]["card_id"] == "box01-0001"
    assert parsed[0]["player"] == "GEORGE BRETT"
    assert parsed[0]["scan_grade"] == "8"
    assert parsed[0]["judged_grade"] == "8"
    assert parsed[0]["judged_basis"] == "Owner grade" and not parsed[0]["submission_note"]
    assert parsed[0]["judged_price"] == "1150.00"
    assert parsed[0]["est_fee"] == "25.00"
    assert parsed[0]["est_net_gain"] == "1050.00"
    assert parsed[0]["note"] == "clean corners"


def test_the_scores_that_were_not_measured_are_gone(server, library):
    """Nothing is sent of the grade odds, opportunity scores and prices that were made up, and their routes are gone."""
    columns, rows = app.read_catalogue(library)
    rows[0].update(
        year="1975", brand="TOPPS MINI", card_number="590", player="CESAR CEDENO",
        card_code="1975-TOPPSMINI-590-CEDENO", card_size="mini", centering_worst="57", condition_grade="9",
        price_ungraded="2.38", price_psa9="1495.00",
    )
    app.write_catalogue(library, columns, rows)
    state = call(server + "/api/state")[1]
    allowed_ai = set(grader.AI_GRADE_COLUMNS) | {"ai_prob_map", "ai_ev"}
    for card in state["cards"]:
        gone = [field for field in card if (field.startswith(("ev_", "ai_")) and field not in allowed_ai) or field in (
            "opportunity_score", "opportunity_reason", "scarcity_tags", "variation_hint", "upside_grade",
            "upside_price", "has_surface_relief", "grade_probs")]
        assert not gone, gone
        assert card["ai_grade"] == "" and card["ai_prob_map"] == {} and card["ai_ev"] is None

    card = "/api/card/box01-0001"
    for path in (card + "/ai_inspect", "/api/ai/status", "/api/embeddings/stats", card + "/similar",
                 "/image/surface_relief/box01-0001", "/image/heatmap/box01-0001/front"):
        assert call(server + path)[0] == 404, path
    for path in (card + "/ai_inspect", "/api/ai/batch_inspect", "/api/ai/config", "/api/embeddings/index",
                 "/api/embeddings/search", "/api/duplicates/verify", card + "/surface_sweep"):
        assert call(server + path, {})[0] == 404, path
    # nothing of theirs is left behind in the library either
    assert not [path.name for path in library.iterdir() if path.name.startswith((".surface", "ai_", "embeddings"))]


def test_legacy_assess_protects_measurements_when_evidence_disappears(server, library):
    """Their "looks like a 9" may be what is left when nothing was found, and nothing looked for."""
    columns, rows = app.read_catalogue(library)
    for row in rows:      # as the catalogue had them: a grade, and a note that the front was not looked at
        row.update(centering_left_right="45/55", centering_top_bottom="50/50", centering_worst="55",
                   condition_grade="9", condition_note="the front could not be looked at", scan_grade="9")
    app.write_catalogue(library, [column for column in columns if column != "corners_seen"], rows)
    state = call(server + "/api/state")[1]
    assert state["stale_measurements"] == 3
    assert state["stale_by_batch"] == {"box01": 3}
    # Preserve the old 9 for review, but never present it as a measured
    # limit while the front observation count is unknown.
    assert [(row["scan_grade"], row.get("corners_seen", "")) for row in app.read_catalogue(library)[1]] == [
        ("9", "")] * 3
    assert [(card["scan_grade"], card["corners_seen"]) for card in state["cards"]] == [("", "")] * 3
    assert all(not card["condition_grade"] and not card["grading_gain"] and not card["worth_grading"]
               and card["grade_review"]["ai_paused"] for card in state["cards"])

    # Blank new findings (or a missing front file) never erase an earlier limit, even on older clients.
    (library / "images/box01/box01-0003_front.jpg").unlink()
    for options, count in (({"redo": True}, 3), ({}, 2)):
        assert call(server + "/api/assess", options)[0] == 200
        job = wait_for_job(server)
        assert job["state"] == "done"
        run = call(server + "/api/measurements?run_id=" + job["run_id"])[1]
        assert run["protected"] == count and run["saved"] == 0
        assert all(c["old"] == 9 and c["new"] is None for c in run["changes"])
        assert all(r["condition_grade"] == "9" and not r["corners_seen"] for r in app.read_catalogue(library)[1])
        assert "corners_seen" in app.read_catalogue(library)[0]
    # The single-card endpoint and the automatic pipeline cannot bypass this rule.
    one = call(server + "/api/card/box01-0001/measure", {})[1]
    assert app.read_catalogue(library)[1][0]["scan_grade"] == "9"
    assert not one["scan_grade"] and one["measurement_run"]["protected"] == 1
    assert one["grade_review"]["ai_paused"] and not one["grading_gain"]
    assert call(server + "/api/state")[1]["queue"]["waiting"]["measure"] == 0


@pytest.mark.parametrize("library", ["fine"], indirect=True)
def test_the_server_says_what_grading_a_card_earns_and_the_page_only_shows_it(server, library):
    """Three calculators answered "is it worth grading" and disagreed: prices.py is the one, and the server sends it."""
    from card_grading import app_cards

    columns, rows = app.read_catalogue(library)
    app_cards.measure_centering(library, rows[:2])
    assert all(grader.batch_eligible(row) for row in rows[:2])
    # a card of 1981, centred well and with sharp corners as far as its scan showed
    rows[0].update(year="1981", brand="FLEER", card_number="57", player="NOLAN RYAN", card_code="1981-FLEER-57-RYAN",
                   centering_worst="55", condition_grade="10", corners_seen="4", price_ungraded="12.00",
                   price_product="price guide: NOLAN RYAN #57",
                   own_grade="9", price_psa8="30.00", price_psa9="120.00", price_psa10="500.00", triage="submit")
    # a card of before 1980 that the guide only has a grade 9 price for, and one that was read without a code
    rows[1].update(year="1975", brand="TOPPS MINI", card_number="590", player="CESAR CEDENO",
                   card_code="1975-TOPPSMINI-590-CEDENO", price_ungraded="2.38", price_psa9="1495.00", value="4",
                   price_product="price guide: CESAR CEDENO #590")
    rows[2].update(identify_note="no year could be read", player="NOLAN RYAN", duplicate="rescan", same_as="box01-0001",
                   triage="submit", price_ungraded="12.00")
    app.write_catalogue(library, columns, rows)
    unmeasured = call(server + "/api/state")[1]["cards"]
    assert unmeasured[0]["grade_review"]["ai_paused"] and not unmeasured[0]["grading_gain"]
    assert unmeasured[2]["corners_seen"] == ""
    shared_fixture_readings(library, rows[0], rows[2])
    app.write_catalogue(library, columns, rows)
    state = call(server + "/api/state")[1]
    ryan, cedeno, unsure = state["cards"]

    assert (ryan["unread"], ryan["needs_look"], ryan["worth"]) == (False, False, "12.00")
    assert (ryan["judged_grade"], ryan["grading_gain"], ryan["worth_grading"]) == ("9", "83.00", True)
    # a 10 would earn more, but a card that is worth grading as it is judged is no long shot
    assert (ryan["long_grade"], ryan["long_gain"], ryan["long_shot"]) == ("10", "463.00", False)
    assert ryan["grading_note"] == ""
    assert ryan["ladder"] == [
        {"grade": "raw", "price": "12.00", "net": "", "mark": "", "ruled_out": False},
        {"grade": "6", "price": "", "net": "", "mark": "", "ruled_out": False},
        {"grade": "7", "price": "", "net": "", "mark": "", "ruled_out": False},
        {"grade": "8", "price": "30.00", "net": "-7.00", "mark": "", "ruled_out": False},
        {"grade": "9", "price": "120.00", "net": "83.00", "mark": "judged", "ruled_out": False},
        {"grade": "10", "price": "500.00", "net": "463.00", "mark": "long", "ruled_out": False}]

    assert (cedeno["worth"], cedeno["grading_gain"], cedeno["worth_grading"]) == ("4.00", "", False)
    # The guide scenario remains available. It has no selected grade on this physical copy.
    standalone = app_cards.prices.GradingOutlook(rows[1], 25)
    assert standalone.shot == (9, 1495) and standalone.long_gain == 1467.62
    assert standalone.note() == "the guide has no PSA 8 price, the grade a card of before 1980 is judged by"
    assert [rung["mark"] for rung in app_cards._ladder(standalone)] == ["", "", "", "", "long", ""]
    assert (cedeno["long_grade"], cedeno["long_gain"], cedeno["long_shot"]) == ("", "", False)
    assert not cedeno["submission_eligible"] and not any(r["mark"] for r in cedeno["ladder"])
    rows[1]["value"] = "0"   # given by its owner, whatever the guide says
    app.write_catalogue(library, columns, rows)
    assert call(server + "/api/state")[1]["cards"][1]["worth"] == ""
    assert (unsure["unread"], unsure["needs_look"], unsure["corners_seen"]) == (False, True, "4")
    assert call(server + "/api/card/box01-0003", {"note": "x"})[1]["needs_look"]      # a changed card is sent whole

    # the totals leave a rescan out, and the cards to send in are added up at the library's fee
    assert state["totals"] == {"cards": 2, "value": "16.00"}
    assert state["submission"] == {"cards": 1, "fees": "25.00", "raw_value": "12.00", "graded_value": "120.00",
                                   "net": "83.00"}
    # another fee and another least gain change what the server says, not what a page works out
    call(server + "/api/settings", {"fee": 50, "min_gain": 60})
    state = call(server + "/api/state")[1]
    ryan = state["cards"][0]
    assert (ryan["grading_gain"], ryan["worth_grading"], ryan["long_shot"]) == ("58.00", False, True)
    assert ryan["ladder"][4]["net"] == "58.00" and state["submission"]["net"] == "58.00"

    # The scan can rule grades out. A lower price is usable only with a new supported selection.
    columns, rows = app.read_catalogue(library)
    rows[0].update(condition_grade="8", condition_note="front top-left corner worn back 0.15 mm")
    shared_fixture_readings(library, rows[0], rows[2])
    app.write_catalogue(library, columns, rows)
    held = call(server + "/api/state")[1]
    assert held["submission"]["net"] == "-50.00" and not held["cards"][0]["grading_gain"]
    rows[0]["own_grade"] = "8"
    app.write_catalogue(library, columns, rows)
    ryan = call(server + "/api/state")[1]["cards"][0]
    assert (ryan["scan_grade"], ryan["judged_grade"], ryan["grading_gain"]) == ("8", "8", "-32.00")
    assert ryan["long_grade"] == ""
    assert [(rung["grade"], rung["mark"], rung["ruled_out"]) for rung in ryan["ladder"][3:]] == [
        ("8", "judged", False), ("9", "", True), ("10", "", True)]
    assert (ryan["worth_grading"], ryan["long_shot"], ryan["grading_note"]) == (False, False, "")

    # the page asks the server for these, and no longer works them out itself
    html = _web_ui_source()
    for field in ("worth_grading", "long_shot", "grading_gain", "long_gain", "grading_note", "needs_look", "ladder",
                  "totals", "submission"):
        assert field in html, field
    assert "judged_price) - " not in html and "long_price) - " not in html


@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_the_closer_look_list_names_the_cards_whose_grade_is_open_and_unproven(server, library, tmp_path):
    """One list in place of the second-look box, the 600 dpi choice, the rescan mark and its queue."""
    settings = app.DEFAULT_SETTINGS
    card = {"card_id": "a", "year": "1981", "price_ungraded": "12.00", "price_psa9": "120.00", "dpi": "600",
            "price_product": prices.BY_HAND,
            "centering_worst": "55", "condition_grade": "9", "corners_seen": "2"}
    assert app.closer_look(card, settings, 600) == "2 of 4 front corners seen"
    unseen = card | {"corners_seen": "0", "condition_grade": ""}
    assert not app.closer_look(unseen, settings, 300)
    assert app.closer_look(unseen | {"own_grade": "9"}, settings, 300) == (
        "no corner of the front seen; scanned at 300 dpi only")
    assert app.closer_look(card | {"corners_seen": ""}, settings, 600) == "not measured yet"
    assert not app.closer_look(card | {"corners_seen": "", "condition_grade": "7"}, settings, 600)
    assert not app.closer_look(card | {"corners_seen": "", "price_psa9": "40.00"}, settings, 600)
    for unsupported in ("", "0", "none", "5"):
        probe = card | {"corners_seen": unsupported}
        assert prices.condition_grade(probe) is None and prices.scan_grade(probe) is None
        assert prices.GradingOutlook(probe, settings["fee"]).gain is None
    assert app.closer_look(card | {"corners_seen": "4"}, settings, 300) == "scanned at 300 dpi only"
    # all four corners at 600 dpi: what the scans can say has been said
    assert app.closer_look(card | {"corners_seen": "4"}, settings, 600) == ""
    # the scans rule the grade out, so that grading no longer pays: no closer look is needed to know that
    assert app.closer_look(card | {"condition_grade": "7"}, settings, 600) == ""
    # a card that grading does not pay for is not worth the trouble, and a rescan is no card of its own
    assert app.closer_look(card | {"price_psa9": "40.00"}, settings, 600) == ""
    assert app.closer_look(card | {"duplicate": "rescan", "same_as": "b"}, settings, 600) == ""
    # a long shot counts: a card of before 1980 that only pays as a 9
    older = card | {"card_id": "c", "year": "1975", "price_ungraded": "2.00", "price_psa9": "150.00"}
    assert app.closer_look(older, settings, 600) == "2 of 4 front corners seen"

    columns, rows = app.read_catalogue(library)
    common = dict(year="1981", brand="FLEER", price_ungraded="12.00", price_psa9="120.00", centering_worst="55",
                  price_product=prices.BY_HAND,
                  condition_grade="9", back_corners_seen="4", feed_edge_ceilings="[]")
    rows[0].update(common, card_number="57", player="NOLAN RYAN", card_code="1981-FLEER-57-RYAN", corners_seen="2",
                   price_psa9="320.00")
    rows[1].update(common, card_number="200", player="TOM SEAVER", card_code="1981-FLEER-200-SEAVER",
                   corners_seen="4", own_grade="9")
    rows[2].update(common, card_number="6", player="STEVE CARLTON", card_code="1981-FLEER-6-CARLTON", corners_seen="4",
                   price_psa9="30.00", own_grade="9")
    for row in rows:
        row["measurement_media_sha256"] = grader.measurement_key(library, row)
    app.write_catalogue(library, columns, rows)
    cards = call(server + "/api/state")[1]["cards"]
    assert [card["closer_look"] for card in cards] == [
        "2 of 4 front corners seen; scanned at 300 dpi only", "scanned at 300 dpi only", ""]
    assert [card["grading_gain"] for card in cards] == ["", "83.00", "-7.00"]
    assert cards[0]["grade_review"]["ai_paused"] and not cards[0]["worth_grading"]

    # Seaver went through once more at 600 dpi, as a second look that was joined to him: his list entry is gone
    folder = tmp_path / "fine-pass"
    folder.mkdir()
    for filename, shade in (("card.jpg", (40, 90, 170)), ("card_b.jpg", (93, 93, 93))):
        face = make_card(shade, size=(1500, 2100), left=60, right=100)
        scanner_surround(face, 28, str(shade)).save(folder / filename, dpi=(600, 600), quality=99, subsampling=0)
    capture.import_folder(folder, library, "box01")
    columns, rows = app.read_catalogue(library)
    rows[-1].update(duplicate="rescan", same_as="box01-0002", scanned_at="2026-11-20T23:00:00")
    shared_fixture_readings(library, rows[1], rows[-1])
    app.write_catalogue(library, columns, rows)
    cards = call(server + "/api/state")[1]["cards"]
    assert [card["closer_look"] for card in cards] == ["2 of 4 front corners seen; scanned at 300 dpi only", "", "", ""]
    assert not cards[1]["grade_review"]["ai_paused"] and cards[1]["grading_gain"] == "83.00"
    # a card that is changed is sent with what the list says of it
    assert call(server + "/api/card/box01-0001", {"note": "pulled"})[1]["closer_look"].startswith("2 of 4")

    # the page shows the list on the Scan tab, with one button that scans the feeder at 600 dpi as a second look
    html = _web_ui_source()
    assert "rescan_600" not in html and 'id="closerscan"' in html and "closer_look" in html
    assert "resolution: 600," in html and "second_look: true" in html
    assert "the other long edge goes in first" in html


@pytest.mark.parametrize("encoding", ["identity", "gzip;q=0, *;q=1", "br, gzip; q=0.000", "xgzip", "gzip;q=bad"])
def test_clients_can_decline_compression(server, encoding):
    for path in ("/api/state", "/api/guide"):
        request = urllib.request.Request(server + path, headers={"Accept-Encoding": encoding})
        with urllib.request.urlopen(request) as response:
            assert response.headers["Vary"] == "Accept-Encoding"
            assert "Content-Encoding" not in response.headers
            assert json.load(response)


def test_compressed_downloads_follow_guide_edits_and_live_state(server, library, monkeypatch):
    from card_grading import sets

    def download(path):
        request = urllib.request.Request(server + path, headers={"Accept-Encoding": "br, GZip; q=0.8"})
        with urllib.request.urlopen(request) as response:
            assert response.headers["Content-Encoding"] == "gzip"
            assert response.headers["Vary"] == "Accept-Encoding"
            body = response.read()
            assert int(response.headers["Content-Length"]) == len(body)
            return json.loads(gzip.decompress(body))

    compressed = []
    original = gzip.compress

    def track(data, **kwargs):
        compressed.append(len(data))
        return original(data, **kwargs)

    monkeypatch.setattr(gzip, "compress", track)
    sets.add_set(library, "1981", "Fleer", ["First Player #1|1"])
    plain = call(server + "/api/guide")[1]
    assert not compressed
    assert download("/api/guide") == download("/api/guide") == plain
    assert len(compressed) == 1
    sets.add_set(library, "1981", "Fleer", ["First Player #1|2"])
    guide = download("/api/guide")
    assert len(compressed) == 2
    assert guide == call(server + "/api/guide")[1] and guide["version"] != plain["version"]
    assert guide["sets"][0]["cards"][0]["ungraded"] == "2.00"
    state = download("/api/state")
    assert state["guide_version"] == guide["version"]
    assert call(server + "/api/card/box01-0001", {"note": "edited"})[0] == 200
    assert download("/api/state")["cards"][0]["note"] == "edited"


def test_reopening_the_same_guide_skips_the_body_and_still_checks_the_library(server, library):
    from card_grading import sets

    with urllib.request.urlopen(server + "/api/guide") as response:
        tag = response.headers["ETag"]
        assert tag and "private" in response.headers["Cache-Control"]
    headers = {"If-None-Match": f'"earlier", {tag}', "Accept-Encoding": "gzip"}
    request = urllib.request.Request(server + "/api/guide", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as unchanged:
        urllib.request.urlopen(request)
    assert unchanged.value.code == 304 and unchanged.value.headers["ETag"] == tag
    assert unchanged.value.read() == b""
    assert call(server + "/api/guide", headers=headers | {"X-Card-Library": "other"})[0] == 409
    sets.add_set(library, "1981", "Fleer", ["First Player #1|1"])
    with urllib.request.urlopen(request) as changed:
        assert changed.status == 200 and changed.headers["ETag"] != tag
        assert json.loads(gzip.decompress(changed.read()))["cards"] == 1


def test_the_set_lists_and_prices_are_handed_out_for_the_phone_to_keep(server, library):
    from card_grading import sets

    # a library without lists: an export without sets, and a version all the same
    status, empty = call(server + "/api/guide")
    assert status == 200 and empty["sets"] == [] and empty["version"]
    assert call(server + "/api/state")[1]["guide_version"] == empty["version"]

    sets.add_set(library, "1981", "Fleer", ["Reggie Jackson #650|1.86|31.00|166.71",
                                            "Graig Nettles [Craig on Back] #87|11.42|149.98|920.68",
                                            "Graig Nettles [Graig on Back] #87|2.73|31.00|72.49"], "a price list")
    version = call(server + "/api/state")[1]["guide_version"]
    assert version and version != empty["version"]
    status, guide = call(server + "/api/guide")
    assert status == 200 and guide["version"] == version and guide["cards"] == 2
    fleer, = guide["sets"]
    assert (fleer["year"], fleer["brand"], fleer["twin"]) == ("1981", "FLEER", "")
    assert fleer["cards"] == [
        {"number": "87", "player": "GRAIG NETTLES", "ungraded": "2.73", "psa9": "31.00", "psa10": "72.49",
         "dearest": "11.42", "dearest_name": "GRAIG NETTLES (CRAIG ON BACK)"},
        {"number": "650", "player": "REGGIE JACKSON", "ungraded": "1.86", "psa9": "31.00", "psa10": "166.71"}]

    # nothing changed: the state names the same version, and does not make the export again to say so
    made = []
    original = app.offline.guide_export
    try:
        app.offline.guide_export = lambda folder, **how: made.append(folder) or original(folder, **how)
        assert call(server + "/api/state")[1]["guide_version"] == version
        assert call(server + "/api/guide")[1]["version"] == version
        assert made == []
        # a price that changes is another version, which the next look at the state names
        sets.add_set(library, "1981", "Fleer", ["Reggie Jackson #650|2.10|31.00|166.71"], "a price list")
        changed = call(server + "/api/state")[1]["guide_version"]
        assert changed not in (version, empty["version"]) and made == [library]
        assert call(server + "/api/guide")[1]["version"] == changed
        assert made == [library]
    finally:
        app.offline.guide_export = original
    assert call(server + "/api/guide")[1]["sets"][0]["cards"] == [
        {"number": "650", "player": "REGGIE JACKSON", "ungraded": "2.10", "psa9": "31.00", "psa10": "166.71"}]


def test_an_upload_that_comes_again_under_its_name_is_not_added_twice(server, library, monkeypatch):
    def cards_in(batch):
        return [row for row in app.read_catalogue(library)[1] if row["batch"] == batch]

    upload = {"batch": "ios01", "upload_id": "3F2504E0-4F89-11D3-9A0C-0305E82C3301",
              "cards": [{"front": _encode_card((170, 50, 50)), "back": _encode_card((85, 85, 85))}]}
    # a name that could not be one is refused before anything is added
    assert call(server + "/api/upload", upload | {"upload_id": "../../etc"})[0] == 400
    assert call(server + "/api/upload", upload | {"upload_id": 7})[0] == 400

    status, started = call(server + "/api/upload", upload)
    assert status == 200 and started["upload_id"] == upload["upload_id"] and started["state"] == "running"
    job = wait_for_job(server, "scan")
    assert job["state"] == "done" and job["number"] == started["number"] and len(cards_in("ios01")) == 1

    # the same upload once more (its answer was lost, say): it is in the library, and no job is started for it
    status, again = call(server + "/api/upload", upload)
    assert status == 200 and again["already_added"] is True and again["upload_id"] == upload["upload_id"]
    assert (again["batch"], again["cards"]) == ("ios01", 1) and again["message"].startswith("already added: 1 card")
    assert "number" not in again and call(server + "/api/jobs")[1]["scan"]["number"] == started["number"]
    assert len(cards_in("ios01")) == 1
    # it is remembered in the library's folder, so also by an app that was started again
    assert [known["id"] for known in app.known_uploads(library)] == [upload["upload_id"]]
    assert app.CardApp(library).upload_cards(upload)["already_added"] is True

    # another name is another upload, and one without a name is added every time, as before
    assert call(server + "/api/upload", upload | {"upload_id": "second"})[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done" and len(cards_in("ios01")) == 2
    for _ in range(2):
        assert call(server + "/api/upload", {"batch": "ios01", "cards": upload["cards"]})[0] == 200
        assert wait_for_job(server, "scan")["state"] == "done"
    assert len(cards_in("ios01")) == 4

    # an upload that failed before its cards were in the library is not remembered: it can be sent again
    def no_cards(*args, **more):
        raise capture.CaptureError("No scans found")
    with monkeypatch.context() as patched:
        patched.setattr(capture, "import_folder", no_cards)
        assert call(server + "/api/upload", upload | {"upload_id": "third"})[0] == 200
        assert wait_for_job(server, "scan")["state"] == "failed"
    assert "third" not in [known["id"] for known in app.known_uploads(library)]
    status, retried = call(server + "/api/upload", upload | {"upload_id": "third"})
    assert status == 200 and "already_added" not in retried
    assert wait_for_job(server, "scan")["state"] == "done" and len(cards_in("ios01")) == 5


def test_an_upload_that_is_still_being_taken_in_answers_with_its_job(server, library, monkeypatch):
    release = threading.Event()
    import_folder = capture.import_folder

    def slow(*args, **more):
        release.wait(10)
        return import_folder(*args, **more)
    monkeypatch.setattr(capture, "import_folder", slow)
    upload = {"batch": "ios02", "upload_id": "slow-one", "cards": [{"front": _encode_card((50, 120, 180))}]}
    try:
        status, started = call(server + "/api/upload", upload)
        assert status == 200 and started["state"] == "running"
        # sent again while it runs: the answer is the job that is taking it in, not a refusal and not a second job
        status, again = call(server + "/api/upload", upload)
        assert status == 200 and again["number"] == started["number"] and again["upload_id"] == "slow-one"
        # ... while another upload has to wait, as any job does
        status, refused = call(server + "/api/upload", upload | {"upload_id": "another"})
        assert status == 409 and "still running" in refused["error"]
    finally:
        release.set()
    assert wait_for_job(server, "scan")["state"] == "done"
    assert len([row for row in app.read_catalogue(library)[1] if row["batch"] == "ios02"]) == 1
    assert call(server + "/api/upload", upload)[1]["already_added"] is True


def test_only_the_latest_uploads_are_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "UPLOADS_KEPT", 3)
    for number in range(5):
        app.remember_upload(tmp_path, f"upload-{number}", "box01", number + 1)
    app.remember_upload(tmp_path, "upload-3", "box02", 9)   # known already: it is not kept twice
    assert [(known["id"], known["batch"], known["cards"]) for known in app.known_uploads(tmp_path)] == [
        ("upload-2", "box01", 3), ("upload-4", "box01", 5), ("upload-3", "box02", 9)]
    (tmp_path / app.UPLOADS_FILE).write_text("not json")
    assert app.known_uploads(tmp_path) == []


# ---- two lanes: the scanner does not wait for the cards of the last stack to be read


def _nothing_read(row, *args, **more):
    return dict.fromkeys(identify.IDENTITY_COLUMNS, "") | {"identify_note": "nothing could be read"}, False, ""


def _stack(tmp_path, name, color=(30, 90, 170)):
    folder = tmp_path / name
    folder.mkdir()
    make_card(color).save(folder / "card.jpg", dpi=(300, 300))
    return {"batch": "box02", "folder": str(folder), "single_sided": True}


def _scan_lane_done(server):
    for _ in range(200):
        scan = call(server + "/api/jobs")[1]["scan"]
        if scan["state"] != "running":
            return scan
        threading.Event().wait(0.05)
    raise AssertionError("the scan did not finish")


@pytest.mark.parametrize("library", ["backed"], indirect=True)
def test_the_next_stack_is_scanned_while_the_cards_of_the_last_are_read(server, library, tmp_path, monkeypatch):
    reading, go_on = threading.Event(), threading.Event()

    def read(row, *args, **more):
        reading.set()
        go_on.wait(10)
        return _nothing_read(row)

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    app.save_settings(library, {"auto": True})
    try:
        assert call(server + "/api/import", _stack(tmp_path, "first"))[0] == 200
        assert reading.wait(5)                                   # the cards of the first stack are being read
        jobs = call(server + "/api/jobs")[1]
        assert jobs["scan"]["state"] == "done" and jobs["scan"]["message"].startswith("1 card added to box02")
        assert (jobs["work"]["name"], jobs["work"]["state"], jobs["work"]["step"]) == ("Label and score", "running",
                                                                                       "read")
        assert (jobs["work"]["done"], jobs["work"]["total"], jobs["work"]["cancellable"]) == (0, 4, True)
        assert jobs["queue"]["state"] == "running" and jobs["queue"]["step"] == "read"
        # an app that knows of one job only is not told that one is running: it would hold its uploads back
        assert call(server + "/api/job")[1]["name"] == "Import into box02"
        assert call(server + "/api/state")[1]["job"]["state"] == "done"

        # the scanner is free: the next stack goes through meanwhile, and a card can be put right by hand
        assert call(server + "/api/import", _stack(tmp_path, "second", (150, 60, 30)))[0] == 200
        assert _scan_lane_done(server)["message"].startswith("1 card added to box02")
        assert call(server + "/api/card/box01-0001", {"note": "mine"})[0] == 200
        queue = call(server + "/api/state")[1]["queue"]
        # Both new stacks have only a front. They wait for the reader but must
        # never enter the model lane alongside the three measured duplex pairs.
        assert queue["waiting"] == {"measure": 1, "read": 5, "grade": 3} and queue["cards"] == 5
        assert [r["card_id"] for r in app.read_catalogue(library)[1] if grader.batch_eligible(r)] == [
            "box01-0001", "box01-0002", "box01-0003"]
        # ... while a tool has to wait for the lane that the cards are read in, and there is no scan to stop
        status, refused = call(server + "/api/prices", {})
        assert status == 409 and refused["error"] == "'Label and score' is still running"
        assert call(server + "/api/cancel", {"lane": "scan"})[0] == 400
        assert call(server + "/api/cancel", {"lane": "elsewhere"})[0] == 400
    finally:
        go_on.set()
    job = wait_for_job(server, "work")
    # the same job went on to the second stack by itself: nothing waits to be measured or read
    assert job["state"] == "done" and job["number"] == jobs["work"]["number"]
    _, rows = app.read_catalogue(library)
    assert len(rows) == 5 and all(row["corners_seen"] and row["identify_note"] for row in rows)
    assert rows[0]["note"] == "mine"
    queue = call(server + "/api/state")[1]["queue"]
    assert (queue["waiting"]["measure"], queue["waiting"]["read"]) == (0, 0)
    assert queue["waiting"]["grade"] == 3
    assert not any(grader.batch_eligible(r) for r in rows[3:])
    # (the AI grader of the tests does not answer: its cards wait for it, and that is said)
    assert queue["state"] == "waiting" and queue["blocked"] == [
        {"step": "grade", "reason": "the AI grader does not answer"}]


def test_the_job_behind_the_scenes_can_be_stopped_and_a_stack_still_goes_through(server, library, tmp_path,
                                                                                 monkeypatch):
    reading, go_on = threading.Event(), threading.Event()

    def read(row, *args, **more):
        reading.set()
        go_on.wait(10)
        return _nothing_read(row)

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    app.save_settings(library, {"auto": True})
    try:
        assert call(server + "/api/import", _stack(tmp_path, "first"))[0] == 200
        assert reading.wait(5)
        # (an app that knows of no lanes stops whatever is running: that is the job behind the scenes here)
        status, stopping = call(server + "/api/cancel", {})
        assert status == 200 and stopping["name"] == "Label and score" and stopping["lane"] == "work"
    finally:
        go_on.set()
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"].startswith("Stopped: what was done is saved.")
    # not set to go on by itself: a stack is measured and no more, and the cards wait until they are asked for
    app.save_settings(library, {"auto": False})
    assert call(server + "/api/import", _stack(tmp_path, "second"))[0] == 200
    job = wait_for_job(server, "work")
    assert (job["name"], job["message"]) == ("Measure", "1 card measured")
    queue = call(server + "/api/state")[1]["queue"]
    assert queue["state"] == "paused" and queue["auto"] is False and queue["waiting"]["read"] >= 1
    # asked for by hand, everything that waits is done all the same
    assert call(server + "/api/process", {})[0] == 200
    job = wait_for_job(server, "work")
    assert (job["name"], job["kind"], job["automatic"]) == ("Label and score", "pipeline", False)
    assert call(server + "/api/state")[1]["queue"]["waiting"]["read"] == 0


@pytest.mark.parametrize("library", ["backed"], indirect=True)
def test_cards_that_wait_for_the_reader_are_read_by_themselves_once_it_answers(library, monkeypatch, serve_library):
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", 0.05)
    monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", 0.05)
    answers, asked = threading.Event(), []

    def check(url, model=identify.DEFAULT_MODEL, timeout=0.0):
        asked.append(url)
        return (True, "it answers") if answers.is_set() else (False, "gone")

    monkeypatch.setattr(identify, "check_reader", check)
    monkeypatch.setattr(identify, "_identify_row", _nothing_read)
    app.save_settings(library, {"auto": True})
    with serve_library(library, url=NO_READER) as (card_app, address):
        # started with cards that wait: they are measured, and the reader is asked now and then
        for _ in range(100):
            if len(asked) >= 3 and card_app.running(app.WORK_LANE) is None:
                break
            threading.Event().wait(0.05)
        queue = card_app.queue_state()
        assert queue["waiting"] == {"measure": 0, "read": 3, "grade": 3} and queue["state"] == "waiting"
        assert {"step": "read", "reason": "the card reader does not answer"} in queue["blocked"]
        assert queue["retry_in"] is not None
        first = card_app.jobs[app.WORK_LANE]
        assert first.automatic and first.problem.startswith("3 cards not read: the card reader does not answer")

        # a card that was read long ago and is on the list of cards to set aside: no news
        from card_grading import sets
        sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64", "Dave Frost #275|9.00|7.46|42.11"])
        card_app.update_card("box01-0001", {"player": "NOLAN RYAN", "year": "1981", "brand": "FLEER",
                                            "card_number": "57"})
        monkeypatch.setattr(identify, "_identify_row", lambda row, *args, **more: (
            identify.identity({"player": "DAVE FROST"}, {"player": "DAVE FROST", "team": "A", "card_number": "275",
                                                         "year": "1981", "brand": "FLEER"}), False, ""))
        monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
        # the pauses have grown long by now; someone who asks the reader again does not have to wait them out
        monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", 3600.0)
        card_app._try_again_in(3600.0)
        answers.set()                                            # the reader is back
        assert call(address + "/api/reader?refresh=1")[1]["reachable"] is True
        for _ in range(100):
            if not card_app.queue_state()["waiting"]["read"] and card_app.running(app.WORK_LANE) is None:
                break
            threading.Event().wait(0.05)
        _, rows = app.read_catalogue(library)
        assert [row["card_code"] for row in rows] == ["1981-FLEER-57-RYAN", "1981-FLEER-275-FROST",
                                                      "1981-FLEER-275-FROST"]
        second = card_app.jobs[app.WORK_LANE]
        assert second.number != first.number
        # the go that started by itself names the cards that it read as cards to set aside, not the whole list
        assert second.message.endswith("2 to set aside")
        assert [line for line in second.log if line.startswith("To set aside")] == [
            "To set aside: card 2 of 3 Dave Frost #275, card 3 of 3 Dave Frost #275"]


def test_empty_and_held_batches_skip_the_grader_health_check(server, library, monkeypatch):
    calls = []

    def offline(*args, **kwargs):
        calls.append(args)
        raise grader.GraderError("unreachable grader")

    monkeypatch.setattr(grader, "fetch_health", offline)
    columns, rows = app.read_catalogue(library)
    rows[0]["miscut"] = "review"
    rows[1]["miscut"] = "marked"
    rows[2].update(ai_grade="7", ai_probs=grader.format_probs({7: 1.0}))
    app.write_catalogue(library, columns, rows)
    for options in ({"batch": "empty"}, {"card_ids": [rows[0]["card_id"], rows[1]["card_id"]]}, {}):
        assert call(server + "/api/ai_grade", options)[0] == 200
        job = wait_for_job(server, "work")
        assert job["state"] == "done" and not job["problem"]
        assert ("possible miscuts" in job["message"]) == ("batch" not in options)
    assert calls == []


@pytest.mark.parametrize("library", ["legacy_duplex"], indirect=True)
def test_new_cards_are_graded_by_the_ai_grader_behind_the_scenes(server, library, monkeypatch):
    sent = []

    def grade(front, back=None, url="", timeout=0.0):
        sent.append(front.name)
        if "0002" in front.name:
            raise grader.GraderError("AI grader failed (HTTP 500)")
        return {"grade": 8, "expected_grade": 7.6, "model": "test-grader",
                "probs": {str(g): {7: .4, 8: .6}.get(g, 0) for g in range(1, 11)}}

    monkeypatch.setattr(grader, "fetch_health", lambda url, timeout=2.0: {"ok": True, "model": "test-grader"})
    monkeypatch.setattr(grader, "grade_card_images", grade)
    monkeypatch.setattr(identify, "_identify_row", _nothing_read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    assert call(server + "/api/process", {})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"].endswith("2 AI graded") and job["problem"] == ""
    assert "box01-0002: AI grader failed (HTTP 500)" in job["log"]
    cards = call(server + "/api/state")[1]["cards"]
    assert [(card["ai_grade"], card["ai_expected"], card["ai_model"]) for card in cards] == [
        ("8", "7.60", "test-grader"), ("", "", ""), ("8", "7.60", "test-grader")]
    # the card that the grader failed waits for the next go; one whose image is gone is given up
    assert call(server + "/api/state")[1]["queue"]["waiting"]["grade"] == 1
    assert sent == ["box01-0001_front.jpg", "box01-0002_front.jpg", "box01-0003_front.jpg"]
    assert call(server + "/api/grader?refresh=1")[1]["model"] == "test-grader"

    # the button of Tools grades again, and says what could not be graded
    assert call(server + "/api/ai_grade", {"redo": True})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"] == "2 of 3 cards AI graded"
    assert job["problem"] == "1 card could not be graded (box01-0002: AI grader failed (HTTP 500))"

    # selected card_ids scopes AI grading to just those cards (and rejects empty lists)
    assert call(server + "/api/ai_grade", {"card_ids": []})[0] == 400
    sent.clear()
    assert call(server + "/api/ai_grade", {"card_ids": ["box01-0001"]})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"] == "1 of 1 card AI graded"
    assert sent == ["box01-0001_front.jpg"]
    # a selection of which nothing can be graded (here a card whose scan is gone) says so, not that all is graded
    (library / app.read_catalogue(library)[1][2]["front_file"]).unlink()
    sent.clear()
    assert call(server + "/api/ai_grade", {"card_ids": ["box01-0003"]})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"].startswith("Check the saved images")
    assert sent == []


@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_a_stack_that_comes_in_goes_before_the_grading_of_the_cards_that_wait(server, library, tmp_path,
                                                                             monkeypatch):
    """The AI grader takes about a second a card: a stack must not wait for a thousand cards to be graded."""
    grading, go_on, sent, read = threading.Event(), threading.Event(), [], []

    def duplex_stack(name, color, back):
        folder = tmp_path / name
        folder.mkdir()
        for filename, shade in (("card.jpg", color), ("card_b.jpg", back)):
            image = scanner_surround(make_card(shade), 30, str(shade))
            image.save(folder / filename, dpi=(300, 300))
        return {"batch": "box02", "folder": str(folder)}

    def grade(front, back=None, url="", timeout=0.0):
        sent.append(front.name)
        grading.set()
        go_on.wait(10)
        return {"grade": 8, "expected_grade": 7.6, "model": "test-grader",
                "probs": {str(g): {7: .4, 8: .6}.get(g, 0) for g in range(1, 11)}}

    def reading(row, *args, **more):
        read.append(row["card_id"])
        return _nothing_read(row)

    monkeypatch.setattr(grader, "fetch_health", lambda url, timeout=2.0: {"ok": True, "model": "test-grader"})
    monkeypatch.setattr(grader, "grade_card_images", grade)
    monkeypatch.setattr(identify, "_identify_row", reading)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    app.save_settings(library, {"auto": True})
    # (the cards of the library are of an earlier day: a stack is told from another by when it was scanned)
    columns, rows = app.read_catalogue(library)
    app.write_catalogue(library, columns, [row | {"scanned_at": "2026-01-01T09:00:00"} for row in rows])
    try:
        first = duplex_stack("first", (30, 90, 170), (90, 90, 110))
        assert call(server + "/api/import", first)[0] == 200
        assert grading.wait(5)                     # read and priced: the grader is at the first of four cards
        assert read[0] == "box02-0001"             # the stack that just went through was read first
        second = duplex_stack("second", (150, 60, 30), (74, 85, 120))
        assert call(server + "/api/import", second)[0] == 200
        assert _scan_lane_done(server)["state"] == "done"
    finally:
        go_on.set()
    job = wait_for_job(server, "work")
    assert job["state"] == "done"
    # the grading stopped after the card that it was at, the new stack was read, and then the newest were graded
    assert read[-1] == "box02-0002" and sent[0] == "box02-0001_front.jpg" and sent[1] == "box02-0002_front.jpg"
    assert len(sent) == 5 and call(server + "/api/state")[1]["queue"]["state"] == "idle"


def test_a_reader_that_takes_questions_and_answers_none_is_found_out(server, library, monkeypatch):
    """The reader's model stopped: it said that it was there, and 124 cards waited twenty minutes for it."""
    silent = "http://127.0.0.1:9 says that it is there, and does not answer a question within 20 seconds"
    answers, asked = threading.Event(), []

    def one_word(url, model=identify.DEFAULT_MODEL, timeout=0.0):
        asked.append(url)
        return (True, f"{url} answers") if answers.is_set() else (False, silent)

    def never(*args, **more):
        raise AssertionError("the cards are not sent to a reader that answers no question")

    monkeypatch.setattr(identify, "check_reader_answers", one_word)
    monkeypatch.setattr(identify, "identify_library", never)
    assert call(server + "/api/process", {})[0] == 200
    job = wait_for_job(server, "work")
    assert job["state"] == "done" and job["message"].startswith("3 cards not read, as the card reader does not answer")
    assert job["problem"] == f"3 cards not read: the card reader does not answer ({silent})"
    state = call(server + "/api/state")[1]
    assert (state["reader"]["reachable"], state["reader"]["detail"]) == (False, silent)
    assert {"step": "read", "reason": "the card reader does not answer"} in state["queue"]["blocked"]
    # from here on it is asked a question whenever it is looked at, not only whether it is there
    before = len(asked)
    for _ in range(100):
        if len(asked) > before:
            break
        monkeypatch.setattr(app, "READER_CHECK_EVERY_SECONDS", 0.0)
        call(server + "/api/reader")
        threading.Event().wait(0.02)
    assert len(asked) > before and call(server + "/api/reader")[1]["reachable"] is False
    answers.set()
    status, reader = call(server + "/api/reader?refresh=1")
    assert status == 200 and reader["reachable"] is True


def test_device_read_cannot_rotate_a_pair_that_changed_during_recognition(server, library):
    card = call(server + "/api/state")[1]["cards"][0]
    url = server + "/api/card/" + card["card_id"]
    saved = call(url, {"value": "4.21", "_version": card["edit_version"]})[1]
    assert saved["edit_version"] != card["edit_version"]
    paths = [library / saved[side + "_file"] for side in ("front", "back")]
    before = [p.read_bytes() for p in paths], app.read_catalogue(library)
    read = dict(year="1975", brand="Topps", card_number="320", player="Pete Rose",
                read_by="iPhone", front_rotation=90, back_rotation=180)
    endpoint = url + "/device_read"
    for token in (None, 0, "", card["edit_version"]):
        assert call(endpoint, read | {"_version": token})[0] == 409
    assert call(endpoint, {"_version": saved["edit_version"]})[0] == 400
    assert ([p.read_bytes() for p in paths], app.read_catalogue(library)) == before
    status, current = call(endpoint, read | {"_version": saved["edit_version"]})
    assert status == 200 and current["card_code"] == "1975-TOPPS-320-ROSE"
    assert current["value"] == "4.21" and current["edit_version"] != saved["edit_version"]
    assert all(p.read_bytes() != old for p, old in zip(paths, before[0], strict=True))


def test_device_read_card_saves_identity_rotates_and_respects_hand_edits(server, library):
    """On-device fallback reads save under the device name (never 'hand'), rotate, and keep hand edits."""
    from PIL import Image

    from card_grading import sets

    # Unread card: device_read fills code fields, marks read_by='iPhone', and keeps optional caveat note
    card_id = "box01-0001"
    front_path = library / "images/box01/box01-0001_front.jpg"
    orig_size = Image.open(front_path).size

    status, updated = call(server + f"/api/card/{card_id}/device_read", {
        "year": "1975",
        "brand": "Topps",
        "card_number": "320",
        "player": "Pete Rose",
        "team": "Cincinnati Reds",
        "player_position": "Outfield",
        "identify_note": "Read on iPhone (likely) — check before grading",
        "read_by": "iPhone",
        "front_rotation": 90,
    })
    assert status == 200
    assert updated["card_code"] == "1975-TOPPS-320-ROSE"
    assert updated["read_by"] == "iPhone"
    assert updated["unread"] is False
    assert updated["identify_note"] == "Read on iPhone (likely) — check before grading"
    # ... which stays when the card is held against the lists, as the phone took it from them
    (library / "checklist.csv").write_text(
        "year,brand,card_number,player,source,as_of\n"
        f"{updated['year']},{updated['brand']},{updated['card_number']},{updated['player']},a list,2026-11-12\n")
    columns, rows = capture.read_catalogue(library / "cards.csv")
    sets.check_rows(rows, sets.load_checklist(library))
    assert {row["card_id"]: row for row in rows}[card_id]["identify_note"] == updated["identify_note"]
    assert Image.open(front_path).size == (orig_size[1], orig_size[0])

    # 'read_by': 'hand' from a device is downgraded to 'device' so VLM redo can still re-read it
    status, updated2 = call(server + "/api/card/box01-0002/device_read", {
        "year": "1981",
        "brand": "Fleer",
        "card_number": "371",
        "player": "Steve Nicosia",
        "read_by": "hand",
    })
    assert status == 200
    assert updated2["read_by"] == "device"
    assert updated2["card_code"] == "1981-FLEER-371-NICOSIA"
    assert updated2["identify_note"] == ""

    # Manual human edit sets read_by='hand'; a subsequent device_read must not overwrite it
    status, manual = call(server + "/api/card/box01-0003", {
        "year": "1979",
        "brand": "Topps",
        "card_number": "116",
        "player": "Ozzie Smith",
    })
    assert status == 200 and manual["read_by"] == "hand"
    status, kept = call(server + "/api/card/box01-0003/device_read", {
        "year": "1980",
        "brand": "Topps",
        "card_number": "999",
        "player": "Wrong Name",
        "read_by": "iPhone",
    })
    assert status == 200
    assert kept["player"] == "OZZIE SMITH"
    assert kept["read_by"] == "hand"


def test_receipt_survives_history_write_failure(server, library, monkeypatch):
    payload = {"batch": "box-retry", "upload_id": "retry-id", "cards": [{"front": _encode_card((1, 2, 3))}]}

    def fail_history(*args):
        raise OSError("simulated lost receipt file")

    monkeypatch.setattr(app, "remember_upload", fail_history)
    assert call(server + "/api/upload", payload)[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    status, answer = call(server + "/api/upload", payload)
    assert status == 200 and answer["already_added"]
    assert answer["card_ids"] == [r["card_id"] for r in app.read_catalogue(library)[1] if r["batch"] == "box-retry"]
    assert len(answer["card_ids"]) == 1


@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_swap_while_grading_drops_the_old_grade(library, monkeypatch):
    state = app.CardApp(library)
    key = "box01-0002"

    def late(*args, **kwargs):
        state.swap_card(key)
        return {"grade": 9, "expected_grade": 9.0, "probs": {str(i): float(i == 9) for i in range(1, 11)}}

    monkeypatch.setattr(grader, "grade_card_images", late)
    try:
        with pytest.raises(app.ApiError, match="changed"):
            state.ai_grade_card(key)
        assert not next(r for r in app.read_catalogue(library)[1] if r["card_id"] == key).get("ai_grade")
    finally:
        state.close()


@pytest.mark.parametrize("change", [
    "rotate_front", "replace_back", "delete", "switch_grader", "miscut", "rescan", "protected",
])
@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_background_grader_discards_late_changes(library, monkeypatch, change):
    state = app.CardApp(library)
    key = "box01-0002"
    row = next(r for r in app.read_catalogue(library)[1] if r["card_id"] == key)
    requested = {"url": state.settings()[app.GRADER_URL], "reachable": False}

    def late(*args, **kwargs):
        if change == "rotate_front":
            state.rotate_card(key, "front", 180)
        elif change == "replace_back":
            make_card((1, 2, 3)).save(library / row["back_file"])
        elif change == "delete":
            state.delete_card(key)
        elif change == "protected":
            state.update_card(key, {"protection": "manual"})
        elif change in ("miscut", "rescan"):
            columns, rows = app.read_catalogue(library)
            edited = next(r for r in rows if r["card_id"] == key)
            edited.update({"miscut": "marked"} if change == "miscut" else {"duplicate": "rescan"})
            app.write_catalogue(library, columns, rows)
        else:
            monkeypatch.setattr(state, "settings", lambda: {app.GRADER_URL: "http://127.0.0.1:1"})
        return {"grade": 9, "expected_grade": 9.0, "probs": {str(i): float(i == 9) for i in range(1, 11)}}

    monkeypatch.setattr(grader, "grade_card_images", late)
    try:
        count, problems = state._grade_cards(app.Job("grade", False), [row], requested)
        assert count == 0 and len(problems) == 1 and "discarded stale grade" in problems[0]
        assert not any(r.get("ai_grade") for r in app.read_catalogue(library)[1])
    finally:
        state.close()


@pytest.mark.parametrize("change", ["miscut", "second_look", "swap", "grader", "protection"])
@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_queued_grade_checks_for_edits_before_sending(library, monkeypatch, change):
    state = app.CardApp(library)
    _, rows = app.read_catalogue(library)
    requested = {"url": state.settings()[app.GRADER_URL]}
    sent = []

    def grade(front, *args, **kwargs):
        sent.append(front)
        if len(sent) == 1:
            if change == "swap":
                state.swap_card(rows[1]["card_id"])
            elif change == "grader":
                app.save_settings(library, {app.GRADER_URL: "http://127.0.0.1:1"})
            else:
                columns, edited = app.read_catalogue(library)
                edited[1][change] = "manual" if change == "protection" else "review"
                app.write_catalogue(library, columns, edited)
        return {"grade": 8, "expected_grade": 8.0, "probs": {str(i): float(i == 8) for i in range(1, 11)}}

    monkeypatch.setattr(grader, "grade_card_images", grade)
    try:
        count, problems = state._grade_cards(app.Job("grade", False), rows, requested)
        expected = [rows[0]] if change == "grader" else [rows[0], rows[2]]
        assert sent == [library / row["front_file"] for row in expected]
        assert count == (0 if change == "grader" else 2) and problems
        assert not app.read_catalogue(library)[1][1].get("ai_grade")
    finally:
        state.close()


@pytest.mark.parametrize("damaged", [True, False])
@pytest.mark.parametrize("library", ["measured"], indirect=True)
def test_only_model_failures_stop_a_grading_batch(library, monkeypatch, damaged):
    capture.import_folder(library.parent / "scans", library, "box02")
    measure_for_grading(library)
    _, rows = app.read_catalogue(library)
    state = app.CardApp(library)
    requested = {"url": state.settings()[app.GRADER_URL]}
    sent = []
    if damaged:
        for row in rows[:3]:
            (library / row["back_file"]).write_bytes(b"corrupt image")

    def request(url, payload, timeout):
        sent.append(set(payload))
        if not damaged:
            raise grader.GraderError("inference failed")
        return {"grade": 8, "expected_grade": 8.0, "probs": {str(i): float(i == 8) for i in range(1, 11)}}

    monkeypatch.setattr(grader, "_request_grade", request)
    try:
        count, problems = state._grade_cards(app.Job("grade", False), rows, requested)
        assert sent == [{"front_b64", "back_b64"}] * 3
        assert count == (3 if damaged else 0)
        assert ("left for later" in problems[-1]) is not damaged
        waiting = state.waiting(app.read_catalogue(library)[1])[app.STEP_GRADE]
        assert len(waiting) == (0 if damaged else 6)
    finally:
        state.close()


def test_browser_session_covers_refresh_and_images(js_runtime, library, serve_library, tmp_path):
    """Use the actual compiled page against a loopback server with a minimal form and cookie jar."""
    with serve_library(library, url=NO_READER, grader_url=NO_READER, token="fixture-token") as (api, base):
        with urllib.request.urlopen(base + "/") as page:
            html = page.read().decode()
        assert 'id="sign-in-form"' in html
        script, = re.findall(r'<script src="(/static/[^"]+)"', html)
        with urllib.request.urlopen(base + script) as response:
            assert response.read() == gzip.decompress((app.STATIC_DIR / "compiled/app.js.gz").read_bytes())
        report = _run_page(js_runtime, tmp_path, api.state(), "--session", base)
        assert not report["errors"]
        assert report["session"] == {"cards": 3, "prompts": 2, "image": "image/jpeg", "refreshed": True}


@pytest.mark.parametrize("bulk", [False, True])
def test_older_duplicate_actions_cannot_pick_the_first_of_several_copies(server, library, bulk):
    identity = {"player": "NOLAN RYAN", "card_number": "57", "year": "1981", "brand": "FLEER"}
    ids = [f"box01-000{i}" for i in (1, 2, 3)]
    for cid in ids:
        assert call(server + "/api/card/" + cid, identity)[0] == 200
    assert call(server + "/api/card/" + ids[1], {"duplicate": "copy"})[1]["copy_number"] == 2
    assert call(server + "/api/card/" + ids[1], {"rarity": "Rare"})[1]["copy_count"] == 3
    before = app.read_catalogue(library)[1]
    if bulk:
        status, answer = call(server + "/api/duplicates", {"duplicate": "rescan", "card_ids": [ids[2]]})
        assert status == 200 and answer == {"changed": 0, "to_confirm": 1}
    else:
        status, answer = call(server + "/api/card/" + ids[2], {"duplicate": "rescan"})
        assert status == 200 and answer["second_look"] == "review"
    state = call(server + "/api/state")[1]
    candidate = state["rescan_center"][0]
    assert candidate["kind"] == "match" and candidate["candidates"] == ids[:2]
    incoming = state["cards"][-1]
    assert not incoming["duplicate"] and not incoming["same_as"]
    _, rows = app.read_catalogue(library)
    assert all((rows[i].get(key) or "") == (before[i].get(key) or "") for i in (0, 1) for key in app.MEASURE_COLUMNS)
    choice = {"card_id": ids[2], "decision": "link", "code": incoming["card_code"],
              "target_id": ids[1], "target_stamp": rows[1]["scanned_at"]}
    assert call(server + "/api/rescans/match", choice)[0] == 409
    assert call(server + "/api/rescans/match", choice | {"stamp": rows[-1]["scanned_at"]})[0] == 200
    assert app.read_catalogue(library)[1][-1]["same_as"] == ids[1]


def test_missing_back_requires_confirmation_even_for_one_matching_copy(library):
    from card_grading import rescan_center

    columns, rows = app.read_catalogue(library)
    original, new, _ = rows
    for row in (original, new):
        row.update(card_code="1981-FLEER-57-RYAN", player="NOLAN RYAN")
    new.update(second_look="yes", rescan_target=original["card_id"], back_file="")
    app.write_catalogue(library, columns, rows)
    rescan_center.join(app.CardApp(library), app.Job("Test", False))
    _, held, _ = app.read_catalogue(library)[1]
    assert held["second_look"] == "review" and not held.get("same_as")
    assert "missing a side" in held["rescan_reason"] and held["rescan_target"] == original["card_id"]


def test_prepared_photo_stays_separate_until_exact_copy_is_confirmed(server, library, monkeypatch):
    from card_grading import duplicates, rescan_center

    monkeypatch.setattr(rescan_center, "borders_apart", lambda *args: pytest.fail("compared unrelated copies"))
    identity = {"player": "NOLAN RYAN", "card_number": "57", "year": "1981", "brand": "FLEER"}
    for i in (1, 2):
        assert call(server + f"/api/card/box01-000{i}", identity)[0] == 200
    state = call(server + "/api/state")[1]
    first, target, _ = state["cards"]
    assert target["copy_number"] == 2 and target["copy_count"] == 2
    body = {"batch": "box01", "second_look": True, "rescan_target": target["card_id"], "upload_id": "second-read",
            "rescan_stamp": target["scanned_at"], "rescan_code": target["card_code"],
            "cards": [{"front": _encode_card((40, 90, 170)), "back": _encode_card((90, 90, 90))}]}
    for invalid in ({"batch": "box02"}, {"second_look": False}, {"rescan_stamp": "old"},
                    {"rescan_target": "missing"}, {"cards": body["cards"] * 2}):
        assert call(server + "/api/upload", body | invalid)[0] >= 400
    assert call(server + "/api/upload", body)[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    retry = call(server + "/api/upload", body)[1]
    assert retry["already_added"] and len(retry["card_ids"]) == 1
    new_id = retry["card_ids"][0]
    saved = app.read_catalogue(library)[1][-1]
    assert saved["rescan_target"] == target["card_id"]
    assert saved["second_look"] == duplicates.SECOND_LOOK_WAITING and not saved["same_as"]
    monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: (identify.identity(identity, identity), False, ""))
    assert call(server + "/api/identify", {})[0] == 200
    assert wait_for_job(server)["state"] == "done"
    state = call(server + "/api/state")[1]
    assert state["totals"]["cards"] == 3 and len(state["cards"]) == 4
    pending = state["cards"][-1]
    assert pending["second_look"] == "review" and not pending["duplicate"] and not pending["same_as"]
    item = next(r for r in state["rescan_center"] if r["card_id"] == new_id)
    assert item["kind"] == "match" and item["candidates"] == [target["card_id"]]
    assert call(server + "/api/duplicates", {"card_ids": [new_id], "duplicate": "rescan"})[0] == 409
    assert call(server + "/api/card/" + new_id, {"duplicate": "rescan"})[0] == 409
    choice = {"card_id": new_id, "stamp": pending["scanned_at"], "decision": "link", "target_id": target["card_id"],
              "target_stamp": target["scanned_at"], "code": target["card_code"]}
    for invalid in ({"target_id": first["card_id"]}, {"target_stamp": "stale"}, {"code": ""}, {"stamp": "stale"}):
        assert call(server + "/api/rescans/match", choice | invalid)[0] == 409
    independent = app.read_catalogue(library)[1][0]
    status, linked = call(server + "/api/rescans/match", choice)
    assert status == 200 and linked["linked"] and linked["run_id"]
    assert call(server + "/api/rescans/match", choice)[0] == 409
    _, rows = app.read_catalogue(library)
    assert rows[-1]["same_as"] == target["card_id"] and rows[-1]["duplicate"] == "rescan"
    assert all(s["card_id"] != first["card_id"] for s in app.same_card(rows)[new_id])
    assert all(rows[0].get(k) == independent.get(k) for k in app.MEASURE_COLUMNS)


def test_prepared_rescan_mismatch_never_redirects_to_other_copy(server, library, tmp_path, monkeypatch):
    ryan = {"player": "NOLAN RYAN", "card_number": "57", "year": "1981", "brand": "FLEER"}
    frost = ryan | {"card_number": "275", "player": "DAVE FROST"}
    for i, data in enumerate((ryan, frost), 1):
        assert call(server + f"/api/card/box01-000{i}", data)[0] == 200
    scans = tmp_path / "second"
    scans.mkdir()
    make_card((50, 90, 150)).save(scans / "card.jpg")
    # A fresh back. Reusing Ryan's exact pixels would stop the import before the number comparison.
    make_card((102, 102, 102)).save(scans / "card_b.jpg")
    body = {"batch": "box01", "folder": str(scans), "second_look": True, "rescan_target": "box01-0001"}
    assert call(server + "/api/import", body)[0] == 200
    wait_for_job(server)
    monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: (identify.identity(frost, frost), False, ""))
    call(server + "/api/identify", {})
    assert wait_for_job(server)["state"] == "done"
    state = call(server + "/api/state")[1]
    incoming = state["cards"][-1]
    assert incoming["second_look"] == "review" and not incoming["duplicate"]
    item = state["rescan_center"][0]
    assert item["target_id"] == "box01-0001" and item["candidates"] == []
    assert "card numbers differ" in item["reason"]
    options = {"card_id": incoming["card_id"], "stamp": incoming["scanned_at"],
               "decision": "link", "code": incoming["card_code"],
               "target_id": "box01-0002", "target_stamp": state["cards"][1]["scanned_at"]}
    assert call(server + "/api/rescans/match", options)[0] == 409
    assert call(server + "/api/rescans/match", options | {"decision": "separate"})[0] == 200
    state = call(server + "/api/state")[1]
    assert state["totals"]["cards"] == 4 and state["cards"][-1]["duplicate"] == "copy"


def test_two_sets_with_the_same_player_and_number_show_why_the_link_is_blocked(server, library):
    from card_grading import rescan_center

    columns, rows = app.read_catalogue(library)
    for card, maker in zip(rows[:2], ("TOPPS MINI", "TOPPS"), strict=True):
        card.update(year="1975", brand=maker, card_number="21", player="ROLLIE FINGERS",
                    card_code=identify.card_code("1975", maker, "21", "ROLLIE FINGERS"))
    rows[1].update(second_look="yes", rescan_target=rows[0]["card_id"], rescan_stamp=rows[0]["scanned_at"])
    app.write_catalogue(library, columns, rows)
    rescan_center.join(app.CardApp(library), app.Job("Test", False))
    item = call(server + "/api/state")[1]["rescan_center"][0]
    assert item["target_id"] == rows[0]["card_id"] and item["candidates"] == []
    assert "sets differ" in item["reason"] and "card size" in item["reason"]
    status, edited = call(server + "/api/card/" + rows[1]["card_id"], {"brand": "TOPPS MINI"})
    assert status == 200 and edited["second_look"] == "review" and not edited["same_as"]
    updated = call(server + "/api/state")[1]["rescan_center"][0]
    assert updated["candidates"] == [rows[0]["card_id"]] and "now match" in updated["reason"]


def test_rescan_center_pulls_and_reversible_review_api(server, library, monkeypatch):
    columns, rows = app.read_catalogue(library)
    rows[0].update(condition_grade="7", centering_worst="50", scan_grade="7", corners_seen="2",
                   condition_note="back bottom-left corner worn back 0.24 mm")
    app.write_catalogue(library, columns, rows)
    path = server + "/api/measurements"
    assert call(path + "/preview", {"scope": "stale"})[0] == 200
    job = wait_for_job(server)
    assert job["kind"] == "preview"
    run = call(path + "?run_id=" + job["run_id"])[1]
    assert run["total"] == run["protected"] == 1
    assert call(path)[1]["runs"][0]["id"] == job["run_id"]
    assert call(path + "/decide", {"run_id": run["id"], "action": "apply", "card_ids": ["box01-0001"]})[0] == 409
    state = call(server + "/api/state")[1]
    assert state["stale_measurements"] == 0
    first = state["rescan_center"][0]
    assert first["locations"] == ["back bottom-left corner"] and not first["pulled"]
    assert first["priority"] == 0 and state["cards"][0]["grade_review"]["action"] == "rescan"
    pull = {"card_id": "box01-0001", "pulled": True, "stamp": rows[0]["scanned_at"]}
    assert call(server + "/api/rescans/pull", pull)[0] == 200
    assert app.CardApp(library).state()["rescan_center"][0]["pulled"]
    assert call(server + "/api/rescans/pull", pull | {"pulled": "yes"})[0] == 400
    assert call(server + "/api/rescans/pull", pull | {"stamp": "old"})[0] == 409
    assert call(server + "/api/rescans/pull", pull | {"pulled": False})[0] == 200
    from card_grading import app_cards, condition

    sites = "|".join(f"{side} {tip} corner" for side in ("front", "back") for tip in condition.CORNERS)
    # Replace only the image measurements. Preview and approve must bind the real pair to these readings.
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: dict(centering_worst="53", condition_grade="7",
                        condition_note="back bottom-left corner worn back 0.24 mm", corner_wear="0.24",
                        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]", measured_sites=sites))
    call(path + "/preview", {"scope": "card", "card_id": first["card_id"]})
    latest = wait_for_job(server)
    assert app.read_catalogue(library)[1][0]["scan_grade"] == "7"
    pending = call(server + "/api/state")[1]["cards"][0]
    assert not pending["scan_grade"] and pending["grade_review"]["ai_paused"]
    decision = {"run_id": latest["run_id"], "card_ids": [first["card_id"]], "action": "apply"}
    status, result = call(path + "/decide", decision)
    assert status == 200, result
    assert result["saved"] == 1
    approved = call(server + "/api/state")[1]
    assert app.read_catalogue(library)[1][0]["measurement_media_sha256"]
    assert approved["rescan_center"] == []
    assert approved["cards"][0]["scan_grade"] == "7" and not approved["cards"][0]["grade_review"]["ai_paused"]
    assert call(path + "/decide", decision | {"action": "undo"})[1]["undone"] == 1
    restored = call(server + "/api/state")[1]
    assert restored["rescan_center"][0] == first
    assert not restored["cards"][0]["scan_grade"] and restored["cards"][0]["grade_review"]["ai_paused"]


def test_review_cannot_approve_dropped_wear_and_a_higher_unverified_limit(server, library, monkeypatch):
    from card_grading import app_cards, condition, measurement_review

    columns, rows = app.read_catalogue(library)
    rows[0].update(condition_grade="7", centering_worst="50", scan_grade="7", corners_seen="2",
                   condition_note="back bottom-left corner worn back 0.24 mm")
    app.write_catalogue(library, columns, rows)
    before = app.read_catalogue(library)
    sites = "|".join(f"{side} {tip} corner" for side in ("front", "back") for tip in condition.CORNERS)
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: dict(centering_worst="53", condition_grade="8",
                        corners_seen="4", back_corners_seen="4", feed_edge_ceilings="[]", measured_sites=sites))
    path = server + "/api/measurements"
    cid = rows[0]["card_id"]
    assert call(path + "/preview", {"scope": "card", "card_id": cid})[0] == 200
    run = wait_for_job(server)
    status, result = call(path + "/decide", {"run_id": run["run_id"], "card_ids": [cid], "action": "apply"})
    assert status == 409 and result["error"] == measurement_review.KEEP_EARLIER
    assert app.read_catalogue(library) == before


def test_stack_calibration_validates_the_selection_and_keeps_all_twenty_pages_out_of_the_library(
        js_runtime, server, library, tmp_path, monkeypatch):
    from card_grading import calibration

    device = "epsonds:net:127.0.0.1"
    options = {"session": "new", "device": device, "card_count": 10, "feed": "short", "flipped": True,
               "profile": "300-card", "edge": "A"}
    url = server + "/api/calibration"
    calls = []
    before = app.read_catalogue(library), app.load_settings(library)

    def scanner(folder, **kwargs):
        calls.append(kwargs)
        paths = []
        for n in range(1, 21):
            path = folder / f"page_{n:04d}.tif"
            path.write_bytes(str(n).encode())
            paths.append(path)
            kwargs["on_pages"](n)
        return paths

    def measure(folder, dpi, position):
        return [dict(number=n, pixels=[1296, 1182], status="clear", feed="short", corners=4, reasons={},
                     fingerprint=hashlib.sha256(f"A{n}".encode()).hexdigest(),
                     rotated=hashlib.sha256(f"B{n}".encode()).hexdigest()) for n in (position * 2 - 1, position * 2)]

    monkeypatch.setattr(capture, "scan_pages", scanner)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": device, "preferred": True}])
    monkeypatch.setattr(calibration, "analyse_pair", measure)
    for invalid in ({"card_count": 2}, {"card_count": True}, {"flipped": "true"}, {"feed": "auto"},
                    {"device": ""}, {"device": "airscan:dummy"}):
        assert call(url, options | invalid)[0] == 400
    assert not calls
    data = call(url)[1]
    data["test_device"] = device
    history = tmp_path / "new_stack.json"
    history.write_text(json.dumps(data))
    ui = _load_page(js_runtime, server, tmp_path, "--stack", str(history))
    assert not ui["errors"]
    assert ui["stack"]["posts"] == [["/api/calibration/v1", options]]
    assert ui["stack"]["feed"] == "short" and ui["stack"]["blocked"]
    assert call(url, confirmed_load(server, options))[0] == 200
    assert wait_for_job(server, "scan")["state"] == "done"
    assert len(calls) == 1 and calls[0]["calibration_cards"] == 10 and calls[0]["duplex"]
    report, = call(url)[1]["runs"]
    assert report["usable"] and report["summary"]["clear_cards"] == 10
    base = url + f"/{report['session']}/{report['id']}/"
    with urllib.request.urlopen(base + "page_0020.tif") as response:
        assert response.read() == b"20"
    assert call(base + "page_0021.tif")[0] == 404
    assert before == (app.read_catalogue(library), app.load_settings(library))
    assert call(server + "/api/jobs")[1]["work"] is None


def test_card_changes_only_send_changed_views_and_recover_from_old_tabs(server):
    def read(tag):
        with urllib.request.urlopen(urllib.request.Request(
                server + "/api/state", headers={"X-CardAtlas-Cards": tag})) as result:
            assert "no-store" in result.headers["Cache-Control"] and "X-CardAtlas-Cards" in result.headers["Vary"]
            return json.load(result)

    # The first manual edit installs new catalogue columns on every card.
    assert call(server + "/api/card/box01-0001", {"note": "before"})[0] == 200
    base = read("v1")
    token = base["cards_token"]
    ids = [card["card_id"] for card in base["cards"]]
    same = read(token)
    assert "cards" not in same and same["cards_delta"] == {"base": token, "order": ids, "changed": []}
    assert call(server + "/api/card/" + ids[0], {"note": "on the shelf"})[0] == 200
    update = read(token)
    assert update["cards_token"] != token and update["cards_delta"]["order"] == ids
    changed, = update["cards_delta"]["changed"]
    assert changed["note"] == "on the shelf" and changed["card_id"] == ids[0]
    plain = call(server + "/api/state")[1]
    assert "cards_delta" not in plain and "cards_token" not in plain
    assert read(token)["cards"] == plain["cards"]


def test_display_reuse_isolated_from_clients_and_invalidated_by_media(library, monkeypatch):
    from card_grading import page_identity

    api = app.CardApp(library)
    api.guide()
    api.state()
    calls = []
    review = page_identity.review
    monkeypatch.setattr(page_identity, "review", lambda *a, **kw: calls.append(1) or review(*a, **kw))
    try:
        previous = api.state()
        original = copy.deepcopy(previous["cards"][0])
        previous["cards"][0]["player"] = "stale"
        previous["cards"][0]["location"].clear()
        previous["identity_queue"]["items"].clear()
        calls.clear()
        same = api.state()
        assert same["cards"][0] == original and same["identity_queue"]["items"] and not calls
        front = library / original["front_file"]
        saved = front.read_bytes()
        stat = front.stat()
        front.write_bytes(saved[:-1] + bytes([saved[-1] ^ 1]))
        os.utime(front, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        api.state()
        assert len(calls) == 1
        front.write_bytes(saved)
        assert api.state()["cards"][0] == original and len(calls) == 2
        monkeypatch.setattr(capture, "scanner_installed", lambda: True)
        assert api.state()["scanner"] and len(calls) == 2
        api.update_card(original["card_id"], {"note": "updated"})
        assert api.state()["cards"][0]["note"] == "updated"
    finally:
        api.close()


def test_annotation_refresh_matches_a_fresh_review_and_rejects_changed_evidence(library, monkeypatch):
    from card_grading import catalogue, library_state, page_identity

    api = app.CardApp(library)
    api.guide()
    cid = "box01-0001"
    try:
        api.update_card(cid, {"note": "first"})
        changes = library_state.CardChanges()
        initial = api.state(changes=changes, base="v1")
        original = initial["cards"][0]
        calls = []
        review = page_identity.review
        monkeypatch.setattr(page_identity, "review", lambda *a, **kw: calls.append(1) or review(*a, **kw))
        reply = api.update_card(cid, {"note": "moved to the shelf", "_version": original["edit_version"]})
        reply.pop("activity_id")
        with monkeypatch.context() as patch:
            patch.setattr(api, "waiting", lambda *a, **kw: pytest.fail("Reviewed media again after a note edit"))
            assert api.job_progress()["queue"] == initial["queue"]
        fast = api.state()
        assert not calls
        assert reply == fast["cards"][0] and reply["edit_version"] != original["edit_version"]
        # Incremental transport must agree with hashing the entire detached snapshot.
        delta = api.state(changes=changes, base=initial["cards_token"])
        assert delta["cards_delta"]["changed"] == [reply]
        assert delta["cards_token"] == library_state.CardChanges().encode(fast, "v1")["cards_token"]
        api._display = library_state.DisplayCache()
        cold = api.state()
        assert calls
        for key in ("cards", "home", "identity_queue", "rescan_center", "scan_repairs", "queue", "totals",
                    "submission", "sets", "stale_measurements", "stale_by_batch"):
            assert fast[key] == cold[key], key

        calls.clear()
        catalogue.commit_review(library, lambda db: db.execute("INSERT INTO meta VALUES ('extra', '1')"))
        api.update_card(cid, {"note": "a new revision"})
        assert calls
        api.state()
        calls.clear()
        other = library / cold["cards"][1]["front_file"]
        other.write_bytes(other.read_bytes() + b"changed")
        api.update_card(cid, {"note": "another card was changed"})
        assert calls
        api.state()
        calls.clear()
        api.update_card(cid, {"note": capture.MISSING_PAGE})
        assert calls and api.state()["cards"][0]["note"] == capture.MISSING_PAGE
    finally:
        api.close()


def test_display_tracks_attempted_work_and_price_retries_without_a_catalogue_change(library, monkeypatch):
    columns, rows = app.read_catalogue(library)
    rows[0]["card_code"] = "1975 TOPPS 42"
    app.write_catalogue(library, columns, rows)
    api = app.CardApp(library)
    try:
        api.guide()
        api.state()  # The first read can finish importing the edited catalogue.
        first = api.state()
        first["totals"]["cards"] = -1
        first["submission"].clear()
        monkeypatch.setattr(api, "_display_cards", lambda *args: pytest.fail("Unexpected catalogue change"))
        cid = api.waiting(rows)[app.STEP_MEASURE][0]["card_id"]
        api._gave_up[app.STEP_MEASURE].add(cid)
        api._price_retry.touch()
        current = api.state()
        assert current["totals"]["cards"] == len(rows) and "cards" in current["submission"]
        assert current["queue"]["waiting"][app.STEP_PRICE] == 1
        assert current["queue"]["waiting"][app.STEP_MEASURE] == first["queue"]["waiting"][app.STEP_MEASURE] - 1
        assert current["queue"] == api.queue_state()
        with monkeypatch.context() as patch:
            patch.setattr(api, "waiting", lambda *a, **kw: pytest.fail("Repeated evidence review during a poll"))
            assert api.job_progress()["queue"] == current["queue"]
            api._price_retry.unlink()
            api._gave_up[app.STEP_MEASURE].clear()
            assert api.job_progress()["queue"] == first["queue"]
        assert api.state()["queue"] == first["queue"] == api.queue_state()
    finally:
        api.close()


def test_progress_before_opening_the_library_checks_media_and_coalesces_pollers(library, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    api = app.CardApp(library)
    try:
        api.guide()
        _, rows = app.read_catalogue(library)
        expected = api.queue_state()
        calls, waiting = [], api.waiting
        monkeypatch.setattr(api, "waiting", lambda *a, **kw: calls.append(1) or waiting(*a, **kw))
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = [future.result(timeout=10) for future in [pool.submit(api.job_progress) for _ in range(3)]]
        assert all(result["queue"] == expected for result in results) and len(calls) == 1
        # A byte change can preserve both file length and mtime.
        page = library / rows[0]["front_file"]
        raw, old = page.read_bytes(), page.stat()
        page.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        os.utime(page, ns=(old.st_atime_ns, old.st_mtime_ns))
        changed = api.job_progress()
        assert len(calls) == 2 and changed["queue"] == api.queue_state()
        page.write_bytes(raw)
        assert api.job_progress()["queue"] == expected
        # Queue display data cannot select work for an actual worker.
        calls.clear()
        api.queue_state()
        assert calls
    finally:
        api.close()


def test_progress_does_not_reuse_a_review_if_the_media_tree_changed_during_it(library, monkeypatch):
    api = app.CardApp(library)
    try:
        api.guide()
        app.read_catalogue(library)
        calls, waiting = [], api.waiting

        def review(*args, **kwargs):
            result = waiting(*args, **kwargs)
            if not calls:
                (library / "images" / "companion.jpg").write_bytes(b"new companion")
            calls.append(1)
            return result

        monkeypatch.setattr(api, "waiting", review)
        for _ in range(3):
            api.job_progress()
        assert len(calls) == 2  # the third request can reuse the stable second result
    finally:
        api.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin bulk directory metadata")
def test_mac_snapshot_covers_new_files_and_cannot_reuse_links_or_archives(tmp_path, monkeypatch):
    from card_grading import evidence_checks, library_state, mac_media

    (tmp_path / "originals").mkdir()
    folder = tmp_path / "images" / "Boîte 1"
    folder.mkdir(parents=True)
    paths = [folder / f"{n:04d}.jpg" for n in range(256)]
    for path in paths:
        path.write_bytes(b"a")
    archives = []
    monkeypatch.setattr(evidence_checks, "_media_paths", lambda *_: (paths, archives))

    def snapshot():
        return library_state.media_snapshot(tmp_path, "same revision")

    before = snapshot()
    assert before[1] and before == snapshot() and mac_media.tree(tmp_path, 128) is None
    saved = paths[-1].stat()
    paths[-1].write_bytes(b"b")
    os.utime(paths[-1], ns=(saved.st_atime_ns, saved.st_mtime_ns))
    changed = snapshot()
    assert before[0] != changed[0] and before[1] != changed[1]
    extra = tmp_path / "originals" / "added.jpg"
    extra.write_bytes(b"new")
    assert snapshot() != changed
    extra.unlink()
    extra.hardlink_to(paths[0])
    assert snapshot()[1] is None
    extra.unlink()
    extra.symlink_to(folder)
    assert snapshot()[1] is None
    extra.unlink()
    assert snapshot()[1]
    archives.append(tmp_path / "manifest.json")
    assert snapshot()[1] is None
