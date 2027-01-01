import contextlib
import csv
import datetime
import http.client
import io
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

from synthetic_surround import scanner_surround

pytest.importorskip("cv2")

from card_grading import app, backup, capture, pricedb, prices, sets  # noqa: E402


def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    columns = list(dict.fromkeys(column for row in rows for column in row))
    capture.write_catalogue(library / "cards.csv", columns, rows)
    return library


def catalogue(library):
    return capture.read_catalogue(library / "cards.csv")[1]


def test_csv_grade_quotes_below_six_are_preserved_only_on_the_same_printing(tmp_path):
    source = tmp_path / "guide.csv"
    source.write_text("product-name,grade-3-price,psa-5-price,price_psa1\nTest Player #10,3.25,7.50,1\n")
    pricedb.import_pricecharting_csv(tmp_path, source, year="1971", brand="Topps")
    row, = pricedb.all_lines(tmp_path)[1]
    assert (row["price_psa1"], row["price_psa3"], row["price_psa5"]) == ("1.00", "3.25", "7.50")
    assert not row["price_ungraded"] and not row["price_psa4"]
    source.write_text("product-name,loose-price\nTest Player #10,4\nTest Player [Other] #10,5\n")
    pricedb.import_pricecharting_csv(tmp_path, source, year="1971", brand="Topps")
    same, variant = pricedb.all_lines(tmp_path)[1]
    assert same["price_psa3"] == "3.25" and not variant["price_psa3"]


def test_parse_console_name_and_product_name():
    assert pricedb.parse_console_name("Baseball Cards 1981 Fleer") == ("1981", "FLEER")
    assert pricedb.parse_console_name("Baseball Cards 1975 Topps Mini") == ("1975", "TOPPS MINI")
    assert pricedb.parse_console_name("1989 Upper Deck Baseball") == ("1989", "UPPER DECK")
    assert pricedb.parse_console_name("1989-90 Hoops Basketball", sport="basketball") == (
        "1989", "NBA HOOPS BASKETBALL")
    assert pricedb.parse_console_name("1989 OPC Baseball") == ("1989", "O-PEE-CHEE")
    assert pricedb.parse_console_name("1975 Topps") == ("1975", "TOPPS")
    assert pricedb.parse_console_name("Basketball Cards 1986 Fleer") is None
    assert pricedb.parse_console_name("Pokemon Base Set 1999") is None
    assert pricedb.parse_console_name("NES") is None
    assert pricedb.parse_console_name("Basketball Cards 1986 Fleer", sport="all") == ("1986", "FLEER BASKETBALL")
    football = ("1976", "TOPPS FOOTBALL")
    assert pricedb.parse_console_name("Football Cards 1976 Topps", sport="football") == football
    assert pricedb.parse_console_name("1976 Topps Football", sport="all") == football
    assert pricedb.parse_console_name("1976 Topps", "Football Cards", sport="all") == football
    assert pricedb.parse_console_name("1976 Topps Football") is None
    assert pricedb.parse_console_name("1976 Topps Baseball", sport="football") is None
    assert pricedb.parse_console_name("1976 Fleer Team Action", sport="football") == (
        "1976", "FLEER TEAM ACTION FOOTBALL")

    parsed = pricedb.parse_product_name("Graig Nettles [Craig on Back] #87")
    assert parsed == {"card_number": "87", "name": "GRAIG NETTLES", "variation": "CRAIG ON BACK", "rookie": False}
    rookie = pricedb.parse_product_name("Fernando Valenzuela #140 [RC]")
    assert rookie == {"card_number": "140", "name": "FERNANDO VALENZUELA", "variation": "", "rookie": True}
    assert pricedb.parse_product_name("Complete Set #1-660") is None
    assert pricedb.parse_product_name("Wax Box") is None
    assert pricedb.parse_product_name("Wax Box #NNO") is None


def test_sqlite_lists_survive_missing_or_edited_sources_and_round_trip(tmp_path):
    from card_grading import interchange, offline

    library = tmp_path / "lib"
    library.mkdir()
    cards, guide = library / pricedb.CHECKLIST_FILE, library / pricedb.GUIDE_FILE
    cards.write_text("year,brand,card_number,player,source\n1981,Fleer,57,RYAN,list\n")
    guide.write_text("year,brand,card_number,player,source,price_psa3\n1981,Fleer,57,RYAN,sales,3.00\n")
    original = pricedb.all_lines(library)
    seen = offline.signature(library)
    cards.unlink()
    guide.write_text("invalid data")
    assert pricedb.all_lines(library) == original
    assert offline.signature(library) == seen
    sets.add_set(library, "1981", "Fleer", ["Ryan #57|4"], "new")
    assert not cards.exists() and guide.read_text() == "invalid data"
    line, = prices.load_guide(library)
    assert (line["price_ungraded"], line["price_psa3"]) == ("4.00", "3.00")
    assert "sales" in line["source"] and "new" in line["source"]
    folder = tmp_path / "export"
    interchange.export(library, folder)
    target = tmp_path / "target"
    args = ["--library", str(target), "import-sets", str(folder)]
    interchange.main(args)
    assert pricedb.all_lines(target) == pricedb.all_lines(library)
    assert not list(target.glob("*.csv"))
    sets.add_set(target, "1981", "Fleer", ["Replaced #12|6"])
    updated = pricedb.all_lines(target)
    token = pricedb.revision(target)
    good = (folder / guide.name).read_bytes()
    (folder / guide.name).write_text("no data")
    with pytest.raises(SystemExit, match="no column"):
        interchange.main(args)
    assert pricedb.all_lines(target) == updated and pricedb.revision(target) == token
    (folder / guide.name).write_bytes(good)
    interchange.main(args)
    assert pricedb.all_lines(target) == pricedb.all_lines(library)


def test_stale_set_mirrors_cannot_replace_native_lists_on_mode_switch(tmp_path, monkeypatch):
    from card_grading import interchange

    library = tmp_path / "library"
    sets.add_set(library, "1981", "Fleer", ["First #1|5"])
    saved = pricedb.all_lines(library)
    old = library / pricedb.GUIDE_FILE
    old.write_text("year,brand,card_number,player\n1971,Topps,42,OTHER\n")
    monkeypatch.setenv("CARD_GRADING_CSV_MIRROR", "1")
    with pytest.raises(pricedb.PriceDbError, match="newer set lists"):
        pricedb.ensure_synced(library)
    with pytest.raises(sets.SetError, match="newer set lists"):
        sets.add_set(library, "1975", "Topps Mini", ["Second #2|4"])
    with pytest.raises(prices.PriceError, match="newer set lists"):
        prices.load_guide(library)
    assert "OTHER" in old.read_text()
    monkeypatch.delenv("CARD_GRADING_CSV_MIRROR")
    assert pricedb.all_lines(library) == saved
    folder = tmp_path / "export"
    interchange.export(library, folder)
    for name in (pricedb.GUIDE_FILE, pricedb.CHECKLIST_FILE):
        (library / name).write_bytes((folder / name).read_bytes())
    pricedb.import_lists(library, library)
    monkeypatch.setenv("CARD_GRADING_CSV_MIRROR", "1")
    assert pricedb.all_lines(library) == saved
    sets.add_set(library, "1975", "Topps Mini", ["Second #2|4"])
    assert len(prices.load_guide(library)) == 2


def test_one_price_edit_in_a_complete_export_only_updates_that_printing(tmp_path):
    from card_grading import interchange

    library = tmp_path / "library"
    sets.add_set(library, "1981", "Fleer", ["First #1|5", "Other #2|2"], "source")
    folder = tmp_path / "export"
    interchange.export(library, folder)
    guide = folder / pricedb.GUIDE_FILE
    with guide.open(newline="") as f:
        entries = list(csv.DictReader(f))
    entries[1]["price_ungraded"] = "4.00"
    with guide.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=pricedb.GUIDE_COLUMNS)
        writer.writeheader()
        writer.writerows(entries)
    with contextlib.closing(sqlite3.connect(library / pricedb.DB_FILE)) as conn:
        conn.execute("CREATE TABLE touched (kind TEXT, op TEXT, player TEXT)")
        for kind in ("checklist", "guide"):
            for op, side in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")):
                conn.execute(f"""CREATE TRIGGER track_{kind}_{op} AFTER {op} ON {kind} BEGIN
                    INSERT INTO touched VALUES ('{kind}', '{op}', {side}.player); END""")
        pricedb.import_lists(library, folder)
        assert conn.execute("SELECT * FROM touched").fetchall() == [("guide", "UPDATE", "OTHER")]
        assert prices.load_guide(library) == entries
        before = pricedb.revision(library)
        checklist = folder / pricedb.CHECKLIST_FILE
        lines = checklist.read_text().splitlines()
        checklist.write_text("\n".join([*lines, lines[-1]]) + "\n")
        with pytest.raises(pricedb.PriceDbError, match="Repeated checklist"):
            pricedb.import_lists(library, folder)
        assert pricedb.revision(library) == before
        assert conn.execute("SELECT COUNT(*) FROM touched").fetchone() == (1,)


