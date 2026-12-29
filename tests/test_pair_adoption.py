"""Cross-client checks at the boundary between two readings and a saved identity."""

import pytest
from PIL import Image

from card_grading import (
    app,
    capture,
    evidence_checks,
    grader,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    prices,
    sets,
)

PAIR = "The front does not confirm this identity. Check the scan pair."
CLUB = "Check the club on both faces and the number beside Team Records."
HEADING = "Check the club heading and printed number before linking team cards."
PERSON = dict(year="1971", brand="TOPPS", card_number="646", player="BOBBY FLOYD")
TEAM = PERSON | dict(player="BRAVES TEAM", card_number="652")
PROOF = dict(front="", back="", number="652", warning=HEADING, sure=True, twin=False)
PAIRED = dict(front_file="front.jpg", back_file="back.jpg")


@pytest.fixture
def service(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected scanner, grader or reader call")

    for method in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, method, unexpected)
    monkeypatch.setattr(grader, "grade_for_model", unexpected)
    monkeypatch.setattr(identify, "_ask", unexpected)
    sets.add_set(tmp_path, "1971", "Topps", ["Bobby Floyd #646|5.99", "Braves Team #652|3.64",
                                           "Bill Butler #681|2.25", "Moe Drabowsky #685|3.24"], "fixture")
    for filename, color in zip(PAIRED.values(), ("red", "blue"), strict=True):
        Image.new("RGB", (300, 420), color).save(tmp_path / filename)
    app.write_catalogue(tmp_path, [], [PAIRED | dict(card_id="A", batch="box", status="ok")])
    api = app.CardApp(tmp_path)
    yield api
    api.close()


def row(service):
    return app.read_catalogue(service.library)[1][0]


def test_back_alone_can_disagree_with_the_selected_player_without_a_number():
    assert match_evidence.face_conflict(PERSON | dict(read_back="MOE DRABOWSKY"))
    assert not match_evidence.face_conflict(PERSON | dict(read_back="Bobby Floyd"))


@pytest.mark.parametrize("change", [
    {"sure": False}, {"sure": "true"}, {"warning": ""}, {"warning": CLUB}, {"twin": True},
    {"number": ""}, {"number": "646"}, {"back": "BOBBY FLOYD"},
])
def test_a_team_title_alone_does_not_corroborate_the_front(change):
    team = PAIRED | TEAM | {"team": "Braves"}
    assert match_evidence.device_conflict(team, PROOF | change)


def test_team_control_and_legacy_back_only_readings():
    team = PAIRED | TEAM | {"team": "Braves"}
    assert not match_evidence.device_conflict(team, PROOF)
    assert match_evidence.device_conflict(team | {"team": "Cardinals"}, PROOF)
    assert match_evidence.device_conflict(PERSON | PAIRED, PROOF | {"number": "646"})
    back = dict(front="", back="Bobby Floyd", number="646", warning="", sure=True, twin=False)
    assert not match_evidence.device_conflict(PERSON | {"back_file": "back.jpg"}, back)
    assert match_evidence.device_conflict(PERSON | PAIRED, back)
    assert not match_evidence.device_conflict(PERSON | PAIRED, {})
    assert match_evidence.device_conflict(PERSON | PAIRED, {}, PAIR)


