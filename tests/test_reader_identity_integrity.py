"""Independent face readings and a disputed pair must survive later automatic passes."""

import json
import threading

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    capture,
    dashboard,
    duplicates,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    offline,
    prices,
    sets,
)
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_settings import ApiError, Job, read_catalogue, write_catalogue
from independent_faces import independent_faces

CARD = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
PROOF = dict(front="PETE ROSE", back="PETE ROSE", number="320", warning="", sure=True, twin=False)
FILES = dict(front_file="images/front.jpg", back_file="images/back.jpg")
GUIDE = CARD | dict(price_ungraded="30", price_psa9="999", source="fixture", as_of="")


class LocalCards(CardOpsMixin):
    """Only the catalogue operations, with no process, server or background queue."""

    mac_reader_only = False
    require_external_services = app.CardApp.require_external_services

    def __init__(self, library):
        self.library = library
        self.lock = threading.RLock()
        self._wake = threading.Event()

    def _require_idle_writer(self):
        pass

    def _card_result(self, row, rows):
        return row.copy()

    def guide(self):
        return json.dumps(offline.guide_export(self.library)).encode(), None


@pytest.fixture
def local(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("No scanner, reader or image change is expected")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner", "rotate_saved"):
        monkeypatch.setattr(capture, name, unexpected)
    monkeypatch.setattr(identify, "_ask", unexpected)
    sets.add_set(tmp_path, "1975", "Topps", ["Pete Rose #320|30|999", "Bill Butler #321|2|4"], "fixture")
    (tmp_path / "images").mkdir()
    for face, color in zip(FILES.values(), ("green", "red"), strict=True):
        Image.new("RGB", (300, 420), color).save(tmp_path / face)
    write_catalogue(tmp_path, [], [FILES | dict(card_id="A", batch="box", status="ok", scanned_at="now")])
    return LocalCards(tmp_path)


@pytest.mark.parametrize("route", ["device", "reader", "stage"])
@pytest.mark.parametrize("size", ["mini", "standard", "photo", "mixed"])
def test_measured_twins_are_independent_of_a_device_twin_flag(local, monkeypatch, route, size):
    root = local.library
    sets.add_set(root, "1975", "Topps Mini", ["Pete Rose #320|230|9999"], "mini")
    for side, filename in FILES.items():
        mini = size == "mini" or (size == "mixed" and side == "back_file")
        dimensions = (680, 950) if mini else (750, 1050)
        Image.new("RGB", dimensions, "red" if side == "front_file" else "blue").save(root / filename, dpi=(300, 300))
    columns, (row,) = read_catalogue(root)
    row.update(dpi="300", capture_source="photo" if size == "photo" else "scanner",
               card_size=size if size in {"standard", "mini"} else "")
    write_catalogue(root, columns, [row])
    assert match_evidence.scan_size(root, row) == {"photo": "", "mixed": "conflict"}.get(size, size)
    observed = CARD | dict(evidence=PROOF)
    assert not PROOF["twin"]
    if route == "device":
        if size in {"photo", "mixed"}:
            with pytest.raises(ApiError):
                local.device_read_card("A", observed)
        else:
            local.device_read_card("A", observed)
    elif route == "reader":
        monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
        monkeypatch.setattr(identify, "read_card", lambda *args: (dict(player=CARD["player"]), CARD))
        identify.identify_library(root, workers=1, turn_images=False)
        prices.price_library(root)
    else:
        identity_review.decide(local, dict(action="stage", card_id="A", reading=observed, suggestions=[CARD],
                                           version=identity_drafts.version(root, row, {})))
        shown = identity_review.detail(local, "A")
        if size in {"photo", "mixed"}:
            assert not shown["quick"]
        else:
            identity_review.decide(local, dict(action="confirm", card_id="A", fields=shown["quick"],
                                               version=shown["version"]))
    for step in ("immediate", "reprice", "refresh"):
        if step == "refresh":
            columns, rows = read_catalogue(root)
            sets.check_rows(rows, sets.load_checklist(root), library=root)
            write_catalogue(root, columns, rows)
        if step != "immediate":
            prices.price_library(root, redo=True)
        _, (stored,) = read_catalogue(root)
        if size in {"photo", "mixed"}:
            assert not stored.get("card_code") and not any(stored.get(k) for k in prices.PRICE_FIELDS)
        else:
            assert stored["brand"] == ("TOPPS MINI" if size == "mini" else "TOPPS")
            assert stored["price_ungraded"] == ("230.00" if size == "mini" else "30.00")


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("printed", ["", "320", "321"])
@pytest.mark.usefixtures("csv_mirror")
def test_duplicate_title_at_another_number_in_the_guide_alone(local, listed, printed):
    root = local.library
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|30|999", "Pete Rose #321|190|7000"], "fixture")
    if not listed:
        (root / sets.CHECKLIST_FILE).unlink()
    proposed = CARD | dict(evidence=PROOF | dict(number=printed, sure=bool(printed)))
    if printed == "320":
        assert local.device_read_card("A", proposed)["price_ungraded"] == "30.00"
    else:
        with pytest.raises(ApiError):
            local.device_read_card("A", proposed)
    prices.price_library(root, redo=True)
    _, (stored,) = read_catalogue(root)
    if printed == "320":
        assert stored["price_ungraded"] == "30.00"
    else:
        assert not stored.get("card_code") and not any(stored.get(k) for k in prices.PRICE_FIELDS)


@pytest.mark.parametrize("method", ["single", "bulk", "refresh"])
def test_photo_quote_retires_when_a_size_twin_appears(local, method):
    root = local.library
    columns, (row,) = read_catalogue(root)
    row.update(capture_source="photo")
    write_catalogue(root, columns, [row])
    assert local.device_read_card("A", CARD | dict(evidence=PROOF))["price_ungraded"] == "30.00"
    sets.add_set(root, "1975", "Topps Mini", ["Pete Rose #320|230|9999"], "mini")
    columns, rows = read_catalogue(root)
    if method == "single":
        prices.price_row(rows[0], root, redo=True)
    else:
        if method == "refresh":
            sets.check_rows(rows, sets.load_checklist(root), library=root)
            write_catalogue(root, columns, rows)
        prices.price_library(root, redo=True)
        rows = read_catalogue(root)[1]
    assert not any(rows[0].get(k) for k in prices.PRICE_FIELDS)


def read(**override):
    return FILES | CARD | dict(card_code="1975-TOPPS-320-ROSE", read_source="reader",
                               read_front="PETE ROSE", read_back="PETE ROSE", read_number="320") | override


@pytest.mark.parametrize("change", [
    dict(year="1974"), dict(year="1988"), dict(brand="FLEER", read_back=""),
    dict(brand="TOPPS CHROME", read_back=""), dict(brand="TOPPS FOOTBALL", read_back=""),
    dict(brand="O-PEE-CHEE", read_back=""),
])
def test_a_load_and_checklist_cannot_substitute_a_different_printed_product(local, monkeypatch, change):
    root = local.library
    base = dict(batch="box", status="ok", scanned_at="now")
    columns, rows = read_catalogue(root)
    stack = [base | CARD | dict(card_id=str(i), read_by=identify.BY_HAND,
                                card_code="1975-TOPPS-320-ROSE") for i in range(sets.LOAD_SET_MIN_CARDS)]
    write_catalogue(root, columns, rows + stack)
    observed = read(**change)
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda *args: (
        dict(player=observed["read_front"]),
        {k: observed[k] for k in identify.CODE_FIELDS} | dict(player=observed["read_back"])))
    identify.identify_library(root, workers=1, turn_images=False)
    for _ in range(2):
        fields, cards = read_catalogue(root)
        sets.check_rows(cards, sets.load_checklist(root), library=root)
        write_catalogue(root, fields, cards)
        prices.price_library(root, redo=True)
        first, *others = read_catalogue(root)[1]
        assert prices._key(first) == prices._key(observed) and first["player"] == observed["player"]
        assert not first.get("price_product") and not any(first.get(k) for k in prices.PRICE_FIELDS)
        assert all(r["price_ungraded"] == "30.00" for r in others)


