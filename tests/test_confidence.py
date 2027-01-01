"""A scan ceiling is a limit on a prediction. Neither is a human reference grade."""

import json

import pytest
from PIL import Image, ImageDraw

from card_grading import app, app_cards, capture, centering, condition, confidence, grader, prices, scan_backing, scans


def measured(**changes):
    row = {"card_id": "one", "front_file": "f.png", "back_file": "b.png", "dpi": "600",
            "corners_seen": "4", "back_corners_seen": "4", "centering_worst": "56", "condition_grade": "8",
            "condition_note": "front top-left corner discoloured", "feed_edge_ceilings": "[]"} | changes
    if row.get("ai_grade"):
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    return row


def review(**changes):
    return app_cards.card_view(measured(**changes))["grade_review"]


def test_ceiling_is_never_used_as_a_prediction_or_compared_to_the_owners_grade():
    r = review(own_grade="10")
    assert r["prediction"] is None and r["within_one"] is None and r["ceiling"] == 8
    assert not r["conflict"] and r["level"] == "high" and r["action"] == "inspect"
    assert "discolouration on the front top-left corner" in r["limiter"]
    assert "centring at 74/26" in review(centering_worst="74")["limiter"]


def test_disagreement_only_goes_one_way_and_preserves_the_model_and_catalogue():
    row = measured(ai_grade="9", ai_probs=grader.format_probs({8: .10, 9: .65, 10: .25}), own_grade="6")
    before = row.copy()
    view = app_cards.card_view(row)
    r = view["grade_review"]
    assert row == before and prices.primary_grade(row) == 6
    assert view["ai_grade"] == "9" and view["scan_grade"] == "8"
    assert r["conflict"] and r["level"] == "low" and r["within_one"] == 1
    assert r["action"] == "inspect"
    assert any("exceeds" in warning for warning in r["warnings"])
    lower = review(ai_grade="6", ai_probs=grader.format_probs({5: .2, 6: .4, 7: .2, 8: .2}))
    assert lower["level"] == "high" and not lower["conflict"] and lower["within_one"] == .8
    assert review(ai_grade="6", ai_probs=grader.format_probs({4: .25, 6: .5, 8: .25}))["level"] == "moderate"
    assert review(ai_grade="6", ai_probs=grader.format_probs({4: .3, 6: .4, 8: .3}))["level"] == "low"
    assert review(ai_grade="6", ai_probs="broken")["level"] == "moderate"


@pytest.mark.parametrize(("fields", "level", "action"), [
    ({"dpi": "300"}, "moderate", "optional"),
    ({"corners_seen": "3", "back_corners_seen": "2"}, "moderate", "optional"),
    ({"corners_seen": "1"}, "low", "rescan"),
    ({"back_file": "", "back_corners_seen": ""}, "low", "rescan"),
    ({"back_corners_seen": "0"}, "low", "rescan"),
    ({"feed_edge_ceilings": "null"}, "low", "rescan"),
    ({"feed_edge_ceilings": "[8]"}, "moderate", "inspect"),
    ({"feed_edge_ceilings": "[8,5,null]"}, "low", "rescan"),
    ({"feed_edge_ceilings": ""}, "low", "measure"),
    ({"feed_edge_ceilings": "[7,6]"}, "low", "measure"),
    ({"feed_edge_ceilings": "[false]"}, "low", "measure"),
    ({"feed_edge_ceilings": "malformed"}, "low", "measure"),
    ({"condition_grade": "", "corners_seen": "0"}, "unrated", "rescan"),
    ({"centering_worst": "", "ai_grade": "7", "corners_seen": "1"}, "low", "rescan"),
])
def test_confidence_and_next_step(fields, level, action):
    r = review(**fields)
    assert (r["level"], r["action"]) == (level, action)


def test_unmeasured_or_missing_images_never_create_a_grade():
    new = {"card_id": "one"}
    assert not app_cards.is_stale(new)
    assert app_cards.card_view(new)["grade_review"]["action"] == "rescan"
    r = app_cards.card_view(new | {"front_file": "one.png"})["grade_review"]
    assert r["level"] == "unrated" and r["action"] == "measure" and r["ceiling"] is None
    assert app_cards.is_stale(measured(feed_edge_ceilings=""))
    assert not app_cards.is_stale(measured(feed_edge_ceilings="[8,null]"))