@pytest.mark.parametrize("reading,proof,choice", [
    (PERSON | {"player": ""}, PROOF | dict(number="646", warning=PAIR, sure=False, back="BOBBY FLOYD"), PERSON),
    (PERSON | {"player": ""}, PROOF | dict(number="646", warning=PAIR, sure=False), PERSON),
    (PERSON | {"identify_note": PAIR}, PROOF | dict(number="646", warning="", front="BOBBY FLOYD"), PERSON),
    (TEAM | {"player": "TEAM RECORDS", "year": ""}, PROOF | dict(warning=CLUB, sure=False), TEAM),
    (TEAM | {"team": "Braves"}, PROOF | dict(sure=False), TEAM),
    (PERSON, PROOF | dict(back="MOE DRABOWSKY", number="", warning=""), PERSON),
])
def test_staged_conflict_requires_explicit_confirmation_and_stops_automatic_grades(service, reading, proof, choice):
    library = service.library
    version = identity_drafts.version(library, row(service), {})
    identity_review.decide(service, dict(card_id="A", action="stage", version=version,
                                        reading=reading | {"evidence": proof}, suggestions=[choice]))
    detail = identity_review.detail(service, "A")
    assert detail["check_pair"] and detail["status"] == "review" and detail["quick"] is None
    assert evidence_checks.problem(library, [row(service)], "A") == "pair"
    assert not service.waiting([row(service)])[app.STEP_GRADE]
    assert not service._grade_waiting(app.Job("test", False))
    service._check_sets()
    prices.price_library(library, redo=True)
    request = dict(card_id="A", action="confirm", version=detail["version"], fields=choice)
    for check in (False, "true"):
        with pytest.raises(app.ApiError, match="physical card"):
            identity_review.decide(service, request | {"checked_pair": check})
    assert not row(service).get("card_code") and not row(service).get("price_ungraded")
    assert identity_review.decide(service, request | {"checked_pair": True})["confirmed"]
    saved = row(service)
    assert saved["read_by"] == identify.BY_HAND and saved["player"] == choice["player"] and saved["price_ungraded"]


@pytest.mark.parametrize("choice,proof", [
    (PERSON, PROOF | dict(back="BOBBY FLOYD", number="646",
                          warning="Check the name on the front and the printed number on the back.")),
    (PERSON, PROOF | dict(back="MOE DRABOWSKY", number="", warning="", sure=False)),
    (TEAM | {"team": "Braves"}, PROOF | dict(sure=False)),
    (TEAM | {"team": "Cardinals"}, PROOF),
    (TEAM | {"team": "Braves"}, PROOF | dict(warning=CLUB)),
])
def test_device_rejects_a_conflict_before_turning_or_pricing_a_scan(service, choice, proof):
    before = row(service)
    front = service.library / before["front_file"]
    photo = front.read_bytes()
    with pytest.raises(app.ApiError) as caught:
        service.device_read_card("A", choice | {"evidence": proof, "front_rotation": 90})
    assert caught.value.status == 409
    assert row(service) == before and front.read_bytes() == photo
    assert evidence_checks.problem(service.library, [row(service)], "A") == "pair"
    assert not service.waiting([row(service)])[app.STEP_GRADE]
    assert not service._grade_waiting(app.Job("test", False))
    assert not row(service).get("card_code") and not row(service).get("price_ungraded")


def test_verified_team_and_hand_edits_survive_older_clients(service):
    reading = TEAM | {"team": "Braves", "evidence": PROOF}
    assert service.device_read_card("A", reading)["card_code"] == "1971-TOPPS-652-TEAM"
    service._check_sets()
    prices.price_library(service.library)
    assert row(service)["price_ungraded"] == "3.64"
    service.update_card("A", PERSON)
    saved = row(service)
    assert saved["read_by"] == identify.BY_HAND and saved["price_ungraded"] == "5.99"
    service.device_read_card("A", reading)
    service.device_read_card("A", TEAM)
    assert row(service) == saved


def test_old_device_payload_with_no_proof_still_accepts_identity_fields(service):
    result = service.device_read_card("A", PERSON | {"read_by": "iPhone"})
    assert result["read_by"] == "iPhone" and result["card_code"] == "1971-TOPPS-646-FLOYD"
    assert not row(service).get("read_front") and not row(service).get("read_back")


@pytest.mark.parametrize("front,back,number,front_club,back_club", [
    ("", "BOBBY FLOYD", "646", "Braves", "Royals"),
    ("", "", "646", "", ""),
    ("MOE DRABOWSKY", "", "652", "Cardinals", "Braves"),
    ("", "", "652", "", ""),
    ("BILL BUTLER", "MOE DRABOWSKY", "685", "Royals", "Cardinals"),
    ("BILL BUTLER", "MOE DRABOWSKY", "", "Royals", "Cardinals"),
    ("ROBERT FLOYD", "BOBBY FLOYD", "646", "Royals", "Royals"),
])
def test_connected_reader_conflict_cannot_regain_a_code_price_or_grade(
        service, monkeypatch, front, back, number, front_club, back_club):
    replies = (dict(player=front, team=front_club, position=""),
               dict(player=back, team=back_club, card_number=number, year="1971", brand="TOPPS"))
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda *args: replies)
    identify.identify_library(service.library, workers=1, turn_images=False)
    assert not row(service).get("card_code")
    service._check_sets()
    prices.price_library(service.library, redo=True)
    updated = row(service)
    assert not updated.get("card_code") and not updated.get("price_product")
    assert not any(updated.get(field) for field in prices.PRICE_FIELDS)
    assert evidence_checks.problem(service.library, [updated], "A") == "pair"
    assert not service.waiting([updated])[app.STEP_GRADE]
    assert not service._grade_waiting(app.Job("test", False))


