import csv
import json
import urllib.error

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import assess, capture, catalogue, identify, reader_images, sets  # noqa: E402
from independent_faces import linked_key

# the check itself: conftest.py stands in for it in every test
REAL_CHECK_READER = identify.check_reader

FRONT = {"player": "STEVE NICOSIA", "team": "Pirates", "position": "CATCHER"}
BACK = {"player": "STEVE NICOSIA", "team": "PIRATES\u2014CATCHER", "card_number": "371", "year": "\u00a9 1981",
        "brand": "FLEER CORP., PHILA. PA"}


def test_readings_are_tidied_into_a_code():
    row = identify.identity(FRONT, BACK)
    assert row == {"card_code": "1981-FLEER-371-NICOSIA", "year": "1981", "brand": "FLEER", "card_number": "371",
                   "player": "STEVE NICOSIA", "team": "Pirates", "player_position": "Catcher",
                   "identify_note": ""}

    # the back has the team in plain type; the script on the front is easily misread
    assert identify.identity(FRONT | {"team": "Meto"}, BACK | {"team": "METS-PITCHER"})["team"] == "Mets"
    assert identify.identity(FRONT | {"position": "FIRST BASE DH"}, BACK)["player_position"] == (
        "First Base DH")
    for printed, maker in (("THE TOPPS COMPANY, INC.", "TOPPS"), ("THE UPPER DECK COMPANY", "UPPER DECK"),
                           ("TOPPS CHEWING GUM, INC.", "TOPPS"), ("THE", "")):
        assert identify.identity(FRONT, BACK | {"brand": printed})["brand"] == maker
    # an answer that says that nothing could be read is no name
    for answer in ("Unknown", "N/A", "none"):
        row = identify.identity(FRONT | {"player": answer}, BACK | {"player": answer, "card_number": answer})
        assert (row["card_code"], row["player"]) == ("", "")
        assert "no player could be read" in row["identify_note"] and "no card number" in row["identify_note"]
    # however the apostrophe is typed, and with or without the accent: the same card
    codes = {identify.card_code("1988", "TOPPS", "204", name) for name in ("PAUL O'NEILL", "PAUL O\u2019NEILL")}
    assert codes == {"1988-TOPPS-204-ONEILL"}
    assert identify.card_code("1975", "TOPPS", "560", "TONY P\u00c9REZ") == "1975-TOPPS-560-PEREZ"
    assert identify.card_code("1989", "UPPER DECK", "1", "KEN GRIFFEY JR.") == "1989-UPPERDECK-1-GRIFFEY"
    assert identify.card_code("1989", "UPPER DECK", "", "KEN GRIFFEY JR.") == ""
    assert identify.identity(FRONT, BACK | {"card_number": "#305.3"})["card_number"] == "305.3"
    assert not identify.identity(FRONT, BACK | {"card_number": ".305"})["card_number"]


def test_names_of_the_two_sides_are_compared():
    # a different first name is noted; the surname, which the code holds, is the same
    row = identify.identity(FRONT | {"player": "WILLY MONTANEZ"}, BACK | {"player": "WILLIE MONTANEZ"})
    assert row["card_code"] == "1981-FLEER-371-MONTANEZ" and "WILLIE MONTANEZ" in row["identify_note"]

    # the fuller name is kept
    assert identify.identity(FRONT | {"player": "MUMPHREY"}, BACK | {"player": "JERRY MUMPHREY"})["player"] == (
        "JERRY MUMPHREY")

    # a different surname means that one side was misread: no code
    row = identify.identity(FRONT | {"player": "ROSS GRIMSLEY"}, BACK | {"player": "ROSS GRIMSLY"})
    assert row["card_code"] == "" and "differs" in row["identify_note"]


def test_what_cannot_be_read_leaves_the_card_without_a_code():
    row = identify.identity(FRONT, BACK | {"card_number": ".250", "year": ""})
    assert row["card_code"] == "" and row["card_number"] == ""
    assert row["identify_note"] == "no year could be read; no card number could be read"

    # the code holds neither team nor position: a special card without them still gets one
    row = identify.identity(FRONT | {"position": "", "team": ""}, BACK | {"team": ""})
    assert row["card_code"] == "1981-FLEER-371-NICOSIA"
    assert row["identify_note"] == "no team could be read; no player position could be read"


def make_library(tmp_path, cards=2, *, direct=False, turns=None):
    library = tmp_path / "library"
    folder = tmp_path / "scans"
    folder.mkdir()
    for number in range(1, cards + 1):
        for suffix in ("", "_b"):
            # Give the two faces different artwork. An exact repeated face needs duplex repair.
            image = Image.new("RGB", (750, 1050), (145, 60, 40) if suffix else (200, 40, 40))
            image.paste((255, 255, 255), (0, 0, 60, 60))   # the top left corner of the card
            if direct:
                # Distinguish these sheets. Reusing the same back for two different fronts needs review.
                image.paste((60, 120, 220), (50 * number, 165, 50 * number + 30, 195))
            if turns and number in turns:
                image = image.rotate(turns[number][int(bool(suffix))], expand=True)
            image.save(folder / f"box_{number:04d}{suffix}.jpg", dpi=(300, 300))
    if direct:
        capture.import_cards(capture.pair_scans(list(folder.iterdir())), library, "box01", preserve_sides=True)
    else:
        capture.import_folder(folder, library, "box01")
    return library, folder


def read_catalogue(library):
    with open(library / capture.CATALOGUE_FILE, newline="") as f:
        return list(csv.DictReader(f))


