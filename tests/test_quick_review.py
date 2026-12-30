"""A collector confirms only the marked, still-supported identities in one recoverable change."""

import base64
import io
import threading

import pytest
from PIL import Image

from card_grading import activity, app, capture, identity_review, offline, prices, printed_clues, quick_review, sets

FIELDS = dict(year="1981", brand="FLEER", player="BOB SMITH", card_number="32")


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    sets.add_set(tmp_path, "1981", "Fleer", ["Bob Smith #32|2.50|8|24"], "fixture")
    (tmp_path / "images").mkdir()
    rows = []
    for i in range(6):
        row = dict(card_id=str(i), batch="A" if i < 5 else "B", scanned_at="old", status="ok")
        for side in ("front", "back"):
            name = f"images/{i}_{side}.jpg"
            Image.new("RGB", (240, 320), "gray" if side == "front" else "tan").save(tmp_path / name)
            row[side + "_file"] = name
        rows.append(row)
    rows[3].update(price_product=prices.BY_HAND, price_ungraded="99.00")
    app.write_catalogue(tmp_path, [], rows)
    client = app.CardApp(tmp_path)
    monkeypatch.setattr(client, "reader_state", lambda **_: {"reachable": True})
    monkeypatch.setattr(client, "grader_state", lambda **_: {"reachable": True})
    for row in rows:
        cid = row["card_id"]
        proof = dict(front="Bob Smith", number="32", back="Don Jones" if cid == "2" else "Bob Smith")
        item = identity_review.detail(client, cid)
        identity_review.decide(client, dict(action="stage", card_id=cid, version=item["version"],
                                            reading=FIELDS | dict(evidence=proof), suggestions=[FIELDS]))
    (tmp_path / "images/4_back.jpg").unlink()
    return client


def catalog_values(cards):
    # The CSV mirror adds blank columns after the first full identity in a library.
    return [{k: v for k, v in c.items() if v != ""} for c in cards]


def request(api, action, previous=None, **kw):
    key = app.dashboard.source(api.library)["key"]
    return quick_review.update(api, dict(action=action, version=(previous or {}).get("version", ""),
                                         library_key=key) | kw)


def test_new_shared_image_blocks_the_entire_marked_group_and_preserves_manual_price(api):
    session = request(api, "start", size=25)
    choices = {"0": "confirm", "1": "confirm"}
    for cid, choice in choices.items():
        session = request(api, "mark", session, card_id=cid, choice=choice)
    columns, rows = app.read_catalogue(api.library)
    # A different row now depends on the same pixels. Neither marked row has changed.
    rows[3].update(FIELDS, back_file="./" + rows[1]["front_file"])
    app.write_catalogue(api.library, columns, rows)
    snapshot = app.read_catalogue(api.library)
    with pytest.raises(app.ApiError, match="No decisions were applied") as caught:
        request(api, "finish", session, choices=choices)
    assert caught.value.status == 409 and app.read_catalogue(api.library) == snapshot
    prices.price_library(api.library, redo=True)
    saved = app.read_catalogue(api.library)[1]
    assert not saved[0].get("player") and not saved[1].get("player")
    assert saved[3]["price_product"] == prices.BY_HAND and saved[3]["price_ungraded"] == "99.00"


def test_individual_marks_survive_relaunch_and_one_undo_restores_all(api):
    state = api.state()
    before = state["cards"]
    session = request(api, "start", size=25)
    assert [i["card_id"] for i in session["items"]] == ["0", "1", "5"]
    assert all(i["ungraded"] == "2.50" for i in session["items"])
    for cid in ("0", "5"):
        session = request(api, "mark", session, card_id=cid, choice="confirm")
    session = request(api, "mark", session, card_id="1", choice="later")
    assert request(app.CardApp(api.library), "open") == session
    assert api.state()["cards"] == before
    with pytest.raises(app.ApiError, match="group changed"):
        request(api, "finish", session, choices={"1": "confirm"})
    result = request(api, "finish", session, choices={"0": "confirm", "5": "confirm", "1": "later"})
    assert result["confirmed"] == ["0", "5"] and result["later"] == 1 and result["priced"] == 2
    assert request(api, "open") == result
    assert identity_review.detail(api, "1")["status"] == "later"
    current = api.state()["cards"]
    assert current[0]["player"] == "BOB SMITH" and current[5]["same_as"] == "0"
    assert current[3]["price_ungraded"] == "99.00" and catalog_values(current[2:5]) == catalog_values(before[2:5])
    with pytest.raises(app.ApiError):
        request(api, "finish", session, choices={"0": "confirm"})
    activity.undo(api, {"id": result["activity_id"]})
    assert catalog_values(api.state()["cards"]) == catalog_values(before) and not request(api, "open")["items"]


