"""A device may ask to undo a decision, never supply the replacement state or paths."""

import contextlib
import json
import threading

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    backup,
    capture,
    catalogue,
    grader,
    identity_drafts,
    identity_review,
    measurement_review,
    pricedb,
    prices,
    rescan_center,
    scan_backing,
    sets,
    storage,
)
from independent_faces import linked_reading

CARD = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE")
A, B, C = (f"box-{i:04d}" for i in (1, 2, 3))


@pytest.fixture
def library(tmp_path, monkeypatch):
    def refuse(*a, **kw):
        pytest.fail("scanner called")

    monkeypatch.setattr(capture, "scan_pages", refuse)
    monkeypatch.setattr(capture, "list_scanners", refuse)
    monkeypatch.setattr(app, "measured_row", lambda *_: dict(centering_worst="52", condition_grade="7",
                                                            corners_seen="4", back_corners_seen="4"))
    root = tmp_path / "library"
    (root / "images/box").mkdir(parents=True)
    sets.add_set(root, "1975", "Topps", ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    rows = []
    for i, cid in enumerate((A, B, C), 1):
        row = dict(card_id=cid, batch="box", position=str(i), scanned_at="today", status="ok", own_grade="6")
        for side in ("front", "back"):
            name = f"images/box/{cid}_{side}.jpg"
            image = Image.new("RGB", (150, 210), (120 * (side == "front"), i * 70, 140))
            image.paste("black", (5, 10, 100, 80))
            image.save(root / name)
            row[side + "_file"] = name
        rows.append(row)
    rows[0].update(CARD, card_code="1975-TOPPS-320-ROSE", price_ungraded="2.50", read_by="hand")
    rows[1].update(player="UNKNOWN", price_ungraded="9.95", price_product="old", identify_note="check")
    app.write_catalogue(root, [], rows)
    return app.CardApp(root)


def read(api):
    return {r["card_id"]: activity._sparse(r) for r in app.read_catalogue(api.library)[1]}


def latest(api):
    return activity.history(api.library)["items"][0]


def undo(api, event):
    return activity.undo(api, {"id": event["id"]})


def stage(api, cid=B):
    item = identity_review.detail(api, cid)
    return identity_review.decide(api, dict(action="stage", card_id=cid, version=item["version"], reading=CARD,
                                             suggestions=[CARD]))


def test_confirmation_restores_draft_price_links_and_unrelated_changes(library):
    api = library
    stage(api)
    original, draft = read(api), identity_drafts.records(api.library)
    item = identity_review.detail(api, B)
    res = identity_review.decide(api, dict(action="confirm", card_id=B, version=item["version"], fields=CARD))
    event = activity.detail(api.library, res["activity_id"])
    assert res["price"] == "2.50" and event["can_undo"]
    assert read(api)[B]["same_as"] == A
    fields = {c["field"]: (c["before"], c["after"]) for c in event["cards"][0]["changes"]}
    assert fields["player"] == ("UNKNOWN", "PETE ROSE") and fields["price_ungraded"] == ("9.95", "2.50")
    assert fields["review"] == ("Suggested", "Confirmed") and "expected" not in json.dumps(event)
    other = app.CardApp(api.library)
    other.update_card(C, {"note": "another device"})
    restored = undo(other, event)
    assert read(api) == original | {C: original[C] | {"note": "another device"}}
    assert identity_drafts.records(api.library) == draft
    assert not activity.detail(api.library, event["id"])["can_undo"]
    inverse = activity.detail(api.library, restored["id"])
    assert inverse["kind"] == "undo" and not inverse["can_undo"]
    assert inverse["cards"][0]["changes"][0]["after"] == "UNKNOWN"
    with pytest.raises(app.ApiError):
        undo(api, event)


def test_edit_versions_stale_history_and_undo_stack(library):
    api = library
    before = read(api)
    version = activity.version(before[A])
    priced = api.update_card(A, {"price_ungraded": "9.00", "_version": version})
    assert priced["price_product"] == prices.BY_HAND
    edit = latest(api)
    with pytest.raises(app.ApiError, match="another device"):
        api.update_card(A, {"note": "stale", "_version": version})
    with pytest.raises(app.ApiError, match="another device"):
        api.delete_card(A, version)
    other = app.CardApp(api.library)
    other.update_card(A, {"note": "elsewhere"})
    newest = latest(other)
    with pytest.raises(app.ApiError) as error:
        undo(api, edit)
    assert error.value.status == 409 and read(api)[A]["note"] == "elsewhere"
    assert not activity.detail(api.library, edit["id"])["can_undo"]
    undo(api, newest)
    undo(api, edit)
    assert read(api) == before


@pytest.mark.parametrize("kind", ["photo", "csv", "review", "related"])
def test_untracked_change_stops_undo(library, kind):
    api = library
    api.update_card(A, {"player": "Sam Jones"})
    edit = latest(api)
    columns, rows = app.read_catalogue(api.library)
    if kind == "photo":
        (api.library / rows[0]["front_file"]).write_bytes(b"updated")
    elif kind == "review":
        catalogue.commit_review(api.library, lambda db: measurement_review.save_record(db, A, {"pulled": True}))
    else:
        if kind == "csv":
            rows[0].update(price_psa9="19")
        else:
            rows[1].update(same_as=A, duplicate="rescan")
        app.write_catalogue(api.library, columns, rows)
    with pytest.raises(app.ApiError, match="changed"):
        undo(api, edit)
    assert read(api)[A]["player"] == "SAM JONES"


def graded_by_itself(api, cid, grade="8"):
    """What the pipeline saves when the AI grader gets to a card: nobody did that."""
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == cid).update(dict.fromkeys(grader.AI_GRADE_COLUMNS, grade))
    app.write_catalogue(api.library, columns, rows)


