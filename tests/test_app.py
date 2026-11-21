import base64
import io
import json
import re
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, capture, identify  # noqa: E402

BORDER = (245, 245, 238)


def make_card(color, size=(750, 1050), left=30, right=50):
    card = Image.new("RGB", size, BORDER)
    card.paste(color, (left, 40, size[0] - right, size[1] - 40))
    return card


@pytest.fixture
def library(tmp_path):
    """A library with three scanned cards, and the folder their scans were imported from."""
    scans = tmp_path / "scans"
    scans.mkdir()
    for number, color in enumerate([(180, 40, 40), (40, 90, 170), (60, 140, 70)], start=1):
        make_card(color).save(scans / f"card{number}.jpg", dpi=(300, 300))
        make_card((90, 90, 90)).save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    library = tmp_path / "library"
    capture.import_folder(scans, library, "box01")
    # the tests say themselves when cards are to be read after a scan, and nothing is to pop up on the Mac
    app.save_settings(library, {"auto": False, "notify": False})
    return library


@pytest.fixture
def server(library):
    server = app.make_server(library, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url, body=None, headers=None, method=None):
    """The status and the JSON answer of a request (a POST when it has a body)."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, headers or {}, method=method)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def wait_for_job(server):
    for _ in range(200):
        job = call(server + "/api/job")[1]
        if job["state"] != "running":
            return job
        threading.Event().wait(0.05)
    raise AssertionError("the job did not finish")


def test_clean_field():
    assert app.clean_field("value", "$1,234.5") == "1234.50"
    assert app.clean_field("own_grade", "08") == "8"
    assert app.clean_field("player", "  nolan   ryan ") == "NOLAN RYAN"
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
        assert b"<title>Cards</title>" in response.read()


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
    assert call(server + "/api/scan", {"batch": "box01"})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and "The card scanner was not found" in job["message"]
    monkeypatch.setattr(capture, "find_scanner", lambda: "epsonds:libusb:001:004")
    assert call(server + "/api/scan", {"batch": "box01"})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "done" and job["message"].startswith("1 card added to box01")
    _, rows = app.read_catalogue(library)
    assert len(rows) == 4 and rows[3]["centering_worst"]


def test_a_failed_job_says_why(server, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert call(server + "/api/import", {"batch": "box02", "folder": str(empty)})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and "No scans found" in job["message"]
    assert call(server + "/api/import", {"batch": "box02", "folder": str(tmp_path / "missing")})[0] == 400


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


def photo_card(seed):
    """A card whose inside is a picture of many colours, as a front is."""
    hues = Image.linear_gradient("L").rotate(seed * 37).resize((670, 970))
    full = Image.new("L", hues.size, 255)
    card = make_card((0, 0, 0))
    card.paste(Image.merge("HSV", (hues, full, full)).convert("RGB"), (30, 40))
    return card


def print_card():
    """A card whose inside is lines of small print in one ink, as a back is."""
    card = make_card((215, 190, 60))
    for top in range(60, 990, 12):
        card.paste((30, 30, 30), (70, top, 680, top + 5))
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
        print_card().save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    capture.import_folder(scans, library, "box02")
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


def test_the_app_can_be_started_with_model_servers_of_its_own(library):
    servers = "http://localhost:8001,http://localhost:8002"
    assert app.CardApp(library, servers).state()["defaults"]["url"] == servers
    assert app.CardApp(library).state()["defaults"]["url"] == "http://localhost:8001"


def test_a_corrected_card_loses_the_prices_of_the_card_it_was_taken_for(server, library):
    columns, rows = app.read_catalogue(library)
    rows[0].update(year="1981", brand="FLEER", card_number="140", player="FERNANDO VALENZUELA",
                   card_code="1981-FLEER-140-VALENZUELA", price_psa9="60.00", price_psa10="668.81",
                   price_product="price guide: FERNANDO VALENZUELA #140", priced_at="2026-11-16")
    app.write_catalogue(library, columns, rows)
    # the page is told what grading the card is judged by: a 9 at most, whatever a 10 sells for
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


def test_a_request_that_is_too_large_or_meets_a_missing_file_is_answered(server, library):
    (library / "images/box01/box01-0001_front.jpg").unlink()
    status, answer = call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 180})
    assert status == 500 and "FileNotFoundError" in answer["error"]
    # refused before it is read: what the request says of its own length is enough
    assert call(server + "/api/card/box01-0002", {"note": "x"}, {"Content-Length": "2000000"})[0] == 413
    assert call(server + "/api/card/box01-0002", {"note": "x"}, {"Content-Length": "-1"})[0] == 413


def test_settings_are_kept_with_the_library(server, library):
    assert call(server + "/api/state")[1]["settings"] == app.DEFAULT_SETTINGS | {"auto": False, "notify": False}
    status, settings = call(server + "/api/settings", {"keep_value": 2, "auto": True})
    assert status == 200 and (settings["keep_value"], settings["auto"], settings["fee"]) == (2.0, True, 25.0)
    assert app.load_settings(library)["keep_value"] == 2.0
    assert call(server + "/api/settings", {"fee": -1})[0] == 400
    assert call(server + "/api/settings", {"auto": "yes"})[0] == 400
    assert call(server + "/api/settings", {"colour": 3})[0] == 400


def test_new_cards_are_read_priced_and_named_for_setting_aside(server, library, tmp_path, monkeypatch):
    from card_grading import sets
    sets.add_set(library, "1981", "Fleer", ["Nolan Ryan #57|12.00|50.00|363.64", "Dave Frost #275|0.99|7.46|42.11",
                                            "Tom Seaver #200|1.44|13.28|40.84"])
    names = iter(["DAVE FROST", "NOLAN RYAM", "TOM SEAVER"])
    numbers = {"DAVE FROST": "275", "NOLAN RYAM": "57", "TOM SEAVER": "200"}

    def read(row, *args, **more):
        player = next(names)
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
        make_card((90, 90, 90)).save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    assert call(server + "/api/import", {"batch": "box02", "folder": str(scans), "url": "http://localhost:1"})[0] == 200
    job = wait_for_job(server)

    # one press: scanned, read, held against the set (RYAM is Ryan), priced, and the card of value named by its place
    assert job["state"] == "done" and job["message"].startswith("3 cards added to box02; 3 of 3 identified")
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
    monkeypatch.setattr(identify, "RETRY_PAUSE_SECONDS", 0)
    app.save_settings(library, {"auto": True})
    scans = tmp_path / "more"
    scans.mkdir()
    make_card((30, 90, 170)).save(scans / "card.jpg", dpi=(300, 300))
    call(server + "/api/import", {"batch": "box02", "folder": str(scans), "single_sided": True,
                                  "url": "http://127.0.0.1:9"})                  # nothing answers there
    job = wait_for_job(server)
    assert job["state"] == "done" and job["message"].startswith("1 card added to box02")
    assert "1 card could not be read yet, as the card readers did not answer" in job["message"]
    assert job["problem"] == "1 card could not be read: the card readers did not answer"
    _, rows = app.read_catalogue(library)
    assert len(rows) == 4 and not rows[3].get("card_code") and not rows[3].get("identify_note")   # for the next time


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

    def spy(scans, dpi=300.0):
        measured.append(len(scans))
        return assess_scans(scans, dpi)

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "DEFAULT_WORKERS", 1)
    monkeypatch.setattr(app.condition, "assess_scans", spy)
    call(server + "/api/process", {"url": "http://localhost:1"})
    assert wait_for_job(server)["state"] == "done"
    app.save_settings(library, {"auto": True, "notify": False})

    # the same three cards go through once more, as a second look
    assert call(server + "/api/import", {"batch": "box01", "folder": str(tmp_path / "scans"), "second_look": True,
                                         "url": "http://localhost:1"})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "done", job
    assert "3 of 3 cards of the second look joined to their first scans and measured on both" in job["message"]
    assert "to set aside" not in job["message"].replace("none to set aside", "")      # a second scan is no further card
    rows = capture.read_catalogue(library / "cards.csv")[1]
    assert [(row["same_as"], row["duplicate"], row[duplicates.SECOND_LOOK_COLUMN]) for row in rows[3:]] == [
        ("box01-0001", "rescan", ""), ("box01-0002", "rescan", ""), ("box01-0003", "rescan", "")]
    assert measured == [1, 1, 1, 2, 2, 2]         # the new scans by themselves, then each card on both its scans
    state = call(server + "/api/state")[1]
    assert state["sets"][0]["have"] == 3 and state["sets"][0]["copies"] == 3            # still three cards

    # said to be another copy after all: each scan is measured by itself again
    call(server + "/api/duplicates", {"card_ids": ["box01-0004"], "duplicate": "copy"})
    assert measured[6:] == [1, 1] and capture.read_catalogue(library / "cards.csv")[1][3]["duplicate"] == "copy"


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

    def spy(scans_arg, dpi=300.0):
        measured.append(len(scans_arg))
        return assess_scans(scans_arg, dpi)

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


def test_scanners_endpoint(server, monkeypatch):
    monkeypatch.setattr(capture, "list_scanners", lambda: [
        {"device": "epsonds:libusb:001:004", "label": "epsonds:libusb:001:004", "preferred": True},
    ])
    status, data = call(server + "/api/scanners")
    assert status == 200
    assert data["scanners"][0]["device"] == "epsonds:libusb:001:004"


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


def test_failed_scans_list_retry_and_delete(server, library):
    kept = library / capture.FAILED_SCANS_DIR / "box02-20261119-120000"
    kept.mkdir(parents=True)
    make_card((120, 40, 160)).save(kept / "page_0001.tif", dpi=(300, 300))
    make_card((90, 90, 90)).save(kept / "page_0002.tif", dpi=(300, 300))
    capture._save_failed_meta(library, kept.name, {"dpi": 300, "turned_sides": ["front"], "single_sided": False})

    extra = library / capture.FAILED_SCANS_DIR / "box03-20261119-120500"
    extra.mkdir(parents=True)
    make_card((40, 120, 160)).save(extra / "page_0001.tif", dpi=(300, 300))

    status, listed = call(server + "/api/failed_scans")
    assert status == 200 and {item["name"] for item in listed} == {kept.name, extra.name}
    assert call(server + "/api/failed_scans/delete", {"name": "../images"})[0] == 400

    status, deleted = call(server + "/api/failed_scans/delete", {"name": extra.name})
    assert status == 200 and deleted == {"deleted": extra.name} and not extra.exists()

    status, _ = call(server + "/api/failed_scans/retry", {"name": kept.name})
    assert status == 200
    job = wait_for_job(server)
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


def test_index_html_api_and_field_contract():
    html = app.INDEX_FILE.read_text()
    fields = set(re.findall(r'data-field="([^"]+)"', html))
    assert fields and fields <= set(app.EDITABLE_FIELDS)
    assert "/api/train" not in html
    assert "grade_estimate" not in html
    assert "tensorflow" not in html.lower()
    # Every static /api/... endpoint referenced in index.html must be registered in app.py
    static_endpoints = set(re.findall(r'["\'](/api/[a-z_/]+)["\']', html))
    app_source = (app.INDEX_FILE.parent.parent / "app.py").read_text()
    for endpoint in static_endpoints:
        assert endpoint in app_source, f"{endpoint} referenced in index.html but missing from app.py"


def _encode_card(color):
    buf = io.BytesIO()
    make_card(color).save(buf, "JPEG", quality=92, dpi=(300, 300))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_ping_and_upload_cards(server, library):
    status, ping = call(server + "/api/ping")
    assert status == 200
    assert ping["ok"] is True and ping["app"] == "card-grading" and ping["cards"] == 3 and not ping["auth_required"]

    # Reject bad uploads cleanly before starting a job
    assert call(server + "/api/upload", {"batch": "box02", "cards": []})[0] == 400
    assert call(server + "/api/upload", {"batch": "box02", "cards": [{"front": "not-base64!!!"}]})[0] == 400

    # Duplex upload (front + back) with data URI prefix
    front_b64 = "data:image/jpeg;base64," + _encode_card((170, 50, 50))
    back_b64 = _encode_card((85, 85, 85))
    status, _ = call(server + "/api/upload", {"batch": "ios01", "cards": [{"front": front_b64, "back": back_b64}]})
    assert status == 200
    job = wait_for_job(server)
    assert job["state"] == "done" and "1 card added to ios01" in job["message"]
    _, rows = app.read_catalogue(library)
    uploaded = [row for row in rows if row["batch"] == "ios01"]
    assert len(uploaded) == 1 and uploaded[0]["front_file"] and uploaded[0]["back_file"]

    # Single-sided upload (front only)
    status, _ = call(server + "/api/upload", {"batch": "ios01", "cards": [{"front": _encode_card((50, 120, 180))}]})
    assert status == 200
    assert wait_for_job(server)["state"] == "done"
    _, rows = app.read_catalogue(library)
    assert len([row for row in rows if row["batch"] == "ios01"]) == 2


def test_optional_bearer_token_protects_lan_server(library):
    srv = app.make_server(library, host="127.0.0.1", port=0, token="secret-123")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        # /api/ping remains reachable for Bonjour discovery and advertises auth_required=True
        status, ping = call(base + "/api/ping")
        assert status == 200 and ping["auth_required"] is True
        # Protected endpoints require Authorization: Bearer <token>
        assert call(base + "/api/state")[0] == 401
        assert call(base + "/api/state", headers={"Authorization": "Bearer wrong"})[0] == 401
        status, state = call(base + "/api/state", headers={"Authorization": "Bearer secret-123"})
        assert status == 200 and len(state["cards"]) == 3
    finally:
        srv.shutdown()
        srv.server_close()


def test_triage_bulk_endpoint_and_card_view_rarity_fields(server, library, monkeypatch):
    # clean_field validation for triage
    for valid in ("", "evaluate", "rescan_600", "submit", "pass", "SUBMIT"):
        assert app.clean_field("triage", valid) == valid.lower()
    with pytest.raises(app.ApiError):
        app.clean_field("triage", "invalid_stage")

    # Seed a high-upside pre-1980 vintage card so card_view populates rarity + opportunity fields
    columns, rows = app.read_catalogue(library)
    rows[0].update(
        year="1975", brand="TOPPS MINI", card_number="590", player="CESAR CEDENO",
        card_code="1975-TOPPSMINI-590-CEDENO", card_size="mini",
        centering_worst="57", condition_grade="9",
        price_ungraded="2.38", price_psa9="1495.00",
    )
    rows[1].update(
        year="1981", brand="FLEER", card_number="87", player="GRAIG NETTLES",
        card_code="1981-FLEER-87-NETTLES", price_ungraded="2.73", price_dearest="11.42",
    )
    app.write_catalogue(library, columns, rows)

    status, state = call(server + "/api/state")
    assert status == 200
    cedeno, nettles = state["cards"][0], state["cards"][1]
    assert cedeno["opportunity_score"] >= 80
    assert "PSA 9" in cedeno["opportunity_reason"]
    assert "Vintage Mini" in cedeno["scarcity_tags"] and "Low-Pop Multiplier" in cedeno["scarcity_tags"]
    assert cedeno["upside_grade"] == "9" and cedeno["upside_price"] == "1495.00"
    assert cedeno["triage"] == ""
    assert "Variation / Error" in nettles["scarcity_tags"]
    assert "Craig" in nettles["variation_hint"]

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

    # Inspect endpoint: measured front returns pixel borders & 0..100 ratios with method & confidence
    status, geom = call(server + "/api/card/box01-0001/inspect")
    assert status == 200
    assert geom == {
        "measured": True, "width": 750, "height": 1050,
        "left": 30, "right": 50, "top": 40, "bottom": 40,
        "left_ratio": 37.5, "top_ratio": 50.0,
        "method": "classic", "confidence": 1.0,
    }
    assert call(server + "/api/card/box01-9999/inspect")[0] == 404

    # Unmeasurable full-bleed card returns measured: False with width & height
    Image.new("RGB", (750, 1050), (120, 40, 40)).save(library / "images/box01/box01-0003_front.jpg", dpi=(300, 300))
    status, unmeasured = call(server + "/api/card/box01-0003/inspect")
    assert status == 200 and unmeasured == {"measured": False, "width": 750, "height": 1050}

    # Submission CSV: exports only non-rescan cards with triage == "submit"
    columns, rows = app.read_catalogue(library)
    rows[0].update(
        year="1975", brand="TOPPS MINI", card_number="228", player="GEORGE BRETT",
        card_code="1975-TOPPSMINI-228-BRETT",
        centering_left_right="48/52", centering_top_bottom="50/50", centering_worst="52",
        condition_grade="8", price_ungraded="75.00", price_psa8="1150.00",
        triage="submit", note="clean corners",
    )
    rows[1].update(
        year="1975", brand="TOPPS MINI", card_number="228", player="GEORGE BRETT",
        duplicate="rescan", same_as="box01-0001", triage="submit",
    )
    rows[2].update(year="1981", brand="FLEER", card_number="650", player="REGGIE JACKSON", triage="evaluate")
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
    assert parsed[0]["judged_price"] == "1150.00"
    assert parsed[0]["est_fee"] == "25.00"
    assert parsed[0]["est_net_gain"] == "1050.00"
    assert parsed[0]["note"] == "clean corners"


def _make_gradient_border_card(left=32, right=52, top=46, bottom=54, size=(500, 700)):
    """Multi-colour smooth gradient border where classic plain-border centering returns None."""
    import cv2
    import numpy as np

    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn, yn = xx / max(1, w - 1), yy / max(1, h - 1)
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = 35.0 + 200.0 * yn
    arr[:, :, 1] = 70.0 + 135.0 * (1.0 - np.abs(2.0 * xn - 1.0))
    arr[:, :, 2] = 220.0 - 175.0 * yn
    img = np.clip(arr, 0, 255).astype(np.uint8)
    pw, ph = w - left - right, h - top - bottom
    pic = np.zeros((ph, pw, 3), dtype=np.uint8)
    pic[: ph // 2] = (85, 140, 205)
    pic[ph // 2 :] = (55, 120, 62)
    cv2.circle(pic, (pw // 2, ph // 2), min(pw, ph) // 4, (220, 65, 55), -1)
    cv2.rectangle(pic, (pw // 6, ph // 8), (pw // 3, ph // 4), (240, 205, 45), -1)
    img[top : h - bottom, left : w - right] = pic
    return Image.fromarray(img)


def _encode_pil_jpeg(img, quality=92):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality, dpi=(300, 300))
    return buf.getvalue()


def test_state_ev_ai_summary_and_universal_centering_fallback(server, library):
    from card_grading import ai_inspect, centering

    # Classic vs universal=True on non-plain gradient-border card
    grad = _make_gradient_border_card(left=32, right=52, top=46, bottom=54)
    assert centering.measure_centering(grad) is None
    uni = centering.measure_centering(grad, universal=True)
    assert uni is not None
    assert abs(uni.left - 32) <= 4 and abs(uni.right - 52) <= 4
    assert abs(uni.top - 46) <= 4 and abs(uni.bottom - 54) <= 4

    # Seed priced card so EV fields populate, and verify /api/state does NOT create sqlite files
    columns, rows = app.read_catalogue(library)
    rows[0].update(
        year="1981", brand="FLEER", card_number="57", player="NOLAN RYAN",
        card_code="1981-FLEER-57-RYAN", centering_worst="55", condition_grade="9",
        price_ungraded="12.00", price_psa8="30.00", price_psa9="120.00", price_psa10="500.00",
    )
    app.write_catalogue(library, columns, rows)

    status, state = call(server + "/api/state")
    assert status == 200
    assert not (library / ai_inspect.DB_FILE).exists()
    card0 = state["cards"][0]
    for key in (
        "ev_net", "ev_expected_value", "ev_likely_grade", "ev_prob_profitable",
        "ev_downside_risk", "ev_action", "ev_action_reason", "grade_probs",
        "ai_inspected", "ai_mode", "ai_defects_count", "ai_summary",
        "ai_variation_status", "ai_variation_evidence", "ai_inspected_at",
        "has_surface_relief",
    ):
        assert key in card0, f"missing {key} on /api/state card"
    assert isinstance(card0["ev_likely_grade"], int) and 6 <= card0["ev_likely_grade"] <= 10
    assert isinstance(card0["grade_probs"], dict) and set(card0["grade_probs"]) == {"6", "7", "8", "9", "10"}
    assert card0["ev_action"] in ai_inspect.RECOMMENDED_ACTIONS
    assert card0["ai_inspected"] is False
    assert card0["has_surface_relief"] is False

    # Replace card 2 front with a gradient-border card so GET /api/card/<id>/inspect falls back to universal centering
    grad.save(library / "images/box01/box01-0002_front.jpg", dpi=(300, 300))
    status, geom = call(server + "/api/card/box01-0002/inspect")
    assert status == 200
    assert geom["measured"] is True
    assert geom["method"] == "universal_frame"
    assert 0.3 <= geom["confidence"] <= 1.0
    assert abs(geom["left"] - 32) <= 4 and abs(geom["right"] - 52) <= 4
    assert "left_ratio" in geom and "top_ratio" in geom


def test_ai_inspect_endpoints_and_batch_job(server, library, monkeypatch):
    from card_grading import ai_inspect, local_ai

    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(local_ai, "discover_ai_endpoints", lambda *args, **kwargs: [])

    # Seed card 1 with a valuable profile so batch_inspect picks it up
    columns, rows = app.read_catalogue(library)
    rows[0].update(
        year="1975", brand="TOPPS MINI", card_number="590", player="CESAR CEDENO",
        card_code="1975-TOPPSMINI-590-CEDENO", card_size="mini",
        centering_worst="56", condition_grade="9",
        price_ungraded="3.00", price_psa9="1200.00",
    )
    app.write_catalogue(library, columns, rows)

    # GET before inspecting returns report=None without creating sqlite
    status, before = call(server + "/api/card/box01-0001/ai_inspect")
    assert status == 200
    assert before["ok"] is True and before["card_id"] == "box01-0001"
    assert before["report"] is None
    assert before["ev"]["most_likely_grade"] in range(6, 11)
    assert before["has_surface_relief"] is False
    assert before["surface_sweep"] is None
    assert not (library / ai_inspect.DB_FILE).exists()

    # POST runs offline_cv fallback + vision_pro surface anomaly detection and persists report
    status, created = call(server + "/api/card/box01-0001/ai_inspect", {})
    assert status == 200
    assert created["ok"] is True and created["card_id"] == "box01-0001"
    assert created["report"]["mode"] == "offline_cv"
    assert created["report"]["cached"] is False
    assert created["surface"]["mode"] == "standalone_cv"
    assert 1.0 <= created["surface"]["surface_score"] <= 10.0
    assert created["card"]["ai_inspected"] is True
    assert created["card"]["ai_mode"] == "offline_cv"

    # GET now hits the SQLite inspection cache
    status, cached = call(server + "/api/card/box01-0001/ai_inspect")
    assert status == 200
    assert cached["report"] is not None
    assert cached["report"]["mode"] == "offline_cv"
    assert cached["report"]["card_id"] == "box01-0001"

    # Second POST without force returns cached=True
    status, again = call(server + "/api/card/box01-0001/ai_inspect", {"force": False})
    assert status == 200 and again["report"]["cached"] is True

    # /api/state now reflects ai_inspected=True for card 1
    state = call(server + "/api/state")[1]
    assert state["cards"][0]["ai_inspected"] is True
    assert state["cards"][1]["ai_inspected"] is False

    # Batch inspect background job
    status, job_start = call(server + "/api/ai/batch_inspect", {"min_score": 0, "limit": 5, "box": "box01"})
    assert status == 200 and job_start["state"] == "running"
    job = wait_for_job(server)
    assert job["state"] == "done" and "AI inspected" in job["message"]
    assert call(server + "/api/card/box01-0002/ai_inspect")[1]["report"] is not None

    # Error handling: missing card and invalid provider
    assert call(server + "/api/card/box01-9999/ai_inspect")[0] == 404
    assert call(server + "/api/card/box01-0001/ai_inspect", {"provider": "unknown_provider"})[0] == 400


def test_heatmap_and_surface_sweep_endpoints(server, library):
    import numpy as np

    # Heatmap JPEG with ETag + 304 Not Modified and disk caching under .thumbs/
    hm_url = server + "/image/heatmap/box01-0001/front"
    with urllib.request.urlopen(hm_url) as response:
        assert response.status == 200
        assert response.headers.get("Content-Type") == "image/jpeg"
        etag = response.headers.get("ETag")
        assert etag
        with Image.open(io.BytesIO(response.read())) as img:
            assert img.format == "JPEG" and img.width > 0 and img.height > 0
    assert (library / ".thumbs" / "heatmap_box01-0001_front.jpg").is_file()

    req_304 = urllib.request.Request(hm_url, headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req_304)
    assert exc.value.code == 304

    assert call(server + "/image/heatmap/box01-0001/side")[0] == 400
    assert call(server + "/image/heatmap/box01-9999/front")[0] == 404

    # Surface relief returns 404 before a sweep is uploaded
    assert call(server + "/image/surface_relief/box01-0001")[0] == 404
    # Validation: < 2 frames or invalid base64 rejected with 400
    assert call(server + "/api/card/box01-0001/surface_sweep", {"frames": []})[0] == 400
    assert call(server + "/api/card/box01-0001/surface_sweep", {"frames": ["only-one"]})[0] == 400
    assert call(server + "/api/card/box01-0001/surface_sweep", {"frames": ["bad!!!", "bad!!!"]})[0] == 400
    assert call(server + "/api/card/box01-9999/surface_sweep", {"frames": ["a", "b"]})[0] == 404

    # Build 3 synthetic angle-lit frames (base card + shifting glare gradient)
    base = np.asarray(make_card((170, 50, 50), size=(300, 420), left=20, right=20), dtype=np.float32)
    yy, xx = np.mgrid[0:420, 0:300].astype(np.float32)
    frames_b64 = []
    for idx, shift in enumerate((-1.0, 0.0, 1.0)):
        glare = 12.0 * shift * ((xx / 300.0) - 0.5) + 6.0 * ((yy / 420.0) - 0.5)
        lit = Image.fromarray(np.clip(base + glare[:, :, None], 0, 255).astype(np.uint8))
        encoded = base64.b64encode(_encode_pil_jpeg(lit)).decode("ascii")
        if idx == 0:
            encoded = "data:image/jpeg;base64," + encoded
        frames_b64.append(encoded)

    status, swept = call(server + "/api/card/box01-0001/surface_sweep", {"frames": frames_b64})
    assert status == 200
    assert swept["ok"] is True and swept["card_id"] == "box01-0001"
    assert swept["relief_url"] == "/image/surface_relief/box01-0001"
    assert swept["sweep"]["frame_count"] == 3
    assert "relief_jpeg" not in swept["sweep"]
    assert (library / ".surface" / "box01-0001_relief.jpg").is_file()
    assert (library / ".surface" / "box01-0001_sweep.json").is_file()

    # GET /image/surface_relief/<id> returns 200 JPEG + ETag / 304
    relief_url = server + "/image/surface_relief/box01-0001"
    with urllib.request.urlopen(relief_url) as response:
        assert response.status == 200
        assert response.headers.get("Content-Type") == "image/jpeg"
        relief_etag = response.headers.get("ETag")
        assert relief_etag
        with Image.open(io.BytesIO(response.read())) as img:
            assert img.format == "JPEG"
    req_relief_304 = urllib.request.Request(relief_url, headers={"If-None-Match": relief_etag})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req_relief_304)
    assert exc.value.code == 304

    # /api/state and GET /api/card/<id>/ai_inspect now report has_surface_relief=True & saved sweep
    state = call(server + "/api/state")[1]
    assert state["cards"][0]["has_surface_relief"] is True
    assert state["cards"][1]["has_surface_relief"] is False
    ai_get = call(server + "/api/card/box01-0001/ai_inspect")[1]
    assert ai_get["has_surface_relief"] is True
    assert ai_get["surface_sweep"]["frame_count"] == 3


def test_embeddings_index_search_similar_and_duplicates_verify(server, library):
    from card_grading import embeddings

    # GET /api/embeddings/stats before indexing must NOT create embeddings.sqlite
    status, empty_stats = call(server + "/api/embeddings/stats")
    assert status == 200
    assert empty_stats["ok"] is True and empty_stats["indexed"] == 0 and empty_stats["total_cards"] == 0
    assert not (library / embeddings.INDEX_FILE).exists()

    # POST /api/embeddings/index (sync=True) indexes all 3 cards inline
    status, indexed = call(server + "/api/embeddings/index", {"sync": True})
    assert status == 200
    assert indexed["ok"] is True
    assert indexed["result"]["indexed"] == 3
    assert indexed["stats"]["total_cards"] == 3
    assert (library / embeddings.INDEX_FILE).is_file()

    # GET /api/embeddings/stats reflects the indexed cards
    status, stats = call(server + "/api/embeddings/stats")
    assert status == 200
    assert stats["indexed"] == 3 and stats["total_cards"] == 3 and stats["dim"] == 512

    # POST /api/embeddings/search with JSON base64 (and data URL prefix) finds the matching red card first
    query_bytes = (library / "images/box01/box01-0001_front.jpg").read_bytes()
    query_b64 = "data:image/jpeg;base64," + base64.b64encode(query_bytes).decode("ascii")
    status, found = call(server + "/api/embeddings/search", {"image_b64": query_b64, "top_k": 3})
    assert status == 200
    assert found["ok"] is True and len(found["matches"]) == 3
    assert found["matches"][0]["card_id"] == "box01-0001"
    assert found["matches"][0]["similarity"] >= 0.98

    # POST /api/embeddings/search also accepts raw JPEG bytes
    raw_req = urllib.request.Request(
        server + "/api/embeddings/search?top_k=2",
        data=query_bytes,
        headers={"Content-Type": "image/jpeg"},
        method="POST",
    )
    with urllib.request.urlopen(raw_req) as response:
        assert response.status == 200
        raw_found = json.load(response)
    assert raw_found["ok"] is True and len(raw_found["matches"]) == 2
    assert raw_found["matches"][0]["card_id"] == "box01-0001"

    # GET /api/card/<id>/similar returns other cards ranked by visual similarity
    status, sim = call(server + "/api/card/box01-0001/similar?top_k=2")
    assert status == 200
    assert sim["ok"] is True and sim["card_id"] == "box01-0001"
    assert len(sim["matches"]) == 2
    assert all(m["card_id"] != "box01-0001" for m in sim["matches"])
    assert call(server + "/api/card/box01-9999/similar")[0] == 404

    # POST /api/embeddings/index async background job (sync=False)
    status, job_info = call(server + "/api/embeddings/index", {"force": False})
    assert status == 200 and job_info["state"] == "running"
    assert wait_for_job(server)["state"] == "done"

    # POST /api/duplicates/verify with explicit pair AND with single card_id auto-resolving same_as
    status, verified = call(
        server + "/api/duplicates/verify",
        {"card_id_a": "box01-0001", "card_id_b": "box01-0002"},
    )
    assert status == 200
    assert verified["ok"] is True
    assert verified["card_id_a"] == "box01-0001" and verified["card_id_b"] == "box01-0002"
    comp = verified["comparison"]
    assert comp["verdict"] in ("same_physical_card", "different_copy", "different_card", "inconclusive")
    assert 0.0 <= comp["micro_match_score"] <= 1.0

    # Auto-resolve same_as partner via single card_id
    columns, rows = app.read_catalogue(library)
    rows[1]["same_as"] = "box01-0001"
    app.write_catalogue(library, columns, rows)
    status, auto_v = call(server + "/api/duplicates/verify", {"card_id": "box01-0002"})
    assert status == 200
    assert auto_v["card_id_a"] == "box01-0002" and auto_v["card_id_b"] == "box01-0001"
    assert "verdict" in auto_v["comparison"] and "micro_match_score" in auto_v["comparison"]
    assert call(server + "/api/duplicates/verify", {"card_id": "box01-0003"})[0] == 400


def test_ai_status_config_no_secret_leakage_and_auth(library, monkeypatch):
    from card_grading import ai_inspect, embeddings, local_ai

    secret_val = "sk-test-super-secret-do-not-leak-9876543210"
    monkeypatch.setenv("OPENAI_API_KEY", secret_val)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(local_ai, "discover_ai_endpoints", lambda *args, **kwargs: [])

    srv = app.make_server(library, host="127.0.0.1", port=0, token="ai-secret-token")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    auth = {"Authorization": "Bearer ai-secret-token"}
    try:
        # Bearer token protects all new AI/embeddings/heatmap/relief endpoints
        assert call(base + "/api/ai/status")[0] == 401
        assert call(base + "/api/embeddings/stats")[0] == 401
        assert call(base + "/api/card/box01-0001/ai_inspect")[0] == 401
        assert call(base + "/image/heatmap/box01-0001/front")[0] == 401
        assert call(base + "/image/surface_relief/box01-0001")[0] == 401

        # GET /api/ai/status returns hardware, cloud booleans, embeddings, inspected_count without creating DBs
        status, report = call(base + "/api/ai/status", headers=auth)
        assert status == 200
        assert report["ok"] is True
        assert report["cloud_providers"]["openai"] is True
        assert report["cloud_providers"]["anthropic"] is False
        assert report["embeddings"]["indexed"] == 0
        assert report["inspected_count"] == 0
        assert secret_val not in json.dumps(report)
        assert not (library / ai_inspect.DB_FILE).exists()
        assert not (library / embeddings.INDEX_FILE).exists()

        # POST /api/ai/config persists safe preferences and strictly drops raw secrets
        status, updated = call(
            base + "/api/ai/config",
            {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "embedding_backend": "descriptor",
                "api_key": secret_val,
                "api_key_env": secret_val,
                "token": "ghp_anothersecret1234567890",
            },
            headers=auth,
        )
        assert status == 200
        assert updated["ok"] is True
        assert updated["config"]["provider"] == "openai"
        assert updated["config"]["model"] == "gpt-4o-mini"
        assert updated["config"]["embedding_backend"] == "descriptor"
        assert updated["config"]["api_key_env"] == "OPENAI_API_KEY"
        assert secret_val not in json.dumps(updated)
        raw_disk = (library / local_ai.AI_CONFIG_FILE).read_text(encoding="utf-8")
        assert secret_val not in raw_disk and "ghp_anothersecret" not in raw_disk

        # Path traversal attempts on card_id routes are rejected cleanly
        assert call(base + "/api/card/..%2Fcards.csv/ai_inspect", headers=auth)[0] == 400
        assert call(base + "/image/heatmap/..%2Fcards.csv/front", headers=auth)[0] == 400
        assert call(base + "/image/surface_relief/..%2Fcards.csv", headers=auth)[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()
