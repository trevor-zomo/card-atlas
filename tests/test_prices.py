import csv
import os

import pytest

pytest.importorskip("cv2")

from card_grading import backup, capture, prices  # noqa: E402

JACKSON = {"card_id": "box01-0001", "batch": "box01", "position": "1", "card_code": "1981-FLEER-650-JACKSON",
           "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON"}

def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    columns = list(dict.fromkeys(column for row in rows for column in row))
    capture.write_catalogue(library / "cards.csv", columns, rows)
    return library


def catalogue(library):
    return capture.read_catalogue(library / "cards.csv")[1]


def test_the_prices_come_from_the_price_guide(tmp_path):
    carlton = JACKSON | {"card_id": "box01-0002", "card_code": "1981-FLEER-6-CARLTON", "card_number": "6",
                         "player": "STEVE CARLTON"}
    topps = JACKSON | {"card_id": "box01-0003", "card_code": "1981-TOPPS-400-JACKSON", "brand": "TOPPS",
                       "card_number": "400"}
    both = JACKSON | {"card_id": "box01-0004", "card_code": "1981-FLEER-79-JACKSON", "card_number": "79"}
    by_hand = JACKSON | {"card_id": "box01-0005", "card_code": "1981-FLEER-1-ROSE", "card_number": "1",
                         "player": "PETE ROSE", "price_psa10": "999.00", "price_product": prices.BY_HAND}
    library = make_library(tmp_path, [JACKSON, carlton, topps, both, by_hand])
    assert prices.load_guide(library) == []   # a library without a guide gets an empty one
    (library / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa9,price_psa10,source,as_of\n"
        "1981,Fleer,650,REGGIE JACKSON,2,19,$148,a top 20,2026-11-12\n"
        "1981,Fleer,79,REGGIE JACKSON (BATTING),,,350,,\n"
        "1981,Fleer,79,REGGIE JACKSON (PORTRAIT),,,175,,\n"
        "1981,Fleer,1,PETE ROSE,,,150,,\n")
    said = []
    assert prices.price_library(library, say=said.append) == (4, 2)
    jackson, common, uncovered, variations, own = catalogue(library)
    assert (jackson["price_ungraded"], jackson["price_psa9"], jackson["price_psa10"]) == ("2.00", "19.00", "148.00")
    assert jackson["price_product"] == "price guide: REGGIE JACKSON #650 (a top 20, 2026-11-12)"
    assert common["price_note"] == prices.NOTE_NOT_LISTED and common["price_psa10"] == ""
    assert uncovered["price_note"] == prices.NOTE_NO_GUIDE
    assert variations["price_psa10"] == "175.00" and "2 variations" in variations["price_note"]
    assert own["price_psa10"] == "999.00"   # what was typed in is kept
    assert said[-1] == "The price guide (prices.db) has no entries for 1981 Topps"
    assert prices.grading_gain(common, fee=25) is None
    # an older card is priced in the best grade that the guide knows
    older = {"price_psa8": "400.00", "price_ungraded": "30.00"}
    assert prices.best_grade(older) == (8, 400.0) and prices.grading_gain(older, fee=25) == pytest.approx(345.0)
    assert prices.best_grade(jackson) == (10, 148.0)
    assert prices.price_library(library, redo=True)[0] == 5
    assert catalogue(library)[4]["price_psa10"] == "150.00"