def fake_model(monkeypatch, upright_rotation=270):
    """Stands in for the model server: knows which way up an image is, and reads every card the same.

    A front is the right way up when its top left corner is white. A back is when the corner is
    white that the top left corner gets to when the image is turned by ``upright_rotation``.
    """
    questions = []

    def corner_is_white(image, rotation):
        x, y = {0: (5, 5), 90: (5, -6), 180: (-6, -6), 270: (-6, 5)}[rotation]
        return image.getpixel((x % image.width, y % image.height))[0] > 200

    def ask(images, prompt, schema, url, model):
        questions.append(prompt)
        if prompt in (identify.FRONT_UPRIGHT_PROMPT, identify.UPRIGHT_PROMPT):
            rotation = 0 if prompt == identify.FRONT_UPRIGHT_PROMPT else upright_rotation
            first, second = (corner_is_white(image, rotation) for image in images)
            return {"upright": "second" if second and not first else "first"}
        if prompt == identify.BACK_PROMPT:
            assert corner_is_white(images[0], upright_rotation)   # the back is read the right way up
            assert max(images[0].size) == round(1050 * identify.READ_SCALE)   # and enlarged
            return BACK
        assert corner_is_white(images[0], 0)
        return FRONT

    monkeypatch.setattr(identify, "_ask", ask)
    return questions


def test_library_is_identified_and_stays_usable_for_scanning(tmp_path, monkeypatch):
    library, folder = make_library(tmp_path)
    questions = fake_model(monkeypatch)
    identify.main(["--library", str(library)])

    rows = read_catalogue(library)
    assert [row["card_code"] for row in rows] == ["1981-FLEER-371-NICOSIA"] * 2
    # the scan columns are kept, among them the card's position in its batch
    assert (rows[1]["card_id"], rows[1]["status"], rows[1]["position"]) == ("box01-0002", "ok", "2")
    assert rows[1]["player_position"] == "Catcher"
    # per card and side: three comparisons, each in both orders, to find the way up, and one question to read it;
    # the back is the wrong way up both as it is and upside down, so that pair takes a third question
    assert questions.count(identify.FRONT_UPRIGHT_PROMPT) == 12 and questions.count(identify.UPRIGHT_PROMPT) == 14
    assert questions.count(identify.FRONT_PROMPT) == questions.count(identify.BACK_PROMPT) == 2
    # Activity does not list the reading, so the photos as they were before they were turned are not kept for it
    for table in ("activity_images", "image_recovery"):
        assert not catalogue.review_data(library, f"SELECT * FROM {table}")

    # cards that were identified are not read again, unless asked for
    questions.clear()
    identify.main(["--library", str(library)])
    assert questions == []
    # the backs are the right way up by now
    identify.main(["--library", str(library), "--redo", "--back_rotation", "0", "--workers", "1"])
    assert questions.count(identify.UPRIGHT_PROMPT) == 0 and len(questions) == 16

    # cards that are scanned later line up with the wider catalogue, and only they are read
    capture.import_folder(folder, library, "box01")
    rows = read_catalogue(library)
    assert [row["card_id"] for row in rows][2:] == ["box01-0003", "box01-0004"]
    assert rows[2]["card_code"] == "" and rows[2]["front_file"].endswith("box01-0003_front.jpg")
    questions.clear()
    identify.main(["--library", str(library), "--back_rotation", "270", "--keep_images"])
    assert len(questions) == 16
    assert all(row["card_code"] for row in read_catalogue(library))


@pytest.mark.parametrize("direct", [True, False])
def test_unrecorded_turn_needs_restoration_before_read(tmp_path, monkeypatch, direct):
    library, _ = make_library(tmp_path, cards=1, direct=direct)
    (row,) = read_catalogue(library)
    calls = fake_model(monkeypatch, upright_rotation=0)
    path = library / row["front_file"]
    original = path.read_bytes()
    with Image.open(path) as image:
        image.rotate(180).save(path, dpi=(300, 300))
    changed = path.read_bytes()
    with pytest.raises(identify.IdentifyError, match="Restore the original images"):
        identify.identify_library(library)
    assert not calls and not read_catalogue(library)[0]["card_code"]
    assert path.read_bytes() == changed
    path.write_bytes(original)
    identify.identify_library(library, redo=True)
    assert calls and read_catalogue(library)[0]["card_code"]


def test_it_does_not_matter_which_way_round_a_card_was_scanned(tmp_path, monkeypatch):
    # the first card is upside down, the second lies on its side, the third is the right way up
    library, _ = make_library(tmp_path, cards=3, direct=True, turns={1: (180, 180), 2: (90, 270)})
    rows = read_catalogue(library)
    fake_model(monkeypatch, upright_rotation=0)

    def images(row):
        found = []
        for side in ("front_file", "back_file"):
            with Image.open(library / row[side]) as image:
                found.append((image.getpixel((5, 5))[0] > 200, image.size, round(image.info["dpi"][0])))
        return found

    identify.main(["--library", str(library), "--keep_images"])
    assert images(rows[0]) == [(False, (750, 1050), 300)] * 2
    assert images(rows[1]) == [(False, (1050, 750), 300)] * 2
    assert all(row["card_code"] for row in read_catalogue(library))   # read the right way up all the same
    identify.main(["--library", str(library), "--redo"])
    assert images(rows[0]) == images(rows[1]) == images(rows[2]) == [(True, (750, 1050), 300)] * 2


