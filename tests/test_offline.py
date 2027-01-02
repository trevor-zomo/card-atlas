import csv
import json

import pytest

pytest.importorskip("cv2")

from card_grading import offline, pricedb, prices, sets  # noqa: E402

FLEER = """Reggie Jackson #650|1.86|31.00|166.71
Graig Nettles [Craig on Back] #87|11.42|149.98|920.68
Graig Nettles [Graig on Back] #87|2.73|31.00|72.49
Fernando Valenzuela #140 [RC]|3.28|61.00|668.81
Don Hood #547|1.06|20.39|64.99
Pete Vuckovich [Photo Don Hood] #547|1.66|31.00|71.00
Vern Ruhle #53|1.03||19.26
Checklist 268-315 #647|||
Complete Set #1-660|219.13||""".splitlines()

TOPPS = ["Hank Aaron #660|17.27|3125.01|3750.00", "Bob Robertson #409|1.10|33.00|", "Nolan Ryan #500|38.94|4500.00|"]


def exported(library):
    """The export by its sets, and the cards of every set by their number."""
    export = offline.guide_export(library)
    by_set = {(of_set["year"], of_set["brand"]): of_set for of_set in export["sets"]}
    cards = {key: {card["number"]: card for card in of_set["cards"]} for key, of_set in by_set.items()}
    return export, by_set, cards


def test_set_at_a_time_export_reads_one_consistent_snapshot(tmp_path):
    sets.add_sets(tmp_path, [("1986", "Fleer Basketball", ["First Player #57|1"], ""),
                             ("1989", "Upper Deck", ["Second Player #1|2"], "")])
    snapshot = pricedb.set_lines(tmp_path)
    assert next(snapshot)[0][0]["player"] == "FIRST PLAYER"
    # A new import while a phone downloads its guide must not mix revisions.
    sets.add_set(tmp_path, "1989", "Upper Deck", ["Another Player #1|3"])
    pricedb.ensure_synced(tmp_path)
    (cards, guide), = snapshot
    assert cards[0]["player"] == "SECOND PLAYER" and guide[0]["price_ungraded"] == "2.00"
    cards, guide = pricedb.all_lines(tmp_path)
    assert cards[1]["player"] == "ANOTHER PLAYER" and guide[1]["price_ungraded"] == "3.00"


def test_the_export_names_and_prices_every_card_of_the_lists(tmp_path):
    library = tmp_path / "library"
    sets.add_set(library, "1981", "Fleer", FLEER, "a price list")
    sets.add_set(library, "1975", "Topps", TOPPS, "a price list")
    sets.add_set(library, "1975", "Topps Mini", TOPPS, "a price list")
    export, by_set, cards = exported(library)

    assert export["format"] == offline.FORMAT and export["cards"] == 6 + 3 + 3
    assert list(by_set) == [("1975", "TOPPS"), ("1975", "TOPPS MINI"), ("1981", "FLEER")]
    # the cards come in the order of their numbers, and a line without a card number is no card
    assert [card["number"] for card in by_set["1981", "FLEER"]["cards"]] == ["53", "87", "140", "547", "647", "650"]
    assert cards["1981", "FLEER"]["650"] == {"number": "650", "player": "REGGIE JACKSON", "ungraded": "1.86",
                                             "psa9": "31.00", "psa10": "166.71"}
    # a price that is not known is left out (the list keeps no PSA 10 price without a grade 9 price beside it),
    # and a card without any price is there with its name
    assert cards["1981", "FLEER"]["53"] == {"number": "53", "player": "VERN RUHLE", "ungraded": "1.03"}
    assert cards["1981", "FLEER"]["647"] == {"number": "647", "player": "CHECKLIST 268-315"}
    # a card with variations has the prices of the cheapest, and the dearest is named: as the library prices it
    nettles = cards["1981", "FLEER"]["87"]
    assert (nettles["player"], nettles["ungraded"], nettles["psa9"]) == ("GRAIG NETTLES", "2.73", "31.00")
    assert (nettles["dearest"], nettles["dearest_name"]) == ("11.42", "GRAIG NETTLES (CRAIG ON BACK)")
    row = {"year": "1981", "brand": "FLEER", "card_number": "87", "player": "GRAIG NETTLES", "card_code": "x"}
    assert prices.guide_prices(row, prices.load_guide(library))["price_dearest"] == nettles["dearest"]
    # variations that show different players are one card of the list, under both names
    hood = cards["1981", "FLEER"]["547"]
    assert hood["player"] == "DON HOOD | PETE VUCKOVICH" and hood["ungraded"] == "1.06"
    assert hood["dearest_name"] == "PETE VUCKOVICH (PHOTO DON HOOD)"

    # the two sizes of 1975 Topps name each other; no other set has a twin
    assert by_set["1975", "TOPPS"]["twin"] == "TOPPS MINI" and by_set["1975", "TOPPS MINI"]["twin"] == "TOPPS"
    assert by_set["1981", "FLEER"]["twin"] == ""