def test_grading_is_judged_by_a_grade_that_the_card_can_reach():
    card = {"price_ungraded": "2.00", "price_psa8": "9.00", "price_psa9": "19.00", "price_psa10": "148.00"}
    # a scan cannot tell a 10 from a 9: the card is judged as a 9, and what a 10 would earn is a long shot
    assert prices.judged_grade(card) == (9, 19.0)
    assert prices.grading_gain(card, fee=25) == pytest.approx(-8.0)
    assert prices.long_shot_gain(card, fee=25) == pytest.approx(121.0)
    # the centring of the front rules grades out: 60/40 is the most a 10 may have, 65/35 a 9, 70/30 an 8
    assert [prices.centring_grade({"centering_worst": worst}) for worst in ("53", "60", "61", "66", "77", "90", "")] \
        == [10, 10, 9, 8, 6, 4, None]
    assert prices.long_shot_gain(card | {"centering_worst": "61"}, fee=25) is None
    assert prices.judged_grade(card | {"centering_worst": "61"}) == (9, 19.0)
    assert prices.judged_grade(card | {"centering_worst": "66"}) == (8, 9.0)
    # no price for a grade that the card can reach: it is not judged at all
    assert prices.grading_gain(card | {"centering_worst": "77"}, fee=25) is None
    assert prices.grading_gain({"price_psa10": "500.00"}, fee=25) is None
    assert prices.long_shot_gain({"price_psa10": "500.00"}, fee=25) == pytest.approx(475.0)
    # few cards of before 1980 come back a 9: they are judged as an 8, and a 9 is their long shot
    older = card | {"year": "1975"}
    assert prices.judged_grade(older) == (8, 9.0) and prices.long_shot(older) == (9, 19.0)
    assert prices.judged_grade(older | {"price_psa8": ""}) is None
    assert prices.long_shot(older | {"centering_worst": "66"}) is None          # its centring allows an 8 at most
    assert prices.long_shot(card | {"year": "1981"}) == (10, 148.0)


@pytest.mark.parametrize("code", ["", JACKSON["card_code"]])
def test_two_matching_faces_require_the_full_player_even_without_a_code(code):
    row = JACKSON | dict(read_source="device", read_front="Reggie Jackson", read_back="REGGIE JACKSON",
                         read_number="#650", card_code=code)
    wrong = JACKSON | dict(player="RICK JACKSON", price_ungraded="1.23", source="demo", as_of="")
    variation = wrong | dict(player="REGGIE JACKSON (ROOKIE CARD)", price_ungraded="4.56")
    assert not prices.guide_prices(row, [wrong])["price_ungraded"]
    assert not prices.guide_prices(row, [wrong | {"player": "RICK JACKSON (PHOTO REGGIE JACKSON)"}])["price_product"]
    result = prices.guide_prices(row, [wrong, variation])
    assert result["price_ungraded"] == "4.56" and result["price_note"] == ""
    # Unrelated old readings are no reason to override the ordinary lookup rules.
    for stale in ({"read_number": "10"}, {"read_back": "DAVE FROST"}, {"player": "RICK JACKSON"}):
        # A coded full name still has to match. Without a code the ordinary number fallback remains.
        result = prices.guide_prices(row | stale, [wrong])
        expected = "" if code and "player" not in stale else "1.23"
        assert result["price_ungraded"] == expected
        assert prices.guide_prices(row | stale | {"player": "RICK JACKSON"}, [wrong])["price_ungraded"] == "1.23"