def test_large_scans_are_not_enlarged_beyond_what_the_model_takes(monkeypatch):
    sizes = []
    monkeypatch.setattr(identify, "_ask", lambda images, *args: sizes.append(images[0].size) or {})
    identify.read_card(Image.new("RGB", (1500, 2100)), Image.new("RGB", (750, 1050)), "http://server", "model")
    assert sizes == [(1143, 1600), (1125, 1575)]


def test_a_pair_is_compared_once_more_when_the_answers_differ(monkeypatch):
    sizes = []

    def ask(images, prompt, schema, url, model):
        sizes.append(max(images[0].size))
        return {"upright": "first"}   # whichever is shown first: the two orders never agree

    monkeypatch.setattr(identify, "_ask", ask)
    image = Image.new("RGB", (750, 1050))
    assert identify.upright_rotation(image, identify.UPRIGHT_PROMPT, "http://server", "model") == 0
    assert sizes == [identify.COMPARISON_SIZE, identify.COMPARISON_SIZE, 1050] * 3


def test_problems_are_reported_plainly(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="scan or import cards first"):
        identify.main(["--library", str(tmp_path)])

    library, _ = make_library(tmp_path, cards=1)
    before = (library / capture.CATALOGUE_FILE).read_text()

    def unreachable(*args):
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(identify, "_ask", unreachable)
    with pytest.raises(SystemExit, match="could not be reached"):
        identify.main(["--library", str(library)])
    assert (library / capture.CATALOGUE_FILE).read_text() == before

    # an answer that is not what was asked for marks the card instead of stopping the run
    monkeypatch.setattr(identify, "_ask", lambda *args: {"unexpected": "answer"})
    identify.main(["--library", str(library)])
    (row,) = read_catalogue(library)
    assert row["card_code"] == "" and row["identify_note"]


def test_cards_on_the_watchlist_raise_an_alert(tmp_path, monkeypatch, capsys):
    library, _ = make_library(tmp_path)
    fake_model(monkeypatch)
    identify.main(["--library", str(library), "--back_rotation", "270"])

    # a library without a watchlist gets the starter list, which Steve Nicosia is not on
    watchlist = library / identify.WATCHLIST_FILE
    assert "NOLAN RYAN" in watchlist.read_text()
    assert [row["alert"] for row in read_catalogue(library)] == ["", ""]
    assert "0 card(s) on the watchlist" in capsys.readouterr().out

    # rules: one card of one set, any card of a player (by surname), and rules that do not match
    watchlist.write_text("year,brand,card_number,player,reason\n"
                         "1981,Fleer,371,,first card of the box\n"
                         ",,,nicosia,a favourite\n"
                         "1981,Fleer,372,,the next card\n"
                         "1982,,,NICOSIA,another year\n"
                         ",,,STEVE CARLTON,another Steve\n"
                         ",,,,a rule that says nothing\n")
    identify.main(["--library", str(library)])   # nothing is read again, the watchlist is applied
    assert [row["alert"] for row in read_catalogue(library)] == ["first card of the box; a favourite"] * 2
    output = capsys.readouterr().out
    assert "ALERT (seen before): box01-0001  1981-FLEER-371-NICOSIA  -  first card of the box; a favourite" in output
    assert "2 card(s) on the watchlist" in output

    # taking a card off the watchlist takes the alert away
    watchlist.write_text("year,brand,card_number,player,reason\n")
    identify.main(["--library", str(library)])
    assert [row["alert"] for row in read_catalogue(library)] == ["", ""]


def test_alert_matching():
    card = {"year": "1989", "brand": "UPPER DECK", "card_number": "1", "player": "KEN GRIFFEY JR."}

    def rule(**fields):
        return [dict.fromkeys(identify.WATCHLIST_COLUMNS, "") | fields]

    assert identify.alert_for(card, rule(player="Ken Griffey", reason="star")) == "star"
    assert identify.alert_for(card, rule(brand="Upper Deck", card_number="1")) == "on the watchlist"
    assert identify.alert_for(card, rule(player="Ken Griffey Sr")) == ""
    assert identify.alert_for(card, rule(card_number="11")) == ""
    assert identify.alert_for(card | {"player": ""}, rule(player="Griffey")) == ""
    # a name that was misread by one letter still raises the alert; short names have to be exact
    assert identify.alert_for(card | {"player": "TOM SEAVR"}, rule(player="Tom Seaver", reason="star")) == "star"
    assert identify.alert_for(card | {"player": "TOM SEAVEER"}, rule(player="Seaver", reason="star")) == "star"
    assert identify.alert_for(card | {"player": "TOM WEAVER"}, rule(player="Seaver", reason="star")) == "star"
    assert identify.alert_for(card | {"player": "TOM BEAVERS"}, rule(player="Seaver")) == ""
    assert identify.alert_for(card | {"player": "PETE ROSS"}, rule(player="Pete Rose")) == ""


def test_questions_are_spread_over_several_servers(monkeypatch):
    asked = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return b'{"choices": [{"message": {"content": "{\\"upright\\": \\"first\\"}"}}]}'

    def urlopen(request, timeout):
        asked.append(request.full_url)
        return Response()

    monkeypatch.setattr(identify.urllib.request, "urlopen", urlopen)
    image = Image.new("RGB", (40, 40))
    for _ in range(4):
        identify._ask([image], "question", identify.UPRIGHT_SCHEMA, "http://one:8001/, http://two:8001", "card-reader")
    assert asked == ["http://one:8001/v1/chat/completions", "http://two:8001/v1/chat/completions"] * 2


