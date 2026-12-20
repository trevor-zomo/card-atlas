import contextlib
import csv
import json
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, backup, capture, pricedb, prices, sets  # noqa: E402


def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    columns = list(dict.fromkeys(column for row in rows for column in row))
    capture.write_catalogue(library / "cards.csv", columns, rows)
    return library


def catalogue(library):
    with open(library / "cards.csv", newline="") as f:
        return list(csv.DictReader(f))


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
    assert prices.judged_grade(rows[0]) == (8, 1150.0)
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


def test_app_endpoints_for_price_csv_import_and_api(tmp_path, monkeypatch, serve_library):
    scans = tmp_path / "scans"
    scans.mkdir()
    Image.new("RGB", (750, 1050), (245, 245, 238)).save(scans / "card1.jpg", dpi=(300, 300))
    library = tmp_path / "library"
    capture.import_folder(scans, library, "box01", single_sided=True)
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
        assert state["cards"][0]["judged_grade"] == "8"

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