@pytest.mark.parametrize("choice,team,amount", [(PERSON, "Royals", "5.99"), (TEAM, "Braves", "3.64")])
def test_connected_reader_keeps_corroborated_printings(service, monkeypatch, choice, team, amount):
    replies = (dict(player=choice["player"], team=team, position=""), choice | {"team": team})
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda *args: replies)
    identify.identify_library(service.library, workers=1, turn_images=False)
    service._check_sets()
    prices.price_library(service.library)
    result = row(service)
    assert result["card_code"] and result["player"] == choice["player"] and result["price_ungraded"] == amount
    assert not evidence_checks.problem(service.library, [result], "A")


def test_saved_back_name_disagreement_without_a_number_must_pause_grading(service):
    fields, rows = app.read_catalogue(service.library)
    saved = rows[0] | PERSON | dict(card_code="1971-TOPPS-646-FLOYD", read_source="device",
                                    read_front="", read_back="MOE DRABOWSKY", read_number="", read_warning="")
    app.write_catalogue(service.library, fields, [saved])
    assert not grader.batch_eligible(saved)
    assert evidence_checks.problem(service.library, [row(service)], "A") == "pair"
    assert not service.waiting([row(service)])[app.STEP_GRADE]


def test_pending_second_look_cannot_inherit_a_price_on_contradictory_evidence(service):
    from card_grading import duplicates

    library = service.library
    columns, items = app.read_catalogue(library)
    items[0].update(PERSON, card_code="1971-TOPPS-646-FLOYD", scanned_at="old")
    for side, color in (("a", "olive"), ("b", "green")):
        Image.new("RGB", (300, 420), color).save(library / (side + ".jpg"))
    items.append(dict(card_id="B", batch="box", status="ok", scanned_at="now", front_file="a.jpg",
                      back_file="b.jpg", second_look=duplicates.SECOND_LOOK_WAITING, rescan_stamp="old",
                      rescan_target="A", rescan_code=items[0]["card_code"]))
    app.write_catalogue(library, columns, items)
    proof = PROOF | dict(back="MOE DRABOWSKY", number="", sure=False, warning="")
    service.device_read_card("B", PERSON | {"evidence": proof})
    service._check_sets()
    prices.price_library(library, redo=True)
    first, second = app.read_catalogue(library)[1]
    assert first["price_ungraded"] == "5.99" and first["player"] == "BOBBY FLOYD"
    assert not second.get("same_as") and second["second_look"] == duplicates.SECOND_LOOK_REVIEW
    assert not second.get("price_product") and not any(second.get(field) for field in prices.PRICE_FIELDS)


@pytest.mark.parametrize("front,back,number", [
    ("", "BOBBY FLOYD", "646"), ("BILL BUTLER", "MOE DRABOWSKY", ""),
    ("ROBERT FLOYD", "BOBBY FLOYD", "646"),
])
def test_no_checklist_cannot_release_a_pair_for_automatic_grading(service, monkeypatch, front, back, number):
    monkeypatch.setattr(sets, "load_checklist", lambda *_: sets.Checklist([]))
    replies = (dict(player=front), dict(player=back, card_number=number, year="1971", brand="TOPPS"))
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 0)
    monkeypatch.setattr(identify, "read_card", lambda *args: replies)
    identify.identify_library(service.library, workers=1, turn_images=False)
    service._check_sets()
    updated = row(service)
    assert not updated.get("card_code") and not updated.get("price_ungraded")
    assert evidence_checks.problem(service.library, [updated], "A") == "pair"
    assert not service.waiting([updated])[app.STEP_GRADE]


def device(person=PERSON, **proof):
    return person | {"evidence": PROOF | dict(front=person["player"], back=person["player"],
                                               number=person["card_number"], warning="") | proof}