def test_an_ai_grade_that_came_by_itself_does_not_stop_undo(library):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[1].update(CARD, card_code=rows[0]["card_code"], same_as=A, duplicate="rescan")
    app.write_catalogue(api.library, columns, rows)
    before = read(api)
    picture = (api.library / before[C]["front_file"]).read_bytes()
    api.rotate_card(C, "front", 180)
    turned = latest(api)
    api.delete_card(A)
    deleted = latest(api)
    for cid in (B, C):   # a scan that is a card of its own now, and one whose picture was turned
        graded_by_itself(api, cid)
    assert activity.detail(api.library, turned["id"])["can_undo"]
    undo(api, turned)
    assert (api.library / before[C]["front_file"]).read_bytes() == picture
    assert read(api)[C] == before[C]   # the grade was one of the turned picture
    assert undo(api, deleted)["restored"]
    after = read(api)
    assert after[A] == before[A] and (after[B]["same_as"], after[B]["duplicate"]) == (A, "rescan")


def test_the_ai_grade_of_a_turned_picture_goes_with_it_when_no_measurement_changed(library):
    api = library
    api.rotate_card(C, "front", 90)   # (measured now: the next turn measures the same)
    before = read(api)
    api.rotate_card(C, "front", 90)
    graded_by_itself(api, C)
    undo(api, latest(api))
    assert read(api) == before


def test_an_ai_estimate_and_the_entries_of_earlier_versions_can_be_undone(library, monkeypatch):
    api = library
    graded_by_itself(api, A)
    before = read(api)
    guard = activity._guard
    with monkeypatch.context() as earlier:   # they counted the AI grade as well
        earlier.setattr(activity, "_guard", lambda *args: guard(*args, whole=True))
        api.update_card(A, {"note": "from grandpa"})
    undo(api, latest(api))
    assert read(api) == before
    # an estimate that was asked for is taken back itself, but not one that has replaced it
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(ai_grade="9", ai_expected="8.90")
    activity.commit(api.library, "Saved AI estimate", (columns, rows), focus=A)
    estimate = latest(api)
    graded_by_itself(api, A, "4")
    with pytest.raises(app.ApiError):
        undo(api, estimate)
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(dict.fromkeys(grader.AI_GRADE_COLUMNS, "8"), ai_grade="9", ai_expected="8.90")
    app.write_catalogue(api.library, columns, rows)
    undo(api, estimate)
    assert read(api) == before


def priced_before(api, **values):
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(values, priced_at="2026-01-01")
    app.write_catalogue(api.library, columns, rows)
    return read(api)


def test_looking_the_prices_up_again_does_not_stop_undo(library):
    api = library
    before = priced_before(api, price_ungraded="2.40")
    api.update_card(A, {"note": "from grandpa"})
    note = latest(api)
    prices.price_library(api.library)
    refresh = latest(api)
    assert refresh["kind"] == "prices" and read(api)[A]["price_ungraded"] == "2.50"
    assert activity.detail(api.library, note["id"])["can_undo"]
    undo(api, note)
    assert "note" not in read(api)[A] and read(api)[A]["price_ungraded"] == "2.50"
    undo(api, refresh)
    assert read(api) == before
    # of two look-ups the later one goes first
    looked_up = []
    for price in ("15.00", "16.00"):
        priced_before(api, price_ungraded=price)
        prices.price_library(api.library)
        looked_up.append(latest(api))
    assert not activity.detail(api.library, looked_up[0]["id"])["can_undo"]
    with pytest.raises(app.ApiError):
        undo(api, looked_up[0])


@pytest.mark.usefixtures("csv_mirror")
def test_the_prices_of_a_correction_that_is_undone_go_with_it(library):
    api = library
    before = priced_before(api, price_ungraded="2.40")
    api.update_card(A, {"player": "HANK AARON", "card_number": "1"})
    correction = latest(api)
    guide = api.library / "price_guide.csv"
    guide.write_text(guide.read_text().replace("5.00", "6.00").replace("8.00", "88.00"))
    prices.price_library(api.library)   # the next day
    looked_up = read(api)[A]
    assert latest(api)["kind"] == "prices" and looked_up["price_ungraded"] == "6.00" and "88.00" in looked_up.values()
    undo(api, correction)
    assert read(api)[A] == before[A]


