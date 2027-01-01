"""The identification workspace holds suggestions separately from verified catalogue rows."""

import json
import threading

import pytest
from PIL import Image

from card_grading import app, capture, catalogue, identify, prices, sets
from card_grading import identity_review as review
from independent_faces import independent_faces

CARD = dict(year="1975", brand="TOPPS MINI", card_number="320", player="PETE ROSE")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    for brand in ("Topps", "Topps Mini"):
        sets.add_set(tmp_path, "1975", brand, ["Pete Rose #320|2.50|4|5", "Hank Aaron #1|5.00|7|8"], "test")
    for side in ("front", "back"):
        Image.new("RGB", (680, 950), (80, 42, 12)).save(tmp_path / (side + ".jpg"), dpi=(300, 300))
    blank = dict(front_file="front.jpg", back_file="back.jpg", dpi="300", card_size="mini", scanned_at="old",
                 batch="box", status="ok", own_grade="7")
    known = blank | CARD | {"card_code": "1975-TOPPSMINI-320-ROSE"}
    rows = [known | {"card_id": str(i)} for i in range(7)]
    rows += [blank | {"card_id": "A"}, blank | {"card_id": "B", "identify_note": "uncertain", "player": "PETE ROSE"},
             blank | {"card_id": "C", "read_by": "hand", "player": "OWNER", "identify_note": "partial details"},
             blank | {"card_id": "D", "batch": "other", "price_ungraded": "28.43", "price_product": prices.BY_HAND},
             blank | {"card_id": "E", "second_look": "review", "batch": "other"}]
    # A is the named file the replacement cases update. The other cards use
    # independent files with identical pixels and original dimensions.
    rows = [r if r["card_id"] == "A" else independent_faces(tmp_path, r) for r in rows]
    assert not app.activity.shared_images(tmp_path, rows)
    app.write_catalogue(tmp_path, [], rows)
    api = app.CardApp(tmp_path)
    monkeypatch.setattr(api, "reader_state", lambda **kw: dict(reachable=True))
    monkeypatch.setattr(api, "grader_state", lambda **kw: dict(reachable=False))
    return api


@pytest.mark.parametrize(("front", "back", "number", "quick"), [
    ("Pete Rose", "Pete Rose", "320", True),
    ("Pete Rose", "Hank Aaron", "320", False),
    ("Pete Rose", "Pete Rose", "", False),
    ("Pete Rose", "Pete Rose", "1", False),
    ("", "", "320", False),
])
def test_quick_confirmation_requires_the_actual_printed_name_and_number(workspace, front, back, number, quick):
    api = workspace
    evidence = dict(front=front, back=back, number=number)
    action(api, review.detail(api, "A"), "stage", reading=CARD | dict(evidence=evidence), suggestions=[CARD])
    detail = review.detail(api, "A")
    assert detail["quick"] == (CARD if quick else None)
    assert review.detail(api, "A", "Rose")["quick"] is None
    if quick:
        assert action(api, detail, "confirm", fields=detail["quick"])["confirmed"]


def wait(api):
    for _ in range(400):
        if api.job.state != "running":
            break
        threading.Event().wait(0.01)
    assert api.job.state == "done", api.job.log
    return api.job


def action(api, item, name, **kw):
    return review.decide(api, dict(action=name, card_id=item["card_id"], version=item["version"], **kw))


@pytest.mark.parametrize(("front", "back", "number", "size", "clue"), [
    ("Pete Rose", "TOTAL BASES", "320", "mini", True),
    ("Pete Rose", "CINCINNATI REDS", "", "mini", True),
    ("Unknown print", "Team records", "320", "mini", True),
    ("Pete Rose", "Hank Aaron", "1", "mini", False),
    ("Pete Rose", "Hank Aaron", "", "mini", False),
    ("Pete Rose", "TOTAL BASES", "320", "", False),
    ("Pete Rose", "TOTAL BASES", "320", "conflict", False),
    ("Unknown print", "Team records", "", "mini", False),
])
def test_cleanup_clue_requires_independent_evidence_without_dismissing_a_pair_check(
        workspace, monkeypatch, front, back, number, size, clue):
    api = workspace
    monkeypatch.setattr(review.match_evidence, "scan_size", lambda *_: size)
    before = (api.library / "cards.csv").read_bytes()
    evidence = dict(front=front, back=back, number=number)
    action(api, review.detail(api, "A"), "stage", reading=CARD | dict(evidence=evidence), suggestions=[CARD])
    step = api.state()["home"]["cleanup"]["current"]
    assert step["card_id"] == "A" and step["kind"] == "pair"
    assert step.get("clue") == (CARD if clue else None)
    with pytest.raises(app.ApiError, match="Check that"):
        action(api, review.detail(api, "A"), "confirm", fields=CARD)
    assert (api.library / "cards.csv").read_bytes() == before