def test_a_run_that_ends_early_keeps_what_it_read(tmp_path, monkeypatch):
    library, _ = make_library(tmp_path, cards=4)
    fake_model(monkeypatch)
    working, read = identify._ask, []

    def goes_away(images, prompt, *rest):
        if read:
            raise urllib.error.URLError("Connection refused")
        answer = working(images, prompt, *rest)
        if prompt == identify.BACK_PROMPT:
            read.append(prompt)                                                 # the first card has been read
        return answer

    monkeypatch.setattr(identify, "_ask", goes_away)
    monkeypatch.setattr(identify, "MAX_UNREAD_IN_A_ROW", 2)
    with pytest.raises(identify.IdentifyError, match=r"could not be reached.*1 card\(s\) were read before that"):
        identify.identify_library(library, workers=1)
    rows = read_catalogue(library)
    assert [bool(row["card_code"]) for row in rows] == [True, False, False, False]
    assert not any(row["identify_note"] for row in rows)                        # nothing is marked as unreadable

    # the next run goes on where that one stopped
    monkeypatch.setattr(identify, "_ask", working)
    rows, _ = identify.identify_library(library)
    assert [row["card_id"] for row in rows] == ["box01-0002", "box01-0003", "box01-0004"]
    assert all(row["card_code"] for row in read_catalogue(library))


def test_a_card_that_fails_in_another_way_ends_the_run_and_what_was_read_is_kept(tmp_path, monkeypatch):
    """Not only a server that is gone ends a run: a look-up in the checklist failed in the middle of one."""
    library, _ = make_library(tmp_path, cards=4)
    fake_model(monkeypatch)
    working = identify._identify_row

    def breaks(row, *args, **more):
        if row["card_id"] != "box01-0001":
            raise RuntimeError("bad parameter or other API misuse")
        return working(row, *args, **more)

    monkeypatch.setattr(identify, "_identify_row", breaks)
    with pytest.raises(RuntimeError, match="API misuse"):
        identify.identify_library(library, workers=1)
    rows = read_catalogue(library)
    assert [bool(row["card_code"]) for row in rows] == [True, False, False, False]
    assert not any(row["identify_note"] for row in rows)          # the others are left to be read another time