def finish(api):
    for _ in range(400):
        if api.job.state != "running":
            break
        threading.Event().wait(0.05)
    assert api.job.state == "done", api.job.log


def undo_what_is_offered(api):
    while offered := [event for event in activity.history(api.library)["items"] if event["can_undo"]]:
        undo(api, offered[0])


def test_a_price_that_was_undone_under_a_refresh_does_not_return(library):
    api = library
    before = priced_before(api, price_ungraded="2.40")
    api.update_card(A, {"note": "from grandpa"})
    api.update_card(A, {"price_ungraded": "1250"})   # a slip for 12.50
    typed = latest(api)
    prices.price_library(api.library, redo=True)
    undo(api, typed)
    undo_what_is_offered(api)
    assert read(api) == before


@pytest.mark.usefixtures("csv_mirror")
def test_a_refresh_keeps_the_cards_whose_prices_were_not_undone(library):
    api = library
    sets.add_set(api.library, "1977", "Topps", ["Johnny Bench #70|4.00|9|20"], "test")
    columns, rows = app.read_catalogue(api.library)
    rows[1].update(year="1977", brand="TOPPS", card_number="70", player="JOHNNY BENCH", identify_note="",
                   card_code="1977-TOPPS-70-BENCH", price_ungraded="3.80")
    app.write_catalogue(api.library, columns, rows)
    before = priced_before(api, price_ungraded="2.40")
    api.update_card(A, {"player": "HANK AARON", "card_number": "1"})
    correction = latest(api)
    guide = api.library / "price_guide.csv"
    guide.write_text(guide.read_text().replace("5.00", "6.00"))
    prices.price_library(api.library)
    refresh = latest(api)
    assert (refresh["kind"], refresh["count"], refresh["player"]) == ("prices", 2, "HANK AARON")
    undo(api, correction)
    left = next(event for event in activity.history(api.library)["items"] if event["id"] == refresh["id"])
    assert (left["count"], left["card_id"], left["player"], left["can_undo"]) == (1, B, "JOHNNY BENCH", True)
    assert [c["card_id"] for c in activity.detail(api.library, refresh["id"])["cards"]] == [B]
    assert not any(event["id"] == refresh["id"] for event in activity.history(api.library, card_id=A)["items"])
    undo(api, refresh)
    assert read(api) == before


def test_prices_that_were_fetched_are_one_entry_and_no_edit(library, monkeypatch):
    api = library
    names = "ADAMS BROCK CAREW DARK EVANS FOSTER GARVEY HISLE IRVIN JONES KUBEK LOPES".split()
    columns, rows = app.read_catalogue(api.library)
    app.write_catalogue(api.library, columns, rows + [
        dict(card_id=f"more-{i:04d}", batch="more", position=str(i), status="ok", year="1977", brand="TOPPS",
             card_number=str(i), player=f"JOE {name}", card_code=f"1977-TOPPS-{i}-{name}")
        for i, name in enumerate(names, 401)])
    api.update_card(A, {"price_ungraded": "12.50"})
    api.update_card(C, {"note": "from grandpa"})
    note, before = latest(api), read(api)
    in_between = []

    def fetch(query, token):
        number = query.rpartition("#")[2]
        if number == "412" and in_between:
            in_between.pop()()
        name = "Pete Rose" if number == "320" else "Joe " + names[int(number) - 401].title()
        return {"status": "success", "console-name": f"Baseball Cards {query[:4]} Topps",
                "product-name": f"{name} #{number}", "loose-price": 300, "graded-price": 2500}

    monkeypatch.setattr(pricedb, "fetch_product", fetch)
    monkeypatch.setattr(pricedb, "SECONDS_BETWEEN_CALLS", 0)
    assert len(names) + 1 > pricedb.API_SAVE_EVERY   # it is saved in two parts
    api.fetch_prices_api({"token": "t", "redo": True})
    finish(api)
    fetched = latest(api)
    assert (fetched["kind"], fetched["count"], fetched["title"]) == ("prices", 13, "Updated prices")
    assert read(api)[A]["price_ungraded"] == read(api)["more-0412"]["price_ungraded"] == "3.00"
    assert len(activity.detail(api.library, fetched["id"])["cards"]) == 13
    for cid in (A, "more-0401", "more-0412"):
        assert activity.history(api.library, card_id=cid)["items"][0]["id"] == fetched["id"]
    undo(api, note)   # nobody edited that card since
    assert "note" not in read(api)[C]
    undo(api, fetched)
    assert read(api) == before | {C: {k: v for k, v in before[C].items() if k != "note"}}
    # what is done while they are fetched stands between the two parts
    in_between.append(lambda: api.update_card("more-0401", {"note": "bought twice"}))
    api.fetch_prices_api({"token": "t", "redo": True})
    finish(api)
    first, edit, last = activity.history(api.library)["items"][2::-1]
    assert (first["count"], edit["title"], last["count"]) == (10, "Edited card", 3)
    for event in (edit, first, last):
        undo(api, event)
    assert read(api) == before | {C: {k: v for k, v in before[C].items() if k != "note"}}


