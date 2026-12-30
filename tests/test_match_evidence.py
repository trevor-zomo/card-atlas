"""A second physical copy, a camera photo or a conflicting side always needs a decision."""

import pytest
from PIL import Image

from card_grading import app, capture, duplicates, match_evidence, miscut, prices, rescan_center, scanner_evidence, sets

EVIDENCE = dict(front="PETE ROSE", back="PETE ROSE", number="320", sure=True, twin=True, warning="")
READING = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE", evidence=EVIDENCE,
               identify_note="The card comes in two sizes.", read_by="Mac")


def _duplex_files(library, index):
    paths = {}
    for side, shade in (("front", 70), ("back", 150)):
        path = f"{index}-{side}.png"
        Image.new("RGB", (150, 210), (shade, 70 + index, 210)).save(library / path)
        paths[side + "_file"] = path
    return paths


def test_device_read_requires_the_card_even_with_corroborating_text(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    app.write_catalogue(tmp_path, [], [dict(card_id="1", batch="test", status="ok")])
    before = app.read_catalogue(tmp_path)
    service = app.CardApp(tmp_path)
    with pytest.raises(app.ApiError, match="images and originals") as error:
        service.device_read_card("1", READING)
    assert error.value.status == 409 and app.read_catalogue(tmp_path) == before


def test_price_refresh_respects_both_faces_when_two_sports_share_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    cards = [("500", "FRAN TARKENTON", "Quarterback"), ("46", "NEIL CLABO", "Punter"),
             ("392", "LLOYD MUMPHORD", "Cornerback")]
    app.write_catalogue(tmp_path, [], [dict(card_id=n, batch="box", status="ok", miscut="review" if n == "500" else "",
                                            **_duplex_files(tmp_path, i))
                                       for i, (n, _, _) in enumerate(cards)])
    service = app.CardApp(tmp_path)
    warning = "Check the set before grading."
    for number, name, position in cards:
        proof = dict(front=name.title(), back=name, number=number, sure=False, twin=False, warning=warning)
        service.device_read_card(number, dict(year="1976", brand="TOPPS", card_number=number, player=name,
                                              player_position=position, identify_note=warning, evidence=proof))
    # Refresh earlier reads after a different sport with overlapping numbers is added.
    sets.add_set(tmp_path, "1976", "Topps", ["Reggie Jackson #500|5.00||", "Dodgers Team #46|2.25||",
                                            "Checklist 265-396 #392|2.26||"], "baseball")
    assert prices.price_library(tmp_path, redo=True) == (2, 0)
    _, rows = app.read_catalogue(tmp_path)
    for row, (number, name, position) in zip(rows, cards, strict=True):
        assert (row["card_number"], row["player"], row["player_position"]) == (number, name, position)
        assert row["card_code"] == f"1976-TOPPS-{number}-{name.split()[-1]}"
        assert row["identify_note"] == warning and not row["price_ungraded"]
        if number == "500":
            assert row["price_note"] == miscut.PRICE_NOTE
        else:
            assert "sport" in row["price_note"]
    checklist = sets.load_checklist(tmp_path)
    assert not sets.load_sets(rows * 2, checklist)
    inventory, = sets.inventory(rows, checklist)
    assert inventory["have"] == 0 and inventory["unknown"] == ["500", "46", "392"]
    cleared = service.update_card("500", {"miscut": ""})
    assert not cleared["price_ungraded"] and "sport" in cleared["price_note"]
    # A full set recheck also retires the unsupported identification.
    service._check_sets()
    assert prices.price_library(tmp_path, redo=True) == (0, 0)
    for held in app.read_catalogue(tmp_path)[1]:
        assert not held.get("card_code") and not held.get("price_ungraded")
        assert held["identify_note"] == match_evidence.SET_UNCONFIRMED


@pytest.mark.parametrize("number,name", [("500", "FRAN TARKENTON"), ("46", "NEIL CLABO"),
                                         ("392", "LLOYD MUMPHORD")])
def test_live_read_cannot_use_another_sports_checklist(tmp_path, monkeypatch, number, name):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    sets.add_set(tmp_path, "1976", "Topps", ["Reggie Jackson #500|5.00||", "Dodgers Team #46|2.25||",
                                            "Checklist 265-396 #392|2.26||"], "baseball")
    app.write_catalogue(tmp_path, [], [dict(card_id=number, status="ok", **_duplex_files(tmp_path, 0))])
    service = app.CardApp(tmp_path)
    proof = dict(front=name.title(), back=name, number=number, sure=False, twin=False, warning="")
    with pytest.raises(app.ApiError) as error:
        service.device_read_card(number, dict(year="1976", brand="TOPPS", card_number=number, player=name,
                                              identify_note="Check the set before grading.", evidence=proof))
    assert error.value.status == 409 and match_evidence.SET_UNCONFIRMED in str(error.value)
    saved, = app.read_catalogue(tmp_path)[1]
    assert not saved.get("card_code") and not saved.get("price_ungraded")


def test_corroborated_readings_select_the_right_sport_and_respect_miscuts(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    sets.add_set(tmp_path, "1976", "Topps", ["Reggie Jackson #500|5||"], "baseball")
    sets.add_set(tmp_path, "1976", "Topps Football", ["Fran Tarkenton #500|2.75|44|210|12.50|4.25|"], "football")
    app.write_catalogue(tmp_path, [], [dict(card_id=cid, batch="test", status="ok",
                                            miscut="review" if cid == "cut" else "", **_duplex_files(tmp_path, i))
                                       for i, cid in enumerate(("cut", "baseball"))])
    service = app.CardApp(tmp_path)
    for cid, player in (("cut", "FRAN TARKENTON"), ("baseball", "REGGIE JACKSON")):
        proof = dict(front=player.title(), back=player, number="500", sure=False, twin=False, warning="")
        service.device_read_card(cid, dict(year="1976", brand="TOPPS", card_number="500", player=player,
                                           evidence=proof))
    _, (cut, baseball) = app.read_catalogue(tmp_path)
    assert cut["brand"] == "TOPPS FOOTBALL" and cut["card_code"] == "1976-TOPPSFOOTBALL-500-TARKENTON"
    assert cut["price_note"] == miscut.PRICE_NOTE and not cut["price_ungraded"]
    assert baseball["brand"] == "TOPPS" and baseball["price_ungraded"] == "5.00"
    assert prices.price_library(tmp_path, redo=True) == (1, 1)
    cleared = service.update_card("cut", {"miscut": ""})
    assert cleared["price_ungraded"] == "2.75" and cleared["price_psa8"] == "12.50"
    assert prices.price_library(tmp_path, redo=True) == (2, 2)
    _, rows = app.read_catalogue(tmp_path)
    listed = sets.load_checklist(tmp_path)
    assert [(s["brand"], s["have"]) for s in sets.inventory(rows, listed)] == [
        ("TOPPS", 1), ("TOPPS FOOTBALL", 1)]
    # Reconcile a reading made before the football guide arrived.
    bare = cut | {"brand": "TOPPS"}
    assert sets.check_identity(bare, listed)["brand"] == "TOPPS FOOTBALL"
    for change in ({"read_number": "501"}, {"read_back": ""}, {"read_front": "OTHER TARKENTON"},
                   {"card_size": "mini"}, {"year": "1975"}, {"read_by": "hand"}, {"brand": "FLEER"}):
        assert not sets.sport_match(bare | change, listed)


def test_qualified_prices_require_a_unique_number_player_and_publisher(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    cards = [("TOPPS", "Baseball Player", "1"), ("TOPPS FOOTBALL", "Football Player", "2"),
             ("TOPPS BASKETBALL", "Basketball Player", "3"), ("TOPPS HOCKEY", "Hockey Player", "4"),
             ("O-PEE-CHEE HOCKEY", "Hockey Player", "5")]
    for brand, name, price in cards:
        sets.add_set(tmp_path, "1979", brand, [f"{name} #18|{price}"])
    app.write_catalogue(tmp_path, [], [dict(card_id=str(i), batch="test", status="ok", **_duplex_files(tmp_path, i))
                                       for i in range(5)])
    service = app.CardApp(tmp_path)
    for i, (brand, player, _) in enumerate(cards):
        proof = dict(front=player.upper(), back=player, number="18", sure=False, twin=False, warning="")
        maker = "OPC" if brand.startswith("O-PEE-CHEE") else "TOPPS"
        service.device_read_card(str(i), dict(year="1979", brand=maker, card_number="18", player=player,
                                              evidence=proof))
    service._check_sets()
    assert prices.price_library(tmp_path, redo=True) == (5, 5)
    _, rows = app.read_catalogue(tmp_path)
    assert [(r["brand"], r["price_ungraded"]) for r in rows] == [(b, p + ".00") for b, _, p in cards]
    # A corroborated name found in two sports cannot choose between their two prices.
    sets.add_set(tmp_path, "1979", "TOPPS BASKETBALL", ["Hockey Player #18|10"])
    bare = rows[3] | {"brand": "TOPPS"}
    listed = sets.load_checklist(tmp_path)
    assert not sets.sport_match(bare, listed)
    assert "sport" in sets.check_identity(bare, listed)["identify_note"]
    assert not prices.guide_prices(bare, prices.load_guide(tmp_path))["price_ungraded"]


@pytest.fixture
def twins(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    monkeypatch.setattr(app, "measured_row", lambda *a: {})
    for brand in ("TOPPS", "TOPPS MINI"):
        sets.add_set(tmp_path, "1975", brand, ["Pete Rose #320|2.50|4|5"], "test")
    for file in ("a", "b", "c", "d"):
        color = (220, 80, 20) if file in ("a", "c") else (130, 45, 100)
        Image.new("RGB", (680, 950), color).save(tmp_path / (file + ".jpg"), dpi=(300, 300))
    original = dict(card_id="original", scanned_at="old", batch="box", front_file="a.jpg", back_file="b.jpg",
                    player="PETE ROSE", card_number="320", year="1975", brand="TOPPS MINI",
                    card_code="1975-TOPPSMINI-320-ROSE", dpi="300", card_size="mini", status="ok")
    scan = dict(card_id="new", batch="box", scanned_at="new", front_file="c.jpg", back_file="d.jpg", dpi="300",
                card_size="mini", status="ok", second_look=duplicates.SECOND_LOOK_WAITING, rescan_stamp="old",
                rescan_target="original", rescan_code=original["card_code"])
    app.write_catalogue(tmp_path, [], [original, scan])
    return app.CardApp(tmp_path)


def test_opposite_edge_view_aligns_each_side_without_touching_files_or_decisions(twins):
    root = twins.library
    blank = {"half_turn": []}
    assert rescan_center.alignment(twins, "new", "original") == blank
    art = Image.new("L", (150, 210), 40)
    art.paste(230, (33, 48, 71, 125))
    art.paste(125, (12, 130, 106, 180))
    for face in ("a", "b", "d"):
        art.save(root / (face + ".jpg"))
    art.rotate(180).save(root / "c.jpg")
    photos = [root / (face + ".jpg") for face in "abcd"]
    before = [path.read_bytes() for path in photos], app.read_catalogue(root)
    assert rescan_center.alignment(twins, "new", "original") == {"half_turn": ["front"]}
    assert ([path.read_bytes() for path in photos], app.read_catalogue(root)) == before
    (root / "c.jpg").unlink()
    art.rotate(180).save(root / "d.jpg")
    assert rescan_center.alignment(twins, "new", "original") == {"half_turn": ["back"]}
    with pytest.raises(app.ApiError):
        rescan_center.alignment(twins, "new", "../outside")
    with pytest.raises(app.ApiError):
        rescan_center.alignment(twins, "new", "unavailable")


def test_ordinary_device_read_with_conflicting_names_cannot_replace_or_rotate_a_card(twins):
    root = twins.library
    before = (root / "a.jpg").read_bytes(), app.read_catalogue(root)
    proof = EVIDENCE | {"back": "HANK AARON"}
    with pytest.raises(app.ApiError, match="different names"):
        twins.device_read_card("original", READING | {"evidence": proof, "front_rotation": 180})
    assert ((root / "a.jpg").read_bytes(), app.read_catalogue(root)) == before


def test_a_device_read_without_the_number_cannot_turn_a_card_into_another_one(twins):
    """Phones that are not updated yet can send a figure of the statistics as the number, with no evidence for it."""
    root = twins.library
    unread = EVIDENCE | {"number": "", "sure": False, "twin": False}
    before = app.read_catalogue(root)
    with pytest.raises(app.ApiError, match="number could not be read on the back") as refused:
        twins.device_read_card("original", READING | {"card_number": "659", "evidence": unread})
    assert refused.value.status == 409 and app.read_catalogue(root) == before
    # The card that it already is stays welcome, and a card without an identity may get its first one.
    same = twins.device_read_card("original", READING | {"brand": "TOPPS MINI", "evidence": unread})
    assert same["card_code"] == "1975-TOPPSMINI-320-ROSE"
    columns, rows = before
    blank = dict.fromkeys(("year", "brand", "card_number", "player", "card_code"), "")
    app.write_catalogue(root, columns, [rows[0] | blank])
    first = twins.device_read_card("original", READING | {"card_number": "659", "evidence": unread})
    assert first["card_number"] == "659" and first["identify_note"]


@pytest.mark.parametrize("in_place", [True, False])
def test_device_read_two_sizes_verified_independent_of_original(twins, in_place):
    # Two different files need a physical-copy decision even if their digests
    # match. Reusing the very same files cannot establish a second observation.
    columns, rows = app.read_catalogue(twins.library)
    if in_place:
        rows[1].update(front_file=rows[0]["front_file"], back_file=rows[0]["back_file"])
    for row in rows:
        for face in ("front", "back"):
            row[face + "_input_sha256"] = scanner_evidence.digest(twins.library / row[face + "_file"])
    app.write_catalogue(twins.library, columns, rows)
    if in_place:
        before = app.read_catalogue(twins.library)
        with pytest.raises(app.ApiError, match="share a file") as caught:
            twins.device_read_card("new", READING)
        assert caught.value.status == 409 and app.read_catalogue(twins.library) == before
        assert not rescan_center.join(twins, app.Job("Again", False))
        assert not app.read_catalogue(twins.library)[1][1].get("same_as")
        return
    result = twins.device_read_card("new", READING)
    assert result["brand"] == "TOPPS MINI" and result["read_size"] == "mini"
    assert not result["same_as"] and duplicates.pending(result)
    assert "physical copy" in result["rescan_reason"]
    assert result["price_ungraded"] == "2.50"
    assert not result["identify_note"]
    assert not rescan_center.join(twins, app.Job("Again", False))


def test_independent_size_and_identity_match_does_not_prove_the_copy(twins):
    result = twins.device_read_card("new", READING)
    assert result["brand"] == "TOPPS MINI" and result["read_size"] == "mini"
    assert result["price_ungraded"] == "2.50" and not result["identify_note"]
    assert not result["same_as"] and duplicates.pending(result)
    assert "physical copy" in result["rescan_reason"]


@pytest.mark.parametrize("issue", ["front", "back", "number", "rival", "weak", "dpi", "camera", "changed", "two"])
def test_device_read_keeps_unsupported_pairs_separate(twins, issue):
    columns, rows = app.read_catalogue(twins.library)
    proof = EVIDENCE.copy()
    if issue == "two":
        rows.insert(1, rows[0] | {"card_id": "other"})
    elif issue == "camera":
        rows[-1]["capture_source"] = "photo"
    elif issue == "changed":
        rows[0]["scanned_at"] = "replaced"
    elif issue == "dpi":
        Image.new("RGB", (750, 1050), (100, 80, 20)).save(twins.library / "d.jpg", dpi=(300, 300))
        assert match_evidence.scan_size(twins.library, rows[-1]) == "conflict"
    elif issue == "weak":
        proof["sure"] = False
    elif issue == "rival":
        proof["warning"] = "Another card may match."
    else:
        proof[issue] = {"front": "", "back": "OTHER PLAYER", "number": "12"}[issue]
    app.write_catalogue(twins.library, columns, rows)
    if issue in ("changed", "two"):
        # Neither a stale target nor two records sharing its files can accept a read.
        before = app.read_catalogue(twins.library)
        with pytest.raises(app.ApiError) as error:
            twins.device_read_card("new", READING | {"evidence": proof})
        assert error.value.status == 409 and str(error.value)
        assert app.read_catalogue(twins.library) == before
        assert before[1][-1]["second_look"] == duplicates.SECOND_LOOK_WAITING
        assert not before[1][-1].get("same_as")
        if issue == "changed":
            assert "original changed" in str(error.value)
            rows[0]["scanned_at"] = "old"
        else:
            # Keep both copies and their identities. Use independently captured faces.
            for side, color in (("front", (221, 81, 21)), ("back", (131, 46, 101))):
                path = f"other-{side}.jpg"
                Image.new("RGB", (680, 950), color).save(twins.library / path, dpi=(300, 300))
                rows[1][side + "_file"] = path
        app.write_catalogue(twins.library, columns, rows)
    result = twins.device_read_card("new", READING | {"evidence": proof})
    assert result["second_look"] == "review" and not result["same_as"] and result["rescan_reason"]
    if issue == "two":
        assert result["read_size"] == "mini"
    if issue == "camera":
        assert not result["read_size"]
    assert app.read_catalogue(twins.library)[1][0]["brand"] == "TOPPS MINI"


def test_contradictory_reader_and_weak_box_hint(twins):
    cols, rows = app.read_catalogue(twins.library)
    scan = rows[-1]
    scan.update(card_code=rows[0]["card_code"], player="PETE ROSE", brand="TOPPS MINI", card_number="320",
                year="1975", read_front="PETE ROSE", read_back="OTHER PLAYER", read_number="320",
                read_source="reader")
    app.write_catalogue(twins.library, cols, rows)
    rescan_center.join(twins, app.Job("Combine", False))
    assert "different names" in app.read_catalogue(twins.library)[1][-1]["rescan_reason"]
    assert not match_evidence.box_hint(rows, scan)
    stack = [rows[0] | {"card_id": str(i)} for i in range(6)]
    hint = match_evidence.box_hint(stack + [scan], scan)
    assert hint == dict(year="1975", brand="TOPPS MINI", count=6, total=6)
    assert not match_evidence.box_hint(stack + [scan] + [r | {"year": "1974"} for r in stack], scan)


def test_bad_payload_does_not_mutate_the_card(twins):
    original = app.read_catalogue(twins.library)
    for invalid in ([], {"sure": True}, EVIDENCE | {"number": 320}, EVIDENCE | {"twin": "yes"}):
        with pytest.raises(app.ApiError):
            twins.device_read_card("new", READING | {"evidence": invalid})
    assert app.read_catalogue(twins.library) == original