@pytest.mark.parametrize("step", ["start", "open", "finish"])
def test_a_group_that_waits_for_the_lists_does_not_hold_up_a_decision_on_another_card(api, monkeypatch, step):
    session, asked, go_on, done, export = None, threading.Event(), threading.Event(), [], offline.guide_export
    if step != "start":
        session = request(api, "mark", request(api, "start", size=10), card_id="0", choice="confirm")
    more = dict(start=dict(size=10), open={}, finish=dict(choices={"0": "confirm"}))[step]

    def wait(*args, **how):
        asked.set()
        assert go_on.wait(30)
        return export(*args, **how)

    monkeypatch.setattr(offline, "guide_export", wait)
    sets.add_set(api.library, "1982", "Fleer", ["Al Jones #1|1.00|2|3"], "fixture")   # they have to be made again
    ask = threading.Thread(target=lambda: done.append(request(api, step, session, **more)), daemon=True)
    decide = threading.Thread(target=api.update_card, args=("3", {"triage": "pass"}), daemon=True)
    ask.start()
    assert asked.wait(20)
    decide.start()
    decide.join(5)
    waited = decide.is_alive()
    go_on.set()
    ask.join(20)
    assert not waited and (done[0]["confirmed"] == ["0"] if step == "finish" else len(done[0]["items"]) == 3)


def test_a_quick_review_without_a_group_does_not_wait_for_the_lists(api, monkeypatch):
    monkeypatch.setattr(api, "guide", lambda: pytest.fail("waits for the lists"))
    assert request(api, "open")["items"] == []


def test_changed_evidence_cancels_whole_group_and_only_resets_affected_mark(api):
    scope = next(s["id"] for s in api.state()["home"]["loads"] if s["batch"] == "A")
    session = request(api, "start", size=10, load_id=scope)
    prior = session
    for cid in ("0", "1"):
        session = request(api, "mark", session, card_id=cid, choice="confirm")
    with pytest.raises(app.ApiError):
        request(api, "discard", prior)
    with pytest.raises(app.ApiError):
        request(api, "mark", session, card_id="2", choice="confirm")
    with pytest.raises(app.ApiError):
        request(api, "mark", session, card_id="1", choice="later", library_key="elsewhere")
    api.update_card("1", {"note": "second client"})
    with pytest.raises(app.ApiError, match="No decisions"):
        request(api, "finish", session, choices={"0": "confirm", "1": "confirm"})
    assert not api.state()["cards"][0].get("card_code")
    current = request(api, "open")
    assert [item["choice"] for item in current["items"]] == ["confirm", ""]
    (api.library / "images/0_back.jpg").write_bytes(b"broken")
    with pytest.raises(app.ApiError):
        request(api, "finish", current, choices={"0": "confirm"})
    assert [i["card_id"] for i in request(api, "open")["items"]] == ["1"]


def test_clear_unchecked_and_only_later_never_fill_an_identity(api):
    with pytest.raises(app.ApiError):
        request(api, "start", size=500)
    session = request(api, "start", size=50)
    session = request(api, "mark", session, choice="confirm", card_id="0")
    session = request(api, "mark", session, choice="", card_id="0")
    session = request(api, "mark", session, choice="later", card_id="1")
    receipt = request(api, "finish", session, choices={"1": "later"})
    assert receipt["remaining"] == 2 and receipt["confirmed"] == []
    assert identity_review.detail(api, "0")["status"] == "suggested"
    activity.undo(api, {"id": receipt["activity_id"]})
    assert identity_review.detail(api, "1")["status"] == "suggested"