def test_all_tied_edges_are_checked_on_both_sides_and_unavailable_counts_as_an_outcome(monkeypatch):
    f, b = Image.new("RGB", (125, 170)), Image.new("RGB", (125, 170))
    seen = []
    monkeypatch.setattr(centering, "scan_start_candidates",
                        lambda im: ("left", "right") if im is f else ("top", "bottom"))
    centre = centering.Centering(10, 10, 10, 10)
    monkeypatch.setattr(centering, "measure_centering", lambda im, edge: centre)

    def evaluate(scans, dpi, *, feed_edges):
        seen.append(feed_edges[0])
        limit = {("left", "bottom"): 8, ("right", "top"): None, ("right", "bottom"): 5}
        return condition.Condition(limit[feed_edges[0]], (), None, None)

    monkeypatch.setattr(condition, "assess_scans", evaluate)
    scan = (f, b, True, centre, 300)
    outcomes = confidence.check_edges([scan], 300, 8)
    assert seen == [("left", "bottom"), ("right", "top"), ("right", "bottom")]
    assert json.loads(outcomes) == [8, None, 5]
    assert review(feed_edge_ceilings=outcomes)["edge_status"] == "sensitive"
    assert review(condition_grade="", feed_edge_ceilings="[null,8]")["edge_status"] == "sensitive"
    assert confidence.check_edges([scan] * 3, 300, 8) == "null"
    assert len(seen) == 3


def checked_readings(root, first, *peers):
    """Compare all measured fields after independently verifying each source receipt."""
    data = app_cards.measured_row(root, first, peers)
    receipts = data.pop(scan_backing.MEASURE_MEDIA).split("|")
    sources = [grader.measurement_source(root, row) for row in (first, *peers)]
    assert all(sources)
    assert receipts == sorted(grader.measurement_seal(source, row, data, linked=bool(peers))
                              for source, row in zip(sources, (first, *peers), strict=True))
    return data


def test_duplex_measurement_and_combining_complementary_rescans(tmp_path):
    (tmp_path / "images").mkdir()
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    card.paste((150, 40, 40), (40, 40, 710, 1010))
    scan = Image.new("RGB", (778, 1078), (198, 207, 215))
    scan.paste(card, (14, 14))
    scan.paste((196, 131, 89), (121, 87, 377, 431))
    scan.save(tmp_path / "images/f.png")
    back = scan.copy()
    back.paste((30, 55, 92), (222, 255, 506, 889))
    back.save(tmp_path / "images/b.png")
    row = measured(front_file="images/f.png", back_file="images/b.png")
    app_cards.measure_centering(tmp_path, [row])
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    assert row["feed_edge_ceilings"] == "[]" and prices.scan_grade(row) == 10
    assert app_cards.card_view(row)["grade_review"]["level"] == "high"
    scan.crop((14, 0, 778, 1078)).save(tmp_path / "images/first.png")
    scan.crop((0, 0, 764, 1078)).save(tmp_path / "images/second.png")
    back.crop((14, 0, 778, 1078)).save(tmp_path / "images/first-b.png")
    back.crop((0, 0, 764, 1078)).save(tmp_path / "images/second-b.png")
    first = measured(front_file="images/first.png", back_file="images/first-b.png", note=capture.NOTE_CUT_OFF)
    second = measured(card_id="two", front_file="images/second.png", back_file="images/second-b.png",
                      note=capture.NOTE_CUT_OFF)
    for side in (first, second):
        solo = app_cards.measured_row(tmp_path, side)
        assert solo["back_corners_seen"] == solo["corners_seen"] == "2"
    joined = app_cards.measured_row(tmp_path, first, (second,))
    assert joined["back_corners_seen"] == joined["corners_seen"] == "4"
    assert joined["feed_edge_ceilings"] == "[]"
    app_cards.sides_changed(row, read_again=False)
    assert not row["feed_edge_ceilings"] and not row["back_corners_seen"]