def test_agreeing_clues_can_still_expand_an_imprint_or_qualify_a_unique_sport():
    for apparent, printed in (("TCG", "TOPPS"), ("TOPPS", "TOPPS FOOTBALL"), ("OPC", "O-PEE-CHEE HOCKEY")):
        row = read(brand=apparent)
        result = row | sets.as_listed(row, sets.Checklist([CARD | dict(brand=printed)]))
        assert result["brand"] == printed and result["card_code"] and not match_evidence.pair_hold(result)
        assert prices.guide_prices(result, [GUIDE | dict(brand=printed)])["price_ungraded"] == "30.00"


def scanned(local, monkeypatch, *faces, mini=False):
    """Read feeder scans whose two sides give these names and this number. Returns their saved rows."""
    root = local.library
    columns, (blank,) = read_catalogue(root)
    size = (680, 950) if mini else (750, 1050)
    rows, texts = [], {}
    for index, (front, back, number) in enumerate(faces):
        files = {side + "_file": f"images/{index}-{side}.png" for side in ("front", "back")}
        for side, green, text in (("front", 90, {"player": front}), ("back", 180, {
                "player": back, "card_number": number, "year": "1975", "brand": "TOPPS"})):
            shade = (40 + index, green, 60)
            Image.new("RGB", size, shade).save(root / files[side + "_file"], dpi=(300, 300))
            texts[shade] = text
        rows.append(blank | files | dict(card_id=f"c{index}", dpi="300", capture_source="scanner",
                                         card_size="mini" if mini else "standard"))
    write_catalogue(root, columns, rows)
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "likely_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda front, back, *args: tuple(
        texts[image.convert("RGB").getpixel((0, 0))] for image in (front, back)))
    identify.identify_library(root, workers=1)
    return read_catalogue(root)[1]