def test_the_mark_of_a_well_known_player_does_not_stop_undo(library):
    api = library
    sets.add_set(api.library, "1984", "Topps", ["Don Mattingly #8|12|55|400"], "test")
    columns, rows = app.read_catalogue(api.library)
    rows[2].update(year="1984", brand="TOPPS", card_number="8", player="DON MATTINGLY",
                   card_code="1984-TOPPS-8-MATTINGLY")
    app.write_catalogue(api.library, columns, rows)
    api.prices({})
    finish(api)
    before = read(api)[C]
    assert before["alert"] == "well-known player: check what this card sells for"
    api.update_card(C, {"own_grade": "9"})
    typed = latest(api)
    api.prices({})
    finish(api)
    assert "alert" not in read(api)[C]   # its price is known now
    undo(api, typed)
    assert read(api)[C]["own_grade"] == before["own_grade"]


def _linked_measurement(library, monkeypatch, *, bound):
    api = library
    corners = "|".join(f"{side} {place} corner" for side in ("front", "back")
                       for place in ("top-left", "top-right", "bottom-left", "bottom-right"))
    monkeypatch.setattr(app, "measured_row", lambda *args: linked_reading(dict(
        centering_worst="52", condition_grade="8", corners_seen="4", back_corners_seen="4", measured_sites=corners,
        feed_edge_ceilings="[]"), *args))
    columns, rows = app.read_catalogue(api.library)
    for row in rows[:2]:
        row.update(CARD, card_code=rows[0]["card_code"], corners_seen="2", back_corners_seen="2",
                   condition_grade="6", scan_grade="6", feed_edge_ceilings="[]", centering_worst="53")
        # A reversible linked measurement starts from two verified individual readings.
        if bound:
            media = scan_backing.MEASURE_MEDIA
            row[media] = grader.measurement_key(api.library, row)
            assert row[media] and grader.measurement_binding(api.library, row) == (row[media], False)
    rows[1].update(same_as=A)
    app.write_catalogue(api.library, columns, rows)
    before = read(api)
    api.update_card(B, {"duplicate": "rescan"})
    link = latest(api)
    run = measurement_review.history(api.library)["runs"][0]
    return before, link, run


def test_linking_does_not_authorize_replacing_two_unverified_individual_readings(library, monkeypatch):
    api = library
    before, link, run = _linked_measurement(api, monkeypatch, bound=False)
    assert link["kind"] == "link" and run["protected"] == 1 and run["pending"] == 0
    linked = read(api)
    with pytest.raises(app.ApiError, match="protected") as error:
        measurement_review.decide(api, {"run_id": run["id"], "action": "apply", "card_ids": [A]})
    assert error.value.status == 409 and read(api) == linked
    undo(api, link)
    assert read(api) == before


def test_a_rescan_link_can_be_undone_once_its_measurement_was(library, monkeypatch):
    api = library
    before, link, run = _linked_measurement(api, monkeypatch, bound=True)
    assert link["kind"] == "link" and run["pending"] == 1
    for action in ("apply", "undo"):
        measurement_review.decide(api, {"run_id": run["id"], "action": action, "card_ids": [A]})
    assert activity.detail(api.library, link["id"])["can_undo"]
    undo(api, link)
    assert read(api) == before
    assert measurement_review.history(api.library, run["id"])["undone"] == 1


def test_what_was_decided_on_a_later_scan_goes_on_with_the_card(library):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(own_grade="")
    rows[1].update(CARD, card_code=rows[0]["card_code"], same_as=A, identify_note="")
    app.write_catalogue(api.library, columns, rows)
    api.update_card(B, {"own_grade": "9", "value": "50", "triage": "submit", "kept_apart": "yes"})
    state = api.state()
    picked = dict(library_key=state["home"]["source"]["key"], card_ids=[B],
                  _versions={c["card_id"]: c["edit_version"] for c in state["cards"] if c["card_id"] == B})
    storage.move(api, picked | {"location": {"box": "Keepers", "row": "1", "slot": "3"}})
    before = read(api)
    api.update_card(B, {"duplicate": "rescan"})
    after = read(api)
    decided = {"own_grade": "9", "value": "50.00", "triage": "submit", "kept_apart": "yes", "storage_box": "Keepers",
               "storage_row": "1", "storage_slot": "3"}
    assert after[A].items() >= decided.items() and not decided.keys() & after[B].keys()
    cards = activity.detail(api.library, latest(api)["id"])["cards"]
    shown = {change["field"] for card in cards for change in card["changes"]}
    assert shown > {*decided, "duplicate"}
    # (a note that the app makes for itself)
    assert "rescan_moved" not in shown and not any("rescan_moved" in card for card in api.state()["cards"])
    undo(api, latest(api))
    assert read(api) == before
    # what the card has already stays
    api.update_card(A, {"value": "20"})
    api.update_card(B, {"duplicate": "rescan"})
    after = read(api)
    assert (after[A]["value"], after[B]["value"], after[A]["own_grade"]) == ("20.00", "50.00", "9")