def read_again(api, monkeypatch, front, back, *, number="646", year="1971", brand="TOPPS"):
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 90)
    monkeypatch.setattr(identify, "read_card", lambda *args: (
        dict(player=front), dict(player=back, year=year, brand=brand, card_number=number)))
    identify.identify_library(api.library, workers=1, redo=True)


def pictures(api):
    return [(api.library / row(api)[key]).read_bytes() for key in PAIRED]


@pytest.mark.parametrize("measured", [False, True])
def test_only_checked_review_releases_a_saved_reader_conflict(service, monkeypatch, measured):
    if measured:
        from card_grading import scan_backing

        columns, rows = app.read_catalogue(service.library)
        card = rows[0]
        (service.library / "images").mkdir(exist_ok=True)
        for key in PAIRED:
            original = service.library / card[key]
            card[key] = "images/" + original.name
            original.rename(service.library / card[key])
        card.update(dpi="300", corners_seen="4", back_corners_seen="4", centering_worst="53",
                    condition_grade="8", feed_edge_ceilings="[]")
        card[scan_backing.MEASURE_MEDIA] = grader.measurement_key(service.library, card)
        assert card[scan_backing.MEASURE_MEDIA] and grader.batch_eligible(card)
        app.write_catalogue(service.library, columns, rows)
    before = pictures(service)
    read_again(service, monkeypatch, "BOBBY FLOYD", "MOE DRABOWSKY", number="685")
    saved = row(service)
    assert (saved["read_source"], saved["read_front"], saved["read_back"], saved["read_number"]) == (
        "reader", "BOBBY FLOYD", "MOE DRABOWSKY", "685")
    assert saved["read_warning"] and not saved["card_code"] and pictures(service) == before
    assert not prices.guide_prices(saved, prices.load_guide(service.library))["price_ungraded"]

    reopened = app.CardApp(service.library)
    try:
        with pytest.raises(app.ApiError):
            reopened.update_card("A", PERSON)
        with pytest.raises(app.ApiError):
            reopened.device_read_card("A", device())
        for operation in (reopened.measure_card, reopened.ai_grade_card):
            with pytest.raises(app.ApiError) as denied:
                operation("A")
            assert denied.value.status == 409
        assert not reopened._measure_waiting(app.Job("test", False))
        assert not reopened._grade_waiting(app.Job("test", False))
        assert not identify.identify_library(service.library, workers=1, redo=True)[0]
        reopened._check_sets()
        prices.price_library(service.library, redo=True)
        assert row(reopened) == saved and pictures(reopened) == before
        detail = identity_review.detail(reopened, "A")
        assert detail["check_pair"] and not detail["quick"]
        decision = dict(card_id="A", action="confirm", version=detail["version"], fields=PERSON)
        with pytest.raises(app.ApiError, match="physical card"):
            identity_review.decide(reopened, decision)
        identity_review.decide(reopened, decision | {"checked_pair": True})
    finally:
        reopened.close()

    checked = row(service)
    assert checked["read_by"] == identify.BY_HAND and checked["card_code"] == "1971-TOPPS-646-FLOYD"
    assert not checked["read_warning"] and not evidence_checks.problem(service.library, [checked], "A")
    assert checked["price_ungraded"] == "5.99"
    assert grader.batch_eligible(checked) is measured
    if not measured:
        assert not checked.get("corners_seen") and not checked.get("back_corners_seen")
    assert not identify.identify_library(service.library, workers=1, redo=True)[0]
    service._check_sets()
    prices.price_library(service.library, redo=True)
    assert row(service) == checked and pictures(service) == before


@pytest.mark.parametrize("front,back,number", [
    ("", "BOBBY FLOYD", "646"), ("Unknown", "BOBBY FLOYD", "646"), ("BOBBY FLOYD", "", "646"),
    ("BOBBY FLOYD", "BOBBY FLOYD", ""), ("", "", "685"),
])
def test_weaker_automatic_reads_keep_the_saved_identity_evidence_price_and_crops(
        service, monkeypatch, front, back, number):
    service.device_read_card("A", device())
    before = row(service), pictures(service)
    read_again(service, monkeypatch, front, back, number=number)
    assert (row(service), pictures(service)) == before
    service.device_read_card("A", TEAM | {"front_rotation": 90})
    assert (row(service), pictures(service)) == before