def test_highlights_require_an_exact_local_word_match_and_belong_to_the_group(api, monkeypatch):
    session = request(api, "start", size=10)
    item = session["items"][0]
    monkeypatch.setattr(printed_clues, "_ocr", lambda *_: [
        (["1"], "BOB", 8, 5, 35, 12), (["1"], "Smith", 39, 5, 79, 13), (["2"], "320", 10, 12, 39, 24)])
    options = dict(card_id="0", version=item["version"], library_key=app.dashboard.source(api.library)["key"])
    result = quick_review.scans(api, options)
    assert result["front"]["box"]["width"] > 0 and result["back"]["box"] is None
    assert Image.open(io.BytesIO(base64.b64decode(result["back"]["jpeg"]))).size == (240, 320)
    Image.new("RGB", (240, 320), "white").save(api.library / "images/0_front.jpg")
    with pytest.raises(app.ApiError, match="changed"):
        quick_review.scans(api, options)
    request(api, "discard", session)
    with pytest.raises(app.ApiError):
        quick_review.scans(api, options)


def test_printed_number_stays_visible_with_a_bright_scanner_margin(monkeypatch):
    back = Image.new("RGB", (1000, 750), "#555555")
    back.paste("white", (0, 0, 1000, 15))
    back.paste("black", (40, 25, 60, 59))
    back.paste("black", (67, 25, 86, 59))

    def read_digits(crop, single):
        assert single and crop.size == (70, 58)
        return [(["1"], "53", 12, 12, 58, 46)]

    monkeypatch.setattr(printed_clues, "_ocr", read_digits)
    assert printed_clues._topps_number(back, "53") == pytest.approx(
        dict(x=.04, y=25 / 750, width=.046, height=34 / 750))
    assert printed_clues._topps_number(back, "35") is None


def test_topps_name_line_requires_exact_text_and_maps_back_to_the_whole_scan(monkeypatch):
    front = Image.new("RGB", (800, 1000), "black")
    words = [(["1"], "bob", 31, 24, 64, 46), (["1"], "smith", 78, 24, 184, 46)]
    monkeypatch.setattr(printed_clues, "_ocr", lambda crop, single: words if single else [])
    bounds = printed_clues._highlight(front, "Bob Smith", "front", ("1971", "TOPPS"))
    assert .04 < bounds["x"] < .05 and .11 < bounds["y"] < .12
    assert .20 < bounds["width"] < .22 and .03 < bounds["height"] < .04
    assert printed_clues._highlight(front, "Bob Jones", "front", ("1971", "TOPPS")) is None
    assert printed_clues._highlight(front, "Bob Smith", "front", ("1975", "TOPPS")) is None


@pytest.mark.parametrize("other_price", ["7.00", ""])
def test_alias_at_the_same_number_previews_only_its_own_quote(api, other_price):
    sets.add_set(api.library, "1981", "Fleer", ["Bob Smith #32|2.50|8|24", f"Jim Smith #32|{other_price}"], "fixture")
    fields = FIELDS | dict(player="JIM SMITH")
    proof = dict(front="Jim Smith", number="32", back="Jim Smith")
    identity_review.decide(api, dict(action="stage", version=identity_review.detail(api, "0")["version"],
                                     card_id="0", reading=fields | dict(evidence=proof), suggestions=[fields]))
    session = request(api, "start", size=10)
    shown = {i["card_id"]: i["ungraded"] for i in session["items"]}
    assert shown["0"] == other_price and shown["1"] == "2.50"
    session = request(api, "mark", session, card_id="0", choice="confirm")
    receipt = request(api, "finish", session, choices={"0": "confirm"})
    assert receipt["priced"] == bool(other_price)
    prices.price_library(api.library)
    saved = app.read_catalogue(api.library)[1][0]
    assert saved["price_ungraded"] == shown["0"] and not saved["price_psa9"]