def drawn(folder, name, scale=1, box=(0, 0, 778, 1078), *, worn=False, turn=0, dpi=None):
    """A scan of a card with its picture a little off centre and a print that tells top from bottom."""
    (folder / "images").mkdir(exist_ok=True)
    if "/" not in name:
        name = f"images/{name}"
    scan = Image.new("RGB", (778 * scale, 1078 * scale), (198, 207, 215))
    draw = ImageDraw.Draw(scan)
    for colour, *place in (((245, 245, 238), 14, 14, 764, 1064), ((150, 40, 40), 48, 58, 716, 1020),
                           ((245, 198, 16), 130, 150, 330, 480), ((22, 11, 82), 420, 640, 640, 900)):
        draw.rectangle([n * scale - (i > 1) for i, n in enumerate(place)], fill=colour)
    if worn:
        draw.polygon([(14 * scale, 14 * scale), (19 * scale, 14 * scale), (14 * scale, 19 * scale)], (198, 207, 215))
        draw.polygon([(763 * scale, 14 * scale), (756 * scale, 14 * scale), (763 * scale, 21 * scale)], (198, 207, 215))
    def save(path):
        image = scan.crop([n * scale for n in box]).rotate(turn, expand=True)
        image.save(folder / path, **({"dpi": (dpi, dpi)} if dpi else {}))

    save(name)
    # Preserve the same physical geometry while giving the second face different artwork.
    draw.rectangle([n * scale for n in (220, 190, 300, 435)], fill=(40, 115, 58))
    back = name.removesuffix(".png") + "-reverse.png"
    save(back)
    return {"front_file": name, "back_file": back}


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_second_look_is_measured_the_same_way_up_as_the_first(tmp_path, turn):
    """It goes in with the other long edge first, so its left border lies where the first scan has the right one."""
    first = measured(**drawn(tmp_path, "first.png", worn=True), dpi="300")
    again = measured(**drawn(tmp_path, "again.png", worn=True, turn=turn), dpi="300", card_id="two",
                     duplicate="rescan", same_as="one")
    alone = checked_readings(tmp_path, first)
    assert alone["centering_left_right"] == "41/59"
    assert "front top-right corner worn back 0.52 mm" in alone["condition_note"]
    together = checked_readings(tmp_path, first, again)
    assert together.pop("condition_note").endswith("seen in 2 scans") and alone.pop("condition_note")
    assert together == alone
    # ... as the card lies in its first scan, also when the catalogue holds the other one before it
    rows = [again, first]
    app_cards.measure_centering(tmp_path, rows, rows)
    assert [row["centering_left_right"] for row in rows] == ["41/59"] * 2
    # and two scans of one card have the same borders, whichever way they lie
    assert app_cards.borders_apart(tmp_path, first, again) < .05


def test_linked_feeder_crops_count_each_physical_corner_once(tmp_path):
    for face, path in drawn(tmp_path, "card.png").items():
        with Image.open(tmp_path / path) as card:
            for name, turn in (("first", 0), ("opposite", 180)):
                # Each raw scan starts hard against row zero, whichever end went in first.
                image = card.rotate(turn).crop((0, 14, *card.size))
                scans.mark_edge(image, "top")
                image.save(tmp_path / f"images/{name}-{face}.jpg", quality=100, comment=image.info["comment"])
    first = measured(front_file="images/first-front_file.jpg", back_file="images/first-back_file.jpg", dpi="300",
                     note=capture.NOTE_CUT_OFF)
    assert not app_cards.measured_row(tmp_path, first | {"back_file": first["front_file"]})
    repeat = first | {"card_id": "two", "duplicate": "rescan", "same_as": "one"}
    opposite = repeat | {"front_file": "images/opposite-front_file.jpg", "back_file": "images/opposite-back_file.jpg"}
    same = app_cards.measured_row(tmp_path, first, (repeat,))
    assert same["corners_seen"] == same["back_corners_seen"] == "2"
    for a, b in ((first, opposite), (opposite, first)):
        joined = app_cards.measured_row(tmp_path, a, (b,))
        assert joined["corners_seen"] == joined["back_corners_seen"] == "4"
        assert len({s for s in joined["measured_sites"].split("|") if s.endswith("corner")}) == 8