def test_weaker_reread_with_the_same_surname_is_still_a_different_person(service, monkeypatch):
    service.device_read_card("A", device())
    before = row(service), pictures(service)
    monkeypatch.setattr(sets, "load_checklist", lambda *_: sets.Checklist([]))
    service.device_read_card("A", device(PERSON | {"player": "ROBERT FLOYD"}, sure=False) | {"front_rotation": 90})
    assert (row(service), pictures(service)) == before


def test_the_guide_cannot_substitute_an_unrelated_team_or_rewrite_the_read_name(service, monkeypatch):
    before = pictures(service)
    read_again(service, monkeypatch, "MOE DRABOWSKY", "", number="652")
    saved = row(service)
    assert saved["player"] == saved["read_front"] == "MOE DRABOWSKY"
    assert saved["read_number"] == "652" and not saved["card_code"]
    assert match_evidence.pair_hold(saved) and pictures(service) == before
    service._check_sets()
    prices.price_library(service.library, redo=True)
    assert not row(service)["price_ungraded"] and row(service)["player"] == saved["player"]


def test_rechecking_after_a_guide_arrives_keeps_the_original_printed_number(service, monkeypatch):
    # The accepted first reading turns the pictures. Use the normal working image paths.
    columns, (item,) = app.read_catalogue(service.library)
    (service.library / "images").mkdir()
    for key, filename in PAIRED.items():
        item[key] = "images/" + filename
        (service.library / filename).rename(service.library / item[key])
    app.write_catalogue(service.library, columns, [item])
    with monkeypatch.context() as patch:
        patch.setattr(sets, "load_checklist", lambda *_: sets.Checklist([]))
        read_again(service, patch, "MOE DRABOWSKY", "", number="652")
    assert row(service)["read_front"] == "MOE DRABOWSKY"
    service._check_sets()
    prices.price_library(service.library, redo=True)
    saved = row(service)
    assert saved["read_front"] == "MOE DRABOWSKY" and saved["read_number"] == "652"
    assert match_evidence.pair_hold(saved) and not saved["price_ungraded"] and not saved["card_code"]


def test_an_existing_wrong_quote_is_removed_while_its_original_identity_remains_reviewable(service):
    columns, (item,) = app.read_catalogue(service.library)
    item.update(PERSON, card_code="1971-TOPPS-646-FLOYD", read_source="device", read_back="MOE DRABOWSKY",
                price_product="price guide: BOBBY FLOYD #646", price_ungraded="5.99", price_psa10="65.00")
    app.write_catalogue(service.library, columns, [item])
    service._check_sets()
    prices.price_library(service.library, redo=True)
    held = row(service)
    assert held["read_back"] == "MOE DRABOWSKY" and not any(held.get(f) for f in prices.PRICE_FIELDS)
    assert not held["price_product"] and identity_review.detail(service, "A")["check_pair"]
    for again in (held.copy(), item.copy()):
        prices.price_row(again, service.library, redo=True)
        assert not any(again.get(f) for f in prices.PRICE_FIELDS)
    assert not service.waiting([held])[app.STEP_MEASURE] and not service.waiting([held])[app.STEP_GRADE]


def test_a_new_suggestion_cannot_drop_a_staged_pair_warning(service):
    with pytest.raises(app.ApiError):
        service.device_read_card("A", device(front="", warning=PAIR))
    for action in ("later", "resume", "stage"):
        item = identity_review.detail(service, "A")
        identity_review.decide(service, dict(action=action, card_id="A", version=item["version"], reading=device(),
                                              suggestions=[PERSON]))
    item = identity_review.detail(service, "A")
    assert item["check_pair"] and not item["quick"] and item["status"] == "review"
    with pytest.raises(app.ApiError, match="physical card"):
        identity_review.decide(service, dict(action="confirm", card_id="A", version=item["version"], fields=PERSON))