def test_a_server_that_does_not_answer_has_its_questions_passed_on(monkeypatch):
    asked = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, *args):
            return self.body

    def urlopen(request, timeout):
        asked.append(request.full_url.split("/")[2])
        if "down" in request.full_url:
            raise urllib.error.URLError("Connection refused")
        if "proxy" in request.full_url:
            return Response(b"<html>502 Bad Gateway</html>")
        return Response(b'{"choices": [{"message": {"content": "{\\"upright\\": \\"first\\"}"}}]}')

    monkeypatch.setattr(identify.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(identify, "RETRY_PAUSE_SECONDS", 0)
    image = Image.new("RGB", (40, 40))
    for _ in range(4):
        assert identify._ask([image], "question", identify.UPRIGHT_SCHEMA, "http://down:1,http://up:1", "m") \
            == {"upright": "first"}
    assert asked.count("up:1") == 4 and asked.count("down:1") == 2
    # no server, or something that is no model server: the card is left for another time, and not marked
    with pytest.raises(identify._Unread, match="could not be reached"):
        identify._ask([image], "question", identify.UPRIGHT_SCHEMA, "http://down:2,http://proxy:2", "m")


def test_what_is_scanned_and_changed_meanwhile_is_kept(tmp_path, monkeypatch):
    library, folder = make_library(tmp_path, cards=1)
    fake_model(monkeypatch)
    working, done = identify._ask, []

    def ask(*args):
        if not done:
            done.append(True)
            capture.import_folder(folder, library, "box02")                    # another program scans meanwhile
            columns, rows = capture.read_catalogue(library / capture.CATALOGUE_FILE)
            rows[0]["note"] = "mine"                                            # ... and a card is worked on
            capture.write_catalogue(library / capture.CATALOGUE_FILE, columns, rows)
        return working(*args)

    monkeypatch.setattr(identify, "_ask", ask)
    identify.identify_library(library, batch="box01")
    rows = read_catalogue(library)
    assert [row["card_id"] for row in rows] == ["box01-0001", "box02-0001"]
    assert rows[0]["note"] == "mine" and rows[0]["card_code"] and not rows[1]["card_code"]


def _reader_group(tmp_path, monkeypatch, indices, *, misplaced=False):
    from card_grading import scan_backing

    library, _ = make_library(tmp_path, cards=3)
    fake_model(monkeypatch, upright_rotation=0)
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    for i, row in enumerate(rows):
        row.update(card_code="1981-FLEER-200-SEAVER", player="TOM SEAVER", corners_seen="4", own_grade="7",
                   read_by=identify.BY_HAND if i != 1 else "model")
        if i:
            row.update(duplicate="rescan", same_as=rows[0]["card_id"])
    keys = sorted(linked_key(library, rows[i]) for i in indices)
    assert all(keys)
    for i, row in enumerate(rows):
        row[scan_backing.MEASURE_MEDIA] = "|".join(keys) if misplaced or i in indices else ""
    capture.write_catalogue(path, columns, rows)
    return library


@pytest.mark.parametrize("approved", ["remaining", "all", "other", "unreviewed"])
def test_reading_a_different_card_splits_its_measurements_from_the_confirmed_scans(tmp_path, monkeypatch, approved):
    from card_grading import app

    # A prior approval for the two remaining scans can survive a disputed
    # third link. A different or pending group has to go back through Review.
    indices = {"remaining": (0, 2), "all": (0, 1, 2), "other": (0, 1), "unreviewed": ()}[approved]
    library = _reader_group(tmp_path, monkeypatch, indices)

    def measure(library, row, others=()):
        return {"corners_seen": str(len(others) + 1)}

    monkeypatch.setattr(app, "measured_row", measure)
    identify.identify_library(library, redo=True, turn_images=False)
    original, held, linked = read_catalogue(library)
    assert held["card_code"] == "1981-FLEER-371-NICOSIA"
    assert held["second_look"] == "review" and held["rescan_target"] == original["card_id"]
    assert not held["same_as"] and held["corners_seen"] == "1"
    assert linked["same_as"] == original["card_id"] and linked["duplicate"] == "rescan"
    if approved == "remaining":
        assert original["corners_seen"] == linked["corners_seen"] == "2"
    else:
        assert original["corners_seen"] == linked["corners_seen"] == "1"
    assert original["own_grade"] == linked["own_grade"] == held["own_grade"] == "7"


def test_reader_does_not_reassign_a_scan_with_another_pairs_receipt(tmp_path, monkeypatch):
    library = _reader_group(tmp_path, monkeypatch, (0, 2), misplaced=True)
    before = read_catalogue(library)
    identify.identify_library(library, redo=True, turn_images=False)
    assert read_catalogue(library) == before


def test_a_rescan_finds_its_first_scan_when_the_back_names_the_maker_by_its_initials(tmp_path, monkeypatch):
    from card_grading import app, rescan_center, sets

    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    library, _ = make_library(tmp_path, cards=2)
    fake_model(monkeypatch)
    monkeypatch.setitem(BACK, "brand", "T.C.G. PRTD. IN U.S.A.")
    monkeypatch.setitem(BACK, "year", "1971")
    sets.add_set(library, "1971", "Topps", ["Steve Nicosia #371|1.00||"])
    path = library / capture.CATALOGUE_FILE
    columns, (first, again) = capture.read_catalogue(path)
    first.update(card_code="1971-TOPPS-371-NICOSIA", year="1971", brand="TOPPS", card_number="371",
                 player="STEVE NICOSIA")
    again.update(second_look="yes", scanned_at="2026-12-27T10:00:00")
    capture.write_catalogue(path, columns, [first, again])

    identify.identify_library(library)
    service = app.CardApp(library)
    service._check_sets()
    rescan_center.join(service, app.Job("Join", False))
    first, again = read_catalogue(library)
    assert (again["card_code"], again["brand"]) == ("1971-TOPPS-371-NICOSIA", "TOPPS")
    assert (again["same_as"], again["duplicate"], again["second_look"]) == (first["card_id"], "rescan", "")


def test_centring_is_measured_again_on_a_front_that_was_turned(tmp_path, monkeypatch):
    library, folder = tmp_path / "library", tmp_path / "scans"
    folder.mkdir()
    front = Image.new("RGB", (750, 1050), (120, 120, 120))                     # its border: 30 left, 50 right
    front.paste((200, 40, 40), (30, 40, 700, 1010))
    front.paste((255, 255, 255), (0, 0, 20, 20))                                # the top left corner of the card
    front.rotate(180).save(folder / "box_0001.jpg", dpi=(300, 300), quality=95)   # it was scanned upside down
    back = Image.new("RGB", (750, 1050), (200, 40, 40))
    back.paste((255, 255, 255), (0, 0, 60, 60))
    back.save(folder / "box_0001_b.jpg", dpi=(300, 300))
    capture.import_folder(folder, library, "box01")
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    rows[0].update(assess.centering_row(library / rows[0]["front_file"]))
    assert int(rows[0]["centering_left_right"].split("/")[0]) > 60               # the wide border is on its left
    rows[0].update(ai_grade="8", own_grade="7", feed_edge_ceilings="[8,5]")
    capture.write_catalogue(path, [*columns, "ai_grade", "own_grade", "feed_edge_ceilings"], rows)

    fake_model(monkeypatch, upright_rotation=0)
    identify.identify_library(library)

    (row,) = read_catalogue(library)
    assert row["card_code"] and int(row["centering_left_right"].split("/")[0]) < 40   # as the front lies now
    assert row["ai_grade"] == "" and row["own_grade"] == "7"
    assert row["feed_edge_ceilings"] == "[]" and row["back_corners_seen"] == "0"


def test_reading_the_cards_again_leaves_alone_what_was_put_right_by_hand(tmp_path, monkeypatch):
    library, _ = make_library(tmp_path)
    fake_model(monkeypatch)
    identify.identify_library(library)
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    rows[0].update(player="TOM SEAVER", card_code="1981-FLEER-371-SEAVER", read_by=identify.BY_HAND)
    capture.write_catalogue(path, columns, rows)

    again, _ = identify.identify_library(library, redo=True)

    assert [row["card_id"] for row in again] == ["box01-0002"]
    assert read_catalogue(library)[0]["player"] == "TOM SEAVER"


@pytest.mark.parametrize("redo", [False, True])
def test_partial_hand_entry_stays_in_review_and_its_scans_are_not_read(tmp_path, monkeypatch, redo):
    from card_grading import app_cards

    library, _ = make_library(tmp_path, cards=1)
    path = library / capture.CATALOGUE_FILE
    columns, rows = capture.read_catalogue(path)
    rows[0].update(player="TOM SEAVER", read_by=identify.BY_HAND)
    capture.write_catalogue(path, columns + [k for k in identify.IDENTITY_COLUMNS if k not in columns], rows)
    questions = fake_model(monkeypatch)
    assert not app_cards.is_unread(rows[0]) and app_cards.needs_look(rows[0])
    assert not identify.identify_library(library, redo=redo)[0]
    assert not questions
    assert read_catalogue(library)[0]["player"] == "TOM SEAVER"


def photos(library):
    return {row["card_id"]: [(library / row[side]).read_bytes() for side in ("front_file", "back_file")]
            for row in read_catalogue(library)}


@pytest.mark.parametrize("next_is", ["the app", "the command"])
def test_photos_and_what_was_read_change_together_when_the_app_is_closed_in_between(tmp_path, monkeypatch, next_is):
    from card_grading import activity, app

    library, _ = make_library(tmp_path)
    fake_model(monkeypatch)
    before = photos(library)
    real, turned = reader_images.turn_verified, []

    with monkeypatch.context() as patch:
        def ended(*_):
            raise SystemExit

        def turn(library, file, rotation, *proof):
            if turned:   # the app is closed after the first photo was turned: nothing is tidied up any more
                patch.setattr(activity, "recover", ended)
                ended()
            turned.append(file)
            return real(library, file, rotation, *proof)

        patch.setattr(reader_images, "turn_verified", turn)
        with pytest.raises(SystemExit):
            identify.identify_library(library, workers=1)
    assert photos(library) != before and not any(row.get("card_code") for row in read_catalogue(library))

    if next_is == "the app":                     # which is opened again
        app.CardApp(library)
        assert photos(library) == before
        assert not catalogue.review_data(library, "SELECT digest FROM activity_images")
    identify.identify_library(library)
    assert not catalogue.review_data(library, "SELECT files FROM image_recovery")
    assert all(row["card_code"] for row in read_catalogue(library))
    for row in read_catalogue(library):
        with Image.open(library / row["back_file"]) as image:   # turned once: its white corner is at the top right
            assert image.size == (1050, 750) and image.getpixel((1044, 5))[1] > 200


def test_a_photo_that_the_owner_turned_while_it_was_read_is_left_as_it_is(tmp_path, monkeypatch):
    from card_grading import app

    library, _ = make_library(tmp_path, cards=1, direct=True, turns={1: (180, 0)})
    (row,) = read_catalogue(library)
    fake_model(monkeypatch, upright_rotation=0)
    ask, api = identify._ask, app.CardApp(library)

    def ask_meanwhile(images, prompt, *rest):
        if prompt == identify.FRONT_PROMPT:
            api.rotate_card(row["card_id"], "front", 180)
        return ask(images, prompt, *rest)

    monkeypatch.setattr(identify, "_ask", ask_meanwhile)
    identify.identify_library(library)
    assert read_catalogue(library)[0]["card_code"]
    with Image.open(library / row["front_file"]) as image:
        assert image.getpixel((5, 5))[0] > 200   # turned once, not twice


@pytest.mark.parametrize("trouble", ["an answer in prose", "an empty answer", "a photo that cannot be opened"])
def test_reading_again_takes_nothing_away_when_nothing_can_be_read(tmp_path, monkeypatch, trouble):
    library, _ = make_library(tmp_path)
    fake_model(monkeypatch)
    identify.identify_library(library)
    before = read_catalogue(library)
    assert all(row["card_code"] for row in before)
    ask = identify._ask

    def ask_again(images, prompt, *rest):
        if prompt in (identify.FRONT_PROMPT, identify.BACK_PROMPT):
            if trouble == "an answer in prose":
                raise json.JSONDecodeError("Expecting value", "The card shows a catcher", 0)
            return dict.fromkeys(("player", "team", "position", "card_number", "year", "brand"), "")
        return ask(images, prompt, *rest)

    if trouble == "a photo that cannot be opened":
        for row in before:
            (library / row["front_file"]).write_bytes(b"cut off")
    else:
        monkeypatch.setattr(identify, "_ask", ask_again)
    seen = photos(library)
    with pytest.raises(identify.IdentifyError, match=r"2 card\(s\) could not be read"):
        identify.identify_library(library, redo=True)
    assert read_catalogue(library) == before and photos(library) == seen


@pytest.mark.parametrize("unread", [
    ("player", "team", "card_number", "year", "brand"), ("card_number",), ("brand",), ("year", "card_number")])
def test_reading_less_the_second_time_takes_nothing_away(tmp_path, monkeypatch, unread):
    from card_grading import app

    library, _ = make_library(tmp_path, direct=True)
    fake_model(monkeypatch)
    identify.identify_library(library)
    # Use a recorded edit. An out-of-band JPEG replacement must stop a read.
    app.CardApp(library).rotate_card("box01-0001", "front", 180)
    before = read_catalogue(library)
    for field in unread:
        monkeypatch.setitem(BACK, field, "")
    seen = photos(library)
    rows, _ = identify.identify_library(library, redo=True)
    assert read_catalogue(library) == before and photos(library) == seen
    assert [row["card_code"] for row in rows] == [row["card_code"] for row in before]     # they count as read

    # but what contradicts the known identity is not passed over
    monkeypatch.setitem(BACK, "player", "MIKE SCHMIDT")
    identify.identify_library(library, redo=True)
    assert not any(row["card_code"] for row in read_catalogue(library))


@pytest.mark.parametrize("unread", [("brand",), ("year",), ("year", "brand"), ("year", "T.C.G.")])
@pytest.mark.parametrize("listed", ["Topps", "Fleer"])
def test_reading_less_takes_nothing_from_a_card_that_the_lists_know(tmp_path, monkeypatch, listed, unread):
    library, _ = make_library(tmp_path)
    monkeypatch.setitem(BACK, "brand", "TOPPS" if "T.C.G." in unread else "FLEER")
    sets.add_set(library, "1981", listed, ["Steve Nicosia #371|1.00||"])   # its own set, or another one with that card
    fake_model(monkeypatch)
    identify.identify_library(library)
    before = read_catalogue(library)
    assert all(row["card_code"] for row in before)
    for field in unread:
        monkeypatch.setitem(BACK, *(("brand", field) if field == "T.C.G." else (field, "")))
    identify.identify_library(library, redo=True)
    assert read_catalogue(library) == before


@pytest.mark.parametrize(("maker", "size", "printed"), [
    ("TOPPS", "", {"year": "", "brand": "T.C.G."}),   # as older cards print it. One is a team's, with its manager
    ("TOPPS FOOTBALL", "", {}),                       # the lists name the sport, and the size
    ("TOPPS MINI", "mini", {}),
    ("TOPPS", "", {"player": "X"}),                   # a letter of the name is misread
])
def test_a_card_that_is_read_again_as_itself_keeps_its_code_and_its_second_scan(
        tmp_path, monkeypatch, maker, size, printed):
    names = ["HANK AARON", "PETE ROSE", "NOLAN RYAN", "TOM SEAVER", "ROD CAREW", "JOE MORGAN"]
    if "year" in printed:
        names[5] = "CINCINNATI REDS"
    sets.add_set(tmp_path, "1977", maker.title(), [f"{name.title()} #{n}|1.00||" for n, name in enumerate(names, 1)])
    rows = [{"card_id": f"{box}-{n}", "batch": box, "status": "ok", "scanned_at": f"{box}{n}" if size else box,
             "year": "1977", "brand": maker, "card_number": str(n), "player": name, "card_size": size,
             "card_code": identify.card_code("1977", maker, str(n), name),
             "same_as": "" if box == "a" else f"a-{n}", "duplicate": "" if box == "a" else "rescan"}
            for box in "ab" for n, name in enumerate(names, 1)]   # (a mini is known by its size, not by its stack)
    capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, list(rows[0]), rows)

    def read(row, *_, **__):
        player = row["player"][:-1] + printed["player"] if "player" in printed else row["player"]
        front = {"player": player, "team": "Reds", "position": "Catcher"}
        if player == "CINCINNATI REDS":
            front |= {"player": "SPARKY ANDERSON", "position": "Manager"}
        back = {"player": front["player"], "card_number": row["card_number"], "year": printed.get("year", "1977"),
                "brand": printed.get("brand", "TOPPS")}
        return dict.fromkeys(identify.IDENTITY_COLUMNS, "") | identify.identity(front, back), {}, ""

    monkeypatch.setattr(identify, "_identify_row", read)
    monkeypatch.setattr(identify, "SAVE_EVERY", 1)
    identify.identify_library(tmp_path, redo=True, workers=1)
    now = read_catalogue(tmp_path)
    assert [row["card_code"] for row in now] == [row["card_code"] for row in rows]
    assert [(row["same_as"], row["duplicate"]) for row in now] == [(row["same_as"], row["duplicate"]) for row in rows]