@pytest.mark.parametrize("mini", [False, True])
def test_the_list_settles_a_back_that_gives_the_players_full_name(local, monkeypatch, mini):
    """1975 Topps and Topps Mini do so, some with the mother's surname in brackets."""
    root, brand = local.library, "TOPPS MINI" if mini else "TOPPS"
    faces = [("DARRELL EVANS", "DARRELL WAYNE EVANS", "475"), ("BILL PARSONS", "WILLIAM RAYMOND PARSONS", "613"),
             ("Tony Taylor", "ANTONIO NEMESIO TAYLOR (SANCHEZ)", "574"), ("DWIGHT EVANS", "DWIGTH EVANS", "255")]
    names = ["Darrell Evans #475|3", "Bill Parsons #613|3", "Tony Taylor #574|3", "Dwight Evans #255|3"]
    for set_brand, price in (("Topps", "3"), ("Topps Mini", "8")):
        sets.add_set(root, "1975", set_brand, [name.replace("|3", "|" + price) for name in names])
    rows = scanned(local, monkeypatch, *faces, mini=mini)
    prices.price_library(root)
    for refresh in (False, True):
        if refresh:
            assert not sets.check_library(root)
            prices.price_library(root, redo=True)
        for row, (front, back, number) in zip(read_catalogue(root)[1], faces, strict=True):
            assert (row["player"], row["brand"], row["card_number"]) == (front.upper(), brand, number)
            assert row["card_code"] == f"1975-{brand.replace(' ', '')}-{number}-{front.split()[-1].upper()}"
            assert (row["read_front"], row["read_back"]) == (front, back)       # as they were read
            assert not row["read_warning"] and not match_evidence.pair_hold(row)
            assert row["price_ungraded"] == ("8.00" if mini else "3.00") and row["price_binding"] != "review"
    # A second pass that could not read the back adds nothing. Another name or number needs a new answer.
    first = rows[0]
    assert match_evidence.weaker_read(first, first | dict(read_back=""))
    for change in (dict(read_front="DWIGHT EVANS"), dict(read_back="JOE EVANSTON"), dict(read_number="255"),
                   dict(player="DWIGHT EVANS"), dict(card_number="255"), dict(read_listed="")):
        assert match_evidence.pair_hold(first | change)


def test_two_names_that_the_list_does_not_settle_stay_on_hold(local, monkeypatch):
    root = local.library
    sets.add_set(root, "1975", "Topps", [
        "Joe Niekro #595|3", "Phil Niekro #130|3", "Bob Tolan #402|3", "Darrell Evans #475|3", "Dwight Evans #255|3",
        "Willie Montanez #162|3", "Willy Montanez #162|9", "Cubs Team / Jim Marshall #638|3", "Bill Madlock #104|3"])
    rows = scanned(
        local, monkeypatch,
        ("PHIL NIEKRO", "JOSEPH FRANKLIN NIEKRO", "595"),   # the front of one brother, the back of the other
        ("BOBBY TOLAN", "ROBERT TOLAN", "402"),             # the list has neither name
        ("WILLY MONTANEZ", "WILLIE MONTANEZ", "162"),       # ... or has both: two printings, at two prices
        ("EVANS", "DARRELL WAYNE EVANS", "475"),            # no full name on the front
        ("DARRELL EVANS", "DWIGHT EVANS", "475"),           # the back names another card of the set
        ("DARRELL EVANS", "DARRELL WAYNE EVANS", "255"),    # the number is another player's
        ("DARRELL EVANS", "DARRELL WAYNE EVANS", "999"),    # ... or nobody's
        ("JIM MARSHALL", "BILL MADLOCK", "104"), ("JIM MARSHALL", "JAMES MARSHALL", "638"))
    prices.price_library(root)
    assert not sets.check_library(root)
    for row in rows:
        assert row["read_warning"] == match_evidence.DIFFERENT_NAMES
        assert not any(row.get(key) for key in ("card_code", "read_listed", "price_ungraded"))
    assert [{key: value for key, value in row.items() if value} for row in read_catalogue(root)[1]] == [
        {key: value for key, value in row.items() if value} for row in rows]


def test_a_list_that_comes_later_settles_the_names_of_saved_cards(local, monkeypatch):
    root = local.library
    full = ("DARRELL EVANS", "DARRELL WAYNE EVANS", "475")
    rows = scanned(local, monkeypatch, full, full, ("PHIL NIEKRO", "JOSEPH FRANKLIN NIEKRO", "475"))
    assert all(row["read_warning"] == match_evidence.DIFFERENT_NAMES and not row["card_code"] for row in rows)
    # one of them is in the review queue, where nothing may change behind your back
    identity_review.decide(local, dict(card_id="c1", action="later",
                                       version=identity_review.detail(local, "c1")["version"]))
    sets.add_set(root, "1975", "Topps", ["Darrell Evans #475|3"])
    assert sets.check_library(root) == 1
    settled, *others = read_catalogue(root)[1]
    assert (settled["card_code"], settled["player"]) == ("1975-TOPPS-475-EVANS", "DARRELL EVANS")
    assert not match_evidence.pair_hold(settled)
    for row, before in zip(others, rows[1:], strict=True):
        assert {k: v for k, v in row.items() if v} == {k: v for k, v in before.items() if v}