@pytest.mark.parametrize(("number", "shown"), [("121", True), ("", False), ("320", False)])
def test_cleanup_repeated_rookie_title_needs_the_printed_number(workspace, monkeypatch, number, shown):
    api = workspace
    monkeypatch.setattr(review.match_evidence, "scan_size", lambda *_: "mini")
    sets.add_set(api.library, "1975", "Topps Mini",
                 ["Rookie Stars #121", "Rookie Stars #576", "Pete Rose #320"], "test")
    candidate = CARD | dict(player="ROOKIE STARS", card_number="121")
    evidence = dict(front="ROOKIE STARS", back="PRTD. IN U.S.A.", number=number)
    action(api, review.detail(api, "A"), "stage", reading=candidate | dict(evidence=evidence), suggestions=[candidate])
    step = api.state()["home"]["cleanup"]["current"]
    assert step["kind"] == "pair"
    assert step.get("clue") == (candidate if shown else None)


def test_scoped_job_stages_and_confirmation_prices_without_overwriting(workspace, monkeypatch):
    api = workspace
    original = (api.library / "cards.csv").read_bytes()
    calls = []

    def reader(row, library, url, model, back_rotation, turn_images, found, *, decoded):
        assert not turn_images
        calls.append(row["card_id"])
        found[row["card_id"]] = (90, 180)
        return CARD | dict(read_front="PETE ROSE", read_number="320"), False, ""

    monkeypatch.setattr(identify, "_identify_row", reader)
    first = api.state()["identity_queue"]
    assert [i["card_id"] for i in first["items"]] == ["A", "B", "C", "D"]
    review.read_missing(api, {"batch": "box"})
    wait(api)
    assert calls == ["A"]
    review.read_missing(api, {"batch": "box"})
    wait(api)
    assert calls == ["A"]
    assert (api.library / "cards.csv").read_bytes() == original
    detail = review.detail(app.CardApp(api.library), "A")
    assert detail["status"] == "suggested"
    assert detail["front_rotation"] == 270 and detail["back_rotation"] == 180
    assert detail["box_hint"]["count"] == 7
    assert detail["size"] == "mini"
    match = detail["candidates"][0]
    assert match["brand"] == CARD["brand"] and match["player"] == CARD["player"]
    assert "Name on front" in match["reasons"] and "Number on back" in match["reasons"]
    assert review.detail(api, "A", "#1")["candidates"][0]["player"] == "HANK AARON"
    assert review.detail(api, "B", "aaron")["candidates"][0]["card_number"] == "1"
    assert "A" not in [r["card_id"] for r in api.waiting(app.read_catalogue(api.library)[1])["read"]]
    with pytest.raises(app.ApiError, match="Identification"):
        api.device_read_card("A", CARD)
    result = action(api, detail, "confirm", fields=CARD)
    assert result["price"] == "2.50"
    saved = {r["card_id"]: r for r in app.read_catalogue(api.library)[1]}["A"]
    assert saved["read_by"] == identify.BY_HAND and saved["own_grade"] == "7"
    assert saved["card_code"] and saved["same_as"] == "0"
    assert api.state()["identity_queue"]["confirmed"] == 1
    assert catalogue._read_csv_raw(api.library / "cards.csv") == app.read_catalogue(api.library)
    with pytest.raises(app.ApiError, match="changed"):
        action(api, detail, "confirm", fields=CARD)