def test_a_card_without_a_code_takes_less_when_the_lists_can_place_it(tmp_path, monkeypatch):
    library, _ = make_library(tmp_path, cards=1)
    sets.add_set(library, "1981", "Fleer", ["Steve Nicosia #371|1.00||"])
    sets.add_set(library, "1981", "Topps", ["Bob Boone #371|1.00||"])
    fake_model(monkeypatch)

    def listed():
        columns, rows = capture.read_catalogue(library / capture.CATALOGUE_FILE)
        sets.check_rows(rows, sets.load_checklist(library))
        capture.write_catalogue(library / capture.CATALOGUE_FILE, columns, rows)
        return rows[0]["card_code"]

    monkeypatch.setitem(BACK, "brand", "TOPPS")   # misread: its number is another player's there
    identify.identify_library(library)
    assert listed() == ""
    monkeypatch.setitem(BACK, "brand", "")
    identify.identify_library(library, redo=True)
    assert listed() == "1981-FLEER-371-NICOSIA"


def test_what_the_phone_read_meanwhile_is_not_replaced_by_less(tmp_path, monkeypatch):
    library, _ = make_library(tmp_path, cards=1)
    fake_model(monkeypatch, upright_rotation=0)
    working, known = identify._ask, identify.identity(FRONT, BACK) | {"read_by": "iPhone"}
    monkeypatch.setitem(BACK, "year", "")

    def ask(*args):
        columns, rows = capture.read_catalogue(library / capture.CATALOGUE_FILE)
        if not rows[0].get("card_code"):
            rows[0].update(known)
            capture.write_catalogue(library / capture.CATALOGUE_FILE, [*columns, *known], rows)
        return working(*args)

    monkeypatch.setattr(identify, "_ask", ask)
    identify.identify_library(library)
    assert known.items() <= read_catalogue(library)[0].items()