def test_apple_ocr_without_a_checklist_is_a_suggestion_and_does_not_turn_or_quote_the_card(service, monkeypatch):
    monkeypatch.setattr(sets, "load_checklist", lambda *_: sets.Checklist([]))
    note = "Read on iPhone (not in set lists). Check before grading."
    before = row(service), pictures(service)
    with pytest.raises(app.ApiError) as error:
        service.device_read_card("A", device(sure=False, warning=note) | {"identify_note": note, "front_rotation": 90})
    assert error.value.status == 409 and (row(service), pictures(service)) == before
    assert identity_review.detail(service, "A")["check_pair"]
    assert prices.price_library(service.library, redo=True) == (0, 0)
    assert not service.waiting([row(service)])[app.STEP_GRADE]


@pytest.mark.parametrize("reason", ["year", "club", "size"])
def test_apple_weak_printings_do_not_reach_the_catalogue_or_rotate_images(service, reason):
    choice = {"year": PERSON | {"year": "1970"}, "club": TEAM | {"team": "Royals"}, "size": PERSON}[reason]
    proof = device(choice, twin=reason == "size", sure=reason != "year")
    before = row(service), pictures(service)
    with pytest.raises(app.ApiError) as error:
        service.device_read_card("A", proof | {"front_rotation": 90})
    assert error.value.status == 409 and (row(service), pictures(service)) == before
    assert identity_review.detail(service, "A")["check_pair"]
    assert not service.waiting([row(service)])[app.STEP_MEASURE]


def test_hand_correction_during_a_read_prevents_a_late_rotation(service, monkeypatch):
    before = pictures(service)
    monkeypatch.setattr(identify, "upright_rotation", lambda *args: 90)

    def concurrent(*args):
        service.update_card("A", PERSON)
        return TEAM, TEAM

    monkeypatch.setattr(identify, "read_card", concurrent)
    identify.identify_library(service.library, workers=1)
    assert row(service)["read_by"] == identify.BY_HAND and row(service)["price_ungraded"] == "5.99"
    assert row(service)["player"] == PERSON["player"] and pictures(service) == before


@pytest.mark.parametrize("device_read", [True, False])
def test_a_conflicted_second_capture_needs_separation_then_explicit_identification(service, monkeypatch, device_read):
    from card_grading import duplicates, rescan_center

    columns, (first,) = app.read_catalogue(service.library)
    first.update(PERSON, card_code="1971-TOPPS-646-FLOYD", scanned_at="old")
    second = dict(card_id="B", batch="retry", status="ok", scanned_at="now", front_file="a.jpg", back_file="b.jpg",
                  second_look=duplicates.SECOND_LOOK_WAITING, rescan_stamp="old", rescan_target="A",
                  rescan_code=first["card_code"])
    for filename in ("a.jpg", "b.jpg"):
        Image.new("RGB", (300, 420), "olive" if filename == "a.jpg" else "teal").save(service.library / filename)
    app.write_catalogue(service.library, columns, [first, second])
    if device_read:
        service.device_read_card("B", device(back="MOE DRABOWSKY") | {"front_rotation": 90})
    else:
        monkeypatch.setattr(identify, "upright_rotation", lambda *args: 90)
        monkeypatch.setattr(identify, "read_card", lambda *args: (PERSON, PERSON | {"player": "MOE DRABOWSKY"}))
        identify.identify_library(service.library, workers=1, batch="retry")
    service._check_sets()
    prices.price_library(service.library, redo=True)
    first, second = app.read_catalogue(service.library)[1]
    assert first["price_ungraded"] == "5.99" and not second["price_ungraded"]
    assert second["second_look"] == duplicates.SECOND_LOOK_REVIEW and not second.get("same_as")
    assert second["read_back"] == "MOE DRABOWSKY" and not second["card_code"]
    assert evidence_checks.problem(service.library, [first, second], "B") == "pair"
    with pytest.raises(app.ApiError):
        service.update_card("B", PERSON)
    rescan_center.resolve(service, dict(card_id="B", decision="separate", stamp="now"))
    detail = identity_review.detail(service, "B")
    assert detail["check_pair"]
    identity_review.decide(service, dict(card_id="B", action="confirm", version=detail["version"],
                                          fields=PERSON, checked_pair=True))
    first, second = app.read_catalogue(service.library)[1]
    assert first["price_ungraded"] == second["price_ungraded"] == "5.99"
    assert second["read_by"] == identify.BY_HAND and not duplicates.pending(second)
    assert not evidence_checks.problem(service.library, [first, second], "B")