@pytest.mark.parametrize(("change", "status"), [
    ("measured-mini", "suggested"), ("photo", "review"), ("wrong-name", "review"), ("wrong-number", "review"),
    ("no-front", "review"), ("different-names", "review"), ("different-size", "review"),
])
def test_connected_reader_only_suggests_a_verified_checklist_match(workspace, monkeypatch, change, status):
    api = workspace
    reading = CARD | dict(brand="TOPPS", read_front="PETE ROSE", read_number="320")
    if change == "photo":
        columns, rows = app.read_catalogue(api.library)
        next(r for r in rows if r["card_id"] == "A")["capture_source"] = "photo"
        app.write_catalogue(api.library, columns, rows)
    elif change == "wrong-name":
        reading.update(player="OTHER PLAYER", read_front="OTHER PLAYER")
    elif change == "wrong-number":
        reading.update(card_number="1", read_number="1")
    elif change == "no-front":
        reading.update(read_front="")
    elif change == "different-names":
        reading.update(read_back="HANK AARON")
    elif change == "different-size":
        Image.new("RGB", (750, 1050)).save(api.library / "back.jpg", dpi=(300, 300))
    monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: (reading, False, ""))
    before = (api.library / "cards.csv").read_bytes()
    review.read_missing(api, {"card_id": "A"})
    wait(api)
    shown = review.detail(api, "A")
    assert shown["status"] == status
    assert shown["check_pair"] == (change in {"different-size", "different-names"})
    assert next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == "A")["status"] == status
    if status == "suggested":
        assert shown["candidates"][0]["brand"] == "TOPPS MINI"
        assert "Measured size matches" in shown["candidates"][0]["reasons"]
    assert before == (api.library / "cards.csv").read_bytes()


def test_manual_confirmation_checks_face_sizes_even_before_reading(workspace):
    api = workspace
    Image.new("RGB", (750, 1050)).save(api.library / "back.jpg", dpi=(300, 300))
    shown = review.detail(api, "A")
    assert shown["check_pair"] and shown["warning"] == review.SIZE_WARNING
    queued = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == "A")
    assert all(shown[field] == value for field, value in queued.items())
    with pytest.raises(app.ApiError, match="physical card"):
        action(api, shown, "confirm", fields=CARD)
    assert action(api, shown, "confirm", fields=CARD, checked_pair=True)["confirmed"]


def test_bulk_prices_skip_unconfirmed_numbers_and_resume_after_confirmation(workspace):
    api = workspace
    columns, rows = app.read_catalogue(api.library)
    # An earlier read has a complete lookup key for a different player, but no verified code.
    for row in rows:
        if row["card_id"] in ("A", "B"):
            row.update(CARD, card_number="1", identify_note="number disputed", price_ungraded="1.75",
                       price_note="old reading", priced_at="2024-01-02")
    app.write_catalogue(api.library, columns, rows)
    action(api, review.detail(api, "A"), "stage", reading=CARD, suggestions=[CARD])
    action(api, review.detail(api, "B"), "later")

    def snapshot():
        return {r["card_id"]: {k: r.get(k) or "" for k in prices.PRICE_COLUMNS}
                for r in app.read_catalogue(api.library)[1]}

    before = snapshot()
    for redo in (False, True):
        assert prices.price_library(api.library, redo=redo) == (1, 1)
        after = snapshot()
        assert after["0"]["price_ungraded"] == "2.50"
        assert after["A"] == before["A"] and after["B"] == before["B"]
    action(api, review.detail(api, "A"), "confirm", fields=CARD)
    assert snapshot()["A"]["price_ungraded"] == "2.50"
    assert snapshot()["B"] == before["B"]


def test_a_checklist_does_not_offer_the_first_name_printed_on_it(workspace):
    api = workspace
    sets.add_set(api.library, "1971", "Topps", ["Checklist 133-263 #123|2.75|4|5"], "test")
    item = review.detail(api, "B")
    checklist = dict(year="1971", brand="TOPPS", card_number="123", player="CHECKLIST 133-263")
    action(api, item, "stage", reading=dict(player="CHECKLIST", brand="TOPPS"), suggestions=[checklist])
    options = review.detail(api, "B")["candidates"]
    assert [c["card_number"] for c in options] == ["123"]
    assert "Checklist series" in options[0]["reasons"]
    assert review.detail(api, "B", "rose")["candidates"][0]["player"] == "PETE ROSE"