def test_a_ten_takes_every_front_corner_from_a_fine_scan(tmp_path):
    first = measured(**drawn(tmp_path, "first.png", box=(14, 0, 778, 1078)), dpi="300", note=capture.NOTE_CUT_OFF)
    again = measured(**drawn(tmp_path, "again.png", 2, (0, 0, 764, 1078)), dpi="600", note=capture.NOTE_CUT_OFF,
                     card_id="two", duplicate="rescan", same_as="one")
    row = first | app_cards.measured_row(tmp_path, first, (again,))
    assert (row["corners_seen"], row["back_corners_seen"], prices.scan_grade(row)) == ("4", "4", 9)
    assert row["condition_note"].startswith("nothing found at the front top-right corner and the front bottom-right ")
    assert "limited image resolution" in app_cards.card_view(row)["grade_review"]["limiter"]
    assert confidence.review(row, 600, {})["edge_status"] != "pending"
    # the card stays on the list of those to look at more closely
    row.update(price_ungraded="5", price_psa9="400", price_product=prices.BY_HAND)
    settings = {"fee": 25, "min_gain": 20}
    assert app_cards.closer_look(row, settings, 600) == "2 of 4 front corners seen at 500 dpi or more"
    # ... until a fine scan has shown the other two as well
    last = measured(**drawn(tmp_path, "last.png", 2, (14, 0, 778, 1078)), dpi="600", note=capture.NOTE_CUT_OFF,
                    card_id="three", duplicate="rescan", same_as="one")
    row.update(app_cards.measured_row(tmp_path, first, (again, last)))
    assert row["condition_grade"] == "10"  # Combined observations remain available.
    assert prices.scan_grade(row) is None and app_cards.closer_look(row, settings, 600) == ""
    assert not grader.batch_eligible(row)  # The actual pair here is still a cropped 300 dpi scan.


@pytest.mark.parametrize("reverse", [False, True])
def test_a_fine_front_does_not_claim_coarse_back_corners(tmp_path, reverse):
    sharp = measured(**drawn(tmp_path, "sharp.png", 2, dpi=600))
    coarse = measured(**drawn(tmp_path, "coarse.png", dpi=300), dpi="300", card_id="two")
    path = tmp_path / sharp["back_file"]
    with Image.open(path) as image:
        clipped = image.crop((0, 28, *image.size))
    clipped.save(path, dpi=(600, 600))
    a, b = (coarse, sharp) if reverse else (sharp, coarse)
    row = sharp | app_cards.measured_row(tmp_path, a, (b,))
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    assert prices.scan_grade(row) == 9
    assert [site for site in row["measured_sites"].split("|") if "(coarse)" in site] == [
        "back top-left corner (coarse)", "back top-right corner (coarse)"]
    review = confidence.review(row, 600, {})
    assert review["level"] == "moderate" and "coarser scan" in review["explanation"]["support"]
    row.update(price_ungraded="5", price_psa9="400", price_product=prices.BY_HAND)
    assert app_cards.closer_look(row, {"fee": 25, "min_gain": 20}, 600) == "2 of 4 back corners seen at 500 dpi or more"


def test_upsampled_back_is_not_high_resolution(tmp_path):
    row = measured(**drawn(tmp_path, "sharp.png", 2, dpi=600), dpi="")
    row["back_file"] = drawn(tmp_path, "coarse.png", dpi=300)["back_file"]
    measured_pair = app_cards.measured_row(tmp_path, row)
    assert measured_pair["back_corners_seen"] == "4" and prices.scan_grade(measured_pair) == 9
    assert measured_pair["measured_sites"].count("corner (coarse)") == 4