def test_only_the_list_can_say_that_two_names_are_one_player(local):
    """A device can send its reading of both sides, not the answer of the list."""
    _, (row,) = read_catalogue(local.library)
    reading = CARD | dict(read_listed="PETE ROSE", evidence=PROOF | dict(back="PETER EDWARD ROSE"))
    identity_review.decide(local, dict(action="stage", card_id="A", reading=reading, suggestions=[CARD],
                                       version=identity_drafts.version(local.library, row, {})))
    shown = identity_review.detail(local, "A")
    assert shown["check_pair"] and not shown["quick"] and shown["warning"] == match_evidence.DIFFERENT_NAMES


@pytest.mark.parametrize("listed", [True, False])
def test_a_card_that_is_read_later_gets_its_listed_name_as_a_draft(local, monkeypatch, listed):
    """"Read missing" asks the same reader. Without the list the draft asks you to compare the two sides."""
    sets.add_set(local.library, "1975", "Topps", ["Darrell Evans #475|3"] if listed else ["Dwight Evans #255|3"])
    local.await_guide = lambda: None
    local.start = lambda name, work, **kw: work(Job(name, False))
    local.reader_state = lambda **kw: {"reachable": True}
    local.settings = lambda: dict(reader_url="unused", reader_model="unused")
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda *args: (
        dict(player="DARRELL EVANS"), CARD | dict(player="DARRELL WAYNE EVANS", card_number="475")))
    identity_review.read_missing(local, dict(card_id="A"))
    shown = identity_review.detail(local, "A")
    assert shown["check_pair"] is not listed
    evans = CARD | dict(player="DARRELL EVANS", card_number="475")
    confirm = dict(action="confirm", card_id="A", version=shown["version"], fields=evans)
    if not listed:
        with pytest.raises(ApiError, match="both scans belong"):
            identity_review.decide(local, confirm)
        return
    assert {key: shown["candidates"][0][key] for key in evans} == evans
    assert identity_review.decide(local, confirm)["price"] == "3.00"
    (row,) = read_catalogue(local.library)[1]
    assert row["card_code"] == "1975-TOPPS-475-EVANS" and not match_evidence.pair_hold(row)


@pytest.mark.parametrize("name", ["ROSE", "PETE", "BILL"])
@pytest.mark.parametrize("code", ["", "1975-TOPPS-320-ROSE"])
@pytest.mark.parametrize("source", ["reader", "device"])
def test_an_incomplete_or_wrong_ocr_name_never_borrows_a_number_or_surname_quote(name, code, source):
    row = read(player=name, read_source=source, read_front=name, read_back="", card_code=code,
               read_by="Mac" if source == "device" else "")
    guide = [GUIDE, GUIDE | dict(player="BILL ROSE", price_ungraded="1")]
    quote = prices.guide_prices(row, guide)
    assert not quote["price_product"] and not any(quote[key] for key in prices.PRICE_FIELDS)
    exact = row | dict(player="PETE ROSE", read_front="PETE ROSE")
    assert prices.guide_prices(exact, guide)["price_ungraded"] == "30.00"


def dispute(local, row):
    evidence = PROOF | dict(back="BILL BUTLER", sure=False)
    reading = CARD | dict(read_by="Mac", identify_note=match_evidence.DIFFERENT_NAMES, evidence=evidence)
    body = dict(review_only=True, _version=activity.version(row), reading=reading, suggestions=[CARD])
    if duplicates.pending(row):
        body.update(device_review_version=identity_drafts.signature(local.library, row))
    else:
        body.update(version=identity_drafts.version(local.library, row, {}))
    return local.device_read_card(row["card_id"], body, library_key=dashboard.source(local.library)["key"])


