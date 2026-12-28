import pytest

pytest.importorskip("cv2")

from card_grading import app, capture, identify, prices, sets  # noqa: E402


def test_a_team_is_kept_under_its_clubs_short_name():
    for written, kept in [("Cubs", "Cubs"), ("CHICAGO CUBS", "Cubs"), ("Chi. Cubs", "Cubs"), ("Oakland A's", "A's"),
                          ("Athletics", "A's"), ("Boston Red Sox", "Red Sox"), ("Reds", "Reds"),
                          ("CHICAGO WHITE SOX", "White Sox"), ("Toronto Blue Jays", "Blue Jays"),
                          ("California Angels", "Angels"), ("Wash. Senators", "Senators"), ("", "")]:
        assert identify.team_name(written) == kept
    # a letter that was read wrong: the club that the name is most like, when it is like one
    assert [identify.team_name(read) for read in ("Angles", "Meto", "Twims", "Rfds")] == [
        "Angels", "Mets", "Twins", "Reds"]
    # what is no club stays as it is written: a city alone, a league
    assert identify.team_name("LOS ANGELES") == "Los Angeles"
    assert identify.team_name("National  League") == "National League"


def test_a_position_is_kept_in_full_whichever_way_the_card_writes_it():
    for written, kept in [("Pitcher", "Pitcher"), ("P", "Pitcher"), ("2nd Base", "Second Base"), ("2B", "Second Base"),
                          ("1st Base", "First Base"), ("Third Base", "Third Base"), ("SS", "Shortstop"),
                          ("Short Stop", "Shortstop"), ("OF", "Outfield"), ("Outfielders", "Outfield"),
                          ("LF", "Outfield"), ("Des. Hitter", "Designated Hitter"), ("DH", "Designated Hitter"),
                          ("Mgr.", "Manager"), ("INF", "Infield"), ("Infield", "Infield"), ("Coach", "Coach"),
                          ("", "")]:
        assert identify.position_name(written) == kept
    # several positions, in the order of the card
    for written, kept in [("2b-3b", "Second Base / Third Base"), ("Dh-of", "Designated Hitter / Outfield"),
                          ("Outfield DH", "Outfield / Designated Hitter"), ("C-1B", "Catcher / First Base"),
                          ("Rookie Catchers-Outfielders", "Catcher / Outfield"), ("Rookie Pitchers", "Pitcher"),
                          ("OF-OF", "Outfield")]:
        assert identify.position_name(written) == kept
    # the caption of a special card is no position
    for caption in ("Home Run King", "Double Threat", "Pitcher OF The Year", "All-Star"):
        assert identify.position_name(caption) == ""


def test_what_is_typed_into_the_app_is_kept_in_the_same_form():
    assert app.clean_field("team", "chicago  cubs") == "Cubs" and app.clean_field("team", "") == ""
    assert app.clean_field("player_position", "ss") == "Shortstop"
    assert app.clean_field("player_position", "Home Run King") == "Home Run King"   # no position: as it was typed
    assert app.clean_field("player", "ernie banks") == "ERNIE BANKS"


def test_only_what_the_model_read_is_tidied():
    read = {"team": "Chicago Cubs", "player_position": "ss-2b", "player": "DAVE ROSELLO"}
    assert identify.tidy(read) == {"team": "Cubs", "player_position": "Shortstop / Second Base"}
    assert identify.tidy(read | identify.tidy(read)) == {}                          # and it stays as it is then
    assert identify.tidy(read | {identify.READ_BY_COLUMN: identify.BY_HAND}) == {}  # what you typed is yours