def test_offline_prices_include_lower_grades_and_separate_sports(tmp_path):
    sets.add_set(tmp_path, "1976", "Topps", ["Baseball Player #500|5||"])
    sets.add_set(tmp_path, "1976", "Topps Football", ["Football Player #500|3|80|500|15|10|6"])
    _, _, cards = exported(tmp_path)
    assert cards["1976", "TOPPS"]["500"] == {"number": "500", "player": "BASEBALL PLAYER", "ungraded": "5.00"}
    assert cards["1976", "TOPPS FOOTBALL"]["500"] == {
        "number": "500", "player": "FOOTBALL PLAYER", "ungraded": "3.00",
        "psa6": "6.00", "psa7": "10.00", "psa8": "15.00", "psa9": "80.00", "psa10": "500.00",
    }


def test_asks_follow_the_selected_raw_price_and_keep_source_notes_private(tmp_path):
    sets.add_set(tmp_path, "1996", "Pinnacle", [
        "First Player #1|0.20|8|||||Raw Sportlots EX/NM · PSA 9",
        "Second Player #2|2.00||||||Raw SportsCardsPro",
        "Third Player #3||9|||||Raw Sportlots NM",
        "Fourth Player [Red] #4|1.00||||||Raw Sportlots NM",
        "Fourth Player [Blue] #4|0.50||||||Private notes",
        "Fifth Player #5|0.40||||||Raw Sportlots VG private details",
    ])
    export, _, cards = exported(tmp_path)
    listing = cards["1996", "PINNACLE"]
    assert listing["1"]["ask_condition"] == "EX/NM" and listing["1"]["psa9"] == "8.00"
    assert listing["5"]["ask_condition"] == "VG"
    assert all("ask_condition" not in listing[n] for n in ("2", "3", "4"))
    assert "private" not in json.dumps(export).lower()
    assert "source" not in prices.guide_prices(listing["1"] | {
        "year": "1996", "brand": "PINNACLE", "card_number": "1"}, prices.load_guide(tmp_path))


def test_a_freak_grade_9_price_is_left_out_of_the_export_as_it_is_of_the_library(tmp_path):
    # thirty cards whose 9 sells for 30 times ungraded, and one common at 628 times (see test_prices.py)
    lines = [f"Player {number} #{number}|2.00|60.00|" for number in range(1, 31)]
    library = tmp_path / "library"
    sets.add_set(library, "1975", "Topps Mini", [*lines, "Cesar Cedeno #590|2.38|1495.00|1794.00",
                                                 "Hank Aaron #660|17.27|3125.01|3750.00"], "a price list")
    _, _, cards = exported(library)
    assert cards["1975", "TOPPS MINI"]["590"] == {"number": "590", "player": "CESAR CEDENO", "ungraded": "2.38"}
    assert cards["1975", "TOPPS MINI"]["660"]["psa9"] == "3125.01"
    assert cards["1975", "TOPPS MINI"]["1"] == {"number": "1", "player": "PLAYER 1", "ungraded": "2.00",
                                                "psa9": "60.00"}