def chosen(api, *ids):
    state = api.state()
    return dict(library_key=state["home"]["source"]["key"], card_ids=list(ids),
                _versions={c["card_id"]: c["edit_version"] for c in state["cards"] if c["card_id"] in ids})


def separate(api, cid):
    rescan_center.resolve(api, {"card_id": cid, "decision": "separate", "stamp": read(api)[cid]["scanned_at"]})


@pytest.mark.parametrize("ends", ["undo on its page", "another copy", "another copy, of several", "it is another card",
                                  "the first one is another card"])
def test_what_was_decided_on_a_later_scan_returns_when_the_link_ends(library, ends):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(own_grade="")
    rows[1].update(CARD, card_code=rows[0]["card_code"], same_as=A, identify_note="")
    app.write_catalogue(api.library, columns, rows)
    api.update_card(B, {"own_grade": "9", "value": "50", "triage": "submit"})
    storage.move(api, chosen(api, B) | {"location": {"box": "Keepers", "row": "1", "slot": "3"}})
    fields = ("own_grade", "value", "triage", "kept_apart", *storage.COLUMNS)

    def decided():
        return {cid: {field: row[field] for field in fields if row.get(field)} for cid, row in read(api).items()}

    before = decided()
    api.update_card(B, {"duplicate": "rescan"})
    assert decided()[A] == before[B] and not decided()[B]
    # what the card was given since then stays where it is
    api.update_card(A, {"value": "60", "kept_apart": "yes"})
    if ends == "undo on its page":
        api.update_card(B, {"duplicate": ""})
    elif ends == "another copy":
        api.update_card(B, {"duplicate": "copy"})
    elif ends == "another copy, of several":
        api.confirm_duplicates(chosen(api, B) | {"duplicate": "copy"})
    else:
        api.update_card(B if ends == "it is another card" else A, {"card_number": "2", "player": "ROBIN YOUNT"})
        separate(api, B)
    assert decided() == before | {A: {"value": "60.00", "kept_apart": "yes"}}
    assert not read(api)[B].get("rescan_moved")


def test_a_card_keeps_what_was_decided_on_it_while_its_second_scan_is_in_question(library):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(own_grade="")
    rows[1].update(CARD, card_code=rows[0]["card_code"], same_as=A, identify_note="")
    app.write_catalogue(api.library, columns, rows)
    decided = {"own_grade": "9", "value": "50.00", "triage": "submit"}

    def of(cid):
        return {field: value for field, value in read(api)[cid].items() if field in decided}

    api.update_card(B, decided)
    api.update_card(B, {"duplicate": "rescan"})
    # a digit was read wrongly on both scans, and one of them is put right first. The other one waits for an answer
    api.update_card(A, {"card_number": "3"})
    assert read(api)[B]["second_look"] == "review" and A.encode() in api.submission_csv()
    assert (of(A), of(B)) == (decided, {})
    in_question = read(api)
    for gone, stays in ((B, A), (A, B)):
        api.delete_card(gone)
        assert of(stays) == decided
        undo(api, latest(api))
        assert read(api) == in_question

    # linked once more, they go back to the later scan when that link ends
    api.update_card(B, {"card_number": "3"})
    first, later = (read(api)[cid] for cid in (A, B))
    rescan_center.resolve(api, {"card_id": B, "decision": "link", "target_id": A, "code": later["card_code"],
                                "stamp": later["scanned_at"], "target_stamp": first["scanned_at"]})
    assert (of(A), of(B)) == (decided, {})
    api.update_card(B, {"duplicate": ""})
    assert (of(A), of(B)) == ({}, decided)


def test_the_scan_that_stays_keeps_what_was_decided_on_the_card(library):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[0].update(own_grade="")
    rows[1].update(CARD, card_code=rows[0]["card_code"], same_as=A, identify_note="")
    app.write_catalogue(api.library, columns, rows)
    api.update_card(B, {"own_grade": "9", "value": "50", "triage": "submit"})
    api.update_card(B, {"duplicate": "rescan"})
    api.update_card(A, {"value": "60", "triage": ""})
    linked = read(api)
    api.delete_card(A)   # the worse scan of the two
    kept = read(api)[B]
    assert (kept["own_grade"], kept["value"], kept.get("triage") or "") == ("9", "60.00", "")
    undo(api, latest(api))
    assert read(api) == linked


def test_jobs_change_token_tracks_commits_not_reads_or_failed_writes(library, monkeypatch):
    api = library
    api.state()  # first use populates the price index and copy identities
    first = api.state()["jobs"]["revision"]
    assert first == api.jobs_view()["revision"] == api.state()["jobs"]["revision"]
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    api.update_card(B, {"value": "42"})
    second = api.jobs_view()["revision"]
    assert first != second == api.state()["jobs"]["revision"]
    item = identity_review.detail(api, B)
    identity_review.decide(api, {"action": "later", "card_id": B, "version": item["version"]})
    third = api.jobs_view()["revision"]
    assert second != third == api.state()["jobs"]["revision"]

    def abort(db):
        db.execute("DELETE FROM identity_reviews")
        raise ValueError("test rollback")

    with pytest.raises(ValueError, match="rollback"):
        catalogue.commit_review(api.library, abort)
    assert third == api.jobs_view()["revision"]
    catalogue.upsert_card(api.library, {"card_id": A, "value": "23"})
    fourth = api.jobs_view()["revision"]
    assert fourth != third
    catalogue.delete_card(api.library, A)
    assert fourth != api.jobs_view()["revision"]


