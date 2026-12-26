"""A second physical copy, a camera photo or a conflicting side always needs a decision."""

import pytest
from PIL import Image

from card_grading import app, capture, duplicates, match_evidence, rescan_center, sets

EVIDENCE = dict(front="PETE ROSE", back="PETE ROSE", number="320", sure=True, twin=True, warning="")
READING = dict(year="1975", brand="TOPPS", card_number="320", player="PETE ROSE", evidence=EVIDENCE,
               identify_note="The card comes in two sizes.", read_by="Mac")


@pytest.fixture
def twins(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    monkeypatch.setattr(app, "measured_row", lambda *a: {})
    for brand in ("TOPPS", "TOPPS MINI"):
        sets.add_set(tmp_path, "1975", brand, ["Pete Rose #320|2.50|4|5"], "test")
    for file in ("a", "b", "c", "d"):
        Image.new("RGB", (680, 950), (220, 80, 20)).save(tmp_path / (file + ".jpg"), dpi=(300, 300))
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


def test_device_read_two_sizes_verified_independent_of_original(twins):
    result = twins.device_read_card("new", READING)
    assert result["brand"] == "TOPPS MINI" and result["read_size"] == "mini"
    assert result["same_as"] == "original" and result["duplicate"] == "rescan"
    assert result["price_ungraded"] == "2.50"
    assert not result["identify_note"]
    assert not rescan_center.join(twins, app.Job("Again", False))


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