def test_mixed_pair_reviews_and_manual_prices_survive_resets_and_confirmations(local, monkeypatch):
    root = local.library
    _, (blank,) = read_catalogue(root)
    proposed = blank | CARD | dict(identify_note="uncertain")
    rows = [
        proposed,
        independent_faces(root, proposed | dict(card_id="B", miscut="review")),
        independent_faces(root, proposed | dict(card_id="C", price_product=prices.BY_HAND,
                                                price_ungraded="7.25", own_grade="6")),
        independent_faces(root, proposed | dict(card_id="D", second_look=duplicates.SECOND_LOOK_WAITING)),
        independent_faces(root, proposed | dict(card_id="E", read_by=identify.BY_HAND,
                                                card_code="1975-TOPPS-320-ROSE")),
    ]
    assert not activity.shared_images(root, rows)
    write_catalogue(root, [], rows)
    prices.price_library(root)
    before = read_catalogue(root)[1]
    assert before[0]["price_ungraded"] == "30.00"
    for row in before[:4]:
        assert dispute(local, row)["check_pair"]
    assert not read_catalogue(root)[1][0]["price_product"]
    local.update_card("B", {"miscut": ""})
    monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: pytest.fail("Disputed scan reread"))
    assert not identify.identify_library(root, workers=1, redo=True, turn_images=False)[0]
    for redo in (False, True):
        assert prices.price_library(root, redo=redo) == (1, 1)
        cards = read_catalogue(root)[1]
        for row in cards[:4]:
            prices.price_row(row, root, redo=redo)
            if row["card_id"] == "C":
                assert row["price_product"] == prices.BY_HAND and row["price_ungraded"] == "7.25"
                assert row["own_grade"] == "6" and not row["price_psa9"]
            else:
                assert not any(row.get(k) for k in prices.PRICE_FIELDS) and not row.get("price_product")
        assert duplicates.pending(cards[3]) and not cards[3].get("card_code")
        assert cards[4]["price_ungraded"] == "30.00"
    for row in cards[:3]:
        saved = identity_drafts.current(root, row, identity_drafts.records(root))
        decision = dict(card_id=row["card_id"], version=identity_drafts.version(root, row, saved),
                        action="confirm", fields=CARD)
        with pytest.raises(ApiError, match="physical card"):
            identity_review.decide(local, decision)
        result = identity_review.decide(local, decision | {"checked_pair": True})
        assert result["price"] == ("7.25" if row["card_id"] == "C" else "30.00")


def replace_guide(root, brand, title):
    (root / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n"
        "1975,TOPPS,320,PETE ROSE,30,base,\n"
        f"1975,{brand},320,{title},700,second,\n")


@pytest.mark.parametrize("no_checklist", [False, True])
@pytest.mark.parametrize("brand,title", [
    ("TOPPS CHROME", "PETE ROSE"), ("TOPPS FOOTBALL", "PETE ROSE"), ("TOPPS CHROME", "PETE ROSE (RED)"),
])
@pytest.mark.usefixtures("csv_mirror")
def test_another_product_in_prices_alone_blocks_a_publisher_only_read(local, no_checklist, brand, title):
    root = local.library
    replace_guide(root, brand, title)
    if no_checklist:
        (root / sets.CHECKLIST_FILE).unlink()
    with pytest.raises(ApiError, match="sport and series"):
        local.device_read_card("A", CARD | dict(evidence=PROOF))
    detail = identity_review.detail(local, "A")
    assert not detail["quick"] and not detail["clue"] and detail["status"] == "review"
    assert not read_catalogue(root)[1][0].get("card_code")
    assert prices.price_library(root, redo=True) == (0, 0)
    # The owner explicitly chooses the base set.
    chosen = identity_review.decide(local, dict(card_id="A", action="confirm", fields=CARD,
                                                version=detail["version"]))
    assert chosen["price"] == "30.00"


@pytest.mark.parametrize("brand,title", [("FLEER", "PETE ROSE"), ("TOPPS CHROME", "RICK ROSE")])
@pytest.mark.usefixtures("csv_mirror")
def test_a_distinct_publisher_or_name_does_not_block_a_unique_price_only_match(local, brand, title):
    root = local.library
    replace_guide(root, brand, title)
    (root / sets.CHECKLIST_FILE).unlink()
    result = local.device_read_card("A", CARD | dict(evidence=PROOF))
    assert result["price_ungraded"] == "30.00"
    assert prices.price_library(root, redo=True) == (1, 1)


@pytest.mark.usefixtures("csv_mirror")
def test_a_new_price_only_collision_disables_quick_and_bulk_pricing(local):
    root = local.library
    _, (blank,) = read_catalogue(root)
    automatic = independent_faces(root, blank | read() | dict(card_id="B"))
    write_catalogue(root, [], [blank, automatic])
    identity_review.decide(local, dict(action="stage", card_id="A", reading=CARD | dict(evidence=PROOF),
                                       suggestions=[CARD], version=identity_drafts.version(root, blank, {})))
    assert identity_review.detail(local, "A")["quick"] == CARD
    assert prices.price_library(root, redo=True) == (1, 1)
    replace_guide(root, "TOPPS CHROME", "PETE ROSE")
    detail = identity_review.detail(local, "A")
    assert not detail["quick"] and detail["status"] == "review"
    assert prices.price_library(root, redo=True) == (1, 0)
    row = read_catalogue(root)[1][1]
    assert not row.get("price_product") and "series" in row["price_note"]