def test_possibly_clipped_plain_width_is_disclosed_until_the_opposite_pass(tmp_path):
    first = measured(**drawn(tmp_path, "first.png", 2, (14, 0, 778, 1078)), note=capture.NOTE_CUT_OFF)
    other = measured(**drawn(tmp_path, "other.png", 2, (0, 0, 764, 1078)), note=capture.NOTE_CUT_OFF, card_id="two")
    alone = app_cards.measured_row(tmp_path, first)
    assert alone["centering_cropped"] == "left" and not alone.get("centering_inferred")
    r = confidence.review(first | alone, 600, {})
    assert "left border" in r["explanation"]["factors"][0]["detail"]
    assert any("provisional" in w for w in r["warnings"])
    assert not app_cards.measured_row(tmp_path, first, (other,)).get("centering_cropped")


def test_a_picture_that_states_no_resolution_is_measured_by_the_card_it_shows(tmp_path):
    """At a made-up 300 dpi the wear on a phone picture came out two to four times too large."""
    known = checked_readings(tmp_path, measured(**drawn(tmp_path, "scan.png", 2, worn=True), dpi="600"))
    for scale in (1, 2, 4):
        row = measured(**drawn(tmp_path, f"photo{scale}.png", scale, worn=True), dpi="", capture_source="photo")
        found = app_cards.measured_row(tmp_path, row)
        assert prices.scan_grade(found) == prices.scan_grade(known)
        assert float(found["corner_wear"]) == pytest.approx(float(known["corner_wear"]), abs=.03)
    stated = measured(**drawn(tmp_path, "stated.png", 2, worn=True, dpi=600), dpi="")
    assert checked_readings(tmp_path, stated) == known
    # ... each of its two pictures by itself: the back was taken from closer by
    row = measured(front_file="images/photo2.png", back_file="images/photo4.png", dpi="", capture_source="photo")
    found = app_cards.measured_row(tmp_path, row)
    assert found["back_corners_seen"] == "4"
    assert float(found["corner_wear"]) == pytest.approx(float(known["corner_wear"]), abs=.03)
    # how fine the picture is stays unknown, so it cannot tell a 10 from a 9
    clean = app_cards.measured_row(tmp_path, measured(**drawn(tmp_path, "images/clean.png", 4), dpi=""))
    assert (clean["corners_seen"], prices.scan_grade(clean)) == ("4", 9)
    assert clean["condition_note"].startswith("nothing found at a resolution that is not known")
    with Image.open(tmp_path / "images/clean.png") as image:
        assert app_cards.card_dpi({}, image) == (4312 / 3.5, False)
        assert app_cards.card_dpi({"brand": "Topps Mini"}, image) == (4312 / 3.125, False)
        # a scan of the other side is a better ruler: cards of other sizes are not 3.5 inches long
        for length, dpi in ((1125, 300), (2250, 600)):
            other = Image.new("RGB", (length * 2 // 3, length))
            assert app_cards.card_dpi({}, image, other) == (4312 / 3.5, False)
            other.info["dpi"] = (dpi, dpi)
            assert app_cards.card_dpi({}, image, other) == (4312 / 3.75, False)
            assert app_cards.card_dpi({}, other, image) == (dpi, True)


@pytest.mark.parametrize("front, back, dpi", [
    ((1, 300), (3, None), ""), ((1, 300), (3, None), "300"), ((3, None), (1, 300), ""), ((2, 600), (1, 300), "")])
def test_a_photo_beside_a_scan_is_measured_at_its_own_scale(tmp_path, front, back, dpi):
    """The limit of a card does not change when one of its sides is taken again with a phone."""
    scans = app_cards.measured_row(tmp_path, measured(**drawn(tmp_path, "scan.png", 1, worn=True, dpi=300), dpi="300"))
    files = {f"{side}_file": drawn(tmp_path, f"{side}.png", scale, worn=True, dpi=stated)["front_file"]
             for side, (scale, stated) in (("front", front), ("back", back))}
    # (the catalogue may still have the resolution of the scan for both, from an upload of long ago)
    found = app_cards.measured_row(tmp_path, measured(**files, dpi=dpi, capture_source="photo"))
    assert prices.scan_grade(found) == prices.scan_grade(scans)
    assert float(found["corner_wear"]) == pytest.approx(float(scans["corner_wear"]), abs=.03)
    assert (found["corners_seen"], found["back_corners_seen"]) == ("4", "4")


def inspected(library, row, side):
    app.write_catalogue(library, list(row), [row])
    app.save_settings(library, {"auto": False, "notify": False})
    return app.CardApp(library).inspect_boundary(row["card_id"], side, with_defects=True)


@pytest.mark.parametrize("front, back", [((2, None), (3, None)), ((3, None), (2, None)), ((1, 300), (3, None))])
def test_the_inspector_shows_the_limit_that_is_saved_of_two_pictures_of_different_sizes(tmp_path, front, back):
    (tmp_path / "images").mkdir()
    files = {f"{side}_file": drawn(tmp_path, f"images/{side}.png", scale, worn=True, dpi=stated)["front_file"]
             for side, (scale, stated) in (("front", front), ("back", back))}
    row = measured(**files, dpi="", capture_source="photo", status="ok", batch="box01", position="1")
    app_cards.measure_centering(tmp_path, [row])
    for side in ("front", "back"):
        assert str(inspected(tmp_path, row, side)["defects"]["ceiling"]) == row["scan_grade"]


def test_the_inspector_measures_the_limit_of_a_photo_at_the_scale_of_the_scan_beside_it(tmp_path):
    """The tip is 0.41 mm short at the scale of the front, a 6, and 0.40 mm on the photo as it is, a 7."""
    (tmp_path / "images").mkdir()
    front = drawn(tmp_path, "images/front.png", dpi=300)["front_file"]
    back = drawn(tmp_path, "images/back.png", 3)["back_file"]
    with Image.open(tmp_path / back) as photo:
        ImageDraw.Draw(photo).polygon([(2289, 42), (2272.5, 42), (2289, 58.5)], (198, 207, 215))
        photo.save(tmp_path / back)
    row = measured(front_file=front, back_file=back, dpi="", capture_source="photo", status="ok", batch="box01",
                   position="1")
    app_cards.measure_centering(tmp_path, [row])
    for side in ("front", "back"):
        found = inspected(tmp_path, row, side)
        report = found["defects"]
        assert str(report["ceiling"]) == row["scan_grade"] == "6"
        assert report["limiters"] == [{"side": "back", "metric": "wear", "location": "top-right"}]
    # what is marked on the photo is measured on the photo
    assert (found["width"], found["height"]) == (2334, 3234) and found["corners"]["tr"]["wear_mm"] < .4
    assert report["corners"]["tr"]["without_wear"] == 9
    assert [entry["region"] for entry in report["evidence"]["review"]] == ["tr"]


@pytest.mark.parametrize(("worst", "shape", "limits", "binding"), [
    ("76", "8", [6, 8], [True, False]),
    ("70", "8", [8, 8], [True, True]),
    ("60", "7", [10, 7], [False, True]),
    ("54", "10", [10, 10], [False, False]),
    ("", "8", [None, 8], [False, False]),
    ("82", "", [5, None], [False, False]),
    ("", "", [None, None], [False, False]),
    ("nan", "13", [None, None], [False, False]),
    ("inf", "0", [None, None], [False, False]),
    ("75.1", "9", [6, 9], [True, False]),
    ("36", "9", [None, 9], [False, False]),
])
def test_explanation_uses_both_actual_limits_including_ties_and_incomplete_scans(worst, shape, limits, binding):
    result = review(centering_worst=worst, condition_grade=shape)
    factors = result["explanation"]["factors"]
    assert [factor["limit"] for factor in factors] == limits
    assert [factor["binding"] for factor in factors] == binding
    assert result["ceiling"] == (None if None in limits else min(limits))
    assert result["prediction"] is None
    if worst == "76":
        assert "76/24" in factors[0]["detail"] and "Grade 7 needs 75/25" in factors[0]["detail"]
    if None in limits:
        assert "needs both" in result["explanation"]["basis"]


def test_why_explains_each_source_and_evidence_independently():
    probs = grader.format_probs({7: .10, 8: .25, 9: .60, 10: .05})
    model = review(ai_grade="9", ai_probs=probs)
    assert "60%" in model["explanation"]["basis"]
    assert "exceeds" in model["explanation"]["support"]
    owner = review(own_grade="10", ai_grade="9", ai_probs=probs)
    assert "You set 10" in owner["explanation"]["basis"]
    assert "exceeds the measured limit of 8" in owner["explanation"]["basis"]
    assert owner["explanation"]["factors"] == model["explanation"]["factors"]
    assert "saved measurements" in review(feed_edge_ceilings="")["explanation"]["support"]
    assert "you already have" in review(feed_edge_ceilings="")["explanation"]["outlook"]
    assert "limit stays at 6" in review(centering_worst="76", corners_seen="2")["explanation"]["outlook"]
    assert "unlikely" in review()["explanation"]["outlook"]


@pytest.mark.parametrize(("face", "name", "code"), [
    ("front", "top-left", "tl"), ("front", "bottom-right", "br"),
    ("back", "top-right", "tr"), ("back", "bottom-left", "bl"),
])
def test_grade_links_the_recorded_corner_not_a_second_or_unknown_finding(face, name, code):
    note = f"{face} {name} corner worn back 0.17 mm; back top-left corner discoloured"
    factor = review(condition_note=note)["explanation"]["factors"][1]
    assert (factor["side"], factor["corner"]) == (face, code)
    assert "corner" not in review(condition_note="back unknown corner discoloured")["explanation"]["factors"][1]
    assert "corner" not in review(condition_grade="10", condition_note=note)["explanation"]["factors"][1]


def test_incomplete_corner_limit_opens_the_face_that_needs_inspection():
    old = review(condition_grade="9", condition_note="only 2 of the front's 4 corners were seen",
                 corners_seen="2", back_corners_seen="", feed_edge_ceilings="")
    factor = old["explanation"]["factors"][1]
    assert factor["detail"] == "Only 2 of 4 front corners measured."
    assert factor["side"] == "front" and factor["binding"]
    assert "back" in old["explanation"]["support"] and old["action"] == "measure"
    reverse = review(condition_grade="9", condition_note=condition.NOTE_CUT_OFF, back_corners_seen="3")
    factor = reverse["explanation"]["factors"][1]
    assert factor["detail"] == "Only 3 of 4 back corners measured." and factor["side"] == "back"
    uncertain = review(condition_grade="9", condition_note=condition.NOTE_CUT_OFF, back_corners_seen="")
    assert uncertain["explanation"]["factors"][1]["side"] == ""
    photo = review(capture_source="photo", feed_edge_ceilings="")
    assert "scanner" not in photo["explanation"]["support"]


def test_grade_provenance_follows_a_mixed_scan_group_and_points_to_the_measured_face():
    wear = "back top-right corner worn back 0.17 mm"
    rows = [measured(condition_note=wear), measured(card_id="other"),
            measured(card_id="camera", capture_source="photo", duplicate="rescan", same_as="one")]
    photos = app_cards.photo_groups(rows)
    assert photos == {"camera", "one"}
    assert "0.17 mm" in review(condition_note=wear)["limiter"]
    for result in (review(condition_note=wear, capture_source="photo"),
                   app_cards.card_view(rows[0], has_photo=True)["grade_review"]):
        assert result["dpi"] is None and result["level"] != "high"
        assert " mm" not in str(result["explanation"]) + result["limiter"]
        factor = result["explanation"]["factors"][1]
        assert factor["side"] == "back" and factor["area"] == "corners"
        assert "wear on the back top-right corner" in factor["detail"]
    assert review(condition_note="front right border marked")["explanation"]["factors"][1]["area"] == "edges"
    assert review(back_corners_seen="")["action"] == "measure"


def test_unmanaged_pair_has_no_measurement_receipt_even_when_both_images_exist(tmp_path):
    valid = measured(**drawn(tmp_path, "scan.png", 2, dpi=600))
    other = measured(card_id="two", **drawn(tmp_path, "copy.png", 2, dpi=600))
    for side in ("front_file", "back_file"):
        (tmp_path / other[side]).rename(tmp_path / measured()[side])
    outside = measured(card_id="two")
    assert not grader.measurement_source(tmp_path, outside)
    for row, peers in ((outside, ()), (valid, (outside,)), (outside, (valid,))):
        assert app_cards.measured_row(tmp_path, row, peers) == {scan_backing.COLUMN: "missing"}