def test_jobs_and_offline_guide_follow_price_imports_but_ignore_wal_checkpoints(library, tmp_path, monkeypatch):
    api = library
    api.state()
    before = api.state()
    imported = tmp_path / "price-update.csv"
    imported.write_text("console-name,product-name,loose-price,genre\n"
                        "Baseball Cards 1975 Topps,Pete Rose #320,$11.11,Baseball Cards\n")
    with contextlib.closing(pricedb._connect(api.library)) as reader:
        pricedb.import_pricecharting_csv(api.library, imported)
        revision = api.jobs_view()["revision"]
        assert revision != before["jobs"]["revision"]
        guide = api.guide_version()
        assert guide != before["guide_version"]
        assert reader.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0

    # Closing the final reader should not make an idle client reload thousands of cards.
    with monkeypatch.context() as patch:
        patch.setattr(app.offline, "guide_export", lambda _: pytest.fail("rebuilt unchanged prices"))
        assert api.jobs_view()["revision"] == revision
        assert api.guide_version() == guide

    sets.add_set(api.library, "1976", "Topps", ["Hank Aaron #1|9.00|12|13"], "test")
    assert api.jobs_view()["revision"] != revision
    assert api.guide_version() != guide


@pytest.mark.parametrize("order", [[A, B, C], [C, B, A], [A, C], [C, B]])
def test_bulk_deletion_and_restore_are_one_decision_with_original_order_and_images(library, order):
    api = library
    stage(api, C)
    columns, rows = app.read_catalogue(api.library)
    app.write_catalogue(api.library, columns, [rows[1], rows[2], rows[0]])
    original, drafts = read(api), identity_drafts.records(api.library)
    histories = {cid: catalogue.scan_history(api.library, cid) for cid in original}
    capture.keep_original(api.library, original[C]["front_file"])

    def photos():
        return {p: p.read_bytes() for p in api.library.rglob("*.jpg")}

    before = photos()
    state = api.state()
    request = {"card_ids": order, "library_key": state["home"]["source"]["key"],
               "_versions": {c["card_id"]: c["edit_version"] for c in state["cards"] if c["card_id"] in order}}
    result = api.delete_cards(request)
    assert result["deleted"] == len(order) and len(photos()) < len(before)
    assert list(read(api)) == [cid for cid in original if cid not in order]
    assert activity.history(api.library, deleted=True)["items"][0]["id"] == result["activity_id"]
    assert undo(api, latest(api))["restored"]
    assert list(read(api)) == list(original) and read(api) == original
    assert {cid: catalogue.scan_history(api.library, cid) for cid in original} == histories
    assert photos() == before and identity_drafts.records(api.library) == drafts


def test_the_places_of_cards_that_were_deleted_together_are_kept_for_them(library, tmp_path):
    api = library
    before = read(api)
    state = api.state()
    versions = {card["card_id"]: card["edit_version"] for card in state["cards"] if card["card_id"] != B}
    api.delete_cards({"card_ids": [A, C], "library_key": state["home"]["source"]["key"], "_versions": versions})
    assert capture._next_position(api.library, "box", list(read(api).values())) == 4

    # so the next load does not take them, and the deletion can be undone after it
    pages = tmp_path / "pages"
    pages.mkdir()
    for number, color in enumerate(["red", "gray"], start=1):
        Image.new("RGB", (750, 1050), color).save(pages / f"page_{number}.png", dpi=(300, 300))
    assert [row["card_id"] for row in capture.import_folder(pages, api.library, "box")] == ["box-0004"]
    assert undo(api, activity.history(api.library, deleted=True)["items"][0])["restored"]
    after = read(api)
    assert sorted(after) == [A, B, C, "box-0004"] and (after[A], after[C]) == (before[A], before[C])


def test_recover_deleted_card_including_both_faces_originals_drafts_and_links_from_backup(library, tmp_path):
    api = library
    stage(api, C)
    columns, rows = app.read_catalogue(api.library)
    rows[1].update(same_as=C, duplicate="copy")
    app.write_catalogue(api.library, columns, rows)
    original, draft = read(api), identity_drafts.records(api.library)
    capture.keep_original(api.library, original[C]["front_file"])
    files = {str(p.relative_to(api.library)): p.read_bytes() for p in api.library.rglob("*.jpg")}
    api.delete_card(C)
    assert C not in read(api) and C not in identity_drafts.records(api.library)
    assert not (api.library / original[C]["back_file"]).exists()
    assert capture._next_position(api.library, "box", list(read(api).values())) == 4
    entry = activity.history(api.library, deleted=True)["items"][0]
    assert entry["card_id"] == C
    copy = tmp_path / "backup"
    copy.mkdir()
    backup.back_up(api.library, copy)
    copy = copy / api.library.name
    restored = app.CardApp(copy)
    assert undo(restored, entry)["restored"]
    assert read(restored) == original and list(read(restored)) == [A, B, C]
    assert identity_drafts.records(copy) == draft
    assert {str(p.relative_to(copy)): p.read_bytes() for p in copy.rglob("*.jpg")} == files
    assert not activity.history(copy, deleted=True)["items"]