def test_the_cards_of_a_catalogue_get_their_team_and_position_in_one_form(tmp_path):
    def card(card_id, number, player, team, position, **more):
        return {"card_id": card_id, "batch": "box01", "position": card_id[-1], "year": "1981", "brand": "FLEER",
                "card_number": number, "player": player, "team": team, "player_position": position,
                "card_code": identify.card_code("1981", "FLEER", number, player), "identify_note": ""} | more

    library = tmp_path / "library"
    library.mkdir()
    rows = [card("box01-0001", "484", "DAVE WINFIELD", "San Diego Padres", "OF"),
            card("box01-0002", "484", "DAVE WINFIELD", "Padres", "Outfield"),
            card("box01-0003", "650", "REGGIE JACKSON", "Yankees", "Home Run King"),
            # the card of a team is known by the team's name in full, and is tidied once it is known
            card("box01-0004", "638", "JIM MARSHALL, MGR.", "Chicago Cubs", "Mgr.", card_code="",
                 identify_note="the set has CHICAGO CUBS as #638, and the card was read as JIM MARSHALL, MGR."),
            card("box01-0005", "200", "TOM SEAVER", "the reds", "p", read_by="hand")]
    capture.write_catalogue(library / "cards.csv", list(dict.fromkeys(column for row in rows for column in row)), rows)
    sets.add_set(library, "1981", "Fleer", ["Dave Winfield #484|1.00|9.00|", "Reggie Jackson #650|1.86|31.00|",
                                            "Chicago Cubs #638|5.37|95.92|", "Tom Seaver #200|1.44|13.28|"])
    checklist = sets.load_checklist(library)
    _, rows = capture.read_catalogue(library / "cards.csv")

    assert sets.check_rows(rows, checklist) == 3
    assert [(row["team"], row["player_position"]) for row in rows] == [
        ("Padres", "Outfield"), ("Padres", "Outfield"), ("Yankees", ""), ("Cubs", ""), ("the reds", "p")]
    assert (rows[3]["player"], rows[3]["card_code"]) == ("CHICAGO CUBS", "1981-FLEER-638-CUBS")
    assert sets.check_rows(rows, checklist) == 0                                    # and they stay as they are then


def test_a_well_known_player_is_only_remarked_on_until_the_cards_prices_are_known():
    anywhere = {"player": "REGGIE JACKSON", "year": "", "brand": "", "card_number": ""}
    rules = [anywhere | {"reason": identify.STARTER_REASON},
             anywhere | {"year": "1981", "card_number": "650", "reason": "Mr. Baseball"}]
    row = {"card_id": "box01-0001", "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON",
           "team": "Yankees", "player_position": "Outfield", "card_code": "1981-FLEER-650-JACKSON", "identify_note": ""}
    assert identify.alert_for(row, rules) == identify.STARTER_REASON + "; Mr. Baseball"
    priced = row | {"price_product": "price guide: REGGIE JACKSON #650",
                    identify.ALERT_COLUMN: identify.alert_for(row, rules)}
    assert identify.alert_for(priced, rules) == "Mr. Baseball"
    # the check that follows the next scan puts the catalogue right, and a changed watchlist shows there too
    rows = [priced]
    assert sets.check_rows(rows, sets.Checklist([]), rules) == 1 and rows[0][identify.ALERT_COLUMN] == "Mr. Baseball"
    assert sets.check_rows(rows, sets.Checklist([]), rules[:1]) == 1 and rows[0][identify.ALERT_COLUMN] == ""
    assert sets.check_rows(rows, sets.Checklist([]), rules[:1]) == 0


def test_a_card_whose_title_has_an_apostrophe_finds_its_line_in_the_price_guide(tmp_path):
    # the guide names who is on the card after its title: "1974 MVP'S (J. BURROUGHS S. GARVEY)"
    library = tmp_path / "library"
    library.mkdir()
    row = {"card_id": "box02-0007", "batch": "box02", "position": "7", "year": "1975", "brand": "TOPPS MINI",
           "card_number": "212", "player": "1974 MVP'S", "card_code": "1975-TOPPSMINI-212-MVPS", "identify_note": ""}
    capture.write_catalogue(library / "cards.csv", list(row), [row])
    sets.add_set(library, "1975", "Topps Mini", ["1974 MVP's [J. Burroughs S. Garvey] #212|4.00|57.31|370.11",
                                                 "Checklist 133-264 #257|9.52|61.98|1198.63"])
    assert prices.price_library(library) == (1, 1)
    _, rows = capture.read_catalogue(library / "cards.csv")
    assert (rows[0]["price_ungraded"], rows[0]["price_psa9"]) == ("4.00", "57.31")
    assert not prices._same_player("1974 MVP'S", "CHECKLIST 133-264")


def test_the_grade_that_the_scans_allow_is_kept_in_the_catalogue(tmp_path, monkeypatch):
    measured = {"centering_left_right": "62/38", "centering_top_bottom": "50/50", "centering_worst": "62",
                "condition_grade": "8", "condition_note": "front top-left corner worn back 0.15 mm"}
    monkeypatch.setattr(app, "measured_row", lambda library, row: measured if row["card_id"] == "seen" else {})
    rows = [{"card_id": "seen", "front_file": "images/a.jpg", "scan_grade": "5"},
            {"card_id": "unseen", "front_file": "images/b.jpg", "scan_grade": "5"}]
    assert app.measure_centering(tmp_path, rows) == 1
    # the lower of what the centring allows (a 9 at 62/38) and what the corners allow; nothing where nothing was seen
    assert [row["scan_grade"] for row in rows] == ["8", ""]
    assert app.card_view(rows[0])["scan_grade"] == "8" and "scan_grade" in app.MEASURE_COLUMNS


