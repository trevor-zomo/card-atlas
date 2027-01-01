"""Protect a saved product and the original price evidence through review and local refresh."""

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    capture,
    cleanup,
    identify,
    identity_drafts,
    identity_review,
    offline,
    pricedb,
    prices,
    sets,
)
from independent_faces import independent_faces

BARE = dict(year="1996", brand="TOPPS", card_number="138", player="ALEX SMITH")
BASE = BARE | {"brand": "TOPPS BASKETBALL"}
CHROME = BARE | {"brand": "TOPPS CHROME BASKETBALL"}
PROOF = dict(front="ALEX SMITH", back="ALEX SMITH", number="138", sure=False, twin=False, warning="")


@pytest.fixture
def studio(tmp_path, monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("No scanner or reader may be contacted")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(capture, "scan_pages", unexpected)
    monkeypatch.setattr(identify, "_ask", unexpected)
    (tmp_path / "images").mkdir()
    for side in ("front", "back"):
        color = "red" if side == "front" else "blue"
        Image.new("RGB", (300, 420), color).save(tmp_path / "images" / f"{side}.jpg")
    sets.add_sets(tmp_path, [
        ("1996", "Topps Basketball", ["Alex Smith #138|3|20|55"] +
         [f"Other Player #{n}|1" for n in range(1, 8)], "base"),
        ("1996", "Topps Chrome Basketball", ["Alex Smith #138|50|110|700"], "chrome"),
    ])
    blank = dict(front_file="images/front.jpg", back_file="images/back.jpg", batch="box", status="ok",
                 scanned_at="old")
    rows = [blank | dict(card_id="a")]
    for i in range(1, 8):
        rows.append(blank | BASE | dict(card_id=str(i), card_number=str(i), player="OTHER PLAYER",
                                        read_by=identify.BY_HAND, card_code=f"1996-TOPPSBASKETBALL-{i}-PLAYER"))
    # The seven checklist peers are different cards in the same batch.
    catalogue = [rows[0], *(independent_faces(tmp_path, r) for r in rows[1:])]
    assert not activity.shared_images(tmp_path, catalogue)
    app.write_catalogue(tmp_path, [], catalogue)
    api = app.CardApp(tmp_path)
    yield api
    api.close()


def saved(api):
    return app.read_catalogue(api.library)[1][0]


def summary(row):
    return {k: row.get(k, "") for k in ("brand", "card_code", "price_ungraded", "identify_note")}


@pytest.mark.parametrize("source", ["device", "hand", "library"])
def test_reread_preserves_a_known_series(studio, monkeypatch, source):
    api = studio
    if source == "hand":
        api.update_card("a", CHROME)
    else:
        api.device_read_card("a", CHROME | dict(evidence=PROOF))
    before = saved(api)
    assert before["brand"] == CHROME["brand"] and before["price_ungraded"] == "50.00"
    if source == "device":
        with pytest.raises(app.ApiError) as err:
            api.device_read_card("a", BARE | dict(evidence=PROOF))
        assert err.value.status == 409 and "share a file" not in str(err.value)
    else:
        def local_result(row, *args, **kwargs):
            assert source == "library" and row["card_id"] == "a"
            evidence = dict(card_code="1996-TOPPS-138-SMITH", read_by="mocked", identify_note="",
                            read_front=BARE["player"], read_back=BARE["player"], read_number="138",
                            read_source="reader")
            return BARE | evidence, {}, ""

        monkeypatch.setattr(identify, "_identify_row", local_result)
        identify.identify_library(api.library, redo=True, workers=1, turn_images=False)
    immediate = saved(api)
    api._check_sets()
    prices.price_library(api.library, redo=True)
    after = saved(api)
    for row in [immediate, after]:
        assert summary(row) == summary(before)


def test_cleanup_does_not_choose_a_product_from_box_context(studio):
    api = studio
    with pytest.raises(app.ApiError) as err:
        api.device_read_card("a", BARE | dict(evidence=PROOF))
    assert err.value.status == 409 and "share a file" not in str(err.value)
    detail = identity_review.detail(api, "a")
    assert detail["status"] == "review" and not detail["clue"] and not detail["quick"] and not detail["check_pair"]
    assert len(detail["candidates"]) == 2 and detail["box_hint"]["count"] == 7
    rows = app.read_catalogue(api.library)[1]
    records = identity_drafts.records(api.library)
    clue = identity_review.cleanup_clue(api, rows, rows[0], records)
    queue = identity_review.queue(api.library, rows, [{} for _ in rows])
    step = cleanup.view(api, rows, queue, [], {}, None)["current"]
    assert step["card_id"] == "a" and step["kind"] == "identity"
    assert not saved(api).get("card_code") and not saved(api).get("price_product")
    assert not clue and not step.get("clue")


@pytest.mark.parametrize("source", ["device", "library"])
def test_a_bare_reread_cannot_remove_a_specific_printing(studio, monkeypatch, source):
    api = studio
    sets.add_set(api.library, "1996", CHROME["brand"], ["Alex Smith #138|50", "Alex Smith [Red] #138|95"], "test")
    name = "ALEX SMITH (RED)"
    api.device_read_card("a", CHROME | dict(player=name, evidence=PROOF | dict(front=name, back=name)))
    before = saved(api)
    assert before["player"] == name and before["price_ungraded"] == "95.00"
    if source == "device":
        with pytest.raises(app.ApiError) as err:
            api.device_read_card("a", CHROME | dict(evidence=PROOF, front_rotation=90))
        assert err.value.status == 409 and "share a file" not in str(err.value)
    else:
        result = CHROME | dict(read_by="mocked", read_source="reader", identify_note="", read_front=CHROME["player"],
                               read_back=CHROME["player"], read_number="138",
                               card_code="1996-TOPPSCHROMEBASKETBALL-138-SMITH")
        monkeypatch.setattr(identify, "_identify_row", lambda *a, **kw: (result, {}, ""))
        identify.identify_library(api.library, redo=True, workers=1, turn_images=False)
    assert saved(api) == before
    api._check_sets()
    prices.price_library(api.library, redo=True)
    assert saved(api)["price_ungraded"] == "95.00" and saved(api)["player"] == name


def test_a_late_series_also_disables_the_cleanup_clue(studio):
    api = studio
    sets.add_set(api.library, "1996", CHROME["brand"], ["Unrelated Card #9|10"], "test")
    choice = dict(card_id="a", action="stage", version=identity_review.detail(api, "a")["version"],
                  reading=BASE | dict(evidence=PROOF), suggestions=[BASE])
    identity_review.decide(api, choice)
    assert identity_review.detail(api, "a")["quick"] == BASE
    sets.add_set(api.library, "1996", CHROME["brand"], ["Alex Smith #138|50"], "test")
    assert not identity_review.detail(api, "a")["quick"]
    rows = app.read_catalogue(api.library)[1]
    queue = identity_review.queue(api.library, rows, [{} for _ in rows])
    assert queue["items"][0]["status"] == "review"
    assert not identity_review.cleanup_clue(api, rows, rows[0], identity_drafts.records(api.library))


def test_a_printing_label_cannot_resolve_an_ambiguous_series(studio):
    api = studio
    for brand, amount in ((BASE["brand"], "4"), (CHROME["brand"], "75")):
        sets.add_set(api.library, "1996", brand, [f"Alex Smith [Red] #138|{amount}"], "test")
    name = "ALEX SMITH (RED)"
    reading = BASE | dict(player=name, evidence=PROOF | dict(front=name, back=name))
    with pytest.raises(app.ApiError, match="sport and series"):
        api.device_read_card("a", reading)
    assert not saved(api).get("card_code") and not saved(api).get("price_product")


@pytest.mark.parametrize("player", ["RICK SMITH", "ALEX SMITH (BLUE)"])
def test_a_failed_forced_refresh_preserves_a_manual_price_after_review_and_reopen(studio, player):
    api = studio
    api.update_card("a", dict(price_ungraded="9.25", price_psa6="20", note="keeper", own_grade="6"))
    identity_review.decide(api, dict(card_id="a", action="confirm", fields=CHROME | dict(player=player),
                                     version=identity_review.detail(api, "a")["version"]))
    before = saved(api)
    assert before["price_product"] == prices.BY_HAND and before["price_ungraded"] == "9.25"
    one = before.copy()
    assert not prices.price_row(one, api.library, redo=True) and one == before
    api._check_sets()
    prices.price_library(api.library, redo=True)
    with_reopen = app.CardApp(api.library)
    try:
        after = saved(with_reopen)
        assert all(after[key] == before[key] for key in (*prices.PRICE_COLUMNS, "player", "note", "own_grade"))
        assert len(app.read_catalogue(with_reopen.library)[1]) == 8
    finally:
        with_reopen.close()


def test_manual_confirmation_previews_the_hand_price_it_will_keep(studio):
    api = studio
    api.update_card("a", dict(price_ungraded="7.25"))
    identity_review.decide(api, dict(card_id="a", action="stage", reading=CHROME | {"evidence": PROOF},
                                     suggestions=[CHROME], version=identity_review.detail(api, "a")["version"]))
    detail = identity_review.detail(api, "a")
    assert detail["quick"] == CHROME
    shown = detail["candidates"][0]["ungraded"]
    result = identity_review.decide(api, dict(card_id="a", action="confirm", version=detail["version"], fields=CHROME))
    assert result["price"] == shown == "7.25"
    assert saved(api)["price_product"] == prices.BY_HAND


def test_manual_results_never_preview_a_price_that_requires_a_printing(studio):
    api = studio
    sets.add_set(api.library, "1996", CHROME["brand"], ["Alex Smith [Red] #138|95", "Alex Smith [Blue] #138|80"])
    info = identity_review.detail(api, "a", "chrome #138")
    assert len(info["candidates"]) == 1 and not info["candidates"][0]["ungraded"]
    result = identity_review.decide(api, dict(card_id="a", action="confirm", version=info["version"], fields=CHROME))
    assert not result["price"] and "printing" in result["price_note"]


@pytest.mark.usefixtures("csv_mirror")
def test_a_disagreeing_checklist_cannot_export_a_namesakes_quote(tmp_path):
    sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #138|2|20"])
    (tmp_path / pricedb.CHECKLIST_FILE).write_text("year,brand,card_number,player\n1996,TOPPS,138,RICK SMITH\n")
    card, = offline.guide_export(tmp_path)["sets"][0]["cards"]
    assert card == dict(number="138", player="RICK SMITH")


@pytest.mark.parametrize("incoming", ["Rick Smith", "Alex Smith Jr", "Alex Smith [Red]"])
def test_a_single_import_does_not_inherit_a_namesakes_or_other_printings_grades(tmp_path, incoming):
    sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #138|2|||80"], "original", "2026-01-01")
    path = tmp_path / "local.csv"
    path.write_text(f"product-name,loose-price\n{incoming} #138,50\n")
    pricedb.import_pricecharting_csv(tmp_path, path, year="1996", brand="Topps", as_of="2026-05-01")
    with pricedb.SqliteGuide(tmp_path) as guide:
        current = guide.cards[("1996", "topps", "138")]
        newer = next(row for row in current if row["price_ungraded"] == "50.00")
        assert not newer["price_psa8"]
        # Importing a different printing must leave an unrelated local CSV quote available immediately.
        assert any(row["player"] == "ALEX SMITH" and row["price_psa8"] == "80.00" for row in current)
    sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #138|3|||85"], "original", "2026-06-01")
    with pricedb.SqliteGuide(tmp_path) as guide:
        assert {r["price_ungraded"]: r["price_psa8"] for r in guide.cards[("1996", "topps", "138")]} == {
            "3.00": "85.00", "50.00": ""}


def test_shared_number_preserves_longer_and_shorter_names_and_their_separate_prices(tmp_path):
    sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #138|2", "Alex Smith Jr #138|4"], "test")
    entry = sets.load_checklist(tmp_path).cards[("1996", "topps", "138")]
    assert entry["player"].split(sets.NAMES_SEPARATOR) == ["ALEX SMITH", "ALEX SMITH JR"]
    app.write_catalogue(tmp_path, [], [
        BARE | dict(card_id=str(i), batch="box", status="ok", player=name, read_by=identify.BY_HAND,
                    card_code="1996-TOPPS-138-SMITH")
        for i, name in enumerate(("ALEX SMITH", "ALEX SMITH JR", "ALEX SMITH"))])
    assert prices.price_library(tmp_path, redo=True) == (2, 2)
    assert [r["price_ungraded"] for r in app.read_catalogue(tmp_path)[1]] == ["2.00", "4.00", "2.00"]


@pytest.mark.parametrize("title", ["ALEX SMITH #138 [RC]", "ALEX SMITH #138"])
def test_local_guide_can_still_read_a_cached_title_with_the_number(title):
    entry = BARE | dict(player=title, price_ungraded="4", source="cached", as_of="")
    row = BARE | dict(read_by=identify.BY_HAND, card_code="known")
    assert prices.guide_prices(row, [entry])["price_ungraded"] == "4.00"
    assert not prices.guide_prices(row, [entry | dict(player=title.replace("#138", "#139"))])["price_product"]


def test_sole_group_caption_can_match_but_a_special_printing_cannot_supply_lower_grades(tmp_path):
    sets.add_set(tmp_path, "1996", "Topps", ["1963 MVP's (E. Howard S. Koufax) #1|2|||45",
                                             "Alex Smith [Red] #138|8|||145"], "original", "2026-01-01")
    file = tmp_path / "offers.csv"
    file.write_text("product-name,loose-price\n1963 MVP's #1,3\nAlex Smith #138,5\n")
    pricedb.import_pricecharting_csv(tmp_path, file, year="1996", brand="Topps", as_of="2026-05-01")
    with pricedb.SqliteGuide(tmp_path) as guide:
        mvp, = guide.cards[("1996", "topps", "1")]
        assert mvp["price_ungraded"] == "3.00" and mvp["price_psa8"] == "45.00"
        base = prices.guide_prices(BARE | dict(read_by=identify.BY_HAND, card_code="known"), guide)
        assert base["price_ungraded"] == "5.00" and not base["price_psa8"]
        special = prices.guide_prices(BARE | dict(player="Alex Smith (Red)", read_by=identify.BY_HAND,
                                                  card_code="known"), guide)
        assert special["price_ungraded"] == "8.00" and special["price_psa8"] == "145.00"


def test_a_known_series_is_preserved_when_the_checklist_is_incomplete(studio):
    api = studio
    api.device_read_card("a", CHROME | dict(evidence=PROOF))
    sets.add_set(api.library, "1996", BASE["brand"], ["Other Player #1|1"], "partial")
    before = saved(api)
    with pytest.raises(app.ApiError) as err:
        api.device_read_card("a", BARE | dict(evidence=PROOF))
    assert err.value.status == 409 and "share a file" not in str(err.value) and saved(api) == before