@pytest.mark.parametrize("disagrees", ["RICK ROSE", "PETE ROSE JR", "BILL BUTLER"])
@pytest.mark.usefixtures("csv_mirror")
def test_a_checklist_disagreement_cannot_be_resolved_by_a_stale_price(local, disagrees):
    root = local.library
    _, (blank,) = read_catalogue(root)
    (root / sets.CHECKLIST_FILE).write_text("year,brand,card_number,player\n1975,TOPPS,320," + disagrees + "\n")
    with pytest.raises(ApiError, match="printed name"):
        local.device_read_card("A", CARD | dict(evidence=PROOF))
    assert not read_catalogue(root)[1][0].get("card_code")
    # A previously saved quote also fails on single and bulk refresh.
    before = independent_faces(root, blank | read() | dict(card_id="B", price_product="price guide",
                                                           price_ungraded="30.00"))
    write_catalogue(root, [], [blank, before])
    single = before.copy()
    prices.price_row(single, root, redo=True)
    assert not single.get("price_product")
    assert prices.price_library(root, redo=True) == (1, 0)
    assert not read_catalogue(root)[1][1].get("price_ungraded")


def test_new_suggestions_do_not_hide_the_original_opposing_name(local):
    root = local.library
    _, (blank,) = read_catalogue(root)
    dispute(local, blank)
    before = identity_review.detail(local, "A")
    assert "Back name · Bill Butler" in before["facts"]
    identity_review.decide(local, dict(action="stage", card_id="A", reading=CARD | dict(evidence=PROOF),
                                       suggestions=[CARD], version=before["version"]))
    after = identity_review.detail(local, "A")
    assert after["check_pair"] and not after["quick"] and after["facts"] == before["facts"]


@pytest.mark.parametrize("number", ["320", "321"])
def test_the_name_alone_cannot_choose_between_two_numbers_on_a_paired_scan(local, number):
    root = local.library
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|30|999", "Pete Rose #321|190|7000"], "fixture")
    selected = CARD | dict(card_number=number)
    with pytest.raises(ApiError):
        local.device_read_card("A", selected | dict(evidence=PROOF | dict(number="", sure=False)))
    assert not read_catalogue(root)[1][0].get("card_code")
    assert prices.price_library(root, redo=True) == (0, 0)
    item = identity_review.detail(local, "A")
    assert item["check_pair"] and not item["quick"]
    result = identity_review.decide(local, dict(action="confirm", card_id="A", fields=selected,
                                                checked_pair=True, version=item["version"]))
    assert result["price"] == ("30.00" if number == "320" else "190.00")


def test_unpriced_review_does_not_write_an_empty_ladder_or_create_a_second_undo_item(local):
    root = local.library
    before = read_catalogue(root)
    dispute(local, before[1][0])
    edits = activity.recent(root)["edits"]
    assert prices.price_library(root, redo=True) == (0, 0)
    assert activity.recent(root)["edits"] == edits
    assert read_catalogue(root) == before


@pytest.mark.parametrize("route", ["stage", "device", "reader", "review", "product"])
@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_dispute_and_its_old_quote_change_together_in_one_undo(local, monkeypatch, route, manual):
    root = local.library
    _, (blank,) = read_catalogue(root)
    row = blank | CARD | dict(identify_note="uncertain")
    if manual:
        row.update(price_product=prices.BY_HAND, price_ungraded="7.25")
    write_catalogue(root, [], [row])
    prices.price_library(root)
    _, (before,) = read_catalogue(root)
    assert before["price_ungraded"] == ("7.25" if manual else "30.00")
    previous = activity.recent(root)["edits"]
    conflict = CARD | dict(evidence=PROOF | dict(back="BILL BUTLER"))
    if route == "device":
        with pytest.raises(ApiError, match="different names"):
            local.device_read_card("A", conflict)
    elif route == "product":
        replace_guide(root, "TOPPS CHROME", "PETE ROSE")
        with pytest.raises(ApiError, match="sport and series"):
            local.device_read_card("A", CARD | dict(evidence=PROOF))
    elif route == "stage":
        result = identity_review.decide(local, dict(action="stage", card_id="A", reading=conflict,
                                                    version=identity_drafts.version(root, before, {})))
        assert not result["confirmed"]
    elif route == "reader":
        local.await_guide = lambda: None
        local.start = lambda name, work, **kw: work(Job(name, False))
        local.reader_state = lambda **kw: {"reachable": True}
        local.settings = lambda: dict(reader_url="unused", reader_model="unused")
        monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
        monkeypatch.setattr(identify, "read_card", lambda *args: (
            dict(player="PETE ROSE"), CARD | dict(player="BILL BUTLER")))
        identity_review.read_missing(local, dict(card_id="A"))
    else:
        dispute(local, before)
    _, (now,) = read_catalogue(root)
    assert now["price_ungraded"] == ("7.25" if manual else "")
    assert not now.get("price_psa9")
    assert prices.price_library(root, redo=True) == (0, 0)
    edits = activity.recent(root)
    assert edits["edits"] == previous + 1
    assert read_catalogue(root)[1] == [now]
    activity.undo(local, {"id": edits["items"][0]["id"]})
    assert read_catalogue(root)[1] == [before]
    assert not identity_drafts.records(root)