def test_quote_changing_during_confirmation_aborts_the_entire_group(api, monkeypatch):
    state = request(api, "start", size=10)
    choices = {"0": "confirm", "1": "confirm"}
    for cid in choices:
        state = request(api, "mark", state, card_id=cid, choice="confirm")
    original = identity_review.apply_identity

    def changed(app, row, *args):
        record = original(app, row, *args)
        if row["card_id"] == "1":
            row["price_ungraded"] = "7.50"
        return record

    monkeypatch.setattr(identity_review, "apply_identity", changed)
    with pytest.raises(app.ApiError, match="No decisions"):
        request(api, "finish", state, choices=choices)
    assert not any(r.get("card_code") for r in app.read_catalogue(api.library)[1])
    assert request(api, "open") == state



@pytest.mark.parametrize("choice", ["confirm", "later"])
@pytest.mark.parametrize("late_owner", ["1", "3"])
def test_late_shared_face_aborts_only_affected_quick_review_groups(api, monkeypatch, choice, late_owner):
    session = request(api, "start", size=25)
    choices = {"0": "confirm", "1": choice}
    for cid, value in choices.items():
        session = request(api, "mark", session, card_id=cid, choice=value)
    before, initial = app.read_catalogue(api.library), quick_review._load(api.library)
    history = activity.history(api.library)
    original = activity._event
    destination = api.library / "images/4_back.jpg"

    def publish(*args, **kwargs):
        original(*args, **kwargs)
        destination.hardlink_to(api.library / f"images/{late_owner}_front.jpg")

    monkeypatch.setattr(activity, "_event", publish)
    if late_owner == "1":
        with pytest.raises(app.ApiError) as caught:
            request(api, "finish", session, choices=choices)
        assert caught.value.status == 409
        assert destination.is_file()
        assert app.read_catalogue(api.library) == before
        assert quick_review._load(api.library) == initial
        assert activity.history(api.library) == history
    else:
        request(api, "finish", session, choices=choices)
        rows = app.read_catalogue(api.library)[1]
        assert rows[0]["price_ungraded"] == "2.50"
        assert bool(rows[1].get("price_ungraded")) is (choice == "confirm")
        assert rows[3]["price_ungraded"] == "99.00"


def test_quick_review_skips_an_original_whose_linked_back_belongs_to_another_card(api):
    columns, rows = app.read_catalogue(api.library)
    rows[3].update(duplicate="rescan", same_as="1", back_file=rows[4]["front_file"])
    app.write_catalogue(api.library, columns, rows)
    assert activity.shared_images(api.library, rows) == {"3", "4"}
    assert [item["card_id"] for item in request(api, "start", size=25)["items"]] == ["0", "5"]



@pytest.mark.parametrize("group", [False, True])
def test_changed_sole_image_during_identity_publication_rejects_the_entire_choice(api, monkeypatch, group):
    session = request(api, "start", size=25)
    session = request(api, "mark", session, card_id="1", choice="confirm")
    item = identity_review.detail(api, "1")
    before = app.read_catalogue(api.library)
    activity_before = activity.history(api.library)
    original = activity._event
    swapped = []

    def change(*args, **kwargs):
        original(*args, **kwargs)
        Image.new("RGB", (240, 320), "red").save(api.library / "images/1_back.jpg")
        swapped.append(True)

    monkeypatch.setattr(activity, "_event", change)
    with pytest.raises(app.ApiError) as caught:
        if group:
            request(api, "finish", session, choices={"1": "confirm"})
        else:
            identity_review.decide(api, dict(action="confirm", card_id="1", fields=FIELDS, version=item["version"]))
    assert swapped and caught.value.status == 409
    assert app.read_catalogue(api.library) == before
    assert activity.history(api.library) == activity_before



def test_confirm_is_bound_to_faces_as_checked_before_the_draft_is_applied(api, monkeypatch):
    item = identity_review.detail(api, "1")
    before = app.read_catalogue(api.library)
    find = identity_review._find

    def read_then_replace(*args, **kwargs):
        result = find(*args, **kwargs)
        Image.new("RGB", (240, 320), "blue").save(api.library / "images/1_back.jpg")
        return result

    monkeypatch.setattr(identity_review, "_find", read_then_replace)
    with pytest.raises(app.ApiError) as caught:
        identity_review.decide(api, dict(action="confirm", card_id="1", fields=FIELDS, version=item["version"]))
    assert caught.value.status == 409
    assert app.read_catalogue(api.library) == before