@pytest.mark.usefixtures("csv_mirror")
def test_a_misread_card_number_does_not_get_another_cards_prices(tmp_path):
    frost = JACKSON | {"card_id": "box01-0002", "card_code": "1981-FLEER-574-FROST", "card_number": "574",
                       "player": "DAVE FROST"}
    seaver = JACKSON | {"card_id": "box01-0003", "card_code": "1981-FLEER-200-SEAVR", "card_number": "200",
                        "player": "TOM SEAVR"}
    # the sides of this card gave different names, so it has no code: it is looked up by its number
    decinces = JACKSON | {"card_id": "box01-0004", "card_code": "", "card_number": "195", "player": "DOUG DE CINCES"}
    # a card that was priced as another card before its number was taken away
    unread = JACKSON | {"card_id": "box01-0005", "card_code": "", "card_number": "", "player": "",
                        "price_psa10": "668.81", "price_product": "price guide: FERNANDO VALENZUELA #140"}
    library = make_library(tmp_path, [JACKSON, frost, seaver, decinces, unread])
    (library / prices.GUIDE_FILE).write_bytes(   # as a spreadsheet saves it: with a mark before the first name
        "\ufeffyear, brand,card_number,player,price_ungraded,price_psa9,price_psa10,source,as_of\n"
        "1981,Fleer,650,REGGIE JACKSON,2,19,148,,\n"
        "1981,Fleer,574,RICKEY HENDERSON,5,40,437,,\n"
        "1981,Fleer,200,TOM SEAVER,1,15,41,,\n"
        "1981,Fleer,195,DOUG DECINCES,,,100,,\n".encode())
    assert prices.price_library(library) == (4, 3)
    jackson, frost, seaver, decinces, unread = catalogue(library)
    assert jackson["price_psa10"] == "148.00"
    assert frost["price_psa10"] == "" and "RICKEY HENDERSON as #574" in frost["price_note"]
    assert seaver["price_psa10"] == "41.00"   # a letter that was misread is the same player
    assert decinces["price_psa10"] == "100.00" and decinces["price_note"] == prices.NOTE_BY_NUMBER
    assert unread["price_psa10"] == unread["price_product"] == ""

    # a guide that cannot be matched to the cards says so instead of calling every set uncovered
    (library / prices.GUIDE_FILE).write_text("Year;Brand;Number\n1981;Fleer;650\n")
    with pytest.raises(prices.PriceError, match="has no column"):
        prices.price_library(library)
    (library / prices.GUIDE_FILE).write_bytes("year,brand,card_number,player\n1981,Fleer,1,PE\xd1A\n".encode("latin-1"))
    with pytest.raises(prices.PriceError, match="UTF-8"):
        prices.price_library(library)


def test_amounts_are_read_as_they_are_meant():
    assert [prices._amount(text) for text in ("$1,250", "12,50", "19", "inf", "nan", "about 5", "-3", "")] \
        == ["1250.00", "12.50", "19.00", "", "", "", "", ""]
    assert [prices._amount(text) for text in ("1.234,50", "1.234.567,8", "1,234.50", "1.23")] \
        == ["1234.50", "1234567.80", "1234.50", "1.23"]


def test_an_own_value_of_nothing_counts():
    row = {"price_ungraded": "20.00", "value": "0.00"}
    assert prices.raw_worth(row) == 0 and prices.set_aside_reasons(row) == []
    assert prices.raw_worth(row | {"value": ""}) == 20 and prices.raw_worth(row | {"value": "3"}) == 3


def test_a_gain_of_exactly_the_target_is_enough():
    row = {"year": "1990", "price_ungraded": "53.20", "price_psa9": "128.20", "price_psa10": "128.20"}
    assert prices.grading_gain(row, 25.0) == prices.long_shot_gain(row, 25.0) == 50.0


def test_backup_copies_what_is_new(tmp_path):
    library = make_library(tmp_path, [JACKSON])
    (library / "images" / "box01").mkdir(parents=True)
    (library / "images" / "box01" / "box01-0001_front.jpg").write_bytes(b"front")
    (library / "training_data").mkdir()
    (library / "training_data" / "PSA9_box01-0001.jpg").write_bytes(b"copy")
    destination = tmp_path / "disk"
    destination.mkdir()
    assert backup.back_up(library, destination) == (2, 2)
    copy = destination / "library"
    assert (copy / "images/box01/box01-0001_front.jpg").read_bytes() == b"front"
    assert not (copy / "training_data").exists()
    assert len(list((copy / "catalogues").glob("cards-*.csv"))) == 1
    assert backup.back_up(library, destination)[0] == 0   # nothing has changed

    with pytest.raises(backup.BackupError):
        backup.back_up(library, library)
    with pytest.raises(backup.BackupError):
        backup.back_up(library, tmp_path / "nowhere")