@pytest.mark.parametrize(("listed", "size", "expected"), [
    ("TOPPS", "photo", ""), ("TOPPS", "mixed", ""), ("TOPPS", "mini", ""), ("TOPPS", "standard", "30.00"),
    ("TOPPS MINI", "standard", ""), ("TOPPS MINI", "mini", "700.00"), ("", "photo", ""), ("", "mini", ""),
])
@pytest.mark.usefixtures("csv_mirror")
def test_price_only_size_alternative_can_veto_but_not_confirm_a_printing(local, listed, size, expected):
    root = local.library
    replace_guide(root, "TOPPS MINI", "PETE ROSE")
    (root / sets.CHECKLIST_FILE).write_text("year,brand,card_number,player\n" +
                                           (f"1975,{listed},320,PETE ROSE\n" if listed else ""))
    for side, filename in FILES.items():
        mini = size == "mini" or (size == "mixed" and side == "back_file")
        color = "red" if side == "front_file" else "blue"
        Image.new("RGB", (680, 950) if mini else (750, 1050), color).save(root / filename, dpi=(300, 300))
    columns, (row,) = read_catalogue(root)
    row.update(dpi="300", capture_source="photo" if size == "photo" else "scanner",
               card_size=size if size in {"standard", "mini"} else "")
    write_catalogue(root, columns, [row])
    reading = CARD | dict(evidence=PROOF)
    if expected:
        assert local.device_read_card("A", reading)["price_ungraded"] == expected
    else:
        with pytest.raises(ApiError, match="size"):
            local.device_read_card("A", reading)
        detail = identity_review.detail(local, "A")
        assert not detail["quick"] and detail.get("pair_hint") != activity.SHARED_SCAN
    columns, rows = read_catalogue(root)
    sets.check_rows(rows, sets.load_checklist(root), library=root)
    write_catalogue(root, columns, rows)
    prices.price_library(root, redo=True)
    saved = read_catalogue(root)[1][0]
    assert bool(saved.get("card_code")) == bool(expected) and (saved.get("price_ungraded") or "") == expected


@pytest.mark.parametrize("new_brand", ["TOPPS MINI", "TOPPS CHROME"])
@pytest.mark.parametrize("evidence", [PROOF, PROOF | dict(number="", sure=False), {}])
@pytest.mark.usefixtures("csv_mirror")
def test_repeat_cannot_keep_an_old_quote_after_a_price_only_collision(local, new_brand, evidence):
    root = local.library
    assert local.device_read_card("A", CARD | dict(evidence=PROOF))["price_ungraded"] == "30.00"
    replace_guide(root, new_brand, "PETE ROSE")
    for _ in range(2):
        try:
            local.device_read_card("A", CARD | dict(evidence=evidence))
        except ApiError as error:
            assert error.status == 409
        saved = read_catalogue(root)[1][0]
        assert not saved.get("price_product") and not any(saved.get(k) for k in prices.PRICE_FIELDS)
    assert prices.price_library(root, redo=True) == (1, 0)
    local.update_card("A", CARD)
    assert read_catalogue(root)[1][0]["price_ungraded"] == "30.00"


def test_size_twins_with_different_checklist_spellings_still_need_measurements(local):
    root = local.library
    sets.add_set(root, "1975", "Topps", ["David Chalk #64|3"], "base")
    sets.add_set(root, "1975", "Topps Mini", ["Dave Chalk #64|15"], "mini")
    card = CARD | dict(card_number="64", player="DAVID CHALK")
    reading = card | dict(evidence=PROOF | dict(number="64", front=card["player"], back=card["player"]))
    _, (blank,) = read_catalogue(root)
    write_catalogue(root, [], [blank, independent_faces(root, blank | dict(card_id="B"))])
    identity_review.decide(local, dict(action="stage", card_id="A", reading=reading, suggestions=[card],
                                       version=identity_drafts.version(root, blank, {})))
    detail = identity_review.detail(local, "A")
    assert not detail["quick"] and detail.get("pair_hint") != activity.SHARED_SCAN
    with pytest.raises(ApiError, match="size"):
        local.device_read_card("B", reading)
    assert prices.price_library(root, redo=True) == (0, 0)


def test_size_alternatives_for_a_different_player_do_not_block_the_right_sport(local):
    root = local.library
    sets.add_set(root, "1975", "Topps Mini", ["Pete Rose #320|700"], "mini")
    sets.add_set(root, "1975", "Topps Football", ["Jim Smith #320|4"], "football")
    reading = CARD | dict(player="JIM SMITH", evidence=PROOF | dict(front="JIM SMITH", back="JIM SMITH"))
    result = local.device_read_card("A", reading)
    assert result["brand"] == "TOPPS FOOTBALL" and result["price_ungraded"] == "4.00"