def test_the_version_changes_with_the_lists_and_the_prices_and_only_then(tmp_path):
    library = tmp_path / "library"
    sets.add_set(library, "1981", "Fleer", FLEER, "a price list", as_of="2026-11-18")
    first = offline.guide_export(library)
    assert offline.guide_export(library)["version"] == first["version"]
    assert offline.signature(library) == offline.signature(library)

    # the same list once more, from another source and on another day: nothing that the phone keeps has changed
    seen = offline.signature(library)
    sets.add_set(library, "1981", "Fleer", FLEER, "the same list, read again", as_of="2026-11-21")
    assert offline.signature(library) != seen
    assert offline.guide_export(library)["version"] == first["version"]

    # another price, another name, another set: each is another version
    dearer = [line.replace("|1.86|", "|2.10|") for line in FLEER]
    sets.add_set(library, "1981", "Fleer", dearer, "a price list")
    second = offline.guide_export(library)
    assert second["version"] != first["version"]
    sets.add_set(library, "1982", "Fleer", ["Cal Ripken Jr. #176 [RC]|20.00|150.00|"], "a price list")
    assert offline.guide_export(library)["version"] not in (first["version"], second["version"])


def test_a_set_that_only_the_price_guide_has_is_exported_with_the_cards_that_it_names(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    with open(library / prices.GUIDE_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=prices.GUIDE_COLUMNS, restval="")
        writer.writeheader()
        writer.writerow({"year": "1969", "brand": "TOPPS", "card_number": "260",
                         "player": "REGGIE JACKSON (ROOKIE CARD)", "price_ungraded": "450", "price_psa8": "4200"})
    _, by_set, cards = exported(library)
    assert cards["1969", "TOPPS"]["260"] == {"number": "260", "player": "REGGIE JACKSON", "ungraded": "450.00",
                                             "psa8": "4200.00"}
    assert by_set["1969", "TOPPS"]["twin"] == ""


def test_a_library_without_lists_exports_none_and_the_command_writes_the_file(tmp_path, capsys):
    library = tmp_path / "library"
    library.mkdir()
    export = offline.guide_export(library)
    assert export["sets"] == [] and export["cards"] == 0 and export["version"]

    sets.add_set(library, "1981", "Fleer", FLEER, "a price list")
    offline.main(["--library", str(library), "--output", str(tmp_path / "guide.json")])
    written = json.loads((tmp_path / "guide.json").read_text())
    assert written["cards"] == 6 and written["version"] == offline.guide_export(library)["version"]
    assert "6 cards of 1 set(s)" in capsys.readouterr().out


@pytest.mark.usefixtures("csv_mirror")
def test_offline_and_confirmed_quotes_agree_on_the_first_matching_name_and_printing(tmp_path):
    sets.add_set(tmp_path, "1984", "Fleer Update", [
        "Test Player [Red] #U-15|9|25|||||Raw Sportlots NM",
        "Test Player [Blue] #U-15|3|12|||||Raw Sportlots VG private note",
        "Another Player #U-16|1|7",
    ])
    # A manually edited checklist can use another spelling of the number,
    # list multiple names, or disagree with the price file altogether.
    path = tmp_path / pricedb.CHECKLIST_FILE
    path.write_text("year,brand,card_number,player\n"
                    "1984,Fleer Update,U15,SOMEONE ELSE | TEST PLAYER\n"
                    "1984,Fleer Update,U16,SOMEONE ELSE\n")
    _, _, cards = exported(tmp_path)
    first = cards["1984", "FLEER UPDATE"]["U15"]
    confirmed = {"year": "1984", "brand": "Fleer Update", "card_number": "U15", "player": "TEST PLAYER",
                 "card_code": "confirmed"}
    with pricedb.SqliteGuide(tmp_path) as guide:
        quote, dearest = prices.guide_lookup(confirmed, guide, include_source=True)
    assert first["ungraded"] == quote["price_ungraded"] == "3.00"
    assert first["psa9"] == quote["price_psa9"] == "12.00"
    assert first["dearest"] == quote["price_dearest"] == "9.00"
    assert first["dearest_name"] == dearest["player"]
    assert first["ask_condition"] == "VG" and "private note" in quote["source"]
    assert "private note" not in json.dumps(cards["1984", "FLEER UPDATE"])
    assert cards["1984", "FLEER UPDATE"]["U16"] == {"number": "U16", "player": "SOMEONE ELSE"}