def test_the_team_is_taken_from_the_side_that_states_it():
    def team(front, back):
        return identify.identity({"player": "A B", "team": front}, {"player": "A B", "team": back})["team"]

    assert team("Meto", "METS-OUTFIELD") == "Mets"                # a heading on the back, before the front's script
    assert team("DETROIT TIGERS", "SAN DIEGO PADRES") == "San Diego Padres"         # ... also a club in full
    assert team("TWINS", "ROYALS") == "Twins"                     # a bare club on a back is one of his seasons
    assert team("TWINS", "") == "Twins" and team("", "ROYALS") == "Royals"
    assert team("Minnesota", "ROYALS") == "Royals"                # the front names no club


LISTS = ["Steve Kemp #459|1.00|9.00|", "Dave Winfield #484|3.00|30.00|", "Willie Montanez #506|1.00|9.00|",
         "Checklist 409-458 #651|1.00||", "Checklist 459-506 #652|1.00||", "Chicago Cubs #638|5.37|95.92|",
         "New York Yankees #611|4.91|90.00|", "Sandy Alomar #266|1.39|144.61|", "Gene Michael #608|2.37|39.69|",
         "Bill Madlock #104|3.58|77.00|", "Earl Weaver #306|2.00|20.00|"]


def read(number, player, note="", **more):
    return {"card_id": "box01-0001", "year": "1981", "brand": "FLEER", "card_number": number, "player": player,
            "card_code": "", "identify_note": note} | more


def differs(front, back):
    return f"the name differs between front ({front}) and back ({back})"