@pytest.mark.parametrize("name", ["\u5c71\u672c \u7531\u4f38", "-"])
def test_a_card_whose_name_gives_no_code_is_read_once_and_then_waits_for_you(tmp_path, monkeypatch, name):
    library, _ = make_library(tmp_path, cards=1)
    questions = fake_model(monkeypatch)
    monkeypatch.setitem(FRONT, "player", name)
    monkeypatch.setitem(BACK, "player", name)
    identify.identify_library(library)
    (row,) = read_catalogue(library)
    assert not row["card_code"] and "enter it by hand" in row["identify_note"]
    questions.clear()
    assert identify.identify_library(library)[0] == [] and not questions


def test_a_run_can_be_stopped_and_an_image_that_cannot_be_opened_is_the_cards_problem(tmp_path, monkeypatch):
    library, _ = make_library(tmp_path, cards=5)
    fake_model(monkeypatch)
    rows, _ = identify.identify_library(library, workers=1, stop=lambda: True)
    assert 1 <= len(rows) < 5
    assert sum(bool(row["card_code"]) for row in read_catalogue(library)) == len(rows)

    last = library / read_catalogue(library)[4]["front_file"]
    last.write_bytes(last.read_bytes()[:200])
    identify.identify_library(library)
    rows = read_catalogue(library)
    assert all(row["card_code"] for row in rows[:4])
    assert not rows[4]["card_code"] and "could not be opened" in rows[4]["identify_note"]