def test_deleting_a_card_leaves_the_files_that_are_not_its_own(library, tmp_path):
    api = library
    columns, rows = app.read_catalogue(api.library)
    rows[1]["back_file"] = rows[0]["back_file"]                                 # as an old library may have it
    app.write_catalogue(api.library, columns, rows)
    shared, own = (api.library / rows[0][side + "_file"] for side in ("back", "front"))
    api.delete_card(A)
    assert shared.is_file() and not own.exists()

    outside = tmp_path / "holiday.jpg"
    outside.write_bytes(b"mine")
    columns, rows = app.read_catalogue(api.library)
    next(r for r in rows if r["card_id"] == C)["front_file"] = "images/../../holiday.jpg"
    app.write_catalogue(api.library, columns, rows)
    with pytest.raises(app.ApiError, match="outside the library"):
        api.delete_card(C)
    assert outside.read_bytes() == b"mine" and C in read(api)


def test_a_damaged_scan_is_not_put_back(library):
    api = library
    api.delete_card(A)
    catalogue.commit_review(api.library, lambda db: db.execute("UPDATE activity_images SET body=?", (b"rot",)))
    with pytest.raises(app.ApiError, match="missing or damaged"):
        undo(api, latest(api))
    assert A not in read(api) and not list((api.library / "images/box").glob(A + "*"))


def test_recovery_never_overwrites_new_scan(library):
    api = library
    front = api.library / read(api)[A]["front_file"]
    api.delete_card(A)
    front.write_bytes(b"new")
    with pytest.raises(app.ApiError, match="changed"):
        undo(api, latest(api))
    assert front.read_bytes() == b"new" and A not in read(api)


def dark_quarter(path):
    """Where the black block of a test scan is now: (right half, lower half)."""
    with Image.open(path) as image:
        gray, width, height = image.convert("L"), image.width // 2, image.height // 2
    dark = {(x, y): sum(gray.crop((x * width, y * height, (x + 1) * width, (y + 1) * height)).histogram()[:40])
            for x in (0, 1) for y in (0, 1)}
    return max(dark, key=dark.get)


def test_a_scan_is_turned_clockwise_and_its_original_is_kept(library):
    api = library
    front, _ = (api.library / read(api)[A][side + "_file"] for side in ("front", "back"))
    assert dark_quarter(front) == (0, 0)
    api.rotate_card(A, "front", 90)
    assert dark_quarter(front) == (1, 0)
    # ... also when a phone says so, with what it read
    front, back = (api.library / read(api)[C][side + "_file"] for side in ("front", "back"))
    scanned = back.read_bytes()
    api.device_read_card(C, CARD | {"card_number": "1", "player": "HANK AARON", "back_rotation": 90})
    assert dark_quarter(back) == (1, 0) and dark_quarter(front) == (0, 0)
    assert (api.library / "originals/box" / back.name).read_bytes() == scanned