def test_a_card_that_lists_other_cards_is_not_the_player_of_the_line_that_was_read(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    capture.write_catalogue(library / "cards.csv", list(read("1", "X")), [read("1", "X")])
    sets.add_set(library, "1981", "Fleer", LISTS)
    checklist = sets.load_checklist(library)

    def checked(row):
        return row | sets.check_identity(row, checklist)

    # a checklist: its two sides list two cards of the set, and the number and name of one line agree with the
    # set's list. It is the one checklist that holds both
    line = checked(read("484", "DAVE WINFIELD", differs("STEVE KEMP", "DAVE WINFIELD"), team="San Diego Padres"))
    assert (line["card_number"], line["player"], line["card_code"]) == (
        "652", "CHECKLIST 459-506", "1981-FLEER-652-CHECKLIST")
    assert identify.tidy(line) == {"team": ""}                                      # a checklist has no team
    # ... also when the number that was read is of neither line
    assert checked(read("17", "DAVE WINFIELD", differs("STEVE KEMP", "DAVE WINFIELD")))["card_number"] == "652"
    # no checklist holds the two: the card gets no code, and why is said
    apart = checked(read("484", "DAVE WINFIELD", differs("BILL MADLOCK", "DAVE WINFIELD")))
    assert apart["card_code"] == "" and "name two cards of the set (#484 DAVE WINFIELD and #104 BILL MADLOCK)" in (
        apart["identify_note"])

    # a team's own card: it names the manager, and its back lists the team's players
    for number, back in (("266", "SANDY ALOMAR"), ("608", "ALOMAR, SANDY/2B"), ("900", "SANDY ALOMAR")):
        team = checked(read(number, "BILL VIRDON, MGR.", differs("BILL VIRDON, MGR.", back), team="Yankees",
                            player_position="Mgr."))
        assert (team["card_number"], team["player"], team["card_code"]) == (
            "611", "NEW YORK YANKEES", "1981-FLEER-611-YANKEES")
        assert identify.tidy(team) == {"player_position": ""}                       # ... and has no position

    # ... or its front names the team, as the set's list names its card: not the checklist that happens to
    # hold the numbers of the team's card and of the player of the line
    sets.add_set(library, "1981", "Fleer", [*LISTS, "Checklist 1-660 #660|1.00||"])
    checklist = sets.load_checklist(library)
    team = checked(read("266", "SANDY ALOMAR", differs("NEW YORK YANKEES", "SANDY ALOMAR"), team="Yankees"))
    assert (team["card_number"], team["player"]) == ("611", "NEW YORK YANKEES")

    # a player's own card stays his: two forms of one name, a name that was read badly, a manager's own card
    assert checked(read("484", "DAVE WINFIELD", differs("DAVE WINFIELD", "DAVID MARK WINFIELD")))["card_code"] == (
        "1981-FLEER-484-WINFIELD")
    assert checked(read("484", "DAVE WINFIELD", differs("DAVE WINFELD", "ART HOWE")))["card_code"] == (
        "1981-FLEER-484-WINFIELD")
    assert checked(read("306", "EARL WEAVER", team="Orioles", player_position="Manager"))["card_code"] == (
        "1981-FLEER-306-WEAVER")
    assert checked(read("104", "BILL MADLOCK", team="Cubs"))["card_code"] == "1981-FLEER-104-MADLOCK"


def test_the_front_of_one_card_with_the_back_of_another_is_no_card_of_either(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    capture.write_catalogue(library / "cards.csv", list(read("1", "X")), [read("1", "X")])
    sets.add_set(library, "1973", "Topps", ["Roberto Clemente #50|9.00||", "Chicago Cubs #464|1.00||"])
    sets.add_set(library, "1975", "Topps", [
        "Dan Driessen #133|1.00||", "Ron Hodges #134|1.00||", "Bobby Bonds #55|1.00||", "Don Baylor #204|1.00||",
        "George Brett #228|67.76||", "Barry Foote #229|1.00||", "Checklist 1-132 #126|1.00||",
        "Checklist 133-264 #257|1.00||"])
    checklist = sets.load_checklist(library)

    def checked(number, front, back, position="", note=""):
        row = read(number, max(front, back, key=len), "; ".join(filter(None, [differs(front, back), note])),
                   year="1975", brand="TOPPS", player_position=position)
        return row | sets.check_identity(row, checklist)

    # the backs of a stack in number order slipped by one: the checklist that holds both numbers is not the card
    for front, number, back in (("GEORGE BRETT", "229", "BARRY FOOTE"), ("DAN DRIESSEN", "134", "RON HODGES")):
        for position in ("Third Base", ""):
            pair = checked(number, front, back, position)
            assert pair["card_code"] == "" and differs(front, back) in pair["identify_note"], (front, position)
    # ... nor in a stack that is in no order: the front of a player's card names a position
    assert checked("228", "DON BAYLOR", "GEORGE BRETT", "Outfield")["card_code"] == ""
    # a checklist reads as the first lines of its two halves. Its list may name positions
    for position in ("", "1st Base"):
        assert checked("204", "DAN DRIESSEN", "DON BAYLOR", position)["player"] == "CHECKLIST 133-264"

    # the front of a card of another set, whose player the lists know: the back does not settle whose card it is
    note = "no team could be read"
    pair = checked("228", "ROBERTO CLEMENTE", "GEORGE BRETT", "Outfield", note)
    assert (pair["card_code"], pair["identify_note"]) == (
        "", differs("ROBERTO CLEMENTE", "GEORGE BRETT") + "; " + note)
    for lists in (checklist, sets.Checklist([{"year": "1973", "brand": "TOPPS", "card_number": "50",
                                              "player": "ROBERTO CLEMENTE"}])):
        assert lists.knows("ROBERTO CLEMENTE") and not lists.knows("GEORGIE BRENT")
    # a name that nobody has was misread, and the name of a team is that of the player's club
    for front in ("GEORGIE BRENT", "CHICAGO CUBS"):
        assert checked("228", front, "GEORGE BRETT")["card_code"] == "1975-TOPPS-228-BRETT"

    # a team's own card lies in that stack: its back is with a player's front, its front (which names the team, or
    # its manager) with the back of the next card
    sets.add_set(library, "1975", "Topps", ["Ron Reed #81|1.00||", "Kansas City Royals #72|1.00||",
                                            "Charlie Hough #71|1.00||", "Hal McRae #268|1.00||"])
    checklist = sets.load_checklist(library)
    assert checked("72", "RON REED", "KANSAS CITY ROYALS", "Pitcher")["card_code"] == ""
    assert checked("71", "KANSAS CITY ROYALS", "CHARLIE HOUGH")["card_code"] == ""
    managed = read("71", "JACK MCKEON, MGR.", differs("JACK MCKEON, MGR.", "CHARLIE HOUGH"), team="Royals",
                   year="1975", brand="TOPPS", player_position="Manager")
    assert (managed | sets.check_identity(managed, checklist))["card_code"] == ""
    # ... and this back lists a player of the team
    assert checked("268", "KANSAS CITY ROYALS", "HAL MCRAE")["card_code"] == "1975-TOPPS-72-ROYALS"
    assert checked("72", "JACK MCKEON", "KANSAS CITY ROYALS")["card_code"] == "1975-TOPPS-72-ROYALS"