def test_later_cards_of_a_load_are_only_asked_whether_they_lie_as_the_first(tmp_path, monkeypatch):
    # the sixth card lies the other way round than the rest of the load, the seventh on its side
    library, _ = make_library(tmp_path, cards=8, direct=True, turns={6: (180, 0), 7: (90, 0)})
    rows = read_catalogue(library)
    questions = []

    def corner_is_white(image, rotation):
        x, y = {0: (5, 5), 90: (5, -6), 180: (-6, -6), 270: (-6, 5)}[rotation]
        return image.getpixel((x % image.width, y % image.height))[0] > 200

    def ask(images, prompt, schema, url, model):
        questions.append(prompt)
        if prompt in (identify.FRONT_UPRIGHT_PROMPT, identify.UPRIGHT_PROMPT):
            first, second = (corner_is_white(image, 0) for image in images)
            return {"upright": "second" if second and not first else "first"}
        # a side that is not the right way up cannot be read
        if not corner_is_white(images[0], 0):
            return dict.fromkeys(identify.BACK_FIELDS if prompt == identify.BACK_PROMPT else identify.FRONT_FIELDS, "")
        return BACK if prompt == identify.BACK_PROMPT else FRONT

    monkeypatch.setattr(identify, "_ask", ask)
    read, _ = identify.identify_library(library, workers=1)

    assert len(read) == 8 and all(row["card_code"] for row in read_catalogue(library))
    for row in rows:                                                            # every image is the right way up now
        for side in ("front_file", "back_file"):
            with Image.open(library / row[side]) as image:
                assert image.getpixel((5, 5))[0] > 200 and image.size == (750, 1050)
    upright = questions.count(identify.FRONT_UPRIGHT_PROMPT) + questions.count(identify.UPRIGHT_PROMPT)
    # The first three cards: six comparisons a side. The next two and the eighth: one a side. The sixth: two for
    # its front. The seventh: one a side, its front could not be read, then the comparisons in full for its front
    # (seven: the answers about a card on its side differ once), and it is read again
    assert upright == 3 * 12 + 3 * 2 + (2 + 1) + (2 + 7)
    assert questions.count(identify.FRONT_PROMPT) == questions.count(identify.BACK_PROMPT) == 8 + 1


def test_the_reader_is_asked_whether_it_is_there(monkeypatch):
    """Before a job reads: a moment for a server that is gone, instead of a timeout for every card."""
    import http.server
    import json
    import threading
    import time

    class Models(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"data": [{"id": "card-reader"}, {"id": "other"}]}).encode()
            self.send_response(200 if self.path == "/v1/models" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    here, gone = f"http://127.0.0.1:{server.server_address[1]}", "http://127.0.0.1:9"
    try:
        assert REAL_CHECK_READER(here) == (True, f"{here} answers")
        reachable, detail = REAL_CHECK_READER(here, "qwen")
        assert not reachable
        assert detail == f"{here} answers, but does not offer the model qwen (it offers card-reader, other)"
        started = time.monotonic()
        reachable, detail = REAL_CHECK_READER(gone)
        assert not reachable and detail.startswith(f"{gone} does not answer (") and time.monotonic() - started < 2.5
        # one of several is enough: the questions of the other are passed on to it
        reachable, detail = REAL_CHECK_READER(f"{gone}, {here}/")
        assert reachable and detail.startswith(f"{gone} does not answer (") and detail.endswith(f"; {here} answers")
        assert REAL_CHECK_READER("") == (False, "no address of a card reader is set")
        assert REAL_CHECK_READER("localhost:8001")[0] is False
    finally:
        server.shutdown()
        server.server_close()


def test_an_answer_that_is_cut_off_on_its_way_is_asked_for_again(monkeypatch):
    import http.server
    import threading

    from card_grading import grader

    monkeypatch.setattr(identify, "RETRY_PAUSE_SECONDS", 0)
    asked = []

    class Reader(http.server.BaseHTTPRequestHandler):
        """Cuts its first answer short, as a link that drops does."""

        def answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"choices": [{"message": {"content": json.dumps({"player": "DALE MURPHY"})}}]}).encode()
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[:20] if len(asked) == 1 else body)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Reader)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert identify._ask([Image.new("RGB", (8, 8))], "Who?", {}, url, "card-reader") == {"player": "DALE MURPHY"}
        assert len(asked) == 2
        # the checks of a server say that it does not answer, instead of failing themselves
        for check in (identify._check_server, identify._answers):
            asked.clear()
            reachable, detail = check(url, "card-reader", 2)
            assert not reachable and "does not answer" in detail
        asked.clear()
        with pytest.raises(grader.GraderError, match="health"):
            grader.fetch_health(url)
    finally:
        server.shutdown()
        server.server_close()
