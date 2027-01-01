import csv
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from card_grading import capture, identify, offline, pricedb, prices, sets  # noqa: E402

LIST = """Reggie Jackson #650|1.86|31.00|166.71
Graig Nettles [Craig on Back] #87|11.42|149.98|920.68
Graig Nettles [Graig on Back] #87|2.73|31.00|72.49
Fernando Valenzuela #140 [RC]|3.28|61.00|668.81
Tom Seaver #200|1.44|13.28|40.84
Vern Ruhle #53|1.03||19.26
Steve Stone #170|1.29|12.00|1226.00
Rickey Henderson #574|2.92|47.88|436.88
Dave Frost #275|0.99|7.46|42.11
Don Hood #547|1.06|20.39|64.99
Pete Vuckovich [Photo Don Hood] #547|1.66|31.00|71.00
Checklist 268-315 #647|||44.99
Checklist #404-449 #655|||
Complete Set #1-660|219.13||
Dodgers Future Stars: Jack Perconte / Mike Scioscia / Fernando Valenzuela #302 [RC]|9.00|40.00|
Complete Set|29.98||
RETAIL BOX #n/a|||""".splitlines()


def test_set_names_keep_league_initials_and_possessives():
    assert sets._brand_label("BOWMAN'S BEST FOOTBALL") == "Bowman's Best Football"
    assert sets._brand_label("TOPPS USFL FOOTBALL") == "Topps USFL Football"
    assert sets._brand_label("SPX (SPX1-SPX50) BASKETBALL") == "SPx (SPX1-SPX50) Basketball"
    assert sets._brand_label("BE A PLAYER HOCKEY") == "Be a Player Hockey"


def card(number, player, card_id="box01-0001", **more):
    code = identify.card_code("1981", "FLEER", number, player)
    return {"card_id": card_id, "batch": "box01", "position": card_id[-1], "year": "1981", "brand": "FLEER",
            "card_number": number, "player": player, "card_code": code, "identify_note": ""} | more


def make_library(tmp_path, rows):
    library = tmp_path / "library"
    library.mkdir()
    capture.write_catalogue(library / "cards.csv", list(dict.fromkeys(column for row in rows for column in row)), rows)
    return library