@pytest.mark.parametrize(("edition", "measured", "saved", "expected"), [
    ("TOPPS", "mini", "mini", False),
    ("TOPPS", "mini", "", False),
    ("TOPPS MINI", "standard", "standard", False),
    ("TOPPS MINI", "standard", "", False),
    ("TOPPS", "mixed", "", False),
    ("TOPPS", "mixed", "standard", False),
    ("TOPPS MINI", "mixed", "mini", False),
    ("TOPPS", "mini", "standard", False),
    ("TOPPS MINI", "standard", "mini", False),
    ("TOPPS", "standard", "standard", True),
    ("TOPPS MINI", "mini", "mini", True),
])
@pytest.mark.usefixtures("csv_mirror")
def test_an_incomplete_guide_cannot_overrule_an_independently_measured_size(local, edition, measured, saved, expected):
    root = local.library
    card = CARD | dict(brand=edition)
    (root / sets.CHECKLIST_FILE).write_text(f"year,brand,card_number,player\n1975,{edition},320,PETE ROSE\n")
    (root / prices.GUIDE_FILE).write_text(
        f"year,brand,card_number,player,price_ungraded,source,as_of\n1975,{edition},320,PETE ROSE,30,fixture,\n")
    for side, filename in FILES.items():
        mini = measured == "mini" or (measured == "mixed" and side == "back_file")
        color = "red" if side == "front_file" else "blue"
        Image.new("RGB", (680, 950) if mini else (750, 1050), color).save(root / filename, dpi=(300, 300))
    columns, (blank,) = read_catalogue(root)
    blank.update(capture_source="scanner", dpi="300", card_size=saved)
    code = identify.card_code(*(card[field] for field in identify.CODE_FIELDS))
    prior_base = blank | read(brand=edition, card_code=code) | dict(price_product="price guide", price_ungraded="30.00")
    prior = independent_faces(root, prior_base | dict(card_id="B"))
    owner = independent_faces(root, prior_base | dict(card_id="C", price_product=prices.BY_HAND, price_ungraded="7.25"))
    write_catalogue(root, columns, [blank, prior, owner])
    if expected:
        assert local.device_read_card("A", card | dict(evidence=PROOF))["price_ungraded"] == "30.00"
    else:
        with pytest.raises(ApiError, match="size|measurements"):
            local.device_read_card("A", card | dict(evidence=PROOF))
    single = prior.copy()
    prices.price_row(single, root, redo=True)
    assert bool(single.get("price_ungraded")) == expected
    prices.price_library(root)
    columns, rows = read_catalogue(root)
    assert bool(rows[1].get("price_ungraded")) == expected
    sets.check_rows(rows, sets.load_checklist(root), library=root)
    write_catalogue(root, columns, rows)
    prices.price_library(root)
    a, b, c = read_catalogue(root)[1]
    for row in (a, b):
        assert bool(row.get("card_code")) == bool(row.get("price_ungraded")) == expected
    assert c["price_product"] == prices.BY_HAND and c["price_ungraded"] == "7.25"


@pytest.mark.parametrize("method", ["device", "reader"])
@pytest.mark.usefixtures("csv_mirror")
def test_measured_mini_can_use_its_own_checklist_without_a_standard_listing(local, monkeypatch, method):
    root = local.library
    (root / sets.CHECKLIST_FILE).write_text("year,brand,card_number,player\n1975,TOPPS MINI,320,PETE ROSE\n")
    (root / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n1975,TOPPS MINI,320,PETE ROSE,700,mini,\n")
    for filename, color in zip(FILES.values(), ("red", "blue"), strict=True):
        Image.new("RGB", (680, 950), color).save(root / filename, dpi=(300, 300))
    columns, (row,) = read_catalogue(root)
    row.update(dpi="300", capture_source="scanner", card_size="mini")
    write_catalogue(root, columns, [row])
    if method == "reader":
        monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
        monkeypatch.setattr(identify, "read_card", lambda *args: (dict(player=CARD["player"]), CARD))
        identify.identify_library(root, workers=1, turn_images=False)
        prices.price_library(root)
    else:
        local.device_read_card("A", CARD | dict(evidence=PROOF))
    stored = read_catalogue(root)[1][0]
    assert stored["brand"] == "TOPPS MINI" and stored["price_ungraded"] == "700.00"


def test_explicit_mini_cannot_select_an_unlisted_edition_on_a_measured_standard_pair(local):
    root = local.library
    for filename, color in zip(FILES.values(), ("red", "blue"), strict=True):
        Image.new("RGB", (750, 1050), color).save(root / filename, dpi=(300, 300))
    columns, (row,) = read_catalogue(root)
    row.update(dpi="300", capture_source="scanner", card_size="standard")
    write_catalogue(root, columns, [row])
    with pytest.raises(ApiError, match="size"):
        local.device_read_card("A", CARD | dict(brand="TOPPS MINI", evidence=PROOF))
    stored = read_catalogue(root)[1][0]
    assert not stored.get("card_code") and not stored.get("price_product")
    detail = identity_review.detail(local, "A")
    assert not detail["quick"] and detail.get("pair_hint") != activity.SHARED_SCAN