def test_mismatched_faces_cannot_be_confirmed_by_a_shortcut_or_an_old_client(workspace):
    api = workspace
    before = (api.library / "cards.csv").read_bytes()
    action(api, review.detail(api, "A"), "stage",
           reading=CARD | {"evidence": dict(front="HANK AARON", back="PETE ROSE", number="320")},
           suggestions=[CARD])
    shown = review.detail(api, "A", "#320")
    assert shown["check_pair"] and shown["status"] == "review"
    assert "Front name · Hank Aaron" in shown["facts"] and "Back name · Pete Rose" in shown["facts"]
    assert [i["card_id"] for i in api.state()["identity_queue"]["items"] if i["check_pair"]] == ["A"]
    for extra in ({}, {"checked_pair": "false"}, {"checked_pair": False}):
        with pytest.raises(app.ApiError, match="physical card"):
            action(api, shown, "confirm", fields=CARD, **extra)
    assert before == (api.library / "cards.csv").read_bytes()
    action(api, shown, "later")
    with pytest.raises(app.ApiError, match="changed"):
        action(api, shown, "confirm", fields=CARD, checked_pair=True)
    assert action(api, review.detail(api, "A"), "confirm", fields=CARD, checked_pair=True)["confirmed"]


def test_matching_faces_exclude_another_player_and_pause_prices_in_cut_review(workspace):
    api = workspace
    api.update_card("A", {"miscut": "review"})
    # Same number and last name as the local listing, different full name.
    other = CARD | dict(player="OTHER ROSE")
    proof = dict(front="Other Rose", back="OTHER ROSE", number="320", warning="Check this set.")
    action(api, review.detail(api, "A"), "stage", reading=other | dict(evidence=proof), suggestions=[])
    detail = review.detail(api, "A")
    assert not detail["candidates"] and not detail["clue"] and not detail["quick"]
    assert detail["fields"] == other
    search = review.detail(api, "A", "#320")["candidates"]
    assert search and all(item["player"] == "PETE ROSE" and not item["ungraded"] for item in search)
    assert review.detail(api, "B", "#320")["candidates"][0]["ungraded"] == "2.50"
    assert not action(api, detail, "confirm", fields=other)["price"]
    cleared = api.update_card("A", {"miscut": ""})
    assert cleared["player"] == "OTHER ROSE" and not cleared["price_ungraded"]
    assert "sport" in cleared["price_note"]


def test_both_faces_can_qualify_a_football_draft_before_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    sets.add_set(tmp_path, "1976", "Topps", ["Dodgers Team #46|5||"], "baseball")
    sets.add_set(tmp_path, "1976", "Topps Football", ["Neil Clabo #46|1||"], "football")
    app.write_catalogue(tmp_path, [], [dict(card_id="A", status="ok", batch="test")])
    api = app.CardApp(tmp_path)
    proof = dict(front="Neil Clabo", back="NEIL CLABO", number="46", warning="")
    reading = dict(year="1976", brand="TOPPS", card_number="46", player="NEIL CLABO", evidence=proof)
    action(api, review.detail(api, "A"), "stage", reading=reading, suggestions=[])
    item = review.detail(api, "A")
    assert item["fields"]["brand"] == "TOPPS FOOTBALL"
    assert [c["player"] for c in item["candidates"]] == ["NEIL CLABO"]
    action(api, item, "confirm", fields=item["fields"])
    _, (row,) = app.read_catalogue(tmp_path)
    assert row["price_ungraded"] == "1.00" and row["card_code"] == "1976-TOPPSFOOTBALL-46-CLABO"


def test_device_draft_and_defer_across_restart(workspace):
    api = workspace
    draft = dict(reading=CARD | {"evidence": dict(front="PETE ROSE", number="320", warning="Compare the back.")},
                 suggestions=[CARD], back_rotation=90)
    item = review.detail(api, "A")
    action(api, item, "stage", **draft)
    with pytest.raises(app.ApiError, match="changed"):
        action(api, item, "stage", **draft)
    current = review.detail(api, "A")
    assert current["status"] == "review" and current["warning"] == "Compare the back."
    assert current["candidates"][0]["player"] == "PETE ROSE"
    assert current["source"] == "Apple Vision"
    action(api, current, "later")
    current = review.detail(app.CardApp(api.library), "A")
    assert current["status"] == "later" and current["read"]
    action(api, current, "resume")
    resumed = review.detail(api, "A")
    assert resumed["status"] == "review"
    action(api, resumed, "stage", reading=CARD | {"evidence": dict(front="PETE ROSE", number="320")},
           suggestions=[CARD])
    assert review.detail(api, "A")["status"] == "suggested"
    assert "A" not in {c["card_id"] for c in api.state()["cards"] if c["unread"]}
    with pytest.raises(app.ApiError, match="hand-entered"):
        action(api, review.detail(api, "C"), "stage", **draft)
    assert action(api, review.detail(api, "D"), "confirm", fields=CARD)["price"] == "28.43"
    assert review.detail(api, "C")["fields"]["player"] == "OWNER"