def read(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_football_lists_and_lower_grades_stay_with_their_set_and_player(tmp_path):
    library = make_library(tmp_path, [card("1", "TEST PLAYER", year="1976", brand="TOPPS FOOTBALL")])
    sets.add_set(library, "1976", "Topps", ["Baseball Player #1|4.50||"], "baseball")
    listing = tmp_path / "football.txt"
    listing.write_text("Test Player #1|2|40|80|15|10|6|Raw and graded guides\n"
                       "Second Player #2||||7|||Grade 8 guide\n")
    args = ["--library", str(library), "--sport", "football"]
    sets.main([*args, "--add", "1976", "Topps", "--list", str(listing), "--source", "football"])
    guide = prices.load_guide(library)
    assert len(guide) == 3
    baseball, first, second = guide
    assert baseball["brand"] == "TOPPS" and baseball["price_ungraded"] == "4.50"
    assert first["brand"] == second["brand"] == "TOPPS FOOTBALL"
    assert [first[k] for k in prices.PRICE_FIELDS] == ["2.00", *([""] * 5), "6.00", "10.00", "15.00", "40.00", "80.00"]
    assert first["source"] == "Raw and graded guides"
    assert second["price_psa8"] == "7.00" and not second["price_ungraded"]
    assert sets.load_checklist(library).cards[("1976", "toppsfootball", "1")]["source"] == "football"
    sets.main([*args, "--missing", "1976", "Topps Football", "--output", str(tmp_path / "missing.csv")])
    assert [entry["card_number"] for entry in read(tmp_path / "missing.csv")] == ["2"]
    listing.write_text("Test Player #1|3|44|88\nOther Player #2|2||\n")
    sets.main([*args, "--add", "1976", "Topps Football", "--list", str(listing), "--source", "new"])
    _, first, second = prices.load_guide(library)
    assert first["price_psa6"] == "6.00" and first["price_psa8"] == "15.00" and "graded guides" in first["source"]
    assert not second["price_psa8"] and second["source"] == "new"


def test_vintage_prices_round_trip_through_free_lists_sqlite_catalogue_and_offline_guide(tmp_path):
    from card_grading import grader, scan_backing

    measured = card("1", "TEST PLAYER", front_file="a.jpg", back_file="b.jpg", dpi="600",
                    corners_seen="4", back_corners_seen="4", condition_grade="7", centering_worst="54",
                    feed_edge_ceilings="[]", measured_sites="|".join(s + " corner" for s in sorted(scan_backing.SITES)),
                    ai_grade="3", ai_probs=grader.format_probs({3: 1.0}))
    measured[grader.AI_EVIDENCE] = grader._evidence(measured, result=True)
    library = make_library(tmp_path, [measured])
    sets.add_set(library, "1981", "Fleer", ["Test Player #1|2|90|100|80|70|60|Sales|50|40|30|20|10"])
    assert prices.price_library(library) == (1, 1)
    row, = capture.read_catalogue(library / "cards.csv")[1]
    assert prices.judged_grade(row) == (3, 30)
    assert prices.judged_grade(row | dict(front_file="", back_file="")) is None
    assert [row[f"price_psa{n}"] for n in range(1, 11)] == [f"{n}0.00" for n in range(1, 11)]
    exported = offline.guide_export(library)["sets"][0]["cards"][0]
    assert exported["psa1"] == "10.00" and exported["psa5"] == "50.00"
    sets.add_set(library, "1981", "Fleer", ["Test Player #1|3|99|111"], source="Refresh")
    kept, = prices.load_guide(library)
    assert kept["price_psa3"] == "30.00" and "Sales" in kept["source"]
    sets.add_set(library, "1981", "Fleer", ["Other Player #1|4"])
    assert not prices.load_guide(library)[0]["price_psa3"]


@pytest.mark.usefixtures("csv_mirror")
def test_partial_list_only_fills_missing_prices_and_rejects_changed_printings_atomically(tmp_path):
    library = tmp_path / "library"
    sets.add_set(library, "1971", "Topps", ["Test Player #1|4|30|95", "Different Player #2|10"], "Original")
    checklist = (library / sets.CHECKLIST_FILE).read_bytes()
    listing = tmp_path / "prices.txt"
    args = ["--library", str(library), "--add", "1971", "Topps", "--list", str(listing), "--source", "New",
            "--fill-prices"]
    listing.write_text("Test Player #1|5|200||||9||7|6|5")
    sets.main(args)
    guide = library / prices.GUIDE_FILE
    kept, other = read(guide)
    assert (kept["price_ungraded"], kept["price_psa9"], kept["price_psa10"]) == ("4.00", "30.00", "95.00")
    assert (kept["price_psa3"], kept["price_psa4"], kept["price_psa6"]) == ("5.00", "6.00", "9.00")
    assert "New" in kept["source"] and "Original" in kept["source"]
    assert other["price_ungraded"] == "10.00" and not other["price_psa3"]
    first = guide.read_bytes()
    sets.main(args)
    assert guide.read_bytes() == first
    listing.write_text("Test Player #1||||25\nDifferent Player [Blue] #2||||50")
    with pytest.raises(SystemExit, match="No exact guide entry"):
        sets.main(args)
    assert guide.read_bytes() == first and (library / sets.CHECKLIST_FILE).read_bytes() == checklist


@pytest.mark.usefixtures("csv_mirror")
def test_several_lists_are_merged_once_with_separate_prices_and_sources(tmp_path, monkeypatch):
    library = tmp_path / "library"
    sets.add_set(library, "1990", "Upper Deck", ["Baseball Player #1|3"])
    sets.add_set(library, "1990", "Upper Deck Hockey", ["First Player #1|4|||12", "Removed Player #2|1"])
    files = [tmp_path / name for name in ("ud.txt", "pro.txt")]
    files[0].write_text("First Player #1|5\n")
    files[1].write_text("First Player #1|2\nSecond Player #2|1\n")
    args = ["--library", str(library), "--sport", "hockey", "--add", "1990-91", "Upper Deck", "--list",
            str(files[0]), "--add", "1990", "Pro Set", "--list", str(files[1])]
    checks = []
    monkeypatch.setattr(sets, "check_rows", lambda *a, **kw: checks.append(1) or 0)
    sets.main([*args, "--source", "ud", "--source", "pro"])
    assert checks == [1]
    guide = read(library / prices.GUIDE_FILE)
    assert [(r["brand"], r["source"], r["price_ungraded"], r["price_psa8"]) for r in guide] == [
        ("PRO SET HOCKEY", "pro", "2.00", ""), ("PRO SET HOCKEY", "pro", "1.00", ""),
        ("UPPER DECK", "", "3.00", ""), ("UPPER DECK HOCKEY", "ud", "5.00", "12.00")]
    sets.main([*args, "--source", "shared"])
    assert [r["source"] for r in read(library / sets.CHECKLIST_FILE)] == ["shared", "shared", "", "shared"]
    assert not (library / "cards.csv").exists()


@pytest.mark.usefixtures("csv_mirror")
def test_a_bad_batch_does_not_replace_any_existing_list(tmp_path):
    sets.add_set(tmp_path, "1991", "Upper Deck Basketball", ["Original Player #1|3"])
    before = {name: (tmp_path / name).read_bytes() for name in (sets.CHECKLIST_FILE, prices.GUIDE_FILE)}
    first = tmp_path / "ud.txt"
    first.write_text("New Player #1|2")
    args = ["--library", str(tmp_path), "--sport", "basketball", "--add", "1991-92", "Upper Deck",
            "--list", str(first)]
    other = tmp_path / "other.txt"
    for extra, message in [
        (["--add", "1992", "Topps"], "--list"),
        (["--add", "1992", "Topps", "--list", str(other)], "Cannot read"),
        (["--add", "1991", "Upper-Deck Basketball", "--list", str(first)], "More than one"),
        (["--source", "one", "--source", "two"], "--source"),
    ]:
        with pytest.raises(SystemExit, match=message):
            sets.main([*args, *extra])
    other.write_text("A box without a number")
    with pytest.raises(SystemExit, match="no line"):
        sets.main([*args, "--add", "1992", "Topps", "--list", str(other)])
    assert all((tmp_path / name).read_bytes() == data for name, data in before.items())


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("blocked", [sets.CHECKLIST_FILE, prices.GUIDE_FILE])
@pytest.mark.usefixtures("csv_mirror")
def test_batch_restores_both_files_if_replacement_fails(tmp_path, monkeypatch, existing, blocked):
    checklist = tmp_path / sets.CHECKLIST_FILE
    guide = tmp_path / prices.GUIDE_FILE
    if existing:
        sets.add_set(tmp_path, "1991", "Upper Deck Basketball", ["Original Player #1|3"])
    original = {p: p.read_bytes() for p in (checklist, guide) if p.exists()}
    replace = Path.replace

    def reject_file(path, target):
        if target == tmp_path / blocked:
            if target == guide:
                assert "NEW PLAYER" in checklist.read_text()
            raise PermissionError("file is busy")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", reject_file)
    with pytest.raises(PermissionError, match="file is busy"):
        sets.add_sets(tmp_path, [
            ("1991", "Upper Deck Basketball", ["New Player #1|2"], "one"),
            ("1992", "Topps Basketball", ["Another Player #1|4"], "two"),
        ])
    assert {p: p.read_bytes() for p in (checklist, guide) if p.exists()} == original
    assert not any(p.is_dir() for p in tmp_path.iterdir())


@pytest.mark.usefixtures("csv_mirror")
def test_updating_a_private_guide_keeps_it_private(tmp_path):
    sets.add_set(tmp_path, "1991", "Upper Deck", ["Original Player #1|3"])
    paths = [tmp_path / name for name in (sets.CHECKLIST_FILE, prices.GUIDE_FILE)]
    for path in paths:
        path.chmod(0o600)
    sets.add_set(tmp_path, "1991", "Upper Deck", ["New Player #1|2"])
    assert all(path.stat().st_mode & 0o077 == 0 for path in paths)


def test_regional_cards_and_intact_panels_can_be_listed_and_priced(tmp_path):
    listing = tmp_path / "guide.txt"
    missing = tmp_path / "missing.csv"
    args = ["--library", str(tmp_path), "--sport", "basketball"]
    listing.write_text("East Player #67E|1\nWest Player #67 [West]|2\nMidwest Player #MW67|3\n")
    sets.main([*args, "--add", "1981-82", "Topps Basketball", "--list", str(listing)])
    sets.main([*args, "--missing", "1981", "Topps", "--output", str(missing)])
    assert [r["card_number"] for r in read(missing)] == ["E67", "M67", "W67"]
    with pytest.raises(sets.SetError, match="region"):
        sets.add_set(tmp_path, "1981", "Topps Basketball", ["East Player #67|4", "West Player #67|5"])
    listing.write_text("One Player / Two Player / Three Player #34-174-139|25\n")
    sets.main([*args, "--add", "1980", "Topps", "--list", str(listing)])
    guide = prices.load_guide(tmp_path)
    for year, number, expected in [("1981", "E67", "1.00"), ("1981", "67W", "2.00"), ("1981", "67", ""),
                                   ("1980", "34-174-139", "25.00"), ("1980", "34", ""), ("1980", "139-174-34", "")]:
        card = {"year": year, "brand": "TOPPS BASKETBALL", "card_number": number}
        assert prices.guide_prices(card, guide)["price_ungraded"] == expected
    with pytest.raises(SystemExit, match="year"):
        sets.main([*args, "--add", "1981-85", "Topps", "--list", str(listing)])
    with pytest.raises(SystemExit, match="maker"):
        sets.main([*args, "--add", "1981", "Topps Hockey", "--list", str(listing)])


def test_decimal_subset_numbers_keep_separate_prices(tmp_path):
    sets.add_set(tmp_path, "1996", "Pinnacle", ["Paul Molitor #305.3|1", "Jeff Bagwell #305.6|2"])
    guide = prices.load_guide(tmp_path)
    assert {r["card_number"] for r in pricedb.all_lines(tmp_path)[0]} == {"305.3", "305.6"}
    for number, expected in [("305.3", "1.00"), ("305.6", "2.00"), ("305", ""), ("3053", "")]:
        card = {"year": "1996", "brand": "Pinnacle", "card_number": number}
        assert prices.guide_prices(card, guide)["price_ungraded"] == expected
    assert not sets.parse_list(["Batting average #.305", "Unrelated value #305.34"])


def test_missing_football_can_be_exported_before_the_first_scan(tmp_path):
    sets.add_set(tmp_path, "1976", "Topps", ["Baseball Player #2|2||"])
    sets.add_set(tmp_path, "1976", "Topps Football", ["Football Player #10|3||", "Another Player #2|1||"])
    assert not (tmp_path / "cards.csv").exists()
    out = tmp_path / "want.csv"
    sets.main(["--library", str(tmp_path), "--sport", "football", "--missing", "1976", "Topps",
               "--output", str(out)])
    assert read(out) == [{"card_number": "2", "player": "ANOTHER PLAYER"},
                         {"card_number": "10", "player": "FOOTBALL PLAYER"}]
    assert not (tmp_path / "cards.csv").exists()


@pytest.mark.usefixtures("csv_mirror")
def test_a_list_of_a_set_fills_the_checklist_and_the_price_guide(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    (library / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa8,price_psa9,price_psa10,source,as_of\n"
        "1981,FLEER,1,PETE ROSE,,,,150,an older list,2026-11-12\n"
        "1981,FLEER,650,REGGIE JACKSON,,9.50,,147,an older list,2026-11-12\n"
        "1975,TOPPS,228,GEORGE BRETT,,1012.5,,,another set,2026-11-12\n")

    assert sets.add_set(library, "1981", "Fleer", LIST, "a price list", "2026-11-18") == (12, 12)

    checklist = {row["card_number"]: row["player"] for row in read(library / sets.CHECKLIST_FILE)}
    # one line per card number; a number that shows different players has them all
    assert checklist["87"] == "GRAIG NETTLES" and checklist["547"] == "DON HOOD | PETE VUCKOVICH"
    assert list(checklist) == ["53", "87", "140", "170", "200", "275", "302", "547", "574", "647", "650", "655"]
    # a title may hold a "#" of its own, and the names of several players
    assert checklist["655"] == "CHECKLIST #404-449"
    assert checklist["302"] == "DODGERS FUTURE STARS: JACK PERCONTE / MIKE SCIOSCIA / FERNANDO VALENZUELA"
    guide = read(library / prices.GUIDE_FILE)
    # the set's lines are replaced, those of other sets stay
    assert [row["player"] for row in guide if row["card_number"] in ("1", "228")] == ["GEORGE BRETT"]
    by_player = {row["player"]: row for row in guide}
    assert by_player["FERNANDO VALENZUELA (ROOKIE CARD)"]["price_psa9"] == "61.00"
    # the list has no PSA 8 prices: the one that the guide had for a card of the set is kept
    assert (by_player["REGGIE JACKSON"]["price_psa8"], by_player["REGGIE JACKSON"]["price_psa9"]) == ("9.50", "31.00")
    assert by_player["REGGIE JACKSON"]["source"] == "a price list; PSA 8: an older list"
    assert by_player["GRAIG NETTLES (CRAIG ON BACK)"]["price_ungraded"] == "11.42"
    # a PSA 10 price without a grade 9 price beside it, or far above it, is one sale: it is left out
    assert by_player["STEVE STONE"]["price_psa10"] == by_player["VERN RUHLE"]["price_psa10"] == ""
    assert "CHECKLIST 268-315" not in by_player   # no price that can be relied on

    assert sets.parse_list(["1978 Rookie Pitchers #703 /8 [RC]|3.58|61.05|355.15"])[0]["card_number"] == "703"
    assert sets.left_out(LIST) == ["Complete Set #1-660|219.13||", "Complete Set|29.98||", "RETAIL BOX #n/a|||"]

    with pytest.raises(sets.SetError, match="no line with a card number"):
        sets.add_set(library, "1982", "Fleer", ["Complete Set|29.98||"])


def test_what_was_read_is_held_against_the_list_of_its_set(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1981", "Fleer", LIST)
    checklist = sets.load_checklist(library)

    def checked(row):
        return row | sets.check_identity(row, checklist)

    # a name that was read a letter or two off is the set's name under that number
    assert checked(card("200", "TOM SEAVR"))["card_code"] == "1981-FLEER-200-SEAVER"
    assert checked(card("53", "VERN RUELLE"))["player"] == "VERN RUHLE"
    # the sides gave different names: the one that the set has under the number is the card
    two_names = card("650", "ART HOWE", card_code="", identify_note=(
        "the name differs between front (ART HOWE) and back (REGGIE JACKSON); no team could be read"))
    assert (checked(two_names)["card_code"], checked(two_names)["identify_note"]) == (
        "1981-FLEER-650-JACKSON", "no team could be read")
    # a card without a player of its own is named as the set names it
    checklist_card = card("647", "ROD CAREW", card_code="", identify_note=(
        "the name differs between front (ROD CAREW) and back (DAVE KINGMAN)"))
    assert (checked(checklist_card)["player"], checked(checklist_card)["card_code"]) == (
        "CHECKLIST 268-315", "1981-FLEER-647-CHECKLIST")
    # a card of several players is that card whichever of them was read, and has one code
    for name in ("FERNANDO VALENZUELA", "MIKE SCIOSCIA", "DODGERS FUTURE STARS"):
        assert checked(card("302", name))["card_code"] == "1981-FLEER-302-VALENZUELA"
    # a variation that shows another player
    assert checked(card("547", "PETE VUCKOVICH"))["player"] == "PETE VUCKOVICH"
    # the number belongs to another player, or to no card: it was misread, and the card gets no code
    wrong = checked(card("574", "DAVE FROST"))
    assert wrong["card_code"] == "" and "RICKEY HENDERSON as #574" in wrong["identify_note"]
    assert checked(wrong) == wrong                                              # the same the next time
    none = checked(card("999", "DAVE FROST"))
    assert none["card_code"] == "" and "no card #999" in none["identify_note"]
    # a set that the checklist does not hold, and a card without a number, are left alone
    assert sets.check_identity(card("650", "X") | {"year": "1975"}, checklist) == {}
    assert sets.check_identity(card("", "REGGIE JACKSON"), checklist) == {}

    # An older card prints no year and names its maker by its initials: it is of the one set that has
    # its player under its number
    sets.add_set(library, "1975", "Topps", ["George Brett #228 [RC]|67.76||", "Reggie Jackson #300|9.00||"])
    sets.add_set(library, "1976", "Topps", ["Reggie Jackson #500|9.00||", "Dave Frost #228|1.00||"])
    checklist = sets.load_checklist(library)
    brett = card("228", "GEORGE BRETT", card_code="", identify_note="no year could be read") | {
        "year": "", "brand": "TCG PRTD IN USA"}
    assert (checked(brett)["year"], checked(brett)["brand"], checked(brett)["card_code"], checked(brett)[
        "identify_note"]) == ("1975", "TOPPS", "1975-TOPPS-228-BRETT", "")
    # a year that was read wrongly, as a set that is not in the checklist
    assert checked(card("228", "GEORGE BRET") | {"year": "1987"})["card_code"] == "1975-TOPPS-228-BRETT"
    # another player under that number, or the player under it in two sets: nothing is made of it
    assert sets.check_identity(card("300", "GEORGE BRETT") | {"year": ""}, checklist) == {}
    sets.add_set(library, "1977", "Topps", ["Reggie Jackson #300|9.00||"])
    assert sets.check_identity(card("300", "REGGIE JACKSON") | {"year": ""}, sets.load_checklist(library)) == {}
    # ... unless the year was read, which leaves one of the two
    narrowed = checked(card("300", "REGGIE JACKSON") | {"year": "1975", "brand": ""})
    assert narrowed["card_code"] == "1975-TOPPS-300-JACKSON"

    # in a catalogue: what you put right yourself stays, and a card that is another card now loses its prices
    rows = [card("200", "TOM SEAVR", price_psa9="99.00", price_product="price guide: someone else"),
            card("574", "DAVE FROST", "box01-0002", read_by=identify.BY_HAND),
            card("650", "REGGIE JACKSON", "box01-0003")]
    rules = [{"year": "", "brand": "", "card_number": "", "player": "TOM SEAVER", "reason": "well known"}]
    assert sets.check_rows(rows, checklist, rules) == 1
    assert (rows[0]["player"], rows[0]["price_psa9"], rows[0]["alert"]) == ("TOM SEAVER", "", "well known")
    assert rows[1]["card_code"] == "1981-FLEER-574-FROST"


def test_a_checklist_correction_separates_the_measurements_of_mismatched_scans(tmp_path, monkeypatch):
    from card_grading import app

    original = card("200", "TOM SEAVR", read_by=identify.BY_HAND, front_file="a.jpg", corners_seen="4")
    rescan = card("200", "TOM SEAVR", "box01-0002", duplicate="rescan", same_as=original["card_id"],
                  front_file="b.jpg", corners_seen="4")
    library = make_library(tmp_path, [original, rescan])
    sets.add_set(library, "1981", "Fleer", LIST)
    monkeypatch.setattr(app, "measured_row", lambda lib, row: {"corners_seen": row["position"]})
    assert app.CardApp(library)._check_sets() == 1
    first, second = capture.read_catalogue(library / "cards.csv")[1]
    assert (first["player"], second["player"]) == ("TOM SEAVR", "TOM SEAVER")
    assert second["second_look"] == "review" and second["rescan_target"] == first["card_id"]
    assert (first["corners_seen"], second["corners_seen"]) == ("1", "2")


def test_the_inventory_says_what_is_there_and_what_is_missing(tmp_path, capsys):
    guide = "price guide: REGGIE JACKSON #650"
    rows = [card("650", "REGGIE JACKSON", "box01-0001", price_product=guide, price_ungraded="1.86"),
            card("650", "REGGIE JACKSON", "box01-0002", price_product=guide, price_ungraded="1.86"),
            card("650", "REGGIE JACKSON", "box01-0003", duplicate="rescan"),          # the same card once more
            card("200", "TOM SEAVER", "box01-0004", value="5.00", price_product=prices.BY_HAND, price_ungraded="1.44"),
            card("999", "NO SUCH CARD", "box01-0005"),
            card("228", "GEORGE BRETT", "box01-0006") | {"year": "1975", "brand": "TOPPS"}]
    library = make_library(tmp_path, rows)
    sets.add_set(library, "1981", "Fleer", LIST)

    topps, fleer = sets.inventory(rows, sets.load_checklist(library))

    assert (topps["cards"], topps["have"], topps["missing"]) == ("", 1, [])       # no list of that set
    assert (fleer["cards"], fleer["have"], fleer["copies"]) == (12, 2, 4)
    assert fleer["doubles"] == {"650": 2} and fleer["unknown"] == ["box01-0005"]
    assert fleer["value"] == pytest.approx(1.86 + 1.86 + 5.00)                     # your own value goes first
    assert [entry["card_number"] for entry in fleer["missing"]] == ["53", "87", "140", "170", "275", "302", "547",
                                                                    "574", "647", "655"]

    sets.main(["--library", str(library)])
    assert "1981 Fleer: 2 of 12 cards (10 missing), 1 more copies" in capsys.readouterr().out
    sets.main(["--library", str(library), "--missing", "1981", "fleer", "--output", str(tmp_path / "want.csv")])
    assert read(tmp_path / "want.csv")[0] == {"card_number": "53", "player": "VERN RUHLE"}
    with pytest.raises(SystemExit, match="no list of that set"):
        sets.main(["--library", str(library), "--missing", "1975", "Topps"])


def test_the_cards_to_set_aside(tmp_path):
    library = make_library(tmp_path, [card("87", "GRAIG NETTLES"), card("275", "DAVE FROST", "box01-0002")])
    sets.add_set(library, "1981", "Fleer", LIST)
    prices.price_library(library)
    nettles, frost = capture.read_catalogue(library / "cards.csv")[1]
    # a scan does not tell the variations apart: the card has the prices of the cheapest, and the dearest is named
    assert (nettles["price_ungraded"], nettles["price_dearest"]) == ("2.73", "11.42")
    assert "the dearest is GRAIG NETTLES (CRAIG ON BACK), $11.42 ungraded" in nettles["price_note"]
    assert prices.set_aside_reasons(nettles) == ["a variation of this card sells for $11: see which one it is"]
    assert prices.set_aside_reasons(frost) == []

    worth = {"price_ungraded": "40.00", "price_psa9": "400.00", "price_psa10": "5000.00", "condition_grade": "9",
             "centering_worst": "55"}
    assert prices.set_aside_reasons(worth) == ["sells for about $40 as it is",
                                               "worth grading: about $335 after the fee as a PSA 9"]
    # a card whose scan gave no estimate (the centring of its front was not measured) may be worth it: that is said
    assert prices.scan_grade(worth) == 9 and prices.scan_grade(worth | {"centering_worst": ""}) is None
    assert prices.set_aside_reasons(worth | {"centering_worst": ""})[1] == (
        "could be worth grading: about $335 after the fee as a PSA 9, but its scan says nothing of its condition")
    assert prices.set_aside_reasons({"price_psa10": "5000.00"}) == []              # a long shot is no reason
    assert prices.set_aside_reasons({"value": "12.00", "price_ungraded": "1.00"}, keep_value=10) == [
        "sells for about $12 as it is"]
    # a rule of the watchlist that names the card; a well-known player only while nothing is known of the price
    starter = identify.STARTER_REASON
    assert prices.set_aside_reasons({"alert": f"{starter}; the misprint is sought after"}) == [
        "on the watchlist: the misprint is sought after"]
    assert prices.set_aside_reasons({"alert": starter}) == [
        "a well-known player, and the price guide has no price for this card"]
    assert prices.set_aside_reasons({"alert": starter, "price_ungraded": "1.00", "price_product": "price guide"}) == []


def test_a_card_of_the_mini_size_is_of_the_mini_set(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1981", "Fleer", LIST)
    sets.add_set(library, "1981", "Fleer Mini", ["Reggie Jackson #650|4.00|60.00|", "Tom Seaver #200|3.00|30.00|"])
    checklist = sets.load_checklist(library)

    def checked(row):
        return row | sets.check_identity(row, checklist)

    # the two sets have the same cards: only the size of a card says which it is of
    small = checked(card("650", "REGGIE JACKSON", card_size="mini"))
    assert (small["brand"], small["card_code"]) == ("FLEER MINI", "1981-FLEERMINI-650-JACKSON")
    assert checked(card("650", "REGGIE JACKSON"))["card_code"] == "1981-FLEER-650-JACKSON"
    assert checked(small)["brand"] == "FLEER MINI"                                 # and stays that
    # ... also when neither the year nor the maker could be read
    unread = {"year": "", "brand": "", "card_code": "", "identify_note": "no year could be read"}
    assert checked(card("200", "TOM SEAVER") | unread | {"card_size": "mini"})["card_code"] == (
        "1981-FLEERMINI-200-SEAVER")
    assert checked(card("200", "TOM SEAVER") | unread)["card_code"] == "1981-FLEER-200-SEAVER"
    # a card of the mini size that no list of minis has is left as it was read
    assert checked(card("53", "VERN RUHLE", card_size="mini") | {"year": "1980"})["brand"] == "FLEER"
    # the price is that of the mini
    rows = [small | {"card_id": "box01-0001"}, card("650", "REGGIE JACKSON", card_id="box01-0002")]
    capture.write_catalogue(library / "cards.csv", list(dict.fromkeys(column for row in rows for column in row)), rows)
    prices.price_library(library)
    assert [row["price_ungraded"] for row in capture.read_catalogue(library / "cards.csv")[1]] == ["4.00", "1.86"]

    # ... and a mini whose year was misread is of the mini set that has its player under its number
    sets.add_set(library, "1982", "Fleer", ["Rod Carew #200|1.00|9.00|", "Texas Rangers Team #650|1.00|9.00|"])
    checklist = sets.load_checklist(library)
    misread = checked(card("200", "TOM SEAVER", card_size="mini") | {"year": "1982", "card_code": ""})
    assert (misread["year"], misread["card_code"]) == ("1981", "1981-FLEERMINI-200-SEAVER")
    misread = checked(card("650", "REGGIE JACKSON", card_size="mini") | {"year": "1982", "card_code": ""})
    assert (misread["year"], misread["player"]) == ("1981", "REGGIE JACKSON")       # not the team's card of 1982


def test_the_card_of_a_team_is_named_as_the_set_names_it(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1981", "Fleer", [*LIST, "Chicago Cubs #638|5.37|95.92|"])
    checklist = sets.load_checklist(library)
    team = card("638", "JIM MARSHALL, MGR.", card_code="", team="Chicago Cubs") | sets.check_identity(
        card("638", "JIM MARSHALL, MGR.", card_code="", team="Chicago Cubs"), checklist)
    assert (team["player"], team["card_code"]) == ("CHICAGO CUBS", "1981-FLEER-638-CUBS")
    # a player of that team whose number was misread is not the team's card
    player = card("638", "RICK MONDAY", card_code="", team="Cubs")
    assert "the number or the name was misread" in sets.check_identity(player, checklist)["identify_note"]


def test_a_card_that_names_no_one_player_is_of_the_set_of_its_stack(tmp_path):
    """Of 252 cards of 1971 Topps, 29 got no code: rookie stars, league leaders, team cards and a checklist.

    The set lists them under a title, the card names a player, the year is not printed, and the
    maker is named as T.C.G.: nothing said which set they were of.
    """
    library = make_library(tmp_path, [card("1", "A")])
    sets.add_set(library, "1971", "Topps", [
        *(f"Player {number} #{number}|1.00||" for number in range(1, 9)),
        "Cubs 1971 Rookie Stars #576|2.00||", "1970 National League Strikeout Leaders #72|5.00||",
        "Cleveland Indians #584|3.00||", "Checklist #619|4.00||", "Moe Drabowsky #685|1.00||"])
    sets.add_set(library, "1972", "Topps", ["Player 1 #1|1.00||", "Someone Else #576|1.00||"])
    checklist = sets.load_checklist(library)

    def of_1971(number, card_id, **more):
        return {"card_id": card_id, "batch": "box03", "scanned_at": "2026-11-20T21:20:05", "year": "1971",
                "brand": "TOPPS", "card_number": str(number), "player": f"PLAYER {number}",
                "card_code": identify.card_code("1971", "TOPPS", str(number), f"PLAYER {number}"),
                "identify_note": ""} | more

    unplaced = {"year": "", "brand": "TCG", "card_code": "", "identify_note": "no year could be read"}
    stack = [of_1971(number, f"box03-{number:04d}") for number in range(1, 7)]
    rows = stack + [
        of_1971(576, "box03-0013", player="ADRIAN GARRETT") | unplaced,                      # rookie stars
        of_1971(72, "box03-0016", player="TOM SEAVER") | unplaced | {                        # a year off the back, and
            "year": "1970", "card_code": "1970-TCG-72-SEAVER", "identify_note": "", "price_psa9": "9.00"},   # a code
        of_1971(584, "box03-0047", player="") | unplaced | {"year": "1968"},                 # a team's card
        of_1971(619, "box03-0020", player="") | unplaced,                                    # a checklist
        of_1971(685, "box03-0087", player="BILL BUTLER") | unplaced,                         # another player's number
        of_1971(576, "box03-0099", player="ADRIAN GARRETT") | unplaced | {"card_number": ""},   # no number read
        of_1971(576, "box09-0001", player="ADRIAN GARRETT") | unplaced | {"batch": "box09"},   # of no such stack
        of_1971(576, "box03-0100", player="ADRIAN GARRETT") | unplaced | {"read_by": identify.BY_HAND},
    ]
    assert sets.load_sets(rows, checklist) == {("box03", "2026-11-20T21:20:05"): ("1971", "TOPPS")}
    assert sets.check_rows(rows, checklist) == 4
    by_id = {row["card_id"]: row for row in rows}
    assert [(by_id[card_id]["year"], by_id[card_id]["brand"], by_id[card_id]["card_code"], by_id[card_id][
        "identify_note"]) for card_id in ("box03-0013", "box03-0016", "box03-0047", "box03-0020")] == [
        ("1971", "TOPPS", "1971-TOPPS-576-STARS", ""), ("1971", "TOPPS", "1971-TOPPS-72-LEADERS", ""),
        ("1971", "TOPPS", "1971-TOPPS-584-INDIANS", ""), ("1971", "TOPPS", "1971-TOPPS-619-CHECKLIST", "")]
    assert by_id["box03-0016"]["price_psa9"] == ""          # the prices were of the card that it was taken for
    # the set has another player under that number: the stack does not make the card that player's
    assert (by_id["box03-0087"]["card_code"], by_id["box03-0087"]["brand"]) == ("", "TCG")
    # no number, no stack that is of one set, or put right by hand: as they were
    for card_id in ("box03-0099", "box09-0001", "box03-0100"):
        assert (by_id[card_id]["card_code"], by_id[card_id]["year"], by_id[card_id]["brand"]) == ("", "", "TCG")
    assert sets.check_rows(rows, checklist) == 0            # and it stays so

    # a stack of two sets is of neither: three cards of 1972 among the six, and nothing is taken from the stack
    mixed = [dict(row) for row in stack] + [
        of_1971(1, f"box03-020{index}") | {"year": "1972", "card_code": identify.card_code("1972", "TOPPS", "1",
                                                                                         "PLAYER 1")}
        for index in range(3)] + [of_1971(576, "box03-0013", player="ADRIAN GARRETT") | unplaced]
    assert sets.load_sets(mixed, checklist) == {} and sets.check_rows(mixed, checklist) == 0
    assert (mixed[-1]["card_code"], mixed[-1]["brand"]) == ("", "TCG")


@pytest.mark.usefixtures("csv_mirror")
def test_the_lists_of_the_other_sets_stay_when_a_file_has_spaces_in_its_first_line(tmp_path):
    # typed by hand, or written by another tool: everything that reads these files takes "year, brand" as "year,brand"
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    checklist, guide = library / sets.CHECKLIST_FILE, library / prices.GUIDE_FILE
    checklist.write_text(", ".join(sets.CHECKLIST_COLUMNS) + "\n1982,FLEER,1,DUSTY BAKER,a list,2026-11-12\n")
    guide.write_text(", ".join(prices.GUIDE_COLUMNS) + "\n" + ",".join({
        "year": "1982", "brand": "FLEER", "card_number": "1", "player": "DUSTY BAKER", "price_psa9": "9.00"}.get(
        column, "") for column in prices.GUIDE_COLUMNS) + "\n")

    sets.add_set(library, "1981", "Fleer", LIST)
    for file in (checklist, guide):
        assert [(row["brand"], row["card_number"], row["player"], row.get("price_psa9", "9.00"))
                for row in read(file) if row["year"] == "1982"] == [("FLEER", "1", "DUSTY BAKER", "9.00")]
        assert len(read(file)) == 13

    # one of the two has no first line: neither is written
    before = checklist.read_bytes()
    guide.write_text("1982,FLEER,1,DUSTY BAKER,,,9.00,,,\n1982,FLEER,2,CECIL COOPER,,,9.00,,,\n")
    with pytest.raises(sets.SetError, match="no column year, brand, card_number"):
        sets.add_set(library, "1983", "Fleer", LIST)
    assert checklist.read_bytes() == before and "DUSTY BAKER" in guide.read_text()


def test_a_card_that_was_read_in_full_is_not_taken_for_a_card_of_another_set(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    for year, maker, *cards in (
            ("1971", "Topps", "Dock Ellis #2", "Thurman Munson #5", "Claude Osteen #10", "Casey Cox #82",
             "George Brett #228", "Nolan Ryan #513", "Mike Ryan #533", "Tom Bradley #588",
             "1970 N.L. Playoffs Game 2 #200"),
            ("1973", "Topps", "Roberto Clemente #50", "Hank Aaron #100"), ("1980", "O-Pee-Chee", "Don Baylor #228"),
            ("1987", "Fleer", "Tom Seaver #45")):
        sets.add_set(library, year, maker, [name + "|1.00||" for name in cards])
    checklist = sets.load_checklist(library)

    def was_read(year, maker, number, name, **more):
        code = identify.card_code(year, maker, number, name)
        return card(number, name) | {"year": year, "brand": maker, "card_code": code} | more

    # the lists lack the set, and have the same player under the same number in another one: O-Pee-Chee
    # printed the numbers and names of the Topps set, and the best players had the round numbers every year
    for row in (was_read("1971", "OPEECHEE", "228", "GEORGE BRETT"), was_read("1969", "TOPPS", "100", "HANK AARON"),
                was_read("1968", "TCG", "45", "TOM SEAVER")):       # T.C.G. is Topps, not Fleer
        assert sets.check_identity(row, checklist) == {}
    # older cards name the maker by its initials and print no year: the player and the number say which set it is
    initials = was_read("", "TCG", "50", "ROBERTO CLEMENTE", identify_note="no year could be read")
    assert (initials | sets.check_identity(initials, checklist))["card_code"] == "1973-TOPPS-50-CLEMENTE"

    # such a card lies in a stack of another set, which has someone else under the number
    stack = [was_read("1971", "TOPPS", number, name, card_id=f"box03-{number}", batch="box03") for number, name in (
        ("2", "DOCK ELLIS"), ("5", "THURMAN MUNSON"), ("10", "CLAUDE OSTEEN"), ("82", "CASEY COX"),
        ("588", "TOM BRADLEY"))]
    strays = [was_read("1969", "TOPPS", "533", "NOLAN RYAN", card_id="box03-a", batch="box03"),
              was_read("1967", "TOPPS", "200", "WILLIE MAYS", card_id="box03-b", batch="box03")]
    before = [dict(row) for row in strays]
    assert sets.check_rows([*stack, *strays], checklist) == 0 and strays == before
    # ... and this one has the very player: the year on it was read wrongly
    misread = was_read("1970", "TOPPS", "5", "THURMAN MUNSON", card_id="box03-c", batch="box03")
    assert sets.check_rows([*stack, misread], checklist) == 1 and misread["card_code"] == "1971-TOPPS-5-MUNSON"


def test_a_card_of_another_sport_is_of_the_set_that_the_lists_name_by_its_sport(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    for year, maker, *cards in (
            ("1972", "Topps Football", "Roger Staubach #200"), ("1972", "Topps", "Lou Brock #200", "Jim Fregosi #300"),
            ("1978", "O-Pee-Chee Hockey", "Bobby Orr #300"), ("1980", "O-Pee-Chee", "Don Baylor #228"),
            ("1975", "Topps", "Thurman Munson #300")):
        sets.add_set(library, year, maker, [name + "|1.00||" for name in cards])
    checklist = sets.load_checklist(library)

    def checked(year, maker, number, name):
        row = card(number, name) | {"year": year, "brand": maker, "card_code": identify.card_code(
            year, maker, number, name)}
        now = row | sets.check_identity(row, checklist)
        return now["card_code"], now["identify_note"]

    # a card prints the maker alone, whatever the sport: with its initials and no year, or both in full
    assert checked("", "TCG", "200", "ROGER STAUBACH") == ("1972-TOPPSFOOTBALL-200-STAUBACH", "")
    assert checked("", "TOPPS", "200", "ROGER STAUBACH") == ("1972-TOPPSFOOTBALL-200-STAUBACH", "")
    assert checked("1978", "O PEE CHEE", "300", "BOBBY ORR") == ("1978-OPEECHEEHOCKEY-300-ORR", "")
    # and one of a set that the lists lack is not of the Topps set, though that has him under the same number
    assert checked("1975", "O PEE CHEE", "300", "THURMAN MUNSON") == ("1975-OPEECHEE-300-MUNSON", "")


def test_a_year_that_is_easily_taken_for_another_one_is_yours_to_settle(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1981", "Fleer", [name + "|1.00||" for name in (
        "Carlton Fisk #224", "George Brett #28", "Pete Rose #1", "Larry Bowa #2", "Manny Trillo #3", "Bob Boone #4",
        "Mike Schmidt #5")])
    checklist = sets.load_checklist(library)

    def was_read(year, number="224", name="CARLTON FISK", **more):
        return card(number, name) | {"year": year, "card_code": identify.card_code(year, "FLEER", number, name),
                                     "identify_note": "no team could be read"} | more

    for year in ("1980", "1982", "1961", "1987"):
        row = was_read(year)
        row.update(sets.check_identity(row, checklist))
        assert (row["card_code"], row["year"], row["identify_note"]) == ("", year, (
            f"there is no list of {year} FLEER, and CARLTON FISK is #224 of 1981 FLEER: the year may have been misread"
            "; no team could be read"))
        assert sets.check_identity(row, checklist).items() <= row.items()          # and the same the next time
    # a year that is not like that one, another number or another player: a card of a set that the lists lack
    for row in (was_read("1973"), was_read("1980", "225"), was_read("1980", name="PETE ROSE")):
        assert sets.check_identity(row, checklist) == {}
    # its stack says which year it is
    stack = [was_read("1981", number, name, card_id=f"box02-{number}", batch="box02") for number, name in (
        ("1", "PETE ROSE"), ("2", "LARRY BOWA"), ("3", "MANNY TRILLO"), ("4", "BOB BOONE"), ("5", "MIKE SCHMIDT"))]
    misread = was_read("1980", card_id="box02-a", batch="box02")
    sets.check_rows([*stack, misread], checklist)
    assert (misread["card_code"], misread["identify_note"]) == ("1981-FLEER-224-FISK", "no team could be read")


def test_a_reading_that_gives_less_than_is_known():
    known = {"year": "1971", "brand": "TOPPS", "card_number": "160", "player": "TOM SEAVER"}

    def read(**fields):
        return dict.fromkeys(known, "") | {"identify_note": ""} | fields

    differs = "the name differs between front (TOM SEAVER) and back (NOLAN RYAN)"
    for less in (read(), read(player="TOM SEAVER"), read(player="TOM SEAVR", year="1971"),
                 read(brand="TCG", card_number="160", player="TOM SEAVER")):       # T.C.G. is Topps
        assert sets.is_less(less, known)
    for other in (read(**known), read(year="1970", player="TOM SEAVER"), read(card_number="161"), read(brand="FLEER"),
                  read(player="NOLAN RYAN"), read(player="TOM SEAVER", identify_note=differs)):
        assert not sets.is_less(other, known)
    for maker in ("TOPPS FOOTBALL", "TOPPS MINI"):       # as the lists name what is printed as TOPPS
        assert sets.is_less(read(brand="TOPPS"), known | {"brand": maker})
    for maker in ("TCG", "TCG PRTD IN USA"):             # initials with more behind them, now or the first time
        assert sets.is_less(read(brand="TCG"), known | {"brand": maker}) and sets.is_less(read(brand=maker), known)
    # what was not known before is no less
    for field in ("year", "card_number", "player"):
        assert not sets.is_less(read(**{field: known[field]}), known | {field: ""})


def test_a_star_with_two_cards_in_a_row_is_known_by_the_number(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1983", "Topps", [name + "|1.00||" for name in (
        "Pete Rose #100", "Pete Rose #101", "Ron Cey #15")])
    checklist = sets.load_checklist(library)
    for number in ("100", "101"):
        for front, back in (("PETE ROSE 1B", "PETE ROSE"), ("PETE ROSA", "PETE ROSE"), ("PETE ROSE", "PETE E. ROSE")):
            read = identify.identity({"player": front, "team": "Phillies", "position": "First Base"}, {
                "player": back, "team": "", "card_number": number, "year": "1983", "brand": "TOPPS"})
            assert (read | sets.check_identity(read, checklist))["card_code"] == f"1983-TOPPS-{number}-ROSE"


def test_a_number_that_was_misread_by_a_digit_does_not_make_a_card_one_that_shows_no_player(tmp_path):
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])
    sets.add_set(library, "1981", "Fleer", [
        "Dale Murphy #243|4.00||", "Checklist 110-168 #643|1.00||", "Checklist 268-315 #647|1.00||",
        "Rod Carew #268|2.00||", "Nolan Ryan #513|9.00||", "Mike Ryan #533|1.00||", "Mickey Lolich #133|1.00||",
        "Checklist 133-263 #123|1.00||", "1980 Leaders: Don Baylor / Rod Carew #258|1.00||"])
    checklist = sets.load_checklist(library)

    def checked(number, player, **more):
        row = card(number, player, **more)
        return row | sets.check_identity(row, checklist)

    # both sides name a player whom the set has under a number that is one digit off
    wrong = checked("643", "DALE MURPHY")
    assert (wrong["card_code"], wrong["identify_note"]) == ("", (
        "the set has CHECKLIST 110-168 as #643 and DALE MURPHY as #243: the number or the name was misread"))
    assert sets.check_identity(wrong, checklist).items() <= wrong.items()           # and the same the next time
    # ... and the card that has that number shows another player of his name
    assert checked("533", "NOLAN RYAN")["card_code"] == ""
    assert checked("533", "MIKE RYAN")["card_code"] == "1981-FLEER-533-RYAN"

    # what is read on a card that shows no one player is one of its lines, or one of the players on it
    assert checked("647", "ROD CAREW")["player"] == "CHECKLIST 268-315"
    assert checked("258", "ROD CAREW")["player"] == "1980 LEADERS: DON BAYLOR / ROD CAREW"
    assert checked("123", "MICKEY LOLICH")["player"] == "CHECKLIST 133-263"         # the first of its lines
    assert checked("123", "MICKEY LOLICH", player_position="Pitcher")["card_code"] == ""   # his own card


BASEBALL = {"2": "DOCK ELLIS", "5": "THURMAN MUNSON", "10": "CLAUDE OSTEEN", "82": "CASEY COX", "588": "TOM BRADLEY",
            "464": "AURELIO RODRIQUEZ", "117": "TED SIMMONS", "177": "CHRIS SPEIER"}
FOOTBALL = {"1": "LEN DAWSON", "25": "JAN STENERUD", "59": "ALAN PAGE", "70": "BART STARR", "180": "GALE SAYERS"}
MINIS = {"1": "HANK AARON", "20": "THURMAN MUNSON", "29": "DAVE PARKER", "223": "ROBIN YOUNT", "228": "GEORGE BRETT"}


@pytest.fixture
def lists(tmp_path):
    """Sets of one maker, of which a year, a number or a name is easily taken for that of another card."""
    library = make_library(tmp_path, [card("650", "REGGIE JACKSON")])

    def numbered(cards):
        return [f"{name} #{number}" for number, name in cards.items()]

    for year, maker, names in (
            ("1971", "Topps", [*numbered(BASEBALL), "Ed Spiezio #6", "Checklist 133-263 #167", "Carl Taylor #353a"]),
            ("1971", "Topps Football", ["Joe Namath #250"]), ("1970", "Topps", ["Grant Jackson #6"]),
            ("1970", "Topps Football", [*numbered(FOOTBALL), "Bobby Bell #205"]),
            ("1975", "Topps Mini", [*numbered(MINIS), "1955 MVP's #193", "1958 MVP's #196", "Pete Rose #320"]),
            ("1982", "Topps", ["Steve Carlton #6"])):
        sets.add_set(library, year, maker, [name + "|1.00||" for name in names])
    return sets.load_checklist(library)


def both_faces(year, maker, number, name, **more):
    """A card of which it is kept what each side said (a second look, or read on the phone): the same player."""
    return card(number, name, year=year, brand=maker, card_code=identify.card_code(year, maker, number, name),
                read_front=name, read_back=name, read_number=number) | more


def test_a_card_that_both_faces_name_alike_is_that_players_own_card_when_little_was_misread(lists):
    def checked(*read, **more):
        row = both_faces(*read, **more)
        now = row | sets.check_identity(row, lists)
        assert sets.check_identity(now, lists).items() <= now.items()          # and the same the next time
        return now["card_code"], now["identify_note"]

    # older cards name the maker by its initials and print no year, and the lists may spell a name otherwise
    for year, maker in (("1971", "TCG"), ("1971", "TCG PRTD IN USA"), ("1970", "TCG PRTD IN USA")):
        assert checked(year, maker, "117", "TED SIMMONS") == ("1971-TOPPS-117-SIMMONS", "")
    assert checked("1971", "TOPPS", "464", "AURELIO RODRIGUEZ") == ("1971-TOPPS-464-RODRIQUEZ", "")
    # few sets have minis: the size of a card says more than its year
    assert checked("1970", "TOPPS", "320", "PETE ROSE", card_size="mini") == ("1975-TOPPSMINI-320-ROSE", "")
    # a number that is one digit off gives no code, whoever has it ...
    for number, has in (("177", "CHRIS SPEIER"), ("167", "CHECKLIST 133-263"), ("118", "nobody")):
        assert checked("1971", "TOPPS", number, "TED SIMMONS", identify_note="no team could be read") == ("", (
            f"the set has {has} as #{number} and TED SIMMONS as #117: the number or the name was misread"
            "; no team could be read"))
    # ... and neither does a year that is easily taken for another one
    assert checked("1970", "TOPPS", "6", "ED SPIEZIO") == ("", (
        "the set has GRANT JACKSON as #6, and ED SPIEZIO is #6 of 1971 TOPPS: the year may have been misread"))
    assert checked("1972", "TOPPS", "6", "ED SPIEZIO") == ("", (
        "there is no list of 1972 TOPPS, and ED SPIEZIO is #6 of 1971 TOPPS: the year may have been misread"))
    # (two cards of a set may be called alike but for a letter)
    assert checked("1975", "TOPPS MINI", "193", "1958 MVP'S", card_size="mini")[0] == ""


def test_a_card_that_both_faces_name_alike_keeps_what_was_read_when_the_lists_do_not_know_it(lists):
    note = "Both faces agree on the player. Check the sport and set against the printed number."
    # of another sport, or by a maker that no list names: not the card that a list has under that number or name.
    # (A letter behind a number tells the cards apart that share it. No digit was misread)
    for read in (("1971", "TOPPS", "6", "LEN DAWSON"), ("1971", "TOPPS", "167", "LEN DAWSON"),
                 ("1971", "KELLOGGS", "117", "TED SIMMONS"), ("1971", "TOPPS", "353", "CARL TAYLOR")):
        assert sets.check_identity(both_faces(*read), lists) == {"identify_note": note}
    # of a set that the lists lack: nothing speaks against it
    for maker in ("TOPPS", "TCG"):
        assert sets.check_identity(both_faces("1969", maker, "5", "MICKEY MANTLE"), lists) == {}
    named = sets.check_identity(both_faces("1971", "TOPPS", "250", "JOE NAMATH"), lists)
    assert named["card_code"] == "1971-TOPPSFOOTBALL-250-NAMATH"


def test_a_stack_tells_the_year_of_a_card_that_both_faces_name_alike_and_nothing_else(lists):
    def with_stack(year, maker, cards, *strays, **more):
        """The code and the note of cards that went through the scanner with a stack of one set."""
        rows = [both_faces(*read, **more) | extra for *read, extra in (
            *((year, maker, number, name, {}) for number, name in cards.items()), *strays)]
        for place, row in enumerate(rows):
            row.update(card_id=f"box03-{place:04d}", batch="box03")
        sets.check_rows(rows, lists)
        return [(row["card_code"], row["identify_note"]) for row in rows[len(cards):]]

    # one year off, one that no list is of, and one that is no more like that of the stack than any other
    assert with_stack("1971", "TOPPS", BASEBALL, *(
        (year, "TOPPS", "6", "ED SPIEZIO", {}) for year in ("1970", "1972", "1982"))) == [
            ("1971-TOPPS-6-SPIEZIO", "")] * 3
    assert with_stack("1970", "TOPPS FOOTBALL", FOOTBALL, ("1971", "TOPPS", "205", "BOBBY BELL", {})) == [
        ("1970-TOPPSFOOTBALL-205-BELL", "")]
    # a football player, and a card by another maker that printed the numbers and names of the same set
    strays = with_stack("1971", "TOPPS", BASEBALL, ("1971", "TOPPS", "82", "LEN DAWSON", {}),
                        ("1971", "O-PEE-CHEE", "117", "TED SIMMONS", {}))
    assert [code for code, _ in strays] == ["1971-TOPPS-82-DAWSON", "1971-OPEECHEE-117-SIMMONS"]
    # and one that is no mini
    (code, _), = with_stack("1975", "TOPPS MINI", MINIS, (
        "1982", "TOPPS", "320", "PETE ROSE", {"card_size": "standard"}), card_size="mini")
    assert code == "1982-TOPPS-320-ROSE"