@pytest.mark.usefixtures("csv_mirror")
def test_backup_bears_a_disk_that_keeps_times_less_precisely(tmp_path):
    library = make_library(tmp_path, [JACKSON])
    destination = tmp_path / "disk"
    destination.mkdir()
    assert backup.back_up(library, destination) == (1, 1)                       # the lock file is not part of it
    # an exFAT or Mac OS Extended disk rounds the time of a file down: the copy seems older than the file
    copy, ours = destination / "library" / "cards.csv", (library / "cards.csv").stat()
    os.utime(copy, (ours.st_atime, ours.st_mtime - 1.5))
    assert backup.back_up(library, destination)[0] == 0


def test_mid_grade_psa6_and_psa7_judging_and_legacy_guide_compat():
    assert list(prices.GRADED_FIELDS) == list(range(10, 0, -1))
    assert prices.GRADED_FIELDS == {n: f"price_psa{n}" for n in range(1, 11)}
    # Pre-1980 card with no PSA 8 price falls back to PSA 7 when available
    vintage = {
        "year": "1975", "price_ungraded": "17.27",
        "price_psa6": "95.00", "price_psa7": "185.00", "price_psa8": "", "price_psa9": "3125.01",
        "centering_worst": "66", "condition_grade": "7",
    }
    assert prices.judged_grade(vintage) == (7, 185.0)
    assert prices.grading_gain(vintage, fee=25.0) == pytest.approx(142.73)
    assert any("PSA 7" in reason for reason in prices.set_aside_reasons(vintage))

    # Worse centering (77 -> PSA 6 max) judges at PSA 6
    off_center = vintage | {"centering_worst": "77", "condition_grade": "6"}
    assert prices.judged_grade(off_center) == (6, 95.0)
    assert prices.grading_gain(off_center, fee=25.0) == pytest.approx(52.73)

    # Legacy guide entries lacking price_psa6 / price_psa7 keys work without KeyError
    legacy_entries = [{
        "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON",
        "price_ungraded": "2.00", "price_psa8": "10.00", "price_psa9": "30.00", "price_psa10": "150.00",
        "source": "legacy", "as_of": "2026-11-12",
    }]
    result = prices.guide_prices(JACKSON, legacy_entries)
    assert (result["price_psa6"], result["price_psa7"], result["price_psa8"]) == ("", "", "10.00")


def mini_set(cards=40):
    """The lines of a guide for a set whose cards sell for 30 times their ungraded price in grade 9."""
    return [{"year": "1975", "brand": "TOPPS MINI", "card_number": str(number), "player": f"PLAYER {number}",
             "price_ungraded": "2.00", "price_psa8": "", "price_psa9": "60.00", "price_psa10": "240.00",
             "source": "", "as_of": ""} for number in range(1, cards + 1)]