def test_targeted_read_turns_only_the_new_capture_and_keeps_the_raw_file(workspace, monkeypatch):
    api = workspace
    columns, rows = app.read_catalogue(api.library)
    folder = api.library / "images" / "other"
    folder.mkdir(parents=True)
    original = (api.library / "front.jpg").read_bytes()
    for side in ("front", "back"):
        (folder / f"{side}.jpg").write_bytes(original)
    scan = next(r for r in rows if r["card_id"] == "E")
    target = next(r for r in rows if r["card_id"] == "0")
    scan.update(front_file="images/other/front.jpg", back_file="images/other/back.jpg", rescan_target="0",
                rescan_stamp=target["scanned_at"], rescan_code=target["card_code"])
    app.write_catalogue(api.library, columns, rows)

    def reader(row, *args, found, **kw):
        found[row["card_id"]] = (90, 0)
        return CARD | {"card_code": "1975-TOPPSMINI-320-ROSE"}, False, ""

    monkeypatch.setattr(identify, "_identify_row", reader)
    review.read_missing(api, {"card_id": "E"})
    wait(api)
    with Image.open(folder / "front.jpg") as image:
        assert image.size == (950, 680)
    assert (folder / "back.jpg").read_bytes() == original
    assert (api.library / "front.jpg").read_bytes() == original
    assert (api.library / "originals" / "other" / "front.jpg").read_bytes() == original
    assert json.loads(json.dumps(review.detail(api, "C")))["can_read"] is False


@pytest.mark.parametrize("change", ["photo", "hand", "partial", "replace"])
def test_stale_suggestions_cannot_overwrite_edits_or_new_scans(workspace, change):
    api = workspace
    action(api, review.detail(api, "A"), "stage", reading=CARD)
    item = review.detail(api, "A")
    if change == "photo":
        with (api.library / "front.jpg").open("ab") as f:
            f.write(b"edited")
    elif change == "hand":
        api.update_card("A", CARD)
    elif change == "partial":
        api.update_card("A", {"player": "SOMEONE ELSE"})
    else:
        columns, rows = app.read_catalogue(api.library)
        next(r for r in rows if r["card_id"] == "A")["scanned_at"] = "new"
        app.write_catalogue(api.library, columns, rows)
    before = (api.library / "cards.csv").read_bytes()
    with pytest.raises(app.ApiError, match="changed"):
        action(api, item, "confirm", fields=CARD)
    assert (api.library / "cards.csv").read_bytes() == before
    if change != "hand":
        assert not review.detail(api, "A")["read"]


def test_cancellation_and_reader_preserve_concurrent_corrections(workspace, monkeypatch):
    api = workspace
    calls = []

    def reader(row, *a, **kw):
        calls.append(row["card_id"])
        api.update_card(row["card_id"], CARD | {"player": "OWNER"})
        api.cancel("work")
        return CARD, False, ""

    monkeypatch.setattr(identify, "_identify_row", reader)
    review.read_missing(api, {})
    job = wait(api)
    assert calls == ["A"] and "Stopped" in job.message
    assert not review.identity_drafts.records(api.library)
    assert app.read_catalogue(api.library)[1][7]["player"] == "OWNER"


def test_queue_rejects_bad_input_and_does_not_reprocess_established_cards(workspace):
    api = workspace
    with pytest.raises(app.ApiError):
        review.detail(api, "1")
    item = review.detail(api, "A")
    for extra in [dict(suggestions=[CARD] * 6), dict(back_rotation=45), dict(suggestions=[1])]:
        with pytest.raises(app.ApiError):
            action(api, item, "stage", reading=CARD, **extra)
    for invalid in [dict(player="NAME"), CARD | {"year": "75"}, CARD | {"own_grade": "9"}]:
        with pytest.raises(app.ApiError):
            action(api, item, "confirm", fields=invalid)
    assert not review.identity_drafts.records(api.library)