def test_rotate_swap_and_failed_commit_restore_exact_bytes(library, monkeypatch):
    api = library
    row = read(api)[A]
    paths = [api.library / row[key] for key in ("front_file", "back_file")]
    original = [path.read_bytes() for path in paths]
    with monkeypatch.context() as patch:
        patch.setattr(activity, "_event", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(OSError, match="full"):
            api.rotate_card(A, "front", 90)
    assert [path.read_bytes() for path in paths] == original
    assert not activity.history(api.library)["items"]
    version = activity.version(row)
    turned = api.rotate_card(A, "front", 90, version)
    rotation = latest(api)
    assert turned["activity_id"] == rotation["id"]
    changed = [path.read_bytes() for path in paths]
    assert changed[0] != original[0]
    with pytest.raises(app.ApiError, match="another device"):
        api.swap_card(A, version)
    with pytest.raises(app.ApiError, match="another device"):
        api.rotate_card(A, "front", 90, version)
    assert [path.read_bytes() for path in paths] == changed
    assert api.swap_card(A, turned["edit_version"])["activity_id"] == latest(api)["id"]
    assert [path.read_bytes() for path in paths] == changed[::-1]
    undo(api, latest(api))
    assert [path.read_bytes() for path in paths] == changed
    with monkeypatch.context() as patch:   # (a change that fails takes nothing of the undo of an earlier one with it)
        patch.setattr(activity, "_event", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(OSError, match="full"):
            api.rotate_card(A, "front", 180)
    undo(api, rotation)
    assert [path.read_bytes() for path in paths] == original and read(api)[A] == row


def test_startup_finishes_interrupted_filesystem_rollback(library):
    api = library
    path = read(api)[A]["front_file"]
    data = (api.library / path).read_bytes()

    def interrupt(db):
        saved = activity._images(api.library, [path], db)
        db.execute("INSERT INTO image_recovery VALUES (1,?)", (json.dumps(saved),))

    catalogue.commit_review(api.library, interrupt)
    (api.library / path).unlink()
    app.CardApp(api.library)
    assert (api.library / path).read_bytes() == data
    assert not catalogue.review_data(api.library, "SELECT * FROM image_recovery")


def test_an_interrupted_swap_leaves_nothing_that_the_next_one_takes_for_the_other_side(library):
    api = library
    row = read(api)[A]
    front, back = (api.library / row[key] for key in ("front_file", "back_file"))
    sides = front.read_bytes(), back.read_bytes()

    def interrupt(db):
        saved = activity._images(api.library, [row["front_file"], row["back_file"]], db)
        db.execute("INSERT INTO image_recovery VALUES (1,?)", (json.dumps(saved),))

    catalogue.commit_review(api.library, interrupt)
    front.rename(front.with_name(front.name + ".swap"))   # the power went after the first of the three renames
    again = app.CardApp(api.library)
    assert (front.read_bytes(), back.read_bytes()) == sides
    assert not list(front.parent.glob("*.swap"))
    again.swap_card(A)
    assert (back.read_bytes(), front.read_bytes()) == sides


@pytest.mark.parametrize("ambiguous", [False, True])
def test_inbox_rescan_receipt_undo_tracks_the_exact_comparison(library, ambiguous):
    api = library
    columns, rows = app.read_catalogue(api.library)
    code = rows[0]["card_code"]
    rows[1].update(CARD, card_code=code, same_as=A, identify_note="")
    if ambiguous:
        rows[2].update(CARD, card_code=code)
    app.write_catalogue(api.library, columns, rows)
    before = read(api)
    state = api.state()
    versions = {card["card_id"]: card["edit_version"] for card in state["cards"]}
    result = api.confirm_duplicates(dict(library_key=state["home"]["source"]["key"], card_ids=[B],
                                         _versions={B: versions[B]}, comparison={A: versions[A]}, duplicate="rescan"))
    assert result["changed"] == int(not ambiguous)
    assert result.get("to_confirm", 0) == int(ambiguous)
    event = activity.detail(api.library, result["activity_id"])
    assert event["can_undo"] and event["id"] == latest(api)["id"]
    # A later edit on another card must never become the target of the inbox Undo button.
    api.update_card(C, {"note": "another device"})
    undo(api, event)
    assert read(api) == before | {C: before[C] | {"note": "another device"}}


@pytest.mark.parametrize("decision", ["link", "separate"])
def test_reversing_rescan_decisions_restores_pending_comparison(library, decision):
    api = library
    columns, rows = app.read_catalogue(api.library)
    code = rows[0]["card_code"]
    rows[1].update(CARD, card_code=code, second_look="review", rescan_reason="check")
    app.write_catalogue(api.library, columns, rows)
    before = read(api)
    result = rescan_center.resolve(api, dict(card_id=B, stamp="today", decision=decision, target_id=A,
                                             target_stamp="today", code=code))
    edit = activity.detail(api.library, result["activity_id"])
    assert edit["can_undo"] and edit["id"] == latest(api)["id"]
    assert read(api)[B]["duplicate"] == ("rescan" if decision == "link" else "copy")
    undo(api, edit)
    assert read(api) == before
    if decision == "link":
        run = measurement_review.history(api.library, result["run_id"])
        assert not run["pending"] and not run["saved"]


def test_competing_devices_only_one_undo_and_no_half_applied_bulk_change(library):
    api = library
    api.set_triage({"card_ids": [A, B], "triage": "submit"})
    edit = latest(api)
    api.update_card(B, {"note": "newer"})
    with pytest.raises(app.ApiError):
        undo(api, edit)
    assert read(api)[A]["triage"] == "submit"
    undo(api, latest(api))
    devices = [api, app.CardApp(api.library)]
    results = []

    def revert(device):
        try:
            undo(device, edit)
            results.append("done")
        except app.ApiError as error:
            results.append(error.status)

    threads = [threading.Thread(target=revert, args=(device,)) for device in devices]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(map(str, results)) == ["409", "done"]
    assert "triage" not in read(api)[A] and "triage" not in read(api)[B]


def test_history_paging_filter_and_before_after_for_guide_prices(library):
    api = library
    for i in range(4):
        api.update_card(A if i % 2 else C, {"note": str(i)})
    api.update_card(A, {"price_ungraded": "15.00"})
    prices.price_library(api.library, redo=True)
    update = latest(api)
    assert update["kind"] == "prices" and read(api)[A]["price_ungraded"] == "2.50"
    page = activity.history(api.library, limit=2)
    assert page["more"] and len(page["items"]) == 2
    cursor = page["items"][-1]["seq"]
    assert all(r["seq"] < cursor for r in activity.history(api.library, before=cursor)["items"])
    assert len(activity.history(api.library, card_id=C)["items"]) == 2
    undo(api, update)
    assert read(api)[A]["price_ungraded"] == "15.00"