def test_a_grade_9_price_far_beyond_what_is_usual_in_its_set_is_not_applied(tmp_path):
    """Cesar Cedeno #590 of 1975 Topps Mini: $2.38 ungraded, $1,495 in grade 9; the set's middle is 34 times."""
    cedeno = {"year": "1975", "brand": "TOPPS MINI", "card_number": "590", "player": "CESAR CEDENO",
              "price_ungraded": "2.38", "price_psa8": "", "price_psa9": "1495.00", "price_psa10": "1794.00",
              "source": "", "as_of": ""}
    aaron = cedeno | {"card_number": "660", "player": "HANK AARON", "price_ungraded": "17.27", "price_psa8": "450.00",
                      "price_psa9": "3125.01", "price_psa10": ""}
    guide = [*mini_set(), cedeno, aaron]
    card = {"card_code": "1975-TOPPSMINI-590-CEDENO", "year": "1975", "brand": "TOPPS MINI", "card_number": "590",
            "player": "CESAR CEDENO"}

    found = prices.guide_prices(card, guide)
    assert (found["price_ungraded"], found["price_psa9"], found["price_psa10"]) == ("2.38", "", "")
    assert found["price_note"] == (
        "the guide's grade 9 price of $1,495.00 is left out, and its PSA 10 price of $1,794.00 with it: it is 628 "
        "times the ungraded price ($2.38), where a card of this set sells for 30 times in the middle")
    assert found["price_product"].startswith("price guide: CESAR CEDENO #590")
    # with its only graded price gone, nothing is said of grading it: neither a gain nor a long shot
    priced = card | found
    assert prices.grading_gain(priced, 25) is None and prices.long_shot(priced) is None
    assert prices.grading_note(priced) == "the guide has only an ungraded price for this card"

    # a star whose 9 is dear, though not beyond ten times what is usual, keeps it (181 times, where 300 is the bound)
    kept = prices.guide_prices(card | {"card_code": "1975-TOPPSMINI-660-AARON", "card_number": "660",
                                       "player": "HANK AARON"}, guide)
    assert (kept["price_psa8"], kept["price_psa9"], kept["price_note"]) == ("450.00", "3125.01", "")
    # the bound is the set's own: in a set whose 9s are scarce (1971 Topps: 191 times) the same multiple is usual
    scarce = [entry | {"year": "1971", "brand": "TOPPS", "price_psa9": "400.00"} for entry in mini_set()]
    munson = cedeno | {"year": "1971", "brand": "TOPPS", "card_number": "590"}
    assert prices.guide_prices(card | {"year": "1971", "brand": "TOPPS"}, [*scarce, munson])["price_psa9"] == "1495.00"
    # ... and a guide that lists too few cards of a set to say what is usual leaves the price alone
    assert prices.guide_prices(card, [*mini_set(cards=20), cedeno])["price_psa9"] == "1495.00"
    assert pricedb_multiple(mini_set()) == 30.0 and pricedb_multiple(mini_set(cards=29)) is None

    # in the library: the guide keeps its line, the card does not get the price, and what was typed in stays
    typed = card | {"card_id": "box02-0064", "batch": "box02", "position": "2", "price_psa9": "1495.00",
                    "price_product": prices.BY_HAND}
    library = make_library(tmp_path, [card | {"card_id": "box02-0038", "batch": "box02", "position": "1"}, typed])
    with open(library / prices.GUIDE_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=prices.GUIDE_COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(guide)
    prices.price_library(library)
    looked_up, by_hand = catalogue(library)
    assert (looked_up["price_ungraded"], looked_up["price_psa9"], looked_up["price_psa10"]) == ("2.38", "", "")
    assert "is left out" in looked_up["price_note"] and by_hand["price_psa9"] == "1495.00"
    assert "CESAR CEDENO,2.38,,,,1495.00,1794.00" in (library / prices.GUIDE_FILE).read_text()


def pricedb_multiple(entries):
    from card_grading import pricedb
    return pricedb.grade9_multiple(entries)


def test_why_nothing_is_said_of_grading_a_card_that_has_prices():
    older = {"year": "1975", "price_ungraded": "2.00", "price_psa9": "60.00"}
    # judged as an 8 at most, and the guide has no price for an 8: its 9 is a long shot, not what it is judged by
    assert prices.judged_grade(older) is None and prices.long_shot(older) == (9, 60.0)
    assert prices.grading_note(older) == "the guide has no PSA 8 price, the grade a card of before 1980 is judged by"
    assert prices.grading_note(older | {"price_psa8": "20.00"}) == ""
    assert prices.grading_note({"year": "1981", "price_ungraded": "2.00", "price_psa10": "90.00"}) == (
        "the guide has no PSA 9 price, the highest grade that a card is judged by")
    # the scans rule the grades out that the guide has prices for
    worn = older | {"price_psa8": "20.00", "centering_worst": "52", "condition_grade": "6"}
    assert prices.grading_note(worn) == (
        "its scans allow a PSA 6 at most, and the guide has no price for that grade or a lower one")
    assert prices.grading_note({"year": "1981", "price_ungraded": "2.00"}) == (
        "the guide has only an ungraded price for this card")
    assert prices.grading_note({"year": "1981"}) == ""                          # no prices: nothing to explain


def test_unified_grade_hierarchy_drives_roi_and_ladder():
    from card_grading import app

    priced = {
        "year": "1975",
        "price_ungraded": "10.00",
        "price_psa6": "25.00",
        "price_psa7": "60.00",
        "price_psa8": "150.00",
        "price_psa9": "400.00",
        "price_psa10": "1200.00",
        "centering_worst": "66",     # OpenCV centring allows PSA 8 at most
        "condition_grade": "8",      # scan_grade == 8
    }

    # Without own_grade or ai_grade: scan fallback still rules out PSA 9 and 10
    assert prices.primary_grade(priced) == 8
    assert prices.judged_grade(priced) == (8, 150.0)
    assert prices.long_shot(priced) is None
    fallback_rungs = {r["grade"]: r for r in app.ladder(priced, fee=25.0)}
    assert fallback_rungs["8"]["mark"] == "judged" and fallback_rungs["8"]["ruled_out"] is False
    assert fallback_rungs["9"]["ruled_out"] is True
    assert fallback_rungs["10"]["ruled_out"] is True

    # With ai_grade: AI drives headline grade, ROI, +1 long shot, and unblocks ladder rungs
    ai_card = priced | {"ai_grade": "7", "centering_worst": "", "condition_grade": ""}
    assert prices.primary_grade(ai_card) == 7
    assert prices.judged_grade(ai_card) == (7, 60.0)
    assert prices.grading_gain(ai_card, fee=25.0) == pytest.approx(25.0)
    assert prices.long_shot(ai_card) == (8, 150.0)
    assert prices.long_shot_gain(ai_card, fee=25.0) == pytest.approx(115.0)
    # Even when AI-graded without OpenCV scan measurements, set_aside does not hedge about unmeasured scans
    ai_worth = priced | {"ai_grade": "8", "centering_worst": "", "condition_grade": ""}
    reasons = prices.set_aside_reasons(ai_worth, fee=25.0, min_gain=50.0, keep_value=5.0)
    assert any("worth grading" in r and "PSA 8" in r and "says nothing" not in r for r in reasons)

    # AI grade above OpenCV centring_grade is trusted directly, and ladder shows no contradictory ruled_out pills
    ai_high = priced | {"ai_grade": "9"}
    assert prices.primary_grade(ai_high) == 9
    assert prices.judged_grade(ai_high) == (9, 400.0)
    assert prices.long_shot(ai_high) == (10, 1200.0)
    ai_rungs = {r["grade"]: r for r in app.ladder(ai_high, fee=25.0)}
    assert ai_rungs["9"]["mark"] == "judged" and ai_rungs["9"]["ruled_out"] is False
    assert ai_rungs["10"]["mark"] == "long" and ai_rungs["10"]["ruled_out"] is False

    # Owner's own_grade overrides both ai_grade and scan_grade (including on pre-1980 cards)
    own_card = ai_card | {"own_grade": "9"}
    assert prices.primary_grade(own_card) == 9
    assert prices.judged_grade(own_card) == (9, 400.0)
    assert prices.long_shot(own_card) == (10, 1200.0)
    assert prices.long_shot(ai_card | {"own_grade": "10"}) is None

    # Grading notes explain missing guide prices in terms of own_grade or ai_grade
    sparse = {"year": "1981", "price_ungraded": "2.00", "price_psa9": "40.00"}
    assert prices.grading_note(sparse | {"ai_grade": "7"}) == (
        "the AI grade is PSA 7, and the guide has no price for that grade or a lower one")
    assert prices.grading_note(sparse | {"ai_grade": "7", "own_grade": "6"}) == (
        "your grade is PSA 6, and the guide has no price for that grade or a lower one")