def test_edit_to_first_list_during_second_import_rolls_back_both(tmp_path, monkeypatch):
    from card_grading import interchange

    old, new = tmp_path / "old", tmp_path / "new"
    sets.add_set(old, "1981", "Fleer", ["First #1|5"])
    sets.add_set(new, "1975", "Topps Mini", ["Second #2|4"])
    original = pricedb.all_lines(old)
    version = pricedb.revision(old)
    folder = tmp_path / "export"
    interchange.export(new, folder)
    sync = pricedb._sync_csv

    def replace_first(*args, **kwargs):
        sync(*args, **kwargs)
        if kwargs["guide"]:
            (folder / pricedb.CHECKLIST_FILE).write_text("part of the next edit")

    monkeypatch.setattr(pricedb, "_sync_csv", replace_first)
    with pytest.raises(pricedb.PriceDbError, match="changed during import"):
        pricedb.import_lists(old, folder)
    assert pricedb.revision(old) == version and pricedb.all_lines(old) == original


def test_native_set_write_rolls_back_checklist_when_price_storage_fails(tmp_path):
    sets.add_set(tmp_path, "1981", "Fleer", ["First #1|5"])
    original = pricedb.all_lines(tmp_path)
    version = pricedb.revision(tmp_path)
    with contextlib.closing(sqlite3.connect(tmp_path / pricedb.DB_FILE)) as conn:
        conn.execute("""CREATE TRIGGER price_failure BEFORE UPDATE ON guide
                        BEGIN SELECT RAISE(ABORT, 'price rejected'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="price rejected"):
        sets.add_set(tmp_path, "1981", "Fleer", ["Changed #1|6", "New #3|7"])
    assert pricedb.revision(tmp_path) == version and pricedb.all_lines(tmp_path) == original


def test_sqlite_set_edits_preserve_other_products_and_partial_quotes_are_atomic(tmp_path):
    sets.add_sets(tmp_path, [("1981", "Fleer", ["First #1|5", "Other #2|2"], "source"),
                             ("1975", "Topps Mini", ["Another #1|1"], "source")])

    def identities():
        with contextlib.closing(sqlite3.connect(tmp_path / "prices.db")) as db:
            return dict(db.execute("SELECT player,id FROM guide"))

    previous = identities()
    sets.add_set(tmp_path, "1975", "Topps Mini", ["Updated #2|4"])
    assert identities()["FIRST"] == previous["FIRST"]
    sets.add_set(tmp_path, "1981", "Fleer", ["First #1|5", "Other #2|3"], "source")
    assert identities()["FIRST"] == previous["FIRST"] and identities()["OTHER"] == previous["OTHER"]
    before = pricedb.revision(tmp_path)
    sets.add_set(tmp_path, "1981", "Fleer", ["First #1|5", "Other #2|3"], "source")
    assert pricedb.revision(tmp_path) == before
    extra = ["First #1|10|||12", "Other [Blue] #2||||20"]
    with pytest.raises(sets.SetError, match="No exact guide entry"):
        sets.fill_prices(tmp_path, [("1981", "Fleer", extra, "sales")])
    assert pricedb.revision(tmp_path) == before
    partial = [("1981", "Fleer", extra[:1], "sales")]
    assert sets.fill_prices(tmp_path, partial) == 1
    row = next(r for r in prices.load_guide(tmp_path) if r["player"] == "FIRST")
    assert row["price_ungraded"] == "5.00" and row["price_psa8"] == "12.00"
    assert "source" in row["source"] and "sales" in row["source"]
    seen = pricedb.revision(tmp_path)
    assert identities()["FIRST"] == previous["FIRST"]
    assert sets.fill_prices(tmp_path, partial) == 0
    assert pricedb.revision(tmp_path) == seen and not list(tmp_path.glob("*.csv"))


def test_plain_numbers_preserve_padding_without_losing_set_specific_prefixes():
    assert pricedb.number_key("1981", "toppsbasketball", "067") == "067"
    assert pricedb.number_key("1981", "toppsbasketball", " #067 ") == "067"
    assert pricedb.number_key("1981", "toppsbasketball", "67-MW") == "m67"
    assert pricedb.number_key("1984", "fleerupdate", "27") == "27"
    assert pricedb.number_key("1984", "fleerupdate", "U27") == "u-27"
    assert pricedb.number_key("1984", "fleer", "U27") == "u27"


def test_lettered_donruss_and_update_numbers_stay_distinct(tmp_path):
    sets.add_sets(tmp_path, [
        ("1984", "Donruss", ["A Player #A|2", "B Player #B|3"], "lettered"),
        ("1984", "Fleer", ["Base Player #27|4"], "base"),
        ("1984", "Fleer Update", ["Update Player #U27|5", "Other Player #U-3|1"], "update"),
        ("1986", "Topps Traded", ["Traded Player #11T|6"], "traded"),
        ("1997", "Collector's Choice Update", ["Update Player #U1|7"], "update"),
    ])
    with pricedb.SqliteGuide(tmp_path) as guide:
        def price(year, maker, number):
            return prices.guide_prices({"year": year, "brand": maker, "card_number": number}, guide)["price_ungraded"]

        assert price("1984", "Donruss", "#A") == "2.00"
        assert price("1984", "Donruss", "B") == "3.00"
        assert price("1984", "Fleer", "27") == "4.00"
        assert price("1984", "Fleer Update", "U-27") == price("1984", "Fleer Update", "u27") == "5.00"
        assert price("1984", "Fleer Update", "27") == price("1984", "Fleer", "U27") == ""
        assert price("1986", "Topps Traded", "11T") == "6.00"
        assert price("1986", "Topps Traded", "11") == ""
        assert price("1997", "Collector's Choice Update", "u1") == "7.00"
        assert price("1997", "Collectors Choice Update", "U-1") == "7.00"
        assert price("1997", "Collectors Choice Update", "1") == ""


@pytest.mark.parametrize(("season", "maker", "sport", "brand"), [
    ("1979-80", "Topps", "basketball", "TOPPS BASKETBALL"),
    ("1979/80", "Topps Hockey", "hockey", "TOPPS HOCKEY"),
    ("1979–1980", "O-Pee-Chee", "hockey", "O-PEE-CHEE HOCKEY"),
    ("1979", "OPC", "hockey", "O-PEE-CHEE HOCKEY"),
])
def test_seasons_keep_the_start_year_and_sport(tmp_path, season, maker, sport, brand):
    assert pricedb.parse_console_name(f"{season} {maker}", sport=sport) == ("1979", brand)
    assert pricedb.parse_console_name(f"{sport} Cards {season} {maker}", sport="all") == ("1979", brand)
    assert pricedb.parse_console_name(f"{season} {maker}", f"{sport} cards", sport="all") == ("1979", brand)
    assert pricedb.parse_console_name(f"{season} {maker}", "baseball", sport=sport) is None
    assert pricedb.parse_console_name("1979-81 Topps", sport=sport) is None
    assert pricedb.parse_console_name("1979 Topps Hockey", "Basketball", sport="all") is None
    source = tmp_path / "prices.csv"
    source.write_text("genre,product-name,loose-price\n"
                      f"{sport},Test Player #18,21\nBaseball,Baseball Player #18,8\n")
    imported = pricedb.import_pricecharting_csv(tmp_path, source, year=season, brand=maker, sport=sport)
    assert imported["guide_rows"] == imported["checklist_rows"] == 1
    with pricedb.SqliteGuide(tmp_path) as guide:
        key = pricedb.card_key(dict(year="1979", brand=brand, card_number="18"))
        assert guide.cards[key][0]["price_ungraded"] == "21.00"
    with pytest.raises(pricedb.PriceDbError):
        pricedb.import_pricecharting_csv(tmp_path, source, year="1979-80", brand="Topps Football", sport=sport)


def test_import_and_product_match_keep_sport_number_and_region(tmp_path):
    source = tmp_path / "sports.csv"
    source.write_text("console-name,product-name,loose-price\n"
                      "Baseball Cards 1981 Topps,First Player #67,1\n"
                      "1981-82 Topps Basketball,Second Player #67E,2\n"
                      "Hockey Cards 1981 Topps,Third Player #W67,3\n"
                      "Football Cards 1981 Topps,Fourth Player #67,4\n")
    imported = pricedb.import_pricecharting_csv(tmp_path, source, sport="all")
    assert imported["guide_rows"] == imported["checklist_rows"] == 4
    source.write_text("console-name,product-name,loose-price\nHockey Cards 1981 Topps,Third Player #67,55\n")
    with pytest.raises(pricedb.PriceDbError, match="region"):
        pricedb.import_pricecharting_csv(tmp_path, source, sport="hockey")
    with pricedb.SqliteGuide(tmp_path) as guide:
        for i, (brand, n) in enumerate([("topps", "67"), ("toppsbasketball", "e67"),
                                        ("toppshockey", "w67"), ("toppsfootball", "67")], 1):
            row, = guide.cards[("1981", brand, n)]
            assert row["card_number"] == n.upper() and row["price_ungraded"] == f"{i}.00"
    other = {"console-name": "1981 Topps Hockey", "product-name": "Third Player #67"}
    assert not pricedb.is_api_match(dict(year="1981", brand="TOPPS", card_number="67"), other)
    assert not pricedb.is_api_match(dict(year="1981", brand="TOPPS HOCKEY", card_number="E67"), other)


@pytest.mark.parametrize("console", [True, False])
def test_football_export_never_replaces_baseball_in_the_same_year(tmp_path, console):
    sets.add_set(tmp_path, "1976", "Topps", ["Baseball Player #500|5||"], "original")
    source = tmp_path / "football.csv"
    source.write_text(("console-name," if console else "") + "genre,product-name,loose-price\n"
                      + ("Football Cards 1976 Topps," if console else "") + "Football,Football Player #500,3\n"
                      + ("Baseball Cards 1976 Topps," if console else "") + "Baseball,Baseball Player #500,8\n")
    result = pricedb.import_pricecharting_csv(tmp_path, source, year="1976", brand="Topps", sport="football")
    assert result["guide_rows"] == result["checklist_rows"] == 1
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert guide.cards[("1976", "topps", "500")][0]["price_ungraded"] == "5.00"
        assert guide.cards[("1976", "toppsfootball", "500")][0]["price_ungraded"] == "3.00"


@pytest.mark.usefixtures("csv_mirror")
def test_import_sportscardspro_csv_fills_psa8_checklist_and_preserves_across_csv_edits(tmp_path):
    brett = {
        "card_id": "box02-0001", "batch": "box02", "position": "1", "year": "1975", "brand": "TOPPS MINI",
        "card_number": "228", "player": "GEORGE BRETT", "card_code": "1975-TOPPSMINI-228-BRETT",
        "card_size": "mini", "identify_note": "",
    }
    jackson = {
        "card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1981", "brand": "FLEER",
        "card_number": "650", "player": "REGGIE JACKSON", "card_code": "1981-FLEER-650-JACKSON",
        "card_size": "standard", "identify_note": "",
    }
    library = make_library(tmp_path, [brett, jackson])
    # Existing local CSV lacks PSA 8 for 1975 Topps Mini
    sets.add_set(library, "1975", "Topps Mini", ["George Brett #228 [RC]|60.00|2400.00|"])

    # SportsCardsPro bulk CSV download with legacy PriceCharting headers (including new-price = PSA 8)
    scp_csv = tmp_path / "sportscardspro.csv"
    scp_csv.write_text(
        "id,console-name,product-name,loose-price,cib-price,new-price,graded-price,"
        "box-only-price,manual-only-price,genre\n"
        "101,Baseball Cards 1975 Topps Mini,George Brett #228 [RC],"
        "$75.00,$250.00,$1150.00,$2900.00,,$25000.00,Baseball Cards\n"
        "102,Baseball Cards 1975 Topps Mini,Robin Yount #223 [RC],$35.00,,$420.00,$1200.00,,$9000.00,Baseball Cards\n"
        "103,Baseball Cards 1975 Topps Mini,Complete Set #1-660,$950.00,,,,,,Baseball Cards\n"
        "201,Baseball Cards 1981 Fleer,Reggie Jackson #650,$2.25,,$11.50,$32.00,,$175.00,Baseball Cards\n"
        "202,Basketball Cards 1986 Fleer,Michael Jordan #57 [RC],"
        "$3000.00,,$8000.00,$18000.00,,$200000.00,Basketball Cards\n"
        "203,NES,Super Mario Bros,$15.00,,,,,,Video Games\n",
        encoding="utf-8",
    )

    result = pricedb.import_pricecharting_csv(library, scp_csv)
    assert result["sets"] == 2
    assert result["checklist_rows"] == 3
    assert result["guide_rows"] == 3
    assert result["psa8_rows"] == 3

    # Pricing now reads directly from SQLite and populates PSA 7 (cib-price) & PSA 8 for pre-1980 Topps Mini!
    assert prices.price_library(library) == (2, 2)
    rows = catalogue(library)
    assert (rows[0]["price_ungraded"], rows[0]["price_psa7"], rows[0]["price_psa8"], rows[0]["price_psa9"]) == (
        "75.00", "250.00", "1150.00", "2900.00"
    )
    # A standalone guide still shows the historical grade 8 comparison.
    # The image-free catalogue entry cannot recommend a physical submission.
    guide_only = {k: v for k, v in rows[0].items() if k != "card_id"}
    assert prices.judged_grade(guide_only) == (8, 1150.0)
    assert prices.judged_grade(rows[0]) is None and prices.submission_quote(rows[0]) is None
    assert (rows[1]["price_ungraded"], rows[1]["price_psa8"], rows[1]["price_psa9"], rows[1]["price_psa10"]) == (
        "2.25", "11.50", "32.00", "175.00"
    )

    # Checklist in SQLite includes the imported 1975 Topps Mini cards (2 cards: Brett + Yount)
    inv = sets.inventory(rows, sets.load_checklist(library))
    mini = next(item for item in inv if item["brand"] == "TOPPS MINI")
    assert mini["cards"] == 2 and mini["have"] == 1 and mini["missing"][0]["card_number"] == "223"

    # Adding another unrelated set to price_guide.csv must NOT overwrite 1975 Topps Mini's SportsCardsPro PSA 8!
    sets.add_set(library, "1982", "Fleer", ["Cal Ripken #176 [RC]|25.00|120.00|600.00"])
    assert prices.price_library(library) == (2, 2)
    assert catalogue(library)[0]["price_psa8"] == "1150.00"


def test_import_single_set_csv_without_console_name_and_filter_with_console_name(tmp_path):
    library = make_library(tmp_path, [
        {"card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1981", "brand": "FLEER",
         "card_number": "57", "player": "NOLAN RYAN", "card_code": "1981-FLEER-57-RYAN"},
    ])
    single_csv = tmp_path / "single.csv"
    single_csv.write_text("product-name,ungraded-price,grade-8-price,grade-9-price,psa-10-price\n"
                          "Nolan Ryan #57,$4.50,$18.00,$52.00,$350.00\n")
    with pytest.raises(pricedb.PriceDbError, match="console-name"):
        pricedb.import_pricecharting_csv(library, single_csv)
    imported = pricedb.import_pricecharting_csv(library, single_csv, year="1981", brand="Fleer")
    assert imported["guide_rows"] == 1 and imported["psa8_rows"] == 1
    assert prices.price_library(library) == (1, 1)
    assert catalogue(library)[0]["price_psa8"] == "18.00"

    # Multi-set CSV with year/brand filter keeps only the requested set
    multi_csv = tmp_path / "multi.csv"
    multi_csv.write_text(
        "console-name,product-name,loose-price,new-price\n"
        "Baseball Cards 1981 Fleer,Nolan Ryan #57,$5.00,$22.00\n"
        "Baseball Cards 1982 Topps,Cal Ripken #21 [RC],$30.00,$120.00\n"
    )
    filtered = pricedb.import_pricecharting_csv(library, multi_csv, year="1982", brand="Topps")
    assert filtered["sets"] == 1
    breakdown = {(item["year"], item["brand"]) for item in pricedb.set_breakdown(library)}
    assert ("1981", "FLEER") in breakdown and ("1982", "TOPPS") in breakdown
    # 1981 Fleer stayed at 18.00 (was not overwritten when filtering for 1982 Topps)
    prices.price_library(library)
    assert catalogue(library)[0]["price_psa8"] == "18.00"


def test_pricecharting_api_sync_maps_all_four_grades_and_redacts_token(tmp_path):
    mini_brett = {
        "card_id": "box02-0001", "batch": "box02", "position": "1", "year": "1975", "brand": "TOPPS MINI",
        "card_number": "228", "player": "GEORGE BRETT", "card_code": "1975-TOPPSMINI-228-BRETT",
        "card_size": "mini", "price_ungraded": "60.00", "price_psa9": "2400.00",
    }
    mini_brett_copy = mini_brett | {"card_id": "box02-0002", "position": "2"}
    hand_card = {
        "card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1981", "brand": "FLEER",
        "card_number": "1", "player": "PETE ROSE", "card_code": "1981-FLEER-1-ROSE",
        "price_psa9": "99.00", "price_product": prices.BY_HAND,
    }
    library = make_library(tmp_path, [mini_brett, mini_brett_copy, hand_card])

    queries = []

    def fake_fetch(query, token):
        queries.append((query, token))
        # Return standard (non-mini) on first call if wrong — here return the matching Mini product
        return {
            "status": "success",
            "console-name": "Baseball Cards 1975 Topps Mini",
            "product-name": "George Brett #228 [RC]",
            "loose-price": 7500,
            "new-price": 115000,
            "graded-price": 290000,
            "manual-only-price": 2500000,
        }

    looked_up, found = pricedb.sync_from_api(library, token="secret-tok-123", fetch=fake_fetch, pause=0)
    assert (looked_up, found) == (1, 1)
    assert len(queries) == 1   # two copies cost one API call; hand-entered card skipped

    rows = catalogue(library)
    for row in rows[:2]:
        assert (row["price_ungraded"], row["price_psa8"], row["price_psa9"], row["price_psa10"]) == (
            "75.00", "1150.00", "2900.00", "25000.00"
        )
    assert rows[2]["price_psa9"] == "99.00"

    # Cached in prices.db for offline re-pricing without API calls
    summary = pricedb.stats(library)
    assert summary["guide_rows"] == 1 and summary["psa8_rows"] == 1

    # Mini card must NOT match standard non-mini product
    assert not pricedb.is_api_match(mini_brett, {
        "console-name": "Baseball Cards 1975 Topps",
        "product-name": "George Brett #228 [RC]",
    })
    assert pricedb.is_api_match(mini_brett, {
        "console-name": "Baseball Cards 1975 Topps Mini",
        "product-name": "George Brett #228 [RC]",
    })

    # Token redaction safety
    assert "secret-tok-123" not in pricedb._redact_url(
        "HTTP Error 401: https://www.pricecharting.com/api/product?t=secret-tok-123&q=test",
        "secret-tok-123",
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_backup_before_first_scan_protects_other_guides_and_independent_edits(tmp_path, legacy):
    library = tmp_path / "source" / "collection"
    other = tmp_path / "other" / "collection"
    disk = tmp_path / "backups"
    disk.mkdir()
    target = disk / library.name
    sets.add_set(library, "1981", "Fleer", ["Ryan #57|2"])
    if legacy:
        with contextlib.closing(sqlite3.connect(library / pricedb.DB_FILE)) as conn, conn:
            conn.execute("DELETE FROM meta WHERE key='revision'")
    backup.back_up(library, disk)
    assert not (library / "cards.db").exists() and not list(library.glob("*.csv"))
    assert pricedb.all_lines(target) == pricedb.all_lines(library)
    sets.add_set(library, "1975", "Topps Mini", ["Another #3|4"])
    backup.back_up(library, disk)
    assert pricedb.all_lines(target) == pricedb.all_lines(library)
    sets.add_set(other, "1971", "Topps", ["Different #2|1"])
    with pytest.raises(backup.BackupError, match="reference"):
        backup.back_up(other, disk)
    assert pricedb.all_lines(target) == pricedb.all_lines(library)
    sets.add_set(target, "1981", "Fleer", ["Changed #57|5"])
    changed = pricedb.all_lines(target)
    with pytest.raises(backup.BackupError, match="reference"):
        backup.back_up(library, disk)
    assert pricedb.all_lines(target) == changed

    # Once the restored library gets its first card it can start its own chain of backups.
    another = tmp_path / "another"
    another.mkdir()
    capture.write_catalogue(target / "cards.csv", ["card_id"], [{"card_id": "first"}])
    backup.back_up(target, another)
    backup.back_up(target, another)
    saved = another / target.name
    assert pricedb.all_lines(saved) == changed

    # The cards still identify the library if the destination's prices have diverged.
    sets.add_set(target, "1981", "Fleer", ["Source #57|7"])
    backup.back_up(target, another)
    assert pricedb.all_lines(saved) == pricedb.all_lines(target)
    sets.add_set(saved, "1981", "Fleer", ["Destination #57|8"])
    edited = pricedb.all_lines(saved)
    with pytest.raises(backup.BackupError, match="reference"):
        backup.back_up(target, another)
    assert pricedb.all_lines(saved) == edited


def test_backup_copies_sqlite_db_cleanly_without_wal_files(tmp_path):
    library = make_library(tmp_path, [
        {"card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1981", "brand": "FLEER",
         "card_number": "650", "player": "REGGIE JACKSON", "card_code": "1981-FLEER-650-JACKSON"},
    ])
    scp_csv = tmp_path / "scp.csv"
    scp_csv.write_text("console-name,product-name,loose-price,new-price\n"
                       "Baseball Cards 1981 Fleer,Reggie Jackson #650,$2.00,$10.00\n")
    pricedb.import_pricecharting_csv(library, scp_csv)
    destination = tmp_path / "backup_disk"
    destination.mkdir()

    copied, total = backup.back_up(library, destination)
    assert copied == 2 and total == 2   # cards.csv + prices.db (no -wal/-shm)
    backed_db = destination / "library" / pricedb.DB_FILE
    assert backed_db.is_file()
    assert not list((destination / "library").glob("*.db-*"))
    conn = sqlite3.connect(str(backed_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM guide").fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.parametrize("blank", [False, True])
def test_app_endpoints_for_price_csv_import_and_api(tmp_path, monkeypatch, serve_library, blank):
    scans = tmp_path / "scans"
    scans.mkdir()
    if blank:
        # Keep the same calibrated Mini size in both cases. This control
        # isolates missing print detail from a declared-size contradiction.
        Image.new("RGB", (675, 937), (245, 245, 238)).save(scans / "card1.jpg", dpi=(300, 300))
    else:
        # A priced printing needs a usable capture before the app can show a grading scenario.
        for name, ink, spacing in [("card1", (170, 60, 70), 19), ("card1_b", (40, 80, 90), 14)]:
            card = Image.new("RGB", (675, 937), (245, 245, 238))
            card.paste(ink, (38, 41, 637, 896))
            for y in range(45, 867, spacing):
                card.paste((232, 196, 77), (55, y, 620, y + 8))
            card = scanner_surround(card, 14, name)
            card.save(scans / f"{name}.jpg", dpi=(300, 300), quality=98, subsampling=0)
    library = tmp_path / "library"
    capture.import_folder(scans, library, "box01", single_sided=blank)
    columns, rows = app.read_catalogue(library)
    rows[0].update(year="1975", brand="TOPPS MINI", card_number="228", player="GEORGE BRETT",
                   card_code="1975-TOPPSMINI-228-BRETT", card_size="mini")
    app.write_catalogue(library, columns, rows)

    def call(path, body=None):
        req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as err:
            return err.code, json.load(err)

    def wait_job():
        for _ in range(200):
            job = call("/api/job")[1]
            if job["state"] != "running":
                return job
            threading.Event().wait(0.05)
        raise AssertionError("job did not finish")

    with serve_library(library) as (_, base):
        if not blank:
            status, measured = call("/api/card/box01-0001/measure", {})
            assert status == 200 and not measured["grade_review"]["ai_paused"]
        scp_csv = tmp_path / "scp.csv"
        scp_csv.write_text("console-name,product-name,loose-price,new-price,graded-price\n"
                           "Baseball Cards 1975 Topps Mini,George Brett #228 [RC],$70.00,$1100.00,$2800.00\n")
        assert call("/api/prices/import", {})[0] == 400
        assert call("/api/prices/import", {"source": str(scp_csv)})[0] == 200
        job = wait_job()
        assert job["state"] == "done" and "1 with PSA 8" in job["message"]

        state = call("/api/state")[1]
        assert state["price_db"]["guide_rows"] == 1 and state["price_db"]["psa8_rows"] == 1
        assert state["cards"][0]["price_psa8"] == "1100.00"
        if blank:
            assert not state["cards"][0]["judged_grade"]
            assert "Soft detail" in state["cards"][0]["grade_review"]["advice"]
        else:
            card = state["cards"][0]
            assert not card["judged_grade"] and not card["submission_eligible"] and not card["grading_gain"]
            status, chosen = call("/api/card/box01-0001", {"own_grade": "8", "_version": card["edit_version"]})
            assert status == 200 and chosen["own_grade"] == "8"
            state = call("/api/state")[1]
            assert state["cards"][0]["judged_grade"] == "8"
            assert state["cards"][0]["judged_price"] == "1100.00" and state["cards"][0]["submission_eligible"]

        # PriceCharting API endpoint (mocked fetch)
        monkeypatch.setattr(pricedb, "SECONDS_BETWEEN_CALLS", 0)
        monkeypatch.setattr(pricedb, "fetch_product", lambda q, t: {
            "status": "success", "console-name": "Baseball Cards 1975 Topps Mini",
            "product-name": "George Brett #228 [RC]", "new-price": 125000,
        })
        assert call("/api/prices/api", {"token": "tok", "only_missing": False})[0] == 200
        job = wait_job()
        assert job["state"] == "done" and "matched 1 of 1" in job["message"]
        assert call("/api/state")[1]["cards"][0]["price_psa8"] == "1250.00"


@pytest.mark.usefixtures("csv_mirror")
def test_editing_price_guide_csv_preserves_sportscardspro_rows_for_same_set(tmp_path):
    scp = tmp_path / "scp.csv"
    scp.write_text(
        "console-name,product-name,loose-price,new-price,graded-price\n"
        "Baseball Cards 1971 Topps,Thurman Munson #5,$30.00,$450.00,$1200.00\n"
    )
    pricedb.import_pricecharting_csv(tmp_path, str(scp))

    # Editing price_guide.csv for 1971 Topps must NOT wipe the imported SportsCardsPro PSA 8 row for Munson #5
    (tmp_path / pricedb.GUIDE_FILE).write_text(
        ",".join(pricedb.GUIDE_COLUMNS) + "\n"
        "1971,TOPPS,1,WORLD CHAMPIONS,5,,,,40,200,manual,2026-11-19\n"
    )
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert guide.cards.get(("1971", "topps", "1"))
        munson = guide.cards.get(("1971", "topps", "5"))
        assert munson and munson[0]["price_psa8"] == "450.00"

    row = {"year": "1971", "brand": "TOPPS", "card_number": "5", "player": "THURMAN MUNSON",
           "card_code": "1971-TOPPS-5-MUNSON"}
    assert prices.price_row(row, tmp_path) is True
    assert row["price_psa8"] == "450.00"


def write_lists(library, *lines):
    """price_guide.csv and checklist.csv of 1971 Topps; a line is (number, player, ungraded, PSA 8, as_of)."""
    (library / pricedb.GUIDE_FILE).write_text(",".join(pricedb.GUIDE_COLUMNS) + "\n" + "".join(
        f"1971,TOPPS,{number},{player},{ungraded},,,{psa8},,,list,{as_of}\n"
        for number, player, ungraded, psa8, as_of in lines))
    (library / pricedb.CHECKLIST_FILE).write_text(",".join(pricedb.CHECKLIST_COLUMNS) + "\n" + "".join(
        f"1971,TOPPS,{number},{player},list,{as_of}\n" for number, player, _, _, as_of in lines))


@pytest.mark.usefixtures("csv_mirror")
def test_a_number_has_the_lines_of_the_newer_list_only(tmp_path):
    def munson():
        with pricedb.SqliteGuide(tmp_path) as guide:
            lines = guide.cards[("1971", "topps", "5")]
        row = {"year": "1971", "brand": "TOPPS", "card_number": "5", "player": "THURMAN MUNSON", "card_code": "x"}
        prices.price_row(row, tmp_path)
        return [line["price_ungraded"] for line in lines], row["price_psa8"], row["price_note"]

    write_lists(tmp_path, (1, "CHAMPIONS", 5, 40, "2026-01-10"), (5, "THURMAN MUNSON", 10, 150, "2026-01-10"))
    assert munson() == (["10"], "150.00", "")
    fresh = tmp_path / "scp.csv"
    fresh.write_text("console-name,product-name,loose-price,new-price\n"
                     "Baseball Cards 1971 Topps,Thurman Munson #5,$30.00,$450.00\n")
    pricedb.import_pricecharting_csv(tmp_path, fresh, as_of="2026-06-01")

    # another card's line is edited: the file's old line of #5 comes back with it, and must not count again
    write_lists(tmp_path, (1, "CHAMPIONS", 6, 40, "2026-01-10"), (5, "THURMAN MUNSON", 10, 150, "2026-01-10"))
    assert munson() == (["30.00"], "450.00", "")
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert [line["price_ungraded"] for line in guide.cards[("1971", "topps", "1")]] == ["6"]
    # ... and a line of the file that is as new as the import replaces it
    write_lists(tmp_path, (1, "CHAMPIONS", 6, 40, "2026-01-10"), (5, "THURMAN MUNSON", 35, 500, "2026-06-01"))
    assert munson() == (["35"], "500.00", "")
    # two printings that one list has under a number both stay
    write_lists(tmp_path, (5, "THURMAN MUNSON", 35, 500, "2026-06-01"),
                (5, "THURMAN MUNSON (ERROR)", 80, "", "2026-06-01"))
    assert munson()[0] == ["35", "80"]


def import_1971(library, as_of, *cards):
    """An export of the price service; a card is (title, ungraded, PSA 7, PSA 8)."""
    export = library / "scp.csv"
    export.write_text("console-name,product-name,loose-price,cib-price,new-price\n" + "".join(
        "Baseball Cards 1971 Topps," + ",".join(map(str, card)) + "\n" for card in cards))
    pricedb.import_pricecharting_csv(library, export, source_label=f"export of {as_of}", as_of=as_of)


def lines_of(library, number="5"):
    """The lines that count for a card number, as (player, ungraded, PSA 7, PSA 8)."""
    def told(lines):
        return [(line["player"], *(float(line[f"price_{of}"] or 0) for of in ("ungraded", "psa7", "psa8")))
                for line in lines if line["card_number"] == number]

    with pricedb.SqliteGuide(library) as guide:
        found = told(guide.cards.get(("1971", "topps", number), []))
    assert told(pricedb.all_lines(library)[1]) == found   # the lists of the phone
    return found


@pytest.mark.usefixtures("csv_mirror")
def test_a_newer_list_neither_loses_an_import_nor_its_lower_grades(tmp_path):
    import_1971(tmp_path, "2026-06-01", ("Thurman Munson #5 [RC]", 30, 150, 450))
    write_lists(tmp_path, (1, "CHAMPIONS", 5, "", "2026-06-01"), (5, "THURMAN MUNSON", 31, "", "2026-06-01"))
    assert lines_of(tmp_path) == [("THURMAN MUNSON", 31, 150, 450)]
    row = {"year": "1971", "brand": "TOPPS", "card_number": "5", "player": "THURMAN MUNSON", "card_code": "x"}
    prices.price_row(row, tmp_path)
    assert (row["price_psa8"], row["price_note"]) == ("450.00", "")
    assert "(list; PSA 8/7: export of 2026-06-01, 2026-06-01)" in row["price_product"]
    # taken out of the file again, the import counts
    write_lists(tmp_path, (1, "CHAMPIONS", 5, "", "2026-06-01"))
    assert lines_of(tmp_path) == [("THURMAN MUNSON (ROOKIE CARD)", 30, 150, 450)]


@pytest.mark.usefixtures("csv_mirror")
def test_a_newer_list_does_not_hide_another_printing_or_player(tmp_path):
    import_1971(tmp_path, "2026-06-01", ("Graig Nettles #87", 0.5, "", 8),
                ("Graig Nettles [Craig on Back] #87", 10, "", 90))
    write_lists(tmp_path, (87, "GRAIG NETTLES (CRAIG ON BACK)", 11.42, "", "2026-07-01"))
    row = {"year": "1971", "brand": "TOPPS", "card_number": "87", "player": "GRAIG NETTLES", "card_code": "x"}
    prices.price_row(row, tmp_path)
    assert (row["price_ungraded"], row["price_psa8"], row["price_dearest"]) == ("0.50", "8.00", "11.42")
    assert row["price_note"].startswith("2 variations")
    import_1971(tmp_path, "2026-06-01", ("Graig Nettles #87", 0.5, "", 8))
    write_lists(tmp_path, (87, "REGGIE JACKSON", 20, 90, "2026-07-01"))   # a number that was typed wrong
    prices.price_row(row, tmp_path)
    assert (row["price_ungraded"], row["price_note"]) == ("0.50", "")


def test_an_older_line_goes_to_its_own_printing_of_the_newer_list(tmp_path):
    nettles = (87, "GRAIG NETTLES (CRAIG ON BACK)", 11, 95, "2026-01-10")
    write_lists(tmp_path, (1, "CHAMPIONS", 5, 40, "2026-01-10"), nettles)
    import_1971(tmp_path, "2026-06-01", ("Graig Nettles #87", 0.5, "", ""),
                ("Graig Nettles [Craig on Back] #87", 10, "", ""))
    printings = [("GRAIG NETTLES", 0.5, 0, 0), ("GRAIG NETTLES (CRAIG ON BACK)", 10, 0, 95)]
    assert lines_of(tmp_path, "87") == printings
    write_lists(tmp_path, (1, "CHAMPIONS", 6, 40, "2026-01-10"), nettles)   # the older line comes back
    assert lines_of(tmp_path, "87") == printings


@pytest.mark.usefixtures("csv_mirror")
def test_a_card_that_two_lists_name_differently_is_one_card(tmp_path):
    library = make_library(tmp_path, [{"card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1971",
                                       "brand": "TOPPS", "card_number": "201", "player": "1963 MVP'S",
                                       "card_code": "1971-TOPPS-201-MVP'S"}])
    mvps = (201, "1963 MVP'S (E. HOWARD S. KOUFAX)", 2, 45, "2026-01-10")
    write_lists(library, (1, "CHAMPIONS", 5, 40, "2026-01-10"), mvps)
    import_1971(library, "2026-06-01", ("1963 MVP's #201", 4, "", ""))
    assert lines_of(library, "201") == [("1963 MVP'S", 4, 0, 45)]
    # another line of the file is corrected: this one comes back with it
    write_lists(library, (1, "CHAMPIONS", 6, 40, "2026-01-10"), mvps)
    assert lines_of(library, "201") == [("1963 MVP'S", 4, 0, 45)]
    summary, = pricedb.set_breakdown(library)
    assert [(told["guide_rows"], told["psa8_rows"]) for told in (summary, pricedb.stats(library))] == [(2, 2)] * 2

    product = {"status": "success", "console-name": "Baseball Cards 1971 Topps", "product-name": "1963 MVP's #201",
               "loose-price": 1234}
    pricedb.sync_from_api(library, token="t", redo=True, fetch=lambda *_: product, pause=0)
    prices.price_library(library)
    row, = catalogue(library)
    assert (row["price_ungraded"], row["price_psa8"], row["price_note"]) == ("12.34", "45.00", "")


@pytest.mark.parametrize("old, new", [("2025-07-05", "2026-06-01"), ("7/5/2025", "6/1/2026"), ("7/5/25", "6/2/26"),
                                      ("25.7.2025", "13.6.2026"), ("", "2026/6/1"), ("summer", "06/01/2026")])
@pytest.mark.usefixtures("csv_mirror")
def test_the_dates_of_a_spreadsheet_are_understood(tmp_path, old, new):
    import_1971(tmp_path, "2026-06-01", ("Thurman Munson #5", 30, "", 450))
    write_lists(tmp_path, (5, "THURMAN MUNSON", 10, 150, old))
    assert lines_of(tmp_path) == [("THURMAN MUNSON", 30, 0, 450)]
    write_lists(tmp_path, (5, "THURMAN MUNSON", 35, 500, new))
    assert lines_of(tmp_path) == [("THURMAN MUNSON", 35, 0, 500)]


def test_an_import_takes_lower_grades_from_the_newer_list_and_the_same_printing(tmp_path):
    import_1971(tmp_path, "2026-06-01", ("Thurman Munson #5", 30, 150, 450))
    write_lists(tmp_path, (5, "THURMAN MUNSON", 10, 90, "2026-01-10"))
    import_1971(tmp_path, "2026-07-01", ("Thurman Munson #5", 33, "", ""), ("Thurman Munson [Error] #5", 80, "", ""))
    assert lines_of(tmp_path) == [("THURMAN MUNSON", 33, 150, 450), ("THURMAN MUNSON (ERROR)", 80, 0, 0)]
    # where a carried price is from is said once, however many exports without one follow
    import_1971(tmp_path, "2026-08-01", ("Thurman Munson #5", 34, "", ""))
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert guide.cards[("1971", "topps", "5")][0]["source"] == "export of 2026-08-01; PSA 8/7: export of 2026-06-01"
    # of the two printings of an earlier export, the later one names one
    import_1971(tmp_path, "2026-09-01", ("Thurman Munson #5", 34, "", ""), ("Thurman Munson [Error] #5", 80, "", ""))
    import_1971(tmp_path, "2026-10-01", ("Thurman Munson [Error] #5", 81, "", ""))
    assert lines_of(tmp_path) == [("THURMAN MUNSON (ERROR)", 81, 0, 0)]


def test_what_is_usual_for_a_grade_9_is_of_the_newer_list_only(tmp_path):
    (tmp_path / "scp.csv").write_text("console-name,product-name,loose-price,graded-price\n" + "".join(
        f"Baseball Cards 1971 Topps,Some Player #{n},1,10\n" for n in range(1, 41)))
    pricedb.import_pricecharting_csv(tmp_path, tmp_path / "scp.csv", as_of="2026-06-01")
    (tmp_path / pricedb.GUIDE_FILE).write_text(",".join(pricedb.GUIDE_COLUMNS) + "\n" + "".join(
        f"1971,TOPPS,{n},SOME PLAYER,1,,,,300,,list,2026-01-10\n" for n in range(1, 41)))
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert guide.grade9_multiple(("1971", "topps")) == 10


@pytest.mark.usefixtures("csv_mirror")
def test_a_fetched_price_counts_with_two_lists_and_beside_a_later_one(tmp_path):
    library = make_library(tmp_path, [{"card_id": "box01-0001", "batch": "box01", "position": "1", "year": "1971",
                                       "brand": "TOPPS", "card_number": "5", "player": "THURMAN MUNSON",
                                       "card_code": "1971-TOPPS-5-MUNSON"}])

    def fetch(*_):
        return {"status": "success", "console-name": "Baseball Cards 1971 Topps",
                "product-name": "Thurman Munson #5 [RC]", "loose-price": 4000}

    pricedb.sync_from_api(library, token="t", redo=True, fetch=fetch, pause=0)
    today = datetime.date.today()
    write_lists(library, (5, "THURMAN MUNSON", 10, 150, today - datetime.timedelta(9)))
    assert lines_of(library) == [("THURMAN MUNSON #5 [RC]", 40, 0, 150)]
    write_lists(library, (5, "THURMAN MUNSON", 11, 160, today + datetime.timedelta(9)))
    assert lines_of(library) == [("THURMAN MUNSON", 11, 0, 160)]
    # it takes the place of whichever counts, and keeps the lower grades of that one
    import_1971(library, "2026-06-01", ("Thurman Munson #5", 30, 150, 450))
    write_lists(library, (5, "THURMAN MUNSON", 10, 90, "2026-01-10"))
    pricedb.sync_from_api(library, token="t", redo=True, fetch=fetch, pause=0)
    assert lines_of(library) == [("THURMAN MUNSON", 40, 150, 450)]


def test_an_import_with_a_part_of_a_set_leaves_its_other_cards_alone(tmp_path):
    players = ["AARON", "BENCH", "CAREW", "DENT", "EVANS", "FISK", "GIBSON", "HUNTER"]
    library = make_library(tmp_path, [
        {"card_id": f"box01-{n:04}", "batch": "box01", "position": str(n), "year": "1971", "brand": "TOPPS",
         "card_number": str(n), "player": f"JIM {name}", "card_code": f"1971-TOPPS-{n}-{name}"}
        for n, name in enumerate(players, 1)])
    write_lists(library, *((n, f"JIM {name}", n, 100, "2026-01-10") for n, name in enumerate(players, 1)))
    cut_off = tmp_path / "scp.csv"
    cut_off.write_text("console-name,product-name,loose-price,new-price\n" + "".join(
        f"Baseball Cards 1971 Topps,Jim {name.title()} #{n},$9.00,$90.00\n" for n, name in enumerate(players[:3], 1)))
    pricedb.import_pricecharting_csv(library, cut_off)

    rows = catalogue(library)
    sets.check_rows(rows, sets.load_checklist(library))
    assert [row["card_code"] for row in rows] == [f"1971-TOPPS-{n}-{name}" for n, name in enumerate(players, 1)]
    assert prices.price_library(library) == (8, 8)
    assert [row["price_ungraded"] for row in catalogue(library)] == [
        "9.00", "9.00", "9.00", "4.00", "5.00", "6.00", "7.00", "8.00"]


def test_prices_of_the_api_pass_the_checks_of_the_guide(tmp_path):
    card = {"batch": "box01", "year": "1984", "brand": "TOPPS", "card_number": "8", "card_code": "x"}
    library = make_library(tmp_path, [
        card | {"card_id": "misread", "player": "JOE ORSULAK"}, card | {"card_id": "right", "player": "DON MATTINGLY"}])
    # a set where a 9 sells for 8 times what the card sells for ungraded
    (library / pricedb.GUIDE_FILE).write_text(",".join(pricedb.GUIDE_COLUMNS) + "\n" + "".join(
        f"1984,TOPPS,{n},PLAYER,1,,,,8,,list,2026-01-10\n" for n in range(100, 140)))

    def look_up(console, **amounts):
        product = {"status": "success", "console-name": console, "product-name": "Don Mattingly #8 [RC]", **amounts}
        result = pricedb.sync_from_api(library, token="t", redo=True, fetch=lambda *_: product, pause=0)
        return result, {row["card_id"]: row for row in catalogue(library)}

    # a parallel set shares the numbers and the players
    result, rows = look_up("Baseball Cards 1984 Topps Tiffany", **{"loose-price": 12500, "graded-price": 55000})
    assert result == (1, 0) and not rows["right"].get("price_ungraded")

    result, rows = look_up("Baseball Cards 1984 Topps", **{"loose-price": 1500, "graded-price": 6000})
    assert result == (1, 1)
    assert (rows["right"]["price_ungraded"], rows["right"]["price_psa9"]) == ("15.00", "60.00")
    assert not rows["misread"]["price_ungraded"] and not rows["misread"]["price_product"]

    # one freak sale of a 9 is no price of the set
    _, rows = look_up("Baseball Cards 1984 Topps", **{"loose-price": 100, "graded-price": 40000, "psa-10-price": 90000})
    assert rows["right"]["price_ungraded"] == "1.00"
    assert rows["right"]["price_psa9"] == rows["right"]["price_psa10"] == ""
    assert "$400.00 is left out" in rows["right"]["price_note"]


def test_a_download_that_breaks_off_is_said_in_a_sentence(tmp_path, monkeypatch):
    class Broken(io.BytesIO):
        def read(self, *_):
            raise http.client.IncompleteRead(b"console-name,product-na", 9000)

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: Broken())
    with pytest.raises(pricedb.PriceDbError, match="Could not download CSV .*IncompleteRead"):
        pricedb.import_pricecharting_csv(tmp_path, "https://example.org/prices.csv?t=secret")
    with pytest.raises(pricedb.PriceDbError, match="could not be reached .*IncompleteRead"):
        pricedb.fetch_product("1971 Topps 5", "secret")


def test_the_api_finds_a_traded_card_by_its_number():
    bonds = {"year": "1986", "brand": "TOPPS", "card_number": "11T", "player": "BARRY BONDS"}
    product = {"product-name": "Barry Bonds #11T"}
    assert pricedb.is_api_match(bonds, product | {"console-name": "Baseball Cards 1986 Topps Traded"})
    assert not pricedb.is_api_match(bonds, product | {"console-name": "Baseball Cards 1986 Topps Traded Tiffany"})
    assert not pricedb.is_api_match(bonds | {"card_number": "11"}, {
        "product-name": "Barry Bonds #11", "console-name": "Baseball Cards 1986 Topps Traded"})


def test_legacy_db_schema_migrates_idempotently_and_maps_mid_grades(tmp_path):
    # Create a legacy prices.db without price_psa6 / price_psa7 columns and seed existing data
    library = make_library(tmp_path, [
        {"card_id": "box02-0001", "batch": "box02", "position": "1", "year": "1975", "brand": "TOPPS MINI",
         "card_number": "660", "player": "HANK AARON", "card_code": "1975-TOPPSMINI-660-AARON", "card_size": "mini"},
        {"card_id": "box02-0002", "batch": "box02", "position": "2", "year": "1975", "brand": "TOPPS MINI",
         "card_number": "228", "player": "GEORGE BRETT", "card_code": "1975-TOPPSMINI-228-BRETT", "card_size": "mini"},
    ])
    db_path = library / pricedb.DB_FILE
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript("""
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE csv_sets (kind TEXT NOT NULL, year TEXT NOT NULL, brand_key TEXT NOT NULL,
                                   content_hash TEXT NOT NULL, PRIMARY KEY (kind, year, brand_key));
            CREATE TABLE checklist (year TEXT NOT NULL, brand_key TEXT NOT NULL, number_key TEXT NOT NULL,
                                    brand TEXT NOT NULL, card_number TEXT NOT NULL, player TEXT NOT NULL,
                                    source TEXT NOT NULL DEFAULT '', as_of TEXT NOT NULL DEFAULT '',
                                    origin TEXT NOT NULL DEFAULT 'csv',
                                    PRIMARY KEY (year, brand_key, number_key));
            CREATE TABLE guide (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year TEXT NOT NULL, brand_key TEXT NOT NULL, number_key TEXT NOT NULL,
                brand TEXT NOT NULL, card_number TEXT NOT NULL, player TEXT NOT NULL,
                price_ungraded TEXT NOT NULL DEFAULT '', price_psa8 TEXT NOT NULL DEFAULT '',
                price_psa9 TEXT NOT NULL DEFAULT '', price_psa10 TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '', as_of TEXT NOT NULL DEFAULT '',
                origin TEXT NOT NULL DEFAULT 'csv'
            );
            INSERT INTO guide (year, brand_key, number_key, brand, card_number, player,
                               price_ungraded, price_psa8, price_psa9, price_psa10, source, as_of, origin)
            VALUES ('1975', 'toppsmini', '660', 'TOPPS MINI', '660', 'HANK AARON',
                    '17.27', '', '3125.01', '3750.00', 'legacy', '2026-11-01', 'sportscardspro');
        """)
        conn.commit()
    finally:
        conn.close()

    # Running ensure_db twice must be idempotent and preserve existing rows cleanly
    pricedb.ensure_db(library)
    pricedb.ensure_db(library)
    conn = sqlite3.connect(str(db_path))
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(guide)")}
        assert set(pricedb.PRICE_FIELDS) <= cols
        preserved = conn.execute("SELECT player, price_psa9, price_psa6, price_psa7 FROM guide").fetchall()
        assert preserved == [("HANK AARON", "3125.01", "", "")]
    finally:
        conn.close()

    # Legacy price_guide.csv without price_psa6 / price_psa7 stays backward-compatible
    (library / pricedb.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa8,price_psa9,price_psa10,source,as_of\n"
        "1981,FLEER,650,REGGIE JACKSON,2.00,10.00,30.00,150.00,legacy,2026-11-01\n"
    )
    with pricedb.SqliteGuide(library) as guide:
        reggie = guide.cards.get(("1981", "fleer", "650"))
        assert reggie and reggie[0]["price_psa6"] == "" and reggie[0]["price_psa7"] == ""
        aaron = guide.cards.get(("1975", "toppsmini", "660"))
        assert aaron and aaron[0]["price_psa9"] == "3125.01"

    # CSV import maps cib-price -> price_psa7 and grade-6-price -> price_psa6
    mid_csv = tmp_path / "midgrade.csv"
    mid_csv.write_text(
        "console-name,product-name,loose-price,grade-6-price,cib-price,new-price,graded-price\n"
        "Baseball Cards 1975 Topps Mini,George Brett #228 [RC],$75.00,$140.00,$280.00,,$2900.00\n"
    )
    pricedb.import_pricecharting_csv(library, mid_csv)

    # API sync maps cib-price (cents) -> price_psa7 (dollars)
    def fake_fetch(query, token):
        if "Aaron" in query:
            return {
                "status": "success",
                "console-name": "Baseball Cards 1975 Topps Mini",
                "product-name": "Hank Aaron #660",
                "loose-price": 1727,
                "cib-price": 18500,
                "graded-price": 312501,
            }
        return None

    looked_up, found = pricedb.sync_from_api(library, token="tok", fetch=fake_fetch, pause=0)
    assert looked_up == 2 and found == 1
    assert prices.price_library(library) == (2, 2)
    aaron_row, brett_row = catalogue(library)
    assert aaron_row["price_psa7"] == "185.00"
    assert (brett_row["price_psa6"], brett_row["price_psa7"]) == ("140.00", "280.00")


def test_many_threads_can_look_cards_up_at_once(tmp_path):
    """The cards are read by several threads, and each holds what it reads against the checklist and the guide.

    Without a lock on the one connection that they share, a scan of 26 cards ended with
    "InterfaceError: bad parameter or other API misuse" after 86 cards.
    """
    library = make_library(tmp_path, [{"card_id": "box01-0001", "batch": "box01", "position": "1"}])
    # a card number is on the list of many sets: every look-up by number reads a few hundred rows
    for year in range(1960, 1990):
        sets.add_set(library, str(year), "Topps", [f"Player {year} {number} #{number}|1.00|20.00|100.00"
                                                    for number in range(1, 121)])
    checklist, guide = sets.load_checklist(library), pricedb.SqliteGuide(library)
    numbers = [str(number) for number in range(1, 121)]
    failures, start = [], threading.Barrier(16)

    def look_up(turn):
        try:
            start.wait(10)
            for number in numbers[turn:] + numbers[:turn]:
                listed = checklist.numbered.get(number)
                assert len(listed) == 30 and {entry["card_number"] for entry in listed} == {number}
                assert checklist.cards.get(("1975", "topps", number))["player"] == f"PLAYER 1975 {number}"
                (priced,) = guide.cards.get(("1981", "topps", number))
                assert priced["price_psa9"] == "20.00" and ("1981", "topps") in guide.sets
        except Exception as error:   # noqa: BLE001 - whatever a thread meets fails the test
            failures.append(repr(error))

    threads = [threading.Thread(target=look_up, args=(turn * 7,)) for turn in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    checklist.close()
    guide.close()
    assert not failures, failures[:3]


@pytest.mark.usefixtures("csv_mirror")
def test_csv_sync_preserves_variation_order_and_legacy_fields_across_interleaved_sets(tmp_path):
    guide = tmp_path / pricedb.GUIDE_FILE
    guide.write_text(
        "\ufeff player , brand , year , card_number , price_psa3 ,source\n"
        'FIRST PLAYER (RED),Topps,1971,5, 4.00 ,"Line one,\nline two"\n'
        "SECOND PLAYER,Fleer Update,1984,U15,1.00\n"
        "\n"
        "FIRST PLAYER (BLUE),TOPPS,1971,5,5.00,other,extra\n"
    )
    direct = prices.load_guide(tmp_path)
    assert direct[0]["source"] == "Line one,\nline two"
    assert direct[1]["source"] == "" and direct[0]["price_psa3"] == "4.00"
    with pricedb.SqliteGuide(tmp_path) as database:
        assert database.cards["1984", "fleerupdate", "u-15"][0] == direct[1] | {"brand": "FLEER UPDATE"}
        assert database.cards["1971", "topps", "5"] == [direct[0] | {"brand": "TOPPS"}, direct[2]]
    with contextlib.closing(sqlite3.connect(tmp_path / pricedb.DB_FILE)) as db:
        ordered = db.execute("SELECT player FROM guide ORDER BY id").fetchall()
    assert [name for name, in ordered] == [direct[i]["player"] for i in (0, 2, 1)]


@pytest.mark.parametrize("filename", [pricedb.CHECKLIST_FILE, pricedb.GUIDE_FILE])
@pytest.mark.usefixtures("csv_mirror")
def test_csv_copy_keeps_database_revision_but_real_edit_with_same_size_and_date_refreshes(tmp_path, filename):
    sets.add_set(tmp_path, "1971", "Topps", ["First Player #1|2"])
    original = pricedb.all_lines(tmp_path)
    revision = pricedb.revision(tmp_path)
    path = tmp_path / filename
    saved = path.read_bytes()
    assert b"FIRST" in saved.upper()
    stamp = path.stat()
    for changed in (False, True):
        copy = tmp_path / "other.csv"
        copy.write_bytes(saved.replace(b"FIRST", b"OTHER").replace(b"First", b"Other") if changed else saved)
        assert copy.stat().st_size == stamp.st_size
        os.utime(copy, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        copy.replace(path)
        assert (pricedb.all_lines(tmp_path) != original) is changed
        assert (pricedb.revision(tmp_path) != revision) is changed


@pytest.mark.usefixtures("csv_mirror")
def test_number_lookup_indexes_upgrade_in_place_and_keep_unknown_seasons(tmp_path):
    sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #250|10|||150"], "base")
    (tmp_path / pricedb.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n"
        "1996,Topps,250,ALEX SMITH,10,base,2026-10-01\n"
        "1996,Topps Chrome,250,ALEX SMITH,150,chrome,2026-10-01\n"
        "1997,Topps,250,SAM COOK,2,base,2026-10-01\n"
        "1997,Topps,251,ANOTHER NAME,3,base,2026-10-01\n")
    lines = pricedb.all_lines(tmp_path)
    version = pricedb.revision(tmp_path)
    path = tmp_path / pricedb.DB_FILE
    with contextlib.closing(sqlite3.connect(path)) as conn:
        # Reopen a populated database from before the year-specific indexes.
        conn.execute("DROP INDEX idx_checklist_year_number")
        conn.execute("DROP INDEX idx_guide_year_number")
    for _ in range(2):
        with pricedb.SqliteChecklist(tmp_path) as checklist:
            assert [e["player"] for e in checklist.numbered_in_year("1996", "250")] == ["ALEX SMITH"]
            assert not checklist.numbered_in_year("1997", "250")
            assert [e["brand"].upper() for e in checklist.price_only_products("1996", "250")] == ["TOPPS CHROME"]
            assert not checklist.price_only_products("1995", "250")
            assert {e["year"] for e in checklist.price_only_products(None, "250")} == {"1996", "1997"}
            assert [e["player"] for e in checklist.price_only_products("1997", "250")] == ["SAM COOK"]
        with contextlib.closing(sqlite3.connect(path)) as conn:
            for name in ("idx_guide_year_number", "idx_checklist_year_number"):
                assert [item[2] for item in conn.execute(f"PRAGMA index_info({name})")] == ["year", "number_key"]
        assert pricedb.revision(tmp_path) == version and pricedb.all_lines(tmp_path) == lines


@pytest.mark.usefixtures("csv_mirror")
def test_csv_changed_while_importing_rolls_back_both_tables(tmp_path, monkeypatch):
    sets.add_set(tmp_path, "1971", "Topps", ["First Player #1|2"])
    original = pricedb.all_lines(tmp_path)
    revision = pricedb.revision(tmp_path)
    sets.add_set(tmp_path, "1971", "Topps", ["Second Player #20|25", "Third Player #30|35"])
    reader = pricedb._csv_rows

    def editing(path, columns):
        yield from reader(path, columns)
        if path.name == pricedb.CHECKLIST_FILE:
            with path.open("a") as out:
                out.write("\n")

    with monkeypatch.context() as patch:
        patch.setattr(pricedb, "_csv_rows", editing)
        with pytest.raises(pricedb.PriceDbError, match="changed during import"):
            pricedb.ensure_synced(tmp_path)
        assert pricedb.revision(tmp_path) == revision
        patch.setattr(pricedb, "ensure_synced", lambda *args, **kw: True)
        assert pricedb.all_lines(tmp_path) == original
    check, lines = pricedb.all_lines(tmp_path)
    assert [row["card_number"] for row in check] == [row["card_number"] for row in lines] == ["20", "30"]


@pytest.mark.usefixtures("csv_mirror")
def test_database_counts_refresh_on_commits_and_do_not_cache_token_or_mutable_result(tmp_path, monkeypatch):
    cache = pricedb.StatsCache()
    count = pricedb._counts
    reads = []

    def counted(conn):
        reads.append(1)
        return count(conn)

    monkeypatch.setattr(pricedb, "_counts", counted)
    monkeypatch.delenv(pricedb.TOKEN_VARIABLE, raising=False)
    assert pricedb.stats(tmp_path, cache=cache)["sets"] == 0
    sets.add_set(tmp_path, "1971", "Topps", ["Player #1|2"])
    first = pricedb.stats(tmp_path, cache=cache)
    assert first["guide_rows"] == 1 and not first["has_token"]
    first["guide_rows"] = 999
    monkeypatch.setenv(pricedb.TOKEN_VARIABLE, "test")
    second = pricedb.stats(tmp_path, cache=cache)
    assert second["guide_rows"] == 1 and second["has_token"]
    assert len(reads) == 1

    imported = tmp_path / "import.csv"
    imported.write_text("product-name,loose-price,new-price\nNew Player #2,3,5\n")
    pricedb.import_pricecharting_csv(tmp_path, imported, year="1972", brand="Topps")
    updated = pricedb.stats(tmp_path, cache=cache)
    assert updated["sets"] == 2 and updated["psa8_rows"] == 1 and updated["last_import"]
    assert len(reads) == 2

    (tmp_path / pricedb.GUIDE_FILE).unlink()
    assert pricedb.stats(tmp_path, cache=cache)["guide_rows"] == 1
    assert len(reads) == 3
